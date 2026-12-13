"""Behavioral coverage for the target-revision + brief_id correlation.

These exercise the *fresh-revision* path the unit/format tests do not: a target
taken through a full loop, superseded by a bumping content edit, and
re-attempted. They are the regression proof for the correlation fix on both the
communications layer (no report overwrite across a bump) and the judgment layer
(APPROVED re-earned per attempt), plus the cross-revision guard. See the
data-model contract (data-model.md) §Targets.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ConflictError, ValidationError
from openphysics.service import BackendService
from openphysics.store.product_judgments import Product
from tests.conftest import compose_staffing
from openphysics.workflow.transitions import (
    draft_to_ready,
    inflight_to_completed,
    inflight_to_ready,
    queued_to_inflight,
    ready_to_queued,
)


def _inflight(service: BackendService, target_id: str) -> None:
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")


def _brief(service: BackendService, target_id: str, *, role_set: str, round: int) -> str:
    """Author a brief the way comm.write_brief does: stamp the target's
    current revision onto it."""
    revision = service.store.target_get(target_id)["revision"]
    row = service.store.upsert_communication(
        kind="brief", role_set=role_set, target_id=target_id,
        revision=revision, round=round, payload={"objective": "x"},
    )
    return row["id"]


def _report(
    service: BackendService, target_id: str, brief_id: str, *, role_set: str,
    round: int, **payload,
) -> str:
    revision = service.store.target_get(target_id)["revision"]
    row = service.store.upsert_communication(
        kind="report", role_set=role_set, target_id=target_id, revision=revision,
        round=round, payload={"summary": "s", **payload}, brief_id=brief_id,
    )
    return row["id"]


def _reopen(service: BackendService, target_id: str) -> None:
    """Complete the target, then supersede it with a bumping content edit.

    The one path to a fresh revision under the unified revision model: no
    lifecycle edge bumps, and the edit's own write re-readies the completed
    target. Named for what it achieves — the next revision, ready to work."""
    inflight_to_completed.apply(service.store, target_id, actor="system")
    revision = int(service.store.target_get(target_id)["revision"])
    service.store.target_update(
        target_id, actor="human", deliverables=[f"reworked for revision {revision + 1}"]
    )


def _close_critic(service: BackendService, target_id: str, *, round: int) -> str:
    """Conclude the loop in review at the target's current revision:
    the critic's brief + closing report. Returns the critic's brief id."""
    critic_brief_id = _brief(service, target_id, role_set="calculator-critic", round=round)
    revision = service.store.target_get(target_id)["revision"]
    # A target completes only when the target-completion verdict counts and
    # passes, so the round that closes the loop casts it.
    service.store.judge_product(
        product_kind="target_completion",
        product_ref=target_id,
        hash=service.store.live_product_hash(
            Product(kind="target_completion", ref=target_id)
        ),
        critic_role_set="calculator-critic",
        verdict="NOISSUE",
        feedback="the deliverables are met",
        round=round,
        target_id=target_id,
        revision=revision,
    )
    report_id = _report(
        service, target_id, critic_brief_id, role_set="calculator-critic", round=round
    )
    service.store.close_round_judgments(
        critic_role_set="calculator-critic",
        round=round,
        target_id=target_id,
        revision=service.store.target_get(target_id)["revision"],
        report_id=report_id,
    )
    return critic_brief_id


# --- target-revision bumps -------------------------------------------------


def test_no_transition_bumps_the_revision(project_root: Path) -> None:
    """The whole lifecycle walk, start to finish, leaves the epoch alone: a bump
    rides a content edit and nothing else."""
    service = BackendService(project_root)
    service.initialize_project()
    t = service.store.target_create(label="T", deliverables=["thing"], state="draft", actor="human")
    tid = t["id"]
    assert t["revision"] == 0
    draft_to_ready.apply(service.store, tid, actor="human")
    _inflight(service, tid)
    inflight_to_completed.apply(service.store, tid, actor="system")
    service.resume_target(tid, reason="another round")
    _inflight(service, tid)
    inflight_to_ready.apply(service.store, tid, actor="human")
    assert service.store.target_get(tid)["revision"] == 0


def test_the_bumping_edit_starts_the_fresh_revision(project_root: Path) -> None:
    """And its own write re-readies the completed target it superseded."""
    service = BackendService(project_root)
    service.initialize_project()
    t = service.store.target_create(label="T", deliverables=["thing"], state="draft", actor="human")
    tid = t["id"]
    draft_to_ready.apply(service.store, tid, actor="human")
    _inflight(service, tid)
    b0 = _brief(service, tid, role_set="calculator", round=0)
    _report(service, tid, b0, role_set="calculator", round=0)
    inflight_to_completed.apply(service.store, tid, actor="system")

    service.store.target_update(tid, actor="human", deliverables=["reworked"])

    row = service.store.target_get(tid)
    assert (row["revision"], row["state"], row["active"]) == (1, "ready", True)


def test_content_edit_on_a_live_loop_is_refused_rather_than_bumping(
    project_root: Path,
) -> None:
    """A content edit on an `inflight` target would land under a live subagent:
    a bump supersedes the revision it is working, a bump-less edit desyncs the
    brief it reads. The edit is refused outright, and the refusal says so."""
    service = BackendService(project_root)
    service.initialize_project()
    t = service.store.target_create(label="T", state="ready", actor="human")
    tid = t["id"]
    _inflight(service, tid)
    _brief(service, tid, role_set="calculator", round=1)

    with pytest.raises(ConflictError, match="dispatch in motion"):
        service.store.target_update(
            tid, suggested_stages=["new stage"], actor="human"
        )
    assert service.store.target_get(tid)["revision"] == 0


def test_label_edit_does_not_bump_revision(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    t = service.store.target_create(label="T", state="ready", actor="human")
    tid = t["id"]
    result = service.store.target_update(tid, label="renamed", actor="human")
    assert result["revision"] == 0
    assert "revision_warning" not in result


def test_make_plan_edit_does_not_bump_revision(project_root: Path) -> None:
    """`make_plan_if_none_present` is outside the data-model.md bump set."""
    service = BackendService(project_root)
    service.initialize_project()
    t = service.store.target_create(
        label="T", state="ready", make_plan_if_none_present=True, actor="human"
    )
    tid = t["id"]
    _inflight(service, tid)
    result = service.store.target_update(
        tid, make_plan_if_none_present=False, actor="human"
    )
    assert result["make_plan_if_none_present"] is False
    assert result["revision"] == 0
    assert "revision_warning" not in result


def test_content_edit_without_work_does_not_bump(project_root: Path) -> None:
    """A ready target with no current-revision artifacts has nothing to
    supersede — the edit applies in place at revision 0."""
    service = BackendService(project_root)
    service.initialize_project()
    t = service.store.target_create(label="T", state="ready", actor="human")
    tid = t["id"]
    result = service.store.target_update(
        tid, suggested_stages=["new stage"], actor="human"
    )
    assert result["revision"] == 0
    assert "revision_warning" not in result


def test_content_edit_on_a_queued_dispatch_is_refused_too(project_root: Path) -> None:
    """The reconcile-lag window: the brief is written and the daemon has not
    advanced the state yet, so the dispatch is already real. Waiting for the loop
    to report is the way forward."""
    service = BackendService(project_root)
    service.initialize_project()
    t = service.store.target_create(label="T", state="ready", actor="human")
    tid = t["id"]
    ready_to_queued.apply(service.store, tid, actor="system")
    _brief(service, tid, role_set="calculator", round=1)

    with pytest.raises(ConflictError, match="dispatch in motion"):
        service.store.target_update(
            tid, suggested_stages=["redirect"], actor="human"
        )
    assert service.store.target_get(tid)["revision"] == 0


def test_content_edit_on_a_queued_target_with_no_open_brief_applies(
    project_root: Path,
) -> None:
    """`queued` is derived off `active`, not off a dispatch. With no open brief
    there is nothing running, so the edit takes the `ready` path."""
    service = BackendService(project_root)
    service.initialize_project()
    t = service.store.target_create(label="T", state="ready", actor="human")
    tid = t["id"]
    ready_to_queued.apply(service.store, tid, actor="system")

    result = service.store.target_update(
        tid, suggested_stages=["redirect"], actor="human"
    )
    assert result["suggested_stages"] == ["redirect"]
    assert result["revision"] == 0
    assert result["state"] == "queued"


def test_a_content_edit_before_the_dispatch_still_applies(project_root: Path) -> None:
    """The refusal keys on the dispatch, not on the edit: a `ready` target has
    nothing running, so the ordinary bump-or-apply behavior is untouched. This is
    also the dispatch-race boundary — the gate read and the write share one
    `BEGIN IMMEDIATE` transaction, so a concurrent `ready → queued` either
    commits first (and the edit is refused once its brief lands) or waits (and
    the loop starts on the edited content). A brief alone is not produced work,
    so this edit applies without a bump."""
    service = BackendService(project_root)
    service.initialize_project()
    t = service.store.target_create(label="T", state="ready", actor="human")
    tid = t["id"]
    b0 = _brief(service, tid, role_set="calculator", round=1)
    _report(service, tid, b0, role_set="calculator", round=1)

    result = service.store.target_update(
        tid, suggested_stages=["redirect"], actor="human"
    )
    assert result["revision"] == 1
    assert "revision_warning" in result


def test_a_second_edit_on_the_fresh_revision_does_not_rebump(
    project_root: Path,
) -> None:
    """The first edit's bump already isolated the prior loop; editing the fresh
    revision before any new work starts applies without a second bump."""
    service = BackendService(project_root)
    service.initialize_project()
    t = service.store.target_create(label="T", deliverables=["x"], state="ready", actor="human")
    tid = t["id"]
    _inflight(service, tid)
    b0 = _brief(service, tid, role_set="calculator", round=0)
    _report(service, tid, b0, role_set="calculator", round=0)
    inflight_to_completed.apply(service.store, tid, actor="system")
    service.store.target_update(tid, actor="human", deliverables=["reworked"])
    assert service.store.target_get(tid)["revision"] == 1

    result = service.store.target_update(
        tid, suggested_stages=["fresh plan"], actor="human"
    )
    assert result["revision"] == 1
    assert "revision_warning" not in result


def test_hint_and_ordering_edits_do_not_bump(project_root: Path) -> None:
    """`type`/`suggested_nodes`/`suggested_artifacts`/`dependencies` are
    outside the data-model.md bump set — priority, hints, and ordering, not
    the produced work."""
    service = BackendService(project_root)
    service.initialize_project()
    service.store.target_create(label="Upstream", state="ready", actor="human")
    t = service.store.target_create(label="T", state="ready", actor="human")
    tid = t["id"]
    _inflight(service, tid)
    result = service.store.target_update(
        tid,
        type="stretch",
        suggested_nodes=["SOME_NODE"],
        suggested_artifacts=["notes/derivation.md"],
        dependencies=["Upstream"],
        actor="human",
    )
    assert result["revision"] == 0
    assert "revision_warning" not in result


# --- No report overwrite across a reopen -----------------------------------


def test_reopen_round_reuse_does_not_overwrite_prior_report(project_root: Path) -> None:
    """The reopen scenario: a reopened target whose orchestrator reuses a
    round number must NOT overwrite the prior attempt's report row. The fresh
    loop's report occupies a distinct (target_id, revision, round, role_set)
    tuple, and correlates to its own brief by brief_id."""
    service = BackendService(project_root)
    service.initialize_project()
    t = service.store.target_create(label="T", deliverables=["thing"], state="draft", actor="human")
    tid = t["id"]
    draft_to_ready.apply(service.store, tid, actor="human")
    _inflight(service, tid)

    # Revision 0, round 1: a brief + its report.
    b0 = _brief(service, tid, role_set="calculator", round=1)
    r0 = _report(service, tid, b0, role_set="calculator", round=1, summary="attempt-0")

    # Reopen -> revision 1. Orchestrator reuses round 1 (the trap).
    _reopen(service, tid)
    _inflight(service, tid)
    b1 = _brief(service, tid, role_set="calculator", round=1)
    r1 = _report(service, tid, b1, role_set="calculator", round=1, summary="attempt-1")

    # Two distinct briefs, two distinct reports — the rev-0 report survived.
    assert b0 != b1
    assert r0 != r1
    reports = [
        c for c in service.store.list_communications(kind="report", target_id=tid)
    ]
    summaries = {c["payload"]["summary"] for c in reports}
    assert summaries == {"attempt-0", "attempt-1"}
    # Each report correlates to its own brief by brief_id, not the reused tuple.
    by_summary = {c["payload"]["summary"]: c for c in reports}
    assert by_summary["attempt-0"]["brief_id"] == b0
    assert by_summary["attempt-1"]["brief_id"] == b1
    assert by_summary["attempt-0"]["revision"] == 0
    assert by_summary["attempt-1"]["revision"] == 1


# --- APPROVED is re-earned per attempt -------------------------------------


def _node_id(service: BackendService, label: str) -> int:
    with service.store._connect() as conn:
        return conn.execute(
            "SELECT node_id FROM nodes WHERE label = ?", (label,)
        ).fetchone()["node_id"]


def test_approved_is_re_earned_after_revision_bump(project_root: Path) -> None:
    """A prenode APPROVED in revision 0 is NOT reported APPROVED in revision 1
    until re-judged in the new attempt; once re-judged below threshold it is."""
    service = BackendService(project_root)
    service.initialize_project()
    t = service.store.target_create(label="T", deliverables=["thing"], state="draft", actor="human")
    tid = t["id"]
    draft_to_ready.apply(service.store, tid, actor="human")
    _inflight(service, tid)

    # Revision 0: emit + APPROVE (NOISSUE passes WARNING threshold).
    rev0 = service.store.target_get(tid)["revision"]
    service.store.store_prenode(
        label_stem="P", description="d", content="c", target=tid, revision=rev0
    )
    node_id = _node_id(service, "draft:P")
    rep0 = service.store.upsert_communication(
        kind="report", role_set="calculator-critic", target_id=tid, revision=rev0,
        round=1, payload={"summary": "r0"},
        brief_id=_brief(service, tid, role_set="calculator-critic", round=1),
    )
    service.store.judge_product(
        product_kind="prenode", product_ref="draft:P",
        hash=service.store.prenode_live_hash("draft:P"),
        critic_role_set="calculator-critic", verdict="NOISSUE",
        feedback="f", round=1, target_id=tid, revision=rev0, report_id=rep0["id"],
    )
    assert service.store.is_critic_approved(
        product=Product.prenode(node_id=node_id), critic_role_set="calculator-critic", verdict_threshold="WARNING"
    ) is True

    # Reopen -> revision 1. The rev-0 APPROVED must NOT carry into the new attempt.
    _reopen(service, tid)
    _inflight(service, tid)
    assert service.store.is_critic_approved(
        product=Product.prenode(node_id=node_id), critic_role_set="calculator-critic", verdict_threshold="WARNING"
    ) is False, "stale revision-0 APPROVED leaked into revision 1 (D1)"

    # Re-judge in revision 1 (re-emit same handle -> same node_id) -> APPROVED again.
    rev1 = service.store.target_get(tid)["revision"]
    assert rev1 == 1
    service.store.store_prenode(
        label_stem="P", description="d2", content="c2", target=tid, revision=rev1
    )
    rep1 = service.store.upsert_communication(
        kind="report", role_set="calculator-critic", target_id=tid, revision=rev1,
        round=1, payload={"summary": "r1"},
        brief_id=_brief(service, tid, role_set="calculator-critic", round=1),
    )
    service.store.judge_product(
        product_kind="prenode", product_ref="draft:P",
        hash=service.store.prenode_live_hash("draft:P"),
        critic_role_set="calculator-critic", verdict="NOISSUE",
        feedback="f", round=1, target_id=tid, revision=rev1, report_id=rep1["id"],
    )
    assert service.store.is_critic_approved(
        product=Product.prenode(node_id=node_id), critic_role_set="calculator-critic", verdict_threshold="WARNING"
    ) is True


# --- Cross-revision back-link guard ----------------------------------------


def test_c5_guard_raises_on_cross_revision_backlink(project_root: Path) -> None:
    """A report from a different target-revision must not back-link a prenode
    emitted in another revision — the (target_id, revision) guard raises."""
    service = BackendService(project_root)
    service.initialize_project()
    t = service.store.target_create(label="T", deliverables=["thing"], state="draft", actor="human")
    tid = t["id"]
    draft_to_ready.apply(service.store, tid, actor="human")
    _inflight(service, tid)

    # Revision 0: emit a prenode + a revision-0 report.
    service.store.store_prenode(
        label_stem="Q", description="d", content="c", target=tid, revision=0
    )
    b0 = _brief(service, tid, role_set="calculator", round=1)
    r0 = _report(service, tid, b0, role_set="calculator", round=1)

    # Reopen -> revision 1; emit a fresh revision-1 prenode.
    _reopen(service, tid)
    _inflight(service, tid)
    service.store.store_prenode(
        label_stem="R", description="d", content="c", target=tid, revision=1
    )
    # Back-linking the revision-1 prenode to the revision-0 report must raise.
    with pytest.raises(ValidationError, match="revision"):
        service.store.backfill_provenance_report_id(label="draft:R", report_id=r0)


def test_reopen_reemit_report_backlinks_and_gate_sees_prenode(project_root: Path) -> None:
    """The reported Obs-2 defect: a prenode emitted at revision 0, then re-emitted
    in place at revision 1 after a reopen (same owner), must (a) let its revision-1
    report back-link it (the revision guard no longer mismatches — the node's revision
    advanced), and (b) be visible to the revision-1 completion gate."""
    service = BackendService(project_root)
    service.initialize_project()
    t = service.store.target_create(label="T", deliverables=["thing"], state="draft", actor="human")
    tid = t["id"]
    draft_to_ready.apply(service.store, tid, actor="human")
    _inflight(service, tid)

    # Revision 0: emit the prenode (as a real Calculator dispatch does, carrying
    # its loop role_set) + its revision-0 author report/provenance.
    service.store.store_prenode(
        label_stem="P", description="d", content="c",
        target=tid, revision=0, role_set="calculator",
    )
    b0 = _brief(service, tid, role_set="calculator", round=1)
    r0 = _report(service, tid, b0, role_set="calculator", round=1)
    service.store.backfill_provenance_report_id(label="draft:P", report_id=r0)

    # Reopen -> revision 1; the same author re-emits the same handle in place.
    _reopen(service, tid)
    _inflight(service, tid)
    service.store.store_prenode(
        label_stem="P", description="d2", content="c2",
        target=tid, revision=1, role_set="calculator",
    )

    # (a) The revision-1 report back-links without the guard raising (the node's
    #     revision advanced to 1, matching the report). Provenance is write-once, so
    #     this is a no-op that must not raise.
    b1 = _brief(service, tid, role_set="calculator", round=1)
    r1 = _report(service, tid, b1, role_set="calculator", round=1)
    service.store.backfill_provenance_report_id(label="draft:P", report_id=r1)

    # (b) The prenode is visible to the revision-1 completion gate (it filters on
    #     the target's current revision). A stale revision-0 node would be invisible.
    unapproved = service.store.unapproved_products_for_target(
        target_id=tid,
        critic_role_set="calculator-critic",
        verdict_threshold="WARNING",
        revision=service.store.target_get(tid)["revision"],
    )
    assert "draft:P" in unapproved


# --- the repair lane: an already-linked prenode is a no-op, not a refusal (C75)


def test_an_already_linked_prenode_is_a_no_op_across_a_revision_bump(
    project_root: Path,
) -> None:
    """The observed repair-lane failure: a lane on a reopened target dies at
    ``write_report``.

    The back-link is documented one-way idempotent — a prenode already carrying
    a report id keeps it — but the source-of-truth guard ran *ahead* of that
    keep, so a report re-folding artifacts after a revision bump raised on a link
    it was never going to change, failing the whole report after a full round of
    substantive work. The guard now runs only when there is a new attribution to
    refuse.
    """
    service = BackendService(project_root)
    service.initialize_project()
    t = service.store.target_create(
        label="T", deliverables=["thing"], state="draft", actor="human"
    )
    tid = t["id"]
    draft_to_ready.apply(service.store, tid, actor="human")
    _inflight(service, tid)

    service.store.store_prenode(
        label_stem="P", description="d", content="c",
        target=tid, revision=0, role_set="calculator",
    )
    b0 = _brief(service, tid, role_set="calculator", round=1)
    r0 = _report(service, tid, b0, role_set="calculator", round=1)
    assert service.store.backfill_provenance_report_id(label="draft:P", report_id=r0) is True

    # Reopen -> revision 1. The prenode stays at revision 0 (nothing re-emitted
    # it), so its revision and the new report's disagree.
    _reopen(service, tid)
    _inflight(service, tid)
    b1 = _brief(service, tid, role_set="calculator", round=1)
    r1 = _report(service, tid, b1, role_set="calculator", round=1)

    # No raise, and the original attribution is preserved rather than overwritten.
    assert service.store.backfill_provenance_report_id(label="draft:P", report_id=r1) is False
    with service.store._connect() as conn:
        linked = conn.execute(
            "SELECT provenance_report_id FROM nodes WHERE label = 'draft:P'"
        ).fetchone()["provenance_report_id"]
    assert linked == r0


def test_a_genuinely_new_cross_revision_link_still_refuses_and_names_the_recovery(
    project_root: Path,
) -> None:
    """The other side of the same move: an unlinked prenode whose revision does
    not match its report is a stale active-brief binding, and still refuses. The
    message carries the operative recovery."""
    service = BackendService(project_root)
    service.initialize_project()
    t = service.store.target_create(
        label="T", deliverables=["thing"], state="draft", actor="human"
    )
    tid = t["id"]
    draft_to_ready.apply(service.store, tid, actor="human")
    _inflight(service, tid)
    service.store.store_prenode(
        label_stem="P", description="d", content="c",
        target=tid, revision=0, role_set="calculator",
    )

    _reopen(service, tid)
    _inflight(service, tid)
    b1 = _brief(service, tid, role_set="calculator", round=1)
    r1 = _report(service, tid, b1, role_set="calculator", round=1)

    with pytest.raises(ValidationError) as exc:
        service.store.backfill_provenance_report_id(label="draft:P", report_id=r1)
    message = str(exc.value)
    assert "cross-revision back-link" in message
    assert "re-dispatch under the current revision with fresh handles" in message


def test_approval_is_revision_scoped_and_clears_on_a_bump(project_root: Path) -> None:
    """The expectation the repair-lane contract rests on (`principles.md`:
    "approval is scoped to a target-revision"): a bump un-approves, whether the
    prenode is left behind at the old revision or carried into the new one by a
    same-owner re-emission. The judgment rows survive as history."""
    service = BackendService(project_root)
    service.initialize_project()
    t = service.store.target_create(
        label="T", deliverables=["thing"], state="draft", actor="human"
    )
    tid = t["id"]
    draft_to_ready.apply(service.store, tid, actor="human")
    _inflight(service, tid)
    service.store.store_prenode(
        label_stem="P", description="d", content="c",
        target=tid, revision=0, role_set="calculator",
    )
    with service.store._connect() as conn:
        node_id = conn.execute(
            "SELECT node_id FROM nodes WHERE label = 'draft:P'"
        ).fetchone()["node_id"]

    def approved() -> bool:
        return service.store.is_critic_approved(
        product=Product.prenode(node_id=node_id),
            critic_role_set="calculator-critic",
            verdict_threshold="WARNING",
        )

    service.store.judge_product(
        product_kind="prenode", product_ref="draft:P",
        hash=service.store.prenode_live_hash("draft:P"),
        critic_role_set="calculator-critic",
        verdict="NOISSUE", feedback="ok", round=0, target_id=tid, revision=0,
    )
    closing = _report(
        service,
        tid,
        _brief(service, tid, role_set="calculator-critic", round=0),
        role_set="calculator-critic",
        round=0,
    )
    service.store.close_round_judgments(
        critic_role_set="calculator-critic", round=0,
        target_id=tid, report_id=closing, revision=0,
    )
    assert approved() is True

    _reopen(service, tid)
    _inflight(service, tid)
    # Left behind at revision 0: un-approved, because the scope is the target's
    # current revision.
    assert approved() is False

    # Carried forward by a same-owner re-emission: still un-approved — the
    # revision advances with the node, and the judgment stayed at revision 0.
    service.store.store_prenode(
        label_stem="P", description="d2", content="c2",
        target=tid, revision=1, role_set="calculator",
    )
    assert approved() is False

    with service.store._connect() as conn:
        rows = conn.execute("SELECT revision FROM product_judgments").fetchall()
    assert [row["revision"] for row in rows] == [0]


# --- reopen from INFLIGHT: a stale unreported brief must not wedge the new attempt


def test_reopen_from_inflight_orphaned_brief_does_not_block_new_attempt(
    project_root: Path,
) -> None:
    """A failed-dispatch revert plus a bumping edit leaves the prior attempt's
    brief open and unreported (the subagent never reported). That stale brief
    must not count as an open loop on the new attempt: the new attempt must
    still complete and ``mid_dispatch`` must clear. Regression for the
    open-brief scans that enumerated briefs across all revisions."""
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    t = service.store.target_create(label="T", deliverables=["thing"], state="draft", actor="human")
    tid = t["id"]
    draft_to_ready.apply(service.store, tid, actor="human")
    _inflight(service, tid)

    # Revision 0: a brief is written but the subagent never reports (work abandoned).
    b0 = _brief(service, tid, role_set="calculator", round=1)

    # The dispatch is declared dead, then a plan change bumps to revision 1. A
    # prenode keeps the revision worked, so the revert abandons nothing and b0
    # is left behind at revision 0 exactly as before.
    service.store.store_prenode(
        label_stem="ORPHAN", description="d", content="c", target=tid, revision=0
    )
    inflight_to_ready.apply(service.store, tid, actor="human")
    service.store.target_update(tid, actor="human", deliverables=["reworked"])
    assert service.store.target_get(tid)["revision"] == 1
    _inflight(service, tid)

    # Revision 1: a clean loop with its own brief + closing report, concluded
    # in review.
    b1 = _brief(service, tid, role_set="calculator", round=1)
    _report(service, tid, b1, role_set="calculator", round=1)
    critic_b1 = _close_critic(service, tid, round=1)

    # The orphaned rev-0 brief must NOT make the target look mid-dispatch or block
    # completion on the current attempt.
    assert b0 != b1
    assert service.open_brief_role_sets(tid) == set(), (
        "stale prior-revision brief leaked into open_brief_role_sets"
    )
    result = service.on_subagent_stop(target_id=tid, brief_id=critic_b1)
    assert result["transitioned"] is True, result
    assert result["new_state"] == "completed"
    assert service.store.target_get(tid)["state"] == "completed"


def test_subagent_stop_composite_envelope_resolves_current_revision_brief(
    project_root: Path,
) -> None:
    """The ``(target_id, role_set, round)`` stop envelope must resolve the
    CURRENT revision's brief, not a prior attempt's brief that reused the round
    number. Regression for the composite-resolver path."""
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    t = service.store.target_create(label="T", deliverables=["thing"], state="draft", actor="human")
    tid = t["id"]
    draft_to_ready.apply(service.store, tid, actor="human")
    _inflight(service, tid)

    # Revision 0: brief round 1, no report (abandoned), then reopen.
    _brief(service, tid, role_set="calculator", round=1)
    inflight_to_ready.apply(service.store, tid, actor="human")
    _inflight(service, tid)

    # Revision 1: brief round 1 (reused number) + its closing report, then the
    # loop concludes in review.
    b1 = _brief(service, tid, role_set="calculator", round=1)
    _report(service, tid, b1, role_set="calculator", round=1)
    _close_critic(service, tid, round=1)

    # Composite envelope (no brief_id) must resolve the rev-1 critic brief and
    # complete.
    result = service.on_subagent_stop(
        target_id=tid, role_set="calculator-critic", round=1
    )
    assert result["transitioned"] is True, result
    assert result["new_state"] == "completed"


def _approved_revision_then_rework(service: BackendService) -> tuple[str, str]:
    """Revision 0 worked, approved and completed on its Critic's own stop, then
    reworked through one-off instructions: a bumping edit that leaves what the
    Critic judged as it was. Returns the target id and the revision-0 Critic's
    brief id; that Critic's session is ``critic-rev0``."""
    t = service.store.target_create(label="T", deliverables=["thing"], state="draft", actor="human")
    tid = t["id"]
    draft_to_ready.apply(service.store, tid, actor="human")
    _inflight(service, tid)
    b0 = _brief(service, tid, role_set="calculator", round=0)
    _report(service, tid, b0, role_set="calculator", round=0)
    critic_b0 = _close_critic(service, tid, round=0)
    service.set_active_brief(
        service.store.get_communication(critic_b0), subagent_session_id="critic-rev0"
    )
    assert service.on_subagent_stop(subagent_session_id="critic-rev0")["new_state"] == "completed"

    service.store.target_update(tid, actor="human", one_off_instructions=["be terse"])
    row = service.store.target_get(tid)
    assert (row["revision"], row["state"]) == (1, "ready")
    _inflight(service, tid)
    b1 = _brief(service, tid, role_set="calculator", round=0)
    _report(service, tid, b1, role_set="calculator", round=0)
    return tid, critic_b0


def test_a_prior_revision_critic_stop_does_not_complete_a_rejected_rework(
    project_root: Path,
) -> None:
    """The revision-0 Critic's session ends a turn again while the rework's own
    Critic has rejected a product. The stop names the revision-0 brief, whose
    report and approvals are revision 0's; the verdict is the rework's."""
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    tid, critic_b0 = _approved_revision_then_rework(service)

    service.store.store_prenode(
        label_stem="NEW", description="d", content="c",
        target=tid, revision=1, role_set="calculator",
    )
    critic_b1 = _brief(service, tid, role_set="calculator-critic", round=0)
    service.store.judge_product(
        product_kind="prenode", product_ref="draft:NEW",
        hash=service.store.prenode_live_hash("draft:NEW"),
        critic_role_set="calculator-critic", verdict="FATAL",
        feedback="wrong sign", round=0, target_id=tid, revision=1,
    )
    report_id = _report(service, tid, critic_b1, role_set="calculator-critic", round=0)
    service.store.close_round_judgments(
        critic_role_set="calculator-critic", round=0, target_id=tid,
        revision=1, report_id=report_id,
    )

    for envelope in ({"subagent_session_id": "critic-rev0"}, {"brief_id": critic_b0}):
        result = service.on_subagent_stop(**envelope)
        assert result["transitioned"] is False, result
        assert "has not approved every product" in result["reason"], result
    assert service.store.target_get(tid)["state"] == "inflight"


def test_a_prior_revision_critic_stop_does_not_complete_an_incomplete_rework(
    project_root: Path,
) -> None:
    """The same stop while the rework's Critic has left its report incomplete."""
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    tid, critic_b0 = _approved_revision_then_rework(service)

    critic_b1 = _brief(service, tid, role_set="calculator-critic", round=0)
    _report(service, tid, critic_b1, role_set="calculator-critic", round=0, incomplete=True)

    for envelope in ({"subagent_session_id": "critic-rev0"}, {"brief_id": critic_b0}):
        result = service.on_subagent_stop(**envelope)
        assert result["transitioned"] is False, result
        assert result["reason"] == "the closing report is incomplete", result
    assert service.store.target_get(tid)["state"] == "inflight"


# --- reader-class boundary: enumerating vs FK-correlated reads --------------


def test_revision_read_surface_boundary_after_completed_prior_revision(
    project_root: Path,
) -> None:
    """Lock both directions of the comms-layer target-revision-boundary surface
    after a *completed* prior revision (PRENODE-OWNERSHIP-1 reader-class fix).

    The existing reopen tests use a report-less orphan, so they pass even if the
    FK-correlated reads were wrongly revision-scoped. This one closes a full rev-0
    loop (brief **and** report) before the reopen, so the prior revision carries a
    real (brief, report) pair, then asserts:

    - the **enumerating** reads (current_target_revision_briefs/reports,
      open_brief_role_sets, _target_has_open_briefs, _target_has_closed_brief,
      latest-report) see only the current (rev-1) revision; and
    - the **FK-correlated** read (_report_for_brief) stays revision-agnostic — it
      still resolves the rev-0 brief's own rev-0 report, proving the split's
      brief-branch was not over-scoped.
    """
    service = BackendService(project_root)
    service.initialize_project()
    t = service.store.target_create(label="T", deliverables=["thing"], state="draft", actor="human")
    tid = t["id"]
    draft_to_ready.apply(service.store, tid, actor="human")
    _inflight(service, tid)

    # Revision 0: a full closed loop — brief + its closing report.
    b0 = _brief(service, tid, role_set="calculator", round=1)
    r0 = _report(service, tid, b0, role_set="calculator", round=1)

    _reopen(service, tid)
    assert service.store.target_get(tid)["revision"] == 1
    _inflight(service, tid)

    # Revision 1: another full closed loop.
    b1 = _brief(service, tid, role_set="calculator", round=1)
    r1 = _report(service, tid, b1, role_set="calculator", round=1)
    assert b0 != b1 and r0 != r1

    # Enumerating reads: current revision only (rev-1), not the rev-0 pair.
    assert [b["id"] for b in service.current_target_revision_briefs(tid)] == [b1]
    assert [r["id"] for r in service.current_target_revision_reports(tid)] == [r1]
    assert service._latest_current_target_revision_report(tid)["id"] == r1
    # rev-1 loop is closed (report present), so no open briefs / role-sets.
    assert service.open_brief_role_sets(tid) == set()
    assert service._target_has_open_briefs(tid, exclude=None) is False
    assert service._target_has_closed_brief(tid) is True

    # FK-correlated read: revision-agnostic. Each brief resolves its OWN report,
    # including the prior revision's — proving the brief-branch is not scoped.
    rev0_brief = service.store.get_communication(b0)
    rev1_brief = service.store.get_communication(b1)
    assert service._report_for_brief(rev0_brief)["id"] == r0
    assert service._report_for_brief(rev1_brief)["id"] == r1
    # The dispatcher agrees: brief given -> FK read; no brief -> current-revision.
    assert service._closing_report(tid, rev0_brief)["id"] == r0
    assert service._closing_report(tid, None)["id"] == r1


def test_resolve_author_report_id_scoped_to_current_revision(
    project_root: Path,
) -> None:
    """resolve_author_report_id returns the current revision's author report, not a
    stale prior-revision one (the called-out cross-revision fix, symmetric with the
    node-side guard).

    A Calculator-Critic critic pairs with the Calculator author. After a reopen,
    backfilling the critic brief's author_report_id must resolve the rev-1 author
    report, never the rev-0 one preserved from the prior revision.
    """
    service = BackendService(project_root)
    service.initialize_project()
    # Staff + compose a Calculator so calculator / calculator-critic resolve
    # against the running composition (role_sets_same_loop reads the manifest).
    compose_staffing(service, "calculator")
    t = service.store.target_create(label="T", deliverables=["thing"], state="draft", actor="human")
    tid = t["id"]
    draft_to_ready.apply(service.store, tid, actor="human")
    _inflight(service, tid)

    # Revision 0: author report present.
    b0 = _brief(service, tid, role_set="calculator", round=1)
    r0 = _report(service, tid, b0, role_set="calculator", round=1)

    _reopen(service, tid)
    _inflight(service, tid)

    # Revision 1: a fresh author report.
    b1 = _brief(service, tid, role_set="calculator", round=1)
    r1 = _report(service, tid, b1, role_set="calculator", round=1)
    assert r0 != r1

    # The critic backfill resolves the rev-1 author report, not the stale rev-0.
    resolved = service.resolve_author_report_id("calculator-critic", tid)
    assert resolved == r1
