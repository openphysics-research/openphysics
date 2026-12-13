"""An agent's content edit on a workless target demotes it to draft (note 78).

A sanctioned target carries the user's sign-off. When an agent substantively
edits its content and the revision has produced nothing, the edit applies without
a bump — but the sign-off predates it, so ``BackendService.target_update`` demotes
to ``draft`` and the existing draft gate is the re-sanction surface. Uniform over
``ready``, ``queued``, and a workless ``blocked``/``completed``. A human edit (the
approver) leaves the state alone, and a non-content edit never demotes.

The disposition travels from the gate that classified it (``"reapprove"``)
rather than being re-derived here, so the two cannot drift.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.service import BackendService
from openphysics.workflow.transitions import (
    inflight_to_blocked,
    inflight_to_completed,
    queued_to_inflight,
    ready_to_queued,
)


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


_SETTLE = {
    "queued": ((ready_to_queued, "system"),),
    "blocked": (
        (ready_to_queued, "system"),
        (queued_to_inflight, "system"),
        (inflight_to_blocked, "system"),
    ),
    "completed": (
        (ready_to_queued, "system"),
        (queued_to_inflight, "system"),
        (inflight_to_completed, "system"),
    ),
}


def test_agent_content_edit_demotes_ready_target_to_draft(project_root: Path) -> None:
    service = _service(project_root)
    tid = service.store.target_create(label="T", deliverables=["a"], state="ready")["id"]
    assert service.store.target_get(tid)["state"] == "ready"

    result = service.target_update(tid, actor="agent", deliverables=["a", "b"])

    assert result["state"] == "draft"
    # The payload names the edit as the cause; without it the agent reads the
    # draft state as someone else's doing.
    assert result["demoted_from"] == "ready"
    assert service.store.target_get(tid)["state"] == "draft"


def test_human_content_edit_leaves_ready_target_ready(project_root: Path) -> None:
    service = _service(project_root)
    tid = service.store.target_create(label="T", deliverables=["a"], state="ready")["id"]

    service.target_update(tid, actor="human", deliverables=["a", "b"])

    assert service.store.target_get(tid)["state"] == "ready"


def test_agent_noncontent_edit_leaves_ready_target_ready(project_root: Path) -> None:
    service = _service(project_root)
    tid = service.store.target_create(label="T", state="ready")["id"]

    # ``label`` is cosmetic — it does not bump the revision, so the approval holds.
    service.target_update(tid, actor="agent", label="T renamed")

    assert service.store.target_get(tid)["state"] == "ready"


def test_agent_edit_to_draft_target_is_a_noop_on_state(project_root: Path) -> None:
    service = _service(project_root)
    tid = service.store.target_propose(label="T", deliverables=["a"])["id"]
    assert service.store.target_get(tid)["state"] == "draft"

    service.target_update(tid, actor="agent", deliverables=["a", "b"])

    assert service.store.target_get(tid)["state"] == "draft"


@pytest.mark.parametrize("state", sorted(_SETTLE))
def test_a_workless_agent_edit_demotes_from_every_sanctioned_state(
    project_root: Path, state: str
) -> None:
    """OSD-2: uniform. A workless `blocked`/`completed` target included — the
    edit signals intent to work it, and the draft gate is where the user says so.
    """
    service = _service(project_root)
    tid = service.store.target_create(label=f"T-{state}", deliverables=["a"], state="ready")["id"]
    for module, actor in _SETTLE[state]:
        module.apply(service.store, tid, actor=actor)
    assert service.store.target_get(tid)["state"] == state

    result = service.target_update(tid, actor="agent", deliverables=["a", "b"])

    assert result["state"] == "draft"
    assert result["demoted_from"] == state
    assert result["revision"] == 0
    assert result["deliverables"] == ["a", "b"]


@pytest.mark.parametrize("state", sorted(_SETTLE))
def test_a_workless_human_edit_applies_in_place_from_every_state(
    project_root: Path, state: str
) -> None:
    """The user's own act is its own sanction, so nothing is withdrawn."""
    service = _service(project_root)
    tid = service.store.target_create(label=f"T-{state}", deliverables=["a"], state="ready")["id"]
    for module, actor in _SETTLE[state]:
        module.apply(service.store, tid, actor=actor)

    result = service.target_update(tid, actor="human", deliverables=["a", "b"])

    assert result["state"] == state
    assert result["revision"] == 0
    assert result["deliverables"] == ["a", "b"]


def test_a_demotion_out_of_completed_clears_the_confirm_done_ack(
    project_root: Path,
) -> None:
    """The ack is keyed to the target, so it retires with the state it describes
    — whichever write moves the target out of `completed`."""
    service = _service(project_root)
    tid = service.store.target_create(label="T", deliverables=["a"], state="ready")["id"]
    for module, actor in _SETTLE["completed"]:
        module.apply(service.store, tid, actor=actor)
    service.store.ack_attention_item(f"target_completed:{tid}")

    service.target_update(tid, actor="agent", deliverables=["a", "b"])

    assert f"target_completed:{tid}" not in service.store.list_acked_attention_ids()
