"""Containment on the scoped daemon routes.

A request-supplied ``project_root`` must resolve to the daemon's ambient root or
a path under it; anything else is a 400. The authoring-mode Workshop flow —
which scopes to ``<workspace>/authoring-target`` — stays in scope and keeps
composing."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService


def _client(project_root: Path) -> TestClient:
    backend = BackendService(project_root, process="daemon")
    return TestClient(create_app(service=backend))


def test_compose_accepts_contained_fixture_root(project_root: Path) -> None:
    """The Workshop's sandbox path lives under the ambient root and composes."""
    client = _client(project_root)
    fixture = project_root / "authoring-target"
    fixture.mkdir(parents=True)
    BackendService(fixture).initialize_project()

    response = client.post("/skills/compose", json={"project_root": str(fixture)})
    assert response.status_code == 200
    assert response.json().get("ok") is True


def test_compose_rejects_out_of_scope_root(project_root: Path, tmp_path: Path) -> None:
    client = _client(project_root)
    outside = tmp_path / "elsewhere"
    outside.mkdir()

    response = client.post("/skills/compose", json={"project_root": str(outside)})
    assert response.status_code == 400
    assert "outside" in response.json()["detail"]


def test_scoped_get_rejects_out_of_scope_root(project_root: Path, tmp_path: Path) -> None:
    client = _client(project_root)
    outside = tmp_path / "elsewhere"
    outside.mkdir()

    response = client.get(
        "/skills/diagnostics", params={"project_root": str(outside)}
    )
    assert response.status_code == 400
    assert "outside" in response.json()["detail"]
