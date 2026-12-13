"""The three boolean settings routes take a boolean (`daemon-api-contract.md`
§ Settings And Guidance): `POST /settings/flag-repair-mode`,
`POST /settings/agent-flag-clearing` and `POST /settings/labels-locked` each
ask the settings validator the patch route asks for the same setting, before
anything is written, and a body with no `enabled` is a value that is no
boolean.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService

_ROUTES = {
    "/settings/flag-repair-mode": "flag_repair_mode",
    "/settings/agent-flag-clearing": "auto_flag_clearing",
    "/settings/labels-locked": "labels_locked",
}


@pytest.fixture()
def client(project_root: Path) -> tuple[BackendService, TestClient]:
    backend = BackendService(project_root)
    backend.initialize_project()
    return backend, TestClient(create_app(service=backend))


def _written_state(backend: BackendService) -> tuple[Any, ...]:
    revisions = backend.store.get_revision_snapshot()
    return backend.paths.config_path.read_bytes(), revisions.get("settings")


@pytest.mark.parametrize("route", list(_ROUTES))
@pytest.mark.parametrize("body", [{"enabled": "false"}, {"enabled": 0}, {"enabled": None}, {}])
def test_a_value_that_is_no_boolean_is_refused_and_nothing_is_written(
    client: tuple[BackendService, TestClient], route: str, body: dict[str, Any]
) -> None:
    backend, http = client
    before = _written_state(backend)

    response = http.post(route, json=body)

    assert (response.status_code, response.json()["detail"]) == (
        400,
        f"workflow.{_ROUTES[route]} expects a boolean.",
    )
    assert _written_state(backend) == before


@pytest.mark.parametrize("route", list(_ROUTES))
@pytest.mark.parametrize("enabled", [True, False])
def test_a_boolean_is_stored(
    client: tuple[BackendService, TestClient], route: str, enabled: bool
) -> None:
    backend, http = client

    response = http.post(route, json={"enabled": enabled})

    assert response.status_code == 200, response.text
    assert backend.store.load_config()["workflow"][_ROUTES[route]] is enabled
