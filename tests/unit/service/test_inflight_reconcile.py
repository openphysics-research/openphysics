"""Hook-independent completion of ``inflight`` targets.

The harness-side SubagentStop hook is advisory and can simply never arrive,
which used to strand a target that had finished its loop at ``inflight``
forever. The terminal verdict is a function of committed state, so the same
predicate ``on_subagent_stop`` consults also runs as a reconciliation on the
orchestrator's ``get_status``. The fixture composes skills so role-set keys
resolve against the manifest (the critic-ness read is manifest-grounded).
"""

from __future__ import annotations

from pathlib import Path

from openphysics import daemon
from openphysics.logging import read_log_records
from openphysics.service import BackendService
from openphysics.store.product_judgments import Product
from openphysics.workflow.transitions import (
    draft_to_ready,
    queued_to_inflight,
    ready_to_queued,
)

# The composed main-agent staff member carrying ``orchestrator`` in the default
# staffing — the only key whose get_status drives the reconciliations.
ORCHESTRATOR_KEY = "orchestrator--assistant"

# A role-set key no retained manifest resolves. A loop whose author reported
# under one is dropped from the dispatch-state author/critic split, so the row
# can name nobody for the next round — the record's own way of saying there is
# nothing left to dispatch.
UNRESOLVABLE_AUTHOR_KEY = "calculator@retired"


def _service_with_inflight_brief(
    project_root: Path, *, author_role_set: str = "calculator"
) -> tuple[BackendService, str, str]:
    """Build a service with one active target ``inflight`` and one open author brief.

    Returns ``(service, target_id, author_brief_id)``. The target is left
    ``active`` so it appears in the dispatch rows the dashboard reads.
    """
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    target = service.store.target_create(
        label="PHI4_ONE_LOOP_BETA", deliverables=["beta function"],
        state="draft", actor="human",
    )
    target_id = target["id"]
    draft_to_ready.apply(service.store, target_id, actor="human")
    service.store.set_target_active(target_id, active=True)
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")
    brief = service.store.upsert_communication(
        kind="brief",
        role_set=author_role_set,
        target_id=target_id,
        revision=0,
        round=0,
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
    payload: dict | None = None,
) -> str:
    """Write a report correlated to its brief by ``brief_id`` — the FK the
    daemon's brief<->report matching keys on."""
    row = service.store.upsert_communication(
        kind="report",
        role_set=role_set,
        target_id=target_id,
        revision=0,
        round=round,
        payload=payload or {"summary": "done"},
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
    service: BackendService, target_id: str, author_brief_id: str, *, round: int = 0
) -> str:
    """Run the loop to its review conclusion: the author's closing report, then
    the critic's brief and closing report. Returns the critic's brief id — the
    brief whose subagent stop would have completed the target had the hook
    arrived."""
    _write_report(service, target_id, "calculator", round, author_brief_id)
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
        service, target_id, "calculator-critic", round, critic_brief["id"]
    )
    service.store.close_round_judgments(
        critic_role_set="calculator-critic",
        round=round,
        target_id=target_id,
        revision=0,
        report_id=report_id,
    )
    return critic_brief["id"]


def _close_loop_leaving_an_unapproved_prenode(
    service: BackendService,
    target_id: str,
    author_brief_id: str,
    *,
    round: int = 0,
    author_role_set: str = "calculator",
) -> str:
    """Run the loop to a closed critic round that leaves one open prenode judged
    below threshold: no brief stays open and the critic's closing report is
    complete, so the gate refuses. Returns the prenode's draft handle."""
    draft = service.store.store_prenode(
        label_stem="s_channel_integral",
        description="s-channel loop integral",
        content="I(s) at one loop",
        target=target_id,
        revision=0,
    )
    handle = draft.draft.draft_handle
    _write_report(service, target_id, author_role_set, round, author_brief_id)
    critic_brief = service.store.upsert_communication(
        kind="brief", role_set="calculator-critic", target_id=target_id,
        revision=0, round=round, payload={"objective": "review"},
    )
    service.store.judge_product(
        product_kind="prenode",
        product_ref=handle,
        hash=service.store.prenode_live_hash(handle),
        critic_role_set="calculator-critic",
        verdict="WARNING",
        feedback="dimension check fails",
        round=round,
        target_id=target_id,
        revision=0,
    )
    report_id = _write_report(
        service, target_id, "calculator-critic", round, critic_brief["id"]
    )
    service.store.close_round_judgments(
        critic_role_set="calculator-critic", round=round,
        target_id=target_id, revision=0, report_id=report_id,
    )
    return handle


def _stalled_loop_leaving_an_unapproved_prenode(
    project_root: Path,
) -> tuple[BackendService, str, str]:
    """The stall the refusal datum exists for: the same closed critic round with
    an unapproved prenode, on a loop that has **nothing left to dispatch**.

    The author's brief and report carry a role-set key no retained composition
    resolves, and no staffed author induces the Critic that reported. Every surface reads the loop as closed, the row proposes
    nothing, and the gate refuses on every pass. Returns
    ``(service, target_id, draft_handle)``.
    """
    service, target_id, brief_id = _service_with_inflight_brief(
        project_root, author_role_set=UNRESOLVABLE_AUTHOR_KEY
    )
    handle = _close_loop_leaving_an_unapproved_prenode(
        service, target_id, brief_id, author_role_set=UNRESOLVABLE_AUTHOR_KEY
    )
    from tests.conftest import compose_staffing

    compose_staffing(service, "writer")
    return service, target_id, handle


def _refusal_records(service: BackendService) -> list[dict]:
    return [
        record
        for record in read_log_records(service.paths)
        if record.get("event") == "completion_refused"
    ]


def _state_rows(service: BackendService, target_id: str) -> dict:
    """The target's dispatch row, or an empty dict once it leaves the active set."""
    rows = service._dispatch_state_per_target([])
    return next((row for row in rows if row["target_id"] == target_id), {})


def _completion_rows(service: BackendService, target_id: str) -> list:
    return [
        entry
        for entry in service.store.get_change_log(limit=50)
        if entry.target_id == target_id
        and entry.field == "state"
        and entry.operation == "inflight_to_completed"
    ]


def test_windows_deadlock_reconciles_without_the_hook(project_root: Path) -> None:
    """THE repro: a loop that concluded in review, with the hook never called.

    The target has the critic's terminal closing report, every judgment closed
    above threshold and no brief left open — every condition ``on_subagent_stop``
    would have completed it on. Before the reconciliation the dashboard already
    reads the loop as closed and proposes nothing; the reconciliation then
    settles the state the hook never did.
    """
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    _close_loop(service, target_id, brief_id)
    # The hook is never called.

    row = _state_rows(service, target_id)
    assert row["loop_closed"] is True
    assert row["next_dispatch"] is None
    assert row["awaiting"] is None
    assert row["next_round"] is None

    service._reconcile_inflight_targets()

    assert service.store.target_get(target_id)["state"] == "completed"
    completions = _completion_rows(service, target_id)
    assert len(completions) == 1
    assert completions[0].actor == "system"
    # Completion deactivates the target, so it leaves the dispatch rows entirely.
    assert _state_rows(service, target_id) == {}


def test_reconcile_holds_while_a_brief_is_open(project_root: Path) -> None:
    """A subagent still in flight is not a concluded loop."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    _close_loop(service, target_id, brief_id)
    service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target_id,
        revision=0, round=1, payload={"objective": "fix"},
    )

    service._reconcile_inflight_targets()

    assert service.store.target_get(target_id)["state"] == "inflight"
    assert _state_rows(service, target_id)["loop_closed"] is False


def test_reconcile_holds_on_an_author_closing_report(project_root: Path) -> None:
    """The subagent in the loop cannot self-certify: an author's own complete
    closing report never checks the target off, hook or no hook."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    _write_report(service, target_id, "calculator", 0, brief_id)

    service._reconcile_inflight_targets()

    assert service.store.target_get(target_id)["state"] == "inflight"


def test_reconcile_holds_on_unapproved_prenode(project_root: Path) -> None:
    """An open prenode the critic did not approve holds the target; approving it
    in a closed round releases it on the next reconciliation."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    draft = service.store.store_prenode(
        label_stem="s_channel_integral",
        description="s-channel loop integral",
        content="I(s) at one loop",
        target=target_id,
        revision=0,
    )
    handle = draft.draft.draft_handle
    _write_report(service, target_id, "calculator", 0, brief_id)
    critic_brief = service.store.upsert_communication(
        kind="brief", role_set="calculator-critic", target_id=target_id,
        revision=0, round=0, payload={"objective": "review"},
    )
    service.store.judge_product(
        product_kind="prenode",
        product_ref=handle,
        hash=service.store.prenode_live_hash(handle),
        critic_role_set="calculator-critic",
        verdict="WARNING",
        feedback="dimension check fails",
        round=0,
        target_id=target_id,
        revision=0,
    )
    _pass_target_completion(service, target_id, round=0)
    report_id = _write_report(
        service, target_id, "calculator-critic", 0, critic_brief["id"]
    )
    service.store.close_round_judgments(
        critic_role_set="calculator-critic", round=0,
        target_id=target_id, revision=0, report_id=report_id,
    )

    service._reconcile_inflight_targets()
    assert service.store.target_get(target_id)["state"] == "inflight"

    # The author's fix round and a clean second review pass.
    fix_brief = service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target_id,
        revision=0, round=1, payload={"objective": "fix"},
    )
    _write_report(service, target_id, "calculator", 1, fix_brief["id"])
    critic_brief_2 = service.store.upsert_communication(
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
    report_id_2 = _write_report(
        service, target_id, "calculator-critic", 1, critic_brief_2["id"]
    )
    service.store.close_round_judgments(
        critic_role_set="calculator-critic", round=1,
        target_id=target_id, revision=0, report_id=report_id_2,
    )

    service._reconcile_inflight_targets()
    assert service.store.target_get(target_id)["state"] == "completed"


def test_dispatch_row_carries_the_gates_refusal_reason(project_root: Path) -> None:
    """The stall: the loop has closed with nothing left to
    dispatch, so the row proposes nothing while the gate refuses every pass. The
    reason is the row's own datum."""
    service, target_id, handle = _stalled_loop_leaving_an_unapproved_prenode(
        project_root
    )

    row = _state_rows(service, target_id)

    assert row["loop_closed"] is False
    assert row["next_dispatch"] is None
    # The datum is the condition's clause alone.
    assert row["completion_blocked_reason"].startswith(
        f"the Critic has not approved every product: {handle}"
    )


def test_a_loop_still_running_carries_no_refusal_datum(project_root: Path) -> None:
    """The datum is the closed loop's alone: a target still awaiting its critic
    is refused for the ordinary reason, and the row stays quiet."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    _write_report(service, target_id, "calculator", 0, brief_id)

    assert _state_rows(service, target_id)["completion_blocked_reason"] is None


def test_a_healthy_round_handoff_carries_no_refusal_datum(project_root: Path) -> None:
    """The between-rounds gap is not a stall. The critic's round closed leaving a
    prenode below threshold — no open brief, a complete critic closing report —
    but the author's fix round is the loop's own next move and the row proposes
    it. No datum, and no refusal log.

    (The third surface, the Critic's write-time note, stays off here for its own
    reason: the prenode carries a judgment, so there is nothing unjudged to
    name — ``tests/unit/mcp/test_report_tools.py``.)
    """
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    _close_loop_leaving_an_unapproved_prenode(service, target_id, brief_id)

    row = _state_rows(service, target_id)
    assert row["loop_closed"] is False
    assert row["next_dispatch"] == {"role_set": "calculator", "round": 1}
    assert row["completion_blocked_reason"] is None

    service._reconcile_inflight_targets()

    assert service.store.target_get(target_id)["state"] == "inflight"
    assert _refusal_records(service) == []


def test_reconcile_logs_the_refusal_once_per_target_and_reason(
    project_root: Path,
) -> None:
    """The reconciliation dropped the reason on the floor, so a target could
    stall for days with no record of what refused it. It logs — deduped, since
    the same refusal is re-derived on every pass."""
    service, target_id, handle = _stalled_loop_leaving_an_unapproved_prenode(
        project_root
    )

    service._reconcile_inflight_targets()
    service._reconcile_inflight_targets()

    assert service.store.target_get(target_id)["state"] == "inflight"
    records = _refusal_records(service)
    assert len(records) == 1
    context = records[0]["context"]
    assert context["target_id"] == target_id
    assert context["source"] == "reconcile"
    assert context["reason"].startswith(
        f"the Critic has not approved every product: {handle}"
    )


def test_reconcile_stays_quiet_on_a_loop_still_running(project_root: Path) -> None:
    """An author's closing report refuses too — normal mid-loop progress, and
    not the silence this event exists to break."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    _write_report(service, target_id, "calculator", 0, brief_id)

    service._reconcile_inflight_targets()

    assert _refusal_records(service) == []


def test_reconcile_routes_a_blocked_closing_report_to_blocked(
    project_root: Path,
) -> None:
    """A blocked closing report is the terminal-blocked verdict — an attention
    item, not a completion."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    _write_report(
        service, target_id, "calculator", 0, brief_id,
        payload={"summary": "hit a wall", "blocked": True},
    )

    service._reconcile_inflight_targets()

    assert service.store.target_get(target_id)["state"] == "blocked"
    state_entries = [
        entry
        for entry in service.store.get_change_log(limit=50)
        if entry.target_id == target_id and entry.field == "state"
    ]
    assert state_entries[0].operation == "inflight_to_blocked"
    assert state_entries[0].actor == "system"


def test_reconcile_is_idempotent_and_a_late_hook_is_a_noop(
    project_root: Path,
) -> None:
    """Running twice, then letting the hook arrive late, writes exactly one
    completion — the transition is off its edge after the first."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    critic_brief_id = _close_loop(service, target_id, brief_id)

    service._reconcile_inflight_targets()
    service._reconcile_inflight_targets()
    assert service.store.target_get(target_id)["state"] == "completed"

    late = service.on_subagent_stop(target_id=target_id, brief_id=critic_brief_id)
    assert late["transitioned"] is False
    assert "not inflight" in late["reason"]

    assert len(_completion_rows(service, target_id)) == 1


def test_reconcile_runs_on_the_orchestrators_get_status(project_root: Path) -> None:
    """The dispatcher's own status read settles the target; another role's
    does not."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    _close_loop(service, target_id, brief_id)

    service.get_workflow_status(role_set="calculator")
    assert service.store.target_get(target_id)["state"] == "inflight"

    result = service.get_workflow_status(role_set=ORCHESTRATOR_KEY)
    assert service.store.target_get(target_id)["state"] == "completed"
    # The contract's "same payload" clause: the reconcile runs ahead of the
    # target list this very serve reads, so the settled target is absent from
    # the payload's own dispatch rows — not just from the next serve's.
    dispatch = (result.get("subscriptions") or {}).get("dispatch_state") or {}
    rows = (
        (dispatch.get("result") or {}).get("dispatch_state")
        or (dispatch.get("data") or {}).get("dispatch_state")
        or []
    )
    assert target_id not in [row.get("target_id") for row in rows]


def test_a_hook_settled_target_makes_the_reconcile_a_noop(project_root: Path) -> None:
    """The other ordering: the hook lands first, the reconcile finds nothing
    inflight — one transition row total, no second tag."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    critic_brief_id = _close_loop(service, target_id, brief_id)

    stopped = service.on_subagent_stop(target_id=target_id, brief_id=critic_brief_id)
    assert stopped["transitioned"] is True
    service._reconcile_inflight_targets()

    assert service.store.target_get(target_id)["state"] == "completed"
    completions = [
        entry
        for entry in service.store.get_change_log(limit=None)
        if entry.operation == "inflight_to_completed"
    ]
    assert len(completions) == 1


def test_curated_fix_completes_without_a_new_prenode_round(
    project_root: Path,
) -> None:
    """A draft the Curator resolved is no longer an open prenode, so the review
    gate's condition is met by curation rather than by another round.

    The critic's verdict never cleared the threshold — the gate reads open
    prenodes, and a promoted draft is a husk. Terminal report at r0 completes the
    target and no r1 is proposed.
    """
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    draft = service.store.store_prenode(
        label_stem="s_channel_integral",
        description="s-channel loop integral",
        content="I(s) at one loop",
        target=target_id,
        revision=0,
    )
    handle = draft.draft.draft_handle
    _write_report(service, target_id, "calculator", 0, brief_id)
    critic_brief = service.store.upsert_communication(
        kind="brief", role_set="calculator-critic", target_id=target_id,
        revision=0, round=0, payload={"objective": "review"},
    )
    service.store.judge_product(
        product_kind="prenode",
        product_ref=handle,
        hash=service.store.prenode_live_hash(handle),
        critic_role_set="calculator-critic",
        verdict="WARNING",
        feedback="normalization needs a word",
        round=0,
        target_id=target_id,
        revision=0,
    )
    _pass_target_completion(service, target_id, round=0)
    report_id = _write_report(
        service, target_id, "calculator-critic", 0, critic_brief["id"]
    )
    service.store.close_round_judgments(
        critic_role_set="calculator-critic", round=0,
        target_id=target_id, revision=0, report_id=report_id,
    )

    service._reconcile_inflight_targets()
    assert service.store.target_get(target_id)["state"] == "inflight"

    # The user promotes the draft over the Critic's blocking verdict — the PI
    # arbitrating, recorded via override_review. An agent cannot take this path.
    service.store.store_node(
        label="s_channel_integral_curated",
        description="s-channel integral, curated",
        content="I(s) = 1",
        variables_introduced=["I"],
        variables_used=[],
        assumptions=[],
        draft_handle=handle,
        actor="human",
        override_review=True,
    )
    service.store.mark_draft_resolved(
        draft_handle=handle, resolution_state="resolved", actor="human"
    )

    row = _state_rows(service, target_id)
    assert row["loop_closed"] is True
    assert row["next_dispatch"] is None

    service._reconcile_inflight_targets()
    assert service.store.target_get(target_id)["state"] == "completed"


def test_lost_stop_self_heals_on_the_turn_end_receipt(project_root: Path) -> None:
    """The at-most-one-turn fallback. The turn-end receipt carries no
    per-subagent attribution, so no envelope drift can break it — and unlike the
    orchestrator's ``get_status`` it needs no dashboard and no agent read."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    _close_loop(service, target_id, brief_id)
    # The stop never lands.
    assert service.store.target_get(target_id)["state"] == "inflight"

    result = service.on_turn_end(session_id="main-orchestrator")

    assert result["running"] is False
    assert service.store.target_get(target_id)["state"] == "completed"
    assert len(_completion_rows(service, target_id)) == 1


def test_turn_end_holds_a_target_whose_loop_is_still_open(project_root: Path) -> None:
    """The turn-end seam runs the same predicate as every other: a subagent
    still in flight is not a concluded loop."""
    service, target_id, _brief_id = _service_with_inflight_brief(project_root)

    service.on_turn_end(session_id="main-orchestrator")

    assert service.store.target_get(target_id)["state"] == "inflight"


def test_lost_stop_self_heals_on_the_daemon_sweep(project_root: Path) -> None:
    """The reliability floor: the daemon's own startup/timer pass settles the
    target with no agent, no dashboard and no hook envelope in the path."""
    service, target_id, brief_id = _service_with_inflight_brief(project_root)
    _close_loop(service, target_id, brief_id)

    daemon._reconcile_inflight_once(service)

    assert service.store.target_get(target_id)["state"] == "completed"


def test_daemon_sweep_is_a_noop_before_initialization(tmp_path: Path) -> None:
    """The daemon serves the wizard before the project has a database; the
    sweep reads ``targets`` and must not raise there."""
    daemon._reconcile_inflight_once(BackendService(tmp_path / "unborn"))
