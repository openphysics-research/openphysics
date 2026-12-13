"""A target's lifecycle decisions and the effective ``workflow.auto_target``.

The decisions are the user's, committed in the dashboard; the setting, or the
``workflow.full_auto`` umbrella over it, delegates them to the main agents. With
it off an agent's ``target.complete`` and ``target.accept_incomplete`` refuse,
and an agent's content edit takes the edit gate: it stages where the revision
has produced work and demotes a workless sanctioned target to ``draft``. With it
on both completion tools commit, and an agent's edit takes the path a person's
takes, the refusals of a bump included; a staged edit stands past it for the
user to resolve. A human's calls read no setting. The dispatch row names the
user where the completing tool would refuse an agent. The fixture composes
skills so the role-set keys resolve.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ConflictError
from openphysics.formatting import format_workflow_get_status
from openphysics.mcp import target_tools
from openphysics.service import BackendService
from openphysics.workflow.transitions import (
    draft_to_ready,
    queued_to_inflight,
    ready_to_queued,
)

LABEL = "Phi4 one-loop beta"

#: The joint main of the default staffing.
MAIN = "orchestrator--assistant"

#: The leaf and the umbrella over it: every gate reads ``leaf OR full_auto``.
SETTINGS = ("workflow.auto_target", "workflow.full_auto")

#: What both completion tools tell an agent while the setting is off.
REFUSAL = (
    "completing a target or accepting an incomplete report's remainder is the "
    "user's decision: it is committable by agents only under the effective "
    "workflow.auto_target setting (or workflow.full_auto). Ask the user to use "
    "the dashboard's Mark completed, or to enable the setting."
)


def _service(project_root: Path, *, setting: str | None = None) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    if setting is not None:
        _set(service, setting, True)
    return service


def _set(service: BackendService, path: str, value: bool) -> None:
    service.set_config(values={path: value}, actor="human")


def _ready_target(service: BackendService, label: str = LABEL) -> str:
    target_id = service.store.target_create(
        label=label, deliverables=["beta function"], state="draft", actor="human"
    )["id"]
    draft_to_ready.apply(service.store, target_id, actor="human")
    service.store.set_target_active(target_id, active=True)
    return target_id


def _inflight_target(service: BackendService, label: str = LABEL) -> str:
    target_id = _ready_target(service, label)
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")
    return target_id


def _brief(service: BackendService, target_id: str, role_set: str, round: int) -> str:
    return service.store.upsert_communication(
        kind="brief", role_set=role_set, target_id=target_id,
        revision=0, round=round, payload={"objective": role_set},
    )["id"]


def _round(
    service: BackendService,
    target_id: str,
    role_set: str,
    round: int = 0,
    **flags: object,
) -> str:
    """A brief and the report that closes it; returns the report's id."""
    brief_id = _brief(service, target_id, role_set, round)
    return service.store.upsert_communication(
        kind="report", role_set=role_set, target_id=target_id,
        revision=0, round=round, brief_id=brief_id,
        payload={"summary": f"{role_set} done", **flags},
    )["id"]


def _blocked_target(service: BackendService) -> str:
    """An author's blocked closing report, settled to ``blocked``."""
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0, blocked=True, blocked_on="a question")
    service._reconcile_inflight_targets()
    assert service.store.target_get(target_id)["state"] == "blocked"
    return target_id


def _complete(service: BackendService) -> str:
    return target_tools.target_complete(service, label=LABEL, reason="the work is done")


def _accept(service: BackendService) -> str:
    return target_tools.target_accept_incomplete(
        service, label=LABEL, reason="the remainder is not needed"
    )


def _edit(service: BackendService, deliverables: list[str]) -> str:
    """The agent's ``target.update_target``, through the tool and its formatter."""
    return target_tools.target_update_target(
        service, label=LABEL, deliverables=deliverables
    )


def _rows(service: BackendService, target_id: str) -> list:
    return [
        entry
        for entry in service.store.get_change_log(limit=200)
        if entry.target_id == target_id
    ]


def _row(service: BackendService, target_id: str) -> dict:
    rows = service._dispatch_state_per_target([])
    return next(row for row in rows if row["target_id"] == target_id)


def _scout_complete(service: BackendService) -> str:
    target_id = _inflight_target(service)
    _round(service, target_id, "scout")
    return target_id


def _scout_incomplete(service: BackendService) -> str:
    target_id = _inflight_target(service)
    _round(service, target_id, "scout", 0, incomplete=True)
    return target_id


# --- The two completion tools with the setting off -------------------------------


@pytest.mark.parametrize(
    ("build", "call", "header"),
    [
        (_scout_complete, _complete, "target.complete rejected"),
        (_scout_incomplete, _accept, "target.accept_incomplete rejected"),
    ],
    ids=["complete", "accept-incomplete"],
)
def test_with_the_setting_off_neither_completion_tool_commits_for_an_agent(
    project_root: Path, build, call, header: str
) -> None:
    """Each on a target it completes with the setting on: the refusal names
    the setting and the user's route, and nothing is written."""
    service = _service(project_root)
    target_id = build(service)
    before = len(_rows(service, target_id))

    text = call(service)

    assert header in text
    assert REFUSAL in " ".join(text.split())
    assert target_id not in text
    assert service.store.target_get(target_id)["state"] == "inflight"
    assert len(_rows(service, target_id)) == before


@pytest.mark.parametrize(
    "build", [_inflight_target, _scout_complete], ids=["no-report", "complete-report"]
)
def test_with_the_setting_off_the_acceptance_refuses_an_agent_before_its_conditions(
    project_root: Path, build
) -> None:
    """A target the acceptance would refuse for its closing report is answered
    with the setting's sentence, not with what is unmet, and nothing is written."""
    service = _service(project_root)
    target_id = build(service)
    before = len(_rows(service, target_id))

    text = _accept(service)

    assert "target.accept_incomplete rejected" in text
    assert REFUSAL in " ".join(text.split())
    assert "no incomplete closing report" not in text
    assert service.store.target_get(target_id)["state"] == "inflight"
    assert len(_rows(service, target_id)) == before


def test_with_the_setting_off_an_already_completed_target_is_told_so(
    project_root: Path,
) -> None:
    """The refusal of a completed target comes before the setting's."""
    service = _service(project_root)
    target_id = _ready_target(service)
    service.complete_target(target_id, reason="done by hand")

    for call in (_complete, _accept):
        text = call(service)
        assert f"target '{LABEL}' is already completed." in text
        assert "workflow.auto_target" not in text


# --- An agent's edit under the setting ------------------------------------------


@pytest.mark.parametrize("setting", SETTINGS)
def test_under_the_setting_an_edit_of_a_worked_ready_target_applies_and_bumps(
    project_root: Path, setting: str
) -> None:
    service = _service(project_root, setting=setting)
    target_id = _ready_target(service)
    _round(service, target_id, "scout")

    text = _edit(service, ["beta function", "anomalous dimension"])

    stored = service.store.target_get(target_id)
    assert (stored["state"], stored["revision"]) == ("ready", 1)
    assert stored["deliverables"] == ["beta function", "anomalous dimension"]
    assert stored["pending_edit"] is None
    assert f"Content edit bumped target '{LABEL}' to revision 1." in text
    assert "Superseded now:" in text
    assert target_id not in text
    actors = {
        (entry.operation, entry.actor)
        for entry in _rows(service, target_id)
        if entry.operation in ("update", "bump_revision")
        and entry.field in ("deliverables", "revision")
    }
    assert actors == {("update", "agent"), ("bump_revision", "agent")}


@pytest.mark.parametrize("setting", SETTINGS)
def test_under_the_setting_an_edit_of_a_workless_ready_target_leaves_it_ready(
    project_root: Path, setting: str
) -> None:
    service = _service(project_root, setting=setting)
    target_id = _ready_target(service)

    text = _edit(service, ["beta function", "anomalous dimension"])

    stored = service.store.target_get(target_id)
    assert (stored["state"], stored["revision"]) == ("ready", 0)
    assert stored["deliverables"] == ["beta function", "anomalous dimension"]
    assert "Demoted" not in text
    assert not [
        entry for entry in _rows(service, target_id)
        if entry.operation == "demote_on_edit"
    ]


@pytest.mark.parametrize("setting", SETTINGS)
def test_under_the_setting_an_edit_of_a_blocked_target_bumps_and_re_readies_it(
    project_root: Path, setting: str
) -> None:
    service = _service(project_root, setting=setting)
    target_id = _blocked_target(service)

    _edit(service, ["beta function", "a reworked premise"])

    stored = service.store.target_get(target_id)
    assert (stored["state"], stored["revision"], stored["active"]) == ("ready", 1, True)
    assert stored["pending_edit"] is None
    reready = [
        entry for entry in _rows(service, target_id)
        if entry.operation == "reready_on_edit"
    ]
    assert [entry.actor for entry in reready] == ["agent"]


@pytest.mark.parametrize("actor", ["agent", "human"])
def test_under_the_setting_a_dispatch_in_motion_refuses_the_agent_as_a_person(
    project_root: Path, actor: str
) -> None:
    service = _service(project_root, setting="workflow.auto_target")
    target_id = _inflight_target(service)
    _brief(service, target_id, "calculator", 0)

    with pytest.raises(ConflictError) as refused:
        service.target_update(target_id, actor=actor, deliverables=["reworked"])

    assert "a running subagent cannot be superseded by an in-place edit" in str(
        refused.value
    )
    stored = service.store.target_get(target_id)
    assert (stored["deliverables"], stored["pending_edit"]) == (["beta function"], None)


def _target_with_a_curated_node(service: BackendService) -> str:
    """A ``ready`` target carrying a stable node minted from its prenode."""
    target_id = service.store.target_create(
        label=LABEL, deliverables=["beta function"], state="draft", actor="human"
    )["id"]
    handle = service.store.store_prenode(
        label_stem="s_channel_integral",
        description="s-channel loop integral",
        content="I(s) at one loop",
        target=target_id,
        revision=0,
        role_set="calculator",
    ).draft.draft_handle
    service.store.store_node(
        label="PROMOTED", draft_handle=handle, actor="human", override_review=True,
        description="curated", content="I(s) = 1",
        variables_introduced=[], variables_used=[], assumptions=[],
    )
    service.store.mark_draft_resolved(
        draft_handle=handle, resolution_state="resolved", note="curated"
    )
    draft_to_ready.apply(service.store, target_id, actor="human")
    return target_id


@pytest.mark.parametrize("actor", ["agent", "human"])
def test_under_the_setting_curated_stable_nodes_refuse_the_agent_as_a_person(
    project_root: Path, actor: str
) -> None:
    service = _service(project_root, setting="workflow.auto_target")
    target_id = _target_with_a_curated_node(service)

    with pytest.raises(ConflictError, match="curated stable nodes"):
        service.target_update(target_id, actor=actor, deliverables=["reworked"])

    stored = service.store.target_get(target_id)
    assert (stored["deliverables"], stored["revision"]) == (["beta function"], 0)
    assert stored["pending_edit"] is None


def test_a_staged_edit_stands_past_a_direct_edit_and_the_users_reject_clears_it(
    project_root: Path,
) -> None:
    """Staged while the setting was off; the agent's edit under it applies and
    leaves the staged one for the user, whose reject keeps the agent's edit."""
    service = _service(project_root)
    target_id = _blocked_target(service)
    staged = _edit(service, ["the staged one"])
    assert "for the user's review" in staged
    _set(service, "workflow.auto_target", True)

    _edit(service, ["the direct one"])

    stored = service.store.target_get(target_id)
    assert (stored["state"], stored["revision"]) == ("ready", 1)
    assert stored["deliverables"] == ["the direct one"]
    assert stored["pending_edit"]["fields"] == {"deliverables": ["the staged one"]}

    service.resolve_target_pending_edit(target_id, accept=False)

    stored = service.store.target_get(target_id)
    assert stored["pending_edit"] is None
    assert stored["deliverables"] == ["the direct one"]


# --- The two completion tools under the setting ----------------------------------


@pytest.mark.parametrize("setting", SETTINGS)
def test_under_the_setting_accept_incomplete_completes_on_the_remainder_alone(
    project_root: Path, setting: str
) -> None:
    service = _service(project_root, setting=setting)
    target_id = _scout_incomplete(service)

    _accept(service)

    assert service.store.target_get(target_id)["state"] == "completed"
    completion = next(
        entry for entry in _rows(service, target_id)
        if entry.field == "state" and entry.new_value == "completed"
    )
    assert (completion.operation, completion.actor) == ("inflight_to_completed", "agent")


@pytest.mark.parametrize("setting", SETTINGS)
def test_under_the_setting_accept_incomplete_names_what_else_is_unmet(
    project_root: Path, setting: str
) -> None:
    service = _service(project_root, setting=setting)
    target_id = _scout_incomplete(service)
    _brief(service, target_id, "scout", 1)

    text = _accept(service)

    assert (
        f"target '{LABEL}' cannot be completed: another brief of the target is open."
        in text
    )
    assert service.store.target_get(target_id)["state"] == "inflight"


# --- A human's calls ----------------------------------------------------------------


def test_with_the_setting_off_a_humans_acceptance_and_edit_are_unchanged(
    project_root: Path,
) -> None:
    service = _service(project_root)
    accepted = _scout_incomplete(service)

    service.accept_incomplete_report(accepted, reason="enough", actor="human")

    assert service.store.target_get(accepted)["state"] == "completed"

    edited = _ready_target(service, "Worked target")
    _round(service, edited, "scout")

    result = service.target_update(edited, actor="human", deliverables=["reworked"])

    assert (result["state"], result["revision"]) == ("ready", 1)
    assert "staged_pending_edit" not in result


# --- The dispatch row ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("build", "tool"),
    [
        (_scout_complete, "target.complete"),
        (_scout_incomplete, "target.accept_incomplete"),
    ],
    ids=["complete", "remainder"],
)
def test_the_row_names_the_user_where_the_tool_would_refuse(
    project_root: Path, build, tool: str
) -> None:
    service = _service(project_root)
    target_id = build(service)

    assert _row(service, target_id)["completes_by"] == "user"

    for setting in SETTINGS:
        _set(service, setting, True)
        assert _row(service, target_id)["completes_by"] == tool
        _set(service, setting, False)


def test_a_serve_after_the_setting_alone_changed_carries_the_row_and_its_tail(
    project_root: Path,
) -> None:
    service = _service(project_root)
    _scout_complete(service)
    first = format_workflow_get_status(
        service.get_workflow_status(role_set=MAIN, session_id="s1")
    )
    assert "next: brief scout r1, or ask the user to mark it completed." in first

    _set(service, "workflow.auto_target", True)
    second = service.get_workflow_status(role_set=MAIN, session_id="s1")

    assert second["serve"]["mode"] == "delta"
    assert "dispatch_state" in second["subscriptions"]
    text = format_workflow_get_status(second)
    assert "next: brief scout r1, or complete the target." in text
    assert "ask the user to mark it completed" not in text
