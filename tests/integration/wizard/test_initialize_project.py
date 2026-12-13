"""Project-initialization boundary behavior."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService

STEP1_CLAUDE = {"provider": "claude_code", "assistant_orchestrator": "split"}


@pytest.fixture(autouse=True)
def _isolate_initialization_from_host_capability_probes(monkeypatch) -> None:
    """These tests cover initialization boundaries, not host capability screening."""
    monkeypatch.setattr(
        BackendService,
        "_disable_absent_capabilities",
        lambda _self: [],
    )


@pytest.mark.parametrize("existing_dir", [".sophia", ".trellis"])
def test_init_preserves_predecessor_state_directories(
    project_root, existing_dir: str
) -> None:
    existing = project_root / existing_dir
    existing.mkdir()
    marker = existing / "keep.txt"
    marker.write_text("preserve", encoding="utf-8")

    client = TestClient(create_app(project_root=project_root))
    response = client.post("/project/initialize", json=STEP1_CLAUDE)

    assert response.status_code == 200
    assert response.json().get("initialized") is True
    assert marker.read_text(encoding="utf-8") == "preserve"
    assert (project_root / ".openphysics").is_dir()


def test_init_refuses_out_of_scope_project_root(project_root) -> None:
    """A request-supplied project_root outside the ambient root is a 400;
    the daemon never scaffolds or initializes an arbitrary writable path."""
    outside = project_root.parent / "elsewhere"
    client = TestClient(create_app(project_root=project_root))
    response = client.post(
        "/project/initialize",
        json={**STEP1_CLAUDE, "project_root": str(outside)},
    )

    assert response.status_code == 400
    assert "outside" in response.json()["detail"]
    assert not (outside / ".openphysics").exists()


def test_init_succeeds(project_root) -> None:
    client = TestClient(create_app(project_root=project_root))
    response = client.post("/project/initialize", json=STEP1_CLAUDE)

    assert response.status_code == 200
    assert response.json().get("initialized") is True
    assert (project_root / ".openphysics").exists()


def test_init_seeds_user_rules_marker_in_root_claude_md(project_root) -> None:
    """A claude_code init seeds the durable USER RULES region into the
    project-root CLAUDE.md the setup action creates."""
    from openphysics.providers.root_guidance import USER_RULES_MARKER

    client = TestClient(create_app(project_root=project_root))
    assert client.post("/project/initialize", json=STEP1_CLAUDE).status_code == 200

    root_claude = (project_root / "CLAUDE.md").read_text(encoding="utf-8")
    assert USER_RULES_MARKER in root_claude
    assert "openphysics: managed import" in root_claude
