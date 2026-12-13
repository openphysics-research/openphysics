"""A targetless blocked/incomplete report retires by dismissal (DR-8).

Every other retirement clause in the two Act-now slices is target-keyed, so a
report with no target — a Scout survey, an Analyst dispatch, a Curator run —
used to sit in "Act now" forever with no action that could clear it. The
dismissal is the Assistant recording the user's decision that the row needs no
further action: three payload keys, no schema change, and both slices read
them.

It is deliberately narrow. A *targeted* report retires through its target's own
lifecycle, so dismissing one is refused rather than quietly accepted — the
target's decision is still open.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import NotFoundError, ValidationError
from openphysics.formatting import format_workflow_get_status
from openphysics.mcp import comm_tools
from openphysics.service import BackendService

_MAIN_KEY = "orchestrator--assistant"


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root, process="mcp")
    service.initialize_project()
    service.compose_skills()
    return service


def _targetless_report(
    service: BackendService,
    *,
    blocked: bool = False,
    incomplete: bool = False,
    role_set: str = "scout",
    summary: str = "the survey stalled",
) -> str:
    payload: dict = {"summary": summary}
    if blocked:
        payload["blocked"] = True
        payload["blocked_on"] = "the catalog is unreachable"
    if incomplete:
        payload["incomplete"] = True
    row = service.store.upsert_communication(
        kind="report", role_set=role_set, target_id=None, round=None, payload=payload
    )
    return row["id"]


def _slice_ids(service: BackendService) -> tuple[list[str], list[str]]:
    return (
        [row["id"] for row in service.store.list_recent_blockers()],
        [row["id"] for row in service.store.list_recent_incomplete_warnings()],
    )


# ---- the retirement -------------------------------------------------------


def test_dismissal_retires_a_targetless_blocker(project_root: Path) -> None:
    service = _service(project_root)
    report_id = _targetless_report(service, blocked=True)
    assert _slice_ids(service) == ([report_id], [])

    service.store.dismiss_targetless_report(
        report_id, reason="the user read it and wants nothing further", actor="agent"
    )

    assert _slice_ids(service) == ([], [])


def test_dismissal_retires_a_targetless_incomplete_warning(
    project_root: Path,
) -> None:
    service = _service(project_root)
    report_id = _targetless_report(service, incomplete=True)
    assert _slice_ids(service) == ([], [report_id])

    service.store.dismiss_targetless_report(
        report_id, reason="the user decided it needs no follow-up", actor="agent"
    )

    assert _slice_ids(service) == ([], [])


def test_the_marker_survives_a_re_serve(project_root: Path) -> None:
    """The record is durable, not a per-serve suppression: the payload keys
    are what the slices read, so the row stays retired across reads."""
    service = _service(project_root)
    report_id = _targetless_report(service, blocked=True)
    service.store.dismiss_targetless_report(
        report_id, reason="the user decided", actor="agent"
    )

    for _ in range(3):
        assert _slice_ids(service) == ([], [])

    payload = service.store.get_communication(report_id)["payload"]
    assert payload["dismissed_by"] == "agent"
    assert payload["dismiss_reason"] == "the user decided"
    assert payload["dismissed_at"]
    # The report's own content is untouched — the row stays the truthful record.
    assert payload["summary"] == "the survey stalled"
    assert payload["blocked"] is True


def test_dismissal_leaves_another_targetless_row_standing(
    project_root: Path,
) -> None:
    service = _service(project_root)
    dismissed = _targetless_report(service, blocked=True)
    standing = _targetless_report(service, blocked=True, role_set="curator")

    service.store.dismiss_targetless_report(
        dismissed, reason="the user decided", actor="agent"
    )

    assert _slice_ids(service) == ([standing], [])


def test_the_headline_stops_counting_a_dismissed_row(project_root: Path) -> None:
    service = _service(project_root)
    report_id = _targetless_report(service, incomplete=True)
    first = format_workflow_get_status(
        service.get_workflow_status(role_set=_MAIN_KEY, session_id="s-before")
    )
    assert "1 targetless report(s) await dismissal" in first

    service.store.dismiss_targetless_report(
        report_id, reason="the user decided", actor="agent"
    )

    after = format_workflow_get_status(
        service.get_workflow_status(role_set=_MAIN_KEY, session_id="s-after")
    )
    assert "targetless" not in after


def test_the_row_renders_its_id_and_the_retirement_route(
    project_root: Path,
) -> None:
    """The row is addressed by id: it carries no target label, and the tool
    that retires it takes the report id."""
    service = _service(project_root)
    report_id = _targetless_report(service, blocked=True)

    rendered = format_workflow_get_status(
        service.get_workflow_status(role_set=_MAIN_KEY, session_id="s-render")
    )

    assert (
        f"Report: comm.get_report `{report_id}`; retire with "
        "comm.dismiss_report once the user has decided." in rendered
    )


# ---- the refusals ---------------------------------------------------------


def test_a_targeted_report_is_refused(project_root: Path) -> None:
    service = _service(project_root)
    target = service.store.target_create(label="A real target")
    row = service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target["id"],
        revision=0,
        round=1,
        payload={"summary": "stuck", "blocked": True},
    )

    with pytest.raises(ValidationError, match="belongs to a target"):
        service.store.dismiss_targetless_report(
            row["id"], reason="x", actor="agent"
        )

    assert _slice_ids(service) == ([row["id"]], [])


def test_a_brief_is_refused(project_root: Path) -> None:
    service = _service(project_root)
    brief = service.store.upsert_communication(
        kind="brief", role_set="scout", target_id=None, round=None,
        payload={"objective": "survey the literature"},
    )

    with pytest.raises(ValidationError, match="not a report"):
        service.store.dismiss_targetless_report(
            brief["id"], reason="x", actor="agent"
        )


def test_a_clean_report_is_refused(project_root: Path) -> None:
    """Nothing to retire: a report that is neither blocked nor incomplete is on
    no Act-now surface."""
    service = _service(project_root)
    report_id = _targetless_report(service, summary="the survey completed")

    with pytest.raises(ValidationError, match="neither blocked nor incomplete"):
        service.store.dismiss_targetless_report(
            report_id, reason="x", actor="agent"
        )


def test_a_second_dismissal_is_refused(project_root: Path) -> None:
    service = _service(project_root)
    report_id = _targetless_report(service, blocked=True)
    service.store.dismiss_targetless_report(
        report_id, reason="the user decided", actor="agent"
    )

    with pytest.raises(ValidationError, match="already dismissed"):
        service.store.dismiss_targetless_report(
            report_id, reason="again", actor="agent"
        )

    # The first decision's record is not overwritten by the refused second one.
    payload = service.store.get_communication(report_id)["payload"]
    assert payload["dismiss_reason"] == "the user decided"


def test_an_unknown_id_is_refused(project_root: Path) -> None:
    service = _service(project_root)

    with pytest.raises(NotFoundError):
        service.store.dismiss_targetless_report(
            "comm-does-not-exist", reason="x", actor="agent"
        )


# ---- the MCP surface ------------------------------------------------------


def test_the_tool_records_the_agent_actor_and_confirms(project_root: Path) -> None:
    service = _service(project_root)
    report_id = _targetless_report(service, blocked=True)

    text = comm_tools.dismiss_report(
        service, report_id=report_id, reason="the user decided in conversation"
    )

    assert f"Dismissed report {report_id}" in text
    payload = service.store.get_communication(report_id)["payload"]
    assert payload["dismissed_by"] == "agent"
    assert payload["dismiss_reason"] == "the user decided in conversation"


def test_the_tool_wears_the_error_envelope(project_root: Path) -> None:
    service = _service(project_root)
    target = service.store.target_create(label="Targeted")
    row = service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=target["id"],
        revision=0, round=1, payload={"summary": "stuck", "blocked": True},
    )

    text = comm_tools.dismiss_report(service, report_id=row["id"], reason="x")

    assert "comm.dismiss_report rejected" in text
    assert "belongs to a target" in text
