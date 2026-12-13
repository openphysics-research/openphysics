"""Checkpoint notes through the daemon, per daemon-api-contract.md §Sharing and
sharing.md §Checkpoint notes and §Discovery.

The history reads carry each checkpoint's note; one route edits it, under the
origin's operation lock; the Push preview carries a label and a message into
the note the Push writes; and the discovery watcher sees a note change — a
collaborator's arriving through the folder above all — by its file's
signature, bumping `sharing_checkpoints` without reading any note.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import threading
from pathlib import Path
from typing import Any

import pytest

from openphysics import daemon
from openphysics.sharing import origin as origin_module
from openphysics.sharing.origin import NOTES_DIRNAME, OriginStore

from sharing_fixtures import (
    Workspace,
    create_origin,
    handle,
    workspace,
    write_checkpoint,
    write_invalid_manifest,
    write_unsupported_manifest,
)


EMPTY = {
    "label": "",
    "label_changed_at": None,
    "label_changed_by": None,
    "message": "",
    "message_changed_at": None,
    "message_changed_by": None,
}


@pytest.fixture()
def ws(tmp_path: Path) -> Workspace:
    return workspace(tmp_path / "project")


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The time an edit through the route takes."""
    now = {"at": "2026-09-28T08:00:00Z"}
    monkeypatch.setattr(origin_module, "utc_now", lambda: now["at"])
    return now


def _note_route(origin_id: str, checkpoint_id: str) -> str:
    return f"/sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/note"


def _notes(ws: Workspace, origin_id: str) -> dict[str, dict[str, Any]]:
    body = ws.client.get(f"/sharing/origins/{origin_id}/checkpoints").json()
    return {row["checkpoint_id"]: row["note"] for row in body["checkpoints"]}


def _edit(ws: Workspace, origin_id: str, checkpoint_id: str, **body: Any) -> dict[str, Any]:
    response = ws.client.post(_note_route(origin_id, checkpoint_id), json=body)
    assert response.status_code == 200, response.text
    return response.json()


# --- the reads ----------------------------------------------------------------


def test_the_listing_and_the_read_carry_each_checkpoints_note(
    ws: Workspace, tmp_path: Path, clock: dict[str, str]
) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    origin = handle(folder)
    complete = write_checkpoint(origin, name="Ada", created_at="2026-09-27T10:00:00Z", token="a")
    arriving = write_checkpoint(
        origin, name="Bob", created_at="2026-09-27T10:01:00Z", token="b", write_objects=False
    )
    invalid = write_invalid_manifest(origin)
    unsupported = write_unsupported_manifest(origin, name="Emmy", created_at="2026-09-27T10:02:00Z")

    answer = _edit(ws, origin_id, complete, collaborator_name="Ada", label="Two-loop", message="ok")
    _edit(ws, origin_id, arriving, collaborator_name="Bob", label="Still coming")

    written = {
        "label": "Two-loop",
        "label_changed_at": "2026-09-28T08:00:00Z",
        "label_changed_by": "Ada",
        "message": "ok",
        "message_changed_at": "2026-09-28T08:00:00Z",
        "message_changed_by": "Ada",
    }
    assert answer == {
        "ok": True,
        "origin_id": origin_id,
        "checkpoint_id": complete,
        "note": written,
    }
    notes = _notes(ws, origin_id)
    assert notes[complete] == written
    assert notes[arriving]["label"] == "Still coming"
    assert notes[invalid] == EMPTY
    assert notes[unsupported] == EMPTY

    read = ws.client.get(f"/sharing/origins/{origin_id}/checkpoints/{complete}").json()
    assert read["note"] == written
    assert read["manifest"]["collaborator_name"] == "Ada"


# --- the edit -----------------------------------------------------------------


def test_an_edit_records_its_editor_on_the_field_it_sets_and_leaves_the_other(
    ws: Workspace, tmp_path: Path, clock: dict[str, str]
) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    checkpoint = write_checkpoint(handle(folder), name="Ada", created_at="2026-09-27T10:00:00Z", token="a")
    clock["at"] = "2026-09-28T08:00:00Z"
    _edit(ws, origin_id, checkpoint, collaborator_name="Ada", label="Label", message="Message")

    clock["at"] = "2026-09-28T09:30:00Z"
    edited = _edit(ws, origin_id, checkpoint, collaborator_name="Grace", message="Revised")["note"]

    assert edited == {
        "label": "Label",
        "label_changed_at": "2026-09-28T08:00:00Z",
        "label_changed_by": "Ada",
        "message": "Revised",
        "message_changed_at": "2026-09-28T09:30:00Z",
        "message_changed_by": "Grace",
    }

    clock["at"] = "2026-09-28T10:00:00Z"
    cleared = _edit(ws, origin_id, checkpoint, collaborator_name="Bob", label="")["note"]

    assert (cleared["label"], cleared["label_changed_at"], cleared["label_changed_by"]) == (
        "",
        "2026-09-28T10:00:00Z",
        "Bob",
    )
    assert (cleared["message"], cleared["message_changed_by"]) == ("Revised", "Grace")
    assert _notes(ws, origin_id)[checkpoint] == cleared


@pytest.mark.parametrize(
    ("body", "checkpoint"),
    [
        ({"collaborator_name": "Ada"}, "held"),
        ({"collaborator_name": " ", "label": "x"}, "held"),
        ({"collaborator_name": "Ada", "label": "x"}, "absent"),
        ({"collaborator_name": "Ada", "label": "x"}, "not-an-id"),
    ],
    ids=["neither-field", "no-name", "absent-checkpoint", "malformed-id"],
)
def test_the_route_refuses_an_edit_it_cannot_make(
    ws: Workspace, tmp_path: Path, body: dict[str, Any], checkpoint: str
) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    held = write_checkpoint(handle(folder), name="Ada", created_at="2026-09-27T10:00:00Z", token="a")
    target = {"held": held, "absent": "a" * 64, "not-an-id": "zz"}[checkpoint]

    answer = _edit(ws, origin_id, target, **body)

    assert answer["ok"] is False and answer["errors"][0]["message"]
    assert not (folder / NOTES_DIRNAME).exists()


def test_the_route_refuses_an_unknown_or_unavailable_origin(ws: Workspace, tmp_path: Path) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    checkpoint = write_checkpoint(handle(folder), name="Ada", created_at="2026-09-27T10:00:00Z", token="a")

    unknown = _edit(ws, "origin-0000000000000000", checkpoint, collaborator_name="Ada", label="x")
    assert unknown["ok"] is False

    folder.rename(tmp_path / "away")
    unavailable = _edit(ws, origin_id, checkpoint, collaborator_name="Ada", label="x")
    assert unavailable["ok"] is False


@pytest.mark.parametrize(
    "body",
    [
        {"label": "x"},
        {"collaborator_name": 3, "label": "x"},
        {"collaborator_name": "Ada", "label": 3},
        {"collaborator_name": "Ada", "message": None},
        {"collaborator_name": "Ada", "label": "x", "client_request_id": "r"},
        ["not", "an", "object"],
    ],
    ids=["no-name", "name-not-text", "label-not-text", "message-null", "unknown-key", "not-object"],
)
def test_a_malformed_body_is_a_400(ws: Workspace, tmp_path: Path, body: Any) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    checkpoint = write_checkpoint(handle(folder), name="Ada", created_at="2026-09-27T10:00:00Z", token="a")

    response = ws.client.post(_note_route(origin_id, checkpoint), json=body)

    assert response.status_code == 400, response.text


def test_an_edit_waits_behind_an_operation_of_its_origin(ws: Workspace, tmp_path: Path) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    checkpoint = write_checkpoint(handle(folder), name="Ada", created_at="2026-09-27T10:00:00Z", token="a")
    answered: dict[str, Any] = {}

    def edit() -> None:
        answered["body"] = _edit(ws, origin_id, checkpoint, collaborator_name="Ada", label="x")

    lock = ws.backend.sharing._operating(origin_id)
    with lock:
        thread = threading.Thread(target=edit)
        thread.start()
        thread.join(timeout=0.5)
        assert thread.is_alive(), "the edit landed while an operation held the origin"
        assert not (folder / NOTES_DIRNAME).exists()
    thread.join(timeout=10)
    assert answered["body"]["ok"] is True


# --- the Push -----------------------------------------------------------------


def test_a_push_preview_carries_its_label_and_message_into_the_note(
    ws: Workspace, tmp_path: Path, clock: dict[str, str]
) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    preview = ws.client.post(
        f"/sharing/origins/{origin_id}/push/preview",
        json={"collaborator_name": "Ada", "label": " Two-loop ", "message": "Agrees."},
    ).json()
    assert preview["ok"] is True, preview
    assert "label" not in preview["manifest"] and "Two-loop" not in str(preview["manifest"])

    pushed = ws.client.post(
        f"/sharing/origins/{origin_id}/push", json={"attempt_id": preview["attempt_id"]}
    ).json()
    assert pushed["ok"] is True, pushed

    rows = ws.client.get(f"/sharing/origins/{origin_id}/checkpoints").json()["checkpoints"]
    (row,) = rows
    created_at = row["created_at"]
    assert row["note"] == {
        "label": "Two-loop",
        "label_changed_at": created_at,
        "label_changed_by": "Ada",
        "message": "Agrees.",
        "message_changed_at": created_at,
        "message_changed_by": "Ada",
    }

    clock["at"] = "2099-01-01T00:00:00Z"
    edited = _edit(ws, origin_id, row["checkpoint_id"], collaborator_name="Grace", message="Revised.")
    assert edited["note"]["message_changed_at"] > created_at
    assert edited["note"]["label_changed_at"] == created_at


@pytest.mark.parametrize("key", ["label", "message"])
def test_a_push_preview_refuses_a_note_field_that_is_not_text(
    ws: Workspace, tmp_path: Path, key: str
) -> None:
    origin_id = create_origin(ws, tmp_path / "group")
    response = ws.client.post(
        f"/sharing/origins/{origin_id}/push/preview",
        json={"collaborator_name": "Ada", key: 7},
    )
    assert response.status_code == 400


# --- discovery ----------------------------------------------------------------


def test_a_collaborators_edit_reaches_the_listing_within_one_discovery_pass(
    ws: Workspace, tmp_path: Path
) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    checkpoint = write_checkpoint(handle(folder), name="Ada", created_at="2026-09-27T10:00:00Z", token="a")
    ws.backend.sharing_discovery_pass()
    quiet = ws.revision("sharing_checkpoints")

    # The collaborator's own workspace writes into the shared folder.
    theirs = OriginStore(folder)
    theirs.set_note(checkpoint, collaborator_name="Grace", label="From Grace", at="2026-09-28T08:00:00Z")

    report = ws.backend.sharing_discovery_pass()

    assert report.checkpoints_changed == (origin_id,)
    assert ws.revision("sharing_checkpoints") == quiet + 1
    assert _notes(ws, origin_id)[checkpoint]["label"] == "From Grace"
    assert _notes(ws, origin_id)[checkpoint]["label_changed_by"] == "Grace"

    ws.backend.sharing_discovery_pass()
    assert ws.revision("sharing_checkpoints") == quiet + 1, "an unchanged note bumped again"

    (folder / NOTES_DIRNAME / f"{checkpoint} (conflicted copy).json").write_text("{}", encoding="utf-8")
    ws.backend.sharing_discovery_pass()
    assert ws.revision("sharing_checkpoints") == quiet + 1, "a conflict copy bumped"
    assert _notes(ws, origin_id)[checkpoint]["label"] == "From Grace"


def test_an_edit_through_the_route_reaches_the_other_views_at_the_next_pass(
    ws: Workspace, tmp_path: Path
) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    checkpoint = write_checkpoint(handle(folder), name="Ada", created_at="2026-09-27T10:00:00Z", token="a")
    ws.backend.sharing_discovery_pass()
    quiet = ws.revision("sharing_checkpoints")

    _edit(ws, origin_id, checkpoint, collaborator_name="Ada", label="Mine")
    ws.backend.sharing_discovery_pass()

    assert ws.revision("sharing_checkpoints") == quiet + 1


def _plain_file(notes: Path) -> Any:
    notes.rename(notes.with_name("notes.away"))
    notes.write_text("not a directory", encoding="utf-8")

    def restore() -> None:
        notes.unlink()
        notes.with_name("notes.away").rename(notes)

    return restore


def _mode(mode: int) -> Any:
    def fault(notes: Path) -> Any:
        notes.chmod(mode)
        return lambda: notes.chmod(0o700)

    return fault


_UNPRIVILEGED = pytest.mark.skipif(
    os.geteuid() == 0, reason="root lists and stats through any mode"
)


@pytest.mark.parametrize(
    "fault",
    [
        pytest.param(_plain_file, id="a-plain-file"),
        pytest.param(_mode(0o000), id="cannot-be-listed", marks=_UNPRIVILEGED),
        pytest.param(_mode(0o600), id="entries-cannot-be-statted", marks=_UNPRIVILEGED),
    ],
)
def test_a_notes_directory_that_cannot_be_read_changes_nothing_the_pass_reports(
    ws: Workspace, tmp_path: Path, fault: Any
) -> None:
    """A new checkpoint still bumps `sharing_checkpoints`, the origin stays
    available with its last read advancing, and the notes read as the watcher
    last recorded them: once `notes/` reads again unchanged, nothing bumps."""
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    first = write_checkpoint(handle(folder), name="Ada", created_at="2026-09-27T10:00:00Z", token="a")
    OriginStore(folder).set_note(first, collaborator_name="Ada", label="x")
    ws.backend.sharing_discovery_pass()
    watch = ws.backend.sharing._watch[origin_id]
    recorded, seen = dict(watch.notes), watch.seen_at
    origins, checkpoints = ws.revision("sharing_origins"), ws.revision("sharing_checkpoints")

    restore = fault(folder / NOTES_DIRNAME)
    try:
        second = write_checkpoint(
            handle(folder), name="Bob", created_at="2026-09-27T10:01:00Z", token="b"
        )
        report = ws.backend.sharing_discovery_pass()

        assert report.checkpoints_changed == (origin_id,)
        assert report.availability_changed == ()
        assert ws.revision("sharing_checkpoints") == checkpoints + 1
        assert ws.revision("sharing_origins") == origins
        assert watch.states == {first: "complete", second: "complete"}
        assert watch.notes == recorded
        assert watch.available is True and watch.seen_at is not None and watch.seen_at >= seen
        assert ws.backend.sharing_origins()[0]["available"] is True
        listing = _notes(ws, origin_id)
        assert set(listing) == {first, second}
    finally:
        restore()

    report = ws.backend.sharing_discovery_pass()
    assert report.checkpoints_changed == () and report.availability_changed == ()
    assert ws.revision("sharing_checkpoints") == checkpoints + 1


@pytest.mark.parametrize(
    "raw",
    [
        b"[" * 100_000 + b"]" * 100_000,
        json.dumps(
            {
                "format_version": 1,
                "label": "\ud800",
                "label_changed_at": "2026-09-28T08:00:00Z",
                "label_changed_by": "Grace",
                "message": "",
                "message_changed_at": None,
                "message_changed_by": None,
            }
        ).encode(),
    ],
    ids=["deep-nesting", "lone-surrogate"],
)
def test_a_pathological_note_leaves_every_history_read_answering(
    ws: Workspace, tmp_path: Path, raw: bytes
) -> None:
    from openphysics.mcp import share_tools
    from openphysics.mcp.registry import collect_registry
    from openphysics.service import BackendService

    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    checkpoint = write_checkpoint(handle(folder), name="Ada", created_at="2026-09-27T10:00:00Z", token="a")
    (folder / NOTES_DIRNAME).mkdir()
    (folder / NOTES_DIRNAME / f"{checkpoint}.json").write_bytes(raw)

    listing = ws.client.get(f"/sharing/origins/{origin_id}/checkpoints")
    read = ws.client.get(f"/sharing/origins/{origin_id}/checkpoints/{checkpoint}")
    assert listing.status_code == 200 and read.status_code == 200
    assert listing.json()["checkpoints"][0]["note"] == EMPTY
    assert read.json()["note"] == EMPTY

    mcp = BackendService(ws.backend.paths.root, process="mcp")
    tools = collect_registry([share_tools])
    listed = tools["share.list_checkpoints"][1](mcp, origin_id=origin_id)
    one = tools["share.get_checkpoint"][1](mcp, origin_id=origin_id, checkpoint_id=checkpoint)
    assert "\n- pushed by Ada at " in listed and "note:" not in listed
    assert one.endswith("\n  Note: none.")

    # And an edit over it starts from the empty note.
    edited = _edit(ws, origin_id, checkpoint, collaborator_name="Ada", message="m")
    assert edited["ok"] is True and edited["note"]["label"] == ""


def test_a_note_time_not_in_the_manifests_form_reads_as_that_field_unset(
    ws: Workspace, tmp_path: Path
) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    checkpoint = write_checkpoint(handle(folder), name="Ada", created_at="2026-09-27T10:00:00Z", token="a")
    (folder / NOTES_DIRNAME).mkdir()
    (folder / NOTES_DIRNAME / f"{checkpoint}.json").write_text(
        json.dumps(
            {
                "format_version": 1,
                "label": "Stale?",
                "label_changed_at": "yesterday",
                "label_changed_by": "Grace",
                "message": "Kept.",
                "message_changed_at": "2026-09-28T08:00:00Z",
                "message_changed_by": "Grace",
            }
        ),
        encoding="utf-8",
    )

    assert _notes(ws, origin_id)[checkpoint] == {
        **EMPTY,
        "message": "Kept.",
        "message_changed_at": "2026-09-28T08:00:00Z",
        "message_changed_by": "Grace",
    }


@pytest.mark.parametrize("key", ["label", "collaborator_name"])
def test_the_route_refuses_text_that_does_not_encode_as_utf8(
    ws: Workspace, tmp_path: Path, key: str
) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    checkpoint = write_checkpoint(handle(folder), name="Ada", created_at="2026-09-27T10:00:00Z", token="a")
    body = {"collaborator_name": "Ada", "label": "L", key: "bad \ud800"}
    response = ws.client.post(
        _note_route(origin_id, checkpoint),
        content=json.dumps(body).encode(),
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 400, response.text
    assert response.json() == {"detail": "Text must be valid Unicode."}
    assert not (folder / NOTES_DIRNAME).exists()


def test_a_discovery_pass_reads_no_note_for_classification(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    origin = handle(folder)
    complete = write_checkpoint(origin, name="Ada", created_at="2026-09-27T10:00:00Z", token="a")
    arriving = write_checkpoint(
        origin, name="Bob", created_at="2026-09-27T10:01:00Z", token="b", write_objects=False
    )
    ws.backend.sharing_discovery_pass()
    watch = ws.backend.sharing._watch[origin_id]
    before = dict(watch.states)
    arrivals_before = ws.backend.sharing.arrivals(())

    origin.set_note(complete, collaborator_name="Grace", label="x")
    (folder / NOTES_DIRNAME / f"{arriving}.json").write_bytes(b"{torn")
    monkeypatch.setattr(
        OriginStore, "read_note", lambda self, checkpoint_id: pytest.fail("a pass read a note")
    )

    report = ws.backend.sharing_discovery_pass()

    assert report.checkpoints_changed == (origin_id,)
    assert watch.states == before == {complete: "complete", arriving: "arriving"}
    assert ws.backend.sharing.arrivals(()) == arrivals_before


class _ConnectedRequest:
    async def is_disconnected(self) -> bool:
        return False


@pytest.mark.asyncio
async def test_a_collaborators_edit_reaches_the_stream(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass that finds a new checkpoint and one that finds a collaborator's
    note each land one `sharing_checkpoints_changed`; a pass over a conflict
    copy lands none."""
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    ws.backend.sharing_discovery_pass()
    state: dict[str, str] = {}

    def new_checkpoint() -> None:
        state["checkpoint"] = write_checkpoint(
            handle(folder), name="Grace", created_at="2026-09-27T10:00:00Z", token="g"
        )
        ws.backend.sharing_discovery_pass()

    def collaborators_note() -> None:
        OriginStore(folder).set_note(state["checkpoint"], collaborator_name="Grace", label="Hers")
        ws.backend.sharing_discovery_pass()

    def conflict_copy() -> None:
        notes = folder / NOTES_DIRNAME
        (notes / f"{state['checkpoint']} (conflicted copy).json").write_text("{}", encoding="utf-8")
        ws.backend.sharing_discovery_pass()

    actions = {4: new_checkpoint, 8: collaborators_note, 12: conflict_copy}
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
        for _ in range(18):
            frames.append(await asyncio.wait_for(frames_iter.__anext__(), timeout=10))
    finally:
        with contextlib.suppress(Exception):
            await frames_iter.aclose()

    names = [frame.splitlines()[0].removeprefix("event: ") for frame in frames]
    assert names.count("sharing_checkpoints_changed") == 2, names
    first, second = [index for index, name in enumerate(names) if name == "sharing_checkpoints_changed"]
    assert first >= 4 and second >= 8, names
    assert _notes(ws, origin_id)[state["checkpoint"]]["label"] == "Hers"


# --- a Pull and a restore ------------------------------------------------------


def _research(ws: Workspace) -> None:
    """One Goal holding one node, so a checkpoint has research to install."""
    target = ws.store.target_create(label="G", deliverables=["a result"], actor="human")["id"]
    ws.store.store_node(
        label="X",
        content="x0",
        target=target,
        dependencies=[],
        description="a statement",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="human",
    )


def test_a_pull_and_a_restore_ignore_the_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A checkpoint carrying a note is pulled and restored with no note read or
    written: the note is no part of the checkpoint."""
    theirs = workspace(tmp_path / "theirs")
    folder = tmp_path / "personal"
    origin_id = create_origin(theirs, folder, audience="personal")
    _research(theirs)
    preview = theirs.client.post(
        f"/sharing/origins/{origin_id}/push/preview",
        json={"collaborator_name": "Ada", "label": "Two-loop", "message": "Agrees."},
    ).json()
    checkpoint = theirs.client.post(
        f"/sharing/origins/{origin_id}/push", json={"attempt_id": preview["attempt_id"]}
    ).json()["checkpoint_id"]
    note_file = handle(folder).note_path(checkpoint)
    written = note_file.read_bytes()

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("an install read or wrote a checkpoint's note")

    monkeypatch.setattr(OriginStore, "read_note", refuse)
    monkeypatch.setattr(OriginStore, "set_note", refuse)

    ours = workspace(tmp_path / "ours")
    assert ours.client.post("/sharing/origins/attach", json={"folder": str(folder)}).json()["ok"]
    pulled = ours.client.post(
        f"/sharing/origins/{origin_id}/pull/preview", json={"checkpoint": checkpoint}
    ).json()
    assert pulled["ok"] is True, pulled
    assert "Two-loop" not in str(pulled)
    applied = ours.client.post(
        f"/sharing/origins/{origin_id}/pull",
        json={"preview_id": pulled["preview_id"], "choices": {}},
    ).json()
    assert applied["ok"] is True and applied["applied"] is True, applied

    fresh = workspace(tmp_path / "fresh")
    restored = fresh.client.post(
        "/sharing/restore-workspace", json={"folder": str(folder), "checkpoint": checkpoint}
    ).json()
    assert restored["ok"] is True, restored

    assert note_file.read_bytes() == written
