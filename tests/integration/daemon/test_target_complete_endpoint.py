"""Verify ``POST /target/{id}/complete`` — the dashboard's hand-completion.

The route is the human's; an agent's ``target.complete`` has its reach only
under the effective ``workflow.auto_target``. Unlike every other completion
path no gate runs: the user's confirm is the sign-off.
The endpoint must complete from any non-completed state, ack its own
confirm-done gate, and refuse an already-completed target with the documented
error envelope.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService
from openphysics.workflow.transitions import (
    draft_to_ready,
    queued_to_inflight,
    ready_to_queued,
)


def _client(project_root):
    backend = BackendService(project_root)
    backend.initialize_project()
    return TestClient(create_app(service=backend)), backend


def _inflight_target(backend: BackendService) -> str:
    target_id = backend.store.target_create(
        label="I", deliverables=["thing"], state="draft", actor="human"
    )["id"]
    draft_to_ready.apply(backend.store, target_id, actor="human")
    ready_to_queued.apply(backend.store, target_id, actor="system")
    queued_to_inflight.apply(backend.store, target_id, actor="system")
    return target_id


def test_complete_endpoint_completes_an_inflight_target_with_no_report(
    project_root,
) -> None:
    """The review gate (C46) never runs — there is no closing report at all."""
    client, backend = _client(project_root)
    target_id = _inflight_target(backend)
    rev_before = backend.store.target_get(target_id)["revision"]

    response = client.post(
        f"/target/{target_id}/complete", json={"reason": "called it done"}
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["target"]["state"] == "completed"
    assert body["target"]["active"] is False
    assert backend.store.target_get(target_id)["revision"] == rev_before


def test_complete_endpoint_acks_the_confirm_done_gate(project_root) -> None:
    client, backend = _client(project_root)
    target_id = _inflight_target(backend)

    client.post(f"/target/{target_id}/complete", json={})

    attention = client.get("/attention").json()
    assert f"target_completed:{target_id}" not in [
        item["id"] for item in attention["items"]
    ]


def test_complete_endpoint_completes_a_draft(project_root) -> None:
    client, backend = _client(project_root)
    target_id = backend.store.target_create(
        label="D", deliverables=["thing"], state="draft", actor="human"
    )["id"]

    response = client.post(f"/target/{target_id}/complete", json={})

    assert response.json()["target"]["state"] == "completed"


def test_complete_endpoint_refuses_an_already_completed_target(project_root) -> None:
    client, backend = _client(project_root)
    target_id = _inflight_target(backend)
    client.post(f"/target/{target_id}/complete", json={})

    response = client.post(f"/target/{target_id}/complete", json={})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False
    assert "already completed" in str(body["errors"]).lower()
