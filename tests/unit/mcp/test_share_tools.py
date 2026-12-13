"""The ``share.*`` tools, per daemon-api-contract.md §Agent MCP sharing tools.

Each tool answers in an MCP-process ``BackendService`` with no daemon running,
through the sharing library in that process, and renders through its
``formatting/share.py`` formatter. None writes anything to the workspace.

The checkpoints are built here, through the store's writers and a real Push: a
test's own directory alone is on the import path.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import random
import sqlite3
from pathlib import Path
from typing import Any, Sequence

import pytest

from openphysics.errors import CheckpointIncompleteError, NotFoundError, ValidationError
from openphysics.formatting._style import head_with_remainder
from openphysics.mcp import share_tools, workflow_tools
from openphysics.mcp.registry import collect_registry
from openphysics.service import BackendService
from openphysics.sharing import bookkeeping
from openphysics.sharing import SHARING_FORMAT_VERSION
from openphysics.sharing.canonical import file_unit_id
from openphysics.sharing.families import FAMILY_NAMES
from openphysics.sharing.origin import OriginStore
from openphysics.sharing.publish import prepare_push, publish_attempt
from openphysics.sharing.types import CheckpointDatabase, CreatedWith, FileAnchor, Manifest
from openphysics.store import SCHEMA_VERSION, ensure_project


REGISTRY = collect_registry([share_tools])


def _call(backend: BackendService, tool_id: str, **kwargs: Any) -> str:
    _metadata, handler = REGISTRY[tool_id]
    return handler(backend, **kwargs)


@pytest.fixture()
def setup(tmp_path: Path) -> dict[str, Any]:
    root = tmp_path / "project"
    root.mkdir()
    store = ensure_project(root)
    intro = root / "write-up" / "intro.tex"
    intro.parent.mkdir(parents=True)
    intro.write_text("hello\n", encoding="utf-8")
    origin = OriginStore.create(tmp_path / "group", label="Group", audience="collaborators")
    origin_id = origin.identity().origin_id
    bookkeeping.attach_origin(store, origin.identity(), origin.root)
    attempt = prepare_push(store, store.paths, origin, collaborator_name="Ada", scope=())
    complete = publish_attempt(store, store.paths, origin, attempt.attempt_id).checkpoint_id
    # A manifest whose database has not arrived.
    arriving = origin.write_checkpoint(
        Manifest(
            format_version=SHARING_FORMAT_VERSION,
            origin=origin_id,
            collaborator_name="Bob",
            created_at="2026-09-27T09:00:00Z",
            created_with=CreatedWith(backend="0.1.16"),
            database=CheckpointDatabase(
                hash="a" * 64, size=4096, raw_size=65536, schema_version=SCHEMA_VERSION
            ),
            settings={"research_context": {"research_question": "", "conventions": []}},
        )
    )
    return {
        "backend": BackendService(root, process="mcp"),
        "origin_id": origin_id,
        "complete": complete,
        "arriving": arriving,
    }


def _workspace_state(backend: BackendService) -> tuple[Any, ...]:
    with sqlite3.connect(backend.paths.db_path) as conn:
        drafts = conn.execute("SELECT * FROM sharing_drafts").fetchall()
        attempts = conn.execute("SELECT attempt_id, state FROM sharing_publish_attempts").fetchall()
        changes = conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0]
    return (backend.store.get_revision_snapshot(), drafts, attempts, changes)


def test_the_four_tools_answer_read_only_naming_their_snapshot(setup: dict[str, Any]) -> None:
    backend = setup["backend"]
    origin_id = setup["origin_id"]
    complete = setup["complete"]
    before = _workspace_state(backend)

    origins = _call(backend, "share.list_origins")
    assert origins.startswith(f"Attached origins (1):\n- {origin_id} `Group`, collaborators: ")

    listing = _call(backend, "share.list_checkpoints", origin_id=origin_id)
    assert listing.startswith(f"Checkpoints of origin {origin_id} (2, oldest first):\n")
    assert f"\n    id {setup['arriving']}\n" in listing and listing.endswith(f"\n    id {complete}")
    assert (
        "- pushed by Bob at 2026-09-27T09:00:00Z: arriving (the database is not yet available); "
        "no parents." in listing
    )
    assert "- pushed by Ada at " in listing and ": complete; no parents." in listing

    checkpoint = _call(backend, "share.get_checkpoint", origin_id=origin_id, checkpoint_id=complete)
    assert checkpoint.startswith(f"Checkpoint {complete} of origin {origin_id}:\n  Pushed by Ada at ")
    assert "\n  Arrival: complete.\n" in checkpoint and "\n  Provenance: none.\n" in checkpoint
    arriving = _call(
        backend, "share.get_checkpoint", origin_id=origin_id, checkpoint_id=setup["arriving"]
    )
    assert (
        "\n  Pushed by Bob at 2026-09-27T09:00:00Z, with engine 0.1.16.\n"
        "  Arrival: arriving (the database is not yet available).\n" in arriving
    )

    unit = _call(
        backend,
        "share.inspect",
        origin_id=origin_id,
        checkpoint_id=complete,
        family="research_context",
        unit_id="project",
    )
    assert unit == (
        f"research context project in checkpoint {complete} of origin {origin_id}:\n  No fields set."
    )

    assert _workspace_state(backend) == before, "a share tool wrote to the workspace"


def test_a_read_that_cannot_answer_raises_its_domain_error(setup: dict[str, Any]) -> None:
    backend = setup["backend"]
    with pytest.raises(CheckpointIncompleteError):
        _call(
            backend,
            "share.inspect",
            origin_id=setup["origin_id"],
            checkpoint_id=setup["arriving"],
            family="guidance_entry",
            unit_id="g1",
        )
    with pytest.raises(NotFoundError):
        _call(backend, "share.list_checkpoints", origin_id="origin-0000000000000000")


def test_the_tools_are_read_only_and_sharing_classified() -> None:
    assert sorted(REGISTRY) == [
        "share.diff",
        "share.get_checkpoint",
        "share.inspect",
        "share.list_checkpoints",
        "share.list_contents",
        "share.list_origins",
    ]
    for metadata, _handler in REGISTRY.values():
        assert metadata.namespace == "share"
        assert metadata.classification == "sharing"
        assert metadata.capability_owner is None


def test_share_diff_names_both_snapshots_and_installs_nothing(setup: dict[str, Any]) -> None:
    backend = setup["backend"]
    right = f"{setup['origin_id']}:{setup['complete']}"
    before = _workspace_state(backend)

    diff = _call(backend, "share.diff", left="workspace", right=right)

    assert diff.startswith(f"Diff: left workspace; right {right}.\nNo differences in the ")
    assert "\nNot compared, outside the right side's scope: " in diff and "user_note_file" in diff
    assert _workspace_state(backend) == before, "share.diff wrote to the workspace"
    with pytest.raises(CheckpointIncompleteError):
        _call(
            backend,
            "share.diff",
            left="workspace",
            right=f"{setup['origin_id']}:{setup['arriving']}",
        )


def test_share_diff_and_the_diff_route_agree_byte_for_byte(setup: dict[str, Any]) -> None:
    """The tool in the MCP process and the route in the daemon answer one payload
    for one pair: the tool's text is the route's payload rendered."""
    from fastapi.testclient import TestClient

    from openphysics.daemon import create_app

    mcp_backend = setup["backend"]
    daemon_backend = BackendService(mcp_backend.paths.root, process="daemon")
    client = TestClient(create_app(service=daemon_backend))
    intro = mcp_backend.paths.root / "write-up" / "intro.tex"
    intro.write_text("hello again\n", encoding="utf-8")
    pair = {"left": f"{setup['origin_id']}:{setup['complete']}", "right": "workspace"}

    route = client.get("/sharing/diff", params=pair)
    tool = _call(mcp_backend, "share.diff", **pair)

    assert route.status_code == 200, route.text
    assert mcp_backend.formatting.format_share_diff(route.json()) == tool
    assert route.json()["families"]["research_file"]["changed"] == [
        {
            "family": "research_file",
            "anchor": {"kind": "project"},
            "path": "write-up/intro.tex",
            "name": "write-up/intro.tex",
        }
    ]
    assert (
        '\nChanged (1):\n  - file write-up/intro.tex ([{"kind":"project"},"write-up/intro.tex"]) [research_file]\n'
        in tool
    )


_FIRST_NOTES = "Private derivation to revisit"
_SECOND_NOTES = "Private correction to the derivation"


@pytest.fixture()
def node_notes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    root = tmp_path / "author"
    root.mkdir()
    store = ensure_project(root)
    origin = OriginStore.create(tmp_path / "group", label="Group", audience="collaborators")
    origin_id = origin.identity().origin_id
    bookkeeping.attach_origin(store, origin.identity(), origin.root)
    store.store_node(
        label="RESULT", description="A result", content="x = 1", notes=_FIRST_NOTES,
        variables_introduced=[], variables_used=[], assumptions=[], actor="human",
    )
    result = store.get_node("RESULT").node
    monkeypatch.setattr("openphysics.store.node_writes.utc_now", lambda: result.updated_at)

    def push() -> str:
        attempt = prepare_push(store, store.paths, origin, collaborator_name="Ada", scope=())
        return publish_attempt(store, store.paths, origin, attempt.attempt_id).checkpoint_id

    first = push()
    store.store_node(label="RESULT", notes=_SECOND_NOTES, may_update=True, actor="human")
    with sqlite3.connect(store.paths.db_path) as conn:
        (event,) = conn.execute("SELECT uid FROM change_log WHERE field = 'notes'").fetchone()
    second = push()
    return {
        "root": root, "origin": origin, "origin_id": origin_id, "uid": result.uid,
        "first": first, "second": second, "event": event,
        "backend": BackendService(root, process="mcp"),
    }


def test_checkpoint_node_inspection_keeps_notes_for_the_human(node_notes: dict[str, Any]) -> None:
    backend = node_notes["backend"]
    args = {
        "origin_id": node_notes["origin_id"], "checkpoint_id": node_notes["second"],
        "family": "node", "unit_id": node_notes["uid"],
    }
    human = BackendService(node_notes["root"], process="daemon").sharing_unit(**args)
    assert human["content"]["notes"] == _SECOND_NOTES
    assert _SECOND_NOTES in backend.formatting.format_share_inspect(human)

    agent = _call(backend, "share.inspect", **args)
    assert "x = 1" in agent
    assert _SECOND_NOTES not in agent


def test_checkpoint_change_event_inspection_keeps_note_values_for_the_human(
    node_notes: dict[str, Any],
) -> None:
    backend = node_notes["backend"]
    args = {
        "origin_id": node_notes["origin_id"], "checkpoint_id": node_notes["second"],
        "family": "change_event", "unit_id": node_notes["event"],
    }
    human = BackendService(node_notes["root"], process="daemon").sharing_unit(**args)
    assert human["content"]["old_value"] == _FIRST_NOTES
    assert human["content"]["new_value"] == _SECOND_NOTES

    agent = _call(backend, "share.inspect", **args)
    assert "field: notes" in agent
    assert _FIRST_NOTES not in agent
    assert _SECOND_NOTES not in agent


def test_live_change_log_keeps_node_note_values_for_the_human(node_notes: dict[str, Any]) -> None:
    args = {"operations": ["update"], "target_kinds": ["node"]}
    human = BackendService(node_notes["root"], process="daemon").get_changes(**args)
    event, = human["changes"]
    assert (event["old_value"], event["new_value"]) == (_FIRST_NOTES, _SECOND_NOTES)

    agent = workflow_tools.workflow_get_changes(node_notes["backend"], **args)
    assert "[notes]" in agent
    assert _FIRST_NOTES not in agent
    assert _SECOND_NOTES not in agent


@pytest.mark.parametrize("with_content_edit", [False, True])
def test_agent_diff_ignores_the_node_notes_field(
    node_notes: dict[str, Any], with_content_edit: bool,
) -> None:
    backend = node_notes["backend"]
    if with_content_edit:
        backend.store.store_node(label="RESULT", content="x = 2", may_update=True, actor="human")
    left = f"{node_notes['origin_id']}:{node_notes['first']}"
    human = BackendService(node_notes["root"], process="daemon").sharing_diff(left, "workspace")
    changed, = human["families"]["node"]["changed"]
    assert set(changed["fields"]) == ({"notes", "content"} if with_content_edit else {"notes"})

    agent = _call(backend, "share.diff", left=left, right="workspace")
    assert _FIRST_NOTES not in agent
    assert _SECOND_NOTES not in agent
    changed_node = f"node RESULT ({node_notes['uid']})"
    if with_content_edit:
        assert f"{changed_node}: content\n" in agent
    else:
        assert changed_node not in agent
    assert ": notes" not in agent


@pytest.mark.parametrize("family", [None, "node", "change_event"])
def test_sharing_contents_lists_names_without_node_note_values(
    node_notes: dict[str, Any], family: str | None,
) -> None:
    args = {"origin_id": node_notes["origin_id"], "checkpoint_id": node_notes["second"]}
    human = BackendService(node_notes["root"], process="daemon").sharing_contents(**args)
    node_row = next(row for row in human["units"] if row["id"] == node_notes["uid"])
    assert node_row["name"] == "RESULT"
    assert _FIRST_NOTES not in str(human) and _SECOND_NOTES not in str(human)

    agent = _call(node_notes["backend"], "share.list_contents", **args, family=family)
    assert {None: "node: 1", "node": "RESULT", "change_event": node_notes["event"]}[family] in agent
    assert _FIRST_NOTES not in agent and _SECOND_NOTES not in agent


@pytest.mark.parametrize("operation", ["pull", "move_base"])
def test_preview_and_choice_reads_are_human_routes(
    tmp_path: Path, node_notes: dict[str, Any], operation: str,
) -> None:
    root = tmp_path / "recipient"
    root.mkdir()
    store = ensure_project(root)
    human = BackendService(root, process="daemon")
    origin_id = node_notes["origin_id"]
    human.sharing_attach_origin(folder=str(node_notes["origin"].root))
    base = human.sharing_move_base_preview(origin_id, checkpoint=node_notes["first"])
    assert human.sharing_move_base(origin_id, preview_id=base["preview_id"], choices={})["applied"]
    store.store_node(label="RESULT", notes="Recipient scratchpad", may_update=True, actor="human")

    prepare = human.sharing_pull_preview if operation == "pull" else human.sharing_move_base_preview
    preview = prepare(origin_id, checkpoint=node_notes["second"])
    assert _SECOND_NOTES not in str(preview)
    choice_id = f"field:node:{node_notes['uid']}:notes"
    assert choice_id in preview["unresolved"]
    choice = human.sharing_preview_choice(
        origin_id, operation, preview_id=preview["preview_id"], choice_id=choice_id,
    )
    assert {"Recipient scratchpad", _SECOND_NOTES} <= {
        side["content"]["notes"] for side in choice["sides"] if side["content"]
    }
    assert set(REGISTRY) == {
        "share.list_origins", "share.list_checkpoints", "share.get_checkpoint",
        "share.list_contents", "share.inspect", "share.diff",
    }


def test_the_history_tools_show_each_checkpoints_note_and_no_tool_writes_one(
    setup: dict[str, Any],
) -> None:
    """The listing and the checkpoint read carry the note the route answers; a
    note is set only through the daemon's route (`sharing.md` §Agent
    permissions), so no tool in the MCP server edits one, and reading leaves the
    note file untouched."""
    from fastapi.testclient import TestClient

    from openphysics.daemon import create_app
    from openphysics.mcp.server import build_registry

    backend = setup["backend"]
    origin_id, complete = setup["origin_id"], setup["complete"]
    folder = Path(backend.store.get_sharing_origin(origin_id)["folder_path"])
    OriginStore(folder).set_note(
        complete, collaborator_name="Grace", label="Two-loop", at="2026-09-28T08:00:00Z"
    )
    note_file = OriginStore(folder).note_path(complete)
    before = (note_file.read_bytes(), note_file.stat().st_mtime_ns)

    listing = _call(backend, "share.list_checkpoints", origin_id=origin_id)
    rows = listing.split("\n- ")[1:]
    labelled = {row.split("\n    id ")[1].split("\n")[0]: row.startswith("`") for row in rows}
    assert labelled == {complete: True, setup["arriving"]: False}
    assert "- `Two-loop`, pushed by Ada at " in listing
    read = _call(backend, "share.get_checkpoint", origin_id=origin_id, checkpoint_id=complete)
    assert "\n  Note label: Two-loop (set by Grace at 2026-09-28T08:00:00Z)" in read

    client = TestClient(create_app(service=BackendService(backend.paths.root, process="daemon")))
    route = client.get(f"/sharing/origins/{origin_id}/checkpoints/{complete}")
    assert backend.formatting.format_share_get_checkpoint(route.json()) == read

    assert (note_file.read_bytes(), note_file.stat().st_mtime_ns) == before
    for tool_id, (_metadata, handler) in build_registry().items():
        source = inspect.getsource(handler)
        assert "set_note" not in source, f"{tool_id} writes a checkpoint's note"


# --- what a checkpoint lists, and a directory's member ------------------------------

RECORD = ".openphysics/record/code/r.1_R1"
IMPORT_ID = "imp-00000000000000aa"
BINARY = b"\x00\xff\xfe"
BIG = b"y" * (1024 * 1024 + 10)


def _publish(store: Any, origin: OriginStore, scope: Sequence[str] = ()) -> str:
    attempt = prepare_push(store, store.paths, origin, collaborator_name="Ada", scope=tuple(scope))
    return publish_attempt(store, store.paths, origin, attempt.attempt_id).checkpoint_id


def _write(root: Path, relative: str, body: bytes) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)


@pytest.fixture()
def rich(tmp_path: Path) -> dict[str, Any]:
    """A collaborators checkpoint holding nodes, a Goal, files, a closed round's
    record directory, a paper and an import whose root is one file."""
    root = tmp_path / "project"
    root.mkdir()
    store = ensure_project(root)
    goal = store.target_create(label="Horizon", deliverables=["a result"], actor="human")["id"]
    for label in ("ALPHA", "BETA"):
        store.store_node(
            label=label, content=f"{label} holds", target=goal, dependencies=[],
            description="a statement", variables_introduced=[], variables_used=[],
            assumptions=[], actor="human",
        )
    _write(root, "write-up/intro.tex", b"hello\n")
    _write(root, "write-up/body.tex", b"body\n")
    for relative, body in (
        ("run.log", b"step 1\nstep 2\n"),
        ("sub/deep.txt", b"deep\n"),
        ("bin.dat", BINARY),
        ("big.txt", BIG),
    ):
        _write(root, f"{RECORD}/{relative}", body)
    store.upsert_communication(
        kind="report",
        role_set="calculator",
        payload={"summary": "run", "artifacts": [{"kind": "record_dir", "ref": RECORD}]},
    )
    store.upsert_paper_metadata(
        {
            "arxiv_id": "2501.00001", "title": "A paper", "authors": ["Ada"],
            "abstract": "An abstract.", "publication_year": 2025, "bibtex": "@article{x,}",
            "build_policy": "buildable",
        },
        actor="human",
    )
    _write(root, "openphysics-imports/one.txt", b"one file\n")
    store.set_onboarded_files([
        {"import_id": IMPORT_ID, "path": "openphysics-imports/one.txt",
         "build_policy": "buildable", "origin": "/elsewhere"},
    ])
    origin = OriginStore.create(tmp_path / "group", label="Group", audience="collaborators")
    bookkeeping.attach_origin(store, origin.identity(), origin.root)
    return {
        "root": root,
        "store": store,
        "origin": origin,
        "origin_id": origin.identity().origin_id,
        "checkpoint": _publish(store, origin),
        "backend": BackendService(root, process="mcp"),
    }


def _route_rows(root: Path, origin_id: str, checkpoint_id: str) -> list[dict[str, Any]]:
    """The contents route's rows, read through the daemon's app."""
    from fastapi.testclient import TestClient

    from openphysics.daemon import create_app

    client = TestClient(create_app(service=BackendService(root, process="daemon")))
    response = client.get(f"/sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/contents")
    assert response.status_code == 200, response.text
    return response.json()["units"]


def _row_line(row: dict[str, Any]) -> str:
    if row["name"] == row["id"]:
        return f"- {row['id']}"
    return f"- {head_with_remainder(row['name'], 120)} ({row['id']})"


def test_the_contents_list_each_family_then_its_units_and_each_id_shown_reads(
    rich: dict[str, Any],
) -> None:
    backend, origin_id, checkpoint = rich["backend"], rich["origin_id"], rich["checkpoint"]
    rows = _route_rows(rich["root"], origin_id, checkpoint)
    before = _workspace_state(backend)

    counts: dict[str, int] = {}
    for row in rows:
        counts[row["family"]] = counts.get(row["family"], 0) + 1
    assert {"node", "goal", "research_file", "record_directory", "literature_entry",
            "imported_material"} <= set(counts)
    listed = [family for family in FAMILY_NAMES if family in counts]
    first = _call(backend, "share.list_contents", origin_id=origin_id, checkpoint_id=checkpoint)
    assert first == "\n".join(
        [
            f"Checkpoint {checkpoint} of origin {origin_id} lists {len(rows)} units in "
            f"{len(listed)} families:",
            *(f"- {family}: {counts[family]}" for family in listed),
            f"One family's units: share.list_contents(origin_id='{origin_id}', "
            f"checkpoint_id='{checkpoint}', family='<family>')",
        ]
    )
    assert not any(f"- {family}:" in first for family in FAMILY_NAMES if family not in counts)

    for family in listed:
        units = sorted(
            (row for row in rows if row["family"] == family),
            key=lambda row: (row["name"].casefold(), row["id"]),
        )
        answer = _call(
            backend, "share.list_contents", origin_id=origin_id, checkpoint_id=checkpoint,
            family=family,
        )
        assert answer.split("\n") == [
            f"{family} units of checkpoint {checkpoint} of origin {origin_id} "
            f"({len(units)}, name order):",
            *(_row_line(row) for row in units),
        ]
        for row in units:
            read = _call(
                backend, "share.inspect", origin_id=origin_id, checkpoint_id=checkpoint,
                family=family, unit_id=row["id"],
            )
            assert f" in checkpoint {checkpoint} of origin {origin_id}" in read.split("\n")[0]
    assert f"- {RECORD}" in _call(
        backend, "share.list_contents", origin_id=origin_id, checkpoint_id=checkpoint,
        family="record_directory",
    )
    assert _workspace_state(backend) == before, "share.list_contents wrote to the workspace"


def test_a_personal_checkpoint_lists_no_draft_of_another_origin(
    rich: dict[str, Any], tmp_path: Path
) -> None:
    """The listing is a Diff side's: no side covers the `bookkeeping` key, so
    another origin's draft a personal checkpoint carries is in no view, and the
    unit read still reads it by that origin's id."""
    store, group_id = rich["store"], rich["origin_id"]
    mine = OriginStore.create(tmp_path / "mine", label="Mine", audience="personal")
    bookkeeping.attach_origin(store, mine.identity(), mine.root)
    mine_id = mine.identity().origin_id
    backend = rich["backend"]
    scope = backend.sharing_draft(mine_id)["scope"]
    assert "bookkeeping" in scope
    checkpoint = _publish(store, mine, scope)

    first = _call(backend, "share.list_contents", origin_id=mine_id, checkpoint_id=checkpoint)
    assert first.startswith(f"Checkpoint {checkpoint} of origin {mine_id} lists ")
    assert "workspace_bookkeeping" not in first
    assert _call(
        backend, "share.list_contents", origin_id=mine_id, checkpoint_id=checkpoint,
        family="workspace_bookkeeping",
    ) == f"Checkpoint {checkpoint} of origin {mine_id} lists no workspace_bookkeeping units."
    draft = _call(
        backend, "share.inspect", origin_id=mine_id, checkpoint_id=checkpoint,
        family="workspace_bookkeeping", unit_id=group_id,
    )
    assert "\n  label: Group\n" in draft


def test_inspect_names_a_restricted_papers_change_record_in_the_papers_family(
    tmp_path: Path,
) -> None:
    """A change record about a `do_not_build` paper, in a personal checkpoint,
    refers to the paper as a `restricted_literature_entry`; the paper's note
    reads as the `restricted_literature_file` its references name."""
    root = tmp_path / "project"
    root.mkdir()
    store = ensure_project(root)
    paper = store.upsert_paper_metadata(
        {
            "inspire_texkey": "Ada:2025", "title": "A paper", "authors": ["Ada"],
            "abstract": "An abstract.", "publication_year": 2025, "bibtex": "@article{x,}",
            "build_policy": "do_not_build",
        },
        actor="human",
    )
    note_path = f"literature/{paper['folder']}/read.md"
    _write(root, note_path, b"Notes on the paper.\n")
    store.insert_paper_note(paper_id=int(paper["paper_id"]), author_role="digester", file_path=note_path)
    with sqlite3.connect(store.paths.db_path) as conn:
        (change,) = [row[0] for row in conn.execute("SELECT uid FROM change_log WHERE target_kind = 'paper'")]
    mine = OriginStore.create(tmp_path / "mine", label="Mine", audience="personal")
    bookkeeping.attach_origin(store, mine.identity(), mine.root)
    mine_id = mine.identity().origin_id
    scope = bookkeeping.read_draft(store, mine_id).scope
    assert "restricted_literature" in scope
    checkpoint = _publish(store, mine, scope)
    backend = BackendService(root, process="mcp")

    read = _call(
        backend, "share.inspect", origin_id=mine_id, checkpoint_id=checkpoint,
        family="change_event", unit_id=change,
    )

    assert "  - target: Ada:2025 (restricted_literature_entry texkey:Ada:2025)" in read.split("\n"), read
    entry = _call(
        backend, "share.inspect", origin_id=mine_id, checkpoint_id=checkpoint,
        family="restricted_literature_entry", unit_id="texkey:Ada:2025",
    )
    (named,) = [line for line in entry.split("\n") if line.startswith("  - notes[].name: ")]
    note = named[named.index("(restricted_literature_file ") + len("(restricted_literature_file ") : -1]
    printed = _call(
        backend, "share.inspect", origin_id=mine_id, checkpoint_id=checkpoint,
        family="restricted_literature_file", unit_id=note,
    )
    assert "Notes on the paper." in printed.split("\n"), printed


def test_inspect_under_either_name_of_a_restricted_paper_prints_what_its_own_family_prints(
    tmp_path: Path,
) -> None:
    """A `do_not_build` paper and its note in a personal checkpoint: each asked
    under the other family of its pair reads as under its own, the note headed
    as a paper file; a paper neither family holds is refused naming the family
    asked."""
    root = tmp_path / "project"
    root.mkdir()
    store = ensure_project(root)
    paper = store.upsert_paper_metadata(
        {
            "inspire_texkey": "Ada:2025", "title": "A paper", "authors": ["Ada"],
            "abstract": "An abstract.", "publication_year": 2025, "bibtex": "@article{x,}",
            "build_policy": "do_not_build",
        },
        actor="human",
    )
    note_path = f"literature/{paper['folder']}/read.md"
    _write(root, note_path, b"Notes on the paper.\n")
    store.insert_paper_note(paper_id=int(paper["paper_id"]), author_role="digester", file_path=note_path)
    mine = OriginStore.create(tmp_path / "mine", label="Mine", audience="personal")
    bookkeeping.attach_origin(store, mine.identity(), mine.root)
    mine_id = mine.identity().origin_id
    checkpoint = _publish(store, mine, bookkeeping.read_draft(store, mine_id).scope)
    backend = BackendService(root, process="mcp")
    note = file_unit_id(FileAnchor(kind="paper_dir", paper="texkey:Ada:2025"), "read.md")

    def inspect(family: str, unit_id: str) -> str:
        return _call(
            backend, "share.inspect", origin_id=mine_id, checkpoint_id=checkpoint,
            family=family, unit_id=unit_id,
        )

    entry = inspect("restricted_literature_entry", "texkey:Ada:2025")
    assert "(restricted_literature_entry)" in entry.splitlines()[0]
    assert inspect("literature_entry", "texkey:Ada:2025") == entry
    printed = inspect("restricted_literature_file", note)
    assert inspect("research_file", note) == printed
    assert printed.split("\n")[0].startswith("paper file read.md "), printed
    assert "Notes on the paper." in printed.split("\n"), printed
    with pytest.raises(NotFoundError) as refused:
        inspect("literature_entry", "texkey:Nobody:2025")
    assert str(refused.value) == "The checkpoint carries no literature_entry unit 'texkey:Nobody:2025'."


def _shown_id(line: str) -> str:
    """The id a contents row shows, decoded where it is shown as a JSON string:
    the whole row after ``- `` where the name is the id, the parenthesised group
    after the name otherwise (no name here holds a parenthesis)."""
    assert line.startswith("- "), line
    row = line[2:]
    if row.startswith('"'):
        return json.loads(row)
    if row.endswith('")'):
        return json.loads(row[row.index(' ("') + 2 : -1])
    if row.endswith(")"):
        return row[row.index(" (") + 2 : -1]
    return row


def test_every_id_the_contents_show_reads_once_a_quoted_one_is_decoded(
    tmp_path: Path,
) -> None:
    """A file whose name holds a line separator and a record directory whose
    name holds a line feed are listed with their ids in double quotes (a file's
    id is a JSON text, which writes a line feed as its escape); each id the rows
    show, decoded where it is quoted, is the route's and reads through
    ``share.inspect``."""
    root = tmp_path / "project"
    root.mkdir()
    store = ensure_project(root)
    record = ".openphysics/record/code/r.2_R1\nNext page: forged"
    try:
        _write(root, "write-up/a\nb.tex", b"a\n")
        _write(root, "write-up/c d.tex", b"c\n")
        _write(root, f"{record}/run.log", b"step\n")
    except OSError as error:
        pytest.skip(f"the file system refuses a name with a line break: {error}")
    _write(root, "write-up/intro.tex", b"hello\n")
    store.upsert_communication(
        kind="report",
        role_set="calculator",
        payload={"summary": "run", "artifacts": [{"kind": "record_dir", "ref": record}]},
    )
    origin = OriginStore.create(tmp_path / "group", label="Group", audience="collaborators")
    bookkeeping.attach_origin(store, origin.identity(), origin.root)
    origin_id = origin.identity().origin_id
    checkpoint = _publish(store, origin)
    backend = BackendService(root, process="mcp")
    rows = _route_rows(root, origin_id, checkpoint)

    first = _call(backend, "share.list_contents", origin_id=origin_id, checkpoint_id=checkpoint)
    families = [line[2:].split(":")[0] for line in first.split("\n")[1:-1]]
    assert {"research_file", "record_directory"} <= set(families)
    quoted = 0
    for family in families:
        listing = _call(
            backend, "share.list_contents", origin_id=origin_id, checkpoint_id=checkpoint,
            family=family,
        )
        lines = listing.split("\n")[1:]
        quoted += sum(line.endswith('")') or line.startswith('- "') for line in lines)
        shown = [_shown_id(line) for line in lines]
        assert sorted(shown) == sorted(row["id"] for row in rows if row["family"] == family)
        for unit_id in shown:
            read = _call(
                backend, "share.inspect", origin_id=origin_id, checkpoint_id=checkpoint,
                family=family, unit_id=unit_id,
            )
            assert f" in checkpoint {checkpoint} of origin {origin_id}" in read
    assert quoted == 2


def test_the_two_descriptions_name_each_argument_and_say_what_a_quoted_id_is() -> None:
    contents, _ = REGISTRY["share.list_contents"]
    inspected, _ = REGISTRY["share.inspect"]
    assert "starts with a double quote or contains a control" in contents.description
    assert "A file's id is the JSON pair of its anchor and path." in inspected.description
    assert "starts with a double quote or contains a control" in inspected.description
    assert "Pass the decoded string to this tool." in inspected.description
    assert "either family of the pair works" in inspected.description
    assert "family id in brackets" in inspected.description
    diff, _ = REGISTRY["share.diff"]
    assert "pass the decoded string to `share.inspect`." in diff.description
    for metadata in (contents, inspected):
        for argument in metadata.signature.parameters:
            assert f"`{argument}`" in metadata.description, (metadata.tool_id, argument)


def _guidance_checkpoint(tmp_path: Path) -> dict[str, Any]:
    root = tmp_path / "project"
    root.mkdir()
    store = ensure_project(root)
    store.propose_guidance_entries(
        [{"title": title, "content": f"{title} lesson"} for title in ("Zeta", "Same", "alpha", "Same", "Tau")],
        actor="human",
    )
    origin = OriginStore.create(tmp_path / "group", label="Group", audience="collaborators")
    bookkeeping.attach_origin(store, origin.identity(), origin.root)
    checkpoint = _publish(store, origin)
    backend = BackendService(root, process="mcp")
    backend.set_config(values={"summaries.nodes_by_status_page_size": 2}, actor="human")
    rows = [row for row in _route_rows(root, origin.identity().origin_id, checkpoint)
            if row["family"] == "guidance_entry"]
    return {"backend": backend, "origin_id": origin.identity().origin_id,
            "checkpoint": checkpoint, "rows": rows}


def test_one_familys_units_are_paged_in_name_order_whatever_the_case(tmp_path: Path) -> None:
    built = _guidance_checkpoint(tmp_path)
    backend, origin_id, checkpoint = built["backend"], built["origin_id"], built["checkpoint"]
    by_title: dict[str, list[str]] = {}
    for row in built["rows"]:
        by_title.setdefault(row["name"], []).append(row["id"])
    assert sorted(by_title) == ["Same", "Tau", "Zeta", "alpha"] and len(by_title["Same"]) == 2
    first_same, second_same = sorted(by_title["Same"])
    head = f"guidance_entry units of checkpoint {checkpoint} of origin {origin_id}: 5 total"

    def page(offset: int) -> str:
        return _call(
            backend, "share.list_contents", origin_id=origin_id, checkpoint_id=checkpoint,
            family="guidance_entry", offset=offset,
        )

    def following(offset: int) -> str:
        return (
            f"Next page: share.list_contents(origin_id='{origin_id}', checkpoint_id='{checkpoint}', "
            f"family='guidance_entry', offset={offset})"
        )

    assert page(0) == "\n".join([
        f"{head}, showing 1–2 (name order)",
        f"- alpha ({by_title['alpha'][0]})",
        f"- Same ({first_same})",
        following(2),
    ])
    assert page(2) == "\n".join([
        f"{head}, showing 3–4 (name order)",
        f"- Same ({second_same})",
        f"- Tau ({by_title['Tau'][0]})",
        following(4),
    ])
    assert page(4) == "\n".join([
        f"{head}, showing 5–5 (name order)",
        f"- Zeta ({by_title['Zeta'][0]})",
        "End of list",
    ])
    assert page(7) == f"{head} (name order)\nEnd of list"
    assert _call(
        backend, "share.list_contents", origin_id=origin_id, checkpoint_id=checkpoint,
        family="cluster_graph",
    ) == f"Checkpoint {checkpoint} of origin {origin_id} lists no cluster_graph units."


def test_the_contents_refuse_what_names_nothing(tmp_path: Path) -> None:
    built = _guidance_checkpoint(tmp_path)
    backend, origin_id, checkpoint = built["backend"], built["origin_id"], built["checkpoint"]

    def contents(**arguments: Any) -> str:
        return _call(
            backend, "share.list_contents",
            **{"origin_id": origin_id, "checkpoint_id": checkpoint, **arguments},
        )

    def inspected(**arguments: Any) -> str:
        return _call(
            backend, "share.inspect",
            **{"origin_id": origin_id, "checkpoint_id": checkpoint, "family": "guidance_entry",
               "unit_id": built["rows"][0]["id"], **arguments},
        )

    with pytest.raises(NotFoundError) as unknown:
        contents(family="nodes")
    with pytest.raises(NotFoundError) as inspected_unknown:
        inspected(family="nodes")
    assert str(unknown.value) == str(inspected_unknown.value) == "unknown published unit family: 'nodes'"
    for offset in (-1, True):
        with pytest.raises(ValidationError, match=r"^offset must be a non-negative integer\.$"):
            contents(family="guidance_entry", offset=offset)
    with pytest.raises(ValidationError) as without:
        contents(offset=2)
    assert str(without.value) == "offset starts a page of one family's units: name the family too."


def test_an_id_that_is_no_origin_id_is_refused_as_the_unit_read_refuses_it(
    setup: dict[str, Any],
) -> None:
    backend, checkpoint = setup["backend"], setup["complete"]
    with pytest.raises(NotFoundError) as contents:
        _call(backend, "share.list_contents", origin_id="nope", checkpoint_id=checkpoint)
    with pytest.raises(NotFoundError) as inspected:
        _call(
            backend, "share.inspect", origin_id="nope", checkpoint_id=checkpoint,
            family="research_context", unit_id="project",
        )
    assert str(contents.value) == str(inspected.value) == "Sharing origin not found: nope"


def test_a_family_that_is_none_is_refused_before_the_origin_is_read(
    setup: dict[str, Any],
) -> None:
    with pytest.raises(NotFoundError) as refused:
        _call(
            setup["backend"], "share.list_contents", origin_id="nope",
            checkpoint_id=setup["complete"], family="nodes",
        )
    assert str(refused.value) == "unknown published unit family: 'nodes'"


def test_the_tool_orders_the_rows_whatever_order_the_route_hands_them_in(
    setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The families in ``FAMILY_NAMES`` order, and one family's units by name with
    the id deciding between equal names, from rows handed in any order."""
    backend, origin_id, checkpoint = setup["backend"], setup["origin_id"], setup["complete"]
    backend.set_config(values={"summaries.nodes_by_status_page_size": 2}, actor="human")
    place = {family: index for index, family in enumerate(FAMILY_NAMES)}
    route = sorted(
        [
            {"family": "node", "id": "node-1", "name": "A"},
            {"family": "node", "id": "node-2", "name": "B"},
            {"family": "goal", "id": "target-1", "name": "Horizon"},
            *(
                {"family": "guidance_entry", "id": unit_id, "name": name}
                for unit_id, name in (("g1", "alpha"), ("g2", "Same"), ("g3", "Same"),
                                      ("g4", "Tau"), ("g5", "Zeta"))
            ),
            {"family": "research_context", "id": "project", "name": "research context"},
        ],
        key=lambda row: (place[row["family"]], row["id"]),
    )

    def answers(rows: list[dict[str, Any]]) -> list[str]:
        payload = {"origin_id": origin_id, "checkpoint_id": checkpoint, "units": rows,
                   "database_modified": False, "database_warning": None}
        monkeypatch.setattr(backend, "sharing_contents", lambda *_ids, **_related: payload)
        return [
            _call(backend, "share.list_contents", origin_id=origin_id, checkpoint_id=checkpoint),
            *(
                _call(
                    backend, "share.list_contents", origin_id=origin_id,
                    checkpoint_id=checkpoint, family="guidance_entry", offset=offset,
                )
                for offset in (0, 2, 4)
            ),
        ]

    in_order = answers(route)
    assert in_order[0].split("\n")[1:-1] == [
        "- node: 2", "- goal: 1", "- guidance_entry: 5", "- research_context: 1",
    ]
    assert [page.split("\n")[1:-1] for page in in_order[1:]] == [
        ["- alpha (g1)", "- Same (g2)"], ["- Same (g3)", "- Tau (g4)"], ["- Zeta (g5)"],
    ]
    shuffles = [list(reversed(route))]
    for seed in range(3):
        shuffled = list(route)
        random.Random(seed).shuffle(shuffled)
        shuffles.append(shuffled)
    for shuffled in shuffles:
        assert answers(shuffled) == in_order


def _object_path(origin: OriginStore, body: bytes) -> Path:
    digest = hashlib.sha256(body).hexdigest()
    return Path(origin.root) / "objects" / digest[:2] / digest


def test_share_inspect_reads_one_member_of_a_directory(rich: dict[str, Any]) -> None:
    backend, origin_id, checkpoint = rich["backend"], rich["origin_id"], rich["checkpoint"]
    where = f"in checkpoint {checkpoint} of origin {origin_id}"

    def inspected(family: str, unit_id: str, member: str | None = None) -> str:
        arguments = {} if member is None else {"member": member}
        return _call(
            backend, "share.inspect", origin_id=origin_id, checkpoint_id=checkpoint,
            family=family, unit_id=unit_id, **arguments,
        )

    assert inspected("record_directory", RECORD).split("\n") == [
        f"record directory {RECORD} {where}:",
        "  Members (4):",
        "    - big.txt, 1048586 bytes",
        "    - bin.dat, 3 bytes",
        "    - run.log, 14 bytes",
        "    - sub/deep.txt, 5 bytes",
    ]
    assert inspected("record_directory", RECORD, "run.log") == "\n".join([
        f"run.log, a member of record directory {RECORD} {where}:",
        "  14 bytes, text:",
        "step 1\nstep 2\n",
    ])
    assert inspected("record_directory", RECORD, "sub/deep.txt") == "\n".join([
        f"sub/deep.txt, a member of record directory {RECORD} {where}:",
        "  5 bytes, text:",
        "deep\n",
    ])
    assert inspected("record_directory", RECORD, "bin.dat") == "\n".join([
        f"bin.dat, a member of record directory {RECORD} {where}:",
        "  3 bytes, binary; the bytes are not shown.",
    ])
    assert inspected("record_directory", RECORD, "big.txt") == "\n".join([
        f"big.txt, a member of record directory {RECORD} {where}:",
        "  1048586 bytes; over the 1 MiB inspection limit, so not read.",
    ])

    # An import whose root is one file lists that file under its own name, and
    # a member read takes that name, not the root's path.
    assert "\n  Members (1):\n    - one.txt, 9 bytes" in inspected("imported_material", IMPORT_ID)
    assert inspected("imported_material", IMPORT_ID, "one.txt") == "\n".join([
        f"one.txt, a member of import {IMPORT_ID} {where}:",
        "  9 bytes, text:",
        "one file\n",
    ])
    with pytest.raises(NotFoundError, match="has no member 'openphysics-imports/one.txt'"):
        inspected("imported_material", IMPORT_ID, "openphysics-imports/one.txt")

    node = next(
        row["id"] for row in _route_rows(rich["root"], origin_id, checkpoint)
        if row["family"] == "node"
    )
    with pytest.raises(ValidationError, match=r"^Only a directory unit has members\.$"):
        inspected("node", node, "run.log")
    with pytest.raises(NotFoundError, match="has no member 'absent.txt'"):
        inspected("record_directory", RECORD, "absent.txt")


def test_a_member_whose_object_is_gone_is_refused_as_still_arriving(
    rich: dict[str, Any],
) -> None:
    backend, origin_id, checkpoint = rich["backend"], rich["origin_id"], rich["checkpoint"]
    arguments = {"origin_id": origin_id, "checkpoint_id": checkpoint,
                 "family": "record_directory", "unit_id": RECORD}
    assert "    - run.log, 14 bytes" in _call(backend, "share.inspect", **arguments)
    gone = _object_path(rich["origin"], b"step 1\nstep 2\n")
    gone.unlink()

    with pytest.raises(CheckpointIncompleteError) as refused:
        _call(backend, "share.inspect", member="run.log", **arguments)
    message = str(refused.value)
    digest = gone.name
    assert f"the file object {digest} a checkpoint names cannot be read yet: it is not in the origin" in message
    assert str(rich["root"].parent) not in message
    assert "deep\n" in _call(backend, "share.inspect", member="sub/deep.txt", **arguments)


def test_a_quoted_member_name_round_trips_to_its_own_bytes(tmp_path: Path) -> None:
    import os

    if os.name == "nt":
        pytest.skip("Windows does not allow double quotes in file names")
    root = tmp_path / "project"
    root.mkdir()
    store = ensure_project(root)
    filenames = {"plain": b"BASE MEMBER", '"plain"': b"QUOTED MEMBER"}
    for name, body in filenames.items():
        _write(root, f"{RECORD}/{name}", body)
    store.upsert_communication(
        kind="report", role_set="calculator",
        payload={"summary": "Directory fixture", "artifacts": [{"kind": "record_dir", "ref": RECORD}]},
    )
    origin = OriginStore.create(tmp_path / "group", label="Group", audience="collaborators")
    bookkeeping.attach_origin(store, origin.identity(), origin.root)
    checkpoint = _publish(store, origin)
    backend = BackendService(root, process="mcp")
    args = dict(origin_id=origin.identity().origin_id, checkpoint_id=checkpoint,
                family="record_directory", unit_id=RECORD)
    members = _call(backend, "share.inspect", **args).split("\n")[2:]

    opened = {}
    for line in members:
        shown = line.removeprefix("    - ").rsplit(", ", 1)[0]
        member = json.loads(shown) if shown.startswith('"') else shown
        read = _call(backend, "share.inspect", member=member, **args)
        opened[member] = read.split("bytes, text:\n", 1)[1].encode("utf-8")

    assert opened == filenames
