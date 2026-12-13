"""Critic APPROVED carries forward across rounds.

A Critic that approves a prenode in round R need not (and should not)
re-judge it in round R+1; APPROVED-per-(prenode, critic_role_set) is read
from the latest *closed* round in which they emitted a judgment, so the
absence of a round-R+1 row does not invalidate the prior APPROVED.
"""
from __future__ import annotations

from pathlib import Path

from openphysics.store import ensure_project
from openphysics.store.product_judgments import Product


def _close_round(store, *, target_id: str, role_set: str, round_: int) -> str:
    row = store.upsert_communication(
        kind="report",
        role_set=role_set,
        target_id=target_id,
        round=round_,
        payload={"summary": f"r{round_}"},
    )
    return row["id"]


def _node_id(store, label: str) -> int:
    with store._connect() as conn:
        return int(
            conn.execute(
                "SELECT node_id FROM nodes WHERE label = ?", (label,)
            ).fetchone()["node_id"]
        )


def test_round1_approved_persists_when_round2_skips_judgment(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    target = store.target_create(label="T")
    store.store_prenode(label_stem="kept", description="d", content="x")
    nid = _node_id(store, "draft:KEPT")

    r1 = _close_round(store, target_id=target["id"], role_set="calculator-critic", round_=1)
    store.judge_product(
        product_kind="prenode",
        product_ref="draft:KEPT",
        hash=store.prenode_live_hash("draft:KEPT"),
        critic_role_set="calculator-critic",
        verdict="NOISSUE",
        feedback="lgtm in r1",
        round=1,
        report_id=r1,
    )
    # Round 2 closes (the Critic dispatched but for a different prenode).
    _close_round(store, target_id=target["id"], role_set="calculator-critic", round_=2)
    assert store.is_critic_approved(
        product=Product.prenode(node_id=nid),
        critic_role_set="calculator-critic",
        verdict_threshold="WARNING",
    )


def test_in_round_revision_overrides_earlier_verdict(project_root: Path) -> None:
    """Within a round, the latest judgment wins.

    Pattern: Critic emits FATAL on first pass through the prenode, then
    revises to NOISSUE after seeing the Author's mid-round response.
    The latest row in the round is what counts for APPROVED.
    """
    store = ensure_project(project_root)
    target = store.target_create(label="T2")
    store.store_prenode(label_stem="rev", description="d", content="x")
    nid = _node_id(store, "draft:REV")
    r1 = _close_round(store, target_id=target["id"], role_set="calculator-critic", round_=1)
    store.judge_product(
        product_kind="prenode",
        product_ref="draft:REV",
        hash=store.prenode_live_hash("draft:REV"),
        critic_role_set="calculator-critic",
        verdict="FATAL",
        feedback="first pass",
        round=1,
        report_id=r1,
    )
    # In-round revision: same round, later created_at.
    store.judge_product(
        product_kind="prenode",
        product_ref="draft:REV",
        hash=store.prenode_live_hash("draft:REV"),
        critic_role_set="calculator-critic",
        verdict="NOISSUE",
        feedback="after Author's fix",
        round=1,
        report_id=r1,
    )
    assert store.is_critic_approved(
        product=Product.prenode(node_id=nid),
        critic_role_set="calculator-critic",
        verdict_threshold="WARNING",
    )


def test_later_round_verdict_supersedes_earlier(project_root: Path) -> None:
    """If the Critic does re-judge in a later round, that round wins."""
    store = ensure_project(project_root)
    target = store.target_create(label="T3")
    store.store_prenode(label_stem="upd", description="d", content="x")
    nid = _node_id(store, "draft:UPD")
    r1 = _close_round(store, target_id=target["id"], role_set="calculator-critic", round_=1)
    store.judge_product(
        product_kind="prenode",
        product_ref="draft:UPD",
        hash=store.prenode_live_hash("draft:UPD"),
        critic_role_set="calculator-critic",
        verdict="NOISSUE",
        feedback="r1 lgtm",
        round=1,
        report_id=r1,
    )
    r2 = _close_round(store, target_id=target["id"], role_set="calculator-critic", round_=2)
    store.judge_product(
        product_kind="prenode",
        product_ref="draft:UPD",
        hash=store.prenode_live_hash("draft:UPD"),
        critic_role_set="calculator-critic",
        verdict="FATAL",
        feedback="r2 found a new issue",
        round=2,
        report_id=r2,
    )
    assert not store.is_critic_approved(
        product=Product.prenode(node_id=nid),
        critic_role_set="calculator-critic",
        verdict_threshold="WARNING",
    )
