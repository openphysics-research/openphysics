"""Removal proves process exit and retains the gate, rather than deleting it."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys
import time

import psutil
import pytest

from openphysics.layout.broker import update_runtime
from openphysics.layout.execution import ExecutionGate, JobFiles
from openphysics.layout.maintenance import prepare_removal


def test_removal_stops_idle_broker_and_preserves_gate_inode(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("requires Node runtime")
    directory = tmp_path / "execution"
    update_runtime(directory, {"node_executable": node, "electron": False,
        "idle_timeout_minutes": 180, "backend_home": str(tmp_path),
        "wasm_directory": str(tmp_path / "wasm")})
    gate = ExecutionGate(directory / "execution.lock")
    lease = gate.try_acquire()
    broker = psutil.Process(json.loads((directory / "broker.json").read_bytes())["pid"])
    try:
        inode = gate.path.stat().st_ino
        lease.close()
        time.sleep(.05)  # Let the broker observe the closed reservation socket.
        prepare_removal(directory)
        broker.wait(timeout=5)
        assert gate.path.stat().st_ino == inode
        assert (directory / "disabled").read_bytes() == b"removed\n"
        assert gate.try_acquire() is None
        with gate._try_acquire_local():
            pass  # The actual OS gate, rather than only IPC, is now free.
    finally:
        if broker.is_running():
            broker.kill()
            broker.wait(timeout=5)


def test_busy_removal_restores_admission_and_preserves_active_holder(tmp_path):
    gate = ExecutionGate(tmp_path / "execution" / "execution.lock")
    with gate.try_acquire():
        with pytest.raises(RuntimeError, match="still active"):
            prepare_removal(gate.path.parent, timeout=.02)
        assert not (gate.path.parent / "disabled").exists()
        assert gate.try_acquire() is None
    with gate.try_acquire():
        pass


def test_orphan_native_keeps_removal_blocked_until_actual_exit(tmp_path):
    gate = ExecutionGate(tmp_path / "execution" / "execution.lock")
    job = JobFiles.for_generation(tmp_path / "project", 1)
    job.write_request(b"request")
    marker, release = tmp_path / "started", tmp_path / "release"
    script = ("import time; from pathlib import Path; "
              "Path(__import__('sys').argv[1]).touch(); "
              "exec(\"while not Path(__import__('sys').argv[2]).exists(): time.sleep(.01)\")")
    process = gate.try_acquire().spawn([sys.executable, "-c", script, str(marker), str(release)], files=job)
    try:
        deadline = time.monotonic() + 5
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        assert marker.exists()
        with pytest.raises(RuntimeError, match="still active"):
            prepare_removal(gate.path.parent, timeout=.02)
        assert not (gate.path.parent / "disabled").exists()
    finally:
        release.touch()
        process.wait(timeout=5)
    prepare_removal(gate.path.parent)
    assert gate.try_acquire() is None


def test_removal_fences_an_already_acquired_local_lease(tmp_path):
    gate = ExecutionGate(tmp_path / "execution" / "execution.lock")
    job = JobFiles.for_generation(tmp_path / "project", 1)
    job.write_request(b"request")
    with gate.try_acquire() as lease:
        (gate.path.parent / "disabled").write_bytes(b"removing\n")
        with pytest.raises(RuntimeError, match="disabled"):
            lease.spawn([sys.executable, "-c", "raise RuntimeError('must not run')"], files=job)
        assert not job.launch.exists()


@pytest.mark.parametrize("broker", [False, True])
def test_removal_rechecks_admission_after_acquisition(tmp_path, monkeypatch, broker):
    gate = ExecutionGate(tmp_path / "execution" / "execution.lock")
    lease = gate._try_acquire_local()
    def acquire(*_args):
        (gate.path.parent / "disabled").write_bytes(b"removing\n")
        return (True, lease) if broker else lease
    if broker:
        monkeypatch.setattr("openphysics.layout.broker.existing_lease", acquire)
    else:
        monkeypatch.setattr(gate, "_try_acquire_local", acquire)
    assert gate.try_acquire() is None
    assert lease._fd is None


def test_failed_removal_preserves_an_existing_disabled_marker(tmp_path):
    gate = ExecutionGate(tmp_path / "execution" / "execution.lock")
    with gate._try_acquire_local():
        (gate.path.parent / "disabled").write_bytes(b"removed\n")
        with pytest.raises(RuntimeError, match="still active"):
            prepare_removal(gate.path.parent, timeout=.02)
    assert (gate.path.parent / "disabled").read_bytes() == b"removed\n"
