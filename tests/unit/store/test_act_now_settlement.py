"""A settled target's Act-now rows retire with it (DR-7).

Both Act-now slices ask the user for a decision about a target. Once the target
reads `completed` that decision has been made — by whichever path made it — so
the row is moot, and the block the agent is told to act on first must stop
carrying it. The header counts the same list the rows come from, so the count
heals with them.

Two rows deliberately stay: a `blocked` target's blocked report (that decision
is still open), and a targetless report, which has no target lifecycle to
retire through and leaves only by dismissal.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.formatting import format_workflow_get_status
from openphysics.service import BackendService
from openphysics.workflow.transitions import (
    draft_to_ready,
    inflight_to_blocked,
    queued_to_inflight,
    ready_to_queued,
)

_MAIN_KEY = "orchestrator--assistant"


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    return service


def _report(
    service: BackendService,
    target_id: str | None,
    *,
    blocked: bool = False,
    incomplete: bool = False,
    role_set: str = "calculator",
    round_: int = 1,
) -> dict:
    payload: dict = {"summary": "the round's outcome"}
    if blocked:
        payload["blocked"] = True
        payload["blocked_on"] = "an unanswered question"
    if incomplete:
        payload["incomplete"] = True
    return service.store.upsert_communication(
        kind="report",
        role_set=role_set,
        target_id=target_id,
        revision=0 if target_id else None,
        round=round_,
        payload=payload,
    )


def _to_inflight(service: BackendService, target_id: str) -> None:
    draft_to_ready.apply(service.store, target_id, actor="human")
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")


def _blocked_target(service: BackendService, label: str) -> str:
    target = service.store.target_create(
        label=label, deliverables=["d"], state="draft", actor="human"
    )
    target_id = target["id"]
    _to_inflight(service, target_id)
    _report(service, target_id, blocked=True)
    inflight_to_blocked.apply(service.store, target_id, actor="system")
    return target_id


def _incomplete_inflight_target(service: BackendService, label: str) -> str:
    target = service.store.target_create(
        label=label, deliverables=["d"], state="draft", actor="human"
    )
    target_id = target["id"]
    _to_inflight(service, target_id)
    _report(service, target_id, incomplete=True)
    return target_id


def _incomplete_ready_target(service: BackendService, label: str) -> str:
    """A `ready` target whose closing report is incomplete.

    The assembled `recent_incomplete_warnings` block keeps a row only when the
    target's loop can name no next dispatch (`_target_loop_continues`), so the
    header cases are driven from the idle slice rather than from a target still
    `inflight` with rounds to run — where the row is deliberately the other
    side's to answer.
    """
    target = service.store.target_create(
        label=label, deliverables=["d"], state="ready", actor="human"
    )
    _report(service, target["id"], incomplete=True)
    return target["id"]


def _slices(service: BackendService) -> tuple[list[str], list[str]]:
    return (
        [row["id"] for row in service.store.list_recent_blockers()],
        [row["id"] for row in service.store.list_recent_incomplete_warnings()],
    )


def _headline(service: BackendService, session_id: str = "s-headline") -> str:
    """The render's deterministic headline (line 2, under the "Workflow Status"
    title) — the sentence the papercut reported as miscounting.

    One session id per serve: a second serve on the same session is a delta,
    which collapses the counted blocks to their standing reminders.
    """
    result = service.get_workflow_status(role_set=_MAIN_KEY, session_id=session_id)
    return format_workflow_get_status(result).splitlines()[1]


# ---- the four settlement paths -------------------------------------------


def test_accept_incomplete_retires_its_own_row(project_root: Path) -> None:
    """The papercut's sharpest edge: the tool the block tells the agent to
    reach for could not retire the row it was named in. The effective
    ``workflow.auto_target`` delegates the acceptance to the agent."""
    service = _service(project_root)
    service.set_config(values={"workflow.auto_target": True}, actor="human")
    # A Scout's loop has no Critic, so its incomplete report is all that stands
    # between the target and completion.
    target_id = service.store.target_create(
        label="Accepted incomplete", deliverables=["d"], state="draft", actor="human"
    )["id"]
    _to_inflight(service, target_id)
    brief = service.store.upsert_communication(
        kind="brief", role_set="scout", target_id=target_id, revision=0, round=1,
        payload={"objective": "survey"},
    )
    service.store.upsert_communication(
        kind="report", role_set="scout", target_id=target_id, revision=0, round=1,
        brief_id=brief["id"], payload={"summary": "partial", "incomplete": True},
    )
    blockers, warnings = _slices(service)
    assert (blockers, len(warnings)) == ([], 1)

    service.accept_incomplete_report(target_id, reason="remainder is non-blocking")

    assert service.store.target_get(target_id)["state"] == "completed"
    assert _slices(service) == ([], [])


def test_accept_blocked_retires_the_blocker_row(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _blocked_target(service, "Accepted blocked")
    assert len(service.store.list_recent_blockers()) == 1

    service.accept_blocked(target_id, reason="the blocker is non-essential")

    assert _slices(service) == ([], [])


def test_hand_complete_over_a_blocker_retires_it(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _blocked_target(service, "Hand-completed over a blocker")
    assert len(service.store.list_recent_blockers()) == 1

    service.complete_target(target_id, reason="done by hand")

    assert _slices(service) == ([], [])


def test_hand_complete_over_an_incomplete_retires_it(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _incomplete_inflight_target(service, "Hand-completed over a warning")
    assert len(service.store.list_recent_incomplete_warnings()) == 1

    service.complete_target(target_id, reason="done by hand")

    assert _slices(service) == ([], [])


def test_a_resume_retires_an_incomplete_warning(project_root: Path) -> None:
    """The incomplete slice reads the resume watermark exactly as the blocker
    slice does: a resume from `completed` answers the settled warning."""
    service = _service(project_root)
    target_id = _incomplete_inflight_target(service, "Resumed after incomplete")
    service.complete_target(target_id, reason="accepted")
    service.resume_target(target_id, reason="one more pass on the same plan")

    assert service.store.target_get(target_id)["state"] == "ready"
    assert _slices(service) == ([], [])


# ---- what stays -----------------------------------------------------------


def test_a_blocked_targets_blocked_report_stays(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _blocked_target(service, "Still blocked")

    blockers, warnings = _slices(service)

    assert len(blockers) == 1
    assert warnings == []
    assert service.store.target_get(target_id)["state"] == "blocked"


def test_settlement_does_not_retire_another_targets_rows(project_root: Path) -> None:
    service = _service(project_root)
    settled = _blocked_target(service, "Settled")
    standing = _blocked_target(service, "Standing")

    service.accept_blocked(settled, reason="non-essential")

    blockers, _ = _slices(service)
    assert [row["target_id"] for row in service.store.list_recent_blockers()] == [
        standing
    ]
    assert len(blockers) == 1


# ---- the header heals with the rows ---------------------------------------


def test_the_headline_count_heals_when_the_target_settles(
    project_root: Path,
) -> None:
    service = _service(project_root)
    first = _incomplete_ready_target(service, "Warning one")
    _incomplete_ready_target(service, "Warning two")

    assert "2 incomplete targets await a decision" in _headline(service)

    service.complete_target(first, reason="accepted")

    headline = _headline(service, "s-after-settlement")
    assert "1 incomplete target awaits a decision" in headline


def test_targetless_rows_are_counted_as_reports_awaiting_dismissal(
    project_root: Path,
) -> None:
    """A targetless report has no target to count, and no target lifecycle to
    retire through — the header says what it actually is."""
    service = _service(project_root)
    _incomplete_ready_target(service, "A real target")
    _report(service, None, incomplete=True, role_set="scout")

    headline = _headline(service)

    assert "1 incomplete target awaits a decision" in headline
    assert "1 targetless report(s) await dismissal" in headline


def test_the_targetless_clause_is_absent_with_no_targetless_rows(
    project_root: Path,
) -> None:
    service = _service(project_root)
    _incomplete_ready_target(service, "A real target")

    assert "targetless" not in _headline(service)
