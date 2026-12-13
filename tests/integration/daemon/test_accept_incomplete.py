"""``target.accept_incomplete`` — the accept path for the remainder of an
incomplete closing report (daemon-api-contract.md target.accept_incomplete).

The daemon auto-completes only on a *complete* closing report; an incomplete
one stays ``inflight``. This is the explicit, recorded path to complete such a
target. It overrides the unchecked items alone, so every other condition of
completion still holds, and it refuses every other closing-report shape so it
never overlaps the daemon's auto-complete or accepts blocked work. The
acceptances run on a Scout's loop, which has no Critic, so the incomplete report
is all that stands between the target and completion; the fixture composes
skills so the role-set keys resolve, and turns the effective
``workflow.auto_target`` on, under which an agent's acceptance commits.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.service import BackendService
from openphysics.workflow.transitions import (
    draft_to_ready,
    inflight_to_blocked,
    queued_to_inflight,
    ready_to_queued,
)


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    service.set_config(values={"workflow.auto_target": True}, actor="human")
    return service


def _blocked_target(service: BackendService) -> str:
    target = service.store.target_create(label="B", deliverables=["thing"], state="draft", actor="human")
    target_id = target["id"]
    draft_to_ready.apply(service.store, target_id, actor="human")
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")
    inflight_to_blocked.apply(service.store, target_id, actor="system")
    return target_id


def _inflight_target(service: BackendService) -> str:
    target = service.store.target_create(label="T", deliverables=["thing"], state="draft", actor="human")
    target_id = target["id"]
    draft_to_ready.apply(service.store, target_id, actor="human")
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")
    return target_id


def _report(
    service: BackendService,
    target_id: str,
    *,
    round: int,
    role_set: str = "scout",
    **payload,
) -> None:
    """A brief and the report that closes it."""
    brief = service.store.upsert_communication(
        kind="brief",
        role_set=role_set,
        target_id=target_id,
        revision=0,
        round=round,
        payload={"objective": "o"},
    )
    service.store.upsert_communication(
        kind="report",
        role_set=role_set,
        target_id=target_id,
        revision=0,
        round=round,
        brief_id=brief["id"],
        payload={"summary": "s", **payload},
    )


def test_accept_incomplete_advances_target_to_complete(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _report(service, target_id, round=1, incomplete=True, blocked=False)

    result = service.accept_incomplete_report(
        target_id, reason="4 of 5 derivations done; 5th deprioritized"
    )

    # apply_transition returns the updated target row.
    assert result["state"] == "completed"
    assert service.store.target_get(target_id)["state"] == "completed"


def test_accept_incomplete_from_ready_state(project_root: Path) -> None:
    """The state guard is loosened: an incomplete-non-blocked report can be
    accepted from a non-inflight state (here ``ready``), completing via the
    matching ``ready → completed`` edge. Completion is not coupled to ``inflight``."""
    service = _service(project_root)
    target = service.store.target_create(
        label="T", deliverables=["thing"], state="draft", actor="human"
    )
    target_id = target["id"]
    draft_to_ready.apply(service.store, target_id, actor="human")
    _report(service, target_id, round=1, incomplete=True, blocked=False)

    result = service.accept_incomplete_report(target_id, reason="non-essential remainder")

    assert result["state"] == "completed"
    rows = service.store.get_change_log(limit=50)
    assert any(
        r.target_id == target_id and r.operation == "ready_to_completed"
        for r in rows
    ), "accept from ready must write a ready_to_completed change_log row"


def test_accept_incomplete_from_queued_state(project_root: Path) -> None:
    """From ``queued`` the acceptance completes via the ``queued → completed``
    edge, its change-log row under the agent."""
    service = _service(project_root)
    target = service.store.target_create(
        label="T", deliverables=["thing"], state="draft", actor="human"
    )
    target_id = target["id"]
    draft_to_ready.apply(service.store, target_id, actor="human")
    _report(service, target_id, round=1, incomplete=True, blocked=False)
    ready_to_queued.apply(service.store, target_id, actor="system")
    assert service.store.target_get(target_id)["state"] == "queued"

    result = service.accept_incomplete_report(target_id, reason="non-essential remainder")

    assert result["state"] == "completed"
    edge = [
        (r.operation, r.actor, r.old_value, r.new_value)
        for r in service.store.get_change_log(limit=50)
        if r.target_id == target_id and r.field == "state"
        and r.new_value == "completed"
    ]
    assert edge == [("queued_to_completed", "agent", "queued", "completed")]


def test_accept_incomplete_on_a_bumped_target_fails_loud_not_miscompletes(
    project_root: Path,
) -> None:
    """The state-guard relaxation is safe: a bumping content edit supersedes the
    report along with the rest of the revision, so the current-revision lookup
    finds nothing and accept raises cleanly — it never mis-completes on a stale,
    already-decided report."""
    from openphysics.workflow.transitions import inflight_to_ready

    service = _service(project_root)
    target_id = _inflight_target(service)
    _report(service, target_id, round=1, incomplete=True, blocked=False)
    # The dispatch is stopped first (an edit is refused while one is in motion),
    # then the plan change bumps past the report.
    inflight_to_ready.apply(service.store, target_id, actor="human")
    service.target_update(target_id, actor="human", deliverables=["reworked"])
    assert service.store.target_get(target_id)["revision"] == 1

    with pytest.raises(ValidationError, match="no closing report"):
        service.accept_incomplete_report(target_id, reason="x")
    assert service.store.target_get(target_id)["state"] == "ready"  # unchanged


def test_accept_incomplete_still_works_after_a_failed_dispatch_revert(
    project_root: Path,
) -> None:
    """The revert does not bump, so the closing report stays current — and the
    accept must handle that state rather than assuming a bump stranded it."""
    from openphysics.workflow.transitions import inflight_to_ready

    service = _service(project_root)
    target_id = _inflight_target(service)
    _report(service, target_id, round=1, incomplete=True, blocked=False)
    inflight_to_ready.apply(service.store, target_id, actor="human")
    assert service.store.target_get(target_id)["revision"] == 0

    service.accept_incomplete_report(target_id, reason="the remainder is fine")

    assert service.store.target_get(target_id)["state"] == "completed"


def test_accept_writes_inflight_to_completed_change_log(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _report(service, target_id, round=1, incomplete=True, blocked=False)

    service.accept_incomplete_report(target_id, reason="non-essential remainder")

    rows = service.store.get_change_log(limit=50)
    accept = [
        r
        for r in rows
        if r.target_id == target_id and r.operation == "inflight_to_completed"
    ]
    assert accept, "accept must write an inflight_to_completed change_log row"
    assert accept[0].actor == "agent"
    assert accept[0].new_value == "completed"
    # The accept's stated reason is persisted, not silently dropped (#30).
    assert accept[0].reason == "non-essential remainder"


def test_accept_refuses_complete_report(project_root: Path) -> None:
    """A complete closing report is not accepted here."""
    service = _service(project_root)
    target_id = _inflight_target(service)
    _report(service, target_id, round=1, incomplete=False, blocked=False)

    with pytest.raises(
        ValidationError,
        match="has no incomplete closing report to accept: the closing report is complete",
    ):
        service.accept_incomplete_report(target_id, reason="x")
    assert service.store.target_get(target_id)["state"] == "inflight"


def test_accept_refuses_blocked_report(project_root: Path) -> None:
    """A blocked report must be resolved or re-dispatched, never accepted."""
    service = _service(project_root)
    target_id = _inflight_target(service)
    _report(service, target_id, round=1, incomplete=True, blocked=True)

    with pytest.raises(
        ValidationError,
        match="has no incomplete closing report to accept: the closing report is blocked",
    ):
        service.accept_incomplete_report(target_id, reason="x")
    assert service.store.target_get(target_id)["state"] == "inflight"


def test_accept_refuses_when_no_report(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)

    with pytest.raises(ValidationError, match="no closing report"):
        service.accept_incomplete_report(target_id, reason="x")
    assert service.store.target_get(target_id)["state"] == "inflight"


def test_accept_refuses_draft_target(project_root: Path) -> None:
    # A draft target is not an acceptable state — only inflight/ready/queued
    # are; blocked has its own accept_blocked path.
    service = _service(project_root)
    target = service.store.target_create(label="T", deliverables=["thing"], state="draft", actor="human")
    _report(service, target["id"], round=1, incomplete=True, blocked=False)

    with pytest.raises(
        ValidationError, match="target 'T' cannot be completed: the target is draft"
    ):
        service.accept_incomplete_report(target["id"], reason="x")


def test_accept_uses_latest_report_not_stale_incomplete(project_root: Path) -> None:
    """A stale earlier-round incomplete report does not let a re-worked,
    now-complete target be accepted: the latest report is the closing one."""
    service = _service(project_root)
    target_id = _inflight_target(service)
    _report(service, target_id, round=1, incomplete=True, blocked=False)
    _report(service, target_id, round=2, incomplete=False, blocked=False)

    with pytest.raises(ValidationError, match="the closing report is complete"):
        service.accept_incomplete_report(target_id, reason="x")


# --- accept_blocked: the human's clean exit from a blocked target -------------


def test_accept_blocked_completes_blocked_target(project_root: Path) -> None:
    """The human accepts a blocked target's result: it completes via
    blocked → completed, with no revision bump (unlike the blocked → ready reopen)."""
    service = _service(project_root)
    target_id = _blocked_target(service)
    _report(service, target_id, round=1, incomplete=True, blocked=True)
    rev_before = service.store.target_get(target_id)["revision"]

    result = service.accept_blocked(target_id, reason="blocker was a non-essential cross-check")

    assert result["state"] == "completed"
    assert service.store.target_get(target_id)["revision"] == rev_before  # no bump
    rows = service.store.get_change_log(limit=50)
    accept = [r for r in rows if r.target_id == target_id and r.operation == "blocked_to_completed"]
    assert accept and accept[0].actor == "human"


def test_accept_blocked_refuses_non_blocked_state(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _report(service, target_id, round=1, incomplete=True, blocked=True)

    with pytest.raises(
        ValidationError,
        match="target 'T' cannot be accepted as blocked: the target is inflight",
    ):
        service.accept_blocked(target_id, reason="x")


def test_accept_blocked_refuses_when_report_not_blocked(project_root: Path) -> None:
    # A blocked target whose closing report isn't blocked is inconsistent — refuse.
    service = _service(project_root)
    target_id = _blocked_target(service)
    _report(service, target_id, round=1, incomplete=True, blocked=False)

    with pytest.raises(ValidationError, match="not blocked"):
        service.accept_blocked(target_id, reason="x")
