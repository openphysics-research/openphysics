"""``POST /mcp/poke`` — the MCP server's advisory "look now" hint.

The route carries no payload and mutates nothing: it wakes the daemon's polling
loops so a just-committed write reaches the UI without waiting out the timed
cadence. Authenticated like every other non-``/health`` route.
"""

from __future__ import annotations

import asyncio
import inspect

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.daemon_runtime import DaemonRuntime


def _runtime(tmp_path) -> DaemonRuntime:
    return DaemonRuntime(
        tmp_path,
        host="127.0.0.1",
        port=0,
        idle_timeout_seconds=0.0,
        lock_check_interval_seconds=2.0,
    )


def _poke_route(app):
    for route in app.routes:
        if getattr(route, "path", None) == "/mcp/poke":
            return route
    raise AssertionError("Route POST /mcp/poke not found")


def test_poke_route_is_registered_for_post(project_root) -> None:
    route = _poke_route(create_app(project_root=project_root))
    assert "POST" in route.methods


def test_poke_handler_is_async(project_root) -> None:
    """Load-bearing, and silent if broken.

    A sync handler runs in a worker thread, where ``Event.set`` does not wake a
    parked event loop: the wake would not land until the next timed tick and the
    feature would degrade to the timed cadence with nothing to show for it.
    """
    route = _poke_route(create_app(project_root=project_root))
    assert inspect.iscoroutinefunction(route.endpoint)


def test_poke_takes_no_payload_and_returns_ok(project_root) -> None:
    client = TestClient(create_app(project_root=project_root))
    response = client.post("/mcp/poke")
    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_poke_wakes_registered_waiters(project_root, tmp_path) -> None:
    """The route's whole effect: every loop waiting on the runtime wakes."""
    runtime = _runtime(tmp_path)
    app = create_app(project_root=project_root, runtime=runtime)
    route = _poke_route(app)

    async def drive() -> list[bool]:
        waiters = [runtime.register_waiter() for _ in range(3)]
        await route.endpoint()
        return [waiter.is_set() for waiter in waiters]

    assert asyncio.run(drive()) == [True, True, True]


def test_poke_without_a_runtime_is_a_no_op(project_root) -> None:
    """``create_app`` callers that supplied no runtime have nothing to wake."""
    app = create_app(project_root=project_root)
    route = _poke_route(app)
    assert asyncio.run(route.endpoint()) == {"ok": True}


def test_poke_requires_the_bearer_token(project_root) -> None:
    client = TestClient(create_app(project_root=project_root, auth_token="secret"))
    assert client.post("/mcp/poke").status_code == 401
    assert (
        client.post("/mcp/poke", headers={"authorization": "Bearer secret"}).status_code
        == 200
    )
