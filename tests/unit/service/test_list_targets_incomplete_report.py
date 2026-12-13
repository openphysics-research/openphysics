"""``GET /targets`` rows carry ``incomplete_report``.

The card of an ``inflight`` target on which no round is running reads
"incomplete report" where the loop's closing report came back incomplete and
is not blocked. The row says it, read off the closing report and the resume's
answer as the dispatch row reads its two flags, without evaluating the
conditions of completion. The fixture composes skills so the role-set keys
resolve against the manifest.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.service import BackendService
from openphysics.workflow.transitions import (
    draft_to_ready,
    inflight_to_blocked,
    inflight_to_ready,
    queued_to_inflight,
    ready_to_queued,
)

#: A role-set key no retained manifest resolves.
UNRESOLVABLE_KEY = "calculator@retired"


def _service(project_root: Path, *, compose: bool = True) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    if compose:
        service.compose_skills()
    return service


def _target(service: BackendService, label: str, state: str = "draft") -> str:
    return service.store.target_create(
        label=label, deliverables=["the result"], state=state, actor="human"
    )["id"]


def _queued(service: BackendService, label: str) -> str:
    target_id = _target(service, label)
    draft_to_ready.apply(service.store, target_id, actor="human")
    ready_to_queued.apply(service.store, target_id, actor="system")
    return target_id


def _inflight(service: BackendService, label: str) -> str:
    target_id = _queued(service, label)
    queued_to_inflight.apply(service.store, target_id, actor="system")
    return target_id


def _brief(service: BackendService, target_id: str, role_set: str, round: int) -> str:
    revision = int(service.store.target_get(target_id)["revision"])
    return service.store.upsert_communication(
        kind="brief", role_set=role_set, target_id=target_id,
        revision=revision, round=round, payload={"objective": role_set},
    )["id"]


def _report(
    service: BackendService, target_id: str, role_set: str, round: int, brief_id: str,
    **flags: object,
) -> str:
    revision = int(service.store.target_get(target_id)["revision"])
    return service.store.upsert_communication(
        kind="report", role_set=role_set, target_id=target_id,
        revision=revision, round=round, brief_id=brief_id,
        payload={"summary": f"{role_set} done", **flags},
    )["id"]


def _round(
    service: BackendService, target_id: str, role_set: str, round: int = 0, **flags: object
) -> str:
    """A brief and the report that closes it; returns the report's id."""
    return _report(
        service, target_id, role_set, round, _brief(service, target_id, role_set, round),
        **flags,
    )


def _rows(service: BackendService, **filters: object) -> dict[str, dict]:
    return {
        row["label"]: row for row in service.daemon_call("list_targets", **filters)
    }


def _marked(service: BackendService, label: str) -> bool:
    return _rows(service)[label]["incomplete_report"]


def _assert_agrees_with_dispatch_rows(service: BackendService) -> None:
    """For every active ``inflight`` row with no open brief, the field is the
    dispatch row's ``incomplete``."""
    dispatch = {
        row["target_id"]: row for row in service._dispatch_state_per_target([])
    }
    compared = 0
    for row in service.daemon_call("list_targets"):
        if row["state"] != "inflight" or not row["active"] or row["dispatch_in_motion"]:
            continue
        assert row["incomplete_report"] is dispatch[row["id"]]["incomplete"], row["label"]
        compared += 1
    assert compared


# --- What marks a target -------------------------------------------------------


def test_an_authors_incomplete_report_marks_the_target_before_its_critic_is_briefed(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight(service, "AUTHOR")
    _round(service, target_id, "calculator", 0, incomplete=True)

    row = _rows(service)["AUTHOR"]
    assert row["dispatch_in_motion"] is False
    assert row["incomplete_report"] is True


def test_a_critics_incomplete_closing_report_marks_the_target(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _inflight(service, "CRITIC")
    _round(service, target_id, "calculator", 0)
    _round(service, target_id, "calculator-critic", 0, incomplete=True)

    assert _marked(service, "CRITIC") is True


def test_an_inactive_inflight_target_is_read_as_an_active_one(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _inflight(service, "INACTIVE")
    service.store.set_target_active(target_id, active=False)
    _round(service, target_id, "calculator", 0, incomplete=True)

    row = _rows(service)["INACTIVE"]
    assert row["active"] is False
    assert row["incomplete_report"] is True


def test_a_target_whose_only_report_is_a_scouts_or_a_curators_reads_as_its_dispatch_row(
    project_root: Path,
) -> None:
    service = _service(project_root)
    _round(service, _inflight(service, "SCOUT"), "scout", 0, incomplete=True)
    _round(service, _inflight(service, "CURATOR"), "curator", 0, incomplete=True)

    rows = _rows(service)
    dispatch = {row["label"]: row for row in service._dispatch_state_per_target([])}
    for label in ("SCOUT", "CURATOR"):
        assert rows[label]["incomplete_report"] is dispatch[label]["incomplete"] is True


# --- What leaves it unmarked ---------------------------------------------------


def test_an_open_brief_of_the_current_revision_leaves_it_unmarked(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _inflight(service, "BRIEFED")
    _round(service, target_id, "calculator", 0, incomplete=True)
    _brief(service, target_id, "calculator-critic", 0)

    row = _rows(service)["BRIEFED"]
    assert row["dispatch_in_motion"] is True
    assert row["incomplete_report"] is False


def test_a_blocked_closing_report_leaves_it_unmarked(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _inflight(service, "BLOCKED")
    _round(
        service, target_id, "calculator", 0,
        blocked=True, incomplete=True, blocked_on="a question",
    )

    assert service.store.target_get(target_id)["state"] == "inflight"
    assert _marked(service, "BLOCKED") is False


def test_a_complete_report_behind_an_earlier_incomplete_one_leaves_it_unmarked(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight(service, "ANSWERED")
    _round(service, target_id, "calculator", 0, incomplete=True)
    _round(service, target_id, "calculator-critic", 0)

    assert _marked(service, "ANSWERED") is False


@pytest.mark.parametrize("bystander", ["curator", "analyst"])
def test_a_bystanders_incomplete_report_alone_leaves_it_unmarked(
    project_root: Path, bystander: str
) -> None:
    service = _service(project_root)
    target_id = _inflight(service, "BYSTANDER")
    _round(service, target_id, "calculator", 0)
    _round(service, target_id, bystander, 0, incomplete=True)

    assert _marked(service, "BYSTANDER") is False


def test_an_incomplete_report_answering_a_brief_the_revert_abandoned_leaves_it_unmarked(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight(service, "REVERTED")
    brief_id = _brief(service, target_id, "calculator", 0)
    inflight_to_ready.apply(service.store, target_id, actor="human", reason="lost")
    assert service.store.brief_is_abandoned(brief_id)
    # The failed dispatch's report arrives late, on the abandoned brief.
    _report(service, target_id, "calculator", 0, brief_id, incomplete=True)
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")

    row = _rows(service)["REVERTED"]
    assert (row["state"], row["dispatch_in_motion"]) == ("inflight", False)
    assert row["incomplete_report"] is False


def test_a_bumping_edit_leaves_it_unmarked(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _inflight(service, "REVISED")
    _round(service, target_id, "calculator", 0, incomplete=True)
    assert _marked(service, "REVISED") is True

    service.target_update(target_id, actor="human", deliverables=["a reworked one"])

    target = service.store.target_get(target_id)
    assert (target["revision"], target["state"]) == (1, "inflight")
    assert _marked(service, "REVISED") is False


def test_no_other_state_is_marked(project_root: Path) -> None:
    service = _service(project_root)
    targets = {
        "DRAFT": _target(service, "DRAFT"),
        "READY": _target(service, "READY", state="ready"),
        "QUEUED": _queued(service, "QUEUED"),
        "BLOCKED": _inflight(service, "BLOCKED"),
        "COMPLETED": _inflight(service, "COMPLETED"),
    }
    for target_id in targets.values():
        _round(service, target_id, "calculator", 0, incomplete=True)
    inflight_to_blocked.apply(
        service.store, targets["BLOCKED"], actor="system", reason="stuck"
    )
    service.complete_target(targets["COMPLETED"], actor="human")

    rows = _rows(service)
    assert {label: rows[label]["state"] for label in targets} == {
        "DRAFT": "draft",
        "READY": "ready",
        "QUEUED": "queued",
        "BLOCKED": "blocked",
        "COMPLETED": "completed",
    }
    assert {label: rows[label]["incomplete_report"] for label in targets} == {
        label: False for label in targets
    }


def test_a_target_with_no_report_of_its_loop_is_unmarked(project_root: Path) -> None:
    service = _service(project_root)
    _inflight(service, "FRESH")

    assert _marked(service, "FRESH") is False


# --- The read itself -------------------------------------------------------------


def test_the_state_and_active_filters_keep_the_key(project_root: Path) -> None:
    service = _service(project_root)
    marked = _inflight(service, "MARKED")
    _round(service, marked, "calculator", 0, incomplete=True)
    _target(service, "IDLE", state="ready")

    by_state = _rows(service, state="inflight")
    assert list(by_state) == ["MARKED"]
    assert by_state["MARKED"]["incomplete_report"] is True
    by_active = _rows(service, active=True)
    assert list(by_active) == ["MARKED"]
    assert by_active["MARKED"]["incomplete_report"] is True
    by_inactive = _rows(service, active=False)
    assert list(by_inactive) == ["IDLE"]
    assert by_inactive["IDLE"]["incomplete_report"] is False


def test_the_read_evaluates_no_condition_of_completion(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    _round(service, _inflight(service, "AUTHOR"), "calculator", 0, incomplete=True)
    critic_closed = _inflight(service, "CRITIC")
    _round(service, critic_closed, "calculator", 0)
    _round(service, critic_closed, "calculator-critic", 0, incomplete=True)

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the targets read evaluated a condition of completion")

    monkeypatch.setattr(service, "_completion_conditions", refuse)
    monkeypatch.setattr(service, "unapproved_products", refuse)

    rows = _rows(service)
    assert rows["AUTHOR"]["incomplete_report"] is True
    assert rows["CRITIC"]["incomplete_report"] is True


def test_the_read_answers_on_a_project_whose_skills_are_not_composed(
    project_root: Path,
) -> None:
    service = _service(project_root, compose=False)
    target_id = _inflight(service, "UNCOMPOSED")
    _round(service, target_id, "calculator", 0, incomplete=True)

    assert _marked(service, "UNCOMPOSED") is True
    _assert_agrees_with_dispatch_rows(service)


# --- The field is the dispatch row's incomplete -----------------------------------


def test_the_field_is_the_dispatch_rows_incomplete_on_every_inflight_row_with_no_open_brief(
    project_root: Path,
) -> None:
    service = _service(project_root)
    _round(service, _inflight(service, "AUTHOR"), "calculator", 0, incomplete=True)
    complete = _inflight(service, "COMPLETE")
    _round(service, complete, "calculator", 0)
    critic = _inflight(service, "CRITIC")
    _round(service, critic, "calculator", 0)
    _round(service, critic, "calculator-critic", 0, incomplete=True)
    _round(service, _inflight(service, "BLOCKED"), "calculator", 0, blocked=True, incomplete=True)
    _round(service, _inflight(service, "RETIRED"), UNRESOLVABLE_KEY, 0, incomplete=True)
    _inflight(service, "FRESH")
    # A report both blocked and incomplete that a resume answered, the target
    # then brought back to inflight.
    resumed = _inflight(service, "RESUMED")
    _round(
        service, resumed, "calculator", 0,
        blocked=True, incomplete=True, blocked_on="a question",
    )
    service._reconcile_inflight_targets()
    assert service.store.target_get(resumed)["state"] == "blocked"
    service.resume_target(resumed, reason="the question is answered", actor="human")
    ready_to_queued.apply(service.store, resumed, actor="system")
    queued_to_inflight.apply(service.store, resumed, actor="system")

    _assert_agrees_with_dispatch_rows(service)
    rows = _rows(service)
    assert {label: row["incomplete_report"] for label, row in rows.items()} == {
        "AUTHOR": True,
        "COMPLETE": False,
        "CRITIC": True,
        "BLOCKED": False,
        "RETIRED": True,
        "FRESH": False,
        # The resume answered the report, which leaves the marker.
        "RESUMED": False,
    }


def test_a_loop_whose_critic_is_not_staffed_is_marked_as_its_dispatch_row_marks_it(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight(service, "UNSTAFFED")
    _round(service, target_id, "calculator", 0, incomplete=True)
    staff = [
        {**member, "enabled": False}
        if member.get("roles") == ["calculator"]
        else member
        for member in service.store.load_config()["staff"]
    ]
    service.update_staff_setting(staff)
    service.compose_skills()
    assert service._critic_role_set_for_author("calculator") is None

    assert _marked(service, "UNSTAFFED") is True
    _assert_agrees_with_dispatch_rows(service)
