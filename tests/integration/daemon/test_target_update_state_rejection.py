"""``POST /target/{id}/update`` rejects lifecycle ``state`` writes.

Lifecycle transitions go through the per-transition modules in
``openphysics.workflow.transitions``. The content-patch surface
must refuse ``state`` so misrouted callers cannot bypass the state
machine and write generic ``"update"`` rows to ``change_log``.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService


def _ready_target(project_root: Path) -> tuple[BackendService, TestClient, str]:
    service = BackendService(project_root)
    service.initialize_project()
    target = service.store.target_create(label="X", state="ready", actor="human")
    return service, TestClient(create_app(service=service)), target["id"]


def test_post_target_update_rejects_state_field(project_root: Path) -> None:
    service, client, target_id = _ready_target(project_root)
    response = client.post(
        f"/target/{target_id}/update",
        json={"state": "inflight"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert any("state" in err["message"] for err in body["errors"])
    assert service.store.target_get(target_id)["state"] == "ready"


def test_post_target_update_accepts_content_patch(project_root: Path) -> None:
    _, client, target_id = _ready_target(project_root)
    response = client.post(
        f"/target/{target_id}/update",
        json={"label": "Renamed"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["target"]["label"] == "Renamed"


def test_post_target_update_drops_active_field(project_root: Path) -> None:
    """``active`` is dashboard-only; the REST surface silently drops it."""
    service, client, target_id = _ready_target(project_root)
    response = client.post(
        f"/target/{target_id}/update",
        json={"active": True, "label": "Also renamed"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    # `active` was filtered out; the label change still landed.
    assert service.store.target_get(target_id)["active"] is False
    assert body["target"]["label"] == "Also renamed"
