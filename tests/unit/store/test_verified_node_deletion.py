"""Deleting a verified node: who may, which refusal comes first, and what it does.

`dependency-graph-model.md` §Edits, Flags, And Cascades, "Delete rules". A
`verified` node is deleted by the human, and by an agent only while the
effective `workflow.auto_node_edits` is on; a `locked` node is deleted by no
one, and neither is a node that a locked node declares as a dependency. The
refusals are ordered by what the node is before who asks, and each is raised
before anything is written. The dry run answers the same refusals, the one for
a missing `repair` apart, and reports the inventory the Node Inspector builds
its confirmation from.
"""

from __future__ import annotations

import json
import random
import sqlite3
from collections import defaultdict
from pathlib import Path

import pytest

from openphysics.errors import ConflictError, NotFoundError, ValidationError
from openphysics.store import DeleteInventory, DeleteResult, ensure_project


NODE_FIELDS = {"variables_introduced": [], "variables_used": [], "assumptions": []}


def _mk(store, label: str, deps: tuple[str, ...] = ()) -> None:
    store.store_node(
        label=label, description=label.lower(), content=f"${label.lower()}$",
        dependencies=list(deps), actor="human", **NODE_FIELDS,
    )


def _verify(store, *labels: str) -> None:
    for label in labels:
        store.judge_node(label=label, verdict="NOISSUE", feedback="stands")
        assert store.get_node(label).node.status == "verified", label


def _resolved_stage(store, *, stem: str, upstream: str | None = None, product: str | None = None) -> str:
    """One resolved Stage, its husk declaring ``upstream`` where one is named,
    curated into ``product`` (a stand-in product where none is named)."""
    store.store_prenode(
        label_stem=stem, description="draft", content="sketch",
        dependencies=[upstream] if upstream else [],
    )
    handle = f"draft:{stem.upper()}"
    store.store_node(
        label=product or f"{stem.upper()}_PRODUCT", description="product", content="y = 2",
        draft_handle=handle, actor="human", override_review=True, **NODE_FIELDS,
    )
    store.mark_draft_resolved(draft_handle=handle, resolution_state="resolved", note="curated")
    return handle


def _fingerprint(store) -> tuple:
    """Everything a refused delete or a dry run must leave as it found it."""
    with sqlite3.connect(store.paths.db_path) as conn:
        return (
            conn.execute(
                "SELECT label, status, review_state, flagged, flag_reason FROM nodes ORDER BY label"
            ).fetchall(),
            conn.execute(
                "SELECT node_id, depends_on_node_id FROM dependencies ORDER BY 1, 2"
            ).fetchall(),
            conn.execute(
                "SELECT draft_handle, resolution_state FROM draft_handles ORDER BY 1"
            ).fetchall(),
            conn.execute("SELECT COUNT(*) FROM change_log").fetchone(),
            conn.execute("SELECT COUNT(*) FROM flag_history").fetchone(),
            conn.execute("SELECT * FROM project_state_revisions ORDER BY 1").fetchall(),
        )


def _last_change_id(store) -> int:
    with sqlite3.connect(store.paths.db_path) as conn:
        return int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM change_log").fetchone()[0])


def _rows_since(store, change_id: int) -> list[tuple]:
    with sqlite3.connect(store.paths.db_path) as conn:
        return conn.execute(
            "SELECT target_label_snapshot, operation, field, actor, reason, new_value "
            "FROM change_log WHERE id > ? ORDER BY id",
            (change_id,),
        ).fetchall()


def _gone(store, label: str) -> bool:
    try:
        store.get_node(label)
    except NotFoundError:
        return True
    return False


# --- the refusals' sentences ----------------------------------------------------


def _locked(label: str) -> str:
    return f"{label} is locked, and a locked node is not deleted. It has to be unlocked first."


def _locked_dependent(label: str, labels: str) -> str:
    return (
        f"{label} is not deleted while a locked node depends on it: {labels}. "
        "A locked node has to be unlocked first."
    )


def _verified_gate(label: str) -> str:
    return (
        f"Deleting the verified node {label} is the user's decision, and "
        "workflow.auto_node_edits is off (workflow.full_auto also turns it on). "
        "Until the user enables it, put the deletion to them."
    )


def _repair_gate(label: str) -> str:
    return (
        f"Deleting {label} with repair=true rewrites every node that declares it as "
        "a dependency, and workflow.auto_node_edits is off (workflow.full_auto also "
        "turns it on). Until the user enables it, put the deletion to them."
    )


def _has_dependents(label: str, count: int, labels: str) -> str:
    noun = "dependent" if count == 1 else "dependents"
    return (
        f"{label} has {count} {noun}: {labels}. A repair delete removes that "
        "dependency from each; the graph nodes among them lose their review pass "
        "and receive their own flag if they lack one. Nodes directly below them "
        "lose their review pass too, and verified nodes at or below them return to "
        "provisional."
    )


# --- the order of the refusals, rung by rung ----------------------------------------


def _build(store, kind: str) -> str:
    """One kind of subject, alone in its project; the label a delete names."""
    if kind == "missing":
        _mk(store, "OTHER")
        return "NOPE"
    if kind == "locked":
        _mk(store, "LK")
        _verify(store, "LK")
        store.lock_node(label="LK", actor="human")
        return "LK"
    if kind == "verified_under_a_lock":
        _mk(store, "VL")
        _mk(store, "VLD", ("VL",))
        _verify(store, "VL", "VLD")
        store.lock_node(label="VLD", actor="human")
        return "VL"
    if kind == "provisional_under_a_lock":
        # Lock first, then demote the node the lock rests on by a human edit:
        # the one way a provisional node comes to have a locked dependent.
        _mk(store, "PL")
        _mk(store, "PLD", ("PL",))
        _verify(store, "PL", "PLD")
        store.lock_node(label="PLD", actor="human")
        store.store_node(label="PL", content="$pl + 1$", actor="human", may_update=True)
        assert store.get_node("PL").node.status == "provisional"
        return "PL"
    if kind == "verified_leaf":
        _mk(store, "V")
        _verify(store, "V")
        return "V"
    if kind == "verified_with_a_dependent":
        _mk(store, "VD")
        _mk(store, "VDC", ("VD",))
        _verify(store, "VD")
        return "VD"
    if kind == "verified_flagged_leaf":
        _mk(store, "VF")
        _verify(store, "VF")
        store.flag_node(label="VF", reason="suspect", actor="human")
        assert store.get_node("VF").node.status == "verified"
        return "VF"
    if kind == "provisional_with_a_dependent":
        _mk(store, "P")
        _mk(store, "PC", ("P",))
        return "P"
    if kind == "provisional_leaf":
        _mk(store, "PP")
        return "PP"
    raise AssertionError(kind)


_KINDS = (
    "missing",
    "locked",
    "verified_under_a_lock",
    "provisional_under_a_lock",
    "verified_leaf",
    "verified_with_a_dependent",
    "verified_flagged_leaf",
    "provisional_with_a_dependent",
    "provisional_leaf",
)

# (actor, the project's settings): the human; an agent with agent node edits
# off, off with flag repair mode on, on, and given by the umbrella alone.
_ASKERS = {
    "human": ("human", {}),
    "agent_setting_off": ("agent", {}),
    "agent_flag_repair_mode_only": ("agent", {"workflow.flag_repair_mode": True}),
    "agent_setting_on": ("agent", {"workflow.auto_node_edits": True}),
    "agent_full_auto_leaf_off": ("agent", {"workflow.full_auto": True}),
}


def _expected(kind: str, asker: str, repair: bool) -> str | type | None:
    """The one refusal the order gives the cell, ``None`` for a deletion."""
    if kind == "missing":
        return NotFoundError
    if kind == "locked":
        return _locked("LK")
    if kind == "verified_under_a_lock":
        return _locked_dependent("VL", "VLD")
    if kind == "provisional_under_a_lock":
        return _locked_dependent("PL", "PLD")
    gated = asker in {"agent_setting_off", "agent_flag_repair_mode_only"}
    if gated and kind.startswith("verified"):
        return _verified_gate({"verified_leaf": "V", "verified_with_a_dependent": "VD",
                               "verified_flagged_leaf": "VF"}[kind])
    if gated and repair:
        return _repair_gate({"provisional_with_a_dependent": "P", "provisional_leaf": "PP"}[kind])
    if not repair and kind == "verified_with_a_dependent":
        return _has_dependents("VD", 1, "VDC")
    if not repair and kind == "provisional_with_a_dependent":
        return _has_dependents("P", 1, "PC")
    return None


@pytest.mark.parametrize("repair", [False, True])
@pytest.mark.parametrize("asker", list(_ASKERS))
@pytest.mark.parametrize("kind", _KINDS)
def test_each_cell_gets_the_one_refusal_the_order_names(
    project_root: Path, kind: str, asker: str, repair: bool
) -> None:
    """Nine kinds of subject against the human and four agent settings, with and
    without `repair`: one sentence a cell, the dry run's the same but for the
    missing `repair`, and nothing written by either a refusal or a dry run."""
    store = ensure_project(project_root)
    label = _build(store, kind)
    actor, settings = _ASKERS[asker]
    for path, value in settings.items():
        store.patch_config(path, value)
    expected = _expected(kind, asker, repair)

    before = _fingerprint(store)
    for dry_run in (True, False):
        if expected is NotFoundError:
            with pytest.raises(NotFoundError):
                store.delete_node(label=label, actor=actor, repair=repair, dry_run=dry_run)
        elif isinstance(expected, str) and not (dry_run and "has 1 dependent" in expected):
            with pytest.raises(ConflictError) as refused:
                store.delete_node(label=label, actor=actor, repair=repair, dry_run=dry_run)
            assert str(refused.value) == expected
        elif dry_run:
            inventory = store.delete_node(label=label, actor=actor, repair=repair, dry_run=True)
            assert isinstance(inventory, DeleteInventory)
            assert inventory.label == label
        else:
            result = store.delete_node(label=label, actor=actor, repair=repair)
            assert isinstance(result, DeleteResult) and result.deleted_label == label
            assert _gone(store, label)
            continue
        assert _fingerprint(store) == before, "a refusal or a dry run wrote something"


@pytest.mark.parametrize(
    ("name", "value"),
    [("repair", "false"), ("repair", 1), ("repair", None), ("dry_run", "true"), ("dry_run", 0)],
)
def test_a_repair_or_a_dry_run_that_is_no_boolean_is_refused(
    project_root: Path, name: str, value: object
) -> None:
    """A JSON string reaches the store as text, and read by truthiness `"false"`
    would rewrite every dependent. It is refused before the node is read."""
    store = ensure_project(project_root)
    _mk(store, "UP")
    _mk(store, "DOWN", ("UP",))
    before = _fingerprint(store)

    with pytest.raises(ValidationError) as refused:
        store.delete_node(label="UP", actor="human", **{name: value})

    assert str(refused.value) == f"{name} must be true or false."
    assert _fingerprint(store) == before


def test_flag_repair_mode_does_not_open_a_flagged_verified_node_with_dependents(
    project_root: Path,
) -> None:
    """The scope opens a flagged verified node to edits, not to deletion."""
    store = ensure_project(project_root)
    _mk(store, "FV")
    _mk(store, "FVC", ("FV",))
    _verify(store, "FV", "FVC")
    store.flag_node(label="FV", reason="suspect", actor="human")
    store.patch_config("workflow.flag_repair_mode", True)

    for repair in (False, True):
        with pytest.raises(ConflictError) as refused:
            store.delete_node(label="FV", actor="agent", repair=repair)
        assert str(refused.value) == _verified_gate("FV")

    store.patch_config("workflow.auto_node_edits", True)
    with pytest.raises(ConflictError) as refused:
        store.delete_node(label="FV", actor="agent")
    assert str(refused.value) == _has_dependents("FV", 1, "FVC")
    assert store.delete_node(label="FV", actor="agent", repair=True).affected_dependents == ["FVC"]


@pytest.mark.parametrize("asker", ["human", "agent_setting_on"])
def test_the_locks_refusal_names_the_locked_dependents_alone(project_root: Path, asker: str) -> None:
    """Locked dependents among unlocked ones: the refusal names the locked ones,
    for the dry run too, and nothing is written."""
    store = ensure_project(project_root)
    _mk(store, "X")
    _mk(store, "A_OPEN", ("X",))
    _mk(store, "B_LOCK", ("X",))
    _mk(store, "C_OPEN", ("X",))
    _mk(store, "D_LOCK", ("X",))
    _verify(store, "X", "A_OPEN", "B_LOCK", "D_LOCK")
    store.lock_node(label="B_LOCK", actor="human")
    store.lock_node(label="D_LOCK", actor="human")
    store.store_prenode(label_stem="live", description="draft", content="sketch", dependencies=["X"])
    actor, settings = _ASKERS[asker]
    for path, value in settings.items():
        store.patch_config(path, value)
    before = _fingerprint(store)

    for repair in (False, True):
        for dry_run in (True, False):
            with pytest.raises(ConflictError) as refused:
                store.delete_node(label="X", actor=actor, repair=repair, dry_run=dry_run)
            assert str(refused.value) == _locked_dependent("X", "B_LOCK, D_LOCK")
    assert _fingerprint(store) == before


# (the kind of subject, who asks, repair): one cell for each sentence that names
# the node, and the dry run's inventory.
_SPELLED_CELLS = {
    "locked": ("locked", "human", False),
    "locked_dependent": ("verified_under_a_lock", "human", True),
    "verified_gate": ("verified_leaf", "agent_setting_off", False),
    "repair_gate": ("provisional_leaf", "agent_setting_off", True),
    "has_dependents": ("provisional_with_a_dependent", "human", False),
}


@pytest.mark.parametrize("cell", list(_SPELLED_CELLS))
def test_a_label_spelled_otherwise_is_named_by_its_stored_label(project_root: Path, cell: str) -> None:
    """The command line takes the label as the user types it; every refusal,
    and the dry run's inventory, names the node as the graph stores it."""
    kind, asker, repair = _SPELLED_CELLS[cell]
    store = ensure_project(project_root)
    label = _build(store, kind)
    actor, settings = _ASKERS[asker]
    for path, value in settings.items():
        store.patch_config(path, value)
    spelled = f" {label.lower()} "

    with pytest.raises(ConflictError) as refused:
        store.delete_node(label=spelled, actor=actor, repair=repair)

    assert str(refused.value) == _expected(kind, asker, repair)


def test_the_dry_run_names_the_node_by_its_stored_label(project_root: Path) -> None:
    store = ensure_project(project_root)
    _mk(store, "EOM_SCALAR")
    _mk(store, "USES", ("EOM_SCALAR",))
    _verify(store, "EOM_SCALAR")

    inventory = store.delete_node(label="eom scalar", actor="human", dry_run=True)

    assert inventory.label == "EOM_SCALAR"
    assert inventory.dependents == [{"label": "USES", "status": "provisional"}]


# --- what a verified deletion does ------------------------------------------------


def test_a_repair_delete_of_a_verified_node_rewrites_and_demotes_its_cone(
    project_root: Path,
) -> None:
    """`A` verified; `B` verified on `A`, `C` verified on `B`, `P` provisional on
    `A`. Each direct dependent loses its edge and its pass and becomes a tip;
    `C` is demoted, loses its pass and inherits from `B`; one `flag_cascade` row
    on `A` lists `C`."""
    store = ensure_project(project_root)
    _mk(store, "A")
    _mk(store, "B", ("A",))
    _mk(store, "C", ("B",))
    _mk(store, "P", ("A",))
    _verify(store, "A", "B", "C")
    since = _last_change_id(store)

    result = store.delete_node(label="A", actor="human", repair=True)

    assert result.deleted_label == "A"
    assert result.affected_dependents == ["B", "P"]
    assert _gone(store, "A")
    nodes = {label: store.get_node(label).node for label in ("B", "C", "P")}
    assert {
        label: (
            node.status, node.review_state, node.flagged, node.flag_reason,
            node.flag_source, node.flag_source_label, node.dependencies,
        )
        for label, node in nodes.items()
    } == {
        "B": ("provisional", "unreviewed", True, "upstream deleted: A", "direct", None, []),
        "C": ("provisional", "unreviewed", True, "upstream flagged: B", "inherited", "B", ["B"]),
        "P": ("provisional", "unreviewed", True, "upstream deleted: A", "direct", None, []),
    }
    rows = _rows_since(store, since)
    reason = "upstream deleted: A"
    assert sorted(row[:5] for row in rows) == sorted([
        ("B", "update", "dependencies", "human", reason),
        ("B", "clear_review_pass", "review_state", "system", reason),
        ("B", "unverify", "status", "system", reason),
        ("B", "flag", None, "system", None),
        ("C", "clear_review_pass", "review_state", "system", reason),
        ("C", "unverify", "status", "system", reason),
        ("P", "update", "dependencies", "human", reason),
        ("P", "flag", None, "system", None),
        ("A", "flag_cascade", "flag_overlay", "system", "upstream flagged: B"),
        ("A", "delete", None, "human", None),
    ])
    (cascade,) = [row for row in rows if row[1] == "flag_cascade"]
    assert '"label": "C"' in cascade[5] and '"label": "B"' not in cascade[5]


def test_a_chain_of_five_verified_nodes_ends_provisional_throughout(project_root: Path) -> None:
    store = ensure_project(project_root)
    labels = ("A", "B", "C", "D", "E")
    previous: tuple[str, ...] = ()
    for label in labels:
        _mk(store, label, previous)
        previous = (label,)
    _verify(store, *labels)

    store.delete_node(label="A", actor="human", repair=True)

    states = {label: store.get_node(label).node for label in labels[1:]}
    assert {label: (node.status, node.review_state, node.flagged) for label, node in states.items()} == {
        "B": ("provisional", "unreviewed", True),
        "C": ("provisional", "unreviewed", True),
        "D": ("provisional", "local_verified", True),
        "E": ("provisional", "local_verified", True),
    }


def test_a_verified_node_with_no_dependents_is_deleted_plainly(project_root: Path) -> None:
    store = ensure_project(project_root)
    _mk(store, "LEAF")
    _verify(store, "LEAF")
    since = _last_change_id(store)

    result = store.delete_node(label="LEAF", actor="human")

    assert (result.deleted_label, result.affected_dependents) == ("LEAF", [])
    assert _gone(store, "LEAF")
    assert [row[:4] for row in _rows_since(store, since)] == [("LEAF", "delete", None, "human")]


def test_an_open_draft_among_the_dependents_is_named_and_loses_its_edge_unflagged(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _mk(store, "X")
    _mk(store, "S", ("X",))
    _verify(store, "X")
    store.store_prenode(label_stem="live", description="draft", content="sketch", dependencies=["X"])

    with pytest.raises(ConflictError) as refused:
        store.delete_node(label="X", actor="human")
    assert str(refused.value) == _has_dependents("X", 2, "S, draft:LIVE")

    result = store.delete_node(label="X", actor="human", repair=True)

    assert result.affected_dependents == ["S"]
    with sqlite3.connect(store.paths.db_path) as conn:
        draft = conn.execute(
            "SELECT n.flagged, (SELECT COUNT(*) FROM dependencies d WHERE d.node_id = n.node_id) "
            "FROM nodes n WHERE n.label = 'draft:LIVE'"
        ).fetchone()
    assert draft == (0, 0)
    assert store.get_node("S").node.flagged is True
    assert result.affected_drafts == ["draft:LIVE"]


def test_repair_delete_syncs_an_open_draft_declaration_with_the_remaining_edges(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _mk(store, "FORMER_INPUT")
    _mk(store, "KEPT")
    _verify(store, "FORMER_INPUT")
    store.store_prenode(
        label_stem="live", description="draft", content="sketch",
        dependencies=["former input", "kept"],
    )
    store.patch_config("workflow.labels_locked", False)
    store.rename_node(label="FORMER_INPUT", new_label="REMOVED", actor="human")

    store.delete_node(label="REMOVED", actor="human", repair=True)

    with sqlite3.connect(store.paths.db_path) as conn:
        (declared,) = conn.execute(
            "SELECT declared_dependencies FROM draft_handles WHERE draft_handle = 'draft:LIVE'"
        ).fetchone()
    record = store.get_prenode("draft:LIVE")
    assert record.dependencies == ["KEPT"]
    assert json.loads(declared) == ["KEPT"]
    assert record.repair_deleted_dependencies == ["REMOVED"]


def test_a_husk_among_the_dependents_is_neither_counted_nor_named(project_root: Path) -> None:
    store = ensure_project(project_root)
    _mk(store, "X")
    _verify(store, "X")
    handle = _resolved_stage(store, stem="work", upstream="X")
    _mk(store, "S", ("X",))

    with pytest.raises(ConflictError) as refused:
        store.delete_node(label="X", actor="human")

    assert str(refused.value) == _has_dependents("X", 1, "S")
    inventory = store.delete_node(label="X", actor="human", dry_run=True)
    assert inventory.dependents == [{"label": "S", "status": "provisional"}]

    result = store.delete_node(label="X", actor="human", repair=True)

    assert result.affected_drafts == []
    assert store.get_prenode(handle).repair_deleted_dependencies == []
    with sqlite3.connect(store.paths.db_path) as conn:
        (declared,) = conn.execute(
            "SELECT declared_dependencies FROM draft_handles WHERE draft_handle = ?", (handle,),
        ).fetchone()
    assert json.loads(declared) == ["X"]


def test_eleven_dependents_name_ten_and_count_the_rest(project_root: Path) -> None:
    store = ensure_project(project_root)
    _mk(store, "X")
    _verify(store, "X")
    for index in range(11):
        _mk(store, f"D{index:02d}", ("X",))

    with pytest.raises(ConflictError) as refused:
        store.delete_node(label="X", actor="human")

    named = ", ".join(f"D{index:02d}" for index in range(10))
    assert str(refused.value) == _has_dependents("X", 11, f"{named} and 1 more")


def test_twelve_locked_dependents_name_ten_and_count_the_rest(project_root: Path) -> None:
    store = ensure_project(project_root)
    _mk(store, "X")
    _verify(store, "X")
    for index in range(12):
        _mk(store, f"L{index:02d}", ("X",))
        _verify(store, f"L{index:02d}")
        store.lock_node(label=f"L{index:02d}", actor="human")
    before = _fingerprint(store)

    named = ", ".join(f"L{index:02d}" for index in range(10))
    for dry_run in (True, False):
        with pytest.raises(ConflictError) as refused:
            store.delete_node(label="X", actor="human", repair=True, dry_run=dry_run)
        assert str(refused.value) == _locked_dependent("X", f"{named} and 2 more")
    assert _fingerprint(store) == before


def test_a_resolved_stages_verified_product_deleted_leaves_its_link_by_uid(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    handle = _resolved_stage(store, stem="stage", product="PRODUCT")
    _verify(store, "PRODUCT")
    with sqlite3.connect(store.paths.db_path) as conn:
        (product_uid,) = conn.execute("SELECT uid FROM nodes WHERE label = 'PRODUCT'").fetchone()

    store.delete_node(label="PRODUCT", actor="human")

    with sqlite3.connect(store.paths.db_path) as conn:
        link = conn.execute(
            "SELECT resolved_node_id, resolved_node_uid FROM draft_resolution_targets "
            "WHERE draft_handle = ?",
            (handle,),
        ).fetchone()
    assert link == (None, product_uid)
    entry = store.stage_staleness()[handle]
    assert entry["stale"] is True
    assert [(item["uid"], item["reason"]) for item in entry["stale_products"]] == [
        (product_uid, "vanished")
    ]


def test_a_locked_node_two_steps_below_keeps_its_lock_and_takes_the_flag(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _mk(store, "A")
    _mk(store, "B", ("A",))
    _mk(store, "L", ("B",))
    _verify(store, "A", "B", "L")
    store.lock_node(label="L", actor="human")

    store.delete_node(label="A", actor="human", repair=True)

    locked = store.get_node("L").node
    assert (locked.status, locked.review_state, locked.flagged, locked.flag_source_label) == (
        "locked", "unreviewed", True, "B",
    )
    assert store.get_node("B").node.flag_source == "direct"


@pytest.mark.parametrize("actor", ["human", "agent"])
def test_the_way_on_is_to_unlock_the_dependent_and_then_delete(
    project_root: Path, actor: str
) -> None:
    """What the refusal tells the reader to do works: the user unlocks the
    dependent, and the same repair delete then goes through."""
    store = ensure_project(project_root)
    if actor == "agent":
        store.patch_config("workflow.auto_node_edits", True)
    _mk(store, "X")
    _mk(store, "KEPT", ("X",))
    _verify(store, "X", "KEPT")
    store.lock_node(label="KEPT", actor="human")

    with pytest.raises(ConflictError) as refused:
        store.delete_node(label="X", actor=actor, repair=True)
    assert str(refused.value) == _locked_dependent("X", "KEPT")

    store.unlock_node(label="KEPT", actor="human")
    result = store.delete_node(label="X", actor=actor, repair=True)

    assert result.affected_dependents == ["KEPT"]
    kept = store.get_node("KEPT").node
    assert (kept.status, kept.flagged, kept.dependencies) == ("provisional", True, [])


# --- the dry run --------------------------------------------------------------------


def _independent_downstream(store, label: str) -> int:
    """The stable nodes strictly below the stable dependents, read off the raw
    tables by a walk of its own: each dependent's descendants, unioned, less the
    dependents and the node itself."""
    with sqlite3.connect(store.paths.db_path) as conn:
        status = dict(conn.execute("SELECT node_id, status FROM nodes").fetchall())
        (target,) = conn.execute("SELECT node_id FROM nodes WHERE label = ?", (label,)).fetchone()
        children: dict[int, set[int]] = defaultdict(set)
        for node_id, depends_on in conn.execute(
            "SELECT node_id, depends_on_node_id FROM dependencies"
        ).fetchall():
            children[depends_on].add(node_id)

    def descendants(start: int) -> set[int]:
        found: set[int] = set()
        stack = [start]
        while stack:
            for child in children[stack.pop()]:
                if child not in found:
                    found.add(child)
                    stack.append(child)
        return found

    direct = children[target]
    below: set[int] = set()
    for dependent in direct:
        if status[dependent] != "prenode":
            below |= descendants(dependent)
    return len({node for node in below - direct - {target} if status[node] != "prenode"})


def _open_drafts(store) -> set[str]:
    with sqlite3.connect(store.paths.db_path) as conn:
        return {
            row[0]
            for row in conn.execute(
                "SELECT n.label FROM nodes n JOIN draft_handles dh ON dh.origin_node_id = n.node_id "
                "WHERE dh.resolution_state = 'open'"
            ).fetchall()
        }


def _history_verified_chain_and_a_provisional_dependent(store) -> tuple[str, int]:
    _mk(store, "A")
    _mk(store, "B", ("A",))
    _mk(store, "C", ("B",))
    _mk(store, "P", ("A",))
    _verify(store, "A", "B", "C")
    return "A", 1


def _history_chain(store) -> tuple[str, int]:
    previous: tuple[str, ...] = ()
    for label in ("A", "B", "C", "D", "E"):
        _mk(store, label, previous)
        previous = (label,)
    _verify(store, "A", "B", "C", "D", "E")
    return "A", 3


def _history_open_draft(store) -> tuple[str, int]:
    _mk(store, "X")
    _mk(store, "S", ("X",))
    _mk(store, "T", ("S",))
    _verify(store, "X")
    store.store_prenode(label_stem="live", description="draft", content="sketch", dependencies=["X"])
    # A draft below a dependent is passed through and counted by no one.
    store.store_prenode(label_stem="below", description="draft", content="sketch", dependencies=["S"])
    return "X", 1


def _history_husk(store) -> tuple[str, int]:
    _mk(store, "X")
    _verify(store, "X")
    _resolved_stage(store, stem="work", upstream="X")
    _mk(store, "S", ("X",))
    return "X", 0


def _history_eleven(store) -> tuple[str, int]:
    _mk(store, "X")
    _verify(store, "X")
    for index in range(11):
        _mk(store, f"D{index:02d}", ("X",))
    _mk(store, "BELOW", ("D03", "D07"))
    return "X", 1


def _history_stage_product(store) -> tuple[str, int]:
    _resolved_stage(store, stem="stage", product="PRODUCT")
    _mk(store, "USES", ("PRODUCT",))
    _verify(store, "PRODUCT")
    return "PRODUCT", 0


def _history_locked_below(store) -> tuple[str, int]:
    _mk(store, "A")
    _mk(store, "B", ("A",))
    _mk(store, "L", ("B",))
    _mk(store, "M", ("L",))
    _verify(store, "A", "B", "L", "M")
    store.lock_node(label="L", actor="human")
    return "A", 2


def _history_diamond(store) -> tuple[str, int]:
    """`A <- B`, `A <- C`, `B <- C`, `C <- D`: `C` is a dependent and also below
    `B`, and counts as a dependent; only `D` is below."""
    _mk(store, "A")
    _mk(store, "B", ("A",))
    _mk(store, "C", ("A", "B"))
    _mk(store, "D", ("C",))
    _verify(store, "A", "B", "C", "D")
    return "A", 1


def _history_cycle(store) -> tuple[str, int]:
    """`A <- B <- C`, and `A` declares `C`: the walk from `B` comes back to `A`,
    which is not counted."""
    _mk(store, "A")
    _mk(store, "B", ("A",))
    _mk(store, "C", ("B",))
    store.store_node(label="A", dependencies=["C"], actor="human", may_update=True)
    return "A", 1


_HISTORIES = {
    "verified_chain_and_a_provisional_dependent": _history_verified_chain_and_a_provisional_dependent,
    "chain_of_five": _history_chain,
    "open_draft": _history_open_draft,
    "husk": _history_husk,
    "eleven_dependents": _history_eleven,
    "stage_product": _history_stage_product,
    "locked_two_below": _history_locked_below,
    "diamond": _history_diamond,
    "cycle": _history_cycle,
}


def _flagged(store) -> dict[str, str | None]:
    with sqlite3.connect(store.paths.db_path) as conn:
        return dict(conn.execute("SELECT label, flag_reason FROM nodes WHERE flagged = 1").fetchall())


def _check_dry_run_against_the_delete(store, label: str) -> DeleteInventory:
    """The inventory against the delete that follows it. Every history here
    starts unflagged, so the nodes the delete flags under its own reason are
    the stable direct dependents. Deeper nodes inherit through stable edges."""
    assert _flagged(store) == {}, "a history with a flag in it says nothing of what the delete flags"
    before = _fingerprint(store)
    inventory = store.delete_node(label=label, actor="human", dry_run=True)
    assert _fingerprint(store) == before, "the dry run wrote something"
    assert isinstance(inventory, DeleteInventory)
    assert inventory.dry_run is True and inventory.label == label
    assert inventory.downstream == _independent_downstream(store, label)
    open_drafts = _open_drafts(store)
    since = _last_change_id(store)

    result = store.delete_node(label=label, actor="human", repair=True)

    stable = [item["label"] for item in inventory.dependents if item["status"] != "prenode"]
    drafts = [item["label"] for item in inventory.dependents if item["status"] == "prenode"]
    assert stable == result.affected_dependents
    assert drafts == result.affected_drafts
    edge_rows = {
        row[0] for row in _rows_since(store, since) if row[1] == "update" and row[2] == "dependencies"
    }
    assert sorted(drafts) == sorted(edge_rows & open_drafts)
    flagged = _flagged(store)
    assert set(flagged.values()) <= {f"upstream deleted: {label}"}
    assert set(stable) == set(flagged)
    assert len(store.flagged_node_labels()) == len(stable) + inventory.downstream
    return inventory


@pytest.mark.parametrize("history", list(_HISTORIES))
def test_the_dry_run_reports_what_the_delete_then_does(project_root: Path, history: str) -> None:
    """Its stable dependents are the ones the delete names, its open drafts the
    open prenodes whose edge the delete removes, and `downstream` the count an
    independent walk of the graph before the delete gives."""
    store = ensure_project(project_root)
    label, downstream = _HISTORIES[history](store)

    inventory = _check_dry_run_against_the_delete(store, label)

    assert inventory.downstream == downstream


@pytest.mark.parametrize("seed", range(12))
def test_the_dry_run_agrees_with_the_delete_on_random_graphs(project_root: Path, seed: int) -> None:
    """Random graphs of mixed statuses, open drafts, locks two steps down and
    the odd cycle through the node deleted."""
    rng = random.Random(seed)
    store = ensure_project(project_root)
    labels = [f"N{index:02d}" for index in range(10)]
    for index, label in enumerate(labels):
        deps = tuple(sorted(rng.sample(labels[:index], k=min(index, rng.randint(0, 3)))))
        _mk(store, label, deps)
    for label in labels:
        if rng.random() < 0.7:
            store.judge_node(label=label, verdict="NOISSUE", feedback="stands")
    for index in range(rng.randint(0, 2)):
        store.store_prenode(
            label_stem=f"draft{index}", description="draft", content="sketch",
            dependencies=[rng.choice(labels)],
        )
    target = rng.choice(labels[:5])
    if rng.random() < 0.3:
        store.store_node(
            label=target, dependencies=[labels[-1]], actor="human", may_update=True
        )
    direct = {item["label"] for item in store.delete_node(label=target, actor="human", dry_run=True).dependents}
    for label in labels:
        node = store.get_node(label).node
        if label not in direct and label != target and node.status == "verified" and rng.random() < 0.3:
            store.lock_node(label=label, actor="human")

    _check_dry_run_against_the_delete(store, target)


def test_the_dry_run_of_a_node_with_more_dependents_than_a_statement_binds(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine bounds the variables one statement binds (32,766 by default).
    Bounded here to 600, a node with 700 dependents gets its inventory, and the
    plain delete its refusal, as a node with seven does."""
    store = ensure_project(project_root)
    _mk(store, "X")
    _verify(store, "X")
    dependents = [f"D{index:03d}" for index in range(700)]
    result = store.store_nodes_batch(
        [
            {"label": label, "description": "d", "content": "$d$", "dependencies": ["X"], **NODE_FIELDS}
            for label in dependents
        ]
        + [{"label": "BELOW", "description": "b", "content": "$b$", "dependencies": ["D000"], **NODE_FIELDS}],
        actor="human",
    )
    assert not result.failed and not result.skipped
    connect = store._connect

    def bounded(**kwargs):
        conn = connect(**kwargs)
        conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 600)
        return conn

    monkeypatch.setattr(store, "_connect", bounded)

    inventory = store.delete_node(label="X", actor="human", dry_run=True)

    assert [item["label"] for item in inventory.dependents] == dependents
    assert inventory.downstream == 1
    with pytest.raises(ConflictError) as refused:
        store.delete_node(label="X", actor="human")
    assert str(refused.value) == _has_dependents("X", 700, f"{', '.join(dependents[:10])} and 690 more")
