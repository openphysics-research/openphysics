"""Round / iteration semantics for the Author↔Critic loop.

A **round** is the orchestrator-dispatch counter for the Critic — stored
on ``communications.round``, capped by ``max_rounds``. An **iteration**
is a single ``judge_prenode`` row, uncapped within a round so the Critic
can revise its verdict freely. APPROVED-per-(prenode, critic_role_set) is
derived from the latest *closed* round of judgment.
"""
from __future__ import annotations

from pathlib import Path

from openphysics.store import ensure_project
from openphysics.store.product_judgments import Product


def _seed_prenode(store, label_stem: str, target_id: str) -> int:
    """Emit a prenode for ``target_id`` at the target's revision.

    The loop is ``(target_id, revision)``: every prenode belongs to a target, and
    the revision-scoped judgment reads match a verdict to the prenode's own loop,
    so the seed and the verdicts below must name the same one.
    """
    result = store.store_prenode(
        label_stem=label_stem,
        description="d",
        content="x",
        target=target_id,
        revision=store.target_get(target_id)["revision"],
    )
    with store._connect() as conn:
        row = conn.execute(
            "SELECT node_id FROM nodes WHERE label = ?", (result.node.label,)
        ).fetchone()
    return int(row["node_id"])


def _close_round(store, *, target_id: str, role_set: str, round_: int) -> str:
    row = store.upsert_communication(
        kind="report",
        role_set=role_set,
        target_id=target_id,
        round=round_,
        payload={"summary": f"r{round_}"},
    )
    return row["id"]


def test_iteration_count_uncapped_within_round(project_root: Path) -> None:
    """Multiple judge_prenode rows in one round count as iterations, not rounds."""
    store = ensure_project(project_root)
    target = store.target_create(label="Target A")
    node_id = _seed_prenode(store, "kern", target["id"])
    report_id = _close_round(store, target_id=target["id"], role_set="calculator-critic", round_=0)
    for verdict in ("FATAL", "SERIOUS", "WARNING"):
        store.judge_product(
            product_kind="prenode",
            product_ref="draft:KERN",
            hash=store.prenode_live_hash("draft:KERN"),
            critic_role_set="calculator-critic",
            verdict=verdict,
            feedback=f"verdict={verdict}",
            target_id=target["id"],
            revision=0,
            round=0,
            report_id=report_id,
        )
    rows = store.list_product_judgments(node_id=node_id)
    assert len(rows) == 3  # all iterations preserved
    # latest round number is unchanged by within-round iterations
    assert store.latest_judgment_round(
        node_id=node_id, critic_role_set="calculator-critic"
    ) == 0


def test_approved_uses_latest_judgment_in_latest_round(
    project_root: Path,
) -> None:
    """Latest iteration in the latest closed round wins: APPROVED carries."""
    store = ensure_project(project_root)
    target = store.target_create(label="Target B")
    node_id = _seed_prenode(store, "fld", target["id"])
    # Round 0: Critic first emits FATAL then revises to NOISSUE in-round.
    r0 = _close_round(store, target_id=target["id"], role_set="calculator-critic", round_=0)
    store.judge_product(
        product_kind="prenode",
        product_ref="draft:FLD",
        hash=store.prenode_live_hash("draft:FLD"),
        critic_role_set="calculator-critic",
        verdict="FATAL",
        feedback="initial",
        target_id=target["id"],
        revision=0,
        round=0,
        report_id=r0,
    )
    store.judge_product(
        product_kind="prenode",
        product_ref="draft:FLD",
        hash=store.prenode_live_hash("draft:FLD"),
        critic_role_set="calculator-critic",
        verdict="NOISSUE",
        feedback="revised after seeing the fix",
        target_id=target["id"],
        revision=0,
        round=0,
        report_id=r0,
    )
    assert store.is_critic_approved(
        product=Product.prenode(node_id=node_id),
        critic_role_set="calculator-critic",
        verdict_threshold="WARNING",
    )


def test_in_progress_round_does_not_count_until_report_write(
    project_root: Path,
) -> None:
    """A verdict cast mid-round (round stamped, report not yet written, so
    report_id is NULL) does NOT count toward APPROVED. This is the real
    production state: comm.judge_prenode stamps round immediately, and the round
    is only closed when comm.write_report stamps report_id."""
    store = ensure_project(project_root)
    target = store.target_create(label="Target C")
    node_id = _seed_prenode(store, "open", target["id"])
    # round set (as comm.judge_prenode does), report_id still NULL (no report yet).
    store.judge_product(
        product_kind="prenode",
        product_ref="draft:OPEN",
        hash=store.prenode_live_hash("draft:OPEN"),
        critic_role_set="calculator-critic",
        verdict="NOISSUE",
        feedback="thumbs up",
        round=0,
        target_id=target["id"],
        revision=target["revision"],
        report_id=None,
    )
    # Round is open (no report_id) → not a closed round → not APPROVED.
    assert store.latest_judgment_round(
        node_id=node_id, critic_role_set="calculator-critic"
    ) is None
    assert not store.is_critic_approved(
        product=Product.prenode(node_id=node_id),
        critic_role_set="calculator-critic",
        verdict_threshold="WARNING",
    )

    # Close the round reliably (as comm.write_report does) → now it counts.
    report = _close_round(
        store, target_id=target["id"], role_set="calculator-critic", round_=0
    )
    store.close_round_judgments(
        critic_role_set="calculator-critic", round=0, target_id=target["id"],
        revision=target["revision"], report_id=report,
    )
    assert store.latest_judgment_round(
        node_id=node_id, critic_role_set="calculator-critic"
    ) == 0
    assert store.is_critic_approved(
        product=Product.prenode(node_id=node_id),
        critic_role_set="calculator-critic",
        verdict_threshold="WARNING",
    )


def test_approved_carryover_across_rounds(project_root: Path) -> None:
    """A NOISSUE in round 1 stays APPROVED even when no judgments fire in round 2.

    The Critic skips already-APPROVED prenodes in later rounds (per the
    ``critic_skip_already_approved`` behavior rule), so the latest round
    of judgment for the prenode + critic_role_set pair is round 1 and the
    APPROVED state carries forward.
    """
    store = ensure_project(project_root)
    target = store.target_create(label="Target D")
    node_id = _seed_prenode(store, "carry", target["id"])
    r1 = _close_round(store, target_id=target["id"], role_set="calculator-critic", round_=1)
    store.judge_product(
        product_kind="prenode",
        product_ref="draft:CARRY",
        hash=store.prenode_live_hash("draft:CARRY"),
        critic_role_set="calculator-critic",
        verdict="NOISSUE",
        feedback="lgtm",
        target_id=target["id"],
        revision=0,
        round=1,
        report_id=r1,
    )
    # Round 2 closes (Critic dispatched again for another prenode), no
    # new judgment for this prenode.
    _close_round(store, target_id=target["id"], role_set="calculator-critic", round_=2)
    assert store.is_critic_approved(
        product=Product.prenode(node_id=node_id),
        critic_role_set="calculator-critic",
        verdict_threshold="WARNING",
    )


def test_threshold_rejection_when_worst_verdict_too_severe(
    project_root: Path,
) -> None:
    """SERIOUS does not meet WARNING threshold; APPROVED is False."""
    store = ensure_project(project_root)
    target = store.target_create(label="Target E")
    node_id = _seed_prenode(store, "rej", target["id"])
    r0 = _close_round(store, target_id=target["id"], role_set="calculator-critic", round_=0)
    store.judge_product(
        product_kind="prenode",
        product_ref="draft:REJ",
        hash=store.prenode_live_hash("draft:REJ"),
        critic_role_set="calculator-critic",
        verdict="SERIOUS",
        feedback="boundary error",
        target_id=target["id"],
        revision=0,
        round=0,
        report_id=r0,
    )
    assert not store.is_critic_approved(
        product=Product.prenode(node_id=node_id),
        critic_role_set="calculator-critic",
        verdict_threshold="WARNING",
    )


def test_threshold_blocks_at_the_threshold_itself(project_root: Path) -> None:
    """Per principles.md §2.4: threshold X blocks verdict X.

    At threshold=WARNING a verdict of WARNING does NOT pass — only MINOR
    and NOISSUE pass. At threshold=MINOR only NOISSUE passes. At
    threshold=FATAL everything except FATAL passes.
    """
    store = ensure_project(project_root)
    target = store.target_create(label="Target F")
    node_id = _seed_prenode(store, "bnd", target["id"])
    r0 = _close_round(store, target_id=target["id"], role_set="calculator-critic", round_=0)
    store.judge_product(
        product_kind="prenode",
        product_ref="draft:BND",
        hash=store.prenode_live_hash("draft:BND"),
        critic_role_set="calculator-critic",
        verdict="WARNING",
        feedback="borderline",
        target_id=target["id"],
        revision=0,
        round=0,
        report_id=r0,
    )
    # threshold = WARNING: WARNING blocks. Not APPROVED.
    assert not store.is_critic_approved(
        product=Product.prenode(node_id=node_id),
        critic_role_set="calculator-critic",
        verdict_threshold="WARNING",
    )
    # threshold = FATAL (loosest): WARNING passes.
    assert store.is_critic_approved(
        product=Product.prenode(node_id=node_id),
        critic_role_set="calculator-critic",
        verdict_threshold="FATAL",
    )
    # threshold = MINOR (strictest non-NOISSUE): WARNING blocks.
    assert not store.is_critic_approved(
        product=Product.prenode(node_id=node_id),
        critic_role_set="calculator-critic",
        verdict_threshold="MINOR",
    )
