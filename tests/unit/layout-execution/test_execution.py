from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from openphysics.layout import execution
from openphysics.layout.execution import ExecutionGate, JobFiles, write_immutable


pytestmark = pytest.mark.skipif(
    os.name not in ("posix", "nt"), reason="requires native execution gate support",
)


_NATIVE = """
import os, sys, time
from pathlib import Path
marker, release, result = map(Path, sys.argv[1:])
marker.write_text(str(os.getpid()))
while not release.exists():
    time.sleep(0.01)
result.write_bytes(b'finished')
print('native finished')
"""


def _wait(predicate, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.01)
    pytest.fail("timed out waiting for subprocess state")


def _files(tmp_path: Path, generation: int = 1) -> JobFiles:
    files = JobFiles.for_generation(tmp_path / "project", generation)
    files.write_request(b"immutable request")
    return files


def _command(files: JobFiles, marker: Path, release: Path) -> list[str]:
    return [sys.executable, "-c", _NATIVE, str(marker), str(release), str(files.result)]


def _launch(gate: ExecutionGate, files: JobFiles, argv: list[str], **kwargs):
    lease = gate.try_acquire()
    assert lease is not None
    with lease:
        return lease.spawn(argv, files=files, **kwargs)


def test_two_owners_and_release(tmp_path):
    first = ExecutionGate(tmp_path / "shared.gate")
    second = ExecutionGate(tmp_path / "shared.gate")
    lease = first.try_acquire()
    assert lease is not None
    with lease:
        assert second.try_acquire() is None
    with second.try_acquire():
        assert first.try_acquire() is None
    assert (tmp_path / "shared.gate").exists()


def test_retired_node_runtime_preserves_native_execution_and_gate(tmp_path):
    from openphysics.layout.cache import write_json

    gate = ExecutionGate(tmp_path / "execution" / "execution.lock")
    config = {"node_executable": str(tmp_path / "retired-vscode" / "node"),
              "electron": False, "idle_timeout_minutes": 180}
    write_json(gate.path.parent / "runtime.json", config)
    files = _files(tmp_path)
    marker, release = tmp_path / "ready", tmp_path / "release"
    lease = gate.try_acquire()
    assert isinstance(lease, execution.ExecutionLease)
    with lease:
        assert gate.try_acquire() is None
        inode = gate.path.stat().st_ino
        worker = lease.spawn(_command(files, marker, release), files=files)
    try:
        _wait(marker.exists)
        assert gate.try_acquire() is None
        assert gate.path.stat().st_ino == inode
    finally:
        release.touch()
        worker.wait(timeout=10)
    assert files.result.read_bytes() == b"finished"
    assert json.loads(files.completion.read_bytes())["returncode"] == 0
    assert json.loads((gate.path.parent / "runtime.json").read_bytes()) == config
    assert not (gate.path.parent / "broker.json").exists()
    with gate.try_acquire():
        pass


@pytest.mark.parametrize("failure", ["missing_host_code", "permission", "started_then_exited"])
def test_other_broker_startup_failures_do_not_enable_native_bypass(tmp_path, monkeypatch, failure):
    from openphysics.layout import broker
    from openphysics.layout.cache import write_json

    gate = ExecutionGate(tmp_path / "execution" / "execution.lock")
    write_json(gate.path.parent / "runtime.json", {"node_executable": sys.executable})
    if failure == "missing_host_code":
        def missing_host(_directory):
            raise FileNotFoundError("packaged host code is missing")
        monkeypatch.setattr(broker, "_pin_host", missing_host)
        expected = FileNotFoundError
    elif failure == "permission":
        def denied(*_args, **_kwargs):
            raise PermissionError("host launch denied")
        monkeypatch.setattr(broker.subprocess, "Popen", denied)
        expected = PermissionError
    else:
        # Python exists and starts, but cannot run the JavaScript host. Having
        # launched a process is distinct from an absent executable.
        expected = RuntimeError
    with pytest.raises(expected):
        gate.try_acquire()
    with gate._try_acquire_local():
        pass  # Failure closes our lease rather than leaking the OS gate.


def test_immutable_publication_never_overwrites(tmp_path):
    path = tmp_path / "request.bin"
    write_immutable(path, b"first")
    with pytest.raises(FileExistsError):
        write_immutable(path, b"replacement")
    assert path.read_bytes() == b"first"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["request.bin"]


def test_handoff_blocks_other_project_until_native_exit(tmp_path):
    gate = ExecutionGate(tmp_path / "shared.gate")
    other_project = ExecutionGate(tmp_path / "shared.gate")
    files = _files(tmp_path)
    marker, release = tmp_path / "ready", tmp_path / "release"
    worker = _launch(gate, files, _command(files, marker, release))
    try:
        # Check immediately, including the supervisor/native startup handoff.
        assert other_project.try_acquire() is None
        _wait(marker.exists)
        assert other_project.try_acquire() is None
        assert worker.stdout is None and worker.stderr is None
    finally:
        release.touch()
        worker.wait(timeout=10)
    completion = json.loads(files.completion.read_bytes())
    assert completion["generation"] == 1
    assert completion["returncode"] == 0
    assert completion["native_pid"] == int(marker.read_text())
    assert completion["worker_pid"] == worker.pid
    assert completion["elapsed_ms"] >= 0
    assert completion["supervisor_elapsed_ms"] >= completion["elapsed_ms"]
    assert files.result.read_bytes() == b"finished"
    with other_project.try_acquire():
        pass


def test_consumed_lease_cannot_spawn_twice(tmp_path):
    gate = ExecutionGate(tmp_path / "shared.gate")
    files = _files(tmp_path)
    lease = gate.try_acquire()
    assert lease is not None
    worker = lease.spawn([sys.executable, "-c", "pass"], files=files)
    try:
        with pytest.raises(RuntimeError, match="closed"):
            lease.spawn([sys.executable, "-c", "pass"], files=files)
    finally:
        worker.wait(timeout=10)
    # The durable launch reservation also prevents a later lease reusing it.
    with gate.try_acquire() as replacement:
        with pytest.raises(FileExistsError):
            replacement.spawn([sys.executable, "-c", "pass"], files=files)


def test_parent_crash_before_spawn_releases_gate(tmp_path):
    gate = ExecutionGate(tmp_path / "shared.gate")
    ready = tmp_path / "ready"
    source_root = Path(execution.__file__).resolve().parents[2]
    script = """
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from openphysics.layout.execution import ExecutionGate
lease = ExecutionGate(sys.argv[2]).try_acquire()
assert lease is not None
Path(sys.argv[3]).write_text('owned')
while True:
    time.sleep(1)
"""
    parent = subprocess.Popen([sys.executable, "-c", script, str(source_root), str(gate.path), str(ready)])
    try:
        _wait(ready.exists)
        assert gate.try_acquire() is None
    finally:
        parent.kill()
        parent.wait(timeout=10)
    with gate.try_acquire():
        pass


def test_parent_crash_after_spawn_does_not_release_child_gate(tmp_path):
    gate = ExecutionGate(tmp_path / "shared.gate")
    files = _files(tmp_path)
    marker, release = tmp_path / "native-ready", tmp_path / "release"
    ready = tmp_path / "parent-ready"
    source_root = Path(execution.__file__).resolve().parents[2]
    script = """
import json, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from openphysics.layout.execution import ExecutionGate, JobFiles
lease = ExecutionGate(sys.argv[2]).try_acquire()
assert lease is not None
with lease:
    lease.spawn(json.loads(sys.argv[5]), files=JobFiles.for_generation(sys.argv[3], 1))
# Deliberately save no PID or completion information in the launching parent.
Path(sys.argv[4]).write_text('spawn returned')
while True:
    time.sleep(1)
"""
    parent = subprocess.Popen([
        sys.executable, "-c", script, str(source_root), str(gate.path),
        str(files.directory), str(ready), json.dumps(_command(files, marker, release)),
    ])
    try:
        _wait(ready.exists)
        parent.kill()
        parent.wait(timeout=10)
        assert gate.try_acquire() is None
        _wait(marker.exists)
        assert gate.try_acquire() is None
    finally:
        release.touch()
        if parent.poll() is None:
            parent.kill()
        parent.wait(timeout=10)
    _wait(files.completion.exists)
    completion = json.loads(files.completion.read_bytes())
    assert completion["returncode"] == 0
    assert files.stdout.read_bytes() == b"native finished\n" or (
        os.name == "nt" and files.stdout.read_bytes() == b"native finished\r\n"
    )
    with _wait(gate.try_acquire):
        pass


def test_supervisor_crash_keeps_native_guard(tmp_path):
    gate = ExecutionGate(tmp_path / "shared.gate")
    files = _files(tmp_path)
    marker, release = tmp_path / "native-ready", tmp_path / "release"
    worker = _launch(gate, files, _command(files, marker, release))
    try:
        _wait(marker.exists)
        worker.kill()
        worker.wait(timeout=10)
        assert gate.try_acquire() is None
        assert not files.completion.exists()
    finally:
        release.touch()
        if worker.poll() is None:
            worker.kill()
        worker.wait(timeout=10)
    _wait(files.result.exists)
    with _wait(gate.try_acquire):
        pass


def test_bounded_logs_are_drained_and_native_failure_is_recorded(tmp_path):
    gate = ExecutionGate(tmp_path / "shared.gate")
    files = _files(tmp_path)
    script = "import os; os.write(1, b'a' * 200000); os.write(2, b'b' * 200000); raise SystemExit(7)"
    worker = _launch(gate, files, [sys.executable, "-c", script], max_log_bytes=1024)
    assert worker.wait(timeout=10) == 1
    completion = json.loads(files.completion.read_bytes())
    assert completion["returncode"] == 7
    assert completion["error"] is None
    assert completion["stdout_bytes"] == completion["stderr_bytes"] == 200000
    assert completion["stdout_truncated"] is True
    assert completion["stderr_truncated"] is True
    assert files.stdout.read_bytes() == b"a" * 1024
    assert files.stderr.read_bytes() == b"b" * 1024
    with gate.try_acquire():
        pass


def test_native_launch_failure_has_exact_completion(tmp_path):
    gate = ExecutionGate(tmp_path / "shared.gate")
    files = _files(tmp_path)
    worker = _launch(gate, files, [str(tmp_path / "does-not-exist")])
    assert worker.wait(timeout=10) == 1
    completion = json.loads(files.completion.read_bytes())
    assert completion["returncode"] is None
    assert completion["native_pid"] is None
    assert completion["native_create_time"] is None
    assert completion["elapsed_ms"] is None
    assert completion["error"]
    assert completion["stdout_bytes"] == completion["stderr_bytes"] == 0
    assert set(completion) == {
        "version", "generation", "worker_pid", "worker_create_time", "native_pid",
        "native_create_time", "returncode", "error", "elapsed_ms", "supervisor_elapsed_ms",
        "stdout_bytes", "stderr_bytes", "stdout_truncated", "stderr_truncated", "spawn_error",
    }
    assert completion["spawn_error"]["errno"] == 2
    assert completion["spawn_error"]["filename"] == str(tmp_path / "does-not-exist")
    with gate.try_acquire():
        pass


@pytest.mark.skipif(os.name != "nt", reason="native Windows sharing semantics")
def test_windows_gate_denies_deletion_while_owned(tmp_path):
    gate = ExecutionGate(tmp_path / "shared.gate")
    with gate.try_acquire():
        with pytest.raises(OSError):
            gate.path.unlink()
    assert gate.path.exists()
