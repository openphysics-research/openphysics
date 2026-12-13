"""``draft → ready`` is the user's sign-off (data-model.md ``active``): the
edge marks a target dispatchable and joins it to the active set in one
transaction, so an agent promoting its own proposals would feed the dispatch
flow directly. Agent actors are refused unless the effective
``workflow.auto_target`` is on — the leaf, or the ``workflow.full_auto``
umbrella over it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.service import BackendService


def _drafted(service: BackendService, label: str = "promotion-gate-probe") -> str:
    row = service.store.target_propose(
        label=label,
        deliverables=["a deliverable"],
        actor="agent",
    )
    assert row["state"] == "draft"
    return row["id"]


def test_agent_promotion_refused_by_default(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    target_id = _drafted(service)
    with pytest.raises(ValidationError, match="auto_target"):
        service.target_transition(target_id, to_state="ready", actor="agent")
    assert service.store.target_get(target_id)["state"] == "draft"
    assert not service.store.target_get(target_id)["active"]


def test_agent_promotion_allowed_with_auto_target_on(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    target_id = _drafted(service)
    service.store.patch_config("workflow.auto_target", True)
    result = service.target_transition(target_id, to_state="ready", actor="agent")
    assert result["state"] == "ready"
    assert result["active"]


def test_agent_promotion_allowed_under_the_full_auto_umbrella(project_root: Path) -> None:
    """The umbrella opens the gate without touching the leaf, and switching it
    back off restores the refusal — the leaf never moved."""
    service = BackendService(project_root)
    service.initialize_project()
    service.store.patch_config("workflow.full_auto", True)
    first = _drafted(service, "umbrella-on")
    result = service.target_transition(first, to_state="ready", actor="agent")
    assert result["state"] == "ready"
    assert service.get_settings()["workflow"]["auto_target"] is False

    service.store.patch_config("workflow.full_auto", False)
    second = _drafted(service, "umbrella-off")
    with pytest.raises(ValidationError, match="auto_target"):
        service.target_transition(second, to_state="ready", actor="agent")


def test_human_promotion_needs_no_delegation(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    target_id = _drafted(service)
    result = service.target_transition(target_id, to_state="ready", actor="human")
    assert result["state"] == "ready"
    assert result["active"]


def test_agent_reopen_edges_stay_available(project_root: Path) -> None:
    """The gate covers promotion only — the sanctioned re-dispatch/reopen
    moves (which do not activate) keep working for the orchestrator."""
    service = BackendService(project_root)
    service.initialize_project()
    target_id = _drafted(service)
    service.target_transition(target_id, to_state="ready", actor="human")
    result = service.target_transition(target_id, to_state="draft", actor="agent")
    assert result["state"] == "draft"
