"""Verify ``POST /target/{id}/active`` — the dashboard's user-only path
for flipping the ``active`` flag.

Per ``data-model.md``, ``active`` is "user-selected dashboard flag; no
agent tool flips it" — the agent-facing ``POST /target/{id}/update``
endpoint strips ``active`` from any payload. The dashboard therefore
needs a dedicated route that does write it. This test confirms:

- The route flips ``active`` and the change reads back via ``GET /targets``.
- The write bumps ``targets_revision`` so the SSE generator emits
  ``targets_changed``.
- The route rejects malformed payloads (missing field, wrong type).
- A no-op flip (writing the same value) is idempotent and does not
  bump the revision.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService, targets_revision


def _initialized_client(project_root):
    backend = BackendService(project_root)
    backend.initialize_project()
    return TestClient(create_app(service=backend)), backend


def _seed_target(backend) -> str:
    row = backend.store.target_create(label="alpha", type="essential")
    return row["id"]


def test_set_active_flips_flag_and_bumps_targets_revision(project_root) -> None:
    client, backend = _initialized_client(project_root)
    target_id = _seed_target(backend)
    # POST /target/create writes state=ready, active=false (per the store default).
    assert backend.store.target_get(target_id)["active"] is False
    before = targets_revision(backend)
    response = client.post(
        f"/target/{target_id}/active", json={"active": True}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["target"]["active"] is True
    assert backend.store.target_get(target_id)["active"] is True
    assert targets_revision(backend) > before


def test_set_active_to_same_value_is_noop(project_root) -> None:
    client, backend = _initialized_client(project_root)
    target_id = _seed_target(backend)
    before = targets_revision(backend)
    response = client.post(
        f"/target/{target_id}/active", json={"active": False}
    )
    assert response.status_code == 200, response.text
    # Same value as the existing row — no write, no revision bump.
    assert targets_revision(backend) == before


def test_set_active_rejects_missing_field(project_root) -> None:
    client, backend = _initialized_client(project_root)
    target_id = _seed_target(backend)
    response = client.post(f"/target/{target_id}/active", json={})
    assert response.status_code == 400


def test_set_active_rejects_non_boolean(project_root) -> None:
    client, backend = _initialized_client(project_root)
    target_id = _seed_target(backend)
    response = client.post(
        f"/target/{target_id}/active", json={"active": "yes"}
    )
    assert response.status_code == 400


def test_set_active_unknown_target_returns_error_envelope(project_root) -> None:
    """Per daemon convention (mirroring ``target_update``), backend
    ``NotFoundError`` lands as ``{ok:false, errors:[...]}`` with 200 —
    the route surfaces the error inline rather than as a transport-level
    status, so the dashboard can render it next to the offending row."""
    client, _ = _initialized_client(project_root)
    response = client.post(
        "/target/no-such-target/active", json={"active": True}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False
    assert body["errors"]
    assert "not found" in str(body["errors"]).lower()
