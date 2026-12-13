"""A published value nested to the bound, and past it, over the sharing routes.

Fifteen published fields admit arbitrary JSON: eight row fields and seven
settings leaves. Each value nests no deeper than `canonical.NESTING_BOUND`, 100
levels of lists and objects (`sharing.md` § Reading a checkpoint). A value at
exactly 100 levels travels through every operation that reads or writes one,
whatever the depth of the stack it is called from; a row field past the bound
is refused by every read of the checkpoint that carries it, naming the family
and the field, and a workspace holding a value past the bound is refused at its
Push preview.

The operations are taken through the routes, and through the daemon's calls
behind them (`BackendService.daemon_call`) from a stack 300 frames deeper than
the test's own.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from openphysics.errors import CheckpointInvalidError, ValidationError
from openphysics.sharing.canonical import canonical_json, nesting
from openphysics.sharing.origin import OriginStore
from openphysics.store.project_state import GRAPH_FOLD_STATE_KEY

from sharing_fixtures import Workspace, create_origin, workspace

_SHARING_TESTS = Path(__file__).resolve().parents[1] / "sharing"
if str(_SHARING_TESTS) not in sys.path:
    sys.path.insert(0, str(_SHARING_TESTS))

import checkpoint_lab  # noqa: E402
from test_graph_family_round_trip import build_fixture  # noqa: E402


BOUND = 100

#: How much deeper than the test's own frame a deep call is made.
DEEP = 300

#: The row fields admitting arbitrary JSON: each family and field, the table
#: and column the workspace holds it in, and the type its value takes.
ROW_FIELDS: dict[tuple[str, str], tuple[str, str, str]] = {
    ("node_provenance", "libraries"): ("provenance", "libraries_json", "list"),
    ("goal_edit_proposal", "fields"): ("targets", "pending_edit", "object"),
    ("communication", "payload"): ("communications", "payload_json", "object"),
    ("attribution_delegation", "inferred_roles"): ("delegation_events", "inferred_roles", "list"),
    ("attribution_delegation", "inferred_targets"): (
        "delegation_events", "inferred_targets", "list",
    ),
    ("attribution_delegation", "inferred_deliverables"): (
        "delegation_events", "inferred_deliverables", "list",
    ),
    ("cluster_node", "quality_warnings"): ("cluster_nodes", "quality_warnings", "list"),
    ("presentation_state", "graph_fold_state"): (
        "project_state_values", "value_json", "object",
    ),
}

#: The settings leaves admitting arbitrary JSON: each family and leaf, and the
#: type its value takes.
LEAVES: dict[tuple[str, str], str] = {
    ("research_context", "conventions"): "list",
    ("operational_preferences", "staff"): "list",
    ("operational_preferences", "workflow"): "object",
    ("operational_preferences", "digester"): "object",
    ("operational_preferences", "curator"): "object",
    ("operational_preferences", "summaries"): "object",
    ("operational_preferences", "search_weights"): "object",
}


# --- values nested to a depth ---------------------------------------------------


def nested(kind: str, levels: int) -> Any:
    """A list, or an object, nested ``levels`` levels deep, built level by
    level, a scalar at its deepest level."""
    value: Any = ["deepest"] if kind == "list" else {"deepest": 1}
    for _ in range(levels - 1):
        value = [value] if kind == "list" else {"deeper": value}
    return value


def _row_value(field: tuple[str, str], levels: int, held: Any) -> Any:
    """The value a row field's column takes for the field to nest ``levels``
    levels, ``held`` being the value it holds: a Goal's pending edit and a
    communication's payload keep what they hold and gain a key nested a level
    less deep; any other field's value is the nested value itself."""
    _, _, kind = ROW_FIELDS[field]
    if field == ("goal_edit_proposal", "fields"):
        return dict(held, fields={**held["fields"], "deeper": nested(kind, levels - 1)})
    if field == ("communication", "payload"):
        return {**held, "deeper": nested(kind, levels - 1)}
    return nested(kind, levels)


def _leaf_value(leaf: tuple[str, str], levels: int, held: Any) -> Any:
    """The value a settings leaf takes to nest ``levels`` levels: the roster
    keeps its members and gains one entry a level less deep; an object keeps
    its keys and gains one."""
    kind = LEAVES[leaf]
    if leaf == ("operational_preferences", "staff"):
        return [*held, nested("list", levels - 1)]
    if kind == "object":
        return {**(held or {}), "deeper": nested(kind, levels - 1)}
    return nested(kind, levels)


def _from_frames(frames: int, call: Callable[[], Any]) -> Any:
    """``call``'s answer, called ``frames`` frames deeper than the caller."""
    if frames:
        return _from_frames(frames - 1, call)
    return call()


# --- a workspace holding the fifteen fields --------------------------------------


def _fixture_workspace(root: Path) -> Workspace:
    """A project carrying a unit of every family, the graph fixture's, and a
    fold state, with a daemon app over it."""
    store = build_fixture(root)
    store.set_state_value(GRAPH_FOLD_STATE_KEY, {"lanes": ["a"]}, source="extension")
    return workspace(root)


def _nest_rows(connection: sqlite3.Connection, field: tuple[str, str], levels: int) -> None:
    """Every row of ``field``'s column a database holds, nested ``levels``
    levels."""
    table, column, _ = ROW_FIELDS[field]
    where = {
        ("goal_edit_proposal", "fields"): "pending_edit IS NOT NULL",
        ("presentation_state", "graph_fold_state"): f"key = '{GRAPH_FOLD_STATE_KEY}'",
    }.get(field, "1")
    rows = connection.execute(f"SELECT rowid, {column} FROM {table} WHERE {where}").fetchall()
    assert rows, field
    for rowid, held in rows:
        value = _row_value(field, levels, json.loads(held) if held else None)
        connection.execute(
            f"UPDATE {table} SET {column} = ? WHERE rowid = ?",
            (canonical_json(value).decode("utf-8"), rowid),
        )


def nest_row(ws: Workspace, field: tuple[str, str], levels: int) -> None:
    """Every row of ``field``'s column in ``ws``'s database nested ``levels``
    levels."""
    connection = sqlite3.connect(ws.backend.paths.db_path)
    try:
        _nest_rows(connection, field, levels)
        connection.commit()
    finally:
        connection.close()


def nest_leaf(ws: Workspace, leaf: tuple[str, str], levels: int) -> None:
    """The settings leaf ``leaf`` in ``ws``'s project settings nested
    ``levels`` levels, written into its `config.json` as the file's encoder
    writes it at any depth: compact, the leaf beside what the file holds."""
    _, name = leaf
    held = ws.store.load_config().get(name)
    path = ws.backend.paths.config_path
    config = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    config[name] = _leaf_value(leaf, levels, held)
    path.write_text(json.dumps(config), encoding="utf-8")


# --- the operations ------------------------------------------------------------


def _ok(response: Any) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    body = response.json()
    assert body.get("ok", True) is True, body
    return body


def push_over_the_routes(ws: Workspace, origin_id: str) -> str:
    preview = _ok(
        ws.client.post(
            f"/sharing/origins/{origin_id}/push/preview", json={"collaborator_name": "Ada"}
        )
    )
    pushed = _ok(
        ws.client.post(
            f"/sharing/origins/{origin_id}/push", json={"attempt_id": preview["attempt_id"]}
        )
    )
    return pushed["checkpoint_id"]


def attach(ws: Workspace, folder: Path) -> str:
    return _ok(ws.client.post("/sharing/origins/attach", json={"folder": str(folder)}))[
        "origin"
    ]["origin_id"]


def _incoming_answers(preview: dict[str, Any]) -> dict[str, str]:
    """An answer taking the incoming side for each choice no default settles."""
    answers = {}
    for choice in preview["choices"]:
        if choice["choice_id"] in preview["unresolved"]:
            (side,) = [
                option for option in choice["options"] if option not in ("workspace", "keep_both")
            ]
            answers[choice["choice_id"]] = side
    return answers


class Routes:
    """The operations through the daemon's routes."""

    def __init__(self, ws: Workspace) -> None:
        self.ws = ws

    def checkpoints(self, origin_id: str) -> dict[str, Any]:
        return _ok(self.ws.client.get(f"/sharing/origins/{origin_id}/checkpoints"))

    def contents(self, origin_id: str, checkpoint: str) -> dict[str, Any]:
        return _ok(self.ws.client.get(f"/sharing/origins/{origin_id}/checkpoints/{checkpoint}/contents"))

    def unit(self, origin_id: str, checkpoint: str, family: str, unit_id: str) -> dict[str, Any]:
        return _ok(
            self.ws.client.get(
                f"/sharing/origins/{origin_id}/checkpoints/{checkpoint}/unit",
                params={"family": family, "id": unit_id},
            )
        )

    def workspace_unit(self, family: str, unit_id: str) -> dict[str, Any]:
        return _ok(self.ws.client.get("/sharing/workspace/unit", params={"family": family, "id": unit_id}))

    def diff(self, origin_id: str, checkpoint: str) -> dict[str, Any]:
        return _ok(
            self.ws.client.get(
                "/sharing/diff", params={"left": "workspace", "right": f"{origin_id}:{checkpoint}"}
            )
        )

    def pull_preview(self, origin_id: str, checkpoint: str) -> dict[str, Any]:
        return _ok(self.ws.client.post(f"/sharing/origins/{origin_id}/pull/preview", json={"checkpoint": checkpoint}))

    def move_base_preview(self, origin_id: str, checkpoint: str) -> dict[str, Any]:
        return _ok(
            self.ws.client.post(f"/sharing/origins/{origin_id}/move-base/preview", json={"checkpoint": checkpoint})
        )

    def discard(self, origin_id: str, operation: str, preview_id: str) -> None:
        _ok(self.ws.client.post(f"/sharing/origins/{origin_id}/{operation}/discard", json={"preview_id": preview_id}))

    def pull(self, origin_id: str, preview: dict[str, Any]) -> dict[str, Any]:
        return _ok(
            self.ws.client.post(
                f"/sharing/origins/{origin_id}/pull",
                json={"preview_id": preview["preview_id"], "choices": _incoming_answers(preview)},
            )
        )

    def push(self, origin_id: str) -> str:
        return push_over_the_routes(self.ws, origin_id)


class DeepCalls:
    """The same operations through the daemon's calls behind the routes, each
    made from a stack ``DEEP`` frames deeper than the caller's."""

    def __init__(self, ws: Workspace) -> None:
        self.ws = ws

    def _call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        return _from_frames(DEEP, lambda: self.ws.backend.daemon_call(method, *args, **kwargs))

    def checkpoints(self, origin_id: str) -> dict[str, Any]:
        return self._call("sharing_checkpoints", origin_id)

    def contents(self, origin_id: str, checkpoint: str) -> dict[str, Any]:
        return self._call("sharing_contents", origin_id, checkpoint)

    def unit(self, origin_id: str, checkpoint: str, family: str, unit_id: str) -> dict[str, Any]:
        return self._call("sharing_unit", origin_id, checkpoint, family=family, unit_id=unit_id)

    def workspace_unit(self, family: str, unit_id: str) -> dict[str, Any]:
        return self._call("sharing_workspace_unit", family=family, unit_id=unit_id)

    def diff(self, origin_id: str, checkpoint: str) -> dict[str, Any]:
        return self._call("sharing_diff", "workspace", f"{origin_id}:{checkpoint}")

    def pull_preview(self, origin_id: str, checkpoint: str) -> dict[str, Any]:
        return self._call("sharing_pull_preview", origin_id, checkpoint=checkpoint)

    def move_base_preview(self, origin_id: str, checkpoint: str) -> dict[str, Any]:
        return self._call("sharing_move_base_preview", origin_id, checkpoint=checkpoint)

    def discard(self, origin_id: str, operation: str, preview_id: str) -> None:
        self._call(
            "sharing_discard_preview",
            origin_id,
            operation=operation.replace("-", "_"),
            preview_id=preview_id,
        )

    def pull(self, origin_id: str, preview: dict[str, Any]) -> dict[str, Any]:
        return self._call(
            "sharing_pull",
            origin_id,
            preview_id=preview["preview_id"],
            choices=_incoming_answers(preview),
        )

    def push(self, origin_id: str) -> str:
        attempt = self._call("sharing_push_preview", origin_id, collaborator_name="Ada")
        return self._call("sharing_push", origin_id, attempt_id=attempt["attempt_id"])["checkpoint_id"]


#: The two ways an operation is taken.
WAYS: dict[str, type] = {"routes": Routes, "deep-calls": DeepCalls}


# --- a value at the bound ----------------------------------------------------------


def _unit_ids(rows: dict[tuple[str, str], dict[str, Any]], family: str) -> list[str]:
    """The units of ``family`` a contents listing holds, by identity."""
    return sorted(unit_id for row_family, unit_id in rows if row_family == family)


@pytest.fixture(scope="module", params=sorted(WAYS))
def at_the_bound(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """A workspace holding each of the fifteen fields at exactly 100 levels,
    pushed to a personal origin the way the fixture's parameter names, and two
    workspaces attached to that origin: one that reads the checkpoint, one that
    pulls it."""
    way = WAYS[request.param]
    base = tmp_path_factory.mktemp("at-the-bound")
    ada = _fixture_workspace(base / "ada")
    origin_id = create_origin(ada, base / "mine", audience="personal")
    for field in ROW_FIELDS:
        nest_row(ada, field, BOUND)
    for leaf in LEAVES:
        nest_leaf(ada, leaf, BOUND)
    checkpoint = way(ada).push(origin_id)
    receivers = {}
    for name in ("reader", "puller"):
        receiver = workspace(base / name)
        assert attach(receiver, base / "mine") == origin_id
        receivers[name] = receiver
    listed = Routes(receivers["reader"]).contents(origin_id, checkpoint)["units"]
    return {
        "way": way,
        "origin_id": origin_id,
        "checkpoint": checkpoint,
        "listed": {(unit["family"], unit["id"]): unit for unit in listed},
        **receivers,
    }


def test_each_field_at_the_bound_is_published_listed_and_read(at_the_bound: dict[str, Any]) -> None:
    """The Push publishes the fifteen fields at 100 levels; the listing says
    `complete`; the contents, each unit's read and a Diff read them as
    published."""
    origin_id, checkpoint = at_the_bound["origin_id"], at_the_bound["checkpoint"]
    reads = at_the_bound["way"](at_the_bound["reader"])

    (row,) = [row for row in reads.checkpoints(origin_id)["checkpoints"] if row["checkpoint_id"] == checkpoint]
    assert row["arrival"] == "complete", row
    listed = {(unit["family"], unit["id"]): unit for unit in reads.contents(origin_id, checkpoint)["units"]}
    assert listed == at_the_bound["listed"]
    for family, field in [*ROW_FIELDS, *LEAVES]:
        unit_ids = _unit_ids(listed, family)
        assert unit_ids, family
        depths = {
            nesting(reads.unit(origin_id, checkpoint, family, unit_id)["content"][field])
            for unit_id in unit_ids
        }
        assert depths == {BOUND}, (family, field, depths)
    diff = reads.diff(origin_id, checkpoint)
    assert {name for name, family in diff["families"].items() if family["added"]} >= {
        family for family, _ in ROW_FIELDS if family != "presentation_state"
    }


def test_each_field_at_the_bound_is_previewed_and_pulled_through_finishing(
    at_the_bound: dict[str, Any],
) -> None:
    """A Move Base and a Pull preview are built of the checkpoint holding the
    fifteen fields at 100 levels, and the Pull applied through `finishing`
    lands them in the receiving workspace, at the same depth."""
    origin_id, checkpoint = at_the_bound["origin_id"], at_the_bound["checkpoint"]
    puller = at_the_bound["puller"]
    reads = at_the_bound["way"](puller)

    move_base = reads.move_base_preview(origin_id, checkpoint)
    reads.discard(origin_id, "move-base", move_base["preview_id"])
    pull = reads.pull_preview(origin_id, checkpoint)
    applied = reads.pull(origin_id, pull)
    assert (applied.get("applied"), applied.get("warnings")) == (True, []), applied

    for family, field in ROW_FIELDS:
        unit_ids = _unit_ids(at_the_bound["listed"], family)
        depths = {nesting(reads.workspace_unit(family, unit_id)["content"][field]) for unit_id in unit_ids}
        assert depths == {BOUND}, (family, field, depths)
    config = puller.store.load_config()
    for _, leaf in LEAVES:
        assert nesting(config[leaf]) == BOUND, leaf


# --- a row field past the bound, in a checkpoint made by hand ----------------------


@pytest.fixture(scope="module")
def published(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """A personal origin holding one checkpoint of the fixture workspace, a
    unit of each row field's family in it, and a workspace attached to it that
    reads the checkpoints made from it."""
    base = tmp_path_factory.mktemp("nesting")
    ada = _fixture_workspace(base / "ada")
    origin_id = create_origin(ada, base / "mine", audience="personal")
    checkpoint = push_over_the_routes(ada, origin_id)
    listed = Routes(ada).contents(origin_id, checkpoint)["units"]
    units = {family: next(row["id"] for row in listed if row["family"] == family) for family, _ in ROW_FIELDS}
    reader = workspace(base / "bob")
    attach(reader, base / "mine")
    return {
        "folder": base / "mine",
        "origin_id": origin_id,
        "checkpoint": checkpoint,
        "units": units,
        "reader": reader,
    }


def _research_tree(root: Path) -> dict[str, bytes]:
    """Every regular file of a workspace outside `.openphysics/`, by its path."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and path.relative_to(root).parts[0] != ".openphysics"
    }


def _past_the_bound(published: dict[str, Any], field: tuple[str, str], levels: int) -> tuple[str, str]:
    """A checkpoint made from the published one whose rows hold ``field``
    nested ``levels`` levels, listed `complete` by the reading workspace, and
    the refusal every read of it answers."""
    family, name = field
    checkpoint = checkpoint_lab.rewrite(
        OriginStore(published["folder"]),
        published["checkpoint"],
        mutate=lambda connection: _nest_rows(connection, field, levels),
    )
    listing = Routes(published["reader"]).checkpoints(published["origin_id"])["checkpoints"]
    (row,) = [row for row in listing if row["checkpoint_id"] == checkpoint]
    assert row["arrival"] == "complete", row
    return checkpoint, (
        f"checkpoint {checkpoint} is invalid: a {family} row is not one its family carries: "
        f"{family}: '{name}' nests deeper than 100 levels."
    )


def _left_as_it_was(published: dict[str, Any], before: dict[str, bytes]) -> None:
    """The reading workspace's files, its draft and its cache as they were:
    no materialization is placed."""
    reader = published["reader"]
    origin_id = published["origin_id"]
    assert _research_tree(reader.backend.paths.root) == before
    assert _ok(reader.client.get(f"/sharing/origins/{origin_id}/draft"))["pending_sources"] == []
    cache = reader.backend.paths.openphysics_dir / "sharing" / "cache" / origin_id
    assert [path.name for path in cache.iterdir() if path.is_dir()] == []


_ROW_CASES = pytest.mark.parametrize(
    "field", sorted(ROW_FIELDS), ids=[f"{family}.{field}" for family, field in sorted(ROW_FIELDS)]
)


@pytest.mark.parametrize("levels", [101, 960])
@_ROW_CASES
def test_a_row_field_past_the_bound_is_refused_by_every_read_over_the_routes(
    published: dict[str, Any], field: tuple[str, str], levels: int
) -> None:
    """A checkpoint whose rows hold a field nested past the bound is listed
    `complete`, its rows being step 4's to read, and every read of it over
    the routes refuses it as `invalid`, naming the family and the field; the
    reading workspace is left as it was."""
    family, _ = field
    origin_id = published["origin_id"]
    reader = published["reader"]
    before = _research_tree(reader.backend.paths.root)
    checkpoint, refusal = _past_the_bound(published, field, levels)

    unit = published["units"][family]
    for path, params in (
        (f"/sharing/origins/{origin_id}/checkpoints/{checkpoint}/contents", None),
        (f"/sharing/origins/{origin_id}/checkpoints/{checkpoint}/unit", {"family": family, "id": unit}),
        ("/sharing/diff", {"left": "workspace", "right": f"{origin_id}:{checkpoint}"}),
    ):
        response = reader.client.get(path, params=params)
        assert (response.status_code, response.json()) == (400, {"detail": refusal}), path
    for operation in ("pull", "move-base"):
        response = reader.client.post(
            f"/sharing/origins/{origin_id}/{operation}/preview", json={"checkpoint": checkpoint}
        )
        assert response.json() == {"ok": False, "errors": [{"message": refusal}]}, operation
    _left_as_it_was(published, before)


@pytest.mark.parametrize("levels", [101, 960])
@_ROW_CASES
def test_a_row_field_past_the_bound_is_refused_by_every_read_from_any_stack(
    published: dict[str, Any], field: tuple[str, str], levels: int
) -> None:
    """The same reads through the daemon's calls, from the test's depth and
    300 frames deeper: each refuses the checkpoint in the same words, nothing
    raw; the reading workspace is left as it was."""
    family, _ = field
    origin_id = published["origin_id"]
    reader = published["reader"]
    before = _research_tree(reader.backend.paths.root)
    checkpoint, refusal = _past_the_bound(published, field, levels)

    unit = published["units"][family]
    calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = [
        ("sharing_contents", (origin_id, checkpoint), {}),
        ("sharing_unit", (origin_id, checkpoint), {"family": family, "unit_id": unit}),
        ("sharing_diff", ("workspace", f"{origin_id}:{checkpoint}"), {}),
        ("sharing_pull_preview", (origin_id,), {"checkpoint": checkpoint}),
        ("sharing_move_base_preview", (origin_id,), {"checkpoint": checkpoint}),
    ]
    for frames in (0, DEEP):
        for method, args, kwargs in calls:
            with pytest.raises(CheckpointInvalidError) as refused:
                _from_frames(frames, lambda: reader.backend.daemon_call(method, *args, **kwargs))
            assert str(refused.value) == refusal, (method, frames)
    _left_as_it_was(published, before)


# --- a workspace holding a value past the bound ------------------------------------


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The fixture workspace, built once and copied for each case."""
    root = tmp_path_factory.mktemp("template") / "ada"
    _fixture_workspace(root)
    return root


def _copy(template: Path, root: Path) -> Workspace:
    """A copy of the project at ``template``, its database taken through
    SQLite's backup."""
    database = "graph.db"
    shutil.copytree(
        template, root, ignore=shutil.ignore_patterns(database, f"{database}-*")
    )
    source = sqlite3.connect(template / ".openphysics" / database)
    target = sqlite3.connect(root / ".openphysics" / database)
    try:
        source.backup(target)
    finally:
        source.close()
        target.close()
    return workspace(root)


def _origin_files(folder: Path) -> set[str]:
    return {path.relative_to(folder).as_posix() for path in folder.rglob("*")}


_ALL_FIELDS = [*sorted(ROW_FIELDS), *sorted(LEAVES)]
_EACH_FIELD = pytest.mark.parametrize(
    "field", _ALL_FIELDS, ids=[f"{family}.{field}" for family, field in _ALL_FIELDS]
)


def _holding(template: Path, root: Path, field: tuple[str, str], levels: int) -> tuple[Workspace, str]:
    """A copy of the template workspace holding ``field`` nested ``levels``
    levels, attached to a personal origin of its own: the workspace and the
    origin's id."""
    ada = _copy(template, root / "ada")
    origin_id = create_origin(ada, root / "mine", audience="personal")
    if field in ROW_FIELDS:
        nest_row(ada, field, levels)
    else:
        nest_leaf(ada, field, levels)
    return ada, origin_id


def _refused_at_the_push_preview(
    ada: Workspace, origin_id: str, field: tuple[str, str], message: str
) -> None:
    """``message`` is the bound's refusal of ``field``, naming its family, its
    unit and, for a settings leaf, the settings file; no attempt is left."""
    family, name = field
    unit = "'project'" if field in LEAVES else "'[^']+'"
    where = (
        f" The '{name}' setting is set in {ada.backend.paths.config_path}; correct it there."
        if field in LEAVES
        else ""
    )
    assert re.fullmatch(
        rf"The {family} unit {unit} cannot be pushed as it stands: "
        rf"{family}: '{name}' nests deeper than 100 levels\.{re.escape(where)}",
        message,
    ), message
    assert ada.store.list_sharing_publish_attempts(origin_id=origin_id) == []


@_EACH_FIELD
def test_a_workspace_holding_a_value_past_the_bound_is_refused_at_its_push_preview(
    tmp_path: Path, template: Path, field: tuple[str, str]
) -> None:
    """The capture checks every object it builds against its family's field
    list: a value nested 101 levels refuses the Push preview over its route,
    naming the family, the unit and the field, and for a settings leaf the
    settings file that holds it; no attempt is left and nothing reaches the
    origin."""
    ada, origin_id = _holding(template, tmp_path, field, BOUND + 1)
    folder = _origin_files(tmp_path / "mine")

    response = ada.client.post(
        f"/sharing/origins/{origin_id}/push/preview", json={"collaborator_name": "Ada"}
    )

    body = response.json()
    assert body["ok"] is False, body
    (error,) = body["errors"]
    _refused_at_the_push_preview(ada, origin_id, field, error["message"])
    assert _origin_files(tmp_path / "mine") == folder


@_EACH_FIELD
def test_a_workspace_holding_a_value_960_levels_deep_is_refused_at_its_push_preview_from_any_stack(
    tmp_path: Path, template: Path, field: tuple[str, str]
) -> None:
    """A value nested 960 levels refuses the Push preview in the same words
    through the daemon's call, from the test's depth and 300 frames deeper:
    naming where a settings leaf is set reads the settings layers without
    walking their leaves."""
    ada, origin_id = _holding(template, tmp_path, field, 960)
    folder = _origin_files(tmp_path / "mine")

    for frames in (0, DEEP):
        with pytest.raises(ValidationError) as refused:
            _from_frames(
                frames,
                lambda: ada.backend.daemon_call(
                    "sharing_push_preview", origin_id, collaborator_name="Ada"
                ),
            )
        _refused_at_the_push_preview(ada, origin_id, field, str(refused.value))
    assert _origin_files(tmp_path / "mine") == folder
