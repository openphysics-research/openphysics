"""Verify ``POST /target/{id}/accept-blocked`` — the dashboard's human-exclusive
acceptance of a blocked target's result (Obs 4a).

Like delete, there is no agent-facing counterpart: agents surface the option, the
human commits it behind a confirm dialog. It completes a ``blocked`` target
directly (``blocked → completed``, ``actor=human``) without the revision-bumping
``blocked → ready`` reopen.
"""

from __future__ import annotations

import sqlite3

import pytest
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


def _blocked_target_with_report(backend: BackendService) -> str:
    target_id = backend.store.target_create(
        label="B", deliverables=["thing"], state="draft", actor="human"
    )["id"]
    draft_to_ready.apply(backend.store, target_id, actor="human")
    ready_to_queued.apply(backend.store, target_id, actor="system")
    queued_to_inflight.apply(backend.store, target_id, actor="system")
    inflight_to_blocked.apply(backend.store, target_id, actor="system")
    backend.store.upsert_communication(
        kind="report", role_set="calculator", target_id=target_id, revision=0,
        round=1, payload={"summary": "s", "incomplete": True, "blocked": True},
    )
    return target_id


def test_accept_blocked_completes_target(project_root) -> None:
    client, backend = _client(project_root)
    target_id = _blocked_target_with_report(backend)
    rev_before = backend.store.target_get(target_id)["revision"]

    response = client.post(
        f"/target/{target_id}/accept-blocked",
        json={"reason": "blocker was a non-essential cross-check"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["target"]["state"] == "completed"
    assert backend.store.target_get(target_id)["revision"] == rev_before  # no bump


def test_accept_blocked_on_non_blocked_returns_error_envelope(project_root) -> None:
    client, backend = _client(project_root)
    # A ready (not blocked) target — the action refuses.
    target_id = backend.store.target_create(
        label="R", deliverables=["thing"], state="draft", actor="human"
    )["id"]
    draft_to_ready.apply(backend.store, target_id, actor="human")

    response = client.post(
        f"/target/{target_id}/accept-blocked", json={"reason": "x"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False
    assert "target 'R' cannot be accepted as blocked: the target is ready." in str(
        body["errors"]
    )


@pytest.mark.parametrize("reason", [5, ["abc"], False])
@pytest.mark.parametrize("route", ["transition", "complete", "accept-blocked"])
def test_target_write_refuses_a_nonstring_reason(project_root, route, reason) -> None:
    client, backend = _client(project_root)
    if route == "accept-blocked":
        target_id = _blocked_target_with_report(backend)
    else:
        target_id = backend.store.target_create(label="Reason case", deliverables=["work"])["id"]
    before = backend.store.target_get(target_id)
    with sqlite3.connect(backend.paths.db_path) as conn:
        rows = conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0]
    body = {"reason": reason}
    if route == "transition":
        body["to_state"] = "ready"
    response = client.post(f"/target/{target_id}/{route}", json=body)
    assert response.status_code == 400
    assert response.json() == {"detail": "The reason must be a string."}
    assert backend.store.target_get(target_id) == before
    with sqlite3.connect(backend.paths.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0] == rows
