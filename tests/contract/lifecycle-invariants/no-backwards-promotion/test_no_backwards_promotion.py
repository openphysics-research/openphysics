"""No backwards lifecycle promotions (contract).

The lifecycle ladder is ``prenode → provisional → verified → locked``.
Forward steps require explicit operations (``store_node`` +
``mark_draft_resolved`` to resolve a prenode into stable nodes, a passing
``judge_node`` verdict + dep-closure cascade, ``lock_node``); backwards
steps happen only as a system consequence of upstream invalidation
(``verified → provisional`` when an upstream dependency is edited).
This contract test pins those rules at the store boundary so future
refactors cannot silently introduce a demotion path.
"""
from __future__ import annotations

import pytest
from pathlib import Path

from openphysics.errors import ConflictError, NotFoundError, ValidationError
from openphysics.store import ensure_project


def _seed_chain(store) -> tuple[str, str]:
    """upstream → downstream, both promoted to verified."""
    store.store_node(
        label="up.stream",
        description="u",
        content="u",
        variables_introduced=["u"],
        variables_used=[],
        assumptions=[],
    )
    store.store_node(
        label="down.stream",
        description="d",
        content="d",
        variables_introduced=["d"],
        variables_used=[],
        assumptions=[],
        dependencies=["up.stream"],
    )
    # Promote both to verified: upstream first (no deps → trivial), then
    # downstream (dep-closure satisfied once upstream is verified).
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="UP_STREAM")
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="DOWN_STREAM")
    return "UP_STREAM", "DOWN_STREAM"


def test_draft_resolution_requires_stable_targets_and_is_terminal(
    project_root: Path, make_curatable
) -> None:
    """The canonical prenode→stable path is ``store_node`` + ``mark_draft_resolved``.
    Resolution targets must be stable nodes (a prenode/draft handle cannot stand in
    for its own promotion), and a resolved draft is terminal — no re-resolution."""
    store = ensure_project(project_root)
    store.store_prenode(
        label_stem="kern",
        description="d",
        content="x",
    )
    # No stable resolution target recorded yet → resolution is rejected.
    with pytest.raises((ConflictError, ValidationError, NotFoundError)):
        store.mark_draft_resolved(
            draft_handle="draft:KERN",
            resolution_state="resolved",
        )
    # Create the stable node, recording it eagerly as the draft's resolution
    # target, then finalize the draft. Promotion is gated on Critic approval.
    make_curatable(store, "draft:KERN")
    store.store_node(
        label="KERN",
        description="d",
        content="x",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        draft_handle="draft:KERN",
    )
    store.mark_draft_resolved(
        draft_handle="draft:KERN",
        resolution_state="resolved",
    )
    # Resolution is terminal — the draft cannot be re-resolved.
    with pytest.raises((ConflictError, ValidationError)):
        store.mark_draft_resolved(
            draft_handle="draft:KERN",
            resolution_state="resolved",
        )


def test_judge_node_applies_review_state_to_provisional_only(project_root: Path) -> None:
    """``judge_node`` rejects prenodes, and a passing verdict on an already
    verified node is record-only.

    Prenodes are not addressable as stable labels (their verdicts go through
    ``judge_prenode``); a passing verdict on a verified node appends the
    judgment row as evidence and leaves the lifecycle untouched — no
    re-promotion path opens through the judgment surface.
    """
    store = ensure_project(project_root)
    store.store_prenode(
        label_stem="early",
        description="d",
        content="x",
    )
    # Prenode → reject. judge_node requires a *stable* label; a draft handle
    # is not addressable as a stable node, so the store raises NotFoundError
    # before any state derivation.
    with pytest.raises((ConflictError, ValidationError, NotFoundError)):
        store.judge_node(verdict="NOISSUE", feedback="review pass", label="draft:EARLY")
    # Verified → record-only. Promote a no-deps stable node to verified, then
    # a second passing verdict records with no state change.
    store.store_node(
        label="EARLY",
        description="d",
        content="x",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
    )
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="EARLY")  # no deps → promotes to verified
    result = store.judge_node(verdict="NOISSUE", feedback="still sound", label="EARLY")
    assert result["effects"] == ["recorded"]
    assert result["node"].status == "verified"
    assert result["node"].review_state == "local_verified"


def test_verified_does_not_demote_to_prenode_on_agent_edit(
    project_root: Path,
) -> None:
    """Agent edits to a verified node must not collapse it to prenode.

    Verified nodes are read-only to agents (per `_validate_editable`) unless
    `auto_node_edits` is on, or the node is flagged and `flag_repair_mode` is;
    even when an edit lands as a system invalidation, the demotion target is
    *provisional*, never prenode.
    """
    store = ensure_project(project_root)
    up_label, down_label = _seed_chain(store)
    # Flag and edit upstream to force downstream invalidation.
    store.flag_node(label=up_label, reason="upstream invalidated", actor="human")
    config = store.load_config()
    config.setdefault("workflow", {})["flag_repair_mode"] = True
    config.setdefault("workflow", {})["auto_flag_clearing"] = True
    store.save_config(config)
    store.store_node(
        label=up_label,
        content="u updated",
        may_update=True,
    )
    with store._connect() as conn:
        row = conn.execute(
            "SELECT status FROM nodes WHERE label = ?", (down_label,)
        ).fetchone()
    assert row["status"] == "provisional"  # demoted verified→provisional, never prenode
    assert row["status"] != "prenode"


def test_locked_is_immutable_for_agents(project_root: Path) -> None:
    """Locked nodes refuse every node write regardless of actor or edit permission."""
    store = ensure_project(project_root)
    store.store_node(
        label="LK",
        description="d",
        content="x",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
    )
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="LK")
    # Now verified (no deps means dep-closure trivially satisfied).
    store.lock_node(label="LK", actor="human")
    with pytest.raises((ConflictError, ValidationError)):
        store.store_node(label="LK", content="tampered", may_update=True)
