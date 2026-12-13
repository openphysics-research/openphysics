"""A published object is exactly its family's field list.

Every family's `deserialize` checks the object against the field list of
`data-model.md` §"Published Unit Families" and refuses with `ValidationError` a
field absent, a key the list does not name, or a value of another type
(`sharing.md` §"`families/`"). A checkpoint's rows are read through the family
readers and checked so before anything reads them (§ Reading a checkpoint,
step 4): a row its family refuses, or its reader cannot read, makes the
checkpoint invalid, and its materialization raises `CheckpointInvalidError`
rather than letting a raw `ValueError` out. A row the schema itself refuses
fails the database's integrity check, so the checkpoint is invalid before any
row is read.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from openphysics.errors import CheckpointInvalidError, ValidationError
from openphysics.sharing.discovery import classify_checkpoint
from openphysics.sharing.families import FAMILY_NAMES, SHAPE_BY_FAMILY, family_for
from openphysics.sharing.materialize import materialize
from openphysics.sharing.origin import OriginStore
from openphysics.store import ensure_project

import checkpoint_lab


#: Every family whose published object a `deserialize` reads: the unit families
#: and the one directory family carrying an `APPLY`. `workspace_bookkeeping`'s
#: codec is another unit's.
CHECKED = tuple(
    name
    for name in FAMILY_NAMES
    if (SHAPE_BY_FAMILY[name] == "unit" and name != "workspace_bookkeeping")
    or name == "imported_material"
)

#: The fields a field list makes conditional, which an object may leave out.
CONDITIONAL: dict[str, frozenset[str]] = {
    "node_assessment": frozenset({"concern"}),
    "imported_material": frozenset(
        {
            "root_kind",
            "share_url",
            "share_source",
            "title",
            "fetched_at",
            "raw_sha256",
            "turn_count",
            "omitted_count",
        }
    ),
}

#: The fields whose list admits any JSON value.
UNCONSTRAINED = frozenset({("presentation_state", "graph_fold_state")})


def _object(published_objects, family: str) -> dict[str, Any]:
    """One real object of ``family``, as a capture published it."""
    units = published_objects.get(family)
    assert units, f"the fixtures publish no {family} unit"
    return copy.deepcopy(next(iter(units.values())))


def _mistyped(value: Any) -> Any:
    """A value of another type than ``value``, which no field's shape admits."""
    if value is None:
        return {"mistyped": True}
    if isinstance(value, bool):
        return "yes"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(value)
    if isinstance(value, str):
        return 7
    if isinstance(value, list):
        return "mistyped"
    return ["mistyped"]


def test_every_checked_family_has_a_published_object(published_objects) -> None:
    assert sorted(set(CHECKED) - set(published_objects)) == []


@pytest.mark.parametrize("family", CHECKED)
def test_a_published_object_deserializes(published_objects, family: str) -> None:
    family_for(family).deserialize(_object(published_objects, family))


@pytest.mark.parametrize("family", CHECKED)
def test_each_field_the_list_names_is_required(published_objects, family: str) -> None:
    published = _object(published_objects, family)
    required = [field for field in published if field not in CONDITIONAL.get(family, ())]
    assert required
    for field in required:
        payload = {key: value for key, value in published.items() if key != field}
        with pytest.raises(ValidationError, match=f"'{field}' is absent"):
            family_for(family).deserialize(payload)


@pytest.mark.parametrize("family", CHECKED)
def test_a_key_the_list_does_not_name_is_refused(published_objects, family: str) -> None:
    payload = {**_object(published_objects, family), "smuggled": "value"}
    with pytest.raises(ValidationError, match="'smuggled' is not a field"):
        family_for(family).deserialize(payload)


@pytest.mark.parametrize("family", CHECKED)
def test_each_field_of_another_type_is_refused(published_objects, family: str) -> None:
    published = _object(published_objects, family)
    for field, value in published.items():
        if (family, field) in UNCONSTRAINED:
            continue
        payload = {**published, field: _mistyped(value)}
        with pytest.raises(ValidationError, match=f"'{field}"):
            family_for(family).deserialize(payload)


@pytest.mark.parametrize(
    "family,field",
    [
        ("guidance_entry", "tags"),
        ("stage", "declared_dependencies"),
        ("goal", "suggested_nodes"),
        ("goal", "deliverables"),
        ("goal", "suggested_stages"),
        ("goal", "suggested_artifacts"),
        ("goal", "one_off_instructions"),
        ("goal", "dependencies"),
        ("node", "tags"),
        ("cluster_node", "members"),
    ],
)
def test_a_list_of_strings_holds_nothing_else(
    published_objects, family: str, field: str
) -> None:
    """A set of identities, labels or tags, and a Goal's lists, which the store
    writes through one string normaliser, are lists of strings (`data-model.md`
    §"Published Unit Families")."""
    for item in (5, {"x": 1}, None):
        payload = {**_object(published_objects, family), field: ["kept", item]}
        with pytest.raises(ValidationError, match=rf"'{field}\[1\]' is not a string"):
            family_for(family).deserialize(payload)


def test_a_list_of_strings_is_not_a_string(published_objects) -> None:
    """A string is iterable, and splitting it into characters would write tags
    nobody authored."""
    payload = {**_object(published_objects, "node"), "tags": "xyz"}
    with pytest.raises(ValidationError, match="'tags' is not a list of strings"):
        family_for("node").deserialize(payload)


def test_a_nested_field_is_checked_by_its_own_shape(published_objects) -> None:
    stage = _object(published_objects, "stage")
    resolved = next(
        unit for unit in published_objects["stage"].values() if unit["products"]
    )
    products = copy.deepcopy(resolved["products"])
    products[0]["sort_order"] = "first"
    with pytest.raises(ValidationError, match=r"'products\[0\]\.sort_order'"):
        family_for("stage").deserialize({**stage, "products": products})


# --- a checkpoint carrying such an object -----------------------------------


@pytest.fixture()
def origin(tmp_path: Path) -> OriginStore:
    return OriginStore.create(tmp_path / "shared", label="Group", audience="personal")


@pytest.fixture()
def reader(tmp_path: Path):
    root = tmp_path / "reader"
    root.mkdir()
    return ensure_project(root)


def _checkpoint(origin: OriginStore, mutate: Any) -> str:
    """A checkpoint whose database ``mutate`` fills with rows written as given."""
    return checkpoint_lab.put_database(origin, mutate, origin=origin.identity().origin_id)


@pytest.mark.parametrize(
    ("column", "value", "message"),
    [
        ("content", b"\x00\xff", "'content'"),
        ("tags", "not json", "Expecting value"),
        ("ordering", "first", "invalid literal"),
    ],
    ids=["refused-by-its-field-list", "not-the-json-its-column-holds", "not-a-number"],
)
def test_a_row_its_family_cannot_read_makes_its_checkpoint_invalid(
    origin: OriginStore, reader, column: str, value: Any, message: str
) -> None:
    """A column holds any value its affinity keeps: bytes in a text column, text
    in an integer one. The reader that meets one, or the field list it hands
    it to, refuses the row, and the checkpoint with it."""
    checkpoint_id = _checkpoint(origin, checkpoint_lab.guidance_entry(**{column: value}))

    with pytest.raises(CheckpointInvalidError, match=message):
        materialize(origin, checkpoint_id, reader.paths)


def test_an_import_rooted_outside_its_class_makes_its_checkpoint_invalid(
    origin: OriginStore, reader
) -> None:
    def write(store: Any) -> None:
        store.set_onboarded_files(
            [{"import_id": "imp-0123456789abcdef", "path": "write-up", "build_policy": "buildable"}]
        )
        store.write_checkpoint_directory_members(
            [
                {
                    "family": "imported_material",
                    "unit_id": "imp-0123456789abcdef",
                    "path": "",
                    "object_hash": None,
                }
            ]
        )

    checkpoint_id = checkpoint_lab.put_written(
        origin, write, origin=origin.identity().origin_id
    )

    with pytest.raises(CheckpointInvalidError, match="not an import root"):
        materialize(origin, checkpoint_id, reader.paths)


def test_a_value_the_schema_refuses_makes_the_checkpoint_invalid(
    origin: OriginStore, reader
) -> None:
    """A row written past a `CHECK` constraint fails the database's integrity
    check, so the checkpoint is invalid before any row is read."""

    def mutate(conn: Any) -> None:
        conn.execute("PRAGMA ignore_check_constraints = ON")
        checkpoint_lab.guidance_entry(author_kind="robot")(conn)
        conn.execute("PRAGMA ignore_check_constraints = OFF")

    checkpoint_id = _checkpoint(origin, mutate)

    arrival = classify_checkpoint(origin, checkpoint_id)
    assert arrival.state == "invalid"
    assert "integrity check" in arrival.detail
    with pytest.raises(CheckpointInvalidError, match="integrity check"):
        materialize(origin, checkpoint_id, reader.paths)


# --- a record directory's object ---------------------------------------------


def test_a_record_directory_object_is_checked_where_it_is_placed(
    published_objects,
) -> None:
    """The family has no `deserialize`, so `file_root_object`, which places every
    published directory object, checks it against the field list."""
    family = family_for("record_directory")
    published = _object(published_objects, "record_directory")
    assert family.file_root_object(published) is None
    for payload, message in (
        ({**published, "smuggled": 1}, "'smuggled' is not a field"),
        ({**published, "path": 7}, "'path' is not a string"),
        ({key: value for key, value in published.items() if key != "path"}, "'path' is absent"),
        ({**published, "entries": [["a.py"]]}, r"'entries\[0\]' is not a \[path, object\]"),
        ({**published, "root_kind": "file"}, "'root_kind' is not a field"),
    ):
        with pytest.raises(ValidationError, match=message):
            family.file_root_object(payload)


@pytest.mark.parametrize(
    ("unit_id", "root", "message"),
    [
        ("../escape", None, "not a path inside the project"),
        (".openphysics/record/code/abcd.0_R1", "member", "root_kind"),
    ],
    ids=["outside-the-project", "a-file-root"],
)
def test_a_record_directory_of_another_shape_makes_its_checkpoint_invalid(
    origin: OriginStore, reader, unit_id: str, root: str | None, message: str
) -> None:
    """A record directory is a directory inside the project: its root row names
    a stored path and no object."""
    root_object = None if root is None else origin.write_object(b"# Derivation\n")

    def mutate(conn: Any) -> None:
        conn.execute(
            "INSERT INTO checkpoint_directory_members (family, unit_id, path, object_hash) "
            "VALUES ('record_directory', ?, '', ?)",
            (unit_id, root_object),
        )

    checkpoint_id = _checkpoint(origin, mutate)

    with pytest.raises(CheckpointInvalidError, match=message):
        materialize(origin, checkpoint_id, reader.paths)


# --- how deep a value nests ---------------------------------------------------


#: The fields whose list admits arbitrary JSON, each with the type its value
#: takes: a list, an object, or any value.
ARBITRARY: dict[tuple[str, str], str] = {
    ("node_provenance", "libraries"): "list",
    ("goal_edit_proposal", "fields"): "object",
    ("communication", "payload"): "object",
    ("attribution_delegation", "inferred_roles"): "list",
    ("attribution_delegation", "inferred_targets"): "list",
    ("attribution_delegation", "inferred_deliverables"): "list",
    ("cluster_node", "quality_warnings"): "list",
    ("presentation_state", "graph_fold_state"): "any",
    ("research_context", "conventions"): "list",
    ("operational_preferences", "staff"): "list",
    ("operational_preferences", "workflow"): "object",
    ("operational_preferences", "digester"): "object",
    ("operational_preferences", "curator"): "object",
    ("operational_preferences", "summaries"): "object",
    ("operational_preferences", "search_weights"): "object",
}


def nested_list(levels: int) -> list[Any]:
    """A list nested ``levels`` levels deep, built level by level, a scalar at
    its deepest level."""
    value: list[Any] = ["deepest"]
    for _ in range(levels - 1):
        value = [value]
    return value


def nested_object(levels: int) -> dict[str, Any]:
    """An object nested ``levels`` levels deep, built level by level, a scalar
    at its deepest level."""
    value: dict[str, Any] = {"deepest": 1}
    for _ in range(levels - 1):
        value = {"deeper": value}
    return value


def _of_its_type(kind: str, levels: int) -> Any:
    return nested_object(levels) if kind == "object" else nested_list(levels)


@pytest.mark.parametrize("family", CHECKED)
def test_every_field_given_a_value_nested_past_the_bound_is_refused(
    published_objects, family: str
) -> None:
    """A list or an object nested 101 levels is no value any field's list
    admits: a closed shape refuses it by its type, and a field admitting
    arbitrary JSON by how deep it nests."""
    published = _object(published_objects, family)
    for field in published:
        for deep in (nested_list(101), nested_object(101)):
            with pytest.raises(ValidationError, match=f"'{field}"):
                family_for(family).deserialize({**published, field: deep})


@pytest.mark.parametrize(
    ("family", "field"), sorted(ARBITRARY), ids=[f"{f}.{g}" for f, g in sorted(ARBITRARY)]
)
def test_a_field_admitting_arbitrary_json_takes_it_to_the_bound_and_no_deeper(
    published_objects, family: str, field: str
) -> None:
    """At exactly 100 levels the value is the field's; at 101 its family
    refuses it, naming the field and the bound."""
    published = _object(published_objects, family)
    kind = ARBITRARY[(family, field)]

    family_for(family).deserialize({**published, field: _of_its_type(kind, 100)})
    with pytest.raises(ValidationError) as refused:
        family_for(family).deserialize({**published, field: _of_its_type(kind, 101)})
    assert str(refused.value) == f"{family}: '{field}' nests deeper than 100 levels."


@pytest.mark.parametrize(
    ("family", "field"),
    sorted(key for key, kind in ARBITRARY.items() if kind != "any"),
    ids=[f"{f}.{g}" for (f, g), kind in sorted(ARBITRARY.items()) if kind != "any"],
)
def test_a_value_of_another_type_nested_past_the_bound_is_refused_for_its_type(
    published_objects, family: str, field: str
) -> None:
    """A field is asked its type before how deep its value nests: a value of
    the other type, nested 101 levels, is refused as not of the field's type."""
    published = _object(published_objects, family)
    kind = ARBITRARY[(family, field)]
    other = "list" if kind == "object" else "object"

    with pytest.raises(ValidationError) as refused:
        family_for(family).deserialize({**published, field: _of_its_type(other, 101)})
    assert f"'{field}' is not a" in str(refused.value)
    assert "nests deeper" not in str(refused.value)
