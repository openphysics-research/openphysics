"""The sharing routes, per daemon-api-contract.md §Sharing.

The reads answer against one origin holding a checkpoint in each arrival state —
a real Push (`complete`), a manifest naming an object the folder lacks
(`arriving`), a file whose bytes do not hash to its name (`invalid`), a manifest
above this build's format version (`unsupported`) — and a draft with a pending
source. The writes are the four origin bookkeeping routes, their events, the
publication fence, and the detach warning.
"""

from __future__ import annotations

import hashlib
import json
import lzma
import os
import shutil
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from openphysics.errors import PublicationInProgressError
from openphysics.sharing import bookkeeping, discovery, operations
from openphysics.version import FRONTEND_VERSION_ENV, backend_version
from openphysics.sharing.canonical import anchor_from_json, file_unit_id, parse_file_unit_id
from openphysics.sharing.types import IdentityEvent, UnitDisposition, UnitRef

from openphysics.sharing.origin import OriginStore

from sharing_fixtures import (
    Workspace,
    create_origin,
    handle,
    object_payload,
    push,
    set_attempt,
    workspace,
    write_checkpoint,
    write_import_checkpoint,
    write_invalid_manifest,
    write_unsupported_manifest,
)


@pytest.fixture()
def ws(tmp_path: Path) -> Workspace:
    ws = workspace(tmp_path / "project")
    intro = ws.backend.paths.root / "write-up" / "intro.tex"
    intro.parent.mkdir(parents=True, exist_ok=True)
    intro.write_text("\\section{Introduction}\n", encoding="utf-8")
    return ws


@pytest.fixture()
def four_states(ws: Workspace, tmp_path: Path) -> dict[str, str]:
    """An origin holding one checkpoint in each arrival state, and a draft with a
    pending source that carries a substitution."""
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    origin = handle(folder)
    complete = push(ws, origin_id)
    arriving = write_checkpoint(
        origin,
        name="Bob",
        created_at="2026-09-27T11:00:00Z",
        token="bob-1",
        write_objects=False,
    )
    invalid = write_invalid_manifest(origin)
    unsupported = write_unsupported_manifest(
        origin, name="Cleo", created_at="2026-09-27T12:00:00Z"
    )
    bookkeeping.record_consideration(
        ws.store,
        origin_id,
        source_checkpoint=arriving,
        kind="full",
        scope=(),
        revisit=False,
        units=[
            UnitDisposition(
                unit=UnitRef(family="goal", unit_id="target-12cd"),
                disposition="retained",
                events=(
                    IdentityEvent(
                        kind="substitution",
                        member_family="node",
                        source_ref="node-aa11",
                        local_ref="node-bb22",
                    ),
                ),
            )
        ],
    )
    return {
        "origin_id": origin_id,
        "folder": str(folder),
        "complete": complete,
        "arriving": arriving,
        "invalid": invalid,
        "unsupported": unsupported,
    }


# --- reads -----------------------------------------------------------------


def test_the_origins_read_answers_availability_ceiling_and_discovery(
    ws: Workspace, four_states: dict[str, str]
) -> None:
    rows = ws.client.get("/sharing/origins").json()
    assert [row["origin_id"] for row in rows] == [four_states["origin_id"]]
    row = rows[0]
    assert row["label"] == "Group"
    assert row["audience"] == "collaborators"
    assert row["scope_ceiling"] == []
    assert row["folder"] == four_states["folder"]
    assert row["available"] is True
    assert row["last_seen_at"] is None

    ws.backend.sharing_discovery_pass()
    assert ws.client.get("/sharing/origins").json()[0]["last_seen_at"] is not None

    shutil.move(four_states["folder"], four_states["folder"] + "-away")
    assert ws.client.get("/sharing/origins").json()[0]["available"] is False


def test_the_checkpoints_read_answers_all_four_arrival_states(
    ws: Workspace, four_states: dict[str, str]
) -> None:
    response = ws.client.get(f"/sharing/origins/{four_states['origin_id']}/checkpoints")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["origin_id"] == four_states["origin_id"]
    rows = {row["checkpoint_id"]: row for row in body["checkpoints"]}
    assert {rows[four_states[state]]["arrival"] for state in (
        "complete", "arriving", "invalid", "unsupported"
    )} == {"complete", "arriving", "invalid", "unsupported"}
    for state in ("complete", "arriving", "invalid", "unsupported"):
        assert rows[four_states[state]]["arrival"] == state

    complete = rows[four_states["complete"]]
    assert complete["collaborator_name"] == "Ada"
    assert complete["source_edges"] == []
    assert complete["locally_published"] is True
    assert complete["parents"] == []
    assert complete["scope"] == []
    assert complete["detail"] is None
    assert complete["created_with"]["backend"] == backend_version()
    for row in rows.values():
        assert (row["database_modified"], row["database_warning"]) == (False, None)

    arriving = rows[four_states["arriving"]]
    assert arriving["locally_published"] is False
    assert arriving["source_edges"] == []
    assert arriving["collaborator_name"] == "Bob"
    assert arriving["created_at"] == "2026-09-27T11:00:00Z"
    assert arriving["created_with"] == {"backend": "0.1.16", "frontend": None}
    assert "not yet available" in arriving["detail"]

    invalid = rows[four_states["invalid"]]
    assert (invalid["collaborator_name"], invalid["created_at"]) == (None, None)
    assert (invalid["parents"], invalid["scope"]) == (None, None)
    assert invalid["created_with"] is None
    assert invalid["source_edges"] is None

    unsupported = rows[four_states["unsupported"]]
    assert unsupported["source_edges"] is None
    assert unsupported["collaborator_name"] == "Cleo"
    assert unsupported["created_at"] == "2026-09-27T12:00:00Z"
    assert unsupported["created_with"] == {"backend": "0.1.16", "frontend": None}
    assert (unsupported["parents"], unsupported["scope"]) == (None, None)

    # Sorted by created_at then id, with no readable manifest last.
    order = [row["checkpoint_id"] for row in body["checkpoints"]]
    assert order[-1] == four_states["invalid"]


def test_the_checkpoint_read_carries_the_manifest_where_it_decodes(
    ws: Workspace, four_states: dict[str, str]
) -> None:
    origin_id = four_states["origin_id"]
    for state, has_manifest in (
        ("complete", True),
        ("arriving", True),
        ("invalid", False),
        ("unsupported", False),
    ):
        checkpoint_id = four_states[state]
        response = ws.client.get(
            f"/sharing/origins/{origin_id}/checkpoints/{checkpoint_id}"
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["origin_id"] == origin_id
        assert body["checkpoint_id"] == checkpoint_id
        assert body["arrival"] == state
        assert (body["manifest"] is not None) is has_manifest, state
    manifest = ws.client.get(
        f"/sharing/origins/{origin_id}/checkpoints/{four_states['complete']}"
    ).json()["manifest"]
    assert manifest["collaborator_name"] == "Ada"
    assert set(manifest["database"]) == {"hash", "size", "raw_size", "schema_version"}


def test_the_listing_names_the_versions_each_push_was_made_with(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`created_with` names the backend and the frontend that stamped the
    pushing daemon's environment; the frontend is `null` for a daemon no
    frontend spawned, as a bare CLI run's is."""
    origin_id = create_origin(ws, tmp_path / "group")
    monkeypatch.delenv(FRONTEND_VERSION_ENV, raising=False)
    bare = push(ws, origin_id)
    monkeypatch.setenv(FRONTEND_VERSION_ENV, "1.2.3")
    ws.store.target_create(label="G", deliverables=["a result"], actor="human")
    spawned = push(ws, origin_id)

    body = ws.client.get(f"/sharing/origins/{origin_id}/checkpoints").json()
    rows = {row["checkpoint_id"]: row for row in body["checkpoints"]}

    assert rows[bare]["created_with"] == {"backend": backend_version(), "frontend": None}
    assert rows[spawned]["created_with"] == {"backend": backend_version(), "frontend": "1.2.3"}
    read = ws.client.get(f"/sharing/origins/{origin_id}/checkpoints/{spawned}").json()
    assert read["created_with"] == read["manifest"]["created_with"] == rows[spawned]["created_with"]


def test_a_modified_database_carries_its_warning_in_the_listing_and_the_read(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A checkpoint whose database is well-formed under another hash is
    `arriving` until its window has passed, then `complete` with
    `database_modified`, which the listing and the read carry with the
    warning's text. What the workspace observed stays with its record, so a
    fresh handle — a daemon started again, the MCP server — continues the window
    and lists the settled checkpoint at once (review B1)."""
    now = {"seconds": 0}
    monkeypatch.setattr(discovery, "utc_now", lambda: _clock_at(now["seconds"]))
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    pushed = push(ws, origin_id)
    path = handle(folder).database_path(pushed)
    path.write_bytes(lzma.compress(lzma.decompress(path.read_bytes()), preset=1))
    fresh = workspace(tmp_path / "fresh")
    fresh.client.post("/sharing/origins/attach", json={"folder": str(folder)})

    def listed() -> dict[str, Any]:
        (row,) = fresh.client.get(f"/sharing/origins/{origin_id}/checkpoints").json()[
            "checkpoints"
        ]
        return row

    assert (listed()["arrival"], listed()["database_modified"]) == ("arriving", False)
    monkeypatch.setattr(bookkeeping, "_HANDLES", {})
    now["seconds"] = discovery._ARRIVAL_SETTLE_SECONDS
    row = listed()
    read = fresh.client.get(f"/sharing/origins/{origin_id}/checkpoints/{pushed}").json()

    warning = operations.database_warning(pushed)
    for answer in (row, read):
        assert answer["arrival"] == "complete" and answer["detail"] is None
        assert (answer["database_modified"], answer["database_warning"]) == (True, warning)

    monkeypatch.setattr(bookkeeping, "_HANDLES", {})
    again = listed()
    assert (again["arrival"], again["database_modified"]) == ("complete", True)


def _clock_at(seconds: int) -> str:
    moment = datetime(2026, 9, 30, 10, 0, 0, tzinfo=UTC) + timedelta(seconds=seconds)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_the_unit_read_serves_a_unit_and_a_file_from_the_materialization(
    ws: Workspace, four_states: dict[str, str]
) -> None:
    origin_id = four_states["origin_id"]
    checkpoint_id = four_states["complete"]
    base = f"/sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/unit"

    unit = ws.client.get(base, params={"family": "research_context", "id": "project"})
    assert unit.status_code == 200, unit.text
    body = unit.json()
    assert body["shape"] == "unit"
    assert (body["origin_id"], body["checkpoint_id"]) == (origin_id, checkpoint_id)
    assert body["content"] == {"research_question": "", "conventions": []}

    unit_id = file_unit_id(anchor_from_json({"kind": "project"}), "write-up/intro.tex")
    response = ws.client.get(base, params={"family": "research_file", "id": unit_id})
    assert response.status_code == 200, response.text
    content = response.json()["content"]
    assert content["path"] == "write-up/intro.tex"
    assert content["encoding"] == "utf-8"
    assert content["data"] == "\\section{Introduction}\n"
    assert content["size"] == len(content["data"])

    cached = ws.backend.paths.openphysics_dir / "sharing" / "cache" / origin_id
    materializations = tuple(path for path in cached.glob(f"{checkpoint_id}.*") if path.is_dir())
    assert len(materializations) == 1
    assert (materializations[0] / "state.json").is_file()


def test_the_unit_read_refuses_what_it_cannot_serve(
    ws: Workspace, four_states: dict[str, str]
) -> None:
    origin_id = four_states["origin_id"]

    def unit(checkpoint_id: str, family: str, unit_id: str):
        return ws.client.get(
            f"/sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/unit",
            params={"family": family, "id": unit_id},
        )

    arriving = unit(four_states["arriving"], "guidance_entry", "bob-1")
    assert arriving.status_code == 400
    assert "still arriving" in arriving.json()["detail"]
    assert unit(four_states["complete"], "sketchbook", "x").status_code == 400
    assert unit(four_states["complete"], "guidance_entry", "absent").status_code == 400


def test_the_draft_read_answers_base_scope_and_pending_sources(
    ws: Workspace, four_states: dict[str, str]
) -> None:
    response = ws.client.get(f"/sharing/origins/{four_states['origin_id']}/draft")
    assert response.status_code == 200, response.text
    draft = response.json()
    assert draft["base"]["checkpoint_id"] == four_states["complete"]
    assert draft["base"]["scope"] == []
    assert draft["scope"] == []
    assert draft["scope_ceiling"] == []
    [pending] = draft["pending_sources"]
    assert pending["source"] == four_states["arriving"]
    assert pending["kind"] == "full"
    assert pending["revisit"] is False
    # The workspace holds none of the units it names: each is named by its identity.
    assert pending["units"] == [
        {
            "family": "goal",
            "id": "target-12cd",
            "name": "target-12cd",
            "disposition": "retained",
            "substitutions": [{
                "family": "node", "from": "node-aa11", "to": "node-bb22",
                "from_name": "node-aa11", "to_name": "node-bb22",
            }],
        }
    ]


def test_reads_refuse_an_unknown_or_unavailable_origin(
    ws: Workspace, four_states: dict[str, str]
) -> None:
    assert ws.client.get("/sharing/origins/origin-0000000000000000/draft").status_code == 400
    shutil.move(four_states["folder"], four_states["folder"] + "-away")
    response = ws.client.get(f"/sharing/origins/{four_states['origin_id']}/checkpoints")
    assert response.status_code == 400
    assert "does not hold it" in response.json()["detail"]


def test_reads_answer_409_before_initialization(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from openphysics.daemon import create_app
    from openphysics.service import BackendService

    root = tmp_path / "bare"
    root.mkdir()
    client = TestClient(create_app(service=BackendService(root)))
    assert client.get("/sharing/origins").status_code == 409


# --- writes ------------------------------------------------------------------


def test_create_and_attach_answer_the_origin_and_its_draft(
    ws: Workspace, tmp_path: Path
) -> None:
    before = ws.revision("sharing_origins")
    response = ws.client.post(
        "/sharing/origins/create",
        json={
            "folder": str(tmp_path / "mine"),
            "label": "Mine",
            "audience": "personal",
        },
    )
    body = response.json()
    assert body["ok"] is True
    assert body["origin"]["available"] is True
    assert body["draft"]["base"] is None
    assert body["draft"]["scope"] == body["draft"]["scope_ceiling"]
    assert ws.revision("sharing_origins") > before

    again = ws.client.post(
        "/sharing/origins/create",
        json={"folder": str(tmp_path / "mine"), "label": "Mine", "audience": "personal"},
    ).json()
    assert again["ok"] is False
    assert "already holds an origin" in again["errors"][0]["message"]

    before = ws.revision("sharing_origins")
    attached = ws.client.post(
        "/sharing/origins/attach", json={"folder": str(tmp_path / "mine")}
    ).json()
    assert attached["ok"] is True
    assert attached["origin"]["origin_id"] == body["origin"]["origin_id"]
    assert ws.revision("sharing_origins") > before

    missing = ws.client.post(
        "/sharing/origins/attach", json={"folder": str(tmp_path / "nothing")}
    ).json()
    assert missing["ok"] is False


def test_malformed_bodies_are_400(ws: Workspace, tmp_path: Path) -> None:
    assert ws.client.post("/sharing/origins/attach", json=[]).status_code == 400
    assert ws.client.post("/sharing/origins/attach", json={}).status_code == 400
    assert (
        ws.client.post(
            "/sharing/origins/attach", json={"folder": str(tmp_path), "extra": 1}
        ).status_code
        == 400
    )
    assert (
        ws.client.post(
            "/sharing/origins/create",
            json={"folder": str(tmp_path), "label": "L", "audience": "personal",
                  "extra": 1},
        ).status_code
        == 400
    )
    assert (
        ws.client.post(
            "/sharing/origins/origin-0000000000000000/scope", json={"scope": "x"}
        ).status_code
        == 400
    )
    relative = ws.client.post(
        "/sharing/origins/create",
        json={"folder": "relative/dir", "label": "L", "audience": "personal"},
    ).json()
    assert relative["ok"] is False
    assert "absolute path" in relative["errors"][0]["message"]


@pytest.mark.parametrize(
    ("folder", "status"),
    [
        pytest.param("~nosuchuserxyz/abc", 200, id="an unknown user's home"),
        pytest.param("/tmp/a\x00b", 200, id="a NUL"),
        pytest.param("/tmp/\ud800x", 400, id="a lone surrogate"),
    ],
)
@pytest.mark.parametrize("route", ["create", "attach", "restore"])
def test_a_folder_that_is_not_text_naming_an_absolute_path_is_refused(
    ws: Workspace, folder: str, status: int, route: str
) -> None:
    body: dict[str, Any] = {"folder": folder}
    path = f"/sharing/origins/{route}"
    if route == "create":
        body.update(label="L", audience="personal")
    elif route == "restore":
        body["checkpoint"] = "a" * 64
        path = "/sharing/restore-workspace"
    before = ws.revision("sharing_origins")

    response = ws.client.post(
        path, content=json.dumps(body).encode(), headers={"content-type": "application/json"}
    )

    assert response.status_code == status, response.text
    refused = response.json()
    if status == 400:
        assert refused == {"detail": "Text must be valid Unicode."}
    else:
        assert refused["ok"] is False
        assert "absolute path" in refused["errors"][0]["message"]
    assert ws.store.list_sharing_origins() == []
    assert ws.revision("sharing_origins") == before


_ORIGIN = "origin-0000000000000000"
_WRITE_ROUTES = [
    "/sharing/origins/create",
    "/sharing/origins/attach",
    f"/sharing/origins/{_ORIGIN}/detach",
    f"/sharing/origins/{_ORIGIN}/scope",
    f"/sharing/origins/{_ORIGIN}/checkpoints/{'a' * 64}/note",
    f"/sharing/origins/{_ORIGIN}/pull/preview",
    f"/sharing/origins/{_ORIGIN}/pull",
    f"/sharing/origins/{_ORIGIN}/move-base/preview",
    f"/sharing/origins/{_ORIGIN}/move-base",
    f"/sharing/origins/{_ORIGIN}/push/preview",
    f"/sharing/origins/{_ORIGIN}/push",
    "/sharing/restore-workspace",
]


@pytest.mark.parametrize("path", _WRITE_ROUTES)
def test_a_key_with_a_lone_surrogate_is_a_malformed_body(ws: Workspace, path: str) -> None:
    response = ws.client.post(
        path, content=b'{"\\ud800": 1}', headers={"content-type": "application/json"}
    )

    assert response.status_code == 400, response.text
    assert response.json() == {"detail": "Text must be valid Unicode."}


def test_creating_an_origin_whose_label_is_not_text_is_refused(
    ws: Workspace, tmp_path: Path
) -> None:
    folder = tmp_path / "group"
    body = {"folder": str(folder), "label": "Group \ud800", "audience": "personal"}

    response = ws.client.post(
        "/sharing/origins/create",
        content=json.dumps(body).encode(),
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 400, response.text
    assert response.json() == {"detail": "Text must be valid Unicode."}
    assert not folder.exists()
    assert ws.store.list_sharing_origins() == []


def test_scope_writes_the_selection_and_bumps_the_draft_revision(
    ws: Workspace, tmp_path: Path
) -> None:
    origin_id = create_origin(ws, tmp_path / "mine", audience="personal", label="Mine")
    before = ws.revision("sharing_draft")
    body = ws.client.post(
        f"/sharing/origins/{origin_id}/scope", json={"scope": ["user_notes"]}
    ).json()
    assert body["ok"] is True
    assert body["draft"]["scope"] == ["user_notes"]
    assert ws.revision("sharing_draft") == before + 1

    group_id = create_origin(ws, tmp_path / "group")
    refused = ws.client.post(
        f"/sharing/origins/{group_id}/scope", json={"scope": ["user_notes"]}
    ).json()
    assert refused["ok"] is False
    assert "ceiling" in refused["errors"][0]["message"]


def test_detach_drops_the_origin_and_bumps_its_revisions(
    ws: Workspace, tmp_path: Path
) -> None:
    origin_id = create_origin(ws, tmp_path / "group")
    origins_before = ws.revision("sharing_origins")
    draft_before = ws.revision("sharing_draft")
    body = ws.client.post(f"/sharing/origins/{origin_id}/detach").json()
    assert body == {"ok": True, "origin_id": origin_id, "detached": True, "warnings": []}
    assert ws.client.get("/sharing/origins").json() == []
    assert ws.revision("sharing_origins") > origins_before
    assert ws.revision("sharing_draft") > draft_before
    again = ws.client.post(f"/sharing/origins/{origin_id}/detach").json()
    assert again["ok"] is False


@pytest.mark.parametrize("state", ["prepared", "objects_written", "published"])
def test_scope_refuses_while_a_push_is_in_flight(
    ws: Workspace, tmp_path: Path, state: str
) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    set_attempt(ws, origin_id, state)
    draft_before = ws.revision("sharing_draft")

    scope = ws.client.post(f"/sharing/origins/{origin_id}/scope", json={"scope": []}).json()
    assert scope["ok"] is False
    assert f"is {state}" in scope["errors"][0]["message"]
    assert ws.revision("sharing_draft") == draft_before
    with pytest.raises(PublicationInProgressError):
        bookkeeping.select_scope(ws.store, origin_id, ())


@pytest.mark.parametrize("state", ["prepared", "objects_written", "published"])
def test_attach_rebinds_while_a_push_is_in_flight(
    ws: Workspace, tmp_path: Path, state: str
) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    set_attempt(ws, origin_id, state)
    attach = ws.client.post("/sharing/origins/attach", json={"folder": str(folder)}).json()
    assert attach["ok"] is True
    assert attach["origin"]["origin_id"] == origin_id


def test_a_rebind_resumes_a_push_whose_folder_moved(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R24: an attempt left `objects_written` because its origin folder went
    away is finished by `publish_attempt` once the folder, moved, is attached at
    its new path."""
    from openphysics.errors import PublicationUnverifiedError
    from openphysics.sharing.origin import OriginStore as _OriginStore
    from openphysics.sharing.publish import prepare_push, publish_attempt

    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    origin = bookkeeping.open_origin(ws.store, origin_id)
    attempt = prepare_push(ws.store, ws.backend.paths, origin, collaborator_name="Ada", scope=())

    def _gone(self: Any, manifest: Any, **kwargs: Any) -> str:
        raise OSError("the origin folder went away")

    with monkeypatch.context() as patched:
        patched.setattr(_OriginStore, "write_checkpoint", _gone)
        with pytest.raises(PublicationUnverifiedError):
            publish_attempt(ws.store, ws.backend.paths, origin, attempt.attempt_id)
    assert ws.store.get_sharing_publish_attempt(attempt.attempt_id)["state"] == "objects_written"

    moved = tmp_path / "moved" / "group"
    moved.parent.mkdir()
    shutil.move(str(folder), str(moved))
    rebound = ws.client.post("/sharing/origins/attach", json={"folder": str(moved)}).json()
    assert rebound["ok"] is True, rebound
    assert rebound["origin"]["folder"] == str(moved)

    resumed = bookkeeping.open_origin(ws.store, origin_id)
    assert resumed.root == moved
    checkpoint = publish_attempt(ws.store, ws.backend.paths, resumed, attempt.attempt_id)

    assert ws.store.get_sharing_publish_attempt(attempt.attempt_id)["state"] == "recorded"
    assert resumed.checkpoint_path(checkpoint.checkpoint_id).is_file()
    assert ws.backend.sharing_draft(origin_id)["base"]["checkpoint_id"] == checkpoint.checkpoint_id


@pytest.mark.parametrize(
    "state, warned",
    [
        ("previewed", False),
        ("prepared", False),
        ("objects_written", False),
        ("published", True),
        ("recorded", False),
        ("abandoned", False),
    ],
)
def test_detach_is_never_fenced_and_warns_exactly_on_a_published_attempt(
    ws: Workspace, tmp_path: Path, state: str, warned: bool
) -> None:
    """R24: detach drops the draft and every attempt, whatever its state, and
    names the checkpoint of an attempt it dropped `published` but not
    `recorded`."""
    origin_id = create_origin(ws, tmp_path / "group")
    checkpoint_id = "f" * 64
    set_attempt(ws, origin_id, state, checkpoint_id=checkpoint_id)

    body = ws.client.post(f"/sharing/origins/{origin_id}/detach").json()

    assert body["ok"] is True
    assert body["detached"] is True
    assert ws.client.get("/sharing/origins").json() == []
    assert ws.store.list_sharing_publish_attempts(origin_id=origin_id) == []
    if warned:
        [warning] = body["warnings"]
        assert warning["checkpoint_id"] == checkpoint_id
        assert checkpoint_id[:12] in warning["message"]
    else:
        assert body["warnings"] == []


def test_detach_is_not_refused_when_the_folder_is_gone(
    ws: Workspace, tmp_path: Path
) -> None:
    """The case R24 is for: a Push stuck in `objects_written` whose origin
    folder is gone for good can be neither finished nor abandoned."""
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    set_attempt(ws, origin_id, "objects_written")
    shutil.rmtree(folder)
    body = ws.client.post(f"/sharing/origins/{origin_id}/detach").json()
    assert body == {"ok": True, "origin_id": origin_id, "detached": True, "warnings": []}


# --- the unit read beyond units and project files ---------------------------------


def test_a_workspace_bookkeeping_unit_is_read_through_its_family(
    ws: Workspace, tmp_path: Path
) -> None:
    """A Personal checkpoint carries the other origins' drafts in its database;
    the read answers the unit as published."""
    group_id = create_origin(ws, tmp_path / "group")
    mine_id = create_origin(ws, tmp_path / "mine", audience="personal", label="Mine")
    checkpoint_id = push(ws, mine_id)

    response = ws.client.get(
        f"/sharing/origins/{mine_id}/checkpoints/{checkpoint_id}/unit",
        params={"family": "workspace_bookkeeping", "id": group_id},
    )
    assert response.status_code == 200, response.text
    content = response.json()["content"]
    assert content["origin_id"] == group_id
    assert content["label"] == "Group"
    assert content["audience"] == "collaborators"


def test_the_contents_read_lists_no_draft_of_another_origin(
    ws: Workspace, tmp_path: Path
) -> None:
    """A Diff side covers no family of the `bookkeeping` key, so the contents
    of a Personal checkpoint carrying another origin's draft list no row of it,
    while the unit read reads that draft."""
    group_id = create_origin(ws, tmp_path / "group")
    mine_id = create_origin(ws, tmp_path / "mine", audience="personal", label="Mine")
    checkpoint_id = push(ws, mine_id)
    base = f"/sharing/origins/{mine_id}/checkpoints/{checkpoint_id}"

    contents = ws.client.get(f"{base}/contents")
    assert contents.status_code == 200, contents.text
    families = {row["family"] for row in contents.json()["units"]}
    assert "research_context" in families and "workspace_bookkeeping" not in families
    unit = ws.client.get(f"{base}/unit", params={"family": "workspace_bookkeeping", "id": group_id})
    assert unit.status_code == 200, unit.text
    assert unit.json()["content"]["label"] == "Group"


def test_the_contents_read_refuses_an_id_that_is_no_origin_id_as_the_unit_read_does(
    ws: Workspace, four_states: dict[str, str]
) -> None:
    base = f"/sharing/origins/nope/checkpoints/{four_states['complete']}"
    contents = ws.client.get(f"{base}/contents")
    unit = ws.client.get(f"{base}/unit", params={"family": "research_context", "id": "project"})
    assert (contents.status_code, unit.status_code) == (400, 400)
    assert contents.json()["detail"] == unit.json()["detail"] == "Sharing origin not found: nope"


def test_a_directory_unit_lists_its_members_and_fields(
    ws: Workspace, tmp_path: Path
) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    checkpoint_id = write_import_checkpoint(
        handle(folder),
        import_id="imp-00000000000000aa",
        root="openphysics-imports/notes",
        members={"b.txt": b"bee\n", "a/one.txt": b"one\n"},
    )
    body = ws.client.get(
        f"/sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/unit",
        params={"family": "imported_material", "id": "imp-00000000000000aa"},
    ).json()
    assert body["shape"] == "directory"
    content = body["content"]
    assert content["path"] == "openphysics-imports/notes"
    assert content["fields"]["root"] == "openphysics-imports/notes"
    assert "entries" not in content["fields"]
    assert content["members"] == [
        {"path": "a/one.txt", "size": 4, "object": hashlib.sha256(b"one\n").hexdigest()},
        {"path": "b.txt", "size": 4, "object": hashlib.sha256(b"bee\n").hexdigest()},
    ]


def test_an_import_root_that_is_one_file_lists_itself_under_its_own_name(
    ws: Workspace, tmp_path: Path
) -> None:
    """A copy unit whose `root_kind` is `file` lists one entry under the root's
    own name; the read answers from that listing, whatever shape the
    materialization gave the root on disk."""
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    checkpoint_id = write_import_checkpoint(
        handle(folder),
        import_id="imp-00000000000000bb",
        root="openphysics-imports/paper.pdf",
        members={"paper.pdf": b"%PDF-1.7 not really\n"},
        file_root=True,
    )
    body = ws.client.get(
        f"/sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/unit",
        params={"family": "imported_material", "id": "imp-00000000000000bb"},
    ).json()
    content = body["content"]
    assert content["fields"]["root_kind"] == "file"
    assert content["members"] == [{
        "path": "paper.pdf", "size": 20,
        "object": hashlib.sha256(b"%PDF-1.7 not really\n").hexdigest(),
    }]


def test_a_large_file_is_read_as_its_size_alone(ws: Workspace, tmp_path: Path) -> None:
    big = ws.backend.paths.root / "write-up" / "big.bin"
    big.write_bytes(b"\x00\xff" * (600 * 1024))
    origin_id = create_origin(ws, tmp_path / "group")
    checkpoint_id = push(ws, origin_id)
    unit_id = file_unit_id(anchor_from_json({"kind": "project"}), "write-up/big.bin")
    content = ws.client.get(
        f"/sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/unit",
        params={"family": "research_file", "id": unit_id},
    ).json()["content"]
    assert content["size"] == 1200 * 1024
    assert "data" not in content and "encoding" not in content


def test_the_unit_read_needs_both_query_keys(
    ws: Workspace, four_states: dict[str, str]
) -> None:
    base = (
        f"/sharing/origins/{four_states['origin_id']}/checkpoints/"
        f"{four_states['complete']}/unit"
    )
    assert ws.client.get(base).status_code == 400
    assert ws.client.get(base, params={"family": "research_context"}).status_code == 400


# --- a folder that holds another origin --------------------------------------------


def test_a_folder_holding_another_origin_is_unavailable(
    ws: Workspace, tmp_path: Path
) -> None:
    """Availability is the bound folder holding *this* origin's identity file."""
    folder = tmp_path / "a"
    origin_id = create_origin(ws, folder, label="A")
    OriginStore.create(tmp_path / "b", label="B", audience="collaborators")
    shutil.rmtree(folder)
    shutil.copytree(tmp_path / "b", folder)

    [row] = ws.client.get("/sharing/origins").json()
    assert row["origin_id"] == origin_id
    assert row["available"] is False
    response = ws.client.get(f"/sharing/origins/{origin_id}/checkpoints")
    assert response.status_code == 400
    assert "does not hold it" in response.json()["detail"]
    report = ws.backend.sharing_discovery_pass()
    assert report.checkpoints_changed == ()


# --- a manifest the decoder accepts and the codec does not keep -------------


def _hostile(origin: OriginStore, raw: bytes) -> str:
    """Store ``raw`` under the name it hashes to, as a transport would deliver it."""
    import hashlib

    checkpoint_id = hashlib.sha256(raw).hexdigest()
    origin.checkpoint_path(checkpoint_id).parent.mkdir(parents=True, exist_ok=True)
    origin.checkpoint_path(checkpoint_id).write_bytes(raw)
    return checkpoint_id


def test_a_hostile_manifest_leaves_every_history_read_answering(
    ws: Workspace, tmp_path: Path
) -> None:
    """Nesting too deep for the decoder, and a lone surrogate in the collaborator
    name or a unit id, are `invalid`; in a later format they leave the checkpoint
    `unsupported` with no name. The listing, the single read and both `share.*`
    reads answer for the origin throughout."""
    import json

    from openphysics.mcp import share_tools
    from openphysics.mcp.registry import collect_registry
    from openphysics.service import BackendService

    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    origin = handle(folder)
    good = write_checkpoint(origin, name="Ada", created_at="2026-09-27T10:00:00Z", token="a")
    manifest = json.loads(origin.checkpoint_path(good).read_bytes())

    def escaped(**over: Any) -> bytes:
        return json.dumps({**manifest, **over}, sort_keys=True, separators=(",", ":")).encode()

    hostile = {
        "deep": _hostile(origin, b"[" * 100_000 + b"]" * 100_000),
        "name": _hostile(origin, escaped(collaborator_name="\ud800")),
        "settings": _hostile(
            origin,
            escaped(settings={"research_context": {"research_question": "\ud800", "conventions": []}}),
        ),
        "later_format": _hostile(
            origin, escaped(collaborator_name="\ud800", format_version=99)
        ),
    }

    listing = ws.client.get(f"/sharing/origins/{origin_id}/checkpoints")
    assert listing.status_code == 200, listing.text
    rows = {row["checkpoint_id"]: row for row in listing.json()["checkpoints"]}
    assert {case: rows[checkpoint]["arrival"] for case, checkpoint in hostile.items()} == {
        "deep": "invalid",
        "name": "invalid",
        "settings": "invalid",
        "later_format": "unsupported",
    }
    assert rows[good]["arrival"] == "complete" and rows[good]["collaborator_name"] == "Ada"
    for checkpoint in hostile.values():
        assert rows[checkpoint]["collaborator_name"] is None
        read = ws.client.get(f"/sharing/origins/{origin_id}/checkpoints/{checkpoint}")
        assert read.status_code == 200, read.text
        assert read.json()["manifest"] is None

    mcp = BackendService(ws.backend.paths.root, process="mcp")
    tools = collect_registry([share_tools])
    listed = tools["share.list_checkpoints"][1](mcp, origin_id=origin_id)
    assert _listed_states(listed) == {
        checkpoint: row["arrival"] for checkpoint, row in rows.items()
    }
    for checkpoint in hostile.values():
        one = tools["share.get_checkpoint"][1](mcp, origin_id=origin_id, checkpoint_id=checkpoint)
        assert one.startswith(f"Checkpoint {checkpoint} of origin {origin_id}:\n")
        assert "\n  Arrival: " in one and "Provenance" not in one


def _listed_states(listed: str) -> dict[str, str]:
    """Each checkpoint's arrival state as `share.list_checkpoints` renders it:
    the word after the row's colon, before any detail, keyed by the full id on
    the line beneath."""
    states: dict[str, str] = {}
    for row in listed.split("\n- ")[1:]:
        head, _, rest = row.partition("\n    id ")
        state = head.split(": ", 1)[1].split(";")[0].split(" (")[0].split(",")[0]
        states[rest.split("\n")[0]] = state
    return states


def test_attaching_an_origin_whose_label_does_not_encode_as_utf8_is_refused(
    ws: Workspace, tmp_path: Path
) -> None:
    """The origin file is malformed: the attach answers the refusal and writes
    nothing, where the label would otherwise reach the store."""
    import json

    folder = tmp_path / "group"
    OriginStore.create(folder, label="Group", audience="collaborators")
    path = folder / "openphysics-origin.json"
    payload = json.loads(path.read_bytes())
    payload["label"] = "Group \ud800"
    path.write_bytes(json.dumps(payload).encode("ascii"))
    before = ws.revision("sharing_origins")

    answer = ws.client.post("/sharing/origins/attach", json={"folder": str(folder)})

    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["ok"] is False and body["errors"][0]["message"]
    assert ws.store.list_sharing_origins() == []
    assert ws.revision("sharing_origins") == before


def test_a_database_that_is_not_well_formed_leaves_its_checkpoint_invalid(
    ws: Workspace, tmp_path: Path
) -> None:
    """A member row without its root row: the checkpoint is `invalid`, and the
    listing, the single read and a discovery pass answer."""
    from sharing_fixtures import write_rootless_member_checkpoint

    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    good = write_checkpoint(handle(folder), name="Ada", created_at="2026-09-27T10:00:00Z", token="a")
    deep = write_rootless_member_checkpoint(handle(folder), created_at="2026-09-27T10:01:00Z")

    listing = ws.client.get(f"/sharing/origins/{origin_id}/checkpoints")
    assert listing.status_code == 200, listing.text
    rows = {row["checkpoint_id"]: row for row in listing.json()["checkpoints"]}
    assert (rows[good]["arrival"], rows[deep]["arrival"]) == ("complete", "invalid")
    assert "has members and no root row" in rows[deep]["detail"]
    read = ws.client.get(f"/sharing/origins/{origin_id}/checkpoints/{deep}")
    assert read.status_code == 200 and read.json()["arrival"] == "invalid"
    ws.backend.sharing_discovery_pass()


def test_an_origin_file_nested_too_deep_is_malformed(ws: Workspace, tmp_path: Path) -> None:
    """Attached, its origin reads as unavailable and every read and pass
    answers; attaching such a folder is refused."""
    from sharing_fixtures import NESTED_TOO_DEEP

    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    write_checkpoint(handle(folder), name="Ada", created_at="2026-09-27T10:00:00Z", token="a")
    ws.backend.sharing_discovery_pass()
    (folder / "openphysics-origin.json").write_bytes(NESTED_TOO_DEEP)

    report = ws.backend.sharing_discovery_pass()
    assert report.availability_changed == (origin_id,)
    origins = ws.client.get("/sharing/origins")
    assert origins.status_code == 200, origins.text
    assert origins.json()[0]["available"] is False
    refused = ws.client.get(f"/sharing/origins/{origin_id}/checkpoints")
    assert refused.status_code == 400 and "does not hold it" in refused.text

    other = tmp_path / "other"
    other.mkdir()
    (other / "openphysics-origin.json").write_bytes(NESTED_TOO_DEEP)
    attached = ws.client.post("/sharing/origins/attach", json={"folder": str(other)})
    assert attached.status_code == 200, attached.text
    assert attached.json()["ok"] is False
    assert "malformed origin file" in attached.json()["errors"][0]["message"]
    assert [row["origin_id"] for row in ws.store.list_sharing_origins()] == [origin_id]


def test_directory_member_inspection_reads_only_a_named_member(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    checkpoint = write_import_checkpoint(handle(folder), import_id="imp-00000000000000aa", root="openphysics-imports/notes", members={"derivation.txt": b"theta <= 2 / lambda\n"})
    url = f"/sharing/origins/{origin_id}/checkpoints/{checkpoint}/unit"
    params = {"family": "imported_material", "id": "imp-00000000000000aa", "member": "derivation.txt"}
    # Complete cold materialization validation before counting inspection reads.
    warmed = ws.client.get(url, params={key: value for key, value in params.items() if key != "member"})
    assert warmed.status_code == 200, warmed.text
    from openphysics.sharing_surface import database

    original = database.published_payloads
    reads = []

    def counted(*args, **kwargs):
        reads.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(database, "published_payloads", counted)
    read = ws.client.get(url, params=params)
    assert read.status_code == 200, read.text
    assert read.json()["content"]["data"] == "theta <= 2 / lambda\n"
    assert len(reads) == 1
    params["member"] = "../../secret"
    assert ws.client.get(url, params=params).status_code == 400


# --- an object the origin no longer holds; a read that fails locally ----------


def _gone(digest: str) -> str:
    """How a read of an object the origin no longer holds is refused."""
    return (
        f"the file object {digest} a checkpoint names cannot be read yet: it is "
        "not in the origin"
    )


def _a_file_and_a_directory(ws: Workspace, tmp_path: Path) -> dict[str, Any]:
    """A complete checkpoint holding one file, and one holding a directory of
    two members, classified `complete` by a pass."""
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    origin = handle(folder)
    files = write_checkpoint(origin, name="Ada", created_at="2026-09-27T10:00:00Z", token="ada-1")
    directory = write_import_checkpoint(
        origin,
        import_id="imp-00000000000000aa",
        root="openphysics-imports/notes",
        members={"a.txt": b"aye\n", "b.txt": b"bee\n"},
    )
    ws.backend.sharing_discovery_pass()
    return {
        "origin_id": origin_id,
        "origin": origin,
        "files": files,
        "directory": directory,
        "file_id": file_unit_id(anchor_from_json({"kind": "project"}), "write-up/ada-1.tex"),
        "file_object": hashlib.sha256(object_payload("ada-1")).hexdigest(),
        "member_object": hashlib.sha256(b"bee\n").hexdigest(),
    }


def _reads(ws: Workspace, held: dict[str, Any]) -> dict[str, Any]:
    """The file unit, the directory unit and its member `b.txt`, read."""
    base = f"/sharing/origins/{held['origin_id']}/checkpoints"
    directory = {"family": "imported_material", "id": "imp-00000000000000aa"}
    return {
        "file": ws.client.get(
            f"{base}/{held['files']}/unit",
            params={"family": "research_file", "id": held["file_id"]},
        ),
        "directory": ws.client.get(f"{base}/{held['directory']}/unit", params=directory),
        "member": ws.client.get(
            f"{base}/{held['directory']}/unit", params={**directory, "member": "b.txt"}
        ),
        "other member": ws.client.get(
            f"{base}/{held['directory']}/unit", params={**directory, "member": "a.txt"}
        ),
    }


@pytest.mark.parametrize("materialization", ["reused", "built fresh"])
def test_a_read_whose_object_the_origin_no_longer_holds_is_refused_as_still_arriving(
    ws: Workspace, tmp_path: Path, materialization: str
) -> None:
    """The file's object, and an ordinary member's, removed from the origin of
    a `complete` checkpoint: the file read, the directory read and the
    member's read each answer 400, on a materialization reused and on one
    built by that read; the other member still reads."""
    held = _a_file_and_a_directory(ws, tmp_path)
    if materialization == "reused":
        assert {name: read.status_code for name, read in _reads(ws, held).items()} == {
            "file": 200, "directory": 200, "member": 200, "other member": 200,
        }
    held["origin"].object_path(held["file_object"]).unlink()
    held["origin"].object_path(held["member_object"]).unlink()

    reads = _reads(ws, held)

    assert reads["file"].status_code == 400
    assert reads["file"].json()["detail"] == _gone(held["file_object"])
    for name in ("directory", "member"):
        assert reads[name].status_code == 400, name
        assert reads[name].json()["detail"] == _gone(held["member_object"]), name
    assert reads["other member"].status_code == 200
    assert reads["other member"].json()["content"]["data"] == "aye\n"


def test_a_large_file_whose_object_is_gone_is_refused_by_its_size(
    ws: Workspace, tmp_path: Path
) -> None:
    """A file over the inspection limit is read by its size alone, which is
    then the read's only look at its object."""
    from sharing_fixtures import a_database, a_manifest, file_rows, put_checkpoint

    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    origin = handle(folder)
    big = origin.write_object(b"\x00\xff" * (600 * 1024))
    database = a_database(lambda conn: file_rows(conn, {"write-up/big.bin": big}))
    checkpoint_id = put_checkpoint(
        origin, a_manifest(origin, database, name="Ada", created_at="2026-09-27T10:00:00Z"), database
    )
    ws.backend.sharing_discovery_pass()
    url = f"/sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/unit"
    params = {
        "family": "research_file",
        "id": file_unit_id(anchor_from_json({"kind": "project"}), "write-up/big.bin"),
    }
    read = ws.client.get(url, params=params)
    assert read.status_code == 200, read.text
    assert read.json()["content"]["size"] == 1200 * 1024
    assert "data" not in read.json()["content"]

    origin.object_path(big).unlink()

    refused = ws.client.get(url, params=params)
    assert refused.status_code == 400
    assert refused.json()["detail"] == _gone(big)


def test_an_entry_at_an_objects_path_that_is_no_regular_file_is_an_unreadable_origin_file(
    ws: Workspace, tmp_path: Path
) -> None:
    """A directory in a member object's place is no object: the directory read,
    which takes each member's size alone, refuses it as a file of the origin
    that cannot be read."""
    held = _a_file_and_a_directory(ws, tmp_path)
    path = held["origin"].object_path(held["member_object"])
    path.unlink()
    path.mkdir()

    read = _reads(ws, held)["directory"]

    assert read.status_code == 400
    assert read.json()["detail"] == f"{path}: not a regular file"


def test_an_object_that_cannot_be_stated_is_an_unreadable_origin_file(
    ws: Workspace, tmp_path: Path
) -> None:
    """A member object whose directory cannot be searched, so its size cannot
    be taken for a reason other than its absence: the directory read refuses
    it as a file of the origin that cannot be read, naming it."""
    if sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0):
        pytest.skip("a directory's mode binds only an unprivileged user on POSIX")
    held = _a_file_and_a_directory(ws, tmp_path)
    path = held["origin"].object_path(held["member_object"])
    path.parent.chmod(0)
    try:
        read = _reads(ws, held)["directory"]
    finally:
        path.parent.chmod(0o700)

    assert read.status_code == 400
    assert read.json()["detail"] == f"{path}: Permission denied"


def _failing_rows(_conn: Any) -> Any:
    import sqlite3

    error = sqlite3.OperationalError("disk I/O error")
    error.sqlite_errorcode = sqlite3.SQLITE_IOERR_READ  # type: ignore[attr-defined]
    error.sqlite_errorname = "SQLITE_IOERR_READ"  # type: ignore[attr-defined]
    raise error


def _materialization_of(ws: Workspace, origin_id: str, checkpoint_id: str) -> Path:
    """The one materialization of the checkpoint in the workspace's cache."""
    cache = ws.backend.paths.openphysics_dir / "sharing" / "cache" / origin_id
    (root,) = (entry for entry in cache.glob(f"{checkpoint_id}.*") if entry.is_dir())
    return root


def test_a_unit_read_over_a_materialization_whose_rows_read_fails_locally_is_refused(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file row, and the directory's file and member rows, read through a
    finished materialization failing for a reason of the machine's: the file
    read, the directory read and the member's read answer a refusal naming it,
    and read again once the cause is gone."""
    from openphysics.sharing import database
    from openphysics.store import OpenPhysicsStore

    held = _a_file_and_a_directory(ws, tmp_path)
    assert {name: read.status_code for name, read in _reads(ws, held).items()} == {
        "file": 200, "directory": 200, "member": 200, "other member": 200,
    }

    with monkeypatch.context() as patch:
        patch.setattr(database, "checkpoint_file_rows", _failing_rows)
        patch.setattr(
            OpenPhysicsStore, "list_checkpoint_files", lambda self, **kwargs: _failing_rows(None)
        )
        reads = _reads(ws, held)
    for name, checkpoint in (
        ("file", held["files"]), ("directory", held["directory"]), ("member", held["directory"]),
    ):
        root = _materialization_of(ws, held["origin_id"], checkpoint)
        assert reads[name].status_code == 400, name
        assert reads[name].json()["detail"] == (
            "the checkpoint could not be read on this machine: disk I/O error "
            f"(SQLITE_IOERR_READ) (local copy in {root})"
        ), name

    assert {name: read.status_code for name, read in _reads(ws, held).items()} == {
        "file": 200, "directory": 200, "member": 200, "other member": 200,
    }


def test_a_unit_read_whose_lease_renewal_fails_locally_is_refused(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The renewal of a finished materialization's lease, which a read's store
    makes as it connects, failing with a plain `OSError`: the file read, the
    directory read and the member's read answer the refusal of a checkpoint
    not read on this machine, naming the materialization's directory, and
    read again once the cause is gone."""
    import errno

    from openphysics.sharing import materialize as materialize_module

    held = _a_file_and_a_directory(ws, tmp_path)
    assert {name: read.status_code for name, read in _reads(ws, held).items()} == {
        "file": 200, "directory": 200, "member": 200, "other member": 200,
    }

    def renew(self: Any) -> None:
        raise PermissionError(errno.EPERM, "Operation not permitted")

    with monkeypatch.context() as patch:
        patch.setattr(materialize_module._Lease, "renew", renew)
        reads = _reads(ws, held)
    for name, checkpoint in (
        ("file", held["files"]), ("directory", held["directory"]), ("member", held["directory"]),
    ):
        root = _materialization_of(ws, held["origin_id"], checkpoint)
        assert reads[name].status_code == 400, name
        assert reads[name].json()["detail"] == (
            "the checkpoint could not be read on this machine: [Errno 1] Operation not "
            f"permitted (local copy in {root})"
        ), name

    assert {name: read.status_code for name, read in _reads(ws, held).items()} == {
        "file": 200, "directory": 200, "member": 200, "other member": 200,
    }


#: The reads of a finished copy beside the unit read: each reads the file
#: checkpoint's copy, the Diff of two checkpoints the directory checkpoint's too.
_COPY_READS = (
    "contents", "workspace diff", "checkpoints diff", "pull preview", "move base preview",
)


def _copy_read(ws: Workspace, held: dict[str, Any], read: str) -> Any:
    """One of `_COPY_READS`, made through its route."""
    base = f"/sharing/origins/{held['origin_id']}"
    files = f"{held['origin_id']}:{held['files']}"
    if read == "contents":
        return ws.client.get(f"{base}/checkpoints/{held['files']}/contents")
    if read == "workspace diff":
        return ws.client.get("/sharing/diff", params={"left": "workspace", "right": files})
    if read == "checkpoints diff":
        directory = f"{held['origin_id']}:{held['directory']}"
        return ws.client.get("/sharing/diff", params={"left": directory, "right": files})
    operation = "pull" if read == "pull preview" else "move-base"
    return ws.client.post(f"{base}/{operation}/preview", json={"checkpoint": held["files"]})


def _answered(response: Any) -> Any:
    """A read's answer as two reads of the same state agree on it: a preview's
    without its fresh id."""
    assert response.status_code == 200, response.text
    body = response.json()
    if isinstance(body, dict):
        assert body.get("ok", True) is True, body
        body.pop("preview_id", None)
    return body


def _refusal(response: Any) -> str:
    """The sentence a read route's 400, or an operation's `ok: false`, answers."""
    body = response.json()
    if response.status_code == 400:
        return body["detail"]
    assert response.status_code == 200 and body["ok"] is False, response.text
    (error,) = body["errors"]
    return error["message"]


def _ioerr() -> Any:
    import sqlite3

    error = sqlite3.OperationalError("disk I/O error")
    error.sqlite_errorcode = sqlite3.SQLITE_IOERR_READ  # type: ignore[attr-defined]
    error.sqlite_errorname = "SQLITE_IOERR_READ"  # type: ignore[attr-defined]
    return error


def _store_fails_at(patch: pytest.MonkeyPatch, database: Path, at: int) -> None:
    """Every store connection to ``database`` counts its statements together,
    and the ``at``-th raises SQLite's local `SQLITE_IOERR_READ`."""
    import sqlite3

    from openphysics.store import _internal

    count = {"n": 0}

    class Failing(_internal._StoreConnection):
        def execute(self, *args: Any, **kwargs: Any) -> Any:
            count["n"] += 1
            if count["n"] == at:
                raise _ioerr()
            return super().execute(*args, **kwargs)

    real = sqlite3.connect
    target = database.resolve()

    def connect(path: Any, *args: Any, **kwargs: Any) -> Any:
        if (
            kwargs.get("factory") is _internal._StoreConnection
            and Path(os.fspath(path)).resolve() == target
        ):
            kwargs["factory"] = Failing
        return real(path, *args, **kwargs)

    patch.setattr(sqlite3, "connect", connect)


@pytest.mark.parametrize("read", _COPY_READS)
@pytest.mark.parametrize("fault", ["lease", "first statement", "later statement"])
def test_a_read_of_a_finished_copy_that_fails_locally_is_refused(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read: str, fault: str
) -> None:
    """With the copies built by a first read, the file checkpoint's copy
    failing for a reason of the machine's — its lease's renewal, or SQLite's
    local result code at its store's first statement or a later one — leaves
    the contents read, a Diff of the workspace or of two checkpoints, and a
    Pull or Move Base preview refusing in the words of a checkpoint not read on
    this machine, naming that copy's directory; with the cause gone each
    answers as before."""
    import errno

    from openphysics.sharing import materialize as materialize_module

    held = _a_file_and_a_directory(ws, tmp_path)
    before = _answered(_copy_read(ws, held, read))
    root = _materialization_of(ws, held["origin_id"], held["files"])
    real_renew = materialize_module._Lease.renew

    def renew(self: Any) -> None:
        if Path(self._directory).resolve() == root.resolve():
            raise PermissionError(errno.EPERM, "Operation not permitted")
        real_renew(self)

    with monkeypatch.context() as patch:
        if fault == "lease":
            patch.setattr(materialize_module._Lease, "renew", renew)
            reason = "[Errno 1] Operation not permitted"
        else:
            _store_fails_at(patch, root / "materialized.db", 1 if fault == "first statement" else 12)
            reason = "disk I/O error (SQLITE_IOERR_READ)"
        refused = _copy_read(ws, held, read)

    assert _refusal(refused) == (
        f"the checkpoint could not be read on this machine: {reason} (local copy in {root})"
    )
    assert _answered(_copy_read(ws, held, read)) == before


@pytest.mark.parametrize("at", [1, 12])
def test_a_workspace_diff_whose_own_store_fails_locally_is_not_refused_as_the_copys(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, at: int
) -> None:
    """The same SQLite error raised at the workspace's own store in a Diff of
    the workspace against a checkpoint is the workspace's failure, never worded
    as the checkpoint's copy."""
    import sqlite3

    held = _a_file_and_a_directory(ws, tmp_path)
    _answered(_copy_read(ws, held, "workspace diff"))

    with monkeypatch.context() as patch:
        _store_fails_at(patch, ws.backend.paths.db_path, at)
        try:
            text = _copy_read(ws, held, "workspace diff").text
        except sqlite3.OperationalError as raised:
            text = str(raised)

    assert "could not be read on this machine" not in text


def _a_file_choice(tmp_path: Path) -> tuple[Workspace, str, str, str, dict[str, Any]]:
    """Ours and theirs both edited the file a checkpoint carries; ours' Pull
    preview of theirs offers it as a choice. The workspace, the origin, the
    choice, theirs' object, the preview."""
    theirs = workspace(tmp_path / "theirs")
    notes = theirs.backend.paths.root / "write-up" / "notes.tex"
    notes.parent.mkdir(parents=True, exist_ok=True)
    notes.write_text("base\n")
    folder = tmp_path / "group"
    origin_id = create_origin(theirs, folder, audience="personal")
    first = push(theirs, origin_id)
    ours = workspace(tmp_path / "ours")
    assert ours.client.post("/sharing/origins/attach", json={"folder": str(folder)}).json()["ok"]
    previewed = ours.client.post(
        f"/sharing/origins/{origin_id}/pull/preview", json={"checkpoint": first}
    ).json()
    applied = ours.client.post(
        f"/sharing/origins/{origin_id}/pull",
        json={"preview_id": previewed["preview_id"], "choices": {}},
    ).json()
    assert applied["ok"] is True, applied
    notes.write_text("base\ntheir line\n")
    second = push(theirs, origin_id)
    (ours.backend.paths.root / "write-up" / "notes.tex").write_text("base\nour line\n")
    preview = ours.client.post(
        f"/sharing/origins/{origin_id}/pull/preview", json={"checkpoint": second}
    ).json()
    assert preview["ok"] is True, preview
    choice = f"unit:research_file:{file_unit_id(anchor_from_json({'kind': 'project'}), 'write-up/notes.tex')}"
    assert choice in {row["choice_id"] for row in preview["choices"]}
    return ours, origin_id, choice, hashlib.sha256(b"base\ntheir line\n").hexdigest(), preview


def test_preview_unit_read_of_a_kept_file_returns_the_result_identity_and_bytes(tmp_path: Path) -> None:
    ours, origin_id, choice_id, incoming_hash, preview = _a_file_choice(tmp_path)
    root = f"/sharing/origins/{origin_id}/pull"
    held = ours.client.post(f"{root}/resolve", json={
        "preview_id": preview["preview_id"], "choices": {choice_id: "keep_both"},
    }).json()
    assert held["ok"], held
    (event,) = held["plan"]["substitutions"]
    query = {"preview_id": held["preview_id"], "family": event["family"]}
    destination = ours.client.get(f"{root}/choice", params={**query, "id": event["to"]})
    assert destination.status_code == 200, destination.text
    (copy,) = [row for row in destination.json()["sides"] if row["content"] is not None]
    assert copy["id"] == event["to"]
    assert copy["side"] == "result"
    assert copy["content"]["path"] == parse_file_unit_id(event["to"])[1]
    assert copy["content"]["object"] == incoming_hash
    assert copy["content"]["data"] == "base\ntheir line\n"
    source = ours.client.get(f"{root}/choice", params={**query, "id": event["from"], "published": "true"})
    assert source.status_code == 200, source.text
    (before,) = source.json()["sides"]
    assert before["id"] == event["from"]
    assert before["content"]["path"] == "write-up/notes.tex"
    assert before["content"]["data"] == copy["content"]["data"]


@pytest.mark.parametrize("damage", ["gone", "unreadable", "torn"])
def test_a_choice_read_answers_a_side_whose_object_is_gone_or_unreadable_without_its_bytes(
    tmp_path: Path, damage: str
) -> None:
    """A side whose object is gone, or there and unreadable, answers 200
    without its size and bytes; one there that does not verify refuses."""
    if damage == "unreadable" and (
        sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0)
    ):
        pytest.skip("a file's mode binds only an unprivileged user on POSIX")
    ours, origin_id, choice, theirs_object, preview = _a_file_choice(tmp_path)
    path = handle(tmp_path / "group").object_path(theirs_object)
    if damage == "gone":
        path.unlink()
    elif damage == "unreadable":
        path.chmod(0)
    else:
        path.write_bytes(b"base\ntorn line\n")
    try:
        read = ours.client.get(
            f"/sharing/origins/{origin_id}/pull/choice",
            params={"preview_id": preview["preview_id"], "choice_id": choice},
        )
    finally:
        if damage == "unreadable":
            path.chmod(0o600)

    if damage == "torn":
        assert read.status_code == 400
        assert "cannot be read yet" in read.json()["detail"]
        return
    assert read.status_code == 200, read.text
    side = next(
        row["content"] for row in read.json()["sides"]
        if row["side"] != "workspace" and row["content"] and row["content"].get("object") == theirs_object
    )
    assert "size" not in side and "data" not in side


@pytest.mark.parametrize("policy", ["buildable", "do_not_build"])
def test_preview_unit_read_follows_a_papers_aligned_identity(tmp_path: Path, policy: str) -> None:
    theirs = workspace(tmp_path / "theirs")
    ours = workspace(tmp_path / "ours")
    folder = tmp_path / "group"
    origin_id = create_origin(theirs, folder, audience="personal")
    root = f"/sharing/origins/{origin_id}"
    assert ours.client.post("/sharing/origins/attach", json={"folder": str(folder)}).json()["ok"]
    for ws in (theirs, ours):
        assert ws.client.post(f"{root}/scope", json={"scope": ["restricted_literature"]}).json()["ok"]
    identifiers = {"arxiv_id": "2501.00009"}
    theirs.store.upsert_paper_metadata({
        **identifiers, "inspire_texkey": "Sub:2025", "title": "Their paper", "build_policy": policy,
    }, actor="human")
    ours.store.upsert_paper_metadata({**identifiers, "title": "Our paper"}, actor="human")
    checkpoint = push(theirs, origin_id)
    preview = ours.client.post(f"{root}/pull/preview", json={"checkpoint": checkpoint}).json()
    assert preview["ok"], preview
    paper_id = "arxiv:2501.00009"
    choices = [choice for choice in preview["choices"] if choice["unit"]["id"] == paper_id]
    contribution = next(choice["contribution"] for choice in choices if choice["contribution"])
    family = "restricted_literature_entry" if policy == "do_not_build" else "literature_entry"
    assert (contribution["family"], contribution["id"]) == (family, paper_id)
    checkpoint_unit = f"{root}/checkpoints/{checkpoint}/unit"
    for requested in ("literature_entry", "restricted_literature_entry"):
        assert ours.client.get(checkpoint_unit, params={"family": requested, "id": paper_id}).status_code == 400
    exact = ours.client.get(checkpoint_unit, params={"family": family, "id": "texkey:Sub:2025"})
    assert exact.status_code == 200, exact.text

    ours.store.upsert_paper_metadata({**identifiers, "title": "Changed after preview"}, actor="human")
    read = ours.client.get(f"{root}/pull/choice", params={
        "preview_id": preview["preview_id"], "family": family, "id": paper_id,
    })
    assert read.status_code == 200, read.text
    sides = {row["side"]: row for row in read.json()["sides"] if row["content"] is not None}
    assert sides["workspace"]["content"]["title"] == "Our paper"
    incoming = sides[f"{origin_id}:{checkpoint}"]
    assert incoming["family"] == family
    assert incoming["content"]["title"] == "Their paper"

    published = ours.client.get(f"{root}/pull/choice", params={
        "preview_id": preview["preview_id"], "family": family, "id": "texkey:Sub:2025",
        "published": "true",
    })
    assert published.status_code == 200, published.text
    (source,) = published.json()["sides"]
    assert source["id"] == "texkey:Sub:2025"
    assert source["content"]["title"] == "Their paper"

    choice = ours.client.get(f"{root}/pull/choice", params={
        "preview_id": preview["preview_id"], "choice_id": choices[0]["choice_id"],
    })
    assert choice.status_code == 200, choice.text
    assert {row["content"]["title"] for row in choice.json()["sides"] if row["content"]} == {
        "Our paper", "Their paper",
    }


@pytest.mark.parametrize("operation", ["pull", "move-base"])
def test_preview_unit_read_requires_a_complete_and_unambiguous_selector(ws: Workspace, operation: str) -> None:
    path = f"/sharing/origins/origin-test/{operation}/choice"
    for selector in ({"family": "node"}, {"id": "node-a"}, {"published": "true"},
                     {"family": "node", "id": "node-a", "choice_id": "unit:node:node-a"}):
        response = ws.client.get(path, params={"preview_id": "preview-test", **selector})
        assert response.status_code == 400
        assert response.json()["detail"].startswith("A preview unit read requires")


@pytest.mark.parametrize("operation", ["pull", "move-base"])
def test_preview_reads_refuse_duplicate_and_malformed_selectors(ws: Workspace, operation: str) -> None:
    path = f"/sharing/origins/origin-test/{operation}/choice"
    unit_query = "preview_id=prev-test&family=node&id=node-a"
    malformed = [
        (f"{unit_query}&published={value}", "The 'published' selector must be 'true' or 'false'.")
        for value in ("", "1", "no", "TRUE")
    ]
    malformed.extend([
        (f"{unit_query}&family=node", "The preview inspection query repeats 'family'."),
        (f"{unit_query}&published=true&published=false", "The preview inspection query repeats 'published'."),
        ("preview_id=prev-test&choice_id=choice&published=false", "A preview unit read requires"),
        ("preview_id=prev-test&choice_id=choice&published=true", "A preview unit read requires"),
        ("preview_id=prev-test&choice_id=choice&choice_id=other", "The preview inspection query repeats 'choice_id'."),
        ("preview_id=prev-test&choice_id=%00", "The preview inspection query has an invalid 'choice_id' value."),
        ("preview_id=prev-test&choice_id=%FF", "The request URL must use valid UTF-8 percent encoding."),
    ])
    for query, sentence in malformed:
        response = ws.client.get(f"{path}?{query}")
        assert response.status_code == 400, response.text
        assert response.json()["detail"].startswith(sentence)


@pytest.mark.parametrize(
    ("path", "keys"),
    [
        ("/sharing/workspace/unit", ("family", "id")),
        ("/sharing/origins/origin-test/pull/choice", ("preview_id", "choice_id")),
        ("/sharing/origins/origin-test/move-base/choice", ("preview_id", "choice_id")),
    ],
)
def test_inspection_reads_require_both_query_keys(
    ws: Workspace, path: str, keys: tuple[str, str]
) -> None:
    for params in ({}, {keys[0]: "value"}, {keys[1]: "value"}, {keys[0]: "", keys[1]: "value"}):
        response = ws.client.get(path, params=params)
        assert response.status_code == 400, response.text
        assert response.json()["detail"] == f"query must include '{keys[0]}' and '{keys[1]}'."


# --- the workspace unit read and the install fence (sharing.md § diff.py) -------

#: The fence's refusal of a read a change of the draft crossed.
_CROSSED = "The origin draft changed while the workspace was being read; try again."

_INTRO = file_unit_id(anchor_from_json({"kind": "project"}), "write-up/intro.tex")


def _an_onboarded_directory(ws: Workspace) -> str:
    """A copied import of two files under `openphysics-imports/`, recorded as
    onboarded; its import id."""
    root = ws.backend.paths.root / "openphysics-imports" / "notes"
    root.mkdir(parents=True)
    (root / "a.txt").write_text("aye\n", encoding="utf-8")
    (root / "b.txt").write_text("bee\n", encoding="utf-8")
    ws.store.set_onboarded_files([{
        "import_id": "imp-00000000000000bb",
        "path": "openphysics-imports/notes",
        "build_policy": "do_not_build",
    }])
    return "imp-00000000000000bb"


def test_preview_directory_reads_carry_sizes_of_the_held_versions(ws: Workspace, tmp_path: Path) -> None:
    identity = _an_onboarded_directory(ws)
    folder = tmp_path / "group"
    origin_id = create_origin(ws, folder)
    incoming_data = b"incoming member\n"
    relative_root = "openphysics-imports/notes"
    checkpoint = write_import_checkpoint(handle(folder), import_id=identity, root=relative_root,
                                         members={"a.txt": incoming_data})
    root = f"/sharing/origins/{origin_id}/pull"
    preview = ws.client.post(f"{root}/preview", json={"checkpoint": checkpoint}).json()
    assert preview["ok"], preview
    choice = next(choice for choice in preview["choices"] if choice["unit"]["id"] == identity)
    (ws.backend.paths.root / relative_root / "a.txt").write_text("changed after preview")
    for query in ({"choice_id": choice["choice_id"]}, {"family": "imported_material", "id": identity}):
        response = ws.client.get(f"{root}/choice", params={"preview_id": preview["preview_id"], **query})
        assert response.status_code == 200, response.text
        held = {row["side"]: row["content"] for row in response.json()["sides"] if row["content"]}
        assert held["workspace"]["members"][0] == {
            "path": "a.txt", "object": hashlib.sha256(b"aye\n").hexdigest(), "size": 4,
        }
        assert held[f"{origin_id}:{checkpoint}"]["members"] == [{
            "path": "a.txt", "object": hashlib.sha256(incoming_data).hexdigest(), "size": len(incoming_data),
        }]


def _draft_moved_before(ws: Workspace, real: Any) -> Any:
    """``real``, called once the `sharing_draft` revision has moved, as a
    finished install or a scope selection moves it."""

    def read(*args: Any, **kwargs: Any) -> Any:
        ws.store.bump_revisions(["sharing_draft"])
        return real(*args, **kwargs)

    return read


@pytest.mark.parametrize("shape", ["file", "directory"])
def test_a_workspace_read_of_a_file_or_a_directory_a_draft_change_crossed_is_refused(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    """The `sharing_draft` revision moved between the unit's rows and the read
    of its file, or of its directory's members: the read answers 400 with the
    fence's sentence, as a Diff of the workspace does; read again, it
    answers."""
    from openphysics import sharing_surface

    if shape == "file":
        params = {"family": "research_file", "id": _INTRO}
        read = "file_object_read"
    else:
        params = {"family": "imported_material", "id": _an_onboarded_directory(ws)}
        read = "root_members"
    assert ws.client.get("/sharing/workspace/unit", params=params).status_code == 200

    with monkeypatch.context() as patch:
        patch.setattr(
            sharing_surface, read, _draft_moved_before(ws, getattr(sharing_surface, read))
        )
        crossed = ws.client.get("/sharing/workspace/unit", params=params)

    assert crossed.status_code == 400, crossed.text
    assert crossed.json()["detail"] == _CROSSED
    assert ws.client.get("/sharing/workspace/unit", params=params).status_code == 200


@pytest.mark.parametrize("shape", ["file", "directory"])
def test_a_change_of_the_draft_after_the_snapshot_and_before_the_first_sample_is_refused(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    """The `sharing_draft` revision moves after the read transaction's snapshot
    and before the fence's first sample: the sample is read from the snapshot,
    so the read that the move crossed is refused."""
    if shape == "file":
        params = {"family": "research_file", "id": _INTRO}
    else:
        params = {"family": "imported_material", "id": _an_onboarded_directory(ws)}
    real = ws.store.get_sharing_read_boundary
    calls: list[Any] = []

    def boundary(*args: Any, **kwargs: Any) -> Any:
        calls.append(kwargs.get("conn"))
        if len(calls) == 1:
            ws.store.bump_revisions(["sharing_draft"])
        return real(*args, **kwargs)

    monkeypatch.setattr(ws.store, "get_sharing_read_boundary", boundary)

    crossed = ws.client.get("/sharing/workspace/unit", params=params)

    assert crossed.status_code == 400, crossed.text
    assert crossed.json()["detail"] == _CROSSED


def test_a_workspace_read_of_a_record_a_draft_change_crossed_answers(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A unit family's record is read from one snapshot of the database: the
    `sharing_draft` revision moved while it is read leaves the read
    answering."""
    from openphysics.sharing.families import family_for

    serializer = family_for("operational_preferences")
    monkeypatch.setattr(
        serializer, "serialize", _draft_moved_before(ws, serializer.serialize)
    )
    before = ws.revision("sharing_draft")

    read = ws.client.get(
        "/sharing/workspace/unit", params={"family": "operational_preferences", "id": "project"}
    )

    assert read.status_code == 200, read.text
    assert ws.revision("sharing_draft") > before


@pytest.fixture()
def committing(ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Another store holding an install marker on the workspace, in
    `committing`, and the poll a connection makes for it made short; the store
    that holds it clears it."""
    from openphysics.store import OpenPhysicsStore, _internal

    monkeypatch.setattr(_internal, "_INSTALL_POLL_SECONDS", 0.05)
    installer = OpenPhysicsStore(ws.backend.paths.root)
    installer.attach_sharing_origin(
        "origin-0123456789abcdef", label="Group", audience="collaborators",
        format_version=1, folder_path=str(tmp_path / "group"),
    )
    installer.ensure_sharing_draft("origin-0123456789abcdef", scope=())
    installer.begin_sharing_install(
        operation="pull", origin_id="origin-0123456789abcdef", checkpoint_id="c" * 64,
        holder_token="tok-installer", staging_dir=".openphysics/sharing/staging/inst-1",
        journal_path=".openphysics/sharing/staging/inst-1/journal.jsonl",
    )
    installer.set_sharing_install_phase("committing", holder_token="tok-installer")
    return installer


def test_a_workspace_read_of_a_file_begun_while_an_install_commits_waits_for_it(
    ws: Workspace, committing: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read waits as any store read does (§ The marker): it answers once
    the install clears inside the wait, and refuses as an install in progress
    where it does not."""
    import threading
    import time

    from openphysics.store import _internal

    params = {"family": "research_file", "id": _INTRO}
    monkeypatch.setattr(_internal, "_INSTALL_WAIT_SECONDS", 0.5)
    started = time.monotonic()
    refused = ws.client.get("/sharing/workspace/unit", params=params)
    assert time.monotonic() - started >= 0.5
    assert refused.status_code == 400, refused.text
    assert "is in its committing phase" in refused.json()["detail"]

    monkeypatch.setattr(_internal, "_INSTALL_WAIT_SECONDS", 20.0)
    clearing = threading.Timer(
        0.3, lambda: committing.clear_sharing_install(holder_token="tok-installer")
    )
    clearing.start()
    started = time.monotonic()
    try:
        read = ws.client.get("/sharing/workspace/unit", params=params)
    finally:
        clearing.join(timeout=20)
    assert time.monotonic() - started >= 0.25
    assert read.status_code == 200, read.text
    assert read.json()["content"]["path"] == "write-up/intro.tex"
