"""The two act-now lists read the loop's closing report.

A row of ``recent_blockers`` or ``recent_incomplete_warnings`` that names a
target is listed only where it is the closing report of that target's loop:
the newest report of its current revision, an Analyst's apart, and a role's
with no Critic apart on a target a reviewed loop worked. A report that names a
target and carries no revision stamp is in no loop's reports and is no row. A
row with no target is listed. The store applies the test in its one scan and
counts the limit of five in the rows it keeps. The fixture composes skills so
the role-set keys resolve.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from openphysics.formatting import format_workflow_get_status
from openphysics.service import BackendService
from openphysics.workflow.transitions import (
    inflight_to_blocked,
    queued_to_inflight,
    ready_to_queued,
)


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    return service


def _target(service: BackendService, label: str, *, active: bool = False) -> str:
    target_id = str(
        service.store.target_create(
            label=label, type="essential", deliverables=["x"], actor="human",
            state="ready",
        )["id"]
    )
    if active:
        service.store.set_target_active(target_id, active=True)
    return target_id


def _round(
    service: BackendService,
    target_id: str | None,
    role_set: str,
    round_: int | None = 0,
    *,
    stamped: bool = True,
    **flags: object,
) -> str:
    """A brief and the report that closes it; returns the report's id."""
    revision = (
        int(service.store.target_get(target_id)["revision"])
        if target_id is not None and stamped
        else None
    )
    brief_id = service.store.upsert_communication(
        kind="brief", role_set=role_set, target_id=target_id,
        revision=revision, round=round_, payload={"objective": role_set},
    )["id"]
    return service.store.upsert_communication(
        kind="report", role_set=role_set, target_id=target_id,
        revision=revision, round=round_, brief_id=brief_id,
        payload={"summary": f"{role_set} r{round_}", **flags},
    )["id"]


def _blocker_ids(service: BackendService) -> list[str]:
    block = service._subscription_recent_blockers()
    return [row["id"] for row in block["data"]["recent_blockers"]]


def _incomplete_ids(service: BackendService) -> list[str]:
    block = service._subscription_recent_incomplete_warnings()
    return [row["id"] for row in block["data"]["recent_incomplete_warnings"]]


# --- An Analyst's report is no row -------------------------------------------


def test_an_analysts_incomplete_report_after_a_scouts_complete_one_is_no_row(
    project_root: Path,
) -> None:
    """The headline counts no incomplete target while the target's row offers
    the next brief or the completion, the effective ``workflow.auto_target``
    delegating the completion."""
    service = _service(project_root)
    service.set_config(values={"workflow.auto_target": True}, actor="human")
    target_id = _target(service, "SURVEYED", active=True)
    _round(service, target_id, "scout", 0)
    analyst = _round(service, target_id, "analyst", None, incomplete=True)

    assert analyst not in _incomplete_ids(service)
    text = format_workflow_get_status(service.get_workflow_status(full=True))
    assert "incomplete target" not in text
    assert "INCOMPLETE" not in text
    assert "next: brief scout r1, or complete the target." in text


def test_a_scouts_incomplete_report_stands_under_an_analysts_later_complete_one(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _target(service, "PARTIAL_SURVEY")
    scout = _round(service, target_id, "scout", 0, incomplete=True)
    _round(service, target_id, "analyst", None)

    assert _incomplete_ids(service) == [scout]


@pytest.mark.parametrize("worked_by_scout", [True, False])
def test_an_analysts_blocked_report_on_a_target_is_no_blocker_row(
    project_root: Path, worked_by_scout: bool
) -> None:
    service = _service(project_root)
    target_id = _target(service, "ASKED_ABOUT")
    if worked_by_scout:
        _round(service, target_id, "scout", 0)
    analyst = _round(
        service, target_id, "analyst", None, blocked=True, blocked_on="unclear"
    )

    assert analyst not in _blocker_ids(service)


# --- A bystander's report leaves the loop's blocker standing ----------------


def test_a_curators_later_report_leaves_the_calculators_blocker_standing(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _target(service, "BLOCKED_LOOP", active=True)
    service.advance_target_to_inflight(target_id)
    blocker = _round(service, target_id, "calculator", 0, blocked=True, blocked_on="a")
    inflight_to_blocked.apply(service.store, target_id, actor="system", reason="a")
    _round(service, target_id, "curator", 0)

    assert _blocker_ids(service) == [blocker]


def test_two_targets_blocked_closing_reports_are_both_listed_newest_first(
    project_root: Path,
) -> None:
    service = _service(project_root)
    first_target = _target(service, "FIRST")
    first = _round(service, first_target, "calculator", 0, blocked=True, blocked_on="a")
    second_target = _target(service, "SECOND")
    second = _round(
        service, second_target, "calculator", 0, blocked=True, blocked_on="b"
    )

    assert _blocker_ids(service) == [second, first]


# --- Rows in no loop's reports -------------------------------------------------


def test_targetless_rows_are_listed_and_a_targets_unstamped_rows_are_not(
    project_root: Path,
) -> None:
    service = _service(project_root)
    blocked_target = _target(service, "UNSTAMPED_BLOCKED")
    unstamped_blocker = _round(
        service, blocked_target, "calculator", 0, stamped=False,
        blocked=True, blocked_on="a",
    )
    incomplete_target = _target(service, "UNSTAMPED_INCOMPLETE")
    unstamped_incomplete = _round(
        service, incomplete_target, "calculator", 0, stamped=False, incomplete=True
    )
    targetless_blocker = _round(
        service, None, "scout", None, blocked=True, blocked_on="no network"
    )
    targetless_incomplete = _round(service, None, "scout", 1, incomplete=True)

    assert _blocker_ids(service) == [targetless_blocker]
    assert _incomplete_ids(service) == [targetless_incomplete]


# --- The closing report decides, not the newest row ----------------------------


def test_only_the_closing_report_of_a_target_is_an_incomplete_row(
    project_root: Path,
) -> None:
    """A later report of the loop, incomplete or not, retires an earlier
    incomplete one."""
    service = _service(project_root)
    answered = _target(service, "ANSWERED")
    _round(service, answered, "calculator", 0, incomplete=True)
    _round(service, answered, "calculator-critic", 0)
    standing = _target(service, "STANDING")
    _round(service, standing, "calculator", 0, incomplete=True)
    closing = _round(service, standing, "calculator", 1, incomplete=True)

    assert _incomplete_ids(service) == [closing]


def test_an_incomplete_closing_report_behind_more_than_a_page_of_candidates_is_listed(
    project_root: Path,
) -> None:
    service = _service(project_root)
    standing_target = _target(service, "STANDING")
    standing = _round(service, standing_target, "scout", 0, incomplete=True)
    chatty = _target(service, "CHATTY")
    for round_ in range(30):
        _round(service, chatty, "scout", round_, incomplete=True)
    _round(service, chatty, "scout", 30)

    assert _incomplete_ids(service) == [standing]


def test_a_blocked_closing_report_behind_more_than_a_page_of_candidates_is_listed(
    project_root: Path,
) -> None:
    service = _service(project_root)
    standing_target = _target(service, "STANDING")
    standing = _round(
        service, standing_target, "scout", 0, blocked=True, blocked_on="a"
    )
    chatty = _target(service, "CHATTY")
    for round_ in range(30):
        _round(service, chatty, "scout", round_, blocked=True, blocked_on="b")
    _round(service, chatty, "scout", 30)

    assert _blocker_ids(service) == [standing]


def test_a_targets_closing_report_is_read_once_per_list(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    blocked_target = _target(service, "BLOCKED")
    incomplete_target = _target(service, "INCOMPLETE")
    for round_ in range(3):
        _round(
            service, blocked_target, "scout", round_, blocked=True, blocked_on="a"
        )
        _round(service, incomplete_target, "scout", round_, incomplete=True)
    reads: Counter[str] = Counter()
    closing_report = service._closing_report

    def counted(target_id: str, brief: dict | None) -> dict | None:
        reads[target_id] += 1
        return closing_report(target_id, brief)

    monkeypatch.setattr(service, "_closing_report", counted)

    assert len(_blocker_ids(service)) == 1
    assert reads == Counter({blocked_target: 1})
    reads.clear()
    assert len(_incomplete_ids(service)) == 1
    assert reads == Counter({incomplete_target: 1})


# --- Volume: more candidates than any window ----------------------------------

#: More candidates that are not listed than the store's cap of 100 on a read's
#: limit, and than three windows of 25.
_VOLUME = 120


def test_a_blocked_closing_report_behind_more_candidates_than_any_window_is_listed(
    project_root: Path,
) -> None:
    service = _service(project_root)
    standing_target = _target(service, "STANDING")
    standing = _round(
        service, standing_target, "scout", 0, blocked=True, blocked_on="a"
    )
    chatty = _target(service, "CHATTY")
    for round_ in range(_VOLUME):
        _round(service, chatty, "scout", round_, blocked=True, blocked_on="b")
    _round(service, chatty, "scout", _VOLUME)

    assert _blocker_ids(service) == [standing]


@pytest.mark.parametrize("active", [False, True])
def test_an_incomplete_closing_report_behind_more_candidates_than_any_window_is_listed(
    project_root: Path, active: bool
) -> None:
    """In the settled slice and in the active one, where the standing row's
    loop can name no next dispatch."""
    service = _service(project_root)
    standing_target = _target(service, "STANDING")
    chatty = _target(service, "CHATTY")
    if active:
        service.advance_target_to_inflight(standing_target)
        service.advance_target_to_inflight(chatty)
    standing = _round(
        service, standing_target, "mystery-role" if active else "scout", 0,
        incomplete=True,
    )
    for round_ in range(_VOLUME):
        _round(service, chatty, "scout", round_, incomplete=True)
    _round(service, chatty, "scout", _VOLUME)

    assert _incomplete_ids(service) == [standing]


# --- More histories ------------------------------------------------------------


def test_a_calculators_blocker_a_writers_later_report_followed_is_no_row(
    project_root: Path,
) -> None:
    """A Writer's report is one of the loop's, a reviewed author's, so it is
    the newest of the loop's reports and the blocker before it has left."""
    service = _service(project_root)
    target_id = _target(service, "WRITTEN_UP")
    service.advance_target_to_inflight(target_id)
    _round(service, target_id, "calculator", 0, blocked=True, blocked_on="a")
    _round(service, target_id, "writer", 1)

    assert _blocker_ids(service) == []


def test_an_authors_and_its_critics_blocked_reports_count_one_target(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _target(service, "TWICE_BLOCKED")
    service.advance_target_to_inflight(target_id)
    _round(service, target_id, "calculator", 0, blocked=True, blocked_on="a")
    critic = _round(
        service, target_id, "calculator-critic", 0, blocked=True, blocked_on="b"
    )

    assert _blocker_ids(service) == [critic]
    result = service.get_workflow_status(
        role_set="orchestrator--assistant", session_id="s-headline"
    )
    headline = format_workflow_get_status(result).splitlines()[1]
    assert "1 blocked target needs routing" in headline


def test_a_blocker_a_resume_answered_leaves_and_the_next_blocked_report_is_listed(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _target(service, "RESUMED")
    service.advance_target_to_inflight(target_id)
    _round(service, target_id, "calculator", 0, blocked=True, blocked_on="a")
    inflight_to_blocked.apply(service.store, target_id, actor="system", reason="a")
    service.resume_target(target_id, reason="answered the question")

    assert _blocker_ids(service) == []

    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")
    fresh = _round(service, target_id, "calculator", 1, blocked=True, blocked_on="b")
    inflight_to_blocked.apply(service.store, target_id, actor="system", reason="b")

    assert _blocker_ids(service) == [fresh]


def test_a_stamped_incomplete_report_stands_under_a_later_report_with_no_stamp(
    project_root: Path,
) -> None:
    """The later report is in no loop's reports, so the stamped one is still
    the loop's closing report."""
    service = _service(project_root)
    target_id = _target(service, "LATER_UNSTAMPED")
    stamped = _round(service, target_id, "calculator", 0, incomplete=True)
    _round(service, target_id, "calculator", 1, stamped=False)

    assert _incomplete_ids(service) == [stamped]


def test_an_unstamped_blocked_and_incomplete_report_on_a_target_is_no_row(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _target(service, "UNSTAMPED_BOTH")
    _round(
        service, target_id, "calculator", 0, stamped=False,
        blocked=True, blocked_on="a", incomplete=True,
    )

    assert _blocker_ids(service) == []
    assert _incomplete_ids(service) == []
