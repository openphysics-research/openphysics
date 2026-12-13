"""Daemon-payload contract: per the daemon API contract (daemon-api-contract.md).

`GET /health` returns daemon status, a salted project fingerprint, PID, port,
and whether the project is initialized. `GET /readiness` returns an envelope with
`project_root`, `provider`, `overall_status`, `checks`, and `setup_actions`.

These tests use the FastAPI app directly rather than spinning up a real
subprocess, so they run quickly and would have caught the reviewer
finding about a bare-list `/readiness` response.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.daemon_runtime import DaemonRuntime
from openphysics.project import project_fingerprint
from openphysics.service import BackendService


@pytest.fixture
def initialized_project(tmp_path: Path) -> Path:
    project_root = tmp_path / "project"
    project_root.mkdir()
    service = BackendService(project_root, process="daemon")
    service.initialize_project()
    return project_root


def _client(project_root: Path, runtime: DaemonRuntime | None = None) -> TestClient:
    app = create_app(str(project_root), runtime=runtime)
    return TestClient(app)


def test_health_response_has_required_fields_post_init(initialized_project: Path) -> None:
    runtime = DaemonRuntime(
        initialized_project,
        host="127.0.0.1",
        port=9999,
        idle_timeout_seconds=900.0,
        lock_check_interval_seconds=2.0,
    )
    with _client(initialized_project, runtime=runtime) as client:
        response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    # The path itself is deliberately absent: `/health` is unauthenticated, so
    # it publishes a salted digest a client can only verify against a root it
    # already knows.
    assert "project_root" not in body
    assert body["project_fingerprint"] == project_fingerprint(
        initialized_project, body["fingerprint_salt"]
    )
    assert body["initialized"] is True
    assert isinstance(body["pid"], int)
    assert isinstance(body["port"], int)


def test_health_response_pre_init_still_reports_pid_port(tmp_path: Path) -> None:
    project_root = tmp_path / "pre-init"
    project_root.mkdir()
    runtime = DaemonRuntime(
        project_root,
        host="127.0.0.1",
        port=9998,
        idle_timeout_seconds=900.0,
        lock_check_interval_seconds=2.0,
    )
    with _client(project_root, runtime=runtime) as client:
        response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["initialized"] is False
    assert body["pid"] == runtime.pid
    assert body["port"] == 9998


def test_readiness_response_returns_object_envelope(initialized_project: Path) -> None:
    with _client(initialized_project) as client:
        response = client.get("/readiness")
    assert response.status_code == 200
    body = response.json()
    assert isinstance(body, dict), "readiness must return an object envelope, not a bare list"
    assert body["project_root"] == str(initialized_project)
    assert "provider" in body
    assert body["overall_status"] in {"ready", "warning", "blocking", "unknown"}
    assert isinstance(body["checks"], list)
    assert isinstance(body["setup_actions"], list)
