"""The `changes` revision channel drives the pulse's refetch (#85)."""

from __future__ import annotations

from pathlib import Path

from openphysics.store import ensure_project


def _node(store, label: str) -> None:
    store.store_node(label=label, description="d", content=r"$x$",
                     variables_introduced=["x"], variables_used=[], assumptions=[],
                     actor="agent")


def test_change_log_write_bumps_changes_revision(project_root: Path) -> None:
    store = ensure_project(project_root)
    before = store.get_revision("changes")
    _node(store, "A")
    assert store.get_revision("changes") > before


def test_attribution_apply_bumps_changes_revision_and_sharpens(project_root: Path) -> None:
    store = ensure_project(project_root)
    _node(store, "A")
    create = next(e for e in store.get_change_log() if e.operation == "create")
    assert create.attribution_status == "unattributed"

    before = store.get_revision("changes")
    applied = store.apply_change_attributions(
        [{"change_id": create.change_id, "status": "ambiguous", "explanation": "uncertain"}]
    )
    assert applied == 1
    # The in-place refinement bumped the channel...
    assert store.get_revision("changes") > before
    # ...and sharpened the row in place (same change_id, unchanged created_at).
    refreshed = next(e for e in store.get_change_log() if e.change_id == create.change_id)
    assert refreshed.attribution_status == "ambiguous"
    assert refreshed.created_at == create.created_at


def test_attribution_noop_does_not_bump(project_root: Path) -> None:
    store = ensure_project(project_root)
    _node(store, "A")
    before = store.get_revision("changes")
    # No attributions to apply and no system rows to inherit → no spurious refetch.
    assert store.apply_change_attributions([]) == 0
    assert store.get_revision("changes") == before
