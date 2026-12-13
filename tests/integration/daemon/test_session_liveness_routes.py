"""Daemon-route integration for band-3 main-thread liveness/identity.

The ``POST /session/{identity,turn-start,turn-end}`` routes mutate
``agent_sessions`` through the service, and the result surfaces via
``GET /sessions`` (which now carries ``current_turn_started_at``).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    project_root = tmp_path / "project"
    project_root.mkdir()
    BackendService(project_root, process="daemon").initialize_project()
    return TestClient(create_app(str(project_root)))


def _session(client: TestClient, session_id: str):
    rows = client.get("/sessions").json()
    return next((s for s in rows if s["session_id"] == session_id), None)


def test_turn_start_then_end_drives_liveness(client: TestClient) -> None:
    assert client.post("/session/turn-start", json={"session_id": "main-O"}).status_code == 200
    row = _session(client, "main-O")
    assert row is not None
    assert row["session_kind"] == "main"
    assert row["current_turn_started_at"] is not None

    assert client.post("/session/turn-end", json={"session_id": "main-O"}).status_code == 200
    assert _session(client, "main-O")["current_turn_started_at"] is None


def test_identity_route_binds_role_born_certain(client: TestClient) -> None:
    resp = client.post(
        "/session/identity",
        json={"session_id": "main-O", "role_set": "orchestrator", "cwd": "/w"},
    )
    assert resp.status_code == 200
    assert resp.json()["bound"] is True
    row = _session(client, "main-O")
    assert row["role_attribution"] == "orchestrator"
    assert row["role_attribution_confidence"] == "certain"


def test_identity_route_tolerates_missing_role_set(client: TestClient) -> None:
    resp = client.post("/session/identity", json={"session_id": "main-O"})
    assert resp.status_code == 200
    assert resp.json()["bound"] is False
