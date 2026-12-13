"""What a target's dispatch row says, and the headline clause built from it.

A blocked row names no next dispatch; a row whose next brief is out names the
open brief; a loop whose author has no Critic awaits its author again; the row says
which tool would settle the target as its record stands, the fixture turning
the effective ``workflow.auto_target`` on where a test reads the tool's name
(with it off the row names the user); the loop's author is
read from the loop's reports, so a Curator's report on a reviewed loop's target
is never the author the row names. The headline counts every active target. The
fixture composes skills so the role-set keys resolve against the manifest.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.formatting import format_workflow_get_status
from openphysics.formatting.subscriptions import render_subscription
from openphysics.mcp import comm_tools
from openphysics.service import BackendService
from openphysics.store.product_judgments import Product
from openphysics.workflow.transitions import (
    draft_to_ready,
    queued_to_inflight,
    ready_to_queued,
)

#: The joint main of the default staffing.
MAIN = "orchestrator--assistant"


def _service(project_root: Path, *, auto_target: bool = False) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    if auto_target:
        service.set_config(values={"workflow.auto_target": True}, actor="human")
    return service


def _inflight_target(service: BackendService, label: str = "T") -> str:
    target_id = service.store.target_create(
        label=label, deliverables=["the result"], state="draft", actor="human"
    )["id"]
    draft_to_ready.apply(service.store, target_id, actor="human")
    service.store.set_target_active(target_id, active=True)
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")
    return target_id


def _brief(
    service: BackendService,
    target_id: str,
    role_set: str,
    round: int | None,
    *,
    revision: int = 0,
) -> str:
    return service.store.upsert_communication(
        kind="brief", role_set=role_set, target_id=target_id,
        revision=revision, round=round, payload={"objective": role_set},
    )["id"]


def _round(
    service: BackendService,
    target_id: str,
    role_set: str,
    round: int | None = 0,
    *,
    revision: int = 0,
    **flags: object,
) -> str:
    """A brief and the report that closes it; returns the report's id."""
    brief_id = _brief(service, target_id, role_set, round, revision=revision)
    return service.store.upsert_communication(
        kind="report", role_set=role_set, target_id=target_id,
        revision=revision, round=round, brief_id=brief_id,
        payload={"summary": f"{role_set} done", **flags},
    )["id"]


def _critic_round(
    service: BackendService,
    target_id: str,
    *,
    round: int = 0,
    unapproved_prenode: bool = False,
    **flags: object,
) -> str:
    """The Critic's round: its target-completion verdict passed and, optionally,
    one open prenode judged below the threshold."""
    if unapproved_prenode:
        handle = service.store.store_prenode(
            label_stem="s_channel_integral",
            description="s-channel loop integral",
            content="I(s) at one loop",
            target=target_id,
            revision=0,
        ).draft.draft_handle
        service.store.judge_product(
            product_kind="prenode", product_ref=handle,
            hash=service.store.prenode_live_hash(handle),
            critic_role_set="calculator-critic", verdict="WARNING",
            feedback="dimension check fails", round=round,
            target_id=target_id, revision=0,
        )
    service.store.judge_product(
        product_kind="target_completion", product_ref=target_id,
        hash=service.store.live_product_hash(
            Product(kind="target_completion", ref=target_id)
        ),
        critic_role_set="calculator-critic", verdict="NOISSUE",
        feedback="the deliverables are met", round=round,
        target_id=target_id, revision=0,
    )
    report_id = _round(service, target_id, "calculator-critic", round, **flags)
    service.store.close_round_judgments(
        critic_role_set="calculator-critic", round=round,
        target_id=target_id, revision=0, report_id=report_id,
    )
    return report_id


def _row(service: BackendService, target_id: str) -> dict:
    rows = service._dispatch_state_per_target([])
    return next(row for row in rows if row["target_id"] == target_id)


def _rendered_row(service: BackendService, target_id: str) -> str:
    """The row's line in the status block's render."""
    row = _row(service, target_id)
    text = format_workflow_get_status(
        {
            "serve": {"mode": "full"},
            "subscriptions": {
                "dispatch_state": {
                    "subscription_id": "dispatch_state",
                    "status": "available",
                    "summary": "Dispatch state for 1 active target(s).",
                    "data": {"dispatch_state": [row]},
                    "warnings": [],
                }
            },
            "warnings": [],
        }
    )
    return next(
        line for line in text.splitlines() if line.startswith(f"- {row['label']} [")
    )


# --- A blocked row ------------------------------------------------------------


def test_a_blocked_author_report_names_no_next_dispatch_until_the_resume(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0, blocked=True, blocked_on="a question")
    service._reconcile_inflight_targets()

    row = _row(service, target_id)
    assert row["blocked"] is True
    assert (row["awaiting"], row["next_round"], row["next_dispatch"]) == (None, None, None)
    assert _rendered_row(service, target_id) == (
        "- T [blocked]: author r0 / critic r0 — blocked — resolve before dispatching."
    )
    assert service._active_targets_clause([row]) == "1 active target: 'T' (blocked)"

    service.resume_target(target_id, reason="the question is answered", actor="human")

    row = _row(service, target_id)
    assert row["blocked"] is False
    assert row["next_dispatch"] == {"role_set": "calculator-critic", "round": 0}


def test_a_blocked_and_incomplete_report_reads_blocked_until_the_resume(
    project_root: Path,
) -> None:
    """A blocked checklist item is an unchecked one, so a blocked report is
    incomplete as well: the row reads it blocked, and neither once the user's
    Resume has answered the report."""
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(
        service, target_id, "calculator", 0,
        blocked=True, incomplete=True, blocked_on="a question",
    )
    service._reconcile_inflight_targets()

    row = _row(service, target_id)
    assert (row["blocked"], row["incomplete"]) == (True, False)
    assert _rendered_row(service, target_id) == (
        "- T [blocked]: author r0 / critic r0 — blocked — resolve before dispatching."
    )

    service.resume_target(target_id, reason="the question is answered", actor="human")

    row = _row(service, target_id)
    assert (row["blocked"], row["incomplete"]) == (False, False)
    assert row["next_dispatch"] == {"role_set": "calculator-critic", "round": 0}
    assert _rendered_row(service, target_id) == (
        "- T [ready]: author r0 / critic r0 — next: brief calculator-critic r0."
    )


def _resumed_after_an_incomplete_report(service: BackendService) -> str:
    """An author's incomplete closing report, the target completed by hand and
    then resumed, so the resume names that report as answered."""
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0, incomplete=True)
    assert _row(service, target_id)["incomplete"] is True
    service.complete_target(target_id, actor="human")
    service.resume_target(target_id, reason="go on", actor="human")
    return target_id


def test_an_incomplete_report_a_resume_answered_leaves_the_rows_marker(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _resumed_after_an_incomplete_report(service)

    row = _row(service, target_id)
    assert (row["blocked"], row["incomplete"]) == (False, False)


def test_a_newer_incomplete_report_after_the_resume_reads_incomplete_again(
    project_root: Path,
) -> None:
    """A guard: a report no resume has named stands on its own, before and after
    the resume's answer reached the row's ``incomplete``."""
    service = _service(project_root)
    target_id = _resumed_after_an_incomplete_report(service)
    _round(service, target_id, "calculator-critic", 0, incomplete=True)

    assert _row(service, target_id)["incomplete"] is True


def test_a_blocked_report_with_a_later_brief_open_reads_as_blocked(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0, blocked=True, blocked_on="a question")
    service._reconcile_inflight_targets()
    _brief(service, target_id, "calculator-critic", 0)

    row = _row(service, target_id)
    assert row["mid_dispatch"] is True
    assert _rendered_row(service, target_id) == (
        "- T [blocked]: author r0 / critic r0 — blocked — resolve before dispatching."
    )


# --- A row whose next brief is out ---------------------------------------------


def test_an_open_critic_brief_names_its_id_then_the_next_brief(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0)
    critic_brief = _brief(service, target_id, "calculator-critic", 0)

    assert _rendered_row(service, target_id) == (
        f"- T [inflight]: author r0 / critic r0 — critic brief {critic_brief} is open "
        "— await its report or have a fresh subagent read it."
    )

    service.store.store_prenode(
        label_stem="s_channel_integral",
        description="s-channel loop integral",
        content="I(s) at one loop",
        target=target_id,
        revision=0,
    )
    service.store.upsert_communication(
        kind="report", role_set="calculator-critic", target_id=target_id,
        revision=0, round=0, brief_id=critic_brief, payload={"summary": "reviewed"},
    )

    assert _rendered_row(service, target_id) == (
        "- T [inflight]: author r0 / critic r0 — next: brief calculator r1."
    )


def test_a_stale_critic_brief_reads_as_the_next_dispatch(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0)
    stale = _brief(service, target_id, "calculator-critic", 0)
    _round(service, target_id, "calculator", 1)

    row = _row(service, target_id)
    assert row["mid_dispatch"] is True
    assert row["dispatch_action"]["state"] == "dispatch"
    assert row["next_dispatch"] == {"role_set": "calculator-critic", "round": 2}

    plain = render_subscription({
        "subscription_id": "dispatch_state",
        "data": {"dispatch_state": [row]},
    })
    assert (
        _rendered_row(service, target_id),
        plain[1].strip(),
    ) == (
        "- T [inflight]: author r1 / critic r0 — next: brief calculator-critic r2.",
        "- T [inflight]: author r1 / critic r0; next: dispatch critic",
    )
    proposal = row["next_dispatch"]
    assert "Brief written:" in comm_tools.write_brief(
        service, target_label="T", role_set=proposal["role_set"], round=proposal["round"],
        payload={"objective": "Review", "success_criteria": ["Check the result"],
                 "failure_modes": ["DO NOT skip checks"]},
    )
    assert service.store.brief_is_abandoned(stale)


def test_an_open_brief_in_a_loop_with_no_critic_names_its_id(
    project_root: Path,
) -> None:
    service = _service(project_root, auto_target=True)
    target_id = _inflight_target(service)
    _round(service, target_id, "scout", 0)
    _round(service, target_id, "scout", 1)
    brief_id = _brief(service, target_id, "scout", 2)

    assert _rendered_row(service, target_id) == (
        f"- T [inflight]: author r1, no critic — author brief {brief_id} is open "
        "— await its report or have a fresh subagent read it."
    )

    service.store.upsert_communication(
        kind="report", role_set="scout", target_id=target_id,
        revision=0, round=2, brief_id=brief_id, payload={"summary": "surveyed"},
    )

    assert _rendered_row(service, target_id) == (
        "- T [inflight]: author r2, no critic — next: brief scout r3, "
        "or complete the target."
    )


# --- A loop whose author has no Critic ------------------------------------------


def test_a_scouts_complete_report_awaits_the_scout_and_offers_the_completion(
    project_root: Path,
) -> None:
    service = _service(project_root, auto_target=True)
    target_id = _inflight_target(service)
    _round(service, target_id, "scout", 0)

    row = _row(service, target_id)
    assert row["no_critic"] is True
    assert (row["awaiting"], row["next_round"]) == ("author", 1)
    assert row["next_dispatch"] == {"role_set": "scout", "round": 1}
    assert row["completes_by"] == "target.complete"
    assert _rendered_row(service, target_id) == (
        "- T [inflight]: author r0, no critic — next: brief scout r1, "
        "or complete the target."
    )
    assert service._active_targets_clause([row]) == (
        "1 active target: 'T' (awaiting author r1)"
    )
    assert service._target_loop_continues(target_id) is True


def test_a_scouts_incomplete_report_offers_the_remainder_and_raises_no_act_now_row(
    project_root: Path,
) -> None:
    service = _service(project_root, auto_target=True)
    target_id = _inflight_target(service)
    _round(service, target_id, "scout", 0, incomplete=True)

    row = _row(service, target_id)
    assert row["completes_by"] == "target.accept_incomplete"
    assert _rendered_row(service, target_id) == (
        "- T [inflight]: author r0, no critic — next: brief scout r1, "
        "or accept the remainder; incomplete."
    )
    incomplete = service._subscription_recent_incomplete_warnings()
    assert incomplete["data"]["recent_incomplete_warnings"] == []


def test_a_calculator_whose_critic_is_not_staffed_keeps_its_row(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0)
    staff = [
        {**member, "enabled": False}
        if member.get("roles") == ["calculator"]
        else member
        for member in service.store.load_config()["staff"]
    ]
    service.update_staff_setting(staff)
    service.compose_skills()
    assert service._critic_role_set_for_author("calculator") is None

    row = _row(service, target_id)
    assert row["no_critic"] is False
    assert (row["awaiting"], row["next_dispatch"]) == ("critic", None)
    assert row["dispatch_action"]["state"] == "restaff"
    assert _rendered_row(service, target_id) == (
        "- T [inflight]: author r0 / critic r0 — restaff with the critic the loop awaits."
    )


def test_a_member_holding_the_scout_beside_the_calculator_is_reviewed(
    project_root: Path,
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.update_staff_setting([
        {"uid": "main", "slot": "main", "enabled": True,
         "roles": ["orchestrator", "assistant"]},
        {"uid": "sub", "slot": "subagent", "enabled": True,
         "roles": ["calculator", "scout"]},
    ])
    service.compose_skills()
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator--scout", 0)

    row = _row(service, target_id)
    assert row["no_critic"] is False
    assert row["awaiting"] == "critic"
    assert row["completes_by"] is None


def test_a_critics_incomplete_report_with_every_product_approved_offers_the_remainder(
    project_root: Path,
) -> None:
    service = _service(project_root, auto_target=True)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0)
    _critic_round(service, target_id, incomplete=True)

    row = _row(service, target_id)
    assert row["completes_by"] == "target.accept_incomplete"
    assert _rendered_row(service, target_id) == (
        "- T [inflight]: author r0 / critic r0 — next: brief calculator r1, "
        "or accept the remainder; incomplete."
    )


def test_a_critics_incomplete_report_with_a_product_unapproved_offers_nothing(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0)
    _critic_round(service, target_id, incomplete=True, unapproved_prenode=True)

    row = _row(service, target_id)
    assert row["completes_by"] is None
    assert _rendered_row(service, target_id) == (
        "- T [inflight]: author r0 / critic r0 — next: brief calculator r1; incomplete."
    )


def test_an_authors_incomplete_report_with_the_critic_next_offers_no_acceptance(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0, incomplete=True)

    row = _row(service, target_id)
    assert row["completes_by"] is None
    assert _rendered_row(service, target_id) == (
        "- T [inflight]: author r0 / critic r0 — next: brief calculator-critic r0; "
        "incomplete."
    )


def test_a_ready_and_a_queued_target_name_the_tool_that_completes_them(
    project_root: Path,
) -> None:
    service = _service(project_root, auto_target=True)
    ready = service.store.target_create(
        label="R", deliverables=["the result"], state="draft", actor="human"
    )["id"]
    draft_to_ready.apply(service.store, ready, actor="human")
    service.store.set_target_active(ready, active=True)
    queued = service.store.target_create(
        label="Q", deliverables=["the result"], state="draft", actor="human"
    )["id"]
    draft_to_ready.apply(service.store, queued, actor="human")
    service.store.set_target_active(queued, active=True)
    ready_to_queued.apply(service.store, queued, actor="system")
    _round(service, ready, "scout", 0)
    _round(service, queued, "scout", 0, incomplete=True)

    assert service.store.target_get(ready)["state"] == "ready"
    assert service.store.target_get(queued)["state"] == "queued"
    assert _row(service, ready)["completes_by"] == "target.complete"
    assert _row(service, queued)["completes_by"] == "target.accept_incomplete"


def test_a_closed_loop_names_no_tool(project_root: Path) -> None:
    """Nothing is unmet and the loop has a Critic: the system completes it."""
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0)
    _critic_round(service, target_id)

    row = _row(service, target_id)
    assert row["loop_closed"] is True
    assert row["completes_by"] is None
    assert _rendered_row(service, target_id) == (
        "- T [inflight]: author r0 / critic r0 — loop closed — nothing to dispatch."
    )


def test_a_row_evaluates_the_conditions_of_completion_once(
    project_root: Path, monkeypatch
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0)
    _critic_round(service, target_id, incomplete=True, unapproved_prenode=True)
    calls: list[str] = []
    evaluate = service._completion_conditions

    def counted(target: str, brief=None, **settings):
        calls.append(target)
        return evaluate(target, brief, **settings)

    monkeypatch.setattr(service, "_completion_conditions", counted)

    row = _row(service, target_id)

    assert calls == [target_id]
    assert row["incomplete"] is True
    assert row["completes_by"] is None


def test_a_state_with_no_acceptance_edge_names_no_tool(project_root: Path) -> None:
    """A blocked target whose newest report is a straggler's complete one: the
    conditions are met, but no acceptance edge leaves ``blocked``."""
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "scout", 0, blocked=True, blocked_on="no access")
    service._reconcile_inflight_targets()
    assert service.store.target_get(target_id)["state"] == "blocked"
    _round(service, target_id, "scout", 1)

    row = _row(service, target_id)
    assert row["blocked"] is False
    assert service._completion_conditions(target_id).unmet == ()
    assert row["completes_by"] is None


# --- The loop's author in a mixed history --------------------------------------


def test_a_curators_report_after_a_completed_loop_is_never_the_rows_author(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0)
    _critic_round(service, target_id)
    service._reconcile_inflight_targets()
    assert service.store.target_get(target_id)["state"] == "completed"
    _round(service, target_id, "curator", 1)

    service.resume_target(target_id, reason="another pass", actor="human")

    row = _row(service, target_id)
    assert row["latest_round_by_role"] == {"calculator": 0, "calculator-critic": 0}
    assert row["no_critic"] is False
    assert row["next_dispatch"] == {"role_set": "calculator", "round": 1}


# --- A reopened target -------------------------------------------------------------


def _reopened_key(service: BackendService) -> bool:
    state, _ = service._derive_serve_state(
        config=service.store.load_config(), role_set_key="orchestrator", session_id=None
    )
    return state["state.reopened_target_active"]


def _bumped(service: BackendService, target_id: str) -> None:
    service.target_update(target_id, actor="human", deliverables=["a reworked result"])
    assert service.store.target_get(target_id)["revision"] == 1


def test_an_analysts_report_on_the_new_revision_leaves_the_row_and_key_reopened(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0)
    _critic_round(service, target_id, unapproved_prenode=True)
    _bumped(service, target_id)
    assert "analyst" in service._analyst_role_set_keys()
    _round(service, target_id, "analyst", 0, revision=1)

    assert _row(service, target_id)["reopened"] is True
    assert _reopened_key(service) is True

    _round(service, target_id, "calculator", 0, revision=1)

    assert _row(service, target_id)["reopened"] is False
    assert _reopened_key(service) is False


def test_a_roundless_report_of_the_loop_on_the_new_revision_clears_both(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "scout", 0)
    _bumped(service, target_id)
    assert _row(service, target_id)["reopened"] is True
    assert _reopened_key(service) is True

    _round(service, target_id, "scout", None, revision=1)

    assert _row(service, target_id)["reopened"] is False
    assert _reopened_key(service) is False


def test_a_revision_with_no_earlier_report_is_not_reopened(project_root: Path) -> None:
    """The bump rode a prenode, not a report: no earlier revision has a report
    for the continuation to build on, an Analyst's on the new one apart."""
    service = _service(project_root)
    target_id = _inflight_target(service)
    service.store.store_prenode(
        label_stem="s_channel_integral",
        description="s-channel loop integral",
        content="I(s) at one loop",
        target=target_id,
        revision=0,
    )
    _bumped(service, target_id)
    _round(service, target_id, "analyst", 0, revision=1)

    assert _row(service, target_id)["reopened"] is False
    assert _reopened_key(service) is False


# --- The headline ----------------------------------------------------------------


def test_the_headline_counts_every_active_target() -> None:
    rows = [
        {"label": "A", "awaiting": "author", "next_round": 0,
         "loop_closed": False, "blocked": False},
        {"label": "B", "awaiting": "critic", "next_round": 1,
         "loop_closed": False, "blocked": False},
        {"label": "C", "awaiting": None, "next_round": None,
         "loop_closed": True, "blocked": False},
        {"label": "D", "awaiting": None, "next_round": None,
         "loop_closed": False, "blocked": True},
    ]

    assert BackendService._active_targets_clause(rows) == (
        "4 active targets: 'A' (awaiting author r0), 'B' (awaiting critic r1), "
        "'C' (loop closed), +1 more"
    )
    assert BackendService._active_targets_clause(rows[2:]) == (
        "2 active targets: 'C' (loop closed), 'D' (blocked)"
    )
    assert BackendService._active_targets_clause([]) is None


def test_a_quiet_serve_restates_the_clause_its_digest_holds(project_root: Path) -> None:
    service = _service(project_root)
    _inflight_target(service)
    first = service.get_workflow_status(role_set=MAIN, session_id="s1")
    clause = "1 active target: 'T' (awaiting author r0)"
    assert first["serve"]["active_targets"] == clause

    quiet = service.get_workflow_status(role_set=MAIN, session_id="s1")

    assert quiet["serve"]["mode"] == "delta"
    assert "dispatch_state" not in quiet["subscriptions"]
    assert quiet["serve"]["active_targets"] == clause
    text = format_workflow_get_status(quiet)
    assert "Nothing changed since your last workflow.get_status." in text
    assert clause in text


def test_a_digest_that_holds_the_earlier_key_restates_no_clause(
    project_root: Path,
) -> None:
    service = _service(project_root)
    _inflight_target(service)
    first = service.get_workflow_status(role_set=MAIN, session_id="s1")
    assert first["serve"]["active_targets"] == (
        "1 active target: 'T' (awaiting author r0)"
    )
    cursor = service.store.load_serve_cursor("s1")
    digest = dict(cursor["digest"])
    clause = digest.pop("active_targets")
    digest["loops"] = clause.replace("active target", "loop in flight")
    service.store.write_serve_cursor(
        "s1",
        revisions=cursor["revisions"],
        settings=cursor["settings"],
        instructions=cursor["instructions"],
        digest=digest,
    )

    quiet = service.get_workflow_status(role_set=MAIN, session_id="s1")

    assert quiet["serve"]["mode"] == "delta"
    assert "dispatch_state" not in quiet["subscriptions"]
    assert quiet["serve"]["active_targets"] is None
    text = format_workflow_get_status(quiet)
    assert "active target" not in text
    assert "in flight" not in text
