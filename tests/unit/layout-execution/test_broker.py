"""Real-process exclusion, warm-thread lifetime and backend selection checks."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
import threading
import shlex

import psutil
import pytest

from openphysics.layout.broker import Connection, REPROBE_SECONDS, selection_due, update_runtime, _pin_wasm
from openphysics.layout.cache import write_json
from openphysics.layout.execution import ExecutionGate, JobFiles


pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="requires Node runtime")


def wait_for(predicate, timeout=10):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        value = predicate()
        if value:
            return value
        time.sleep(.01)
    pytest.fail("timed out waiting for broker lifecycle")


@pytest.fixture
def host(tmp_path):
    home = tmp_path / "home"
    directory = home / "cache" / "layout" / "execution"
    config = {"node_executable": shutil.which("node"), "electron": False,
              "idle_timeout_minutes": 180, "backend_home": str(home),
              "wasm_directory": str(home / "venv" / "wasm"), "retry": None}
    update_runtime(directory, config)
    gate = ExecutionGate(directory / "execution.lock")
    yield gate, home, config
    try:
        record = json.loads((directory / "broker.json").read_bytes())
        process = psutil.Process(record["pid"])
        process.kill()
        process.wait(timeout=10)
    except (FileNotFoundError, psutil.NoSuchProcess):
        pass


def receipt(home, backend, executable=sys.executable, **changes):
    value = {"version": 1, "artifact_identity": hashlib.sha256(Path(executable).read_bytes()).hexdigest(),
             "last_probe": time.time(), "retry": None, "backend": backend,
             "reason": "test native unavailable" if backend == "wasm" else None, **changes}
    write_json(home / "layout-backend.json", value)
    return value


def files(home, generation=1):
    result = JobFiles.for_generation(home / "project", generation)
    result.write_request(b"request")
    return result


def native_command(home, job, code=0):
    script = """
import os, sys, time
from pathlib import Path
marker, release, output = map(Path, sys.argv[1:])
marker.write_text(str(os.getpid()))
while not release.exists(): time.sleep(.01)
output.write_bytes(b'completed native')
print('native finished')
raise SystemExit(CODE)
""".replace("CODE", str(code))
    return [sys.executable, "-c", script, str(home / "marker"), str(home / "release"), str(job.output)]


def fake_wasm(home, *, trap_once=False):
    folder = home / "venv" / "wasm"
    folder.mkdir(parents=True, exist_ok=True)
    module = folder / "layout.cjs"
    module.write_text("""
const fs = require('node:fs');
module.exports = async () => {
  const folder = HOME;
  fs.appendFileSync(folder + '/loads', 'loaded\\n');
  return { callMain(args) {
    fs.writeFileSync(folder + '/marker', 'wasm');
    while (!fs.existsSync(folder + '/release')) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 10);
    if (TRAP && !fs.existsSync(folder + '/trapped')) {
      fs.writeFileSync(folder + '/trapped', 'once'); throw new Error('deliberate Wasm trap');
    }
    fs.writeFileSync(args[2], 'completed wasm');
    fs.writeSync(1, Buffer.alloc(200000, 97), 0, 200000);
    return 0;
  }};
};
""".replace("HOME", json.dumps(str(home))).replace("TRAP", "true" if trap_once else "false"))
    binary = folder / "layout.wasm"
    binary.write_bytes(b"test factory does not instantiate this sentinel")
    write_json(folder / "manifest.json", {kind: {"file": "wasm/" + file.name,
               "sha256": hashlib.sha256(file.read_bytes()).hexdigest()}
               for kind, file in (("module", module), ("binary", binary))})


def test_reservations_exclude_other_projects_and_release_on_disconnect(host):
    gate, home, _ = host
    lease = gate.try_acquire()
    assert lease is not None
    assert gate.try_acquire() is None
    lease.close()
    with wait_for(gate.try_acquire):
        assert gate.try_acquire() is None
    record = json.loads((gate.path.parent / "broker.json").read_bytes())
    assert record["pid"] != os.getpid()
    if os.name == "posix":
        assert (gate.path.parent / "broker.json").stat().st_mode & 0o777 == 0o600


def test_first_start_reservation_cannot_be_stolen(host, monkeypatch):
    gate, _, _ = host
    waiting, proceed = threading.Event(), threading.Event()
    original = Connection.request
    def pause_bootstrap(self, command, **values):
        if values.get("bootstrap"):
            waiting.set()
            assert proceed.wait(5)
        return original(self, command, **values)
    monkeypatch.setattr(Connection, "request", pause_bootstrap)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(gate.try_acquire)
        assert waiting.wait(5)
        try:
            assert gate.try_acquire() is None
        finally:
            proceed.set()
        first = future.result(timeout=5)
        assert first is not None
        first.close()
    with wait_for(gate.try_acquire):
        pass


def test_headless_without_registration_still_uses_live_owner(host):
    gate, home, _ = host
    first = gate.try_acquire()
    (gate.path.parent / "runtime.json").unlink()
    assert gate.try_acquire() is None
    first.close()
    lease = wait_for(gate.try_acquire)
    job = files(home)
    process = lease.spawn(native_command(home, job), files=job)
    wait_for((home / "marker").exists)
    assert gate.try_acquire() is None
    (home / "release").touch()
    assert process.wait(timeout=10) == 0
    assert job.output.read_bytes() == b"completed native"


def test_caller_disconnect_during_native_does_not_release_reservation(host):
    gate, home, _ = host
    receipt(home, "native")
    job = files(home)
    process = gate.try_acquire().spawn(native_command(home, job), files=job)
    record = (gate.path.parent / "broker.json").read_bytes()
    try:
        wait_for((home / "marker").exists)
        process.connection.close()  # A crashed daemon closes the same socket.
        assert gate.try_acquire() is None
        (gate.path.parent / "broker.json").write_text("corrupt rendezvous")
        assert gate.try_acquire() is None  # Corrupt IPC cannot bypass the OS gate.
    finally:
        (gate.path.parent / "broker.json").write_bytes(record)
        (home / "release").touch()
    wait_for(job.completion.exists)
    assert json.loads(job.completion.read_bytes())["returncode"] == 0


def test_broker_crash_native_child_keeps_os_gate(host):
    gate, home, _ = host
    receipt(home, "native")
    job = files(home)
    process = gate.try_acquire().spawn(native_command(home, job), files=job)
    try:
        wait_for((home / "marker").exists)
        broker = psutil.Process(json.loads((gate.path.parent / "broker.json").read_bytes())["pid"])
        broker.kill(); broker.wait(timeout=10)
        assert process.poll() == 1
        assert gate.try_acquire() is None
        assert not job.completion.exists()
    finally:
        (home / "release").touch()
    wait_for(job.output.exists)
    with wait_for(gate.try_acquire):
        pass


def test_wasm_is_warm_logs_bounded_and_disconnection_does_not_interrupt(host):
    gate, home, _ = host
    fake_wasm(home)
    receipt(home, "wasm")
    job = files(home)
    argv = [sys.executable, "run", str(job.request), str(job.output)]
    process = gate.try_acquire().spawn(argv, files=job, max_log_bytes=1024)
    wait_for((home / "marker").exists)
    process.connection.close()
    assert gate.try_acquire() is None
    (home / "release").touch()
    wait_for(job.completion.exists)
    assert job.output.read_bytes() == b"completed wasm"
    assert job.stdout.read_bytes() == b"a" * 1024
    assert json.loads(job.completion.read_bytes())["stdout_bytes"] == 200000
    next_job = files(home, 2)
    process = wait_for(gate.try_acquire).spawn(
        [sys.executable, "run", str(next_job.request), str(next_job.output)], files=next_job)
    assert process.wait(timeout=10) == 0
    assert (home / "loads").read_text() == "loaded\n"


def test_broker_death_ends_its_computing_wasm_thread(host):
    gate, home, _ = host
    fake_wasm(home)
    receipt(home, "wasm")
    job = files(home)
    process = gate.try_acquire().spawn([sys.executable, "run", str(job.request), str(job.output)], files=job)
    wait_for((home / "marker").exists)
    broker = psutil.Process(json.loads((gate.path.parent / "broker.json").read_bytes())["pid"])
    broker.kill(); broker.wait(timeout=10)
    assert process.poll() == 1
    with gate._try_acquire_local():
        assert job.output.read_bytes() == b""
    (home / "release").touch()
    time.sleep(.05)
    assert job.output.read_bytes() == b""  # No detached thread can finish later.


def test_wasm_trap_discards_instance_before_next_request(host):
    gate, home, _ = host
    fake_wasm(home, trap_once=True)
    receipt(home, "wasm")
    (home / "release").touch()
    for generation in (1, 2):
        job = files(home, generation)
        process = wait_for(gate.try_acquire).spawn(
            [sys.executable, "run", str(job.request), str(job.output)], files=job)
        assert process.wait(timeout=10) == (1 if generation == 1 else 0)
    assert (home / "loads").read_text() == "loaded\nloaded\n"


def test_running_host_lazily_starts_worker_after_installed_host_code_removed(host, monkeypatch, tmp_path):
    from openphysics.layout import broker
    gate, home, _ = host
    original = Path(broker.__file__).with_name("runtime")
    pretend_package = tmp_path / "old-venv" / "layout"
    shutil.copytree(original, pretend_package / "runtime")
    monkeypatch.setattr(broker, "__file__", str(pretend_package / "broker.py"))
    first = gate.try_acquire()
    first.close()
    shutil.rmtree(pretend_package.parent)
    fake_wasm(home)
    receipt(home, "wasm")
    (home / "release").touch()
    job = files(home)
    process = wait_for(gate.try_acquire).spawn([sys.executable, "run", str(job.request), str(job.output)], files=job)
    assert process.wait(timeout=10) == 0
    assert job.output.read_bytes() == b"completed wasm"


def test_authentication_failure_does_not_reserve(host):
    gate, _, _ = host
    first = gate.try_acquire()
    record = json.loads((gate.path.parent / "broker.json").read_bytes())
    record["token"] = "f" * 64
    connection = Connection(record)
    with pytest.raises(RuntimeError, match="unauthorized"):
        connection.request("reserve")
    connection.close(); first.close()
    with wait_for(gate.try_acquire):
        pass


def test_native_probe_failure_is_cached_and_wasm_integrity_fails_closed(host):
    gate, home, config = host
    fake_wasm(home)
    job = files(home)
    missing = str(home / "absent-native")
    (home / "release").touch()
    process = gate.try_acquire().spawn([missing, "run", str(job.request), str(job.output)], files=job)
    assert process.wait(timeout=10) == 0
    selected = json.loads((home / "layout-backend.json").read_bytes())
    assert selected["backend"] == "wasm" and selected["probe"]["spawn_error"]["code"] == "ENOENT"
    assert selected["reason"]
    pinned = _pin_wasm(config)
    assert Path(pinned["module"]).parent != Path(config["wasm_directory"])
    (Path(config["wasm_directory"]) / "layout.wasm").write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="checksum mismatch"):
        _pin_wasm(config)


def test_nonzero_healthy_native_solve_never_switches_backend(host):
    gate, home, _ = host
    selected = receipt(home, "native")
    fake_wasm(home)
    job = files(home)
    (home / "release").touch()
    process = gate.try_acquire().spawn(native_command(home, job, code=7), files=job)
    assert process.wait(timeout=10) == 1
    assert json.loads((home / "layout-backend.json").read_bytes()) == selected
    assert not (home / "loads").exists()


def test_native_spawn_rejection_after_healthy_probe_switches_once(host, monkeypatch):
    gate, home, _ = host
    missing = str(home / "removed-native")
    Path(missing).write_bytes(b"formerly healthy artifact")
    receipt(home, "native", executable=missing)
    original = Connection.request
    def remove_before_launch(self, command, **values):
        if command == "run":
            Path(missing).unlink()
        return original(self, command, **values)
    monkeypatch.setattr(Connection, "request", remove_before_launch)
    fake_wasm(home)
    (home / "release").touch()
    job = files(home)
    process = gate.try_acquire().spawn([missing, "run", str(job.request), str(job.output)], files=job)
    assert process.wait(timeout=10) == 0
    selected = json.loads((home / "layout-backend.json").read_bytes())
    assert selected["backend"] == "wasm"
    assert selected["probe"]["spawn_error"]["code"] == "ENOENT"
    assert json.loads(job.completion.read_bytes())["backend"] == "wasm"


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="requires Unix unreadable executable permissions")
def test_unreadable_executable_never_runs_unverified_bytes(host):
    gate, home, _ = host
    fake_wasm(home)
    (home / "release").touch()
    native = home / "unreadable-native"
    native.write_text("#!/bin/sh\ntouch " + shlex.quote(str(home / "unverified-executed")) + "\n")
    native.chmod(0o111)
    try:
        job = files(home)
        process = gate.try_acquire().spawn([str(native), "run", str(job.request), str(job.output)], files=job)
        assert process.wait(timeout=10) == 0
        assert not (home / "unverified-executed").exists()
        selected = json.loads((home / "layout-backend.json").read_bytes())
        assert selected["backend"] == "wasm" and selected["probe"]["spawn_error"]["errno"] == 13
    finally:
        native.chmod(0o600)


def test_probe_timeout_waits_for_child_termination_before_fallback(host):
    gate, home, _ = host
    fake_wasm(home)
    (home / "release").touch()
    job = files(home)
    script = "import os,time; from pathlib import Path; Path(" + repr(str(home / "probe-pid")) + ").write_text(str(os.getpid())); time.sleep(60)"
    argv = [sys.executable, "-c", script, "run", str(job.request), str(job.output)]
    process = gate.try_acquire().spawn(argv, files=job)
    assert process.wait(timeout=10) == 0
    selected = json.loads((home / "layout-backend.json").read_bytes())
    assert selected["probe"]["timed_out"] is True
    assert not psutil.pid_exists(int((home / "probe-pid").read_text()))


@pytest.mark.skipif(os.name != "posix", reason="test clock wrapper uses a POSIX executable script")
def test_idle_deadline_updates_and_never_terminates_active_work(host, tmp_path):
    gate, home, config = host
    # Run the real production timer against a uniformly accelerated monotonic
    # clock. No production test hooks or shorter allowed user timeout exist.
    clock = tmp_path / "clock.cjs"
    clock.write_text("const {performance}=require('node:perf_hooks'); const now=performance.now.bind(performance); "
        "Object.defineProperty(performance,'now',{value:()=>now()*100}); "
        "const later=setTimeout; global.setTimeout=(f,ms,...a)=>later(f,ms===10000?ms:ms/100,...a);")
    wrapper = tmp_path / "node-clock"
    wrapper.write_text("#!/bin/sh\nexec " + shlex.quote(config["node_executable"]) + " --require " + shlex.quote(str(clock)) + ' "$@"\n')
    wrapper.chmod(0o700)
    config = {**config, "node_executable": str(wrapper), "idle_timeout_minutes": 1}
    update_runtime(gate.path.parent, config)
    fake_wasm(home)
    receipt(home, "wasm")
    job = files(home)
    process = gate.try_acquire().spawn([sys.executable, "run", str(job.request), str(job.output)], files=job)
    wait_for((home / "marker").exists)
    broker = psutil.Process(json.loads((gate.path.parent / "broker.json").read_bytes())["pid"])
    time.sleep(.8)
    assert broker.is_running() and process.poll() is None
    config["idle_timeout_minutes"] = 2
    update_runtime(gate.path.parent, config)
    (home / "release").touch()
    assert process.wait(timeout=10) == 0
    time.sleep(.8)
    # Shortening to one minute applies to elapsed idle time, rather than
    # restarting a new minute from the setting update.
    config["idle_timeout_minutes"] = 1
    update_runtime(gate.path.parent, config)
    broker.wait(timeout=.3)
    with gate._try_acquire_local():
        assert job.output.read_bytes() == b"completed wasm"


@pytest.mark.parametrize("change,due", [
    ({}, False), ({"last_probe": 100 - REPROBE_SECONDS}, True),
    ({"last_probe": 101}, True), ({"last_probe": "bad"}, True),
    ({"artifact_identity": "new"}, True), ({"retry": "new"}, True),
    ({"backend": "invalid"}, True), ({"backend": "native", "last_probe": 0}, False),
])
def test_lazy_native_reprobe_clock(change, due):
    selected = {"artifact_identity": "same", "backend": "wasm", "last_probe": 100, "retry": None, **change}
    assert selection_due(selected, "same", None, 100) is due


def test_corrupt_runtime_metadata_does_not_leak_local_gate(host):
    gate, _, _ = host
    (gate.path.parent / "runtime.json").write_text("invalid")
    with pytest.raises(ValueError):
        gate.try_acquire()
    with gate._try_acquire_local():
        pass


@pytest.mark.skipif(not os.environ.get("OPENPHYSICS_TEST_LAYOUT_ASSETS"),
                    reason="set OPENPHYSICS_TEST_LAYOUT_ASSETS to built native/Wasm release assets")
def test_real_native_probe_and_wasm_incremental_history_are_identical(host):
    from openphysics.layout.transport import encode_request, decode_generation, default_options, wrap_generation
    gate, home, _ = host
    assets = Path(os.environ["OPENPHYSICS_TEST_LAYOUT_ASSETS"])
    native = assets / "linux-x64" / "layout-native"
    if not native.is_file():
        pytest.skip("requires the host Linux release executable")
    wasm = home / "venv" / "wasm"
    wasm.mkdir(parents=True)
    manifest = {}
    for kind, name in (("module", "layout.cjs"), ("binary", "layout.wasm")):
        shutil.copyfile(assets / "wasm" / name, wasm / name)
        manifest[kind] = {"file": "wasm/" + name, "sha256": hashlib.sha256((wasm / name).read_bytes()).hexdigest()}
    write_json(wasm / "manifest.json", manifest)
    def make_job(folder, generation, count, previous=None):
        job = JobFiles.for_generation(folder, generation)
        job.write_request(encode_request({"generation": generation, "options": default_options(),
            "nodes": [{"id": f"node-{i}", "parentStage": 0} for i in range(count)],
            "stages": [{"id": "stage", "parentGoal": 0}], "goals": [{"id": "goal"}],
            "edges": [{"bottom": 0, "top": 1}] if count > 1 else []}))
        argv = [str(native), "run", str(job.request), str(job.output)]
        if previous:
            job.previous_work.write_bytes(previous)
            argv.append(str(job.previous_work))
        process = wait_for(gate.try_acquire).spawn(argv, files=job)
        assert process.wait(timeout=30) == 0, json.loads(job.completion.read_bytes())
        return job
    # Exercise the exact u64 path through Python JSON, Node and filenames too.
    generation = 9_999_999_999_999_999_999
    first = make_job(home / "project", generation, 1)
    selected = json.loads((home / "layout-backend.json").read_bytes())
    assert selected["backend"] == "native" and selected["probe"]["returncode"] == 0
    first_state = first.output.read_bytes()
    assert decode_generation(wrap_generation(first_state))["generation"] == generation
    receipt(home, "wasm", executable=str(native))
    second = make_job(home / "project", generation + 1, 2, first_state)
    receipt(home, "native", executable=str(native))
    control = make_job(home / "control", generation + 1, 2, first_state)
    assert second.output.read_bytes() == control.output.read_bytes()
    assert decode_generation(wrap_generation(second.output.read_bytes()))["generation"] == generation + 1
