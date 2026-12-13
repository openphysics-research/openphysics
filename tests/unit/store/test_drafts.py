"""Unit tests for the ``store_prenode`` ``provenance_report_id`` FK pass-through.

The column + ``_insert_node_row``'s FK validation are in place. Later work
wires the kwarg through ``store_prenode`` so writers (typically the
calculator) can record which ``report.write`` row emitted a prenode.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import NotFoundError, ValidationError
from openphysics.store import ensure_project


def test_store_prenode_persists_provenance_report_id_when_kind_is_report(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    target = store.target_create(label="Compute kernel I")
    report = store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target["id"],
        round=0,
        payload={"summary": "ok"},
    )

    result = store.store_prenode(
        label_stem="kernel_residue",
        description="Residue at s=0",
        content="\\operatorname{Res}_{s=0} f(s)",
        provenance_report_id=report["id"],
    )

    assert result.node is not None
    assert result.node.provenance_report_id == report["id"]


def test_store_prenode_rejects_provenance_report_id_pointing_at_brief(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    target = store.target_create(label="Audit assumption set")
    brief = store.upsert_communication(
        kind="brief",
        role_set="calculator",
        target_id=target["id"],
        round=0,
        payload={"success_criteria": ["x"], "failure_modes": ["DO NOT cut corners"]},
    )

    with pytest.raises(ValidationError, match="kind='report'"):
        store.store_prenode(
            label_stem="some_prenode",
            description="d",
            content="c",
            provenance_report_id=brief["id"],
        )


def test_store_prenode_rejects_unknown_provenance_report_id(project_root: Path) -> None:
    store = ensure_project(project_root)
    with pytest.raises(NotFoundError, match="provenance_report_id"):
        store.store_prenode(
            label_stem="some_prenode",
            description="d",
            content="c",
            provenance_report_id="report-does-not-exist",
        )


def test_store_prenode_without_provenance_report_id_persists_null(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    result = store.store_prenode(
        label_stem="other_prenode",
        description="d",
        content="c",
    )
    assert result.node is not None
    assert result.node.provenance_report_id is None


def _resolution_target_order(store, draft_handle: str) -> list[tuple[str, int]]:
    """`(resolved_label_snapshot, sort_order)` for a draft, in stored order."""
    with store._connect() as conn:
        rows = conn.execute(
            "SELECT resolved_label_snapshot, sort_order "
            "FROM draft_resolution_targets WHERE draft_handle = ? ORDER BY rowid",
            (draft_handle,),
        ).fetchall()
    return [(row["resolved_label_snapshot"], row["sort_order"]) for row in rows]


def test_resolution_target_sort_order_is_strictly_increasing_across_reruns(
    project_root: Path, make_curatable
) -> None:
    """`sort_order` is minted as MAX+1, not a row count.

    A re-run of an already-recorded product takes the `DO UPDATE` arm and keeps
    its position; the next *new* product still lands strictly after every
    recorded one, so no two products of one draft can share a `sort_order`.
    """
    store = ensure_project(project_root)
    handle = store.store_prenode(
        label_stem="kernel", description="d", content="c"
    ).draft.draft_handle
    node_kwargs = dict(variables_introduced=[], variables_used=[], assumptions=[])
    make_curatable(store, handle)

    store.store_node(label="A", description="a", content="a", draft_handle=handle, **node_kwargs)
    store.store_node(label="B", description="b", content="b", draft_handle=handle, **node_kwargs)
    # Re-run of an existing product: no new row, and A keeps sort_order 0.
    store.store_node(label="A", description="a2", content="a2", draft_handle=handle, **node_kwargs, may_update=True)
    store.store_node(label="C", description="c", content="c", draft_handle=handle, **node_kwargs)

    assert _resolution_target_order(store, handle) == [("A", 0), ("B", 1), ("C", 2)]


def test_resolution_target_sort_order_never_reuses_a_taken_position(
    project_root: Path, make_curatable
) -> None:
    """A hole in the recorded ordering does not make the next insert collide.

    A row count would return 2 against `{0, 5}` and hand the new product the
    already-taken position 2 whenever the set is non-contiguous; MAX+1 cannot.
    """
    store = ensure_project(project_root)
    handle = store.store_prenode(
        label_stem="kernel", description="d", content="c"
    ).draft.draft_handle
    node_kwargs = dict(variables_introduced=[], variables_used=[], assumptions=[])
    make_curatable(store, handle)

    store.store_node(label="A", description="a", content="a", draft_handle=handle, **node_kwargs)
    store.store_node(label="B", description="b", content="b", draft_handle=handle, **node_kwargs)
    with store._write_transaction() as conn:
        conn.execute(
            "UPDATE draft_resolution_targets SET sort_order = 5 "
            "WHERE draft_handle = ? AND resolved_label_snapshot = 'B'",
            (handle,),
        )

    store.store_node(label="C", description="c", content="c", draft_handle=handle, **node_kwargs)

    orders = [order for _label, order in _resolution_target_order(store, handle)]
    assert len(orders) == len(set(orders))
    assert max(orders) == 6


def test_promoting_a_draft_into_an_existing_node_needs_may_update(
    project_root: Path, make_curatable
) -> None:
    """Promotion into a label that already stands is an update like any other.
    The refusal lands before the draft-handle work — no resolution target is
    recorded — so a mis-aimed promotion leaves both the node and the draft
    exactly as they were."""
    store = ensure_project(project_root)
    handle = store.store_prenode(
        label_stem="kernel", description="d", content="c"
    ).draft.draft_handle
    node_kwargs = dict(variables_introduced=[], variables_used=[], assumptions=[])
    make_curatable(store, handle)
    store.store_node(label="STANDING", description="s", content="s", **node_kwargs)

    with pytest.raises(ValidationError) as excinfo:
        store.store_node(
            label="STANDING",
            description="curated",
            content="curated",
            draft_handle=handle,
            **node_kwargs,
        )

    assert str(excinfo.value) == (
        "Label STANDING already exists — pass may_update: true to modify it."
    )
    assert _resolution_target_order(store, handle) == []
    assert store.get_node("STANDING").node.description == "s"

    store.store_node(
        label="STANDING",
        description="curated",
        content="curated",
        draft_handle=handle,
        may_update=True,
        **node_kwargs,
    )

    assert _resolution_target_order(store, handle) == [("STANDING", 0)]
    assert store.get_node("STANDING").node.description == "curated"
