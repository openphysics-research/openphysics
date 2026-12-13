"""Provisional → verified requires every dep to be verified.

End-to-end: review-pass on a provisional node does not promote it to
verified until every upstream dependency is verified (or locked); when
the last upstream becomes verified, the auto-promote cascade walks
downstream and verifies waiting nodes too.

Exercises the already-shipped ``_try_promote_verified`` +
``_reevaluate_pending_closure`` machinery in
``src/openphysics/store/node_lifecycle.py``.
"""
from __future__ import annotations

from pathlib import Path

from openphysics.store import ensure_project


def _stable_status(store, label: str) -> str:
    with store._connect() as conn:
        row = conn.execute(
            "SELECT status FROM nodes WHERE label = ?", (label,)
        ).fetchone()
    return row["status"]


def _promote_and_review(store, *, label_stem: str, deps: list[str] | None = None) -> str:
    stable = label_stem.upper()
    store.store_node(
        label=stable,
        description="d",
        content="x",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        dependencies=deps or [],
    )
    store.judge_node(verdict="NOISSUE", feedback="review pass", label=stable)
    return stable


def test_review_pass_alone_does_not_promote_when_deps_pending(
    project_root: Path,
) -> None:
    """Provisional + local_verified + dep unverified → stays provisional."""
    store = ensure_project(project_root)
    # Seed upstream as provisional (not yet reviewed).
    store.store_node(
        label="UPSTREAM",
        description="u",
        content="u",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
    )
    # Downstream review-passes but upstream is only provisional.
    _promote_and_review(store, label_stem="dn", deps=["UPSTREAM"])
    assert _stable_status(store, "UPSTREAM") == "provisional"
    assert _stable_status(store, "DN") == "provisional"


def test_dep_verification_cascades_through_review_pass(
    project_root: Path,
) -> None:
    """When the last upstream becomes verified, downstream auto-promotes."""
    store = ensure_project(project_root)
    store.store_node(
        label="UPSTREAM",
        description="u",
        content="u",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
    )
    _promote_and_review(store, label_stem="dn", deps=["UPSTREAM"])
    # Downstream sits at provisional + local_verified waiting on upstream.
    assert _stable_status(store, "DN") == "provisional"
    # Verify upstream → both should auto-promote.
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="UPSTREAM")
    assert _stable_status(store, "UPSTREAM") == "verified"
    assert _stable_status(store, "DN") == "verified"


def test_locked_counts_as_verified_for_dep_closure(project_root: Path) -> None:
    """A locked upstream satisfies the dep-closure gate the same as verified."""
    store = ensure_project(project_root)
    # Build upstream up to verified, then lock it.
    store.store_node(
        label="UP_LOCK",
        description="u",
        content="u",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
    )
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="UP_LOCK")
    store.lock_node(label="UP_LOCK", actor="human")
    assert _stable_status(store, "UP_LOCK") == "locked"

    # Downstream review-passes; should auto-promote against the locked dep.
    _promote_and_review(store, label_stem="dn_lk", deps=["UP_LOCK"])
    assert _stable_status(store, "DN_LK") == "verified"
