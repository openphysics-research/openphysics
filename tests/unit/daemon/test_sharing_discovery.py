"""The discovery watcher, per sharing.md §Discovery and §Arrival states.

A pass reads every attached origin through the process's one handle per origin,
records what it classified, and bumps `sharing_checkpoints` once for each origin
whose classification changed — a new checkpoint, or an arrival state advanced by
the settle rule or by an object arriving — and `sharing_origins` when a bound
folder starts or stops holding its origin. The clock the settle rule reads is
`discovery.utc_now`, which these tests drive.
"""

from __future__ import annotations

import asyncio
import contextlib
import lzma
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from openphysics import daemon
from openphysics import sharing_surface
from openphysics.errors import InstallInProgressError
from openphysics.logging import read_log_records
from openphysics.sharing import bookkeeping, discovery, operations
from openphysics.sharing.canonical import object_hash

from sharing_fixtures import (
    Workspace,
    create_origin,
    object_payload,
    handle,
    workspace,
    write_checkpoint,
    write_object_bytes,
)


_T0 = datetime(2026, 9, 27, 10, 0, 0, tzinfo=UTC)


def _at(seconds: int) -> str:
    return (_T0 + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture()
def ws(tmp_path: Path) -> Workspace:
    return workspace(tmp_path / "project")


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    now = {"seconds": 0}
    monkeypatch.setattr(discovery, "utc_now", lambda: _at(now["seconds"]))
    return now


def _states(ws: Workspace, origin_id: str) -> dict[str, str]:
    body = ws.client.get(f"/sharing/origins/{origin_id}/checkpoints").json()
    return {row["checkpoint_id"]: row["arrival"] for row in body["checkpoints"]}


def test_an_arriving_checkpoint_completes_when_its_object_arrives(
    ws: Workspace, tmp_path: Path, clock: dict[str, int]
) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    checkpoint_id = write_checkpoint(
        handle(folder),
        name="Bob",
        created_at="2026-09-27T09:00:00Z",
        token="bob-1",
        write_objects=False,
    )

    first = ws.backend.sharing_discovery_pass()
    assert first.checkpoints_changed == (origin_id,)
    assert ws.revision("sharing_checkpoints") == 1
    assert _states(ws, origin_id) == {checkpoint_id: "arriving"}

    clock["seconds"] = 10
    quiet = ws.backend.sharing_discovery_pass()
    assert quiet.checkpoints_changed == ()
    assert ws.revision("sharing_checkpoints") == 1

    handle(folder).write_object(object_payload("bob-1"))
    clock["seconds"] = 20
    arrived = ws.backend.sharing_discovery_pass()
    assert arrived.checkpoints_changed == (origin_id,)
    assert ws.revision("sharing_checkpoints") == 2
    assert _states(ws, origin_id) == {checkpoint_id: "complete"}

    clock["seconds"] = 30
    ws.backend.sharing_discovery_pass()
    assert ws.revision("sharing_checkpoints") == 2


def test_a_checkpoint_complete_with_the_warning_is_announced_and_listed_with_it(
    ws: Workspace, tmp_path: Path, clock: dict[str, int]
) -> None:
    """A database replaced by one well-formed under another hash settles into
    `complete` with `database_modified`: the pass that finds it so bumps
    `sharing_checkpoints`, as any advance of the arrival state does, and the
    listing carries the warning with its text. `complete` is sticky, so the
    warning stays and no later pass announces anything until the bytes the
    manifest names are written back, which clears it and is announced."""
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    origin = handle(folder)
    checkpoint_id = write_checkpoint(
        origin,
        name="Bob",
        created_at="2026-09-27T09:00:00Z",
        token="bob-1",
        write_objects=False,
    )
    ws.backend.sharing_discovery_pass()
    assert ws.revision("sharing_checkpoints") == 1

    def row() -> dict[str, Any]:
        (only,) = ws.client.get(f"/sharing/origins/{origin_id}/checkpoints").json()[
            "checkpoints"
        ]
        return only

    path = origin.database_path(checkpoint_id)
    published = path.read_bytes()
    path.write_bytes(lzma.compress(lzma.decompress(published), preset=1))
    origin.write_object(object_payload("bob-1"))
    clock["seconds"] = 10
    assert ws.backend.sharing_discovery_pass().checkpoints_changed == ()
    assert (row()["arrival"], row()["database_modified"]) == ("arriving", False)
    assert row()["database_warning"] is None

    clock["seconds"] = 10 + discovery._ARRIVAL_SETTLE_SECONDS
    assert ws.backend.sharing_discovery_pass().checkpoints_changed == (origin_id,)
    assert ws.revision("sharing_checkpoints") == 2
    assert (row()["arrival"], row()["database_modified"]) == ("complete", True)
    assert row()["database_warning"] == operations.database_warning(checkpoint_id)

    for seconds in (20, 30, 40):
        clock["seconds"] = seconds + discovery._ARRIVAL_SETTLE_SECONDS
        assert ws.backend.sharing_discovery_pass().checkpoints_changed == ()
    assert ws.revision("sharing_checkpoints") == 2
    assert row()["database_modified"] is True

    # A listing can settle another modified file before the next watcher pass.
    # Both observed rows are complete and warned, but readers need fresh bytes.
    path.write_bytes(lzma.compress(lzma.decompress(published), preset=2))
    clock["seconds"] = 50 + discovery._ARRIVAL_SETTLE_SECONDS
    assert row()["arrival"] == "arriving"
    clock["seconds"] += discovery._ARRIVAL_SETTLE_SECONDS
    assert (row()["arrival"], row()["database_modified"]) == ("complete", True)
    assert ws.backend.sharing_discovery_pass().checkpoints_changed == (origin_id,)
    assert ws.revision("sharing_checkpoints") == 3

    # The bytes the manifest names, written back, clear the warning; the pass
    # that finds it cleared announces it, as any reclassification is announced.
    path.write_bytes(published)
    clock["seconds"] = 70 + 2 * discovery._ARRIVAL_SETTLE_SECONDS
    assert ws.backend.sharing_discovery_pass().checkpoints_changed == (origin_id,)
    assert ws.revision("sharing_checkpoints") == 4
    assert (row()["arrival"], row()["database_modified"]) == ("complete", False)
    assert row()["database_warning"] is None
    clock["seconds"] = 80 + 2 * discovery._ARRIVAL_SETTLE_SECONDS
    assert ws.backend.sharing_discovery_pass().checkpoints_changed == ()
    assert ws.revision("sharing_checkpoints") == 4


def test_a_wrong_digest_that_holds_still_settles_into_invalid(
    ws: Workspace, tmp_path: Path, clock: dict[str, int]
) -> None:
    """The settle rule on the watcher's own passes: a wrong digest keeps the
    checkpoint `arriving` until its signature has held for the window, then the
    pass that reaches it reports `invalid` — one bump for that change alone."""
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    origin = handle(folder)
    checkpoint_id = write_checkpoint(
        origin,
        name="Bob",
        created_at="2026-09-27T09:00:00Z",
        token="bob-1",
        write_objects=False,
    )
    write_object_bytes(origin, object_hash(object_payload("bob-1")), b"torn")

    ws.backend.sharing_discovery_pass()
    assert ws.revision("sharing_checkpoints") == 1
    assert _states(ws, origin_id) == {checkpoint_id: "arriving"}

    for seconds in (10, 20, discovery._ARRIVAL_SETTLE_SECONDS - 1):
        clock["seconds"] = seconds
        ws.backend.sharing_discovery_pass()
        assert ws.revision("sharing_checkpoints") == 1, seconds

    clock["seconds"] = discovery._ARRIVAL_SETTLE_SECONDS
    settled = ws.backend.sharing_discovery_pass()
    assert settled.checkpoints_changed == (origin_id,)
    assert ws.revision("sharing_checkpoints") == 2
    assert _states(ws, origin_id) == {checkpoint_id: "invalid"}

    clock["seconds"] = discovery._ARRIVAL_SETTLE_SECONDS + 10
    ws.backend.sharing_discovery_pass()
    assert ws.revision("sharing_checkpoints") == 2


def test_a_moving_wrong_digest_restarts_the_window(
    ws: Workspace, tmp_path: Path, clock: dict[str, int]
) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    origin = handle(folder)
    checkpoint_id = write_checkpoint(
        origin,
        name="Bob",
        created_at="2026-09-27T09:00:00Z",
        token="bob-1",
        write_objects=False,
    )
    digest = object_hash(object_payload("bob-1"))
    write_object_bytes(origin, digest, b"torn")
    ws.backend.sharing_discovery_pass()

    clock["seconds"] = 20
    write_object_bytes(origin, digest, b"still being written")
    ws.backend.sharing_discovery_pass()
    clock["seconds"] = discovery._ARRIVAL_SETTLE_SECONDS
    ws.backend.sharing_discovery_pass()
    assert _states(ws, origin_id) == {checkpoint_id: "arriving"}
    assert ws.revision("sharing_checkpoints") == 1


def test_one_bump_per_origin_that_changed(
    ws: Workspace, tmp_path: Path, clock: dict[str, int]
) -> None:
    group = tmp_path / "group"
    mine = tmp_path / "mine"
    group_id = create_origin(ws, group)
    create_origin(ws, mine, label="Mine")

    write_checkpoint(handle(group), name="Bob", created_at=_at(0), token="bob-1")
    write_checkpoint(handle(group), name="Bob", created_at=_at(1), token="bob-2")
    report = ws.backend.sharing_discovery_pass()
    assert report.checkpoints_changed == (group_id,)
    assert ws.revision("sharing_checkpoints") == 1

    write_checkpoint(handle(mine), name="Ada", created_at=_at(2), token="ada-1")
    write_checkpoint(handle(group), name="Bob", created_at=_at(3), token="bob-3")
    report = ws.backend.sharing_discovery_pass()
    assert len(report.checkpoints_changed) == 2
    assert ws.revision("sharing_checkpoints") == 3


def test_folder_availability_changes_bump_the_origins_revision(
    ws: Workspace, tmp_path: Path
) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    ws.backend.sharing_discovery_pass()
    before = ws.revision("sharing_origins")

    shutil.move(str(folder), str(folder) + "-away")
    report = ws.backend.sharing_discovery_pass()
    assert report.availability_changed == (origin_id,)
    assert ws.revision("sharing_origins") == before + 1
    assert ws.backend.sharing_discovery_pass().availability_changed == ()

    shutil.move(str(folder) + "-away", str(folder))
    assert ws.backend.sharing_discovery_pass().availability_changed == (origin_id,)
    assert ws.revision("sharing_origins") == before + 2


@pytest.mark.parametrize("change", ["a new checkpoint", "the folder gone"])
def test_a_pass_whose_write_fails_leaves_its_change_for_the_next_pass(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """The watcher's record is what the row's revisions carry: a pass whose
    write raises records nothing, so the next pass observes the change again,
    bumps for it, and the arrival reaches the attention list."""
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    ws.backend.sharing_discovery_pass()
    checkpoints, origins = ws.revision("sharing_checkpoints"), ws.revision("sharing_origins")
    if change == "a new checkpoint":
        write_checkpoint(handle(folder), name="Bob", created_at=_at(0), token="bob-1")
    else:
        shutil.move(str(folder), str(folder) + "-away")
    write = ws.store.note_sharing_discovery

    def refused(*args: Any, **kwargs: Any) -> None:
        raise InstallInProgressError("an install holds the marker")

    monkeypatch.setattr(ws.store, "note_sharing_discovery", refused)
    with pytest.raises(InstallInProgressError):
        ws.backend.sharing_discovery_pass()
    monkeypatch.setattr(ws.store, "note_sharing_discovery", write)

    report = ws.backend.sharing_discovery_pass()

    if change == "a new checkpoint":
        assert report == sharing_surface.DiscoveryReport(checkpoints_changed=(origin_id,))
        assert ws.revision("sharing_checkpoints") == checkpoints + 1
        assert [
            item["meta"]["collaborator_name"]
            for item in ws.backend.get_attention()["items"]
            if item["type"] == "sharing_arrival"
        ] == ["Bob"]
    else:
        assert report == sharing_surface.DiscoveryReport(availability_changed=(origin_id,))
        assert ws.revision("sharing_origins") == origins + 1


def test_a_folder_gone_during_a_pass_is_one_change_of_availability(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder that stops holding the origin while a pass scans it reads as
    gone, not as its checkpoints and notes gone from a folder still there."""
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    write_checkpoint(
        handle(folder), name="Bob", created_at=_at(0), token="bob-1", write_objects=False
    )
    ws.backend.sharing_discovery_pass()
    checkpoints = ws.revision("sharing_checkpoints")
    origin = bookkeeping.open_origin(ws.store, origin_id)
    listing = origin.list_checkpoint_ids

    def gone_after_the_listing() -> tuple[str, ...]:
        listed = listing()
        shutil.move(str(folder), str(folder) + "-away")
        return listed

    monkeypatch.setattr(origin, "list_checkpoint_ids", gone_after_the_listing)
    gone = ws.backend.sharing_discovery_pass()
    monkeypatch.setattr(origin, "list_checkpoint_ids", listing)
    assert gone == sharing_surface.DiscoveryReport(availability_changed=(origin_id,))

    shutil.move(str(folder) + "-away", str(folder))
    back = ws.backend.sharing_discovery_pass()

    assert back == sharing_surface.DiscoveryReport(availability_changed=(origin_id,))
    assert ws.revision("sharing_checkpoints") == checkpoints


def test_last_seen_is_written_only_by_a_pass_that_writes_anyway(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row is stamped on the first read of a process, on a change, and when
    the folder stops holding the origin (with the last read that reached it);
    the origin listing answers the watcher's own last read in between."""
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    notes: list[dict[str, Any]] = []
    real = ws.store.note_sharing_discovery

    def _note(target: str, **kwargs: Any) -> None:
        notes.append({"origin_id": target, **kwargs})
        real(target, **kwargs)

    monkeypatch.setattr(ws.store, "note_sharing_discovery", _note)
    reads = iter(["2026-09-27T10:00:00Z", "2026-09-27T10:00:10Z",
                  "2026-09-27T10:00:20Z", "2026-09-27T10:00:30Z"])
    monkeypatch.setattr(sharing_surface, "utc_now", lambda: next(reads))

    ws.backend.sharing_discovery_pass()
    assert [note["seen_at"] for note in notes] == ["2026-09-27T10:00:00Z"]

    ws.backend.sharing_discovery_pass()
    assert len(notes) == 1, "a quiet pass writes nothing"
    assert ws.store.get_sharing_origin(origin_id)["last_seen_at"] == "2026-09-27T10:00:00Z"
    [row] = ws.client.get("/sharing/origins").json()
    assert row["last_seen_at"] == "2026-09-27T10:00:10Z", "answered from the watcher"

    write_checkpoint(handle(folder), name="Bob", created_at=_at(0), token="bob-1")
    ws.backend.sharing_discovery_pass()
    assert notes[-1]["seen_at"] == "2026-09-27T10:00:20Z"
    assert notes[-1]["checkpoints"] is True

    shutil.move(str(folder), str(folder) + "-away")
    ws.backend.sharing_discovery_pass()
    assert notes[-1] == {
        "origin_id": origin_id,
        "seen_at": "2026-09-27T10:00:20Z",
        "checkpoints": False,
        "availability": True,
    }
    assert ws.store.get_sharing_origin(origin_id)["last_seen_at"] == "2026-09-27T10:00:20Z"


def test_a_quiet_pass_leaves_the_database_files_untouched(
    ws: Workspace, tmp_path: Path
) -> None:
    """Nothing reaches the SSE loop's file signature from a pass that observed
    nothing, so an idle origin raises no `state_changed` and no idle loop
    leaves its back-off."""
    folder = tmp_path / "group"
    create_origin(ws, folder)
    write_checkpoint(handle(folder), name="Bob", created_at=_at(0), token="bob-1")
    ws.backend.sharing_discovery_pass()
    before = daemon._state_signature(ws.backend)
    for _ in range(3):
        assert ws.backend.sharing_discovery_pass() == sharing_surface.DiscoveryReport()
    assert daemon._state_signature(ws.backend) == before


def test_the_watcher_and_the_library_share_one_handle_per_origin(
    ws: Workspace, tmp_path: Path, clock: dict[str, int]
) -> None:
    """What the watcher settles, an operation opening the origin through
    `open_origin` sees: a wrong digest the passes settled reads `invalid` to a
    materialization, not `arriving`."""
    from openphysics.errors import CheckpointInvalidError
    from openphysics.sharing import bookkeeping
    from openphysics.sharing.materialize import materialize

    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    origin = handle(folder)
    checkpoint_id = write_checkpoint(
        origin, name="Bob", created_at=_at(0), token="bob-1", write_objects=False
    )
    write_object_bytes(origin, object_hash(object_payload("bob-1")), b"torn")
    ws.backend.sharing_discovery_pass()
    clock["seconds"] = discovery._ARRIVAL_SETTLE_SECONDS
    ws.backend.sharing_discovery_pass()

    opened = bookkeeping.open_origin(ws.store, origin_id)
    assert opened is bookkeeping.open_origin(ws.store, origin_id)
    with pytest.raises(CheckpointInvalidError):
        materialize(opened, checkpoint_id, ws.backend.paths)

    moved = tmp_path / "moved"
    shutil.copytree(folder, moved)
    ws.store.bind_sharing_origin_folder(origin_id, str(moved))
    rebound = bookkeeping.open_origin(ws.store, origin_id)
    assert rebound is not opened and rebound.root == moved
    ws.client.post(f"/sharing/origins/{origin_id}/detach")
    assert not [key for key in bookkeeping._HANDLES if key[0] == origin_id]


def _minutes(clock: dict[str, int]) -> Any:
    return lambda: (_T0 + timedelta(minutes=clock["minutes"])).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def test_the_row_lags_the_reads_by_at_most_the_bound_across_a_restart(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Thirty quiet passes a minute apart: the row is written every ten minutes
    of reads, so the MCP process and a restarted daemon that finds the folder
    gone answer a time at most ten minutes behind the last read."""
    from openphysics.service import BackendService

    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    clock = {"minutes": 0}
    monkeypatch.setattr(sharing_surface, "utc_now", _minutes(clock))
    for minute in range(30):
        clock["minutes"] = minute
        ws.backend.sharing_discovery_pass()

    [row] = ws.client.get("/sharing/origins").json()
    assert row["last_seen_at"] == "2026-09-27T10:29:00Z"
    assert ws.store.get_sharing_origin(origin_id)["last_seen_at"] == "2026-09-27T10:20:00Z"

    mcp = BackendService(ws.backend.paths.root, process="mcp")
    [answered] = mcp.sharing_origins()
    assert answered["last_seen_at"] == "2026-09-27T10:20:00Z"

    shutil.move(str(folder), str(folder) + "-away")
    restarted = BackendService(ws.backend.paths.root, process="daemon")
    restarted.sharing_discovery_pass()
    [after] = restarted.sharing_origins()
    assert after["available"] is False
    assert after["last_seen_at"] == "2026-09-27T10:20:00Z"


def test_a_clean_stop_writes_the_last_read(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    clock = {"minutes": 0}
    monkeypatch.setattr(sharing_surface, "utc_now", _minutes(clock))
    ws.backend.sharing_discovery_pass()
    clock["minutes"] = 7
    ws.backend.sharing_discovery_pass()
    assert ws.store.get_sharing_origin(origin_id)["last_seen_at"] == "2026-09-27T10:00:00Z"

    daemon._sharing_flush_seen(ws.backend)

    assert ws.store.get_sharing_origin(origin_id)["last_seen_at"] == "2026-09-27T10:07:00Z"
    before = daemon._state_signature(ws.backend)
    daemon._sharing_flush_seen(ws.backend)
    assert daemon._state_signature(ws.backend) == before, "nothing left to write"


@pytest.mark.asyncio
async def test_the_daemons_lifespan_writes_the_last_reads_as_it_stops(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    clock = {"minutes": 0}
    monkeypatch.setattr(sharing_surface, "utc_now", _minutes(clock))

    async def _no_startup(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(daemon, "_startup_derivations", _no_startup)
    monkeypatch.setattr(ws.backend, "wait_for_readiness_refresh", lambda: None)
    app = daemon.create_app(service=ws.backend)
    context = app.router.lifespan_context(app)
    await context.__aenter__()
    try:
        for _ in range(400):
            if ws.store.get_sharing_origin(origin_id)["last_seen_at"]:
                break
            await asyncio.sleep(0.01)
        assert ws.store.get_sharing_origin(origin_id)["last_seen_at"] == "2026-09-27T10:00:00Z"
        clock["minutes"] = 4
        await asyncio.to_thread(ws.backend.sharing_discovery_pass)
        assert ws.store.get_sharing_origin(origin_id)["last_seen_at"] == "2026-09-27T10:00:00Z"
    finally:
        await context.__aexit__(None, None, None)

    assert ws.store.get_sharing_origin(origin_id)["last_seen_at"] == "2026-09-27T10:04:00Z"


def test_a_detach_and_reattach_between_passes_stamps_the_new_row(
    ws: Workspace, tmp_path: Path
) -> None:
    """The re-attached origin's row starts with no `last_seen_at`; the next pass
    reads the folder as a first read, not as a quiet one."""
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    ws.backend.sharing_discovery_pass()
    ws.client.post(f"/sharing/origins/{origin_id}/detach")
    assert ws.client.post("/sharing/origins/attach", json={"folder": str(folder)}).json()["ok"]
    assert ws.store.get_sharing_origin(origin_id)["last_seen_at"] is None

    ws.backend.sharing_discovery_pass()

    assert ws.store.get_sharing_origin(origin_id)["last_seen_at"] is not None


def test_two_folder_bindings_of_one_origin_keep_a_handle_each(tmp_path: Path) -> None:
    """Two workspaces in one process binding one origin to two copies of its
    folder do not replace each other's handle."""
    from openphysics.sharing import bookkeeping

    first = workspace(tmp_path / "first")
    second = workspace(tmp_path / "second")
    folder = tmp_path / "group"
    origin_id = create_origin(first, folder)
    copy = tmp_path / "copy"
    shutil.copytree(folder, copy)
    assert second.client.post("/sharing/origins/attach", json={"folder": str(copy)}).json()["ok"]

    a = bookkeeping.open_origin(first.store, origin_id)
    b = bookkeeping.open_origin(second.store, origin_id)
    assert (a.root, b.root) == (folder, copy)
    assert bookkeeping.open_origin(first.store, origin_id) is a
    assert bookkeeping.open_origin(second.store, origin_id) is b


def test_a_detached_origin_leaves_the_watch(ws: Workspace, tmp_path: Path) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    write_checkpoint(handle(folder), name="Bob", created_at=_at(0), token="bob-1")
    ws.backend.sharing_discovery_pass()
    ws.client.post(f"/sharing/origins/{origin_id}/detach")
    before = ws.revision("sharing_checkpoints")
    assert ws.backend.sharing_discovery_pass().checkpoints_changed == ()
    assert ws.revision("sharing_checkpoints") == before
    assert ws.backend.sharing._watch == {}


# --- the loop and the stream -------------------------------------------------


@pytest.mark.asyncio
async def test_the_discovery_loop_passes_before_its_first_sleep_and_logs_failures(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = {"n": 0}

    def flaky(_backend: Any) -> None:
        calls["n"] += 1
        if calls["n"] <= 2:
            raise OSError("origin folder vanished mid-read")

    monkeypatch.setattr(daemon, "_sharing_discovery_once", flaky)
    monkeypatch.setattr(daemon, "_SHARING_DISCOVERY_INTERVAL_SECONDS", 0.005)
    task = asyncio.create_task(daemon._sharing_discovery_loop(ws.backend))
    for _ in range(400):
        await asyncio.sleep(0.005)
        if calls["n"] >= 4:
            break
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    events = [record["event"] for record in read_log_records(ws.backend.paths)]
    assert events.count("sharing_discovery_failed") == 1
    assert events.count("sharing_discovery_recovered") == 1


#: The two lines a local failure that lasts leaves in the daemon's log.
_LOCAL_EVENTS = ("sharing_local_failure", "sharing_local_failure_recovered")


def _local_lines(ws: Workspace) -> list[dict[str, Any]]:
    return [
        record for record in read_log_records(ws.backend.paths)
        if record["event"] in _LOCAL_EVENTS
    ]


async def _driven(ws: Workspace, monkeypatch: pytest.MonkeyPatch, steps: list[Any]) -> list[int]:
    """The discovery loop over ``steps``, one pass each, in order: a step is a
    report the pass answers, ``None`` for a pass that answers none, an
    exception the pass raises, or a function, which is called and then the
    real pass answers. Answers, for each step, how many of the two lines the
    log holds once the loop has taken it."""
    seen: list[int] = []
    real = daemon._sharing_discovery_once

    def once(backend: Any) -> Any:
        seen.append(len(_local_lines(ws)))
        if len(seen) > len(steps):
            return None
        step = steps[len(seen) - 1]
        if isinstance(step, BaseException):
            raise step
        if callable(step):
            step()
            return real(backend)
        return step

    monkeypatch.setattr(daemon, "_sharing_discovery_once", once)
    monkeypatch.setattr(daemon, "_SHARING_DISCOVERY_INTERVAL_SECONDS", 0.005)
    task = asyncio.create_task(daemon._sharing_discovery_loop(ws.backend))
    for _ in range(2000):
        await asyncio.sleep(0.005)
        if len(seen) > len(steps):
            break
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert len(seen) > len(steps)
    return seen[1 : len(steps) + 1]


@pytest.mark.asyncio
async def test_a_local_failure_that_lasts_is_logged_once_and_its_end_once(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The loop, driven pass by pass: a report naming an origin with a local
    failure logs one warning with the origin's id and the detail, and a second
    such report none; a pass that raises and one that answers no report log
    neither and keep what was logged; the first report that no longer names
    the origin logs its end once, with the origin's id, and a further pass
    none."""
    report = sharing_surface.DiscoveryReport
    failing = report(local_failures=(("origin-0123456789abcdef", "the reason"),))
    counts = await _driven(
        ws,
        monkeypatch,
        [failing, failing, RuntimeError("the pass failed"), None, failing, report(), report()],
    )

    assert counts == [1, 1, 1, 1, 1, 2, 2]
    warning, recovered = _local_lines(ws)
    assert (warning["level"], warning["component"], warning["event"]) == (
        "warning", "daemon", "sharing_local_failure"
    )
    assert warning["message"] == (
        "A local failure keeps checkpoints of a sharing origin from being read on this "
        "machine; they are listed as arriving until it clears."
    )
    assert warning["context"] == {"origin_id": "origin-0123456789abcdef", "detail": "the reason"}
    assert (recovered["level"], recovered["component"], recovered["event"]) == (
        "info", "daemon", "sharing_local_failure_recovered"
    )
    assert recovered["message"] == (
        "The local failure that kept a sharing origin's checkpoints from being read is "
        "no longer met."
    )
    assert recovered["context"] == {"origin_id": "origin-0123456789abcdef"}


@pytest.mark.asyncio
async def test_each_origin_that_meets_a_local_failure_is_logged_once_and_its_end_once(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two origins named by one report log one warning each, whatever their
    details; the report that stops naming one logs that one's end alone, and
    the next, that names neither, the other's."""
    a, b = "origin-0123456789abcdef", "origin-fedcba9876543210"
    report = sharing_surface.DiscoveryReport
    counts = await _driven(
        ws,
        monkeypatch,
        [
            report(local_failures=((a, "one"), (b, "two"))),
            report(local_failures=((a, "one, in other words"), (b, "two"))),
            report(local_failures=((b, "two"),)),
            report(),
        ],
    )

    assert counts == [2, 2, 3, 4]
    assert [(line["event"], line["context"]["origin_id"]) for line in _local_lines(ws)] == [
        ("sharing_local_failure", a),
        ("sharing_local_failure", b),
        ("sharing_local_failure_recovered", a),
        ("sharing_local_failure_recovered", b),
    ]


@pytest.mark.asyncio
async def test_a_pass_that_answers_no_report_keeps_what_was_logged(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A report naming an origin, a pass that answers no report, then a report
    naming none: the end is logged at the third pass, once."""
    report = sharing_surface.DiscoveryReport
    failing = report(local_failures=(("origin-0123456789abcdef", "the reason"),))

    counts = await _driven(ws, monkeypatch, [failing, None, report(), report()])

    assert counts == [1, 1, 2, 2]
    assert [line["event"] for line in _local_lines(ws)] == list(_LOCAL_EVENTS)


@pytest.mark.asyncio
async def test_an_origin_detached_and_one_whose_folder_went_log_their_end_once_each(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Over the real pass, a checkpoint of each of two origins meeting a local
    failure: one origin detached and the other's folder moved away, the next
    pass logs one end line for each; the folder back with the cause still
    there, a second warning for it."""
    import errno

    first, a, b = _two_origins(ws, tmp_path)
    write_checkpoint(handle(first), name="Ada", created_at=_at(2), token="a2")
    second, away = tmp_path / "b", tmp_path / "b-away"

    def full(_origin: Any) -> Path:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(discovery, "_scratch_directory", full)

    def leave() -> None:
        assert ws.client.post(f"/sharing/origins/{a}/detach").status_code == 200
        second.rename(away)

    counts = await _driven(
        ws, monkeypatch, [lambda: None, leave, lambda: away.rename(second)]
    )

    assert counts == [2, 4, 5]
    assert [(line["event"], line["context"]["origin_id"]) for line in _local_lines(ws)] == [
        ("sharing_local_failure", a),
        ("sharing_local_failure", b),
        *sorted([
            ("sharing_local_failure_recovered", a),
            ("sharing_local_failure_recovered", b),
        ]),
        ("sharing_local_failure", b),
    ]


@pytest.mark.asyncio
async def test_a_logger_that_raises_does_not_end_the_discovery_loop(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def raising(*args: Any, **kwargs: Any) -> bool:
        raise OSError("the log cannot be written")

    monkeypatch.setattr(ws.backend.logger, "degraded", raising)
    monkeypatch.setattr(ws.backend.logger, "recovered", raising)
    report = sharing_surface.DiscoveryReport
    failing = report(local_failures=(("origin-0123456789abcdef", "the reason"),))

    counts = await _driven(ws, monkeypatch, [failing, report(), failing, report()])

    assert counts == [0, 0, 0, 0]


def test_a_pass_over_two_origins_reports_the_one_whose_checkpoint_met_a_local_failure(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Origin B's two new checkpoints each meet a local failure, A's checkpoint
    none: the report names B alone, with the detail of the first of its
    checkpoints in the scan's order; the next pass, the cause gone, names
    none."""
    import errno

    first, a, b = _two_origins(ws, tmp_path)
    second = tmp_path / "b"
    write_checkpoint(handle(second), name="Bob", created_at=_at(2), token="b2")
    real = discovery._scratch_directory
    failures = iter(
        [
            OSError(errno.ENOSPC, "No space left on device"),
            OSError(errno.EDQUOT, "Disk quota exceeded"),
        ]
    )

    def scratch(origin: Any) -> Path:
        if origin.root == second:
            raise next(failures)
        return real(origin)

    with monkeypatch.context() as patch:
        patch.setattr(discovery, "_scratch_directory", scratch)
        report = ws.backend.sharing_discovery_pass()

    cache = ws.backend.paths.openphysics_dir / "sharing" / "cache" / b
    assert report.local_failures == (
        (
            b,
            "the checkpoint could not be read on this machine: [Errno 28] No space left "
            f"on device (local copy in {cache})",
        ),
    )
    assert ws.backend.sharing_discovery_pass().local_failures == ()


def test_the_discovery_once_is_gated_on_initialization(tmp_path: Path) -> None:
    from openphysics.service import BackendService

    root = tmp_path / "bare"
    root.mkdir()
    backend = BackendService(root)
    daemon._sharing_discovery_once(backend)
    assert backend._sharing is None


class _ConnectedRequest:
    async def is_disconnected(self) -> bool:
        return False


@pytest.mark.asyncio
async def test_each_change_reaches_the_stream_as_its_own_event_once(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Attach, a scope selection, a discovery pass that sees a new checkpoint,
    and a detach each land one frame of their own event, in the order made."""
    folder = tmp_path / "group"
    actions = {
        3: lambda: create_origin(ws, folder),
        6: lambda: ws.client.post(
            f"/sharing/origins/{_origin_id(ws)}/scope", json={"scope": []}
        ),
        9: lambda: (
            write_checkpoint(handle(folder), name="Bob", created_at=_at(0), token="b1"),
            ws.backend.sharing_discovery_pass(),
        ),
        12: lambda: ws.client.post(f"/sharing/origins/{_origin_id(ws)}/detach"),
    }
    ticks = {"n": 0}

    async def _fake_wait(waiter: Any, **kwargs: Any) -> bool:
        ticks["n"] += 1
        action = actions.get(ticks["n"])
        if action is not None:
            await asyncio.to_thread(action)
        await asyncio.sleep(0)
        return True

    monkeypatch.setattr(daemon, "_wait_for_tick", _fake_wait)
    app = daemon.create_app(service=ws.backend)
    endpoint = next(
        route.endpoint for route in app.routes if getattr(route, "path", None) == "/events"
    )
    frames_iter = (await endpoint(_ConnectedRequest())).body_iterator.__aiter__()
    frames: list[str] = []
    try:
        for _ in range(20):
            frames.append(await asyncio.wait_for(frames_iter.__anext__(), timeout=10))
    finally:
        with contextlib.suppress(Exception):
            await frames_iter.aclose()

    names = [frame.splitlines()[0].removeprefix("event: ") for frame in frames]
    sharing = [name for name in names if name.startswith("sharing_")]
    assert sharing == [
        "sharing_origins_changed",
        "sharing_draft_changed",
        "sharing_draft_changed",
        "sharing_checkpoints_changed",
        "sharing_origins_changed",
        "sharing_draft_changed",
    ], names


def _origin_id(ws: Workspace) -> str:
    return ws.backend.sharing_origins()[0]["origin_id"]


def _two_origins(ws: Workspace, tmp_path: Path) -> tuple[Path, str, str]:
    """Origins "A" and "B", in that list order, read once: A holds a complete
    checkpoint, so a pass reads its header; B gains a checkpoint after."""
    first, second = tmp_path / "a", tmp_path / "b"
    a = create_origin(ws, first, label="A")
    b = create_origin(ws, second, label="B")
    assert [row["origin_id"] for row in ws.store.list_sharing_origins()] == [a, b]
    write_checkpoint(handle(first), name="Ada", created_at=_at(0), token="a1")
    ws.backend.sharing_discovery_pass()
    write_checkpoint(handle(second), name="Bob", created_at=_at(1), token="b1")
    return first, a, b


@pytest.mark.parametrize("change", ["the folder goes", "the origin file turns malformed"])
def test_an_origin_lost_during_its_header_reads_is_unavailable_and_the_pass_goes_on(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """The header reads are part of the origin's read: A's folder going, or
    its origin file turning malformed, while the pass reads A's headers is a
    change of A's availability, and B is recorded in the same pass."""
    first, a, b = _two_origins(ws, tmp_path)
    surface = ws.backend.sharing
    real = surface._header
    done: list[str] = []

    def header(origin: Any, checkpoint_id: str) -> Any:
        if origin.root == first and not done:
            done.append(checkpoint_id)
            if change == "the folder goes":
                shutil.move(str(first), str(first) + "-away")
            else:
                (first / "openphysics-origin.json").write_bytes(b"{not json")
        return real(origin, checkpoint_id)

    monkeypatch.setattr(surface, "_header", header)
    checkpoints, origins = ws.revision("sharing_checkpoints"), ws.revision("sharing_origins")

    report = ws.backend.sharing_discovery_pass()

    assert done
    assert report.availability_changed == (a,)
    assert report.checkpoints_changed == (b,)
    assert ws.revision("sharing_origins") == origins + 1
    assert ws.revision("sharing_checkpoints") == checkpoints + 1
    assert set(surface._watch[b].states.values()) == {"complete"}
    assert surface._watch[a].available is False


def test_a_failure_of_one_origins_read_is_raised_once_every_origin_is_read(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An exception of no kind the pass reads as a folder gone, from A's read:
    B is recorded in the same pass, A's watch record is as it was, and the
    pass raises that exception at its end (sharing.md § Discovery)."""
    import copy

    first, a, b = _two_origins(ws, tmp_path)
    surface = ws.backend.sharing
    kept = copy.deepcopy(surface._watch[a])
    real = sharing_surface.scan_origin

    def scan(origin: Any, **kwargs: Any) -> Any:
        if origin.root == first:
            raise PermissionError(13, "Permission denied", str(first))
        return real(origin, **kwargs)

    monkeypatch.setattr(sharing_surface, "scan_origin", scan)
    checkpoints = ws.revision("sharing_checkpoints")

    with pytest.raises(PermissionError):
        ws.backend.sharing_discovery_pass()

    assert ws.revision("sharing_checkpoints") == checkpoints + 1
    assert set(surface._watch[b].states.values()) == {"complete"}
    assert surface._watch[a] == kept


def test_where_two_origins_reads_fail_the_first_failure_is_raised_and_both_records_stand(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A's read and B's read each fail in a way the pass does not read as a
    folder gone: the pass raises A's failure, the first in its order, and
    each origin's watch record is as it was."""
    import copy

    first, a, b = _two_origins(ws, tmp_path)
    surface = ws.backend.sharing
    kept = {origin_id: copy.deepcopy(surface._watch[origin_id]) for origin_id in (a, b)}

    def scan(origin: Any, **kwargs: Any) -> Any:
        if origin.root == first:
            raise RuntimeError("A's read failed")
        raise ValueError("B's read failed")

    monkeypatch.setattr(sharing_surface, "scan_origin", scan)
    checkpoints, origins = ws.revision("sharing_checkpoints"), ws.revision("sharing_origins")

    with pytest.raises(RuntimeError, match="A's read failed"):
        ws.backend.sharing_discovery_pass()

    assert {origin_id: surface._watch[origin_id] for origin_id in (a, b)} == kept
    assert ws.revision("sharing_checkpoints") == checkpoints
    assert ws.revision("sharing_origins") == origins


@pytest.mark.parametrize("hostile", ["origin_file", "database"])
def test_a_hostile_origin_first_in_order_leaves_the_origins_after_it_reporting(
    ws: Workspace, tmp_path: Path, hostile: str
) -> None:
    """Origin "A", first in list order, holds an origin file nested too deep for
    the decoder, or a checkpoint whose database is not well-formed; the pass
    goes on to "B" and reports its new checkpoint."""
    from sharing_fixtures import NESTED_TOO_DEEP, write_rootless_member_checkpoint

    first, second = tmp_path / "a", tmp_path / "b"
    a = create_origin(ws, first, label="A")
    b = create_origin(ws, second, label="B")
    assert [row["origin_id"] for row in ws.store.list_sharing_origins()] == [a, b]
    ws.backend.sharing_discovery_pass()

    if hostile == "origin_file":
        (first / "openphysics-origin.json").write_bytes(NESTED_TOO_DEEP)
    else:
        write_rootless_member_checkpoint(handle(first), created_at=_at(0))
    fresh = write_checkpoint(handle(second), name="Bob", created_at=_at(1), token="b1")

    report = ws.backend.sharing_discovery_pass()

    assert b in report.checkpoints_changed
    assert _states(ws, b) == {fresh: "complete"}
    if hostile == "origin_file":
        assert report.availability_changed == (a,)
    else:
        assert a in report.checkpoints_changed
        assert set(_states(ws, a).values()) == {"invalid"}
