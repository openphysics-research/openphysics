"""Prenodes sit outside the flag overlay.

The flag overlay is the stable graph's trust bookkeeping. A draft has published
no trust, and a resolved draft's origin prenode is a husk with no trust cone, so
neither carries a flag — `dependency-graph-model.md` §Lifecycle. Pinned here
because the pressure comes from three directions at once: the propagation walk
and the delete cascade reach a prenode through its declared dependencies, and
the human flag primitive accepts a `draft:` handle for the clearing arm.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.store import ensure_project


NODE_FIELDS = {"variables_introduced": [], "variables_used": [], "assumptions": []}


def _is_flagged(store, label: str) -> bool:
    """Read the column, not a record shape: `get_node` on a draft handle answers
    with the handle's own record, which carries no flag state at all."""
    with store._connect() as conn:
        return bool(
            conn.execute(
                "SELECT flagged FROM nodes WHERE label = ?", (label,)
            ).fetchone()["flagged"]
        )


def _resolved_draft(store, *, stem: str = "work", upstream: str = "UP") -> str:
    """One curated Stage whose husk still declares its emission-time upstream."""
    store.store_prenode(
        label_stem=stem, description="draft", content="sketch", dependencies=[upstream]
    )
    handle = f"draft:{stem.upper()}"
    store.store_node(
        label="PROD", description="product", content="y = 2",
        draft_handle=handle, actor="human", override_review=True, **NODE_FIELDS,
    )
    store.mark_draft_resolved(
        draft_handle=handle, resolution_state="resolved", note="curated"
    )
    return handle


def test_flag_propagation_skips_a_prenode_dependent(project_root: Path) -> None:
    """Flagging an upstream node stamps its stable cone and leaves the husk
    alone — and the tip's blast radius counts only what it contaminated."""
    store = ensure_project(project_root)
    store.store_node(
        label="UP", description="upstream", content="x = 1", actor="human", **NODE_FIELDS
    )
    handle = _resolved_draft(store)
    store.store_node(
        label="DOWN", description="downstream", content="z = 3",
        dependencies=["UP"], actor="human", **NODE_FIELDS,
    )

    store.flag_node(label="UP", reason="suspect algebra", actor="human")

    assert _is_flagged(store, handle) is False
    assert store.get_node("DOWN").node.flagged is True
    tips = store.list_flag_tips()
    assert [tip.label for tip in tips] == ["UP"]
    assert tips[0].downstream_affected == 1


def test_a_repair_delete_does_not_flag_the_husk_it_orphans(project_root: Path) -> None:
    """The delete cascade makes each direct dependent a tip in its own right. A
    husk is not one: it loses the edge and takes no flag, so the delete leaves
    no inbox item that names a `draft:` handle."""
    store = ensure_project(project_root)
    store.store_node(
        label="UP", description="upstream", content="x = 1", actor="human", **NODE_FIELDS
    )
    handle = _resolved_draft(store)

    store.delete_node(label="UP", actor="human", repair=True)

    assert _is_flagged(store, handle) is False
    assert store.list_flag_tips() == []


def test_a_repair_delete_neither_flags_nor_claims_to_flag_an_open_prenode(
    project_root: Path,
) -> None:
    """The repair receipt names an open prenode that lost an edge."""
    store = ensure_project(project_root)
    store.store_node(
        label="UP", description="upstream", content="x = 1", actor="human", **NODE_FIELDS
    )
    store.store_prenode(
        label_stem="live", description="draft", content="sketch", dependencies=["UP"]
    )

    result = store.delete_node(label="UP", actor="human", repair=True)

    assert _is_flagged(store, "draft:LIVE") is False
    assert result.affected_dependents == []
    assert result.affected_drafts == ["draft:LIVE"]
    assert store.list_flag_tips() == []


def test_a_repair_delete_still_names_a_stable_dependent_it_flagged(
    project_root: Path,
) -> None:
    """The other half of the same rule: a stable dependent does take the flag and
    must stay in the list, so the prenode exclusion is not over-broad."""
    store = ensure_project(project_root)
    store.store_node(
        label="UP", description="upstream", content="x = 1", actor="human", **NODE_FIELDS
    )
    store.store_node(
        label="DOWN", description="downstream", content="y = 2",
        dependencies=["UP"], actor="human", **NODE_FIELDS,
    )
    store.store_prenode(
        label_stem="live", description="draft", content="sketch", dependencies=["UP"]
    )

    result = store.delete_node(label="UP", actor="human", repair=True)

    assert result.affected_dependents == ["DOWN"]
    assert store.get_node("DOWN").node.flagged is True
    assert _is_flagged(store, "draft:LIVE") is False


def test_a_husk_edge_does_not_block_the_normal_delete(project_root: Path) -> None:
    """The declaration at closure leaves the plain delete available."""
    store = ensure_project(project_root)
    store.store_node(
        label="UP", description="upstream", content="x = 1", actor="human", **NODE_FIELDS
    )
    _resolved_draft(store)

    result = store.delete_node(label="UP", actor="human")

    assert result.affected_dependents == []
    with pytest.raises(Exception):
        store.get_node("UP")


def test_an_open_prenode_edge_still_blocks_the_normal_delete(project_root: Path) -> None:
    """An open draft is live declared work; the refusal is the informative one."""
    store = ensure_project(project_root)
    store.store_node(
        label="UP", description="upstream", content="x = 1", actor="human", **NODE_FIELDS
    )
    store.store_prenode(
        label_stem="live", description="draft", content="sketch", dependencies=["UP"]
    )

    with pytest.raises(Exception, match="UP has 1 dependent: draft:LIVE. A repair delete"):
        store.delete_node(label="UP", actor="human")


def test_flagging_a_prenode_is_refused_and_clearing_one_is_not(project_root: Path) -> None:
    """The flag primitive refuses a `draft:` subject. The clearing arm still
    accepts one, so a flag an older build wrote onto a prenode row has a way
    out."""
    store = ensure_project(project_root)
    store.store_prenode(label_stem="idea", description="draft", content="sketch")

    with pytest.raises(ValidationError, match="carry no flag"):
        store.flag_node(label="draft:IDEA", reason="wrong", actor="human")

    # A row from before the rule: written past the entry point, cleared through it.
    with store._write_transaction() as conn:
        conn.execute(
            "UPDATE nodes SET flagged = 1, flag_reason = 'legacy' WHERE label = ?",
            ("draft:IDEA",),
        )
    assert store.list_flag_tips() == [], "a prenode never surfaces as a tip"

    store.flag_node(label="draft:IDEA", flagged=False, actor="human")
    assert _is_flagged(store, "draft:IDEA") is False
