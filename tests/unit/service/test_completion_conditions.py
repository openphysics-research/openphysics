"""The conditions of a target's completion, read from the loop's reports.

One function answers what is unmet of a target's completion, every condition
at once, and the system's verdict rests on it. The loop's reports are the
current revision's less an abandoned dispatch's and an Analyst's, and, where a
reviewed role set has reported, those of reviewed role sets alone: an
Analyst's report, or a Curator's on a reviewed loop's target, closes no loop,
and a resume answers the loop's closing report. Whether a loop has a Critic is
read from the roles' ``reviews`` declarations. The fixture composes skills so
the role-set keys resolve against the manifest.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from openphysics.logging import read_log_records
from openphysics.service import (
    AUTHOR_CLOSING,
    BRIEF_OPEN,
    NO_CLOSING_REPORT,
    REPORT_INCOMPLETE,
    BackendService,
)
from openphysics.store.product_judgments import Product
from openphysics.workflow.transitions import (
    draft_to_ready,
    inflight_to_blocked,
    queued_to_inflight,
    ready_to_queued,
)

LABEL = "Phi4 one-loop beta"

#: A role-set key no retained manifest resolves: a loop whose author reported
#: under it names no next dispatch.
UNRESOLVABLE_AUTHOR_KEY = "calculator@retired"


def _service(project_root: Path, *, auto_target: bool = False) -> BackendService:
    """``auto_target`` turns the effective ``workflow.auto_target`` on, under
    which an agent's ``target.complete`` and ``target.accept_incomplete``
    commit."""
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    if auto_target:
        service.set_config(values={"workflow.auto_target": True}, actor="human")
    return service


def _unmet(service: BackendService, target_id: str) -> str:
    """The clauses :meth:`_completion_conditions` finds unmet, in its order."""
    return "; ".join(
        condition.clause
        for condition in service._completion_conditions(target_id).unmet
    )


def _inflight_target(service: BackendService, label: str = LABEL) -> str:
    target_id = service.store.target_create(
        label=label, deliverables=["beta function"], state="draft", actor="human"
    )["id"]
    draft_to_ready.apply(service.store, target_id, actor="human")
    service.store.set_target_active(target_id, active=True)
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")
    return target_id


def _brief(service: BackendService, target_id: str, role_set: str, round: int) -> str:
    return service.store.upsert_communication(
        kind="brief", role_set=role_set, target_id=target_id,
        revision=0, round=round, payload={"objective": role_set},
    )["id"]


def _report(
    service: BackendService,
    target_id: str,
    role_set: str,
    round: int | None,
    brief_id: str,
    **flags: object,
) -> str:
    return service.store.upsert_communication(
        kind="report", role_set=role_set, target_id=target_id,
        revision=0, round=round, brief_id=brief_id,
        payload={"summary": f"{role_set} done", **flags},
    )["id"]


def _round(
    service: BackendService,
    target_id: str,
    role_set: str,
    round: int | None = 0,
    **flags: object,
) -> str:
    """A brief and the report that closes it; returns the report's id."""
    return _report(
        service, target_id, role_set, round, _brief(service, target_id, role_set, round),
        **flags,
    )


def _critic_round(
    service: BackendService,
    target_id: str,
    *,
    round: int = 0,
    unapproved_prenode: bool = False,
    **flags: object,
) -> str:
    """The Critic's round: its target-completion verdict passed and, optionally,
    one open prenode judged below the threshold; ``flags`` go on its report.
    Returns the report's id."""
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
    return next((row for row in rows if row["target_id"] == target_id), {})


def _serve_keys(service: BackendService) -> bool:
    state, _ = service._derive_serve_state(
        config=service.store.load_config(), role_set_key="orchestrator", session_id=None
    )
    return state["state.blocked_or_incomplete_target_active"]


def _blocked_loop(service: BackendService) -> tuple[str, str]:
    """An author's blocked closing report, settled to ``blocked``."""
    target_id = _inflight_target(service)
    report_id = _round(
        service, target_id, "calculator", 0, blocked=True, blocked_on="a question"
    )
    service._reconcile_inflight_targets()
    assert service.store.target_get(target_id)["state"] == "blocked"
    return target_id, report_id


# --- An Analyst's report closes no loop -----------------------------------


def test_an_analyst_report_after_the_critics_passing_one_holds_nothing_back(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator")
    _critic_round(service, target_id)
    _round(service, target_id, "analyst", None)

    service._reconcile_inflight_targets()

    assert service.store.target_get(target_id)["state"] == "completed"


def test_an_analyst_blocked_report_after_an_authors_leaves_the_row_unblocked(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator")
    _round(service, target_id, "analyst", None, blocked=True, blocked_on="unclear")

    service._reconcile_inflight_targets()

    assert service.store.target_get(target_id)["state"] == "inflight"
    assert _row(service, target_id)["blocked"] is False
    assert _serve_keys(service) is False


def test_a_target_nobody_worked_has_no_closing_report_in_an_analysts(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "analyst", None, incomplete=True)

    verdict, reason, reads_closed = service._terminal_verdict_for_target(target_id, None)

    assert (verdict, reason, reads_closed) == (None, "no closing report", False)


def test_an_analysts_brief_on_the_stop_route_reads_the_target_whole(
    project_root: Path,
) -> None:
    """The stop envelope naming an Analyst's brief settles what the
    reconciliation settles: the loop's own reports."""
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator")
    _critic_round(service, target_id)
    analyst_brief = _brief(service, target_id, "analyst", 0)
    _report(service, target_id, "analyst", None, analyst_brief, blocked=True)

    result = service.on_subagent_stop(target_id=target_id, brief_id=analyst_brief)

    assert result["new_state"] == "completed"


# --- An Analyst no longer staffed is still an Analyst ----------------------


def _unstaff_the_analyst(service: BackendService) -> None:
    """Disable the Analyst staff member and recompose: its key leaves the running
    composition and stays in the retained manifests."""
    staff = [
        {**member, "enabled": False} if member.get("roles") == ["analyst"] else member
        for member in service.store.load_config()["staff"]
    ]
    service.update_staff_setting(staff)
    service.compose_skills()
    assert "analyst" not in service.composed_role_set_keys()


@pytest.mark.parametrize("flags", [{}, {"incomplete": True}], ids=["complete", "incomplete"])
def test_an_unstaffed_analysts_report_on_a_target_nobody_worked_is_no_closing_report(
    project_root: Path, flags: dict
) -> None:
    service = _service(project_root, auto_target=True)
    target_id = _inflight_target(service)
    _round(service, target_id, "analyst", None, **flags)
    _unstaff_the_analyst(service)

    assert service._terminal_verdict_for_target(target_id, None) == (
        None,
        "no closing report",
        False,
    )
    assert _unmet(service, target_id) == "no closing report"
    assert (
        f"target '{LABEL}' has no incomplete closing report to accept: no closing report."
        in _accept(service)
    )
    assert service.store.target_get(target_id)["state"] == "inflight"


def test_an_unstaffed_analysts_complete_report_does_not_close_a_scouts_incomplete_loop(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "scout", 0, incomplete=True)
    _round(service, target_id, "analyst", None)
    _unstaff_the_analyst(service)

    assert _unmet(service, target_id) == "the closing report is incomplete"
    assert service.store.target_get(target_id)["state"] == "inflight"


def test_an_unstaffed_analysts_blocked_report_does_not_block_a_scouts_loop(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "scout")
    _round(service, target_id, "analyst", None, blocked=True, blocked_on="unclear")
    _unstaff_the_analyst(service)

    service._reconcile_inflight_targets()

    assert service.store.target_get(target_id)["state"] == "inflight"
    assert _row(service, target_id)["blocked"] is False
    assert _serve_keys(service) is False


def test_an_unstaffed_analysts_open_brief_is_no_loop_in_flight(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "scout")
    _brief(service, target_id, "analyst", 0)
    _unstaff_the_analyst(service)

    assert service._completion_conditions(target_id).unmet == ()
    assert _row(service, target_id)["mid_dispatch"] is False


def test_a_resume_answers_the_loops_blocked_report_past_an_unstaffed_analysts(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    blocked_id = _round(
        service, target_id, "scout", 0, blocked=True, blocked_on="a question"
    )
    service._reconcile_inflight_targets()
    assert service.store.target_get(target_id)["state"] == "blocked"
    _round(service, target_id, "analyst", None)
    _unstaff_the_analyst(service)

    service.resume_target(target_id, reason="the question is answered")

    assert service.store.resume_answered_report_ids(target_id) == {blocked_id}
    assert service.store.list_recent_blockers() == []


def test_the_role_set_readings_follow_a_second_composition(project_root: Path) -> None:
    """The Analyst's keys and the reviewed flag are kept for the composition's
    epoch: a later composition is read, and a key it no longer staffs is still
    resolved from the manifest that staffed it."""
    from openphysics.store import ensure_project

    from tests.conftest import compose_staffing

    ensure_project(project_root)
    service = BackendService(project_root, process="mcp")
    compose_staffing(service, "calculator")
    assert "analyst" not in service._analyst_role_set_keys()
    assert "scout" not in service._role_set_readings().spine
    assert service._role_set_counts_as_reviewed("scout") is False

    compose_staffing(service, "calculator", "analyst", "scout")

    assert "analyst" in service._analyst_role_set_keys()
    assert "scout" in service._role_set_readings().spine
    assert service._role_set_counts_as_reviewed("scout") is False

    compose_staffing(service, "calculator")

    assert "analyst" in service._analyst_role_set_keys()
    assert "scout" in service._role_set_readings().spine
    assert service._role_set_counts_as_reviewed("scout") is False


# --- The report a resume answers ------------------------------------------


@pytest.mark.parametrize("bystander", ["analyst", "curator"])
def test_a_resume_answers_the_loops_blocked_report_not_a_later_bystanders(
    project_root: Path, bystander: str
) -> None:
    """A blocked loop, then a report naming the target by an Analyst, or by a
    Curator on a reviewed loop's target, then the user's Resume: the resume
    answers the blocked report, so the row, the serve key and the list of
    recent blockers are clear."""
    service = _service(project_root)
    target_id, blocked_id = _blocked_loop(service)
    _round(service, target_id, bystander, None)

    service.resume_target(target_id, reason="the question is answered")

    assert service.store.resume_answered_report_ids(target_id) == {blocked_id}
    row = _row(service, target_id)
    assert row["blocked"] is False
    assert row["next_dispatch"] is not None
    assert _serve_keys(service) is False
    assert service.store.list_recent_blockers() == []


def test_a_resume_of_a_completed_target_answers_the_critics_closing_report(
    project_root: Path,
) -> None:
    """The Curator runs once the target is completed; its report is no part of
    the loop the user resumes."""
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator")
    critic_id = _critic_round(service, target_id)
    service._reconcile_inflight_targets()
    assert service.store.target_get(target_id)["state"] == "completed"
    _round(service, target_id, "curator", None)

    service.resume_target(target_id, reason="one more review pass")

    assert service.store.resume_answered_report_ids(target_id) == {critic_id}


def test_a_resume_records_nothing_where_the_loop_has_no_report(
    project_root: Path,
) -> None:
    """A hand-completed target whose one report is an Analyst's."""
    service = _service(project_root)
    other = service.store.target_create(
        label="Hand completed", deliverables=["d"], state="draft", actor="human"
    )["id"]
    _round(service, other, "analyst", None)
    service.complete_target(other, reason="done by hand")

    service.resume_target(other, reason="more work after all")

    assert service.store.resume_answered_report_ids(other) == set()
    rows = [
        entry
        for entry in service.store.get_change_log(limit=100)
        if entry.target_id == other and entry.operation == "resume"
    ]
    assert {entry.field for entry in rows} == {"state"}


@pytest.mark.parametrize("actor", ["human", "agent"])
def test_accept_blocked_accepts_the_loops_blocked_report_under_an_analysts(
    project_root: Path, actor: str
) -> None:
    service = _service(project_root)
    service.set_config(values={"workflow.auto_target": True}, actor="human")
    target_id, _ = _blocked_loop(service)
    _round(service, target_id, "analyst", None)

    result = service.accept_blocked(target_id, reason="non-essential", actor=actor)

    assert result["state"] == "completed"


def _blocked_with_an_analysts_report_alone(service: BackendService) -> str:
    target_id = _inflight_target(service)
    _round(service, target_id, "analyst", None)
    inflight_to_blocked.apply(service.store, target_id, actor="system")
    return target_id


@pytest.mark.parametrize(
    ("build", "clause"),
    [
        (_inflight_target, "the target is inflight"),
        (_blocked_with_an_analysts_report_alone, "no closing report"),
        (
            lambda s: _blocked_with_a_later_report(s),
            "the closing report is not blocked",
        ),
    ],
    ids=["inflight", "no-closing-report", "not-blocked"],
)
def test_accept_blocked_refuses_naming_the_target_by_its_label(
    project_root: Path, build, clause: str
) -> None:
    from openphysics.mcp import target_tools

    service = _service(project_root)
    _set(service, "workflow.auto_target", True)
    target_id = build(service)
    state_before = service.store.target_get(target_id)["state"]

    text = target_tools.target_accept_blocked(service, label=LABEL, reason="non-essential")

    assert f"target '{LABEL}' cannot be accepted as blocked: {clause}." in text
    assert target_id not in text
    assert service.store.target_get(target_id)["state"] == state_before


def test_resume_refuses_naming_the_target_by_its_label(project_root: Path) -> None:
    from openphysics.mcp import target_tools

    service = _service(project_root)
    _set(service, "workflow.auto_target", True)
    target_id = _inflight_target(service)

    text = target_tools.target_resume(service, label=LABEL, reason="go on")

    assert (
        f"target '{LABEL}' cannot be resumed: the target is inflight; a resume "
        "continues a blocked or a completed target." in text
    )
    assert target_id not in text
    assert service.store.target_get(target_id)["state"] == "inflight"


# --- Whether a loop has a Critic, and the conditions all at once -------------


def test_an_author_whose_critic_is_not_staffed_is_still_reviewed(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator")
    staff = [
        {**member, "enabled": False}
        if member.get("roles") == ["calculator"]
        else member
        for member in service.store.load_config()["staff"]
    ]
    service.update_staff_setting(staff)
    service.compose_skills()
    assert service._critic_role_set_for_author("calculator") is None

    conditions = service._completion_conditions(target_id)

    assert conditions.has_critic is True
    assert [c.code for c in conditions.unmet] == [AUTHOR_CLOSING]


def test_a_closing_report_whose_role_set_does_not_resolve_is_unmet(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, UNRESOLVABLE_AUTHOR_KEY)

    verdict, reason, _ = service._terminal_verdict_for_target(target_id, None)

    assert verdict is None
    assert reason == (
        "the closing report's role set 'calculator@retired' does not resolve "
        "to a staff member"
    )


def test_a_role_set_that_does_not_resolve_counts_as_reviewed(
    project_root: Path,
) -> None:
    """A Curator's report after a report under a key no manifest resolves is no
    part of the loop: the unresolved key holds the review gate."""
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, UNRESOLVABLE_AUTHOR_KEY)
    _round(service, target_id, "curator", None)

    conditions = service._completion_conditions(target_id)

    assert conditions.has_critic is True
    assert conditions.closing["role_set"] == UNRESOLVABLE_AUTHOR_KEY


def test_every_unmet_condition_is_listed_not_the_first_alone(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "scout", 0, incomplete=True)
    _brief(service, target_id, "scout", 1)

    conditions = service._completion_conditions(target_id)

    assert [c.code for c in conditions.unmet] == [BRIEF_OPEN, REPORT_INCOMPLETE]
    assert [c.clause for c in conditions.unmet] == [
        "another brief of the target is open",
        "the closing report is incomplete",
    ]
    assert conditions.has_critic is False


def test_a_scouts_complete_loop_stays_inflight_with_its_own_reason(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "scout")

    service._reconcile_inflight_targets()

    assert service.store.target_get(target_id)["state"] == "inflight"
    assert service._terminal_verdict_for_target(target_id, None) == (
        None,
        "the loop has no Critic",
        False,
    )
    assert service._completion_conditions(target_id).unmet == ()


# --- A reviewed loop: the verdict, its reason and the reads-closed answer -----


def _no_report(service: BackendService) -> str:
    target_id = _inflight_target(service)
    _brief(service, target_id, "calculator", 0)
    return target_id


def _open_brief(service: BackendService) -> str:
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator")
    _brief(service, target_id, "calculator-critic", 0)
    return target_id


def _resume_answered(service: BackendService) -> str:
    target_id, _ = _blocked_loop(service)
    service.resume_target(target_id, reason="answered")
    return target_id


def _blocked(service: BackendService) -> str:
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0, blocked=True)
    return target_id


def _incomplete(service: BackendService) -> str:
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0, incomplete=True)
    return target_id


def _author_closing(service: BackendService) -> str:
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator")
    return target_id


def _unapproved(service: BackendService) -> str:
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator")
    _critic_round(service, target_id, unapproved_prenode=True)
    return target_id


def _unapproved_stalled(service: BackendService) -> str:
    target_id = _inflight_target(service)
    _round(service, target_id, UNRESOLVABLE_AUTHOR_KEY)
    _critic_round(service, target_id, unapproved_prenode=True)
    from tests.conftest import compose_staffing

    compose_staffing(service, "writer")
    return target_id


def _all_approved(service: BackendService) -> str:
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator")
    _critic_round(service, target_id)
    return target_id


def _blocked_and_incomplete(service: BackendService) -> str:
    """A blocked report leaves a checklist item unchecked, so it is incomplete too."""
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0, blocked=True, incomplete=True)
    return target_id


def _stalled_critic(service: BackendService, **flags: object) -> str:
    """A Critic's closing report with a product it has not approved, after an
    author under a key no retained manifest resolves: the record names no next
    dispatch, so only the closing report's own standing decides reads-closed."""
    target_id = _inflight_target(service)
    _round(service, target_id, UNRESOLVABLE_AUTHOR_KEY)
    _critic_round(service, target_id, unapproved_prenode=True, **flags)
    return target_id


def _critic_incomplete(service: BackendService) -> str:
    return _stalled_critic(service, incomplete=True)


def _critic_blocked(service: BackendService) -> str:
    return _stalled_critic(service, blocked=True, blocked_on="a question")


def _critic_answered(service: BackendService) -> str:
    """The user marked the target completed, then resumed it: the resume answers
    the Critic's closing report."""
    target_id = _stalled_critic(service)
    service.complete_target(target_id, reason="done by hand")
    service.resume_target(target_id, reason="one more round")
    return target_id


def _critic_brief_open(service: BackendService) -> str:
    target_id = _stalled_critic(service)
    _brief(service, target_id, UNRESOLVABLE_AUTHOR_KEY, 1)
    return target_id


@pytest.mark.parametrize(
    ("build", "expected"),
    [
        (_no_report, (None, "no closing report", False)),
        (_open_brief, (None, "another brief of the target is open", False)),
        (
            _resume_answered,
            (None, "the closing report was answered by a resume", False),
        ),
        (_blocked, ("blocked", "the closing report is blocked", False)),
        (_incomplete, (None, "the closing report is incomplete", False)),
        (
            _author_closing,
            (None, "the closing report is the author's, not the Critic's", False),
        ),
        (
            _unapproved,
            (None, "the Critic has not approved every product: draft:", False),
        ),
        (
            _unapproved_stalled,
            (None, "the Critic has not approved every product: draft:", True),
        ),
        (_all_approved, ("completed", "closing report passed the review gate", False)),
        (_blocked_and_incomplete, ("blocked", "the closing report is blocked", False)),
        (_critic_incomplete, (None, "the closing report is incomplete", False)),
        (_critic_blocked, ("blocked", "the closing report is blocked", False)),
        (
            _critic_answered,
            (None, "the closing report was answered by a resume", False),
        ),
        (_critic_brief_open, (None, "another brief of the target is open", False)),
    ],
    ids=lambda value: getattr(value, "__name__", None),
)
def test_a_reviewed_loops_verdict_in_every_state(
    project_root: Path, build, expected: tuple
) -> None:
    """The verdict and the reads-closed answer in each state; the reason is the
    first unmet condition's clause."""
    service = _service(project_root)
    target_id = build(service)

    verdict, reason, reads_closed = service._terminal_verdict_for_target(target_id, None)

    assert (verdict, reads_closed) == (expected[0], expected[2])
    assert reason.startswith(expected[1])
    first = service._completion_conditions(target_id).unmet
    if verdict != "completed":
        assert first and first[0].clause == reason
    if build is _no_report:
        assert first[0].code == NO_CLOSING_REPORT


@pytest.mark.parametrize(
    "build",
    [_critic_incomplete, _critic_blocked, _critic_answered, _critic_brief_open],
    ids=lambda value: getattr(value, "__name__", None),
)
def test_a_critics_closing_report_that_does_not_stand_raises_no_refusal(
    project_root: Path, build
) -> None:
    """With nothing left to dispatch, a Critic's closing report that is
    incomplete, blocked, answered by a resume or followed by an open brief is
    no stall: the row carries no refusal datum and nothing is logged."""
    service = _service(project_root)
    target_id = build(service)

    service._reconcile_inflight_targets()

    assert _row(service, target_id)["completion_blocked_reason"] is None
    assert [
        record
        for record in read_log_records(service.paths)
        if record.get("event") == "completion_refused"
    ] == []


def test_the_first_five_unapproved_products_are_named_and_the_rest_counted(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator")
    for index in range(7):
        service.store.store_prenode(
            label_stem=f"loop_integral_{index}",
            description=f"loop integral {index}",
            content=f"I_{index}(s)",
            target=target_id,
            revision=0,
        )
    _critic_round(service, target_id)
    refs = service.unapproved_products(target_id, "calculator-critic")
    assert len(refs) == 7

    _, reason, _ = service._terminal_verdict_for_target(target_id, None)

    assert reason == (
        f"the Critic has not approved every product: {', '.join(refs[:5])} (+2 more)"
    )


def test_a_curators_brief_on_the_stop_route_reads_the_target_whole(
    project_root: Path,
) -> None:
    """A stop naming the brief of a role set with no Critic, on a target a
    reviewed loop worked, settles what the reconciliation settles: the loop's
    own reports, which the Critic closed."""
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator")
    _critic_round(service, target_id)
    curator_brief = _brief(service, target_id, "curator", 1)
    _report(service, target_id, "curator", 1, curator_brief)

    result = service.on_subagent_stop(target_id=target_id, brief_id=curator_brief)

    assert result["new_state"] == "completed"


# --- target.complete -------------------------------------------------------


def _complete(service: BackendService, label: str = LABEL) -> str:
    """The agent's ``target.complete``, through the MCP tool and its formatter."""
    from openphysics.mcp import target_tools

    return target_tools.target_complete(service, label=label, reason="the work is done")


def _accept(service: BackendService, label: str = LABEL) -> str:
    from openphysics.mcp import target_tools

    return target_tools.target_accept_incomplete(
        service, label=label, reason="the remainder is not needed"
    )


def _confirm_done_raised_and_open(service: BackendService, target_id: str) -> bool:
    item_id = f"target_completed:{target_id}"
    items = {item["id"] for item in service.get_attention()["items"]}
    return item_id in items and item_id not in service.store.list_acked_attention_ids()


def _last_completion_row(service: BackendService, target_id: str):
    return next(
        entry
        for entry in service.store.get_change_log(limit=100)
        if entry.target_id == target_id
        and entry.field == "state"
        and entry.new_value == "completed"
    )


def _set(service: BackendService, path: str, value: bool) -> None:
    service.set_config(values={path: value}, actor="human")


#: ``target.complete``'s refusal with the effective ``workflow.auto_target`` off.
_SETTING_OFF_REFUSAL = (
    "completing a target or accepting an incomplete report's remainder is the "
    "user's decision: it is committable by agents only under the effective "
    "workflow.auto_target setting (or workflow.full_auto). Ask the user to use "
    "the dashboard's Mark completed, or to enable the setting."
)


def _refused_with_the_setting_off(text: str) -> bool:
    return _SETTING_OFF_REFUSAL in " ".join(text.split())


def _completion_rows(service: BackendService, target_id: str) -> list:
    return [
        entry
        for entry in service.store.get_change_log(limit=100)
        if entry.target_id == target_id
        and entry.field == "state"
        and entry.new_value == "completed"
    ]


def test_target_complete_with_the_setting_off_refuses_a_scouts_finished_loop(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "scout")
    tagged: list[str] = []
    service._tag_completed_target = tagged.append  # type: ignore[method-assign]

    text = _complete(service)

    assert _refused_with_the_setting_off(text)
    assert service.store.target_get(target_id)["state"] == "inflight"
    assert _completion_rows(service, target_id) == []
    assert tagged == []


@pytest.mark.parametrize(
    ("build", "clauses"),
    [
        (lambda s: _inflight_target(s), "no closing report"),
        (
            lambda s: (_round(s, t := _inflight_target(s), "scout"),
                       _brief(s, t, "scout", 1), t)[-1],
            "another brief of the target is open",
        ),
        (
            lambda s: (_round(s, t := _inflight_target(s), "scout", 0, blocked=True), t)[-1],
            "the closing report is blocked",
        ),
        (
            lambda s: (_round(s, t := _inflight_target(s), "scout", 0, incomplete=True), t)[-1],
            "the closing report is incomplete",
        ),
        (
            lambda s: (
                _round(s, t := _inflight_target(s), "scout", 0, incomplete=True),
                _brief(s, t, "scout", 1),
                t,
            )[-1],
            "another brief of the target is open; the closing report is incomplete",
        ),
    ],
    ids=["no-report", "open-brief", "blocked", "incomplete", "two-unmet"],
)
def test_the_conditions_name_each_unmet_condition_of_a_scouts_loop(
    project_root: Path, build, clauses: str
) -> None:
    service = _service(project_root)
    target_id = build(service)

    assert _unmet(service, target_id) == clauses


def test_the_conditions_name_a_report_a_resume_answered(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0, blocked=True)
    service._reconcile_inflight_targets()
    service.resume_target(target_id, reason="answered")

    assert _unmet(service, target_id) == (
        "the closing report was answered by a resume; the closing report is "
        "blocked; the closing report is the author's, not the Critic's"
    )
    assert service.store.target_get(target_id)["state"] == "ready"


def test_target_complete_with_the_setting_off_refuses_a_reviewed_loop_its_critic_passed(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator")
    _critic_round(service, target_id)

    assert _refused_with_the_setting_off(_complete(service))
    assert service.store.target_get(target_id)["state"] == "inflight"
    assert _completion_rows(service, target_id) == []


@pytest.mark.parametrize(
    ("build", "clause"),
    [
        (_unapproved, "the Critic has not approved every product: draft:"),
        (_author_closing, "the closing report is the author's, not the Critic's"),
    ],
    ids=["unapproved", "author"],
)
def test_the_conditions_name_a_reviewed_loops_gate_clause(
    project_root: Path, build, clause: str
) -> None:
    service = _service(project_root)
    target_id = build(service)

    assert _unmet(service, target_id).startswith(clause)
    assert service.store.target_get(target_id)["state"] == "inflight"


def test_the_conditions_hold_an_author_whose_critic_is_not_staffed_to_its_critic(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator")
    staff = [
        {**member, "enabled": False} if member.get("roles") == ["calculator"] else member
        for member in service.store.load_config()["staff"]
    ]
    service.update_staff_setting(staff)
    service.compose_skills()

    assert _unmet(service, target_id) == (
        "the closing report is the author's, not the Critic's"
    )


def test_the_conditions_name_a_role_set_that_does_not_resolve(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, UNRESOLVABLE_AUTHOR_KEY)

    assert _unmet(service, target_id) == (
        "the closing report's role set 'calculator@retired' does not resolve to "
        "a staff member"
    )


@pytest.mark.parametrize("flags", [{}, {"incomplete": True}], ids=["complete", "incomplete"])
def test_an_analysts_report_on_a_target_nobody_worked_is_no_closing_report(
    project_root: Path, flags: dict
) -> None:
    service = _service(project_root, auto_target=True)
    target_id = _inflight_target(service)
    _round(service, target_id, "analyst", None, **flags)

    assert _unmet(service, target_id) == "no closing report"
    assert (
        f"target '{LABEL}' has no incomplete closing report to accept: no closing report."
        in _accept(service)
    )
    assert service.store.target_get(target_id)["state"] == "inflight"


def test_the_conditions_name_a_blocked_authors_report_and_the_gate(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id, _ = _blocked_loop(service)

    assert _unmet(service, target_id) == (
        "the closing report is blocked; the closing report is the author's, not "
        "the Critic's"
    )
    assert service.store.target_get(target_id)["state"] == "blocked"


def _blocked_with_a_later_report(service: BackendService, **flags: object) -> str:
    """A Scout's blocked report settled the target ``blocked``; a later Scout
    report, carrying ``flags``, is now the loop's closing report."""
    target_id = _inflight_target(service)
    _round(service, target_id, "scout", 0, blocked=True, blocked_on="a question")
    service._reconcile_inflight_targets()
    assert service.store.target_get(target_id)["state"] == "blocked"
    _round(service, target_id, "scout", 1, **flags)
    return target_id


def test_accept_incomplete_refuses_a_blocked_target_whose_closing_report_is_complete(
    project_root: Path,
) -> None:
    service = _service(project_root, auto_target=True)
    target_id = _blocked_with_a_later_report(service)

    assert (
        f"target '{LABEL}' has no incomplete closing report to accept: the closing "
        "report is complete." in _accept(service)
    )
    assert service.store.target_get(target_id)["state"] == "blocked"


def test_accept_incomplete_refuses_a_blocked_target_by_its_state(
    project_root: Path,
) -> None:
    """The blocked target stays the user's: the acceptance of its incomplete
    closing report is not ``accept_blocked``."""
    service = _service(project_root, auto_target=True)
    target_id = _blocked_with_a_later_report(service, incomplete=True)

    assert f"target '{LABEL}' cannot be completed: the target is blocked." in _accept(
        service
    )
    assert service.store.target_get(target_id)["state"] == "blocked"


@pytest.mark.parametrize("state", ["ready", "queued"])
def test_target_complete_with_the_setting_off_refuses_a_ready_or_queued_target(
    project_root: Path, state: str
) -> None:
    service = _service(project_root)
    target_id = _ready(service)
    service.store.set_target_active(target_id, active=True)
    if state == "queued":
        ready_to_queued.apply(service.store, target_id, actor="system")
    _round(service, target_id, "scout")

    assert _refused_with_the_setting_off(_complete(service))
    assert service.store.target_get(target_id)["state"] == state
    assert _completion_rows(service, target_id) == []


def _repository_with_a_round_commit(root: Path) -> str:
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True, check=True
        ).stdout

    git("init", "-q")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    (root / "calculations").mkdir(exist_ok=True)
    (root / "calculations" / "work.md").write_text("round work")
    git("add", "-A")
    git("commit", "-q", "-m", "round 0")
    return git("rev-parse", "HEAD").strip()


@pytest.mark.parametrize("setting", [False, True], ids=["setting-off", "setting-on"])
def test_target_complete_tags_the_round_commit_on_a_real_repository(
    project_root: Path, setting: bool
) -> None:
    """On, with the Critic's brief still open, the completion tags the commit
    the author's report carries; off, after the Critic passed everything, the
    tool refuses and nothing is tagged."""
    from openphysics.project import target_dir_id

    service = _service(project_root)
    sha = _repository_with_a_round_commit(project_root)
    _set(service, "workflow.auto_target", setting)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0, git_commit=sha)
    if setting:
        _brief(service, target_id, "calculator-critic", 0)
    else:
        _critic_round(service, target_id)

    text = _complete(service)

    tags = subprocess.run(
        ["git", "-C", str(project_root), "tag", "--points-at", sha],
        capture_output=True, text=True, check=True,
    ).stdout.split()
    if setting:
        assert service.store.target_get(target_id)["state"] == "completed"
        assert f"target/{target_dir_id(target_id)}.0" in tags
    else:
        assert _refused_with_the_setting_off(text)
        assert service.store.target_get(target_id)["state"] == "inflight"
        assert f"target/{target_dir_id(target_id)}.0" not in tags


@pytest.mark.parametrize("setting", ["workflow.auto_target", "workflow.full_auto"])
def test_both_tools_refuse_a_completed_target(project_root: Path, setting: str) -> None:
    service = _service(project_root)
    _set(service, setting, True)
    _all_approved(service)
    service._reconcile_inflight_targets()

    assert f"target '{LABEL}' is already completed." in _complete(service)
    assert f"target '{LABEL}' is already completed." in _accept(service)


def _draft(service: BackendService) -> str:
    return service.store.target_create(
        label=LABEL, deliverables=["d"], state="draft", actor="human"
    )["id"]


def _ready(service: BackendService) -> str:
    target_id = _draft(service)
    draft_to_ready.apply(service.store, target_id, actor="human")
    return target_id


def _inflight_mid_loop(service: BackendService) -> str:
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator")
    _brief(service, target_id, "calculator-critic", 0)
    return target_id


def _blocked_target(service: BackendService) -> str:
    return _blocked_loop(service)[0]


@pytest.mark.parametrize("setting", ["workflow.auto_target", "workflow.full_auto"])
@pytest.mark.parametrize(
    "build", [_draft, _ready, _inflight_mid_loop, _blocked_target],
    ids=["draft", "ready", "inflight-brief-open", "blocked"],
)
def test_target_complete_under_the_setting_has_the_reach_of_mark_completed(
    project_root: Path, setting: str, build
) -> None:
    service = _service(project_root)
    _set(service, setting, True)
    target_id = build(service)
    state_before = service.store.target_get(target_id)["state"]
    tagged: list[str] = []
    service._tag_completed_target = tagged.append  # type: ignore[method-assign]

    _complete(service)

    assert service.store.target_get(target_id)["state"] == "completed"
    row = _last_completion_row(service, target_id)
    assert (row.operation, row.actor, row.old_value, row.reason) == (
        "hand_complete",
        "agent",
        state_before,
        "the work is done",
    )
    assert tagged == [target_id]
    assert _confirm_done_raised_and_open(service, target_id)


def test_the_humans_mark_completed_still_acknowledges_the_item(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _ready(service)

    service.complete_target(target_id, reason="done", actor="human")

    assert f"target_completed:{target_id}" in service.store.list_acked_attention_ids()


# --- target.accept_incomplete ----------------------------------------------


def _incomplete_critic_round(
    service: BackendService, *, unapproved_prenode: bool = False
) -> str:
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator")
    _critic_round(service, target_id, unapproved_prenode=unapproved_prenode)
    report = service.current_target_revision_reports(target_id)[-1]
    service.store.upsert_communication(
        kind="report", role_set="calculator-critic", target_id=target_id,
        revision=0, round=0, brief_id=report["brief_id"],
        payload={**report["payload"], "incomplete": True},
    )
    return target_id


@pytest.mark.parametrize("actor", ["agent", "human"])
def test_accept_incomplete_completes_a_critics_incomplete_report_with_every_product_approved(
    project_root: Path, actor: str
) -> None:
    service = _service(project_root, auto_target=True)
    target_id = _incomplete_critic_round(service)

    service.accept_incomplete_report(target_id, reason="fine", actor=actor)

    assert service.store.target_get(target_id)["state"] == "completed"
    assert _last_completion_row(service, target_id).actor == actor


@pytest.mark.parametrize("actor", ["agent", "human"])
def test_accept_incomplete_completes_a_scouts_incomplete_report(
    project_root: Path, actor: str
) -> None:
    service = _service(project_root, auto_target=True)
    target_id = _inflight_target(service)
    _round(service, target_id, "scout", 0, incomplete=True)

    service.accept_incomplete_report(target_id, reason="enough", actor=actor)

    assert service.store.target_get(target_id)["state"] == "completed"


def _author_incomplete(service: BackendService) -> str:
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0, incomplete=True)
    return target_id


def _incomplete_with_open_brief(service: BackendService) -> str:
    target_id = _inflight_target(service)
    _round(service, target_id, "scout", 0, incomplete=True)
    _brief(service, target_id, "scout", 1)
    return target_id


@pytest.mark.parametrize("actor", ["agent", "human"])
@pytest.mark.parametrize(
    ("build", "clause"),
    [
        (
            lambda s: _incomplete_critic_round(s, unapproved_prenode=True),
            "the Critic has not approved every product: draft:",
        ),
        (_incomplete_with_open_brief, "another brief of the target is open."),
        (_author_incomplete, "the closing report is the author's, not the Critic's."),
    ],
    ids=["unapproved", "open-brief", "author"],
)
def test_accept_incomplete_refuses_naming_what_else_is_unmet(
    project_root: Path, actor: str, build, clause: str
) -> None:
    from openphysics.errors import ValidationError

    service = _service(project_root, auto_target=True)
    target_id = build(service)

    with pytest.raises(ValidationError) as refused:
        service.accept_incomplete_report(target_id, reason="x", actor=actor)

    message = str(refused.value)
    assert message.startswith(f"target '{LABEL}' cannot be completed: {clause}")
    assert "incomplete" not in message.split(": ", 1)[1]
    assert target_id not in message
    assert service.store.target_get(target_id)["state"] == "inflight"


@pytest.mark.parametrize("actor", ["agent", "human"])
@pytest.mark.parametrize(
    ("build", "clause"),
    [
        (_author_closing, "the closing report is complete"),
        (_blocked, "the closing report is blocked"),
        (_inflight_target, "no closing report"),
    ],
    ids=["complete", "blocked", "none"],
)
def test_accept_incomplete_refuses_a_report_that_is_not_incomplete(
    project_root: Path, actor: str, build, clause: str
) -> None:
    from openphysics.errors import ValidationError

    service = _service(project_root, auto_target=True)
    target_id = build(service)

    with pytest.raises(ValidationError) as refused:
        service.accept_incomplete_report(target_id, reason="x", actor=actor)

    assert str(refused.value) == (
        f"target '{LABEL}' has no incomplete closing report to accept: {clause}."
    )
    assert service.store.target_get(target_id)["state"] == "inflight"


def test_accept_incomplete_refuses_a_report_a_resume_answered(project_root: Path) -> None:
    """The user completed the target by hand and then resumed it: the incomplete
    report is answered, and the next round is what the loop owes."""
    from openphysics.errors import ValidationError

    service = _service(project_root, auto_target=True)
    target_id = _inflight_target(service)
    _round(service, target_id, "scout", 0, incomplete=True)
    service.complete_target(target_id, reason="done by hand")
    service.resume_target(target_id, reason="more work after all")

    with pytest.raises(ValidationError) as refused:
        service.accept_incomplete_report(target_id, reason="x")

    assert str(refused.value) == (
        f"target '{LABEL}' cannot be completed: the closing report was answered by a resume."
    )
    assert service.store.target_get(target_id)["state"] == "ready"
