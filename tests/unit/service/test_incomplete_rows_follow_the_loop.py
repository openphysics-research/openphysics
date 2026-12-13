"""An incomplete report is the user's decision only once it closes the loop.
Mid-loop it is the other side's to answer; after a bumping edit the old
revision's reports are history."""

from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService
from openphysics.workflow.transitions import inflight_to_blocked


def _backend(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    return service


def _target(service: BackendService, label: str) -> str:
    created = service.store.target_create(
        label=label, type="essential", deliverables=["x"], actor="human", state="ready"
    )
    return str(created["id"])


def _report(service: BackendService, target_id: str, role_set: str, round_: int, **flags) -> dict:
    revision = int(service.store.target_get(target_id)["revision"])
    return service.store.upsert_communication(
        kind="report",
        role_set=role_set,
        target_id=target_id,
        revision=revision,
        round=round_,
        payload={"summary": f"{role_set} r{round_}", **flags},
    )


def _incomplete_ids(service: BackendService) -> list[str]:
    block = service._subscription_recent_incomplete_warnings()
    return [row["id"] for row in block["data"]["recent_incomplete_warnings"]]


def _blocker_ids(service: BackendService) -> list[str]:
    block = service._subscription_recent_blockers()
    return [row["id"] for row in block["data"]["recent_blockers"]]


def test_an_incomplete_author_round_mid_loop_is_not_the_users_decision(tmp_path: Path) -> None:
    service = _backend(tmp_path / "proj")
    target_id = _target(service, "MID_LOOP")
    service.advance_target_to_inflight(target_id)
    author = _report(service, target_id, "calculator", 0, incomplete=True)
    # The critic answers it next; nothing for the user here.
    assert author["id"] not in _incomplete_ids(service)
    critic = _report(service, target_id, "calculator-critic", 0, incomplete=True)
    # The loop proceeds to author r1 — still not the user's decision.
    assert critic["id"] not in _incomplete_ids(service)
    assert author["id"] not in _incomplete_ids(service)


def test_an_incomplete_report_with_nothing_left_to_dispatch_surfaces(tmp_path: Path) -> None:
    service = _backend(tmp_path / "proj")
    target_id = _target(service, "CLOSED_LOOP")
    report = _report(service, target_id, "calculator", 0, incomplete=True)
    # The target never entered the loop machinery (state ready): the report
    # stands as the latest of its revision with no dispatch to make.
    assert report["id"] in _incomplete_ids(service)


def test_a_bumping_edit_retires_the_old_revisions_blocker_and_incomplete_rows(
    tmp_path: Path,
) -> None:
    service = _backend(tmp_path / "proj")
    target_id = _target(service, "REVISED")
    service.advance_target_to_inflight(target_id)
    _report(service, target_id, "calculator", 0, incomplete=True)
    blocker = _report(
        service, target_id, "calculator-critic", 0, blocked=True, blocked_on="a planning matter"
    )
    inflight_to_blocked.apply(service.store, target_id, actor="system", reason="critic blocked")
    assert blocker["id"] in _blocker_ids(service)
    # The plan changed: the edit bumps the revision and re-readies the target,
    # so the revision-0 rows are history.
    service.target_update(target_id, actor="human", deliverables=["a reworked one"])
    assert service.store.target_get(target_id)["revision"] == 1
    assert service.store.target_get(target_id)["state"] == "ready"
    assert blocker["id"] not in _blocker_ids(service)
    assert _incomplete_ids(service) == []


def test_a_blocker_a_later_report_of_the_loop_followed_leaves_the_list(
    tmp_path: Path,
) -> None:
    """A row retires when a later report of the loop supersedes it: an
    author's blocked report and its Critic's, then the author's next report,
    which is not blocked, leave no blocker row."""
    service = _backend(tmp_path / "proj")
    target_id = _target(service, "TWO_BLOCKERS")
    service.advance_target_to_inflight(target_id)
    first = _report(service, target_id, "calculator", 1, blocked=True, blocked_on="a")
    second = _report(service, target_id, "calculator-critic", 1, blocked=True, blocked_on="b")
    assert _blocker_ids(service) == [second["id"]]
    later = _report(service, target_id, "calculator", 2)
    ids = _blocker_ids(service)
    assert first["id"] not in ids
    assert second["id"] not in ids
    assert later["id"] not in ids


def test_a_report_without_a_revision_stamp_is_no_row_of_its_target(tmp_path: Path) -> None:
    """A report that names a target and carries no revision stamp is in no
    loop's reports, so it is never the target's closing report."""
    service = _backend(tmp_path / "proj")
    target_id = _target(service, "UNSTAMPED")
    row = service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target_id,
        round=0,
        payload={"summary": "r0", "blocked": True, "blocked_on": "x"},
    )
    assert row["id"] not in _blocker_ids(service)


def test_a_standing_blocker_is_not_starved_out_by_newer_superseded_rows(tmp_path: Path) -> None:
    """The revision scope lives inside the store query, so the fetch limit
    counts live rows: six newer blocked-then-revised targets must not push a
    standing blocker out of the slice."""
    service = _backend(tmp_path / "proj")
    standing_target = _target(service, "STANDING")
    service.advance_target_to_inflight(standing_target)
    standing = _report(service, standing_target, "calculator", 0, blocked=True, blocked_on="real")
    inflight_to_blocked.apply(service.store, standing_target, actor="system", reason="real")
    for index in range(6):
        target_id = _target(service, f"CHURN_{index}")
        service.advance_target_to_inflight(target_id)
        _report(service, target_id, "calculator", 0, blocked=True, blocked_on="stale")
        inflight_to_blocked.apply(service.store, target_id, actor="system", reason="stale")
        service.target_update(target_id, actor="human", deliverables=["revised"])
    assert standing["id"] in _blocker_ids(service)


def test_a_closed_loop_incomplete_is_not_starved_out_by_mid_loop_rows(tmp_path: Path) -> None:
    service = _backend(tmp_path / "proj")
    closed_target = _target(service, "CLOSED")
    closed = _report(service, closed_target, "calculator", 0, incomplete=True)
    for index in range(6):
        target_id = _target(service, f"MIDLOOP_{index}")
        service.advance_target_to_inflight(target_id)
        _report(service, target_id, "calculator", 0, incomplete=True)
    assert closed["id"] in _incomplete_ids(service)


def test_a_standing_incomplete_survives_thirty_newer_mid_loop_targets(tmp_path: Path) -> None:
    """The settled and active slices are separate store reads, so no volume of
    loop-active rows — however many distinct targets they sit on — can push a
    standing settled warning out of the fetch."""
    service = _backend(tmp_path / "proj")
    standing_target = _target(service, "STANDING")
    standing = _report(service, standing_target, "calculator", 0, incomplete=True)
    for index in range(30):
        target_id = _target(service, f"MIDLOOP_{index}")
        service.advance_target_to_inflight(target_id)
        _report(service, target_id, "calculator", 0, incomplete=True)
    assert standing["id"] in _incomplete_ids(service)


def test_a_history_of_incomplete_rounds_collapses_to_its_closing_report(tmp_path: Path) -> None:
    """Only the closing report of the current revision is listed: thirty
    incomplete rounds on one settled target contribute one row, not thirty."""
    service = _backend(tmp_path / "proj")
    target_id = _target(service, "CHATTY")
    rows = [
        _report(service, target_id, "calculator", round_, incomplete=True)
        for round_ in range(30)
    ]
    ids = _incomplete_ids(service)
    assert rows[-1]["id"] in ids
    assert all(row["id"] not in ids for row in rows[:-1])


def test_an_answered_incomplete_stays_answered_when_the_loop_later_dies(tmp_path: Path) -> None:
    """The closing-report rule, pinned deliberately: a critic that reviews an
    incomplete round without flagging has answered it, so the earlier
    incomplete does not resurface when the target is later blocked — the
    blocked state has its own surfaces."""
    service = _backend(tmp_path / "proj")
    target_id = _target(service, "DIED_BLOCKED")
    service.advance_target_to_inflight(target_id)
    answered = _report(service, target_id, "calculator", 0, incomplete=True)
    _report(service, target_id, "calculator-critic", 0)
    inflight_to_blocked.apply(service.store, target_id, actor="system", reason="stuck")
    assert answered["id"] not in _incomplete_ids(service)


def test_an_unstamped_report_among_stamped_ones_is_no_row(tmp_path: Path) -> None:
    """A row with no revision stamp is in no loop's reports however the
    target's other reports are stamped: newest of the target's reports or
    not, it is no row."""
    service = _backend(tmp_path / "proj")
    target_id = _target(service, "MIXED")
    _report(service, target_id, "calculator", 0)
    service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target_id,
        round=1,
        payload={"summary": "r1", "incomplete": True},
    )
    assert _incomplete_ids(service) == []
    _report(service, target_id, "calculator", 2)
    assert _incomplete_ids(service) == []


def test_an_incomplete_the_loop_cannot_dispatch_past_reaches_the_user(tmp_path: Path) -> None:
    """An inflight target whose report history no retained composition
    resolves has no next dispatch: the loop cannot proceed, so its closing
    incomplete is the user's decision even though the target is loop-active."""
    service = _backend(tmp_path / "proj")
    target_id = _target(service, "LIMBO")
    service.advance_target_to_inflight(target_id)
    row = _report(service, target_id, "mystery-role", 0, incomplete=True)
    assert service.store.target_get(target_id)["state"] == "inflight"
    assert row["id"] in _incomplete_ids(service)


def test_a_stuck_loop_is_not_starved_by_newer_progressing_loops(tmp_path: Path) -> None:
    """The active-slice scan pages until it has judged every candidate: a
    stuck loop's closing incomplete survives any number of newer
    still-progressing loops, which no fixed fetch window can promise."""
    service = _backend(tmp_path / "proj")
    stuck_target = _target(service, "STUCK")
    service.advance_target_to_inflight(stuck_target)
    stuck = _report(service, stuck_target, "mystery-role", 0, incomplete=True)
    for index in range(30):
        target_id = _target(service, f"PROGRESSING_{index}")
        service.advance_target_to_inflight(target_id)
        _report(service, target_id, "calculator", 0, incomplete=True)
    assert stuck["id"] in _incomplete_ids(service)


def test_the_merge_keeps_the_newest_rows_on_same_second_ties(tmp_path: Path) -> None:
    """created_at is per-second, so a burst of writes ties on it: the merged
    slice must keep and order rows by insertion recency, not by the random
    row id."""
    service = _backend(tmp_path / "proj")
    rows = []
    for index in range(6):
        rows.append(_report(service, _target(service, f"SETTLED_{index}"), "calculator", 0, incomplete=True))
        if index % 2 == 0:
            stuck_target = _target(service, f"STUCK_{index}")
            service.advance_target_to_inflight(stuck_target)
            rows.append(_report(service, stuck_target, "mystery-role", 0, incomplete=True))
    newest_first = [row["id"] for row in reversed(rows)]
    assert _incomplete_ids(service) == newest_first[:5]
