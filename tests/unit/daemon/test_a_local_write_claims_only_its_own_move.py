"""The engine acknowledges a move of the `settings` revision as its own only
where the call itself made it (`daemon.py`, the write boundary).

The call's own moves are counted on its thread. A local write that changes
nothing moves nothing, so a move another process makes while it runs is that
process's, and the engine invalidates what it derived from the settings.
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService
from openphysics.store import OpenPhysicsStore


@pytest.fixture()
def client(project_root: Path) -> tuple[BackendService, TestClient, list[str]]:
    backend = BackendService(project_root)
    backend.initialize_project()
    invalidations: list[str] = []
    original = backend.invalidate_external_settings_revision

    def recorded() -> None:
        invalidations.append("external")
        original()

    backend.invalidate_external_settings_revision = recorded  # type: ignore[method-assign]
    http = TestClient(create_app(service=backend))
    # The first write gives the engine's observer its baseline.
    assert http.post("/settings/flag-repair-mode", json={"enabled": True}).status_code == 200
    invalidations.clear()
    return backend, http, invalidations


def _another_process_moves_settings(backend: BackendService) -> None:
    """A move of the revision made on another thread through a store of its
    own, as another process's write lands."""
    other = threading.Thread(
        target=lambda: OpenPhysicsStore(backend.paths).bump_settings_revision(actor="agent")
    )
    other.start()
    other.join()


def test_a_move_inside_a_local_write_that_moves_nothing_is_not_claimed(
    client: tuple[BackendService, TestClient, list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend, http, invalidations = client
    original = backend.update_flag_repair_mode

    def with_a_move_meanwhile(enabled: bool) -> dict:
        result = original(enabled)
        _another_process_moves_settings(backend)
        return result

    monkeypatch.setattr(backend, "update_flag_repair_mode", with_a_move_meanwhile)
    before = backend.store.get_revision("settings")

    # The value it already holds: the write moves nothing of its own.
    response = http.post("/settings/flag-repair-mode", json={"enabled": True})

    assert response.status_code == 200, response.text
    assert backend.store.get_revision("settings") == before + 1
    assert invalidations == ["external"]


def test_a_local_write_that_moves_the_revision_once_is_claimed(
    client: tuple[BackendService, TestClient, list[str]],
) -> None:
    """A guard: the engine's own one move is acknowledged, as before."""
    backend, http, invalidations = client
    before = backend.store.get_revision("settings")

    response = http.post("/settings/flag-repair-mode", json={"enabled": False})

    assert response.status_code == 200, response.text
    assert backend.store.get_revision("settings") == before + 1
    assert invalidations == []


def test_a_local_write_that_moves_nothing_is_claimed_and_invalidates_nothing(
    client: tuple[BackendService, TestClient, list[str]],
) -> None:
    backend, http, invalidations = client
    before = backend.store.get_revision("settings")

    response = http.post("/settings/flag-repair-mode", json={"enabled": True})

    assert response.status_code == 200, response.text
    assert backend.store.get_revision("settings") == before
    assert invalidations == []


def test_a_call_that_moves_settings_twice_is_not_claimed_and_the_search_is_rebuilt(
    client: tuple[BackendService, TestClient, list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An install's finishing write of `search_weights` moves `settings` twice
    (the configuration write and the install's own bump) and rebuilds no
    component itself: the engine leaves it to the conservative invalidation."""
    from openphysics.sharing.families.operational_preferences import apply_settings

    backend, http, invalidations = client
    assert backend.search.weights == {}

    def finishing_write(enabled: bool) -> dict:
        apply_settings(backend.store, {"search_weights": {"title": 3.0}}, set_roster=lambda _r: None)
        return {}

    monkeypatch.setattr(backend, "update_flag_repair_mode", finishing_write)
    before = backend.store.get_revision("settings")

    response = http.post("/settings/flag-repair-mode", json={"enabled": True})

    assert response.status_code == 200, response.text
    assert backend.store.get_revision("settings") == before + 2
    assert invalidations == ["external"]
    assert backend.search.weights == {"title": 3.0}
