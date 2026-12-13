"""An origin folder holding what no encoder of this build writes, through the
daemon: each write answers with the contract's refusal (`{ok: false}`), each
read with its 400, and a discovery pass goes on past a hostile origin to the
ones after it. The fleet review's origin, codec and discovery issues (F5)."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.sharing.canonical import canonical_json, object_hash
from openphysics.sharing.origin import manifest_to_json

from sharing_fixtures import (
    Workspace,
    a_database,
    a_manifest,
    create_origin,
    file_rows,
    handle,
    object_payload,
    push,
    put_checkpoint,
    workspace,
    write_checkpoint,
    write_import_checkpoint,
    write_raw_manifest,
)


#: Every named pipe `named_pipe` made, so a timed-out pass can be released.
_PIPES: list[Path] = []


def named_pipe(path: Path) -> Path:
    """Make a named pipe at ``path`` that `returns_within` can release."""
    os.mkfifo(path)
    _PIPES.append(path)
    return path


def _release_pipes() -> None:
    """Open and close each pipe's writing end, so a reader waiting in its open
    returns and reads the end of the file."""
    for path in _PIPES:
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
        except OSError:
            continue
        os.close(descriptor)
    _PIPES.clear()


def returns_within(seconds: float, call: Callable[[], Any]) -> Any:
    """``call``'s result, or a failure where it has not returned in time: a
    pass waiting on a pipe or reading a device never would. On a timeout the
    pass is released from any pipe `named_pipe` made."""
    outcome: dict[str, Any] = {}

    def run() -> None:
        try:
            outcome["value"] = call()
        except BaseException as exc:  # pragma: no cover - reported below
            outcome["error"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        _release_pipes()
        worker.join(5)
        pytest.fail(f"did not return within {seconds} s")
    if "error" in outcome:
        raise outcome["error"]
    return outcome["value"]


@pytest.fixture()
def silent_device() -> Iterator[str | None]:
    """The path of a device that answers no read — the far end of a
    pseudo-terminal nothing writes to — or `None` where there is none. Closing
    it when the test ends releases a pass still waiting on it."""
    if not hasattr(os, "openpty"):
        yield None
        return
    controller, device = os.openpty()
    try:
        yield os.ttyname(device)
    finally:
        os.close(device)
        os.close(controller)


_UNPRIVILEGED = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="a permission fault needs an unprivileged user",
)


@pytest.fixture()
def ws(tmp_path: Path) -> Workspace:
    built = workspace(tmp_path / "project")
    built.client = TestClient(create_app(service=built.backend), raise_server_exceptions=False)
    return built


def test_creating_an_origin_with_a_lone_surrogate_label_touches_nothing(
    ws: Workspace, tmp_path: Path
) -> None:
    folder = tmp_path / "group"
    body = {"folder": str(folder), "label": "\ud800", "audience": "personal"}

    response = ws.client.post(
        "/sharing/origins/create",
        content=json.dumps(body).encode("ascii"),
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 400, response.text
    assert response.json() == {"detail": "Text must be valid Unicode."}
    assert not folder.exists()
    assert ws.client.get("/sharing/origins").json() == []


@_UNPRIVILEGED
def test_a_note_edit_where_the_checkpoints_cannot_be_read_is_refused(
    ws: Workspace, tmp_path: Path
) -> None:
    """library-034: an unavailable origin folder, which the note route refuses."""
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    checkpoint = write_checkpoint(
        handle(folder), name="Bob", created_at="2026-09-27T10:00:00Z", token="b"
    )
    (folder / "checkpoints").chmod(0)
    try:
        response = ws.client.post(
            f"/sharing/origins/{origin_id}/checkpoints/{checkpoint}/note",
            json={"collaborator_name": "Ada", "label": "x"},
        )
    finally:
        (folder / "checkpoints").chmod(0o700)
    assert response.status_code == 200, response.text
    assert response.json()["ok"] is False
    assert not (folder / "notes" / f"{checkpoint}.json").exists()


def test_a_file_unit_id_nested_too_deep_is_a_malformed_request(
    ws: Workspace, tmp_path: Path
) -> None:
    """library-036: the unit read answers 400, as for any id that does not
    parse, and the library refuses with `ValidationError`."""
    from openphysics.errors import ValidationError

    intro = ws.backend.paths.root / "write-up" / "intro.tex"
    intro.parent.mkdir(parents=True, exist_ok=True)
    intro.write_text("\\section{Introduction}\n", encoding="utf-8")
    origin_id = create_origin(ws, tmp_path / "group")
    checkpoint = push(ws, origin_id)
    route = f"/sharing/origins/{origin_id}/checkpoints/{checkpoint}/unit"

    good = ws.client.get(
        route, params={"family": "research_file", "id": '[{"kind":"project"},"write-up/intro.tex"]'}
    )
    assert good.status_code == 200, good.text
    deep = ws.client.get(
        route, params={"family": "research_file", "id": "[" * 10_400 + "]" * 10_400}
    )
    assert deep.status_code == 400, deep.text
    with pytest.raises(ValidationError):
        ws.backend.sharing_unit(
            origin_id, checkpoint, family="research_file", unit_id="[" * 20_000 + "]" * 20_000
        )


def _hostile_checkpoints(folder: Path) -> dict[str, str]:
    """One origin's worth of what the fleet review found discovery could not
    take: a provenance naming a family this build does not know, directory
    listings naming members no file system can hold, a large file under a
    checkpoint's name that is not its manifest, and an object read whole with
    the wrong digest."""
    origin = handle(folder)
    states: dict[str, str] = {}

    def checkpoint(fill: Callable[[Any], None]) -> str:
        database = a_database(fill)
        manifest = a_manifest(
            origin, database, name="Mallory", created_at="2026-09-27T09:00:00Z"
        )
        return put_checkpoint(origin, manifest, database)

    unit = object_payload("hostile")
    digest = origin.write_object(unit)

    widget = manifest_to_json(
        a_manifest(
            origin, a_database(lambda conn: None), name="Mallory", created_at="2026-09-27T09:00:00Z"
        )
    )
    widget["provenance"] = [{
        "source": "f" * 64, "kind": "units", "order": 1, "scope": [],
        "units": [{"family": "widget", "id": "w-1", "disposition": "retained"}],
    }]
    raw = json.dumps(widget, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    states[write_raw_manifest(origin, raw)] = "unsupported"

    for member in ("?", "CAST(x'eda080782e747874' AS TEXT)", "CAST(x'ff782e747874' AS TEXT)"):

        def members(conn: Any, member: str = member) -> None:
            path = ".openphysics/record/code/r1"
            conn.execute(
                "INSERT INTO checkpoint_directory_members VALUES ('record_directory', ?, '', NULL)",
                (path,),
            )
            conn.execute(
                "INSERT INTO checkpoint_directory_members "
                f"VALUES ('record_directory', ?, {member}, ?)",
                (path, "a\x00x.txt", digest) if member == "?" else (path, digest),
            )

        states[checkpoint(members)] = "invalid"

    large = origin.checkpoint_path("e" * 64)
    large.parent.mkdir()
    large.write_bytes(b"x" * 1_000_000)
    states["e" * 64] = "invalid"

    wrong = canonical_json({"id": "wrong", "title": "wrong", "content": "wrong"})
    wrong_digest = object_hash(wrong)
    wrong_path = origin.object_path(wrong_digest)
    wrong_path.parent.mkdir(parents=True, exist_ok=True)
    wrong_path.write_bytes(b"not those bytes")
    states[checkpoint(lambda conn: file_rows(conn, {"write-up/wrong.tex": wrong_digest}))] = (
        "arriving"
    )
    return states


def test_a_discovery_pass_over_a_hostile_origin_leaves_the_origins_after_it_reporting(
    ws: Workspace, tmp_path: Path
) -> None:
    """The gate: origin "A", first in list order, holds every hostile file
    above; the pass classifies each with the contract's state, raises nothing,
    and reports "B"'s new checkpoint in the same pass. A second pass over the
    unchanged folder changes nothing."""
    first, second = tmp_path / "a", tmp_path / "b"
    a = create_origin(ws, first, label="A")
    b = create_origin(ws, second, label="B")
    assert [row["origin_id"] for row in ws.store.list_sharing_origins()] == [a, b]
    ws.backend.sharing_discovery_pass()

    expected = _hostile_checkpoints(first)
    fresh = write_checkpoint(
        handle(second), name="Bob", created_at="2026-09-27T10:00:00Z", token="b1"
    )

    report = ws.backend.sharing_discovery_pass()

    assert a in report.checkpoints_changed and b in report.checkpoints_changed
    rows = ws.client.get(f"/sharing/origins/{a}/checkpoints").json()["checkpoints"]
    assert {row["checkpoint_id"]: row["arrival"] for row in rows} == expected
    assert {
        row["checkpoint_id"]: row["arrival"]
        for row in ws.client.get(f"/sharing/origins/{b}/checkpoints").json()["checkpoints"]
    } == {fresh: "complete"}

    again = ws.backend.sharing_discovery_pass()
    assert again.checkpoints_changed == ()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a named pipe needs POSIX")
def test_a_discovery_pass_waits_on_no_pipe_or_device_in_an_origin(
    ws: Workspace, tmp_path: Path, silent_device: str | None
) -> None:
    """Origin "A", first in list order, holds a pipe under a checkpoint's name,
    a pipe under an object's name and a device that answers no read under
    another's: each is a file that cannot be read, so its checkpoint is
    `arriving`, the pass waits on none of them, and "B"'s new checkpoint is
    reported in the same pass. "A"'s states are read from the handle the
    watcher classified through."""
    from openphysics.sharing import bookkeeping

    first, second = tmp_path / "a", tmp_path / "b"
    a = create_origin(ws, first, label="A")
    b = create_origin(ws, second, label="B")
    ws.backend.sharing_discovery_pass()

    origin = handle(first)
    expected: dict[str, str] = {}
    origin.checkpoint_path("d" * 64).parent.mkdir(parents=True)
    named_pipe(origin.checkpoint_path("d" * 64))
    expected["d" * 64] = "arriving"
    entries = {"piped": object_hash(b"piped")}
    if silent_device is not None:
        entries["silent"] = object_hash(b"silent")
    for unit_id, name in entries.items():
        path = origin.object_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        if unit_id == "piped":
            named_pipe(path)
        else:
            path.symlink_to(silent_device)
        database = a_database(
            lambda conn, unit_id=unit_id, name=name: file_rows(
                conn, {f"write-up/{unit_id}.tex": name}
            )
        )
        manifest = a_manifest(
            origin, database, name="Mallory", created_at="2026-09-27T09:00:00Z"
        )
        expected[put_checkpoint(origin, manifest, database)] = "arriving"
    fresh = write_checkpoint(
        handle(second), name="Bob", created_at="2026-09-27T10:00:00Z", token="b1"
    )

    report = returns_within(30, ws.backend.sharing_discovery_pass)

    assert a in report.checkpoints_changed and b in report.checkpoints_changed
    watched = bookkeeping.open_origin(ws.store, a)
    assert {cid: watched.last_arrival(cid).state for cid in expected} == expected
    assert {
        row["checkpoint_id"]: row["arrival"]
        for row in ws.client.get(f"/sharing/origins/{b}/checkpoints").json()["checkpoints"]
    } == {fresh: "complete"}
    again = returns_within(30, ws.backend.sharing_discovery_pass)
    assert again.checkpoints_changed == ()


@_UNPRIVILEGED
def test_a_unit_whose_database_cannot_be_read_is_refused_not_a_server_error(
    ws: Workspace, tmp_path: Path
) -> None:
    """The unit route reads a unit from the checkpoint's database, copied out of
    the origin; one that cannot be read answers the unavailable origin's
    refusal, naming it, never a 500 (sharing.md § origin.py; review r2 S4)."""
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder, label="G")
    checkpoint_id = write_import_checkpoint(
        handle(folder),
        import_id="imp-00000000000000aa",
        root="openphysics-imports/notes",
        members={"b.txt": b"bee\n"},
    )
    url = f"/sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/unit"
    params = {"family": "imported_material", "id": "imp-00000000000000aa"}
    database = handle(folder).database_path(checkpoint_id)
    # The listing classifies it `complete`, which it stays; its database is read
    # again where the route materializes it.
    listed = ws.client.get(f"/sharing/origins/{origin_id}/checkpoints").json()
    assert [row["arrival"] for row in listed["checkpoints"]] == ["complete"]

    database.chmod(0)
    try:
        response = ws.client.get(url, params=params)
    finally:
        database.chmod(0o600)

    assert response.status_code == 400
    assert "Permission denied" in response.json()["detail"]
    assert str(database) in response.json()["detail"]
    assert ws.client.get(url, params=params).status_code == 200
