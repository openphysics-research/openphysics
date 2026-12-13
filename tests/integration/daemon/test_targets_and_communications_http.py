"""Verify ``GET /targets`` and ``GET /communications`` — the HTTP
shadow surfaces the dashboard and critic-loop panels consume.

Both routes are thin pass-throughs (``list_targets`` / ``search_communications``)
but the dashboard and critic-loop panels depend on the HTTP shape, not
the in-process method. These tests round-trip through ``TestClient``
so a future refactor that drops a kwarg or coerces a parameter wrong
fails here rather than at the panel side.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService


def _initialized_client(project_root):
    backend = BackendService(project_root)
    backend.initialize_project()
    return TestClient(create_app(service=backend)), backend


def test_list_targets_returns_seeded_rows(project_root) -> None:
    client, backend = _initialized_client(project_root)
    backend.store.target_create(label="alpha", type="essential")
    backend.store.target_create(label="beta", type="stretch")
    response = client.get("/targets")
    assert response.status_code == 200, response.text
    rows = response.json()
    assert isinstance(rows, list)
    labels = {row["label"] for row in rows}
    assert labels == {"alpha", "beta"}


def test_list_targets_filters_by_active(project_root) -> None:
    client, backend = _initialized_client(project_root)
    a = backend.store.target_create(label="alpha", type="essential")
    backend.store.target_create(label="beta", type="essential")
    backend.store.set_target_active(a["id"], active=True)
    response = client.get("/targets?active=true")
    assert response.status_code == 200, response.text
    rows = response.json()
    assert {row["label"] for row in rows} == {"alpha"}


def test_list_targets_filters_by_state(project_root) -> None:
    client, backend = _initialized_client(project_root)
    backend.store.target_create(
        label="alpha", type="essential", deliverables=["a result"], state="ready"
    )
    backend.store.target_propose(label="beta", type="essential")  # writes state=draft
    response = client.get("/targets?state=draft")
    assert response.status_code == 200, response.text
    rows = response.json()
    assert {row["label"] for row in rows} == {"beta"}


def test_search_communications_returns_seeded_briefs(project_root) -> None:
    client, backend = _initialized_client(project_root)
    backend.store.upsert_communication(
        kind="brief", role_set="calculator", round=1, payload={"objective": "alpha"}
    )
    backend.store.upsert_communication(
        kind="brief", role_set="curator", round=2, payload={"objective": "beta"}
    )
    response = client.get("/communications?kind=brief")
    assert response.status_code == 200, response.text
    rows = response.json()
    assert isinstance(rows, list)
    assert len(rows) >= 2
    for row in rows:
        assert row["kind"] == "brief"


def test_search_communications_filters_by_target_id(project_root) -> None:
    client, backend = _initialized_client(project_root)
    target = backend.store.target_create(label="alpha", type="essential")
    backend.store.upsert_communication(
        kind="brief",
        role_set="calculator",
        target_id=target["id"],
        round=1,
        payload={"success_criteria": ["x"], "failure_modes": ["DO NOT cut corners"]},
    )
    backend.store.upsert_communication(
        kind="brief",
        role_set="calculator",
        target_id=None,
        round=None,
        payload={"success_criteria": ["x"], "failure_modes": ["DO NOT cut corners"]},
    )
    response = client.get(f"/communications?target_id={target['id']}")
    assert response.status_code == 200, response.text
    rows = response.json()
    assert all(row["target_id"] == target["id"] for row in rows)
    assert len(rows) == 1


def test_search_communications_respects_limit(project_root) -> None:
    client, backend = _initialized_client(project_root)
    for index in range(5):
        backend.store.upsert_communication(
            kind="brief", role_set="calculator", round=index, payload={"objective": f"obj {index}"}
        )
    response = client.get("/communications?limit=2")
    assert response.status_code == 200, response.text
    rows = response.json()
    assert len(rows) == 2
