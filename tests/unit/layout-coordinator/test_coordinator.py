from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path

import pytest

from openphysics.layout.cadence import LayoutPolicy, Pending
from openphysics.layout.coordinator import LayoutCoordinator, OwnershipLost
from openphysics.layout.cache import read_json
from openphysics.layout.execution import JobFiles
from openphysics.layout.transport import (decode_generation, encode_generation, encode_request,
                                          unwrap_generation, wrap_generation)


class Source:
    def __init__(self):
        self.value = 1
        self.label = "one"
        self.reads = 0

    def revisions(self):
        return {"graph": self.value}

    def snapshot(self):
        self.reads += 1
        return {
            "revisions": self.revisions(), "targets": [],
            "nodes": [{"label": self.label, "status": "accepted", "dependencies": []}],
            "hierarchy": {"stages": [], "products": [], "nodes": [
                {"node_id": 1, "uid": f"node-{self.value}", "label": self.label,
                 "target_id": None, "created_at": "", "origin_report_id": None}
            ]},
        }


@pytest.fixture
def engine(tmp_path):
    script = tmp_path / "engine.py"
    script.write_text('''
import json, os, sys, time
from pathlib import Path
from openphysics.layout.transport import decode_request, decode_generation, encode_generation, encode_display, unwrap_generation, wrap_generation
control, verb, input_path, output_path, *previous = sys.argv[1:]
control = Path(control)
request_bytes = Path(input_path).read_bytes()
r = decode_request(request_bytes)
with (control / "runs.jsonl").open("a") as stream:
    stream.write(json.dumps({"generation": r["generation"], "start": time.monotonic(),
                            "previous": decode_generation(wrap_generation(Path(previous[0]).read_bytes()))["generation"] if previous else None,
                            "node": r["nodes"][0]["id"]}) + "\\n")
time.sleep(float((control / "delay").read_text()))
if (control / "fail").exists():
    print("deliberate test failure", file=sys.stderr)
    sys.exit(1)
n,s,g,e = (len(r[k]) for k in ("nodes","stages","goals","edges"))
d = {"generation":r["generation"], "nodeCount":n,"stageCount":s,"goalCount":g,"edgeCount":e,
     "objects":[{"present":True,"x":0,"y":0,"width":10,"height":10} for _ in range(n+s+g+1)],
     "edgeOffsets":[2*i for i in range(e+1)],
     "points":[p for _ in range(e) for p in ({"x":0,"y":0},{"x":0,"y":1})]}
b = encode_generation({"request":request_bytes,"display":encode_display(d),"checkpoint":b"OPCACHE3"+(3).to_bytes(4,"little"),"basis":b"INCSTA04"+(4).to_bytes(4,"little")})
Path(output_path).write_bytes(unwrap_generation(b))
''')
    (tmp_path / "delay").write_text("0.02")
    return (sys.executable, str(script), str(tmp_path))


@pytest.fixture
def setup(tmp_path, engine, monkeypatch):
    source = Source()
    clock = [1.0]
    c = LayoutCoordinator(cache_directory=tmp_path / "cache", execution_directory=tmp_path / "execution",
                          command=engine, native_identity="test", snapshot=source.snapshot,
                          revisions=source.revisions, clock=lambda: clock[0],
                          policy=LayoutPolicy(quiet_seconds=0, poll_seconds=.01))
    # These tests drive ticks explicitly, including after public commands.
    monkeypatch.setattr(c, "_run", lambda: None)
    c._claim()
    c._interest["test"] = 100000
    c._pending.invalidate(clock[0], immediate=True)
    yield c, source, clock
    c.close()
    if c._process is not None:
        c._process.wait(timeout=10)


def settle(c, clock, *, launches=None):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        clock[0] += .01
        c._tick()
        state = c.read()
        if state["status"] in ("ready", "error") and not state["updating"]:
            if launches is not None:
                assert state["counters"]["launches"] == launches
            return state
        time.sleep(.01)
    pytest.fail(f"coordinator did not settle: {c.read()}")


def test_pending_maximum_delay_and_serial():
    pending = Pending()
    policy = LayoutPolicy()
    pending.invalidate(0)
    old = pending.serial
    pending.invalidate(.1)
    assert not pending.due(.2, policy)
    pending.clear(old)
    for tick in (.2,.3,.4,.5,.6,.7,.8,.9):
        pending.invalidate(tick)
    assert pending.due(1.0, policy)
    pending.clear(pending.serial)
    assert not pending.due(2, policy)


def test_cached_reads_do_not_capture_launch_or_retry(setup):
    c, source, clock = setup
    result = settle(c, clock, launches=1)
    assert result["scene"]["nodes"][0]["label"] == "one"
    reads = source.reads
    for _ in range(30):
        assert c.read()["generation"] == "1"
        c.invalidate()  # a read-only MCP poke is advisory
        c._tick()
    assert source.reads == reads
    assert c.read()["counters"]["launches"] == 1


def test_recompute_unchanged_source_is_fresh_and_keeps_display_until_ready(setup, tmp_path):
    c, source, clock = setup
    previous = settle(c, clock, launches=1)
    (tmp_path / "delay").write_text("0.1")
    c.recompute("test")
    c._tick()
    running = c.read()
    assert running["status"] == "running"
    assert running["generation"] == previous["generation"]
    assert running["geometry"] == previous["geometry"]
    assert c.cache.result_path(1).exists()
    result = settle(c, clock, launches=2)
    assert result["generation"] == "2"
    assert result["fingerprint"] == previous["fingerprint"]
    runs = [json.loads(line) for line in (tmp_path / "runs.jsonl").read_text().splitlines()]
    assert runs[-1]["previous"] is None


def test_recompute_during_solve_coalesces_and_captures_latest_source(setup, tmp_path):
    c, source, clock = setup
    settle(c, clock, launches=1)
    (tmp_path / "delay").write_text("0.15")
    source.value = 2
    c._tick()
    process = c._process
    assert c.read()["active_generation"] == "2"
    for value in (3, 4, 5):
        source.value = value
        c.recompute("test")
        c._tick()
        assert c._process is process
        assert c.read()["counters"]["launches"] == 2
    result = settle(c, clock, launches=3)
    assert result["generation"] == "3"
    assert result["scene"]["nodes"][0]["id"] == "node-5"
    runs = [json.loads(line) for line in (tmp_path / "runs.jsonl").read_text().splitlines()]
    assert [r["node"] for r in runs] == ["node-1", "node-2", "node-5"]
    assert [r["previous"] for r in runs] == [None, 1, None]
    for _ in range(10):
        c._tick()
    assert c.read()["counters"]["launches"] == 3


def test_repeated_recompute_during_snapshot_is_one_fresh_solve(setup, tmp_path):
    c, source, clock = setup
    settle(c, clock)
    def snapshot():
        c.recompute("test")
        c.recompute("test")
        return source.snapshot()
    c.snapshot = snapshot
    c.recompute("test")
    result = settle(c, clock, launches=2)
    assert result["generation"] == "2"
    runs = [json.loads(line) for line in (tmp_path / "runs.jsonl").read_text().splitlines()]
    assert runs[-1]["previous"] is None


def test_recompute_arriving_during_regular_snapshot_is_preserved(setup, tmp_path):
    c, source, clock = setup
    settle(c, clock)
    requested = False
    def snapshot():
        nonlocal requested
        if not requested:
            c.recompute("test")
            requested = True
        return source.snapshot()
    c.snapshot = snapshot
    source.value = 2
    result = settle(c, clock, launches=3)
    assert result["generation"] == "3"
    runs = [json.loads(line) for line in (tmp_path / "runs.jsonl").read_text().splitlines()]
    assert [r["previous"] for r in runs] == [None, 1, None]


def test_fresh_command_is_consumed_without_clearing_later_source_change():
    pending = Pending()
    pending.invalidate(0, immediate=True, fresh=True)
    captured = pending.serial
    pending.invalidate(.1, immediate=True, fresh=True)
    assert pending.serial == captured
    pending.invalidate(.2)
    pending.clear(captured, consumed_fresh=True)
    assert not pending.fresh
    assert pending.due(.3, LayoutPolicy())


def test_recompute_failure_retains_display_and_next_command_is_fresh(setup, tmp_path):
    c, source, clock = setup
    previous = settle(c, clock, launches=1)
    (tmp_path / "fail").touch()
    c.recompute("test")
    result = settle(c, clock, launches=2)
    assert result["status"] == "error"
    assert result["generation"] == previous["generation"]
    assert result["geometry"] == previous["geometry"]
    assert c.cache.result_path(1).exists()
    (tmp_path / "fail").unlink()
    c.recompute("test")
    result = settle(c, clock, launches=3)
    assert result["generation"] == "3"
    runs = [json.loads(line) for line in (tmp_path / "runs.jsonl").read_text().splitlines()]
    assert [r["previous"] for r in runs] == [None, None, None]


def test_recompute_keeps_fresh_intention_when_interest_ends_during_capture(setup, tmp_path):
    c, source, clock = setup
    settle(c, clock)
    def snapshot():
        c.deactivate("test")
        return source.snapshot()
    c.snapshot = snapshot
    c.recompute("test")
    c._tick()
    assert c.read()["counters"]["launches"] == 1
    assert c._pending.fresh
    c.snapshot = source.snapshot
    c.activate("test")
    result = settle(c, clock, launches=2)
    assert result["generation"] == "2"
    runs = [json.loads(line) for line in (tmp_path / "runs.jsonl").read_text().splitlines()]
    assert runs[-1]["previous"] is None


def test_edits_during_solve_coalesce_and_keep_completed_basis(setup, tmp_path):
    c, source, clock = setup
    (tmp_path / "delay").write_text("0.15")
    c._tick()
    assert c.read()["status"] == "running"
    for value in (2,3,4):
        source.value = value
        c._tick()
    result = settle(c, clock, launches=2)
    assert result["generation"] == "2"
    assert result["scene"]["nodes"][0]["id"] == "node-4"
    runs = [json.loads(line) for line in (tmp_path / "runs.jsonl").read_text().splitlines()]
    assert [r["node"] for r in runs] == ["node-1", "node-4"]
    assert runs[1]["previous"] == 1


def test_presentation_change_retains_layout(setup):
    c, source, clock = setup
    settle(c, clock, launches=1)
    source.label = "renamed"
    # Changed revision, identical native UID; this uses a separately captured snapshot.
    old_snapshot = source.snapshot
    def renamed():
        value = old_snapshot()
        value["hierarchy"]["nodes"][0]["uid"] = "node-1"
        return value
    source.value = 2
    c.snapshot = renamed
    state = settle(c, clock, launches=1)
    assert state["scene"]["nodes"][0]["label"] == "renamed"
    assert state["generation"] == "1"


def test_failure_is_sticky_until_explicit_retry(setup, tmp_path):
    c, source, clock = setup
    settle(c, clock)
    (tmp_path / "fail").touch()
    source.value = 2
    state = settle(c, clock, launches=2)
    assert state["status"] == "error"
    assert "deliberate test failure" in state["error"]
    assert state["generation"] == "1"
    assert not (tmp_path / "cache" / "request-2.bin").exists()
    for _ in range(20):
        c.read()
        c._tick()
    assert c.read()["counters"]["launches"] == 2
    (tmp_path / "fail").unlink()
    c.retry()
    state = settle(c, clock, launches=3)
    assert state["generation"] == "3"


def test_retention_and_restart_with_corrupt_latest(setup, tmp_path, engine):
    c, source, clock = setup
    for value in range(1,5):
        source.value = value
        settle(c, clock)
    assert sorted(p.name for p in c.cache.directory.glob("result*")) == ["result-3.bin", "result-4.bin"]
    assert not list(c.cache.directory.glob("request*"))
    c.close()
    c.cache.result_path(4).write_bytes(b"corrupted")
    successor = LayoutCoordinator(cache_directory=c.cache.directory, execution_directory=tmp_path / "execution",
                                  command=engine, native_identity="test", snapshot=source.snapshot,
                                  revisions=source.revisions, clock=lambda:clock[0],
                                  policy=LayoutPolicy(quiet_seconds=0))
    successor._claim()
    successor._interest["test"] = 100000
    successor._pending.invalidate(clock[0], immediate=True)
    try:
        state = settle(successor, clock, launches=1)
        assert state["generation"] == "5"
        runs = [json.loads(line) for line in (tmp_path / "runs.jsonl").read_text().splitlines()]
        assert runs[-1]["previous"] == 3
        assert read_json(successor.cache.counter_path) == 5
    finally:
        successor.close()


def test_takeover_adopts_live_child_and_fences_old_publisher(setup, tmp_path, engine):
    c, source, clock = setup
    (tmp_path / "delay").write_text("0.2")
    c._tick()
    successor = LayoutCoordinator(cache_directory=c.cache.directory, execution_directory=tmp_path / "execution",
                                  command=engine, native_identity="test", snapshot=source.snapshot,
                                  revisions=source.revisions, clock=lambda:clock[0],
                                  policy=LayoutPolicy(quiet_seconds=0))
    successor._claim()
    successor._interest["test"] = 100000
    successor._pending.invalidate(clock[0], immediate=True)
    try:
        successor._tick()
        assert successor.read()["counters"]["launches"] == 0
        assert successor.read()["active_generation"] == "1"
        state = settle(successor, clock, launches=0)
        assert state["generation"] == "1"
        c._process.wait(timeout=10)
        with pytest.raises(OwnershipLost):
            c._tick()
    finally:
        successor.close()


def test_pre_spawn_crash_skips_issued_number(setup, tmp_path):
    c, source, clock = setup
    with c.cache.lock.acquire():
        state = c.cache.state()
        generation = c.cache.allocate()
        state["active"] = {"generation":generation, "fingerprint":"unfinished"}
        c.cache.save(state)
    c._active = state["active"]
    state = settle(c, clock, launches=1)
    assert state["generation"] == "2"


def test_no_interest_does_not_compute_but_active_run_finishes(setup):
    c, source, clock = setup
    c._tick()
    c._interest.clear()
    settle(c, clock, launches=1)
    source.value = 2
    c._tick()
    assert c.read()["counters"]["launches"] == 1


def test_takeover_cleans_pre_spawn_debris_on_unchanged_cache_hit(setup, tmp_path, engine):
    c, source, clock = setup
    settle(c, clock)
    c.close()
    (c.cache.directory / "request-2.bin").write_bytes(b"abandoned before active record")
    (c.cache.directory / ".launch-2.json.interrupted").write_bytes(b"temporary")
    successor = LayoutCoordinator(cache_directory=c.cache.directory, execution_directory=tmp_path / "execution",
                                  command=engine, native_identity="test", snapshot=source.snapshot,
                                  revisions=source.revisions, clock=lambda:clock[0],
                                  policy=LayoutPolicy(quiet_seconds=0))
    successor._claim()
    successor._interest["test"] = 100000
    successor._pending.invalidate(clock[0], immediate=True)
    try:
        settle(successor, clock, launches=0)
        assert not (c.cache.directory / "request-2.bin").exists()
        assert not (c.cache.directory / ".launch-2.json.interrupted").exists()
    finally:
        successor.close()


def test_deactivate_during_snapshot_does_not_launch(setup):
    c, source, clock = setup
    def snapshot():
        c.deactivate("test")
        return source.snapshot()
    c.snapshot = snapshot
    c._tick()
    assert c.read()["counters"]["launches"] == 0
    assert not c.cache.counter_path.exists()


@pytest.mark.parametrize("kwargs", [
    {"retained_generations":2.5}, {"retained_generations":True},
    {"quiet_seconds":float("nan")}, {"interest_seconds":float("inf")},
])
def test_policy_rejects_unbounded_retention_or_cadence(kwargs):
    with pytest.raises(ValueError):
        LayoutPolicy(**kwargs)


def test_source_error_parks_until_command(tmp_path, engine):
    source = Source()
    calls = []
    def broken():
        calls.append(1)
        raise OSError("source unavailable")
    c = LayoutCoordinator(cache_directory=tmp_path / "cache", execution_directory=tmp_path / "execution",
                          command=engine, native_identity="test", snapshot=source.snapshot,
                          revisions=broken, policy=LayoutPolicy(poll_seconds=.005))
    c.activate("test")
    try:
        deadline = time.monotonic() + 3
        while c.read()["status"] != "error" and time.monotonic() < deadline:
            time.sleep(.005)
        time.sleep(.05)
        assert calls == [1]
        c.revisions = source.revisions
        c.retry()
        while c.read()["generation"] is None and time.monotonic() < deadline:
            time.sleep(.01)
        assert c.read()["generation"] == "1", c.read()
    finally:
        c.close()


def test_recompute_survives_failed_admission_and_parks_until_retry(setup, tmp_path, engine, monkeypatch):
    old, source, clock = setup
    previous = settle(old, clock)
    old.close()
    c = LayoutCoordinator(cache_directory=old.cache.directory, execution_directory=tmp_path / "execution",
                          command=engine, native_identity="test", snapshot=source.snapshot,
                          revisions=source.revisions, policy=LayoutPolicy(poll_seconds=.005))
    acquire = c.gate.try_acquire
    calls = []
    def unavailable():
        calls.append(1)
        raise OSError("admission unavailable")
    monkeypatch.setattr(c.gate, "try_acquire", unavailable)
    c.recompute("test")
    try:
        deadline = time.monotonic() + 5
        while c.read()["status"] != "error" and time.monotonic() < deadline:
            time.sleep(.005)
        assert c.read()["status"] == "error", c.read()
        assert not c.read()["updating"]
        assert c.read()["geometry"] == previous["geometry"]
        time.sleep(.05)
        assert calls == [1]
        assert c._pending.fresh
        monkeypatch.setattr(c.gate, "try_acquire", acquire)
        source.value = 2
        c.retry()
        while c.read()["generation"] != "2" and time.monotonic() < deadline:
            time.sleep(.01)
        assert c.read()["status"] == "ready", c.read()
        assert c.read()["scene"]["nodes"][0]["id"] == "node-2"
        runs = [json.loads(line) for line in (tmp_path / "runs.jsonl").read_text().splitlines()]
        assert runs[-1]["previous"] is None
    finally:
        c.close()
        if c._process is not None:
            c._process.wait(timeout=10)


@pytest.mark.parametrize("action", ["activate", "retry", "recompute", "invalidate"])
def test_waking_parked_fresh_command_reports_updating_before_worker_runs(setup, tmp_path, action):
    c, source, clock = setup
    previous = settle(c, clock)
    c._pending.invalidate(clock[0], immediate=True, fresh=True)
    c._parked = True
    c._publish("error", "admission unavailable")
    assert not c.read()["updating"]
    command = getattr(c, action)
    if action in ("activate", "recompute"):
        command("test")
    else:
        command()
    # The fixture's worker is a no-op: only the command can change this read.
    response = c.read()
    assert response["updating"]
    assert response["geometry"] == previous["geometry"]
    assert c._pending.fresh
    source.value = 2
    result = settle(c, clock, launches=2)
    assert result["scene"]["nodes"][0]["id"] == "node-2"
    runs = [json.loads(line) for line in (tmp_path / "runs.jsonl").read_text().splitlines()]
    assert runs[-1]["previous"] is None


def test_shared_queue_gives_other_project_turn_before_followup(setup, tmp_path, engine):
    a, source, clock = setup
    (tmp_path / "delay").write_text("0.1")
    a._tick()
    other = Source()
    other.value = 50
    b = LayoutCoordinator(cache_directory=tmp_path / "other-cache", execution_directory=tmp_path / "execution",
                          command=engine, native_identity="test", snapshot=other.snapshot,
                          revisions=other.revisions, clock=lambda:clock[0],
                          policy=LayoutPolicy(quiet_seconds=0))
    b._claim()
    b._interest["test"] = 100000
    b._pending.invalidate(clock[0], immediate=True)
    b._tick()
    source.value = 2
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            clock[0] += .01
            a._tick()
            b._tick()
            if a.read()["generation"] == "2" and b.read()["generation"] == "1":
                break
            time.sleep(.01)
        assert a.read()["generation"] == "2"
        assert b.read()["generation"] == "1"
        runs = [json.loads(line) for line in (tmp_path / "runs.jsonl").read_text().splitlines()]
        assert [r["node"] for r in runs] == ["node-1", "node-50", "node-2"]
    finally:
        b.close()
        if b._process is not None:
            b._process.wait(timeout=10)


def test_cold_retry_is_one_initial_launch(tmp_path, engine):
    source = Source()
    (tmp_path / "delay").write_text("0")
    c = LayoutCoordinator(cache_directory=tmp_path / "cache", execution_directory=tmp_path / "execution",
                          command=engine, native_identity="test", snapshot=source.snapshot,
                          revisions=source.revisions, policy=LayoutPolicy(poll_seconds=.005))
    c.activate("test", retry=True)
    try:
        deadline = time.monotonic() + 5
        while c.read()["status"] != "ready" and time.monotonic() < deadline:
            time.sleep(.01)
        assert c.read()["generation"] == "1", c.read()
        time.sleep(.05)
        assert c.read()["counters"]["launches"] == 1
    finally:
        c.close()


def test_source_metadata_checksum_and_file_allocation_bound(setup):
    c, source, clock = setup
    settle(c, clock)
    path = c.cache.source_path(1)
    saved = json.loads(path.read_text())
    saved["source"]["scene"]["nodes"][0]["id"] = "wrong"
    path.write_text(json.dumps(saved))
    with pytest.raises(ValueError, match="checksum"):
        c.cache.load(1)
    saved["source"]["scene"]["nodes"][0]["id"] = "node-1"
    path.write_text(json.dumps(saved))
    with c.cache.result_path(1).open("wb") as result:
        result.truncate((1 << 30) + 1)
    with pytest.raises(ValueError, match="file limit"):
        c.cache.load(1)


@pytest.mark.parametrize("legacy_fingerprint", [False, True])
def test_build_identity_does_not_invalidate_layout_or_incremental_history(setup, tmp_path, engine, legacy_fingerprint):
    old, source, clock = setup
    first = settle(old, clock)
    if legacy_fingerprint:
        saved = dict(old._accepted["source"])
        saved["fingerprint"] = hashlib.sha256(
            (saved["native_identity"] + saved["fingerprint"]).encode("ascii")
        ).hexdigest()
        saved.pop("fingerprint_version")
        old.cache.write_source(1, saved)
    old.close()
    new = LayoutCoordinator(cache_directory=old.cache.directory, execution_directory=tmp_path / "execution",
                            command=engine, native_identity="different-artifact", snapshot=source.snapshot,
                            revisions=source.revisions, clock=lambda: clock[0],
                            policy=LayoutPolicy(quiet_seconds=0))
    new._claim()
    new._interest["test"] = 100000
    new._pending.invalidate(clock[0], immediate=True)
    try:
        unchanged = settle(new, clock, launches=0)
        assert unchanged["generation"] == first["generation"]
        source.value = 2
        result = settle(new, clock, launches=1)
        assert result["status"] == "ready"
        runs = [json.loads(line) for line in (tmp_path / "runs.jsonl").read_text().splitlines()]
        assert [r["previous"] for r in runs] == [None, 1]
    finally:
        new.close()


@pytest.mark.parametrize("damage", [None, "legacy-envelope", "truncated", "wrong-request"])
def test_caller_validates_and_publishes_orphaned_output(setup, damage):
    c, source, clock = setup
    settle(c, clock)
    source.value = 2
    c._tick()
    c._process.wait(timeout=10)
    files = JobFiles.for_generation(c.cache.directory, 2)
    assert files.output.exists()
    if os.name == "posix":
        assert files.output.stat().st_mode & 0o777 == 0o600
    assert not files.result.exists()  # Engine output is never published by C.
    if damage == "legacy-envelope":
        files.output.write_bytes(wrap_generation(files.output.read_bytes()))
    if damage == "truncated":
        files.output.write_bytes(files.output.read_bytes()[:40])
    elif damage == "wrong-request":
        parts = decode_generation(wrap_generation(files.output.read_bytes()))
        parts["request"]["nodes"][0]["id"] = "some-other-request"
        parts["request"] = encode_request(parts["request"])
        from openphysics.layout.transport import encode_display
        parts["display"] = encode_display(parts["display"])
        files.output.write_bytes(unwrap_generation(encode_generation(parts)))
    # Recovery cannot depend on an intact supervisor completion record.
    files.completion.unlink()
    with c.gate.try_acquire(), c.cache.lock.acquire():
        recovered = c.cache.recover(c.cache.state(), c.native_identity)
    valid = damage in (None, "legacy-envelope")
    assert recovered["generation"] == (2 if valid else 1)
    assert files.result.exists() == valid
    if valid and os.name == "posix":
        assert files.result.stat().st_mode & 0o777 == 0o600
    assert not files.output.exists()
    assert not files.previous_work.exists()
    assert c.cache.result_path(1).exists()


def test_incompatible_state_retains_display_but_is_not_resumed(setup, tmp_path):
    c, source, clock = setup
    settle(c, clock)
    parts = decode_generation(c.cache.result_path(1).read_bytes())
    parts["checkpoint"] = b"OPCACHE2" + (2).to_bytes(4, "little")
    parts["request"] = encode_request(parts["request"])
    from openphysics.layout.transport import encode_display
    parts["display"] = encode_display(parts["display"])
    c.cache.result_path(1).write_bytes(encode_generation(parts))
    c._accepted = c.cache.load(1)
    assert not c._accepted["resumable"]
    source.value = 2
    result = settle(c, clock, launches=2)
    assert result["status"] == "ready"
    runs = [json.loads(line) for line in (tmp_path / "runs.jsonl").read_text().splitlines()]
    assert runs[-1]["previous"] is None


def test_relative_cache_directory_recovers_work_output(setup, monkeypatch):
    from openphysics.layout.cache import LayoutCache
    c, source, clock = setup
    settle(c, clock)
    source.value = 2
    c._tick()
    c._process.wait(timeout=10)
    monkeypatch.chdir(c.cache.directory.parent)
    relative = LayoutCache(Path(c.cache.directory.name))
    with c.gate.try_acquire(), relative.lock.acquire():
        recovered = relative.recover(relative.state(), c.native_identity)
    assert recovered["generation"] == 2
    assert relative.result_path(2).read_bytes()[:8] == b"OPGENR02"
