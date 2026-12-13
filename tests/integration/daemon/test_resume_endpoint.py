"""Verify ``POST /target/{id}/resume`` — the dashboard's human-exclusive
continuation of a blocked or completed target on the same target-revision.

A plan change goes the other way: a substantive content edit, which bumps the
revision and re-readies the target. This route is the case where the plan did
not change — an answer the loop was waiting on, or another pass on the same
plan — and the loop's briefs, reports, and judgments must stay linked. Like
delete and accept-blocked there is no agent-facing counterpart, and the
``reason`` is required.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService
from openphysics.workflow.transitions import (
    draft_to_ready,
    inflight_to_blocked,
    queued_to_inflight,
    ready_to_queued,
)


def _client(project_root):
    backend = BackendService(project_root)
    backend.initialize_project()
    return TestClient(create_app(service=backend)), backend


def _blocked_target(backend: BackendService, label: str = "B") -> str:
    target_id = backend.store.target_create(
        label=label, deliverables=["thing"], state="draft", actor="human"
    )["id"]
    draft_to_ready.apply(backend.store, target_id, actor="human")
    ready_to_queued.apply(backend.store, target_id, actor="system")
    queued_to_inflight.apply(backend.store, target_id, actor="system")
    inflight_to_blocked.apply(backend.store, target_id, actor="system")
    return target_id


def test_resume_readies_the_target_on_the_same_revision(project_root) -> None:
    client, backend = _client(project_root)
    target_id = _blocked_target(backend)
    rev_before = backend.store.target_get(target_id)["revision"]

    response = client.post(
        f"/target/{target_id}/resume",
        json={"reason": "planning question answered; same plan"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["target"]["state"] == "ready"
    assert backend.store.target_get(target_id)["revision"] == rev_before


def test_resume_records_the_reason_as_the_human(project_root) -> None:
    client, backend = _client(project_root)
    target_id = _blocked_target(backend)

    client.post(f"/target/{target_id}/resume", json={"reason": "licence renewed"})

    rows = [
        entry
        for entry in backend.store.get_change_log(limit=50)
        if entry.target_id == target_id and entry.operation == "resume"
    ]
    assert [(row.actor, row.reason) for row in rows] == [("human", "licence renewed")]


def test_resume_requires_a_non_empty_reason(project_root) -> None:
    client, backend = _client(project_root)
    target_id = _blocked_target(backend)

    for payload in ({}, {"reason": ""}, {"reason": "   "}, {"reason": 7}):
        response = client.post(f"/target/{target_id}/resume", json=payload)
        assert response.status_code == 400, (payload, response.text)
        assert "reason" in response.json()["detail"]
    assert backend.store.target_get(target_id)["state"] == "blocked"


def test_resume_on_a_non_blocked_target_returns_the_error_envelope(project_root) -> None:
    client, backend = _client(project_root)
    target_id = backend.store.target_create(
        label="R", deliverables=["thing"], state="draft", actor="human"
    )["id"]
    draft_to_ready.apply(backend.store, target_id, actor="human")

    response = client.post(f"/target/{target_id}/resume", json={"reason": "x"})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False
    assert (
        "target 'R' cannot be resumed: the target is ready; a resume continues a "
        "blocked or a completed target." in str(body["errors"])
    )


def test_resume_refuses_a_client_declared_actor(project_root) -> None:
    client, backend = _client(project_root)
    target_id = _blocked_target(backend)

    response = client.post(
        f"/target/{target_id}/resume",
        json={"reason": "answered", "actor": "agent"},
    )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["ok"] is False
    assert "'actor'" in result["errors"][0]["message"]
    assert backend.store.target_get(target_id)["state"] == "blocked"
    rows = [
        entry
        for entry in backend.store.get_change_log(limit=50)
        if entry.target_id == target_id and entry.operation == "resume"
    ]
    assert rows == []


def test_resume_advances_the_targets_change_cursor(project_root) -> None:
    client, backend = _client(project_root)
    target_id = _blocked_target(backend)
    before = backend.store.get_revision("targets")

    client.post(f"/target/{target_id}/resume", json={"reason": "answered"})

    assert backend.store.get_revision("targets") > before
