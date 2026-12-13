"""Branch coverage for ``BackendService.on_subagent_stop``.

Completion is review-gated: ``inflight → completed`` fires only when the
closing report is the loop's **critic's** and every open current-revision
prenode is critic-approved — an author's own "complete" never checks the
target off. The fixture composes skills so role-set keys resolve against the
manifest (the critic-ness read is manifest-grounded).
"""

from __future__ import annotations

from pathlib import Path

from openphysics.logging import read_log_records
from openphysics.service import BackendService
from openphysics.store.product_judgments import Product
from openphysics.workflow.transitions import (
    draft_to_ready,
    queued_to_inflight,
    ready_to_queued,
)


def _walk_to_inflight(service: BackendService, target_id: str) -> None:
    """Drive a ``ready`` target the dispatch path to ``inflight``."""
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")


# A role-set key whose author roles cannot be read. The next author must
# induce the Critic who reported on this revision.
UNRESOLVABLE_AUTHOR_KEY = "calculator@retired"


def _service_with_inflight_brief(
    project_root: Path, *, author_role_set: str = "calculator"
) -> tuple[BackendService, str, str]:
    """Build a service with one target in ``inflight`` and one open author brief.

    Returns ``(service, target_id, author_brief_id)``. Skills are composed so
    ``calculator`` / ``calculator-critic`` resolve as role-set keys.
    """
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    target = service.store.target_create(label="T", deliverables=["thing"], state="draft", actor="human")
    target_id = target["id"]
    draft_to_ready.apply(service.store, target_id, actor="human")
    _walk_to_inflight(service, target_id)
    brief = service.store.upsert_communication(
        kind="brief",
        role_set=author_role_set,
        target_id=target_id,
        revision=0,
        round=1,
        payload={"objective": "x"},
    )
    return service, target_id, brief["id"]


def _write_report(
    service: BackendService,
    target_id: str,
    role_set: str,
    round: int,
    brief_id: str,
    *,
    revision: int | None = 0,
) -> str:
    """Write a report correlated to its brief by ``brief_id`` — the FK the
    daemon's brief<->report matching keys on."""
    row = service.store.upsert_communication(
        kind="report",
        role_set=role_set,
        target_id=target_id,
        revision=revision,
        round=round,
        payload={"summary": "done"},
        brief_id=brief_id,
    )
    return row["id"]


def _pass_target_completion(
    service: BackendService,
    target_id: str,
    *,
    round: int,
    revision: int = 0,
    critic_role_set: str = "calculator-critic",
) -> None:
    """The Critic's whole-work verdict, which every completing loop carries.

    A target completes only when the target-completion verdict counts and
    passes, so a loop driven through the store casts it like any product
    verdict; the round's report closes it with the rest.
    """
    service.store.judge_product(
        product_kind="target_completion",
        product_ref=target_id,
        hash=service.store.live_product_hash(
            Product(kind="target_completion", ref=target_id)
        ),
        critic_role_set=critic_role_set,
        verdict="NOISSUE",
        feedback="the deliverables are met",
        round=round,
        target_id=target_id,
        revision=revision,
    )


def _close_loop(
    service: BackendService,
    target_id: str,
    author_brief_id: str,
    *,
    round: int = 1,
    author_role_set: str = "calculator",
) -> str:
    """Run the loop to its review conclusion: the author's closing report, then
    the critic's brief and closing report. Returns the critic's brief id — the
    brief whose subagent stop should complete the target."""
    _write_report(service, target_id, role_set=author_role_set, round=round, brief_id=author_brief_id)
    critic_brief = service.store.upsert_communication(
        kind="brief",
        role_set="calculator-critic",
        target_id=target_id,
        revision=0,
        round=round,
        payload={"objective": "review"},
    )
    _pass_target_completion(service, target_id, round=round)
    report_id = _write_report(
        service, target_id, role_set="calculator-critic", round=round,
        brief_id=critic_brief["id"],
    )
    service.store.close_round_judgments(
        critic_role_set="calculator-critic",
        round=round,
        target_id=target_id,
        revision=0,
        report_id=report_id,
    )
    return critic_brief["id"]


def test_no_attribution_returns_noop(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    result = service.on_subagent_stop()
    assert result == {
        "ok": True,
        "transitioned": False,
        "reason": "no target attribution from envelope",
    }


def test_target_not_inflight_is_noop(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    target = service.store.target_create(label="ready-only", state="ready")
    result = service.on_subagent_stop(target_id=target["id"])
    assert result["transitioned"] is False
    assert "not inflight" in result["reason"]


def test_no_closing_report_is_noop(project_root: Path) -> None:
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    result = service.on_subagent_stop(target_id=target_id, brief_id=brief_id)
    assert result["transitioned"] is False
    assert result["reason"] == "no closing report"
    # Target stayed in inflight.
    assert service.store.target_get(target_id)["state"] == "inflight"


def test_other_open_briefs_block_transition(project_root: Path) -> None:
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    # Write the closing report for the first brief.
    _write_report(service, target_id, role_set="calculator", round=1, brief_id=brief_id)
    # A second concurrent brief is still open.
    service.store.upsert_communication(
        kind="brief", role_set="coder", target_id=target_id, revision=0, round=1
    )
    result = service.on_subagent_stop(target_id=target_id, brief_id=brief_id)
    assert result["transitioned"] is False
    assert result["reason"] == "another brief of the target is open"
    assert service.store.target_get(target_id)["state"] == "inflight"


def test_author_closing_report_does_not_complete(project_root: Path) -> None:
    """Regression pin: the author's own complete closing report — the
    subagent in the loop — never checks the target off. The loop must conclude
    in review."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    _write_report(service, target_id, role_set="calculator", round=1, brief_id=brief_id)
    result = service.on_subagent_stop(target_id=target_id, brief_id=brief_id)
    assert result["transitioned"] is False
    assert result["reason"] == "the closing report is the author's, not the Critic's"
    assert service.store.target_get(target_id)["state"] == "inflight"


def test_clean_transition_inflight_to_completed(project_root: Path) -> None:
    """The critic's closing report on a loop with no prenodes completes the
    target (the prenode condition is vacuous)."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    critic_brief_id = _close_loop(service, target_id, brief_id)
    result = service.on_subagent_stop(target_id=target_id, brief_id=critic_brief_id)
    assert result["transitioned"] is True
    assert result["target_id"] == target_id
    assert result["new_state"] == "completed"
    assert service.store.target_get(target_id)["state"] == "completed"
    entries = service.store.get_change_log(limit=5)
    state_entries = [
        e for e in entries
        if e.target_id == target_id and e.field == "state"
    ]
    assert state_entries[0].operation == "inflight_to_completed"
    assert state_entries[0].actor == "system"


def test_unapproved_prenode_blocks_completion(project_root: Path) -> None:
    """The critic's closing report alone is not enough while an open
    current-revision prenode lacks an APPROVED verdict."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    service.store.store_prenode(
        label_stem="s_channel_integral",
        description="s-channel loop integral",
        content="I(s) at one loop",
        target=target_id,
        revision=0,
    )
    critic_brief_id = _close_loop(service, target_id, brief_id)
    result = service.on_subagent_stop(target_id=target_id, brief_id=critic_brief_id)
    assert result["transitioned"] is False
    assert "not approved" in result["reason"]
    # The reason names the prenode in its addressable draft-handle form.
    assert "draft:S_CHANNEL_INTEGRAL" in result["reason"]
    assert service.store.target_get(target_id)["state"] == "inflight"


def test_approved_prenodes_complete_on_critic_stop(project_root: Path) -> None:
    """With every open prenode approved in the critic's closed round, the
    critic's stop completes the target."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    draft = service.store.store_prenode(
        label_stem="s_channel_integral",
        description="s-channel loop integral",
        content="I(s) at one loop",
        target=target_id,
        revision=0,
    )
    handle = draft.draft.draft_handle
    _write_report(service, target_id, role_set="calculator", round=1, brief_id=brief_id)
    critic_brief = service.store.upsert_communication(
        kind="brief", role_set="calculator-critic", target_id=target_id,
        revision=0, round=1, payload={"objective": "review"},
    )
    service.store.judge_product(
        product_kind="prenode",
        product_ref=handle,
        hash=service.store.prenode_live_hash(handle),
        critic_role_set="calculator-critic",
        verdict="NOISSUE",
        feedback="checks out",
        round=1,
        target_id=target_id,
        revision=0,
    )
    _pass_target_completion(service, target_id, round=1)
    report_id = _write_report(
        service, target_id, role_set="calculator-critic", round=1,
        brief_id=critic_brief["id"],
    )
    service.store.close_round_judgments(
        critic_role_set="calculator-critic", round=1,
        target_id=target_id, revision=0, report_id=report_id,
    )
    result = service.on_subagent_stop(target_id=target_id, brief_id=critic_brief["id"])
    assert result["transitioned"] is True
    assert result["new_state"] == "completed"


def test_blocked_closing_report_routes_to_blocked(project_root: Path) -> None:
    """A blocked closing report sends the target to ``blocked`` (an attention
    inbox item), not ``completed`` — checked before the incomplete and review
    gates, so an author's blocked report still routes."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target_id,
        revision=0,
        round=1,
        payload={"summary": "hit a wall", "blocked": True},
        brief_id=brief_id,
    )
    result = service.on_subagent_stop(target_id=target_id, brief_id=brief_id)
    assert result["transitioned"] is True
    assert result["new_state"] == "blocked"
    assert service.store.target_get(target_id)["state"] == "blocked"
    state_entries = [
        e for e in service.store.get_change_log(limit=5)
        if e.target_id == target_id and e.field == "state"
    ]
    assert state_entries[0].operation == "inflight_to_blocked"
    assert state_entries[0].actor == "system"


def test_brief_id_alone_resolves_target(project_root: Path) -> None:
    """The hook may supply only ``brief_id``; daemon resolves target."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    critic_brief_id = _close_loop(service, target_id, brief_id)
    result = service.on_subagent_stop(brief_id=critic_brief_id)
    assert result["transitioned"] is True
    assert result["target_id"] == target_id


def test_subagent_session_id_resolves_via_active_brief_cache(
    project_root: Path,
) -> None:
    """In-process embedded path: the active-brief cache supplies attribution.

    Cross-process daemon-vs-MCP-server topologies will not have this
    cache populated (DAEMON-BRIEFS-1); the hook envelope must supply
    ``brief_id`` or ``target_id`` directly in that case. See the
    docstring on :func:`BackendService.on_subagent_stop`.
    """
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    critic_brief_id = _close_loop(service, target_id, brief_id)
    brief_payload = service.store.get_communication(critic_brief_id)
    service.set_active_brief(brief_payload, subagent_session_id="sid-42")
    result = service.on_subagent_stop(subagent_session_id="sid-42")
    assert result["transitioned"] is True
    assert result["target_id"] == target_id


def test_unknown_target_id_returns_noop(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    result = service.on_subagent_stop(target_id="does-not-exist")
    assert result["transitioned"] is False
    assert "not found" in result["reason"]


def test_target_id_with_role_and_round_resolves_brief(
    project_root: Path,
) -> None:
    """The composite ``(target_id, role, round)`` key identifies the
    closing brief without a separate ``brief_id`` field; the resolver
    then enforces brief-has-report before transitioning."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    _close_loop(service, target_id, brief_id)
    result = service.on_subagent_stop(
        target_id=target_id, role_set="calculator-critic", round=1
    )
    assert result["transitioned"] is True
    assert result["target_id"] == target_id


def test_target_id_with_role_and_round_blocked_when_report_missing(
    project_root: Path,
) -> None:
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    # No report; the composite key resolves the brief but the
    # brief-has-report check blocks.
    result = service.on_subagent_stop(
        target_id=target_id, role_set="calculator", round=1
    )
    assert result["transitioned"] is False
    assert result["reason"] == "no closing report"


def test_target_id_alone_uses_no_open_briefs_gate(project_root: Path) -> None:
    """With only ``target_id`` the resolver cannot single out one brief, so
    the closing report is the latest of the current revision — the critic's
    once the loop concluded — and the no-open-briefs gate carries the rest."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    _close_loop(service, target_id, brief_id)
    result = service.on_subagent_stop(target_id=target_id)
    assert result["transitioned"] is True
    assert result["target_id"] == target_id


def test_target_id_alone_blocked_when_open_briefs_remain(
    project_root: Path,
) -> None:
    """First close one brief with its report so the
    closing-report-exists gate passes; a second still-open brief on
    the same target must then surface as the blocking reason.
    """
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    _write_report(service, target_id, role_set="calculator", round=1, brief_id=brief_id)
    # A second concurrent brief is still open.
    service.store.upsert_communication(
        kind="brief", role_set="calculator-critic", target_id=target_id, revision=0, round=1
    )
    result = service.on_subagent_stop(target_id=target_id)
    assert result["transitioned"] is False
    assert result["reason"] == "another brief of the target is open"


def test_target_id_alone_blocked_when_no_briefs_exist(
    project_root: Path,
) -> None:
    """An ``inflight`` target with zero briefs has no closing
    ``report.write`` row by construction, so the contract's positive
    evidence gate is not met. The "no open briefs remain" condition is
    vacuously true on an empty brief list and must not be the sole
    determinant of the transition.
    """
    service = BackendService(project_root)
    service.initialize_project()
    target = service.store.target_create(label="empty", deliverables=["thing"], state="draft", actor="human")
    target_id = target["id"]
    draft_to_ready.apply(service.store, target_id, actor="human")
    _walk_to_inflight(service, target_id)
    # No briefs, no reports — the subagent never produced any work.
    result = service.on_subagent_stop(target_id=target_id)
    assert result["transitioned"] is False
    assert result["reason"] == "no closing report"
    assert service.store.target_get(target_id)["state"] == "inflight"


def test_subagent_session_id_with_empty_cache_does_not_complete_empty_target(
    project_root: Path,
) -> None:
    """Split-topology fallthrough: ``subagent_session_id`` does not
    resolve from the active-brief cache (DAEMON-BRIEFS-1) and we have
    no ``target_id`` either, so attribution fails cleanly.
    """
    service = BackendService(project_root)
    service.initialize_project()
    result = service.on_subagent_stop(subagent_session_id="missing-sid")
    assert result["transitioned"] is False
    assert "no target attribution" in result["reason"]


def test_open_analyst_brief_does_not_block_completion(project_root: Path) -> None:
    """An Analyst brief asks *about* a target rather than working its loop: the
    one-loop guard and ``mid_dispatch`` both exempt it, and so does the
    completion gate. An orphaned one used to block the target forever."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    service.store.upsert_communication(
        kind="brief",
        role_set="analyst",
        target_id=target_id,
        revision=0,
        round=1,
        payload={"objective": "plan the target"},
    )
    critic_brief_id = _close_loop(service, target_id, brief_id)

    result = service.on_subagent_stop(target_id=target_id, brief_id=critic_brief_id)

    assert result["transitioned"] is True
    assert service.store.target_get(target_id)["state"] == "completed"


def _log_events(service: BackendService) -> list[str]:
    return [record.get("event") for record in read_log_records(service.paths)]


def _receipt_contexts(service: BackendService) -> list[dict]:
    return [
        record.get("context", {})
        for record in read_log_records(service.paths)
        if record.get("event") == "subagent_stop_receipt"
    ]


def test_every_receipt_is_logged_with_its_outcome(project_root: Path) -> None:
    """The daemon decided in silence for the project's whole life, which is what
    made a dead delivery leg undiagnosable from the log. Every receipt
    now leaves a row, and a refusal additionally warns."""
    service = BackendService(project_root)
    service.initialize_project()

    result = service.on_subagent_stop(subagent_session_id="sidechain-7")

    assert result["transitioned"] is False
    contexts = _receipt_contexts(service)
    assert len(contexts) == 1
    assert contexts[0]["subagent_session_id"] == "sidechain-7"
    assert contexts[0]["reason"] == "no target attribution from envelope"
    assert "subagent_stop_unattributed" in _log_events(service)


def test_resolved_stop_is_logged_with_the_target_it_settled(project_root: Path) -> None:
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    critic_brief_id = _close_loop(service, target_id, brief_id)

    service.on_subagent_stop(target_id=target_id, brief_id=critic_brief_id)

    context = _receipt_contexts(service)[0]
    assert context["target_id"] == target_id
    assert context["new_state"] == "completed"
    assert context["transitioned"] is True
    # A settled stop is not a refusal.
    assert "subagent_stop_unattributed" not in _log_events(service)


def test_vanished_target_row_stop_stays_attributed(project_root: Path) -> None:
    """A dashboard delete can take the target row out from under an in-flight
    stop. The envelope still resolved to it, so the receipt names the target and
    the unattributed warning — the signal for a dead delivery leg — stays off."""
    service, target_id, _ = _service_with_inflight_brief(project_root)
    service.target_delete(target_id, actor="human")

    result = service.on_subagent_stop(target_id=target_id)

    assert result["transitioned"] is False
    assert result["target_id"] == target_id
    assert "not found" in result["reason"]
    assert _receipt_contexts(service)[0]["target_id"] == target_id
    assert "subagent_stop_unattributed" not in _log_events(service)


def _refusals(service: BackendService) -> list[dict]:
    return [
        record
        for record in read_log_records(service.paths)
        if record.get("event") == "completion_refused"
    ]


def test_refused_closed_loop_logs_the_gates_reason(project_root: Path) -> None:
    """The hook discards the response, so a refusal on a loop that has already
    closed with nothing left to dispatch left no trace anywhere. The reason rides
    the receipt and raises its own deduped warning."""
    service, target_id, brief_id = _service_with_inflight_brief(
        project_root, author_role_set=UNRESOLVABLE_AUTHOR_KEY
    )
    service.store.store_prenode(
        label_stem="s_channel_integral",
        description="s-channel loop integral",
        content="I(s) at one loop",
        target=target_id,
        revision=0,
    )
    critic_brief_id = _close_loop(
        service, target_id, brief_id, author_role_set=UNRESOLVABLE_AUTHOR_KEY
    )
    from tests.conftest import compose_staffing

    compose_staffing(service, "writer")

    service.on_subagent_stop(target_id=target_id, brief_id=critic_brief_id)

    assert "not approved" in _receipt_contexts(service)[0]["reason"]
    refusals = _refusals(service)
    assert len(refusals) == 1
    assert refusals[0]["context"]["source"] == "subagent_stop"
    assert refusals[0]["context"]["target_id"] == target_id


def test_mid_loop_refusal_does_not_raise_the_stall_warning(
    project_root: Path,
) -> None:
    """The author's stop is refused by design — the loop is still running, and
    the warning must not fire on it."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    _write_report(service, target_id, role_set="calculator", round=1, brief_id=brief_id)

    service.on_subagent_stop(target_id=target_id, brief_id=brief_id)

    assert "completion_refused" not in _log_events(service)


def test_a_closed_round_with_a_next_round_to_run_stays_quiet(
    project_root: Path,
) -> None:
    """The between-rounds handoff: the critic's round closed on an unapproved
    prenode, and the gate refuses — but the author's fix round is the loop's own
    next move, so this is the loop working, not a stall. No log."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    service.store.store_prenode(
        label_stem="s_channel_integral",
        description="s-channel loop integral",
        content="I(s) at one loop",
        target=target_id,
        revision=0,
    )
    critic_brief_id = _close_loop(service, target_id, brief_id)

    result = service.on_subagent_stop(target_id=target_id, brief_id=critic_brief_id)

    assert result["transitioned"] is False
    assert "not approved" in result["reason"]
    assert _refusals(service) == []


def test_resolved_stop_stamps_ended_at_and_closes_the_binding(project_root: Path) -> None:
    """Session liveness stops depending on transcript ingestion: the stop that
    settles the target also ends the subagent's binding window. ``brief_id``
    stays on the row — it is the transcript watcher's report correlation."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    critic_brief_id = _close_loop(service, target_id, brief_id)
    critic_brief = service.store.get_communication(critic_brief_id)
    service.set_active_brief(critic_brief, subagent_session_id="sidechain-7")
    assert [b["session_id"] for b in service.store.list_open_bindings()] == ["sidechain-7"]

    result = service.on_subagent_stop(subagent_session_id="sidechain-7")

    assert result["new_state"] == "completed"
    assert service.store.list_open_bindings() == []
    row = next(
        s for s in service.store.list_sessions(limit=None) if s["session_id"] == "sidechain-7"
    )
    assert row["ended_at"] is not None
    assert row["brief_id"] == critic_brief_id
    assert _receipt_contexts(service)[0]["binding_closed"] is True


def test_parent_id_envelope_refuses_loudly_and_leaves_the_main_alive(
    project_root: Path,
) -> None:
    """An envelope naming the *parent* thread (the drift family this hook's
    ``session_id`` fallback sits in) resolves nothing. It must say so in the log
    rather than no-op, and it must not end the main session's row — an
    unscoped binding clear would drop the thread out of the live set the
    presence indicator reads."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    critic_brief_id = _close_loop(service, target_id, brief_id)
    service.set_active_brief(
        service.store.get_communication(critic_brief_id), subagent_session_id="sidechain-7"
    )
    service.store.mark_turn_running(session_id="main-orchestrator")

    result = service.on_subagent_stop(subagent_session_id="main-orchestrator")

    assert result["transitioned"] is False
    assert result["reason"] == "no target attribution from envelope"
    assert "subagent_stop_parent_id" in _log_events(service)
    context = _receipt_contexts(service)[0]
    assert context["parent_session_id"] == "main-orchestrator"
    # Reclassified, not merely annotated: it is no longer an attribution key.
    assert "subagent_session_id" not in context
    main_row = next(
        s
        for s in service.store.list_sessions(limit=None)
        if s["session_id"] == "main-orchestrator"
    )
    assert main_row["ended_at"] is None
    # The real subagent's binding is untouched, and the target is unsettled.
    assert [b["session_id"] for b in service.store.list_open_bindings()] == ["sidechain-7"]
    assert service.store.target_get(target_id)["state"] == "inflight"


def test_agent_id_settles_the_stop_the_parent_id_could_not(project_root: Path) -> None:
    """Same envelope family, the subagent key instead of the parent's: the stop
    resolves through the durable binding and settles the target."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    critic_brief_id = _close_loop(service, target_id, brief_id)
    service.set_active_brief(
        service.store.get_communication(critic_brief_id), subagent_session_id="sidechain-7"
    )
    service.store.mark_turn_running(session_id="main-orchestrator")

    result = service.on_subagent_stop(subagent_session_id="sidechain-7")

    assert result["transitioned"] is True
    assert result["target_id"] == target_id
    assert service.store.target_get(target_id)["state"] == "completed"
