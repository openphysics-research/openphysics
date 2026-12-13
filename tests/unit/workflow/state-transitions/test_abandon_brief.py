"""The failed-dispatch revert abandons a workless revision's open brief.

`inflight → ready` declares a dispatch dead. Under the unified revision model it
no longer bumps, so without something else the revision's pinned brief would
freeze the loop slot forever: the pin-gate refuses a rewrite, and there is no
fresh `(target_id, revision)` key to write a corrected brief under.

So the revert marks that brief **abandoned** when the revision produced no work —
in the same transaction, so a report landing concurrently cannot race the
decision. The row survives verbatim as the record of what the failed dispatch was
told; every loop derivation reads it, and anything later attached to it, as
absent. With produced work standing, nothing is abandoned: the loop has real
rounds behind it and continues by re-use or the next round.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ConflictError, ValidationError
from openphysics.service import BackendService
from openphysics.store.product_judgments import Product
from openphysics.store.communications import brief_payload_is_abandoned
from openphysics.workflow.transitions import (
    draft_to_ready,
    inflight_to_completed,
    queued_to_inflight,
    ready_to_queued,
)


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    return service


def _inflight_target(service: BackendService, label: str = "T") -> str:
    target = service.store.target_create(
        label=label, deliverables=["d"], state="draft", active=False, actor="human"
    )
    tid = target["id"]
    draft_to_ready.apply(service.store, tid, actor="human")
    ready_to_queued.apply(service.store, tid, actor="system")
    queued_to_inflight.apply(service.store, tid, actor="system")
    return tid


def _brief(
    service: BackendService,
    tid: str,
    *,
    role_set: str = "calculator",
    round: int = 0,
    pinned: bool = True,
) -> dict:
    row = service.store.upsert_communication(
        kind="brief",
        role_set=role_set,
        target_id=tid,
        revision=service.store.target_get(tid)["revision"],
        round=round,
        payload={"objective": f"{role_set} r{round}"},
    )
    if pinned:
        # What a subagent's `comm.get_brief` does: resolving the checklist onto
        # the payload is what freezes the slot.
        service.store.set_brief_resolved_checklists(
            row["id"], success_criteria=["derive it"], failure_modes=[]
        )
    return row


def _report(
    service: BackendService,
    tid: str,
    brief_id: str,
    *,
    role_set: str = "calculator",
    round: int = 0,
    **flags,
) -> dict:
    return service.store.upsert_communication(
        kind="report",
        role_set=role_set,
        target_id=tid,
        revision=service.store.target_get(tid)["revision"],
        round=round,
        brief_id=brief_id,
        payload={"summary": f"{role_set} r{round}", **flags},
    )


def _pass_target_completion(
    service: BackendService, tid: str, *, round: int = 0,
    critic_role_set: str = "calculator-critic",
) -> None:
    """The Critic's whole-work verdict, closed by its round's report.

    A target completes only when the target-completion verdict counts and
    passes, so a loop driven through the store casts it like any product
    verdict.
    """
    revision = service.store.target_get(tid)["revision"]
    service.store.judge_product(
        product_kind="target_completion",
        product_ref=tid,
        hash=service.store.live_product_hash(
            Product(kind="target_completion", ref=tid)
        ),
        critic_role_set=critic_role_set,
        verdict="NOISSUE",
        feedback="the deliverables are met",
        round=round,
        target_id=tid,
        revision=revision,
    )


def _revert(service: BackendService, tid: str, reason: str = "session lost") -> dict:
    return service.target_transition(
        tid, to_state="ready", actor="agent", reason=reason
    )


def _is_abandoned(service: BackendService, brief_id: str) -> bool:
    return brief_payload_is_abandoned(
        service.store.get_communication(brief_id)["payload"]
    )


# ---- the marker itself ------------------------------------------------------


def test_a_workless_revert_abandons_the_open_brief(project_root: Path) -> None:
    service = _service(project_root)
    tid = _inflight_target(service)
    brief = _brief(service, tid)

    _revert(service, tid)

    row = service.store.get_communication(brief["id"])
    assert row["payload"]["abandoned_at"]
    assert row["payload"]["abandoned_by"] == "agent"
    assert row["payload"]["abandon_reason"] == "session lost"
    # The record survives verbatim: what the dispatch was told is still readable.
    assert row["payload"]["objective"] == "calculator r0"


def test_the_slot_takes_a_corrected_brief_as_a_fresh_row(project_root: Path) -> None:
    """The pin-gate refuses to re-author a frozen brief. Abandoning it is what
    frees the slot — the lookup skips abandoned rows, so the corrected brief
    INSERTs beside it instead of raising."""
    service = _service(project_root)
    tid = _inflight_target(service)
    first = _brief(service, tid)
    with pytest.raises(ValidationError, match="frozen"):
        _brief(service, tid, pinned=False)

    _revert(service, tid)
    corrected = _brief(service, tid, pinned=False)

    assert corrected["id"] != first["id"]
    assert _is_abandoned(service, first["id"])
    assert not _is_abandoned(service, corrected["id"])


def test_a_revert_with_produced_work_abandons_nothing(project_root: Path) -> None:
    """Real rounds stand behind this loop: the brief stays frozen and the loop
    continues by re-use or the next round."""
    service = _service(project_root)
    tid = _inflight_target(service)
    closed = _brief(service, tid, round=0)
    _report(service, tid, closed["id"], round=0)
    open_brief = _brief(service, tid, role_set="calculator-critic", round=0)

    _revert(service, tid)

    assert not _is_abandoned(service, open_brief["id"])


def test_a_reported_brief_is_never_abandoned(project_root: Path) -> None:
    """A reported brief is the record of a round that happened."""
    service = _service(project_root)
    tid = _inflight_target(service)
    brief = _brief(service, tid)
    _report(service, tid, brief["id"])

    _revert(service, tid)

    assert not _is_abandoned(service, brief["id"])


def test_the_revert_leaves_the_revision_and_its_judgments_alone(
    project_root: Path, make_curatable
) -> None:
    """OSD-1: the revert lost its bump, so nothing it does can withdraw an
    approval. The round-3 scenario, pinned explicitly: a loop with an APPROVED
    prenode standing reverts without touching the revision or the derivation."""
    service = _service(project_root)
    target = service.store.target_create(
        label="Approved loop", deliverables=["d"], actor="human"
    )
    tid = target["id"]
    draft = service.store.store_prenode(
        label_stem="s_channel_integral",
        description="s-channel loop integral",
        content="I(s) at one loop",
        target=tid,
        revision=0,
        role_set="calculator",
    )
    # Approves the prenode and completes the target on the way.
    make_curatable(service.store, draft.draft.draft_handle)
    approved_before = service.store.open_prenode_approval_rows_for_target(
        target_id=tid, critic_role_set="calculator-critic",
        verdict_threshold="WARNING", revision=0,
    )
    assert [row["approved"] for row in approved_before] == [True]

    # Another round is dispatched against the same revision, and dies.
    service.resume_target(tid, reason="one more round")
    ready_to_queued.apply(service.store, tid, actor="system")
    queued_to_inflight.apply(service.store, tid, actor="system")
    doomed = _brief(service, tid, role_set="calculator", round=3)

    reverted = _revert(service, tid)

    assert reverted["revision"] == 0
    assert "revision_warning" not in reverted
    assert service.store.open_prenode_approval_rows_for_target(
        target_id=tid, critic_role_set="calculator-critic",
        verdict_threshold="WARNING", revision=0,
    ) == approved_before
    # A prenode is produced work, so this revision's brief is not abandoned.
    assert not _is_abandoned(service, doomed["id"])


# ---- the derivations --------------------------------------------------------


def test_the_loop_derivations_read_abandoned_lineage_as_absent(
    project_root: Path,
) -> None:
    service = _service(project_root)
    tid = _inflight_target(service)
    brief = _brief(service, tid)
    assert service.open_brief_role_sets(tid) == {"calculator"}

    _revert(service, tid)

    assert service.open_brief_role_sets(tid) == set()
    assert service._target_has_open_briefs(tid, exclude=None) is False
    assert service.current_target_revision_briefs(tid) == []
    assert service._report_for_brief(service.store.get_communication(brief["id"])) is None


def test_mid_dispatch_clears_when_the_dispatch_is_declared_dead(
    project_root: Path,
) -> None:
    service = _service(project_root)
    tid = _inflight_target(service)
    service.store.set_target_active(tid, active=True, actor="human")
    _brief(service, tid)
    rows = service._dispatch_state_per_target([], verdict_threshold="WARNING")
    assert next(r for r in rows if r["target_id"] == tid)["mid_dispatch"] is True

    _revert(service, tid)

    rows = service._dispatch_state_per_target([], verdict_threshold="WARNING")
    assert next(r for r in rows if r["target_id"] == tid)["mid_dispatch"] is False


def test_a_corrected_redispatch_draws_no_one_loop_rejection(
    project_root: Path,
) -> None:
    """`comm.write_brief`'s one-adversarial-loop-per-target guard reads the open
    brief set. An abandoned brief must not hold that slot, or the corrected
    dispatch is rejected as a second loop."""
    service = _service(project_root)
    tid = _inflight_target(service)
    _brief(service, tid, role_set="calculator")
    _revert(service, tid)

    # A different author role-set: only rejected if the abandoned brief still
    # occupies the loop slot.
    assert service.open_brief_role_sets(tid) == set()
    corrected = _brief(service, tid, role_set="writer", pinned=False)
    assert service.open_brief_role_sets(tid) == {"writer"}
    assert corrected["id"]


def test_a_target_with_an_abandoned_brief_completes_on_its_next_clean_round(
    project_root: Path,
) -> None:
    """The completion gate's open-brief check must skip abandoned rows, or the
    target can never complete again."""
    service = _service(project_root)
    tid = _inflight_target(service)
    _brief(service, tid)
    _revert(service, tid)

    # The corrected loop runs and closes cleanly.
    ready_to_queued.apply(service.store, tid, actor="system")
    queued_to_inflight.apply(service.store, tid, actor="system")
    author = _brief(service, tid, role_set="calculator", round=0, pinned=False)
    _report(service, tid, author["id"], role_set="calculator", round=0)
    critic = _brief(service, tid, role_set="calculator-critic", round=0, pinned=False)
    _pass_target_completion(service, tid)
    critic_report = _report(
        service, tid, critic["id"], role_set="calculator-critic", round=0
    )
    service.store.close_round_judgments(
        critic_role_set="calculator-critic", round=0, target_id=tid,
        revision=service.store.target_get(tid)["revision"],
        report_id=critic_report["id"],
    )

    verdict, reason, _ = service._terminal_verdict_for_target(tid, None)
    assert verdict == "completed", reason


def test_the_round_split_ignores_an_abandoned_dispatchs_report(
    project_root: Path,
) -> None:
    service = _service(project_root)
    tid = _inflight_target(service)
    brief = _brief(service, tid, role_set="calculator", round=3)
    _revert(service, tid)
    _report(service, tid, brief["id"], role_set="calculator", round=3)

    latest_round_by_role, _flags = service._loop_round_split(tid)
    assert latest_round_by_role == {}


# ---- the zombie -------------------------------------------------------------


def test_a_zombie_stop_envelope_neither_completes_nor_blocks(
    project_root: Path,
) -> None:
    """The literal scenario the marker exists for: the dispatch was declared
    dead, then its subagent surfaced and reported."""
    service = _service(project_root)
    tid = _inflight_target(service)
    brief = _brief(service, tid)
    _revert(service, tid)
    _report(service, tid, brief["id"], blocked=True, blocked_on="a late blocker")

    outcome = service.on_subagent_stop(brief_id=brief["id"], target_id=tid)

    assert outcome["transitioned"] is False
    assert service.store.target_get(tid)["state"] == "ready"


def test_a_zombie_report_never_enters_the_act_now_slices(
    project_root: Path,
) -> None:
    service = _service(project_root)
    tid = _inflight_target(service)
    brief = _brief(service, tid)
    _revert(service, tid)
    _report(service, tid, brief["id"], blocked=True, blocked_on="late")
    incomplete_brief = _brief(service, tid, role_set="writer", pinned=False)
    service.target_transition(tid, to_state="draft", actor="human")

    assert service.store.list_recent_blockers() == []
    assert incomplete_brief["id"]


def test_a_zombie_incomplete_report_never_enters_the_warning_slice(
    project_root: Path,
) -> None:
    service = _service(project_root)
    tid = _inflight_target(service)
    brief = _brief(service, tid)
    _revert(service, tid)
    _report(service, tid, brief["id"], incomplete=True)

    assert service.store.list_recent_incomplete_warnings() == []


def test_fetch_after_retirement_neither_binds_nor_pins(project_root: Path) -> None:
    from openphysics.mcp import comm_tools

    service = _service(project_root)
    tid = _inflight_target(service)
    brief = _brief(service, tid, pinned=False)
    _revert(service, tid)

    with pytest.raises(ValidationError, match="abandoned"):
        comm_tools.get_brief(service, brief_id=brief["id"], subagent_session_id="late")

    assert service.get_active_brief("late") is None
    assert "resolved_success_criteria" not in service.store.get_communication(brief["id"])["payload"]


def test_search_and_get_report_annotate_abandoned_lineage(
    project_root: Path,
) -> None:
    """History surfaces still serve the lineage: the record of a failed dispatch
    is exactly what a reader searching the trail wants to find."""
    service = _service(project_root)
    tid = _inflight_target(service)
    brief = _brief(service, tid)
    _revert(service, tid)
    report = _report(service, tid, brief["id"])

    rows = service.store.search_communications(target_id=tid)
    by_id = {row["id"]: row for row in rows}
    assert by_id[brief["id"]]["abandoned_lineage"] is True
    assert by_id[report["id"]]["abandoned_lineage"] is True
    assert service.store.get_communication(report["id"])["abandoned_lineage"] is True
    assert "[abandoned dispatch]" in service.formatting.format_comm_get_report(
        service.store.get_communication(report["id"])
    )


# ---- the store-layer guard --------------------------------------------------


def test_curation_in_flight_reads_through_the_shared_filter(
    project_root: Path, make_curatable
) -> None:
    """The bump guard's open-Curator-brief scan runs inside an open write
    transaction on raw SQL. Routed through the shared filtered read, defensively:
    the contract promises this condition is transient, and a hand-rolled scan
    that missed the marker would hold a target frozen forever."""
    service = _service(project_root)
    store = service.store
    target = store.target_create(label="Curating", deliverables=["d"])
    tid = target["id"]
    draft = store.store_prenode(
        label_stem="s_channel_integral",
        description="d",
        content="c",
        target=tid,
        revision=0,
        role_set="calculator",
    )
    make_curatable(store, draft.draft.draft_handle)
    curator = store.upsert_communication(
        kind="brief", role_set="curator", target_id=tid, revision=0,
        payload={"objective": "promote"},
    )
    with pytest.raises(ConflictError, match="Curator dispatch is in flight"):
        store.target_update(tid, deliverables=["reworked"])

    with store._write_transaction() as conn:
        store.abandon_open_briefs_in_conn(
            conn, tid, actor="human", reason="curator died", now="2026-09-03T00:00:00Z"
        )

    assert _is_abandoned(service, curator["id"])
    store.target_update(tid, deliverables=["reworked"])
    assert store.target_get(tid)["revision"] == 1


# ---- the superseded-report pointer -----------------------------------------


def test_a_corrected_redispatch_still_gets_the_superseded_report_pointer(
    project_root: Path,
) -> None:
    """The pointer picks the earliest brief of the bumped revision. An abandoned
    round-0 brief must not take that slot from the corrected re-dispatch that
    replaced it, or the new loop silently loses the prior revision's findings."""
    service = _service(project_root)
    tid = _inflight_target(service)
    first_brief = _brief(service, tid, round=0)
    closing = _report(service, tid, first_brief["id"], round=0)

    # A plan change: the loop is stopped first (the edit is refused while a
    # dispatch is in motion), then the edit bumps to revision 1.
    _revert(service, tid, reason="the plan changed")
    service.target_update(tid, actor="human", deliverables=["reworked"])
    assert service.store.target_get(tid)["revision"] == 1

    ready_to_queued.apply(service.store, tid, actor="system")
    queued_to_inflight.apply(service.store, tid, actor="system")
    doomed = _brief(service, tid, round=0)
    _revert(service, tid)
    corrected = _brief(service, tid, round=0, pinned=False)

    assert _is_abandoned(service, doomed["id"])
    assert service.store.superseded_revision_report_id(
        brief_id=corrected["id"], target_id=tid, revision=1
    ) == closing["id"]
    # The abandoned row is not the revision's first brief for this purpose.
    assert service.store.superseded_revision_report_id(
        brief_id=doomed["id"], target_id=tid, revision=1
    ) is None


# ---- re-use, the other recovery --------------------------------------------


def test_a_respawned_subagent_re_reads_a_pinned_brief_and_its_report_correlates(
    project_root: Path,
) -> None:
    """OSD-1's grounds: a failed dispatch never needed a rewrite. `comm.get_brief`
    is built for repeat reads, and the binding keys on the subagent session, so a
    fresh subagent against the same `brief_id` binds cleanly."""
    from openphysics.mcp import comm_tools

    service = _service(project_root)
    tid = _inflight_target(service)
    brief = _brief(service, tid, pinned=False)

    first = comm_tools.get_brief(
        service, brief_id=brief["id"], subagent_session_id="session-1"
    )
    second = comm_tools.get_brief(
        service, brief_id=brief["id"], subagent_session_id="session-2"
    )

    assert "This brief was abandoned" not in second
    assert first.splitlines()[0] == "Brief:"
    report = _report(service, tid, brief["id"])
    assert service._report_for_brief(service.store.get_communication(brief["id"]))[
        "id"
    ] == report["id"]


def test_completion_is_still_reachable_after_a_re_used_brief(
    project_root: Path,
) -> None:
    """The re-use path must not leave the target stuck: the same brief closes."""
    service = _service(project_root)
    tid = _inflight_target(service)
    author = _brief(service, tid, role_set="calculator", round=0)
    _report(service, tid, author["id"], role_set="calculator", round=0)
    critic = _brief(service, tid, role_set="calculator-critic", round=0)
    _pass_target_completion(service, tid)
    critic_report = _report(
        service, tid, critic["id"], role_set="calculator-critic", round=0
    )
    service.store.close_round_judgments(
        critic_role_set="calculator-critic", round=0, target_id=tid,
        revision=service.store.target_get(tid)["revision"],
        report_id=critic_report["id"],
    )

    verdict, reason, _ = service._terminal_verdict_for_target(tid, None)
    assert verdict == "completed", reason
    inflight_to_completed.apply(service.store, tid, actor="system")
    assert service.store.target_get(tid)["state"] == "completed"


# ---- the produced-work test itself reads abandoned lineage as absent --------
#
# The invariant the contract states — "every loop derivation reads abandoned
# lineage as absent" — has to hold for the *work* test too, not only for the
# brief and round reads. A zombie report is a `kind != 'brief'` row carrying the
# current revision, so an unfiltered probe counts it as produced work and every
# consequence of "this revision produced something" follows from a run that
# never happened.


def _zombie_report_on_an_abandoned_brief(service: BackendService) -> tuple[str, dict]:
    """A target whose only communications are one abandoned brief and the late
    report its zombie subagent wrote against it."""
    tid = _inflight_target(service)
    brief = _brief(service, tid)
    _revert(service, tid)
    report = _report(service, tid, brief["id"], round=0)
    assert _is_abandoned(service, brief["id"])
    return tid, report


def test_a_zombie_report_is_not_produced_work(project_root: Path) -> None:
    """The gate must read apply/reapprove, not stage. Staging here reintroduces
    exactly the papercut the workless-edit path exists to close: the user is
    offered a gate item for work that was never produced."""
    service = _service(project_root)
    tid, _report_row = _zombie_report_on_an_abandoned_brief(service)

    gate = service.store.target_update_gate(
        tid,
        ignore_role_sets=service._analyst_role_set_keys(),
        deliverables=["reworked"],
    )

    assert gate == "reapprove"
    result = service.target_update(tid, actor="agent", deliverables=["reworked"])
    assert result["revision"] == 0
    assert "revision_warning" not in result
    assert result.get("staged_pending_edit") is None
    assert result["state"] == "draft"


def test_the_stranded_inventory_does_not_cite_abandoned_rows(
    project_root: Path,
) -> None:
    """The warning's payload is what the reader must go resolve. Naming a
    declared-dead dispatch's brief and report as superseded work sends them
    after a run that produced nothing."""
    service = _service(project_root)
    tid, _report_row = _zombie_report_on_an_abandoned_brief(service)

    with service.store._connect() as conn:
        assert service.store.stranded_work_summary_in_conn(conn, tid) == ""


def test_a_second_workless_dispatch_still_abandons_after_a_zombie_report(
    project_root: Path,
) -> None:
    """The abandon trigger reads the same predicate. Once a zombie report counts
    as work, the next genuinely-workless dispatch can never be declared dead —
    the failure compounds instead of clearing."""
    service = _service(project_root)
    tid, _report_row = _zombie_report_on_an_abandoned_brief(service)

    ready_to_queued.apply(service.store, tid, actor="system")
    queued_to_inflight.apply(service.store, tid, actor="system")
    second = _brief(service, tid, round=1)
    _revert(service, tid, reason="dead again")

    assert _is_abandoned(service, second["id"])


def test_the_reopened_marker_ignores_a_zombies_report(project_root: Path) -> None:
    """`_target_has_prior_report` feeds the `[reopened]` marker, which promises
    the continuation round has prior work to build on. A zombie's report is not
    that work."""
    service = _service(project_root)
    tid, _report_row = _zombie_report_on_an_abandoned_brief(service)

    assert service._target_has_prior_report(tid) is False


# ---- the Analyst exemption on a genuinely queued target ---------------------


def test_a_queued_target_with_an_open_analyst_brief_takes_the_edit(
    project_root: Path,
) -> None:
    """The standard opening move, end to end: the Assistant dispatches an
    Analyst to plan the target, the reconciler queues it, and the returned plan
    is written back with `target.update_target`. An open Analyst brief asks
    *about* a target rather than working it, so it is not a dispatch in motion —
    pinned here on a real `queued` target, which is where the papercut fired."""
    service = _service(project_root)
    tid = service.store.target_create(
        label="Plan me", deliverables=["d"], state="draft", active=False, actor="human"
    )["id"]
    draft_to_ready.apply(service.store, tid, actor="human")
    ready_to_queued.apply(service.store, tid, actor="system")
    analyst = _brief(service, tid, role_set="analyst", round=0)
    assert service.store.target_get(tid)["state"] == "queued"
    # Open and unreported: the shape that reads as a live dispatch for any other
    # role-set.
    assert service.store.get_communication(analyst["id"])["payload"]
    assert service.open_brief_role_sets(tid) == set()

    result = service.target_update(
        tid, actor="agent", suggested_stages=["- [ ] the Analyst's plan"]
    )

    assert result["suggested_stages"] == ["- [ ] the Analyst's plan"]
    assert result["revision"] == 0
    assert result["demoted_from"] == "queued"


def test_a_queued_target_with_an_open_author_brief_still_refuses(
    project_root: Path,
) -> None:
    """The other side of the exemption: a real loop's brief on the same state is
    a dispatch in motion, so the carve-out must not have widened into one."""
    service = _service(project_root)
    tid = service.store.target_create(
        label="Real loop", deliverables=["d"], state="draft", active=False, actor="human"
    )["id"]
    draft_to_ready.apply(service.store, tid, actor="human")
    ready_to_queued.apply(service.store, tid, actor="system")
    _brief(service, tid, role_set="calculator", round=0)

    with pytest.raises(ConflictError, match="dispatch in motion"):
        service.target_update(tid, actor="agent", suggested_stages=["x"])
