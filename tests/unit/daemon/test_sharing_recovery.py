"""The daemon's start recovers interrupted sharing operations before it answers
(sharing.md §Recovery, §Publishing Push).

A daemon that stopped with an install in `finishing` and a Push attempt in
`published` leaves both behind; the next daemon's lifespan finishes the install
first — every other store connection waits on its marker — then records the
Push, before the discovery watcher's first pass and before any route answers.
"""

from __future__ import annotations

import errno
import os
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from openphysics import daemon
from openphysics.errors import InstallInProgressError
from openphysics.logging import read_log_records
from openphysics.service import BackendService
from openphysics.sharing import bookkeeping, operations, publish
from openphysics.sharing import install as install_module
from openphysics.sharing.install import build_install_plan, commit_install, stage_install
from openphysics.sharing.publish import prepare_push, publish_attempt
from openphysics.store import _internal as store_internal

from sharing_fixtures import Workspace, create_origin, push, workspace


def _goal_with_node(ws: Workspace, label: str, text: str) -> None:
    target = ws.store.target_create(label=f"G-{label}", deliverables=["a result"], actor="human")
    ws.store.store_node(
        label=label,
        content=text,
        target=target["id"],
        dependencies=[],
        description="a statement",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="human",
    )


def _published_push(ws: Workspace, origin_id: str, monkeypatch: pytest.MonkeyPatch) -> str:
    """A Push stopped after publication and before its step 5: `published`."""
    handle = bookkeeping.open_origin(ws.store, origin_id)
    attempt = prepare_push(
        ws.store,
        ws.backend.paths,
        handle,
        collaborator_name="Ada",
        scope=bookkeeping.read_draft(ws.store, origin_id).scope,
    )

    def stopped(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("the daemon stopped before recording")

    with monkeypatch.context() as patch:
        patch.setattr(publish, "_record", stopped)
        with pytest.raises(RuntimeError, match="stopped before recording"):
            publish_attempt(ws.store, ws.backend.paths, handle, attempt.attempt_id)
    assert ws.store.get_sharing_publish_attempt(attempt.attempt_id)["state"] == "published"
    return attempt.attempt_id


def _finishing_install(ws: Workspace, origin_id: str, checkpoint: str) -> str:
    """A Pull committed and stopped before its replay: the marker in `finishing`,
    held by no living thread."""
    paths = ws.backend.paths
    preview = operations.preview_pull(ws.store, paths, origin_id, checkpoint)
    plan = build_install_plan(
        "pull",
        origin_id,
        preview.materializations[checkpoint],
        preview.plan,
        scope=preview.scope,
    )
    handle = bookkeeping.open_origin(ws.store, origin_id)
    install_id = stage_install(ws.store, paths, handle, plan)
    commit_install(ws.store, paths, install_id)
    ws.store._bind_install_holder(None)
    assert ws.store.get_sharing_install_state()["phase"] == "finishing"
    return install_id


async def _started(root: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, BackendService]:
    """A fresh daemon's lifespan entered over ``root``: what a restart runs."""
    context, backend, _app = await _started_app(root, monkeypatch)
    return context, backend


async def _started_app(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, BackendService, Any]:
    """`_started`, with the app, whose routes a test client then calls."""

    async def _no_startup(*_args: Any, **_kwargs: Any) -> None:
        return None

    backend = BackendService(root, process="daemon")
    monkeypatch.setattr(daemon, "_startup_derivations", _no_startup)
    monkeypatch.setattr(backend, "wait_for_readiness_refresh", lambda: None)
    app = daemon.create_app(service=backend)
    context = app.router.lifespan_context(app)
    await context.__aenter__()
    return context, backend, app


@pytest.mark.asyncio
async def test_a_start_recovers_a_published_push_and_a_finishing_install_before_answering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A marker left in the way would hold a Push recovery run first for this
    # long and then refuse it; the install is recovered first.
    monkeypatch.setattr(store_internal, "_INSTALL_WAIT_SECONDS", 2.0)
    theirs = workspace(tmp_path / "theirs")
    group = tmp_path / "group"
    group_id = create_origin(theirs, group)
    _goal_with_node(theirs, "T", "theirs")
    incoming = push(theirs, group_id)

    ours = workspace(tmp_path / "ours")
    home_id = create_origin(ours, tmp_path / "home", audience="personal")
    assert ours.client.post("/sharing/origins/attach", json={"folder": str(group)}).json()["ok"]
    attempt_id = _published_push(ours, home_id, monkeypatch)
    _finishing_install(ours, group_id, incoming)

    context, backend = await _started(ours.backend.paths.root, monkeypatch)
    try:
        store = backend.store
        assert store.get_sharing_install_state() is None
        attempt = store.get_sharing_publish_attempt(attempt_id)
        assert attempt["state"] == "recorded"
        assert bookkeeping.read_draft(store, home_id).base_checkpoint == attempt["checkpoint_id"]
        (pending,) = bookkeeping.read_draft(store, group_id).pending_sources
        assert pending.source_checkpoint == incoming
        with store.read_transaction() as connection:
            row = connection.execute("SELECT content FROM nodes WHERE label = 'T'").fetchone()
        assert row["content"] == "theirs"
    finally:
        await context.__aexit__(None, None, None)

    events = [record["event"] for record in read_log_records(ours.backend.paths)]
    assert "sharing_push_recovered" in events
    assert "sharing_recovery_failed" not in events


@pytest.mark.asyncio
async def test_a_committed_install_missing_a_placement_is_reported_and_the_start_proceeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    theirs = workspace(tmp_path / "theirs")
    group = tmp_path / "group"
    group_id = create_origin(theirs, group)
    _goal_with_node(theirs, "T", "theirs")
    for name in ("one", "two"):
        path = theirs.backend.paths.root / "write-up" / f"{name}.tex"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name, encoding="utf-8")
    incoming = push(theirs, group_id)
    ours = workspace(tmp_path / "ours")
    assert ours.client.post("/sharing/origins/attach", json={"folder": str(group)}).json()["ok"]
    _finishing_install(ours, group_id, incoming)
    (ours.backend.paths.root / "write-up" / "two.tex").mkdir(parents=True)

    context, backend = await _started(ours.backend.paths.root, monkeypatch)
    try:
        assert backend.store.get_sharing_install_state() is None
        assert (backend.paths.root / "write-up" / "one.tex").read_text() == "one"
        response = backend.sharing_draft(group_id)
        assert [row["source"] for row in response["pending_sources"]] == [incoming]
    finally:
        await context.__aexit__(None, None, None)

    records = [
        record for record in read_log_records(ours.backend.paths)
        if record["event"] == "sharing_install_incomplete"
    ]
    assert len(records) == 1
    assert "write-up/two.tex" in records[0]["context"]["refusal"]


@pytest.mark.asyncio
async def test_a_start_whose_install_a_retry_can_finish_starts_and_the_watcher_finishes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full disk keeps the install unfinished: the daemon logs it, starts
    without the rest of its start's store work and holds every store connection
    on the marker; once the disk is freed, the watcher's next pass places the
    files, clears the marker and recovers the Push the start left, with no
    restart."""
    monkeypatch.setattr(store_internal, "_INSTALL_WAIT_SECONDS", 1.0)
    theirs = workspace(tmp_path / "theirs")
    group = tmp_path / "group"
    group_id = create_origin(theirs, group)
    _goal_with_node(theirs, "T", "theirs")
    path = theirs.backend.paths.root / "write-up" / "one.tex"
    path.parent.mkdir(parents=True)
    path.write_text("one", encoding="utf-8")
    incoming = push(theirs, group_id)
    ours = workspace(tmp_path / "ours")
    home_id = create_origin(ours, tmp_path / "home", audience="personal")
    assert ours.client.post("/sharing/origins/attach", json={"folder": str(group)}).json()["ok"]
    attempt_id = _published_push(ours, home_id, monkeypatch)
    _finishing_install(ours, group_id, incoming)
    replace = install_module.os.replace

    def full(source: Any, destination: Any, *args: Any, **kwargs: Any) -> None:
        if "write-up" in str(destination):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(destination))
        replace(source, destination, *args, **kwargs)

    monkeypatch.setattr(install_module.os, "replace", full)
    context, backend = await _started(ours.backend.paths.root, monkeypatch)
    try:
        assert backend.store.get_sharing_install_state()["phase"] == "finishing"
        with pytest.raises(InstallInProgressError):
            backend.sharing_draft(group_id)
        events = [record for record in read_log_records(ours.backend.paths)]
        (unfinished,) = [
            record for record in events if record["event"] == "sharing_install_unfinished"
        ]
        assert unfinished["context"]["checkpoint_id"] == incoming
        assert os.strerror(errno.ENOSPC) in unfinished["context"]["reason"]
        assert not {record["event"] for record in events} & {
            "sharing_recovery_failed",
            "version_transition_record_failed",
            "staff_default_seed_failed",
        }

        daemon._sharing_discovery_once(backend)
        assert backend.store.get_sharing_install_state()["phase"] == "finishing"
        # Read past the marker, as no store connection may: the Push waits.
        with closing(sqlite3.connect(backend.paths.db_path)) as raw:
            (state,) = raw.execute(
                "SELECT state FROM sharing_publish_attempts WHERE attempt_id = ?",
                (attempt_id,),
            ).fetchone()
        assert state == "published"

        monkeypatch.setattr(install_module.os, "replace", replace)
        daemon._sharing_discovery_once(backend)

        assert backend.store.get_sharing_install_state() is None
        assert (backend.paths.root / "write-up" / "one.tex").read_text() == "one"
        assert backend.store.get_sharing_publish_attempt(attempt_id)["state"] == "recorded"
    finally:
        await context.__aexit__(None, None, None)


@pytest.mark.asyncio
async def test_a_push_begun_as_a_held_starts_pushes_are_recovered_survives_their_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From a start that left its Pushes behind an unfinished install until they
    are recovered, no Push takes its turn: a preview requested as the marker
    clears, and one whose capture is in progress, run after that recovery,
    which neither abandons the one nor sweeps the other's capture."""
    from fastapi.testclient import TestClient

    from openphysics import sharing_surface

    monkeypatch.setattr(store_internal, "_INSTALL_WAIT_SECONDS", 1.0)
    theirs = workspace(tmp_path / "theirs")
    group = tmp_path / "group"
    group_id = create_origin(theirs, group)
    _goal_with_node(theirs, "T", "theirs")
    path = theirs.backend.paths.root / "write-up" / "one.tex"
    path.parent.mkdir(parents=True)
    path.write_text("one", encoding="utf-8")
    incoming = push(theirs, group_id)
    ours = workspace(tmp_path / "ours")
    home_id = create_origin(ours, tmp_path / "home", audience="personal")
    other_id = create_origin(ours, tmp_path / "other")
    assert ours.client.post("/sharing/origins/attach", json={"folder": str(group)}).json()["ok"]
    attempt_id = _published_push(ours, home_id, monkeypatch)
    _finishing_install(ours, group_id, incoming)
    replace = install_module.os.replace

    def full(source: Any, destination: Any, *args: Any, **kwargs: Any) -> None:
        if "write-up" in str(destination):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(destination))
        replace(source, destination, *args, **kwargs)

    monkeypatch.setattr(install_module.os, "replace", full)
    context, backend, app = await _started_app(ours.backend.paths.root, monkeypatch)
    client = TestClient(app)
    monkeypatch.setattr(store_internal, "_INSTALL_WAIT_SECONDS", 10.0)
    monkeypatch.setattr(install_module.os, "replace", replace)
    first_capture, captured, go = threading.Lock(), threading.Event(), threading.Event()
    capture = publish.capture

    def paused_first(*args: Any, **kwargs: Any) -> Any:
        snapshot = capture(*args, **kwargs)
        if first_capture.acquire(blocking=False):
            captured.set()
            assert go.wait(30)
        return snapshot

    monkeypatch.setattr(publish, "capture", paused_first)
    answers: dict[str, Any] = {}
    answered = {origin_id: threading.Event() for origin_id in (group_id, other_id)}

    def preview(origin_id: str) -> None:
        answers[origin_id] = client.post(
            f"/sharing/origins/{origin_id}/push/preview", json={"collaborator_name": "Bo"}
        ).json()
        answered[origin_id].set()

    threads: list[threading.Thread] = []
    finish = sharing_surface.recover_install

    def then_the_waiting_requests(*args: Any, **kwargs: Any) -> None:
        finish(*args, **kwargs)
        # The marker has cleared; the requests that waited on it run now, one
        # capturing (and held there) before the other's preview.
        threads.append(threading.Thread(target=preview, args=(group_id,)))
        threads[-1].start()
        captured.wait(1.0)
        threads.append(threading.Thread(target=preview, args=(other_id,)))
        threads[-1].start()
        answered[other_id].wait(1.0)

    monkeypatch.setattr(sharing_surface, "recover_install", then_the_waiting_requests)
    try:
        daemon._sharing_discovery_once(backend)
        assert backend.store.get_sharing_publish_attempt(attempt_id)["state"] == "recorded"
        go.set()
        for thread in threads:
            thread.join(30)

        for origin_id in (group_id, other_id):
            previewed = answers[origin_id]
            assert previewed["ok"] is True, previewed
            state = backend.store.get_sharing_publish_attempt(previewed["attempt_id"])["state"]
            assert state == "previewed", (origin_id, state)
            confirmed = client.post(
                f"/sharing/origins/{origin_id}/push",
                json={"attempt_id": previewed["attempt_id"]},
            ).json()
            assert confirmed["ok"] is True and confirmed["state"] == "recorded", confirmed
    finally:
        go.set()
        await context.__aexit__(None, None, None)


def _held_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Workspace, str, str, Any]:
    """A committed Pull whose placement under `write-up/` fails for a full disk,
    and a Push left `published`: a daemon started over it is held. Answers the
    workspace, the personal origin, the attempt and the call that frees the disk."""
    monkeypatch.setattr(store_internal, "_INSTALL_WAIT_SECONDS", 1.0)
    theirs = workspace(tmp_path / "theirs")
    group = tmp_path / "group"
    group_id = create_origin(theirs, group)
    _goal_with_node(theirs, "T", "theirs")
    path = theirs.backend.paths.root / "write-up" / "one.tex"
    path.parent.mkdir(parents=True)
    path.write_text("one", encoding="utf-8")
    incoming = push(theirs, group_id)
    ours = workspace(tmp_path / "ours")
    home_id = create_origin(ours, tmp_path / "home", audience="personal")
    assert ours.client.post("/sharing/origins/attach", json={"folder": str(group)}).json()["ok"]
    attempt_id = _published_push(ours, home_id, monkeypatch)
    _finishing_install(ours, group_id, incoming)
    replace = install_module.os.replace

    def full(source: Any, destination: Any, *args: Any, **kwargs: Any) -> None:
        if "write-up" in str(destination):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(destination))
        replace(source, destination, *args, **kwargs)

    monkeypatch.setattr(install_module.os, "replace", full)
    return ours, home_id, attempt_id, lambda: monkeypatch.setattr(
        install_module.os, "replace", replace
    )


@pytest.mark.asyncio
async def test_a_retry_whose_finish_cleared_the_marker_has_finished_whatever_fails_after_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The finish placed the file and cleared the marker, and the staging sweep
    after it raised: the install is done, so the Pushes the start left are
    recovered and every operation takes its turn again."""
    from fastapi.testclient import TestClient

    ours, home_id, attempt_id, free = _held_start(tmp_path, monkeypatch)
    context, backend, app = await _started_app(ours.backend.paths.root, monkeypatch)
    try:
        free()
        sweep = install_module._sweep_staging
        calls = {"n": 0}

        def fails_once(paths: Any, keep: Any) -> None:
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError(errno.EMFILE, os.strerror(errno.EMFILE), "staging")
            sweep(paths, keep)

        monkeypatch.setattr(install_module, "_sweep_staging", fails_once)
        daemon._sharing_discovery_once(backend)

        assert calls["n"] >= 1
        assert backend.store.get_sharing_install_state() is None
        assert (backend.paths.root / "write-up" / "one.tex").read_text() == "one"
        assert backend.store.get_sharing_publish_attempt(attempt_id)["state"] == "recorded"
        assert backend.sharing._turns.is_set()
        detached = TestClient(app).post(f"/sharing/origins/{home_id}/detach").json()
        assert detached["ok"] is True, detached
    finally:
        await context.__aexit__(None, None, None)


@pytest.mark.asyncio
async def test_a_held_starts_push_recovery_keeps_what_it_cannot_resume_and_runs_again_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Push recovery that cannot read the origins leaves the Pushes, and the
    turns, for the watcher's next pass; one whose origins fail to resume keeps
    their attempts for a later retry, as a start does, and the turns reopen.
    Each is logged as what it is, never as the placements' retry failing."""
    from openphysics import sharing_surface

    ours, home_id, attempt_id, free = _held_start(tmp_path, monkeypatch)
    context, backend, _app = await _started_app(ours.backend.paths.root, monkeypatch)
    try:
        free()
        store = backend.store
        list_origins = store.list_sharing_origins
        unread = {"n": 0}

        def unreadable_once() -> Any:
            unread["n"] += 1
            if unread["n"] == 1:
                raise sqlite3.OperationalError("disk I/O error")
            return list_origins()

        monkeypatch.setattr(store, "list_sharing_origins", unreadable_once)
        daemon._sharing_discovery_once(backend)

        assert store.get_sharing_install_state() is None
        assert (backend.paths.root / "write-up" / "one.tex").read_text() == "one"
        assert not backend.sharing._turns.is_set()
        assert store.get_sharing_publish_attempt(attempt_id)["state"] == "published"

        def cannot_resume(*_args: Any, **_kwargs: Any) -> Any:
            raise OSError(errno.EIO, os.strerror(errno.EIO), "origin")

        monkeypatch.setattr(sharing_surface, "recover_push", cannot_resume)
        daemon._sharing_discovery_once(backend)

        assert backend.sharing._turns.is_set()
        assert store.get_sharing_publish_attempt(attempt_id)["state"] == "published"
    finally:
        await context.__aexit__(None, None, None)

    events = [record["event"] for record in read_log_records(ours.backend.paths)]
    assert events.count("sharing_install_finished") == 1
    assert "sharing_push_recovery_failed" in events
    assert "sharing_push_recovery_deferred" in events
    assert "sharing_install_retry_failed" not in events


@pytest.mark.asyncio
async def test_a_start_with_nothing_to_recover_logs_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ours = workspace(tmp_path / "ours")
    create_origin(ours, tmp_path / "home", audience="personal")

    context, _backend = await _started(ours.backend.paths.root, monkeypatch)
    await context.__aexit__(None, None, None)

    events = {record["event"] for record in read_log_records(ours.backend.paths)}
    assert not events & {
        "sharing_recovery_failed",
        "sharing_install_incomplete",
        "sharing_push_recovery_deferred",
        "sharing_push_recovered",
    }
