"""A target left holding only abandoned husks deletes, and takes them with it.

Per `data-model.md` §Targets: deleting a target refuses while the target holds
live work — a stable node, or an open prenode — and otherwise removes the husk
`nodes` rows, the `draft_handles` rows stored under the target, and the
`draft_resolution_targets` rows beneath them, logging each removal. The route's
dry run answers the same refusals and reports the same inventory without writing
(`daemon-api-contract.md` §Targets).

The subject is the loop's own rows, so these tests take the
`explicit_node_target` marker and name their own targets rather than emitting
onto the harness default.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openphysics.errors import ConflictError, NotFoundError, ValidationError
from openphysics.store import ensure_project

pytestmark = pytest.mark.explicit_node_target


def _target(store, label: str = "Horizon thermodynamics") -> dict:
    return store.target_create(label=label, deliverables=["a deliverable"], actor="human")


def _prenode(store, stem: str, target_id: str, dependencies: list[str] | None = None) -> str:
    """Emit a prenode under ``target_id``; returns its draft handle."""
    result = store.store_prenode(
        label_stem=stem,
        description=f"{stem} description",
        content=r"\alpha",
        target=target_id,
        dependencies=dependencies or [],
        actor="human",
    )
    return result.draft.draft_handle


def _abandon(store, handle: str) -> None:
    store.mark_draft_resolved(
        draft_handle=handle,
        resolution_state="abandoned",
        note="a dead end",
        actor="human",
    )


def _curate(store, handle: str, label: str, make_curatable) -> None:
    """Promote ``handle`` into the stable node ``label`` and resolve it."""
    make_curatable(store, handle)
    store.store_node(
        label=label,
        description=f"{label} description",
        content=r"\beta",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        draft_handle=handle,
        actor="human",
    )
    store.mark_draft_resolved(
        draft_handle=handle, resolution_state="resolved", actor="human"
    )


def _counts(store) -> tuple[int, int, int]:
    with store._connect() as conn:
        return (
            conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM draft_handles").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM draft_resolution_targets").fetchone()[0],
        )


def _log(store) -> list[tuple[str, str | None, str | None, str | None]]:
    """`(operation, field, label snapshot, old_value)` newest-first."""
    return [
        (entry.operation, entry.field, entry.target_label_snapshot, entry.old_value)
        for entry in store.get_change_log(limit=60)
    ]


def test_a_target_holding_only_abandoned_husks_deletes_with_them(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    first = _prenode(store, "area law sketch", target["id"])
    second = _prenode(store, "entropy sketch", target["id"])
    _abandon(store, first)
    _abandon(store, second)

    result = store.target_delete(target["id"], actor="human")

    assert result["deleted"] is True
    assert [husk["label"] for husk in result["removes"]["husks"]] == [first, second]
    assert [stage["draft_handle"] for stage in result["removes"]["stages"]] == [
        first,
        second,
    ]
    with pytest.raises(NotFoundError):
        store.target_get(target["id"])
    assert _counts(store) == (0, 0, 0)

    log = _log(store)
    assert ("delete", None, first, None) in log
    assert ("delete", None, second, None) in log
    assert ("delete_stage", "draft_handles", first, "abandoned") in log
    assert ("delete_stage", "draft_handles", second, "abandoned") in log
    # The target's own row still carries its label and the state it was in.
    assert ("delete", None, "Horizon thermodynamics", "draft") in log


def test_the_resolution_rows_go_with_their_stage_and_name_their_products(
    project_root: Path, make_curatable
) -> None:
    """A Stage whose products have since been deleted is a husk's Stage like any
    other. Its resolution rows are the only remaining record of what it resolved
    into, so the removal row names them."""
    store = ensure_project(project_root)
    target = _target(store)
    handle = _prenode(store, "area law sketch", target["id"])
    _curate(store, handle, "HORIZON_AREA", make_curatable)
    with store._connect() as conn:
        product_uid = conn.execute(
            "SELECT uid FROM nodes WHERE label = ?", ("HORIZON_AREA",)
        ).fetchone()["uid"]
    store.delete_node(label="HORIZON_AREA", actor="human")

    result = store.target_delete(target["id"], actor="human")

    stage = result["removes"]["stages"][0]
    assert stage["resolution_state"] == "resolved"
    assert stage["products"] == [{"uid": product_uid, "label": "HORIZON_AREA"}]
    assert _counts(store) == (0, 0, 0)

    companion = next(
        entry
        for entry in store.get_change_log(limit=60)
        if entry.operation == "delete_stage"
        and entry.field == "draft_resolution_targets"
    )
    assert companion.target_label_snapshot == handle
    assert json.loads(companion.old_value) == [
        {"label": "HORIZON_AREA", "uid": product_uid}
    ]
    assert companion.new_value is None


def test_a_stage_whose_prenode_row_is_already_gone_is_still_removed(
    project_root: Path,
) -> None:
    """`draft_handles.origin_node_id` is ON DELETE SET NULL, so deleting a prenode
    leaves its Stage behind (abandoned) with no husk row. The Stage's own stored
    target is what the delete reads, so it goes too."""
    store = ensure_project(project_root)
    target = _target(store)
    handle = _prenode(store, "area law sketch", target["id"])
    store.delete_node(label=handle, actor="human")

    result = store.target_delete(target["id"], actor="human")

    assert result["removes"]["husks"] == []
    assert [stage["draft_handle"] for stage in result["removes"]["stages"]] == [handle]
    assert _counts(store) == (0, 0, 0)
    assert ("delete_stage", "draft_handles", handle, "abandoned") in _log(store)


def test_an_open_prenode_still_refuses_the_delete(project_root: Path) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    handle = _prenode(store, "area law sketch", target["id"])

    with pytest.raises(ConflictError) as excinfo:
        store.target_delete(target["id"], actor="human")

    assert handle in str(excinfo.value)
    assert store.target_get(target["id"])["id"] == target["id"]
    assert _counts(store) == (1, 1, 0)


def test_a_stable_node_still_refuses_the_delete(
    project_root: Path, make_curatable
) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    handle = _prenode(store, "area law sketch", target["id"])
    _curate(store, handle, "HORIZON_AREA", make_curatable)

    with pytest.raises(ConflictError) as excinfo:
        store.target_delete(target["id"], actor="human")

    assert "HORIZON_AREA" in str(excinfo.value)
    assert store.target_get(target["id"])["id"] == target["id"]
    # The husk, its Stage, the resolution row and the stable node all stand.
    assert _counts(store) == (2, 1, 1)


def test_the_dry_run_lists_exactly_what_the_delete_removes(
    project_root: Path, make_curatable
) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    resolved = _prenode(store, "area law sketch", target["id"])
    _curate(store, resolved, "HORIZON_AREA", make_curatable)
    store.delete_node(label="HORIZON_AREA", actor="human")
    abandoned = _prenode(store, "entropy sketch", target["id"])
    _abandon(store, abandoned)

    before = _counts(store)
    log_before = len(store.get_change_log(limit=200))
    preview = store.target_delete(target["id"], dry_run=True, actor="human")

    assert preview["deleted"] is False
    assert preview["dry_run"] is True
    # The preview writes nothing: no rows removed, no audit row appended.
    assert _counts(store) == before
    assert len(store.get_change_log(limit=200)) == log_before

    result = store.target_delete(target["id"], actor="human")
    assert result["removes"] == preview["removes"]
    assert result["dry_run"] is False
    assert _counts(store) == (0, 0, 0)


def test_the_dry_run_answers_the_delete_s_refusals(project_root: Path) -> None:
    """A preview that refuses is the refusal the delete would give, so the
    dashboard can surface it instead of asking the user to confirm a delete that
    cannot happen."""
    store = ensure_project(project_root)
    target = _target(store)
    _prenode(store, "area law sketch", target["id"])

    with pytest.raises(ConflictError) as preview_refusal:
        store.target_delete(target["id"], dry_run=True, actor="human")
    with pytest.raises(ConflictError) as delete_refusal:
        store.target_delete(target["id"], actor="human")

    assert str(preview_refusal.value) == str(delete_refusal.value)


def test_the_dry_run_refuses_an_unknown_target(project_root: Path) -> None:
    store = ensure_project(project_root)
    with pytest.raises(NotFoundError):
        store.target_delete("target-0000000000000000", dry_run=True)


def test_dry_run_must_be_a_boolean(project_root: Path) -> None:
    """The flag decides whether anything is written, so a truthy string is not a
    yes."""
    store = ensure_project(project_root)
    target = _target(store)
    with pytest.raises(ValidationError):
        store.target_delete(target["id"], dry_run="false")  # type: ignore[arg-type]
    assert store.target_get(target["id"])["id"] == target["id"]


def test_a_dependency_between_two_of_the_targets_husks_does_not_block(
    project_root: Path,
) -> None:
    """`dependencies.depends_on_node_id` is ON DELETE RESTRICT, so an edge
    between two husks of the same target would make the removal order decide
    whether the delete succeeds. Every edge into a removed husk goes first."""
    store = ensure_project(project_root)
    target = _target(store)
    base = _prenode(store, "base sketch", target["id"])
    built = _prenode(store, "built on it", target["id"], dependencies=[base])
    _abandon(store, base)
    _abandon(store, built)

    assert store.target_delete(target["id"], actor="human")["deleted"] is True
    assert _counts(store) == (0, 0, 0)
    with store._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM dependencies").fetchone()[0] == 0


def test_an_outside_husk_that_declares_one_loses_the_edge_and_the_row_says_so(
    project_root: Path,
) -> None:
    """Another target's husk declaring one of these is closed bookkeeping, not
    work the delete would break: the edge is rewritten and the dependent's row
    records what it lost."""
    store = ensure_project(project_root)
    holder = _target(store, "Horizon thermodynamics")
    consumer_target = _target(store, "Entropy bounds")
    base = _prenode(store, "base sketch", holder["id"])
    consumer = _prenode(store, "consumer sketch", consumer_target["id"], dependencies=[base])
    _abandon(store, base)
    _abandon(store, consumer)

    assert store.target_delete(holder["id"], actor="human")["deleted"] is True

    assert ("update", "dependencies", consumer, base) in _log(store)
    assert store.get_prenode(consumer).dependencies == []
    # One delete → one cascade, as on a node delete: the row carries the mark
    # the pulse folds on, anchored on the deleted target, and the
    # `upstream deleted:` marker that classifies the folded entry.
    rewrite = next(
        entry
        for entry in store.get_change_log(limit=60)
        if entry.operation == "update" and entry.field == "dependencies"
    )
    assert rewrite.cascade_id is not None
    assert rewrite.cascade_anchor_label == "Horizon thermodynamics"
    assert rewrite.reason == f"upstream deleted: {base}"


def test_open_work_declaring_one_of_the_husks_refuses_the_delete(
    project_root: Path,
) -> None:
    """The other side of the same edge: a prenode whose own draft is still open
    is live declared work, and the delete does not quietly rewrite it."""
    store = ensure_project(project_root)
    holder = _target(store, "Horizon thermodynamics")
    live_target = _target(store, "Entropy bounds")
    base = _prenode(store, "base sketch", holder["id"])
    live = _prenode(store, "live sketch", live_target["id"], dependencies=[base])
    _abandon(store, base)

    with pytest.raises(ConflictError) as excinfo:
        store.target_delete(holder["id"], actor="human")

    message = str(excinfo.value)
    assert live in message and base in message
    assert store.target_get(holder["id"])["id"] == holder["id"]
