"""Hand-complete: the mark-completed action completes a target from any state.

The human's, and an agent's ``target.complete`` under the effective
``workflow.auto_target``. The action deliberately bypasses the completion gates
(C46's review gate for an ``inflight`` target, the acceptance tools'
closing-report requirements for the rest) — the click is the sign-off. What must
hold instead is that it stays distinguishable in the audit trail, clears the
dashboard focus flag, and, on the human's route, acks its own confirm-done gate.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.service import BackendService
from openphysics.workflow.transitions import (
    AGENT_TRANSITION_EDGES,
    SYSTEM_OWNED_EDGES,
    apply_target_transition,
    draft_to_ready,
    hand_complete,
    inflight_to_blocked,
    queued_to_inflight,
    ready_to_queued,
)


_FORWARD_PATH = {
    "draft": [],
    "ready": [draft_to_ready],
    "queued": [draft_to_ready, ready_to_queued],
    "inflight": [draft_to_ready, ready_to_queued, queued_to_inflight],
    "blocked": [draft_to_ready, ready_to_queued, queued_to_inflight, inflight_to_blocked],
}
_PATH_ACTOR = {
    "draft_to_ready": "human",
    "ready_to_queued": "system",
    "queued_to_inflight": "system",
    "inflight_to_blocked": "system",
}


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def _target_in_state(service: BackendService, state: str) -> str:
    target = service.store.target_create(
        label=f"Target {state}",
        deliverables=["thing"],
        state="draft",
        active=False,
        actor="human",
    )
    for module in _FORWARD_PATH[state]:
        module.apply(service.store, target["id"], actor=_PATH_ACTOR[module.OPERATION])
    return target["id"]


@pytest.mark.parametrize("from_state", sorted(_FORWARD_PATH))
def test_complete_target_from_every_non_completed_state(
    project_root: Path, from_state: str
) -> None:
    service = _service(project_root)
    target_id = _target_in_state(service, from_state)
    service.store.set_target_active(target_id, active=True, actor="human")

    result = service.complete_target(target_id, reason="called it done")

    assert result["state"] == "completed"
    assert result["active"] is False
    state_rows = [
        e
        for e in service.store.get_change_log(limit=30)
        if e.target_id == target_id and e.field == "state"
    ]
    assert state_rows[0].operation == "hand_complete"
    assert state_rows[0].old_value == from_state
    assert state_rows[0].new_value == "completed"
    assert state_rows[0].actor == "human"


def test_hand_complete_acks_its_own_confirm_done_gate(project_root: Path) -> None:
    """The confirm dialog already asked; re-raising the confirm-done gate would
    ask the same question twice."""
    service = _service(project_root)
    target_id = _target_in_state(service, "inflight")

    service.complete_target(target_id)

    assert f"target_completed:{target_id}" in service.store.list_acked_attention_ids()
    item_ids = [item["id"] for item in service.get_attention()["items"]]
    assert f"target_completed:{target_id}" not in item_ids


def test_hand_complete_does_not_bump_the_target_revision(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _target_in_state(service, "inflight")
    before = service.store.target_get(target_id)["revision"]

    service.complete_target(target_id)

    assert service.store.target_get(target_id)["revision"] == before


def test_complete_target_refuses_an_already_completed_target(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _target_in_state(service, "inflight")
    service.complete_target(target_id)

    with pytest.raises(ValidationError, match="already completed"):
        service.complete_target(target_id)


def test_hand_complete_module_rejects_a_completed_source_state(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _target_in_state(service, "inflight")
    service.complete_target(target_id)

    with pytest.raises(ValidationError):
        hand_complete.apply(
            service.store, target_id, from_state="completed", actor="human"
        )


def test_draft_to_completed_is_system_owned_not_agent_requestable(
    project_root: Path,
) -> None:
    """Hand-complete is the human's, and an agent's only through
    ``target.complete`` under the effective ``workflow.auto_target``: the edge it
    needs must not become requestable through the generic agent transition
    surface."""
    assert ("draft", "completed") in SYSTEM_OWNED_EDGES
    assert ("draft", "completed") not in AGENT_TRANSITION_EDGES

    service = _service(project_root)
    target_id = _target_in_state(service, "draft")
    with pytest.raises(Exception):
        apply_target_transition(service.store, target_id, "completed", actor="agent")
    assert service.store.target_get(target_id)["state"] == "draft"


def test_hand_complete_is_not_in_the_per_edge_module_registry() -> None:
    """One module, five source states — it cannot be an entry in the edge→module
    dict, and registering it there would also make ``target.transition`` resolve
    a completion the acceptance tools own."""
    from openphysics.workflow.transitions import _MODULE_BY_EDGE, _TRANSITION_MODULES

    assert hand_complete not in _TRANSITION_MODULES
    assert ("draft", "completed") not in _MODULE_BY_EDGE
