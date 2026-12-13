"""``latest_closed_judgments`` — the batched judgment read behind the
author-facing surfaces (prenode queue, draft-node read).

Scoping mirrors ``is_critic_approved``: closed rounds only (``report_id``
stamped by the round report), the node's current target revision only, the
latest round whichever Critic's key cast it, the latest row within that round.
Each row carries the derived ``approved`` flag; display filtering (the queue hides
approved rows) is the formatters' job.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from openphysics.store import ensure_project
from openphysics.store.product_judgments import TARGET_COMPLETION_REF, Product


def _seed(store, *, label_stem: str = "s_channel_integral"):
    """A target plus one prenode attached to it; returns (target, handle)."""
    target = store.target_create(label="Judgment reads fixture")
    draft = store.store_prenode(
        label_stem=label_stem,
        description="s-channel loop integral",
        content="I(s) at one loop",
        target=target["id"],
        revision=target["revision"],
    )
    return target, draft.draft.draft_handle


def _judge(store, target, handle, *, verdict, critic="calculator-critic",
           round=1, suggested_diff=None, feedback="feedback text"):
    store.judge_product(
        product_kind="prenode",
        product_ref=handle,
        hash=store.prenode_live_hash(handle),
        critic_role_set=critic,
        verdict=verdict,
        feedback=feedback,
        round=round,
        target_id=target["id"],
        revision=target["revision"],
        suggested_diff=suggested_diff,
    )


def _close(store, target, *, critic="calculator-critic", round=1):
    """Write the critic's round report and stamp the round's judgments."""
    report = store.upsert_communication(
        kind="report",
        role_set=critic,
        target_id=target["id"],
        revision=target["revision"],
        round=round,
        payload={"summary": f"round {round} closed"},
    )
    store.close_round_judgments(
        critic_role_set=critic,
        round=round,
        target_id=target["id"],
        revision=target["revision"],
        report_id=report["id"],
    )
    return report["id"]


def test_open_round_judgments_excluded_until_round_closes(project_root: Path) -> None:
    store = ensure_project(project_root)
    target, handle = _seed(store)
    _judge(store, target, handle, verdict="SERIOUS",
           feedback="sign error in the s-channel integral")

    # Verdict cast but the critic's round report not yet written: nothing
    # surfaces (the author only re-dispatches after the round closes).
    assert store.latest_closed_judgments([handle]) == {}

    _close(store, target)
    result = store.latest_closed_judgments([handle])
    assert list(result) == [handle]
    (row,) = result[handle]
    assert row["verdict"] == "SERIOUS"
    assert row["feedback"] == "sign error in the s-channel integral"
    assert row["round"] == 1
    assert row["approved"] is False


def test_latest_closed_round_wins_and_carries_diff(project_root: Path) -> None:
    store = ensure_project(project_root)
    target, handle = _seed(store)
    _judge(store, target, handle, verdict="SERIOUS", round=1)
    _close(store, target, round=1)
    _judge(store, target, handle, verdict="NOISSUE", round=2,
           suggested_diff="- I(s) ~ +1/eps\n+ I(s) ~ -1/eps")
    _close(store, target, round=2)

    (row,) = store.latest_closed_judgments([handle])[handle]
    assert row["round"] == 2
    assert row["verdict"] == "NOISSUE"
    assert row["suggested_diff"] == "- I(s) ~ +1/eps\n+ I(s) ~ -1/eps"
    assert row["approved"] is True


def test_latest_row_within_a_round_wins(project_root: Path) -> None:
    # Corrections append rather than mutate; the round's most recent row is
    # the critic's operative verdict (the is_critic_approved pick).
    store = ensure_project(project_root)
    target, handle = _seed(store)
    _judge(store, target, handle, verdict="FATAL", feedback="first pass")
    _judge(store, target, handle, verdict="WARNING", feedback="corrected")
    _close(store, target)

    (row,) = store.latest_closed_judgments([handle])[handle]
    assert row["verdict"] == "WARNING"
    assert row["feedback"] == "corrected"


def test_approved_flag_follows_verdict_threshold(project_root: Path) -> None:
    store = ensure_project(project_root)
    target, handle = _seed(store)
    _judge(store, target, handle, verdict="MINOR")
    _close(store, target)

    # Default threshold (WARNING): MINOR is strictly less severe -> approved.
    (row,) = store.latest_closed_judgments([handle])[handle]
    assert row["approved"] is True
    # At threshold MINOR the verdict itself blocks.
    (row,) = store.latest_closed_judgments([handle], verdict_threshold="MINOR")[handle]
    assert row["approved"] is False


def test_revision_bump_hides_prior_revision_judgments(project_root: Path) -> None:
    store = ensure_project(project_root)
    target, handle = _seed(store)
    _judge(store, target, handle, verdict="SERIOUS")
    _close(store, target)
    assert handle in store.latest_closed_judgments([handle])

    # A content edit bumps the target-revision; the fresh loop re-earns its
    # verdicts, so the prior revision's judgments no longer surface.
    store.target_update(target["id"], deliverables=["reworked deliverable"])
    assert store.latest_closed_judgments([handle]) == {}


def test_unknown_handle_omitted(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed(store)
    assert store.latest_closed_judgments(["draft:no_such_prenode"]) == {}


def test_of_two_critic_role_sets_the_later_verdict_alone_surfaces(
    project_root: Path,
) -> None:
    """Both rows are of round 1: the later cast stands, under its own key."""
    store = ensure_project(project_root)
    target, handle = _seed(store)
    _judge(store, target, handle, verdict="SERIOUS", critic="calculator-critic",
           feedback="re-derive the pole coefficient")
    _close(store, target, critic="calculator-critic")
    _judge(store, target, handle, verdict="NOISSUE", critic="coder-critic",
           feedback="script reproduces the result")
    _close(store, target, critic="coder-critic")

    (row,) = store.latest_closed_judgments([handle])[handle]
    assert row["critic_role_set"] == "coder-critic"
    assert row["feedback"] == "script reproduces the result"
    assert row["approved"] is True


def test_count_approved_pending_curation_drops_resolved_husk(project_root: Path, make_curatable) -> None:
    """The global curator-poke counter must exclude promoted/resolved husks.

    Promotion (`store_node` + `mark_draft_resolved`) leaves the prenode row as a
    `status='prenode'` husk. Without the `resolution_state='open'` join the husk
    keeps counting forever, so the count must fall to zero once the draft resolves
    — matching `count_approved_pending_curation_for_target`.
    """
    store = ensure_project(project_root)
    target, handle = _seed(store)
    _judge(store, target, handle, verdict="NOISSUE")
    _close(store, target)

    # Mid-loop the prenode is not curatable yet, so the poke stays quiet.
    assert store.count_approved_pending_curation(verdict_threshold="WARNING") == 0

    # Once the target completes, the same prenode is curation-ready and counts.
    make_curatable(store, handle)
    assert store.count_approved_pending_curation(verdict_threshold="WARNING") == 1

    # Curator promotes the prenode to a stable node and resolves the draft; the
    # prenode row survives as a `status='prenode'` husk.
    store.store_node(
        label="promoted_s_channel", description="s-channel integral, curated",
        content="I(s) = 1", variables_introduced=["I"], variables_used=[],
        assumptions=[], draft_handle=handle, actor="human",
    )
    store.mark_draft_resolved(
        draft_handle=handle, resolution_state="resolved", actor="human"
    )

    assert store.count_approved_pending_curation(verdict_threshold="WARNING") == 0


def test_count_approved_pending_curation_counts_only_curatable_prenodes(
    project_root: Path, make_curatable
) -> None:
    """The global poke counts prenodes the Curator may actually promote.

    An APPROVED prenode on a running target is the ordinary mid-loop state, not
    a backlog: it joins the count when its target completes. One on a target
    whose loop has already concluded counts as soon as a critic approves it.
    """
    store = ensure_project(project_root)
    target, handle = _seed(store)
    _judge(store, target, handle, verdict="NOISSUE")
    _close(store, target)

    assert store.target_get(target["id"])["state"] != "completed"
    assert store.count_approved_pending_curation(verdict_threshold="WARNING") == 0

    concluded = store.target_create(label="Concluded loop", state="completed")
    elsewhere = store.store_prenode(
        label_stem="measure_normalization",
        description="normalization of the measure",
        content="N = 1",
        target=concluded["id"],
    ).draft.draft_handle
    make_curatable(store, elsewhere)
    assert store.count_approved_pending_curation(verdict_threshold="WARNING") == 1

    make_curatable(store, handle)
    assert store.target_get(target["id"])["state"] == "completed"
    assert store.count_approved_pending_curation(verdict_threshold="WARNING") == 2


def test_is_critic_approved_reads_one_revision_snapshot(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The closed-round lookup and the verdict lookup share one snapshot.

    When the two facts were read on separate connections, each recomputed the
    node revision; a bump between them filtered the (old) round against the (new)
    revision and spuriously returned False. Forcing the revision to change across
    successive reads pins the single-snapshot fix: a two-read derivation returns
    False here, a one-snapshot derivation returns True.
    """
    store = ensure_project(project_root)
    target, handle = _seed(store)
    _judge(store, target, handle, verdict="NOISSUE")
    _close(store, target)

    with sqlite3.connect(store.paths.db_path) as conn:
        node_id = int(
            conn.execute(
                "SELECT node_id FROM nodes WHERE label = ?", (handle,)
            ).fetchone()[0]
        )

    rev = target["revision"]
    seen = {"n": 0}

    def bumping_revision(self, conn, nid):  # noqa: ANN001, ARG001
        # First read sees the emission revision; any later read sees a bump.
        value = rev if seen["n"] == 0 else rev + 1
        seen["n"] += 1
        return value

    monkeypatch.setattr(type(store), "_node_current_revision", bumping_revision)
    assert (
        store.is_critic_approved(
        product=Product.prenode(node_id=node_id),
            critic_role_set="calculator-critic",
            verdict_threshold="WARNING",
        )
        is True
    )
    assert seen["n"] == 1


def test_list_product_judgments_is_ordered_by_insert_within_a_second(
    project_root: Path,
) -> None:
    """Judgments cast in one second list in cast order.

    ``created_at`` is whole-second, so the tiebreaker carries the ordering.
    ``judgment_id`` is ``judgment-<uuid4 hex>`` — arbitrary against insert
    order — while ``rowid`` is monotonic, the guarantee every derivation read
    in this module already relies on. Enough rows that a uuid tiebreaker would
    disagree with cast order with overwhelming probability.
    """
    store = ensure_project(project_root)
    target = store.target_create(label="Ordering fixture")
    handles = []
    for index in range(12):
        draft = store.store_prenode(
            label_stem=f"ordering_probe_{index}",
            description="d",
            content="c",
            target=target["id"],
            revision=target["revision"],
        )
        handles.append(draft.draft.draft_handle)

    cast_order = []
    for index, handle in enumerate(handles):
        result = store.judge_product(
            product_kind="prenode",
            product_ref=handle,
            hash=store.prenode_live_hash(handle),
            critic_role_set="calculator-critic",
            verdict="NOISSUE",
            feedback=f"feedback {index}",
            round=1,
            target_id=target["id"],
            revision=target["revision"],
        )
        cast_order.append(result["judgment_id"])

    listed = [row["judgment_id"] for row in store.list_product_judgments(limit=100)]
    assert listed == cast_order


def test_delete_keeps_the_judgment_record_and_releases_the_gate(project_root: Path) -> None:
    """Deleting a judged prenode retires it: the draft flips to ``abandoned``
    with the author's note, every ``product_judgments`` row survives, and the
    completion gate's own query stops counting it.

    The target completion is a product of every revision, so it stands unjudged
    on both sides of the deletion; the prenode is what leaves the set."""
    store = ensure_project(project_root)
    target, handle = _seed(store)
    _judge(store, target, handle, verdict="SERIOUS", feedback="wrong residue")
    _close(store, target)

    gate_args = dict(
        target_id=target["id"],
        critic_role_set="calculator-critic",
        verdict_threshold="WARNING",
        revision=target["revision"],
    )
    assert store.unapproved_products_for_target(**gate_args) == [
        handle,
        TARGET_COMPLETION_REF,
    ]

    result = store.delete_prenode(
        draft_handle=handle,
        session_key=None,
        target_id=target["id"],
        note="superseded by the delivered artifact",
    )
    assert result.draft is not None
    assert result.draft.resolution_state == "abandoned"
    assert result.draft.resolution_note == "superseded by the delivered artifact"

    kept = store.list_product_judgments(product_ref=handle)
    assert [row["verdict"] for row in kept] == ["SERIOUS"]
    assert [row["feedback"] for row in kept] == ["wrong residue"]
    assert store.unapproved_products_for_target(**gate_args) == [
        TARGET_COMPLETION_REF
    ]


def test_delete_without_a_note_keeps_the_default(project_root: Path) -> None:
    """The note is optional: unset, the deletion records the bare default."""
    store = ensure_project(project_root)
    target, handle = _seed(store)
    result = store.delete_prenode(
        draft_handle=handle, session_key=None, target_id=target["id"]
    )
    assert result.draft is not None
    assert result.draft.resolution_note == "Deleted by its author."


def test_a_verdict_cast_under_another_targets_brief_does_not_count(
    project_root: Path,
) -> None:
    """A prenode's standing verdict is scoped to the prenode's **own** target.

    The open-brief gate admits one loop per target, but a critic holding a
    brief of target A can name a handle of target B; the row then carried B's
    revision and read back as B's own standing, failing verdict. The scope is
    the node's own current ``target_id``, so it does not.
    """
    store = ensure_project(project_root)
    target, handle = _seed(store)
    other = store.target_create(label="A different commitment")

    # Cast under the other target's critic brief, at this prenode's own hash.
    store.judge_product(
        product_kind="prenode",
        product_ref=handle,
        hash=store.prenode_live_hash(handle),
        critic_role_set="calculator-critic",
        verdict="SERIOUS",
        feedback="judged from the wrong brief",
        round=1,
        target_id=other["id"],
        revision=other["revision"],
    )
    _close(store, other)

    with store._connect() as conn:
        node_id = int(
            conn.execute(
                "SELECT node_id FROM nodes WHERE label = ?", (handle,)
            ).fetchone()[0]
        )

    assert store.latest_closed_judgments([handle]) == {}
    assert (
        store.is_critic_approved(
            product=Product.prenode(node_id=node_id, handle=handle),
            critic_role_set="calculator-critic",
            verdict_threshold="WARNING",
        )
        is False
    )
    assert [
        row["ref"]
        for row in store.open_product_approval_rows_for_target(
            target_id=target["id"],
            critic_role_set="calculator-critic",
            verdict_threshold="WARNING",
            revision=target["revision"],
        )
        if row["kind"] == "prenode" and row["standing"] is not None
    ] == []
