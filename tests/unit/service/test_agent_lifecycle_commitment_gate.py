"""Resume and accept-blocked are the user's decisions; an agent may only commit
them under delegation.

Both settle a target the user has to have an opinion about: continue it on the
same plan, or close it with its blocker standing. The dashboard routes are the
default path and stay human-hardcoded. The MCP tools (`target.resume`,
`target.accept_blocked`) record the same decision when the user stated it in
conversation — and are refused unless the effective `workflow.auto_target`
setting delegates that sign-off, the same gate `draft → ready` reads
(`test_target_promotion_gate.py`).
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
    return service


def _blocked_target(service: BackendService, label: str = "Blocked target") -> str:
    """A `blocked` target carrying the blocked closing report accept-blocked needs."""
    target = service.store.target_create(
        label=label, deliverables=["a deliverable"], state="draft", actor="human"
    )
    target_id = target["id"]
    draft_to_ready.apply(service.store, target_id, actor="human")
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")
    service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target_id,
        revision=0,
        round=1,
        payload={"summary": "stuck", "blocked": True, "blocked_on": "a question"},
    )
    inflight_to_blocked.apply(service.store, target_id, actor="system")
    return target_id


# ---- resume ---------------------------------------------------------------


def test_agent_resume_refused_by_default(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _blocked_target(service)

    with pytest.raises(ValidationError, match="auto_target"):
        service.resume_target(target_id, reason="the user says continue", actor="agent")

    assert service.store.target_get(target_id)["state"] == "blocked"


def test_agent_resume_allowed_with_auto_target_on(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _blocked_target(service)
    service.store.patch_config("workflow.auto_target", True)

    result = service.resume_target(
        target_id, reason="the user answered the question", actor="agent"
    )

    assert result["state"] == "ready"
    assert result["active"]
    assert result["revision"] == 0


def test_agent_resume_allowed_under_the_full_auto_umbrella(project_root: Path) -> None:
    service = _service(project_root)
    service.store.patch_config("workflow.full_auto", True)
    target_id = _blocked_target(service)

    result = service.resume_target(target_id, reason="the user says go", actor="agent")

    assert result["state"] == "ready"
    assert service.get_settings()["workflow"]["auto_target"] is False


def test_agent_resume_from_completed_is_gated_too(project_root: Path) -> None:
    """The gate is the actor's authority, not the source state."""
    service = _service(project_root)
    target = service.store.target_create(
        label="Completed target", deliverables=["d"], state="draft", actor="human"
    )
    target_id = target["id"]
    service.complete_target(target_id, reason="done", actor="human")

    with pytest.raises(ValidationError, match="auto_target"):
        service.resume_target(target_id, reason="one more pass", actor="agent")

    service.store.patch_config("workflow.auto_target", True)
    assert (
        service.resume_target(target_id, reason="one more pass", actor="agent")["state"]
        == "ready"
    )


def test_human_resume_needs_no_delegation(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _blocked_target(service)

    result = service.resume_target(target_id, reason="answered")

    assert result["state"] == "ready"


# ---- accept-blocked -------------------------------------------------------


def test_agent_accept_blocked_refused_by_default(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _blocked_target(service)

    with pytest.raises(ValidationError, match="auto_target"):
        service.accept_blocked(
            target_id, reason="the blocker is non-essential", actor="agent"
        )

    assert service.store.target_get(target_id)["state"] == "blocked"


def test_agent_accept_blocked_allowed_with_auto_target_on(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _blocked_target(service)
    service.store.patch_config("workflow.auto_target", True)

    result = service.accept_blocked(
        target_id, reason="the user judged the remainder non-blocking", actor="agent"
    )

    assert result["state"] == "completed"
    assert result["revision"] == 0


def test_agent_accept_blocked_keeps_its_own_guards(project_root: Path) -> None:
    """Delegation grants authority, not an exemption: the state and
    closing-report guards still refuse."""
    service = _service(project_root)
    service.store.patch_config("workflow.auto_target", True)
    target = service.store.target_create(
        label="Not blocked", deliverables=["d"], state="draft", actor="human"
    )

    with pytest.raises(
        ValidationError,
        match="target 'Not blocked' cannot be accepted as blocked: the target is draft",
    ):
        service.accept_blocked(target["id"], reason="x", actor="agent")


def test_human_accept_blocked_needs_no_delegation(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _blocked_target(service)

    result = service.accept_blocked(target_id, reason="good enough")

    assert result["state"] == "completed"
