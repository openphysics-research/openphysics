"""Every node and Stage belongs to a target, and a Stage carries its own identity.

Per `data-model.md` §Graph Tables / §Draft-Prenode-Queue and the sharing design's
section 11 schema obligations: `nodes.target_id` and `nodes.revision` are NOT
NULL, `draft_handles` carries `uid` plus its own stored `(target_id, revision)`,
and each `draft_resolution_targets` row stores the product node's travel identity
so the row outlives the node.

These tests are about the requirement itself, so they take the
`explicit_node_target` marker and see the unwrapped writers — the harness default
target (`conftest.HARNESS_TARGET_ID`) would otherwise answer for the caller.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from openphysics.errors import ConflictError, NotFoundError, ValidationError
from openphysics.store import ensure_project
from openphysics.store.product_judgments import node_unchained_hash

pytestmark = pytest.mark.explicit_node_target


def _target(store, label: str = "Horizon thermodynamics", **kwargs) -> dict:
    return store.target_create(
        label=label, deliverables=["a deliverable"], actor="human", **kwargs
    )


def _stable(store, label: str, **kwargs):
    return store.store_node(
        label=label,
        description=f"{label} description",
        content=r"\alpha",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="human",
        **kwargs,
    )


def _row(store, sql: str, params: tuple = ()) -> sqlite3.Row:
    with store._connect() as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(sql, params).fetchone()


def test_the_database_itself_refuses_the_rows(project_root: Path) -> None:
    """The requirement is in the DDL, not only in the writers: a `nodes` row with
    no target or no revision, and a `draft_handles` row missing any of uid,
    target or revision, are refused by the constraint."""
    store = ensure_project(project_root)
    target = _target(store)
    now = "2026-01-01T00:00:00Z"
    node_columns = (
        "uid, label, description, content, status, review_state, flagged, "
        "created_at, created_by, updated_at, status_changed_at, "
        "status_changed_by, notes, paper_references"
    )
    node_values = (
        "'node-probe', 'PROBE', 'd', 'c', 'provisional', 'unreviewed', 0, "
        f"'{now}', 'human', '{now}', '{now}', 'human', '', '[]'"
    )
    with store._connect() as conn:
        # No target at all, then a target with no revision.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(f"INSERT INTO nodes ({node_columns}) VALUES ({node_values})")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                f"INSERT INTO nodes ({node_columns}, target_id) "
                f"VALUES ({node_values}, ?)",
                (target["id"],),
            )
        # An unknown target is refused by the foreign key.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                f"INSERT INTO nodes ({node_columns}, target_id, revision) "
                f"VALUES ({node_values}, 'target-ffffffffffffffff', 0)"
            )
        for columns, values in (
            ("draft_handle, created_at", ("draft:PROBE", now)),
            (
                "draft_handle, uid, created_at",
                ("draft:PROBE", "stage-probe", now),
            ),
            (
                "draft_handle, uid, target_id, created_at",
                ("draft:PROBE", "stage-probe", target["id"], now),
            ),
        ):
            placeholders = ", ".join("?" for _ in values)
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    f"INSERT INTO draft_handles ({columns}) VALUES ({placeholders})",
                    values,
                )


def test_store_prenode_refuses_without_a_target(project_root: Path) -> None:
    store = ensure_project(project_root)
    with pytest.raises(ValidationError) as excinfo:
        store.store_prenode(
            label_stem="untargeted", description="d", content="c", actor="human"
        )
    assert "belongs to a target" in str(excinfo.value)


def test_store_node_refuses_a_create_with_neither_target_nor_stage(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    with pytest.raises(ValidationError) as excinfo:
        _stable(store, "UNTARGETED")
    message = str(excinfo.value)
    assert "belongs to a target" in message
    assert "draft_handle" in message


def test_a_named_target_lands_with_the_targets_current_revision(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    with store._write_transaction() as conn:
        conn.execute(
            "UPDATE targets SET revision = 3 WHERE id = ?", (target["id"],)
        )

    _stable(store, "HORIZON_AREA", target=target["id"])
    row = _row(
        store, "SELECT target_id, revision FROM nodes WHERE label = ?", ("HORIZON_AREA",)
    )
    assert row["target_id"] == target["id"]
    assert row["revision"] == 3


def test_a_target_may_be_named_by_label(project_root: Path) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    _stable(store, "HORIZON_AREA", target="horizon thermodynamics")
    row = _row(store, "SELECT target_id FROM nodes WHERE label = ?", ("HORIZON_AREA",))
    assert row["target_id"] == target["id"]


def test_an_unknown_target_is_a_not_found(project_root: Path) -> None:
    store = ensure_project(project_root)
    with pytest.raises(NotFoundError):
        _stable(store, "HORIZON_AREA", target="no such target")


def test_a_stage_records_its_own_identity_target_and_revision(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    result = store.store_prenode(
        label_stem="area law stage",
        description="Assemble the area law.",
        content="A/4G",
        target=target["id"],
        revision=2,
        actor="human",
    )
    handle = result.draft.draft_handle
    stage = _row(
        store,
        "SELECT uid, target_id, revision FROM draft_handles WHERE draft_handle = ?",
        (handle,),
    )
    assert stage["uid"].startswith("stage-")
    assert stage["target_id"] == target["id"]
    assert stage["revision"] == 2
    prenode = _row(
        store, "SELECT target_id, revision FROM nodes WHERE label = ?", (handle,)
    )
    assert (prenode["target_id"], prenode["revision"]) == (target["id"], 2)


def test_a_stage_takes_the_targets_revision_when_no_brief_supplies_one(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    with store._write_transaction() as conn:
        conn.execute("UPDATE targets SET revision = 5 WHERE id = ?", (target["id"],))
    result = store.store_prenode(
        label_stem="area law stage",
        description="d",
        content="c",
        target=target["id"],
        actor="human",
    )
    stage = _row(
        store,
        "SELECT revision FROM draft_handles WHERE draft_handle = ?",
        (result.draft.draft_handle,),
    )
    assert stage["revision"] == 5


def test_a_reemission_under_another_target_is_refused(project_root: Path) -> None:
    store = ensure_project(project_root)
    first = _target(store)
    second = _target(store, label="Second goal")
    store.store_prenode(
        label_stem="area law stage",
        description="d",
        content="c",
        target=first["id"],
        actor="human",
    )
    with pytest.raises(ConflictError) as excinfo:
        store.store_prenode(
            label_stem="area law stage",
            description="d",
            content="c2",
            target=second["id"],
            actor="human",
        )
    assert first["id"] in str(excinfo.value)


def test_a_reemission_at_a_later_revision_advances_the_stage_with_the_prenode(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    result = store.store_prenode(
        label_stem="area law stage",
        description="d",
        content="c",
        target=target["id"],
        revision=0,
        role_set="calculator",
        actor="agent",
    )
    handle = result.draft.draft_handle
    store.store_prenode(
        label_stem="area law stage",
        description="d",
        content="c2",
        target=target["id"],
        revision=1,
        role_set="calculator",
        actor="agent",
    )
    stage = _row(
        store,
        "SELECT revision FROM draft_handles WHERE draft_handle = ?",
        (handle,),
    )
    prenode = _row(store, "SELECT revision FROM nodes WHERE label = ?", (handle,))
    assert stage["revision"] == 1
    assert prenode["revision"] == 1


def test_a_curated_product_inherits_the_stages_loop(
    project_root: Path, make_curatable
) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    result = store.store_prenode(
        label_stem="area law stage",
        description="d",
        content="c",
        target=target["id"],
        revision=0,
        actor="human",
    )
    handle = result.draft.draft_handle
    make_curatable(store, handle)
    _stable(store, "HORIZON_AREA", draft_handle=handle)
    row = _row(
        store,
        "SELECT target_id, revision FROM nodes WHERE label = ?",
        ("HORIZON_AREA",),
    )
    assert (row["target_id"], row["revision"]) == (target["id"], 0)


def test_a_curation_write_naming_another_target_is_refused(
    project_root: Path, make_curatable
) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    other = _target(store, label="Second goal")
    result = store.store_prenode(
        label_stem="area law stage",
        description="d",
        content="c",
        target=target["id"],
        actor="human",
    )
    handle = result.draft.draft_handle
    make_curatable(store, handle)
    with pytest.raises(ValidationError) as excinfo:
        _stable(store, "HORIZON_AREA", draft_handle=handle, target=other["id"])
    assert target["id"] in str(excinfo.value)


def test_an_update_keeps_its_target_and_refuses_another(project_root: Path) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    other = _target(store, label="Second goal")
    _stable(store, "HORIZON_AREA", target=target["id"])

    store.store_node(
        label="HORIZON_AREA",
        content=r"\beta",
        may_update=True,
        target=target["id"],
        actor="human",
    )
    with pytest.raises(ValidationError):
        store.store_node(
            label="HORIZON_AREA",
            content=r"\gamma",
            may_update=True,
            target=other["id"],
            actor="human",
        )
    row = _row(store, "SELECT target_id FROM nodes WHERE label = ?", ("HORIZON_AREA",))
    assert row["target_id"] == target["id"]


def test_a_resolution_row_keeps_the_product_uid_after_the_node_is_deleted(
    project_root: Path, make_curatable
) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    result = store.store_prenode(
        label_stem="area law stage",
        description="d",
        content="c",
        target=target["id"],
        actor="human",
    )
    handle = result.draft.draft_handle
    make_curatable(store, handle)
    _stable(store, "HORIZON_AREA", draft_handle=handle)
    _stable(store, "SECOND_PRODUCT", draft_handle=handle)
    product_uid = _row(
        store, "SELECT uid FROM nodes WHERE label = ?", ("HORIZON_AREA",)
    )["uid"]

    store.delete_node(label="HORIZON_AREA", actor="human")

    with store._connect() as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT resolved_node_id, resolved_node_uid, resolved_label_snapshot, "
            "sort_order FROM draft_resolution_targets WHERE draft_handle = ? "
            "ORDER BY sort_order",
            (handle,),
        ).fetchall()
    assert [row["resolved_label_snapshot"] for row in rows] == [
        "HORIZON_AREA",
        "SECOND_PRODUCT",
    ]
    assert [row["sort_order"] for row in rows] == [0, 1]
    assert rows[0]["resolved_node_id"] is None
    assert rows[0]["resolved_node_uid"] == product_uid


def test_recording_the_same_product_under_a_new_label_keeps_one_row(
    project_root: Path, make_curatable
) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    result = store.store_prenode(
        label_stem="area law stage",
        description="d",
        content="c",
        target=target["id"],
        actor="human",
    )
    handle = result.draft.draft_handle
    make_curatable(store, handle)
    _stable(store, "HORIZON_AREA", draft_handle=handle)
    store.update_labels_locked(False)
    store.rename_node(label="HORIZON_AREA", new_label="HORIZON_AREA_V2", actor="human")

    store.store_node(
        label="HORIZON_AREA_V2",
        content=r"\beta",
        draft_handle=handle,
        may_update=True,
        actor="human",
    )

    with store._connect() as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT resolved_label_snapshot, resolved_node_uid, sort_order "
            "FROM draft_resolution_targets WHERE draft_handle = ?",
            (handle,),
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["resolved_label_snapshot"] == "HORIZON_AREA_V2"
    assert rows[0]["sort_order"] == 0


def test_a_product_cannot_take_a_label_another_product_recorded(
    project_root: Path, make_curatable
) -> None:
    """The handle's two unique keys can disagree about which row a write belongs
    to, and the refusal is typed rather than a raw constraint failure.

    Two products; the labels are then swapped between them, so re-curating the
    first under its new label would have the row matched by uid claim a label
    snapshot the other product's row already holds. The primary key cannot hold
    the label twice, and taking it would drop the other product off the Stage.
    """
    store = ensure_project(project_root)
    target = _target(store)
    handle = store.store_prenode(
        label_stem="area law stage",
        description="d",
        content="c",
        target=target["id"],
        actor="human",
    ).draft.draft_handle
    make_curatable(store, handle)
    _stable(store, "AAA", draft_handle=handle)
    _stable(store, "BBB", draft_handle=handle)
    store.update_labels_locked(False)
    store.rename_node(label="BBB", new_label="CCC", actor="human")
    store.rename_node(label="AAA", new_label="BBB", actor="human")

    with pytest.raises(ConflictError) as excinfo:
        store.store_node(
            label="BBB",
            content=r"\beta",
            draft_handle=handle,
            may_update=True,
            actor="human",
        )
    assert str(excinfo.value) == (
        f"Draft {handle} already records another product under the label BBB. "
        "Recording this node under it would take that product off the Stage; "
        "rename this node first."
    )
    with store._connect() as conn:
        rows = conn.execute(
            "SELECT resolved_label_snapshot, sort_order FROM "
            "draft_resolution_targets WHERE draft_handle = ? ORDER BY sort_order",
            (handle,),
        ).fetchall()
    assert [row["resolved_label_snapshot"] for row in rows] == ["AAA", "BBB"]


def _stage_with_two_products(store, make_curatable) -> tuple[str, dict[str, str]]:
    target = _target(store)
    handle = store.store_prenode(
        label_stem="area law stage",
        description="d",
        content="c",
        target=target["id"],
        actor="human",
    ).draft.draft_handle
    make_curatable(store, handle)
    for label in ("AAA", "BBB"):
        _stable(store, label, draft_handle=handle)
    return handle, {label: _uid(store, label) for label in ("AAA", "BBB")}


def _uid(store, label: str) -> str:
    return str(_row(store, "SELECT uid FROM nodes WHERE label = ?", (label,))["uid"])


def _resolution_rows(store, handle: str) -> list[tuple[str, int, str, bool]]:
    with store._connect() as conn:
        rows = conn.execute(
            "SELECT resolved_label_snapshot, sort_order, resolved_node_uid, "
            "resolved_node_id FROM draft_resolution_targets "
            "WHERE draft_handle = ? ORDER BY sort_order",
            (handle,),
        ).fetchall()
    return [
        (row[0], int(row[1]), str(row[2]), row[3] is not None) for row in rows
    ]


def test_a_deleted_products_label_takes_the_next_product_curated_under_it(
    project_root: Path, make_curatable
) -> None:
    """A deleted product's row holds no product, so re-curating its label is
    no taking of a product off the Stage: the new node takes the row and its
    place, the Stage resolves, and it reads current."""
    store = ensure_project(project_root)
    handle, uids = _stage_with_two_products(store, make_curatable)
    store.delete_node(label="AAA", actor="human")

    _stable(store, "AAA", draft_handle=handle)
    recreated = _uid(store, "AAA")

    assert recreated != uids["AAA"]
    assert _resolution_rows(store, handle) == [
        ("AAA", 0, recreated, True),
        ("BBB", 1, uids["BBB"], True),
    ]
    store.mark_draft_resolved(draft_handle=handle, resolution_state="resolved")
    assert store.stage_staleness()[handle] == {"stale": False, "stale_products": []}


def test_a_renamed_product_takes_the_label_a_deleted_product_held(
    project_root: Path, make_curatable
) -> None:
    """Where the curated node already has a row under its old label, that row
    takes the label and keeps its own place; the deleted product's row goes."""
    store = ensure_project(project_root)
    handle, uids = _stage_with_two_products(store, make_curatable)
    store.delete_node(label="AAA", actor="human")
    store.update_labels_locked(False)
    store.rename_node(label="BBB", new_label="AAA", actor="human")

    store.store_node(
        label="AAA",
        content=r"\beta",
        draft_handle=handle,
        may_update=True,
        actor="human",
    )

    assert _resolution_rows(store, handle) == [("AAA", 1, uids["BBB"], True)]
    store.mark_draft_resolved(draft_handle=handle, resolution_state="resolved")
    assert store.stage_staleness()[handle] == {"stale": False, "stale_products": []}


def test_a_target_carrying_live_work_cannot_be_deleted(
    project_root: Path,
) -> None:
    """The FK is the floor: `nodes.target_id` and `draft_handles.target_id` are
    both ON DELETE RESTRICT, so a target cannot be deleted out from under a row
    that names it. An open prenode is refused; an abandoned husk and its Stage go
    with the target instead (`data-model.md` §Targets, and
    `test_target_delete_husk_cleanup.py` for the removal itself)."""
    store = ensure_project(project_root)
    target = _target(store)
    result = store.store_prenode(
        label_stem="area law stage",
        description="d",
        content="c",
        target=target["id"],
        actor="human",
    )
    handle = result.draft.draft_handle

    with pytest.raises(ConflictError) as open_prenode:
        store.target_delete(target["id"], actor="human")
    assert "open prenode" in str(open_prenode.value)

    store.mark_draft_resolved(
        draft_handle=handle,
        resolution_state="abandoned",
        note="not needed",
        actor="human",
    )
    removed = store.target_delete(target["id"], actor="human")
    assert [husk["label"] for husk in removed["removes"]["husks"]] == [handle]
    assert [stage["draft_handle"] for stage in removed["removes"]["stages"]] == [handle]
    with pytest.raises(NotFoundError):
        store.get_prenode(handle)


def test_the_hierarchy_source_carries_the_stages_stored_loop_and_product_uids(
    project_root: Path, make_curatable
) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    result = store.store_prenode(
        label_stem="area law stage",
        description="d",
        content="c",
        target=target["id"],
        revision=0,
        actor="human",
    )
    handle = result.draft.draft_handle
    make_curatable(store, handle)
    _stable(store, "HORIZON_AREA", draft_handle=handle)
    product_uid = _row(
        store, "SELECT uid FROM nodes WHERE label = ?", ("HORIZON_AREA",)
    )["uid"]

    snapshot = store.get_graph_hierarchy_snapshot()
    stage = next(row for row in snapshot["stages"] if row["draft_handle"] == handle)
    assert stage["uid"].startswith("stage-")
    assert stage["target_id"] == target["id"]
    assert stage["revision"] == 0
    product = next(
        row for row in snapshot["products"] if row["draft_handle"] == handle
    )
    assert product["resolved_node_uid"] == product_uid

    # The Stage keeps its stored loop once the prenode row is gone.
    store.delete_node(label="HORIZON_AREA", actor="human")
    store.mark_draft_resolved(
        draft_handle=handle, resolution_state="abandoned", note="gone", actor="human"
    )
    store.delete_node(label=handle, actor="human")
    snapshot = store.get_graph_hierarchy_snapshot()
    stage = next(row for row in snapshot["stages"] if row["draft_handle"] == handle)
    assert stage["target_id"] == target["id"]
    assert stage["revision"] == 0


# A product recorded on a Stage that has already resolved. The Stage is built the
# way an agent's curation builds it: the prenode approved, its target completed,
# the products the Curator's and the resolution its own. Every write below is an
# agent's with no override unless a test says otherwise.

NODE_FIELDS = {
    "description": "a product",
    "content": r"\alpha",
    "variables_introduced": [],
    "variables_used": [],
    "assumptions": [],
}


def _resolved_stage(
    store,
    make_curatable,
    *,
    products: tuple[str, ...] = ("AAA", "BBB"),
    report: bool = True,
    stem: str = "area law stage",
    goal: str = "Horizon thermodynamics",
) -> tuple[str, str, str | None]:
    """A resolved Stage of ``products``; its prenode carries a producing report
    when ``report`` is set. Returns the handle, the target id and the report id."""
    target = _target(store, label=goal)
    report_id = None
    if report:
        report_id = store.upsert_communication(
            kind="report", role_set="calculator", target_id=target["id"],
            revision=target["revision"], round=0, payload={"summary": "the area law"},
        )["id"]
    handle = store.store_prenode(
        label_stem=stem, description="d", content="the narrative",
        target=target["id"], revision=target["revision"], role_set="calculator",
        provenance_report_id=report_id, actor="agent",
    ).draft.draft_handle
    make_curatable(store, handle)
    for label in products:
        store.store_node(label=label, draft_handle=handle, actor="agent", **NODE_FIELDS)
    store.mark_draft_resolved(draft_handle=handle, resolution_state="resolved")
    return handle, target["id"], report_id


def _links(store, handle: str) -> list[tuple[str, int, str, bool, int]]:
    """``(label snapshot, place, uid, node present, content_dirty)`` per link, in order."""
    with store._connect() as conn:
        rows = conn.execute(
            "SELECT resolved_label_snapshot, sort_order, resolved_node_uid, "
            "resolved_node_id, content_dirty FROM draft_resolution_targets "
            "WHERE draft_handle = ? ORDER BY sort_order",
            (handle,),
        ).fetchall()
    return [
        (row[0], int(row[1]), str(row[2]), row[3] is not None, int(row[4]))
        for row in rows
    ]


def _link_hash(store, handle: str, label: str) -> tuple[str, str]:
    """The link's recorded hash beside the product's hash as it stands now."""
    with store._connect() as conn:
        node_id = store._resolve_node_id(conn, label, allow_drafts=False)
        recorded = conn.execute(
            "SELECT resolved_hash FROM draft_resolution_targets "
            "WHERE draft_handle = ? AND resolved_node_id = ?",
            (handle, node_id),
        ).fetchone()[0]
        return recorded, node_unchained_hash(conn, node_id)


def _change_rows(store, operation: str) -> list[tuple]:
    with store._connect() as conn:
        rows = conn.execute(
            "SELECT node_label_snapshot, field, old_value, new_value, actor "
            "FROM change_log WHERE operation = ? ORDER BY id",
            (operation,),
        ).fetchall()
    return [tuple(row) for row in rows]


def _origin_report(store, label: str) -> str | None:
    return _row(store, "SELECT origin_report_id FROM nodes WHERE label = ?", (label,))[0]


def _drift(store, handle: str) -> list[tuple[str, str]]:
    entry = store.stage_staleness()[handle]
    assert entry["stale"] is bool(entry["stale_products"])
    return [(product["label_snapshot"], product["reason"]) for product in entry["stale_products"]]


@pytest.mark.parametrize("actor", ["agent", "human"])
def test_a_new_node_joins_a_resolved_stage_marked_with_its_row_and_origin_report(
    project_root: Path, make_curatable, actor: str
) -> None:
    """The replacement a repair mints under the replaced node's handle: it lands
    at the end of the Stage's list with its link marked, so the Stage reads out
    of date and names it; one `join_stage` row records who wrote it, and the
    Stage's origin report is carried onto it as onto the Stage's other products.
    The handle is written with its prefix whichever spelling the write used."""
    store = ensure_project(project_root)
    handle, _, report_id = _resolved_stage(store, make_curatable)
    carries_before = _change_rows(store, "carry_origin_report")
    spelling = handle if actor == "agent" else handle.removeprefix("draft:")

    result = store.store_node(label="NEW", draft_handle=spelling, actor=actor, **NODE_FIELDS)

    assert result.operation == "create"
    assert _links(store, handle) == [
        ("AAA", 0, _uid(store, "AAA"), True, 0),
        ("BBB", 1, _uid(store, "BBB"), True, 0),
        ("NEW", 2, _uid(store, "NEW"), True, 1),
    ]
    recorded, current = _link_hash(store, handle, "NEW")
    assert recorded == current
    assert _drift(store, handle) == [("NEW", "moved")]
    assert _change_rows(store, "join_stage") == [
        ("NEW", "draft_handle", None, handle, actor)
    ]
    assert _origin_report(store, "NEW") == report_id
    assert _change_rows(store, "carry_origin_report") == carries_before + [
        ("NEW", "origin_report_id", None, report_id, "system")
    ]


def test_a_second_write_naming_the_handle_records_nothing(
    project_root: Path, make_curatable
) -> None:
    """A product the Stage lists is not recorded again: a later write naming the
    handle leaves its marker as it found it, set before the narrative was edited
    and clear after, and writes no second row."""
    store = ensure_project(project_root)
    handle, _, _ = _resolved_stage(store, make_curatable)
    store.store_node(label="NEW", draft_handle=handle, actor="agent", **NODE_FIELDS)

    again = store.store_node(label="NEW", draft_handle=handle, may_update=True, actor="agent")
    assert again.operation == "noop"
    assert _links(store, handle)[-1] == ("NEW", 2, _uid(store, "NEW"), True, 1)

    store.update_prenode_text(
        draft_handle=handle, field="content", value="the narrative, and the new node"
    )
    assert _drift(store, handle) == []
    store.store_node(label="NEW", draft_handle=handle, may_update=True, actor="agent")

    assert _links(store, handle)[-1] == ("NEW", 2, _uid(store, "NEW"), True, 0)
    assert _drift(store, handle) == []
    assert len(_change_rows(store, "join_stage")) == 1


@pytest.mark.parametrize("actor", ["agent", "human"])
def test_an_existing_node_given_a_resolved_handle_joins_the_stage(
    project_root: Path, make_curatable, actor: str
) -> None:
    """The update arm: an existing node written with the resolved handle joins,
    marked, with its row; a content change in the same write is the hash the
    link records."""
    store = ensure_project(project_root)
    handle, target_id, report_id = _resolved_stage(store, make_curatable)
    _stable(store, "EXISTING", target=target_id)
    hash_before = _link_hash_of_node(store, "EXISTING")

    result = store.store_node(
        label="EXISTING", draft_handle=handle, may_update=True, actor=actor,
        content=r"\beta",
    )

    assert result.operation == "update"
    assert _links(store, handle)[-1] == ("EXISTING", 2, _uid(store, "EXISTING"), True, 1)
    recorded, current = _link_hash(store, handle, "EXISTING")
    assert recorded == current != hash_before
    assert _drift(store, handle) == [("EXISTING", "moved")]
    assert _change_rows(store, "join_stage") == [
        ("EXISTING", "draft_handle", None, handle, actor)
    ]
    assert _origin_report(store, "EXISTING") == report_id


def test_a_listed_product_edited_under_the_resolved_handle_is_marked_with_no_row(
    project_root: Path, make_curatable
) -> None:
    """A content change to a product the Stage lists, written under the
    resolved handle: the edit marks the link as any content edit does, the
    link's hash is the product's after the write, and the product is not
    recorded again."""
    store = ensure_project(project_root)
    handle, _, _ = _resolved_stage(store, make_curatable)
    hash_before = _link_hash_of_node(store, "AAA")

    result = store.store_node(
        label="AAA", draft_handle=handle, may_update=True, actor="agent",
        content=r"\beta",
    )

    assert result.operation == "update"
    assert _links(store, handle) == [
        ("AAA", 0, _uid(store, "AAA"), True, 1),
        ("BBB", 1, _uid(store, "BBB"), True, 0),
    ]
    recorded, current = _link_hash(store, handle, "AAA")
    assert recorded == current != hash_before
    assert _drift(store, handle) == [("AAA", "moved")]
    assert _change_rows(store, "join_stage") == []


def test_a_locked_node_given_a_resolved_handle_is_refused_and_nothing_recorded(
    project_root: Path, make_curatable
) -> None:
    """The update arm checks the node is editable before it records anything,
    so a locked node named with a resolved handle is refused even by a write
    that changes nothing, and the Stage and the change log are as they were."""
    store = ensure_project(project_root)
    handle, target_id, _ = _resolved_stage(store, make_curatable)
    _stable(store, "LOCKED", target=target_id)
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="LOCKED")
    store.lock_node(label="LOCKED")
    before = _links(store, handle)
    carries_before = _change_rows(store, "carry_origin_report")

    with pytest.raises(ConflictError) as excinfo:
        store.store_node(
            label="LOCKED", draft_handle=handle, may_update=True, actor="agent"
        )

    assert str(excinfo.value) == "Locked nodes are immutable."
    assert _links(store, handle) == before
    assert _drift(store, handle) == []
    assert _change_rows(store, "join_stage") == []
    assert _change_rows(store, "carry_origin_report") == carries_before
    assert _origin_report(store, "LOCKED") is None


def _link_hash_of_node(store, label: str) -> str:
    with store._connect() as conn:
        return node_unchained_hash(
            conn, store._resolve_node_id(conn, label, allow_drafts=False)
        )


def test_a_label_a_live_product_is_recorded_under_is_refused_on_a_resolved_stage(
    project_root: Path, make_curatable
) -> None:
    store = ensure_project(project_root)
    handle, _, _ = _resolved_stage(store, make_curatable)
    store.update_labels_locked(False)
    store.rename_node(label="AAA", new_label="AAA_V2", actor="human")
    before = _links(store, handle)

    with pytest.raises(ConflictError) as excinfo:
        store.store_node(label="AAA", draft_handle=handle, actor="agent", **NODE_FIELDS)

    assert str(excinfo.value) == (
        f"Draft {handle} already records another product under the label AAA. "
        "Recording this node under it would take that product off the Stage; "
        "rename this node first."
    )
    with pytest.raises(NotFoundError):
        store.get_node("AAA")
    assert _links(store, handle) == before
    assert _change_rows(store, "join_stage") == []


def test_a_new_node_takes_a_deleted_products_row_on_a_resolved_stage(
    project_root: Path, make_curatable
) -> None:
    """The replacement minted under a deleted product's label takes that row and
    its place, with its own identity, and the join marks the link: after the
    narrative was edited to answer the deletion, the row it takes over reads
    clean and the Stage current, and the replacement leaves the Stage out of
    date again, naming it."""
    store = ensure_project(project_root)
    handle, _, _ = _resolved_stage(store, make_curatable)
    deleted_uid = _uid(store, "AAA")
    store.delete_node(label="AAA", actor="human")
    assert _drift(store, handle) == [("AAA", "vanished")]
    store.update_prenode_text(
        draft_handle=handle, field="content", value="the narrative, without AAA"
    )
    assert _links(store, handle)[0] == ("AAA", 0, deleted_uid, False, 0)
    assert _drift(store, handle) == []

    store.store_node(label="AAA", draft_handle=handle, actor="agent", **NODE_FIELDS)

    assert _uid(store, "AAA") != deleted_uid
    assert _links(store, handle) == [
        ("AAA", 0, _uid(store, "AAA"), True, 1),
        ("BBB", 1, _uid(store, "BBB"), True, 0),
    ]
    recorded, current = _link_hash(store, handle, "AAA")
    assert recorded == current
    assert _drift(store, handle) == [("AAA", "moved")]
    assert _change_rows(store, "join_stage") == [
        ("AAA", "draft_handle", None, handle, "agent")
    ]


@pytest.mark.parametrize("holder", ["free", "live", "deleted"])
def test_a_listed_product_renamed_and_written_under_its_new_label_records_nothing(
    project_root: Path, make_curatable, holder: str
) -> None:
    """A product the resolved Stage lists keeps its row whatever label the write
    names: the label rules are not applied to it, so neither a live product's
    row nor a deleted product's row under the new label changes."""
    store = ensure_project(project_root)
    handle, _, _ = _resolved_stage(store, make_curatable)
    store.update_labels_locked(False)
    if holder == "live":
        store.rename_node(label="BBB", new_label="CCC", actor="human")
    elif holder == "deleted":
        store.delete_node(label="BBB", actor="human")
    new_label = "ZZZ" if holder == "free" else "BBB"
    store.rename_node(label="AAA", new_label=new_label, actor="human")
    before = _links(store, handle)

    result = store.store_node(
        label=new_label, draft_handle=handle, may_update=True, actor="agent"
    )

    assert result.operation == "noop"
    assert _links(store, handle) == before
    assert _change_rows(store, "join_stage") == []


def test_a_listed_row_that_lost_its_node_id_gets_it_back_and_nothing_else(
    project_root: Path, make_curatable
) -> None:
    store = ensure_project(project_root)
    handle, _, _ = _resolved_stage(store, make_curatable)
    with store._write_transaction() as conn:
        conn.execute(
            "UPDATE draft_resolution_targets SET resolved_node_id = NULL "
            "WHERE draft_handle = ? AND resolved_label_snapshot = 'AAA'",
            (handle,),
        )
    assert _links(store, handle)[0] == ("AAA", 0, _uid(store, "AAA"), False, 0)

    store.store_node(label="AAA", draft_handle=handle, may_update=True, actor="agent")

    assert _links(store, handle) == [
        ("AAA", 0, _uid(store, "AAA"), True, 0),
        ("BBB", 1, _uid(store, "BBB"), True, 0),
    ]
    assert _change_rows(store, "join_stage") == []


def test_a_batch_item_joins_a_resolved_stage_and_a_failing_item_leaves_no_row(
    project_root: Path, make_curatable
) -> None:
    store = ensure_project(project_root)
    handle, _, _ = _resolved_stage(store, make_curatable)
    store.update_labels_locked(False)
    store.rename_node(label="AAA", new_label="AAA_V2", actor="human")

    result = store.store_nodes_batch(
        [
            {"label": "NEW", "draft_handle": handle, **NODE_FIELDS},
            {"label": "AAA", "draft_handle": handle, **NODE_FIELDS},
        ],
        actor="human",
    )

    assert [node.label for node in result.nodes] == ["NEW"]
    assert [item.label for item in result.failed] == ["AAA"]
    assert result.failed[0].reason == (
        f"Draft {handle} already records another product under the label AAA. "
        "Recording this node under it would take that product off the Stage; "
        "rename this node first."
    )
    with pytest.raises(NotFoundError):
        store.get_node("AAA")
    assert _links(store, handle) == [
        ("AAA", 0, _uid(store, "AAA_V2"), True, 0),
        ("BBB", 1, _uid(store, "BBB"), True, 0),
        ("NEW", 2, _uid(store, "NEW"), True, 1),
    ]
    assert _change_rows(store, "join_stage") == [
        ("NEW", "draft_handle", None, handle, "human")
    ]


@pytest.mark.parametrize("case", ["no_report", "prenode_gone", "has_one"])
def test_a_join_carries_no_origin_report_where_there_is_none_to_carry(
    project_root: Path, make_curatable, case: str
) -> None:
    """Nothing is carried where the Stage's prenode has no report, where the
    prenode is gone, or where the product already has an origin report; the
    join itself is recorded in each."""
    store = ensure_project(project_root)
    handle, _, _ = _resolved_stage(store, make_curatable, report=case != "no_report")
    expected = None
    if case == "prenode_gone":
        store.delete_node(label=handle, actor="human")
        assert store.get_prenode(handle).origin_label is None
    if case == "has_one":
        _, _, expected = _resolved_stage(
            store, make_curatable, products=("NEW",), stem="second stage",
            goal="Second goal",
        )
        assert _origin_report(store, "NEW") == expected
    carries_before = _change_rows(store, "carry_origin_report")

    if case == "has_one":
        store.store_node(label="NEW", draft_handle=handle, may_update=True, actor="agent")
    else:
        store.store_node(label="NEW", draft_handle=handle, actor="agent", **NODE_FIELDS)

    assert _origin_report(store, "NEW") == expected
    assert _change_rows(store, "carry_origin_report") == carries_before
    assert _change_rows(store, "join_stage") == [
        ("NEW", "draft_handle", None, handle, "agent")
    ]
    assert _links(store, handle)[-1] == ("NEW", 2, _uid(store, "NEW"), True, 1)
