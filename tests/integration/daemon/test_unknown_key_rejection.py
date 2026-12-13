"""Unknown request-body keys yield a field-naming 400, not an opaque 500.

Routes that forward their JSON body into a backend method (``_splat``)
validate payload keys against the resolved method's signature, so a client
typo is rejected with the accepted key set before any dispatch. Methods that
take ``**kwargs`` (target patches, workflow/workflow-feature settings) validate
their own key sets and keep their family's error shape.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService


def _initialized_client(project_root):
    backend = BackendService(project_root)
    backend.initialize_project()
    return TestClient(create_app(service=backend)), backend


def test_graph_write_unknown_key_is_400_naming_the_field(project_root) -> None:
    client, _ = _initialized_client(project_root)
    response = client.post(
        "/node/A_NODE/flag", json={"reason": "x", "bogus_field": 1}
    )
    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert "bogus_field" in detail
    assert "reason" in detail  # the accepted key set is named


def test_settings_write_unknown_key_is_400(project_root) -> None:
    client, _ = _initialized_client(project_root)
    response = client.post(
        "/settings/flag-repair-mode", json={"enabled": True, "bogus": 1}
    )
    assert response.status_code == 400, response.text
    assert "bogus" in response.json()["detail"]


def test_valid_keys_still_route(project_root) -> None:
    client, backend = _initialized_client(project_root)
    response = client.post("/settings/flag-repair-mode", json={"enabled": True})
    assert response.status_code == 200, response.text
    assert backend.store.load_config()["workflow"]["flag_repair_mode"] is True


def test_route_supplied_kwargs_are_not_client_suppliable(project_root) -> None:
    # ``label`` comes from the path; a payload that also carries it is a
    # client error, not a silent override.
    client, _ = _initialized_client(project_root)
    response = client.post("/node/A_NODE/flag", json={"label": "B_NODE"})
    assert response.status_code == 400, response.text
    assert "label" in response.json()["detail"]


def test_target_create_unknown_key_is_envelope_error_not_500(project_root) -> None:
    # target_create resolves to the store's concrete keyword-only signature
    # (no **kwargs service shim), so _splat validates and the target-write
    # family's envelope carries the named field instead of a TypeError 500.
    client, _ = _initialized_client(project_root)
    response = client.post(
        "/target/create",
        json={"label": "T", "deliverables": ["d"], "bogus_field": 1},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False
    assert any("bogus_field" in err["message"] for err in body["errors"])


def test_target_propose_unknown_key_is_envelope_error_not_500(project_root) -> None:
    client, _ = _initialized_client(project_root)
    response = client.post(
        "/target/propose",
        json={"label": "T", "bogus_field": 1},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False
    assert any("bogus_field" in err["message"] for err in body["errors"])


def test_target_update_unknown_field_keeps_envelope_shape(project_root) -> None:
    # target_update validates its own field set (**changes); the target-write
    # family returns domain failures as {ok: false, errors: [...]} (HTTP 200).
    client, _ = _initialized_client(project_root)
    created = client.post("/target/create", json={"label": "T", "deliverables": ["d"]})
    assert created.status_code == 200, created.text
    target_id = created.json()["target"]["id"]
    response = client.post(f"/target/{target_id}/update", json={"bogus": 1})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False
    assert any("bogus" in err["message"] for err in body["errors"])
