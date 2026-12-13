"""Per-daemon bearer-token enforcement.

When ``create_app`` is given an auth token, every route requires
``Authorization: Bearer <token>`` except ``/health``. The daemon process
entrypoint always supplies a token; embedded/test callers that pass no token
stay open (this keeps the existing suite untouched)."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.daemon_runtime import DaemonRuntime
from openphysics.service import BackendService

_TOKEN = "test-bearer-token-value"
_AUTH = {"Authorization": f"Bearer {_TOKEN}"}
_WRONG = {"Authorization": "Bearer nope"}


def _client(project_root: Path, *, token: str | None) -> tuple[BackendService, TestClient]:
    service = BackendService(project_root)
    service.initialize_project()
    return service, TestClient(create_app(service=service, auth_token=token))


def _sse_status(app, headers: dict[str, str]) -> int:
    """Open ``GET /events`` and return the response status.

    Raw ASGI probe: read only the ``http.response.start`` message, then cancel.
    The SSE body is an infinite stream, so a client that drains (or closes) the
    body through ``TestClient`` never returns — the status line is all this
    assertion needs."""

    async def _probe() -> int:
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/events",
            "raw_path": b"/events",
            "query_string": b"",
            "headers": [
                (k.lower().encode("ascii"), v.encode("ascii"))
                for k, v in headers.items()
            ],
            "client": ("127.0.0.1", 1234),
            "server": ("127.0.0.1", 80),
            "scheme": "http",
            "http_version": "1.1",
        }
        status: asyncio.Future[int] = asyncio.get_running_loop().create_future()

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            if message["type"] == "http.response.start" and not status.done():
                status.set_result(message["status"])

        task = asyncio.ensure_future(app(scope, receive, send))
        try:
            return await asyncio.wait_for(status, timeout=30.0)
        finally:
            task.cancel()
            try:
                await task
            except BaseException:
                pass

    return asyncio.run(_probe())


def test_health_is_open_regardless_of_token(project_root: Path) -> None:
    _service, client = _client(project_root, token=_TOKEN)
    assert client.get("/health").status_code == 200
    assert client.get("/health", headers=_WRONG).status_code == 200


def test_get_route_requires_token(project_root: Path) -> None:
    _service, client = _client(project_root, token=_TOKEN)
    assert client.get("/nodes").status_code == 401
    assert client.get("/nodes", headers=_WRONG).status_code == 401
    assert client.get("/nodes", headers=_AUTH).status_code == 200


def test_post_route_requires_token(project_root: Path) -> None:
    _service, client = _client(project_root, token=_TOKEN)
    assert client.post("/node/create", json={}).status_code == 401
    # With the token the request reaches route handling (not a 401).
    assert client.post("/node/create", json={}, headers=_AUTH).status_code != 401


def test_sse_events_requires_token(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    app = create_app(service=service, auth_token=_TOKEN)
    assert _sse_status(app, {}) == 401
    assert _sse_status(app, _AUTH) == 200


def test_no_token_means_open(project_root: Path) -> None:
    """Passing no token leaves every route open — the embedded/test contract."""
    _service, client = _client(project_root, token=None)
    assert client.get("/nodes").status_code == 200
    assert client.get("/health").status_code == 200


def test_empty_token_is_rejected_at_construction(project_root: Path) -> None:
    """compare_digest(b"", b"") is True: an empty token would activate
    enforcement that accepts every request, so create_app refuses it."""
    service = BackendService(project_root)
    service.initialize_project()
    with pytest.raises(ValueError, match="non-empty"):
        create_app(service=service, auth_token="")


def test_bearer_scheme_is_case_insensitive(project_root: Path) -> None:
    """RFC 7235 makes the auth scheme case-insensitive; the token is not."""
    _service, client = _client(project_root, token=_TOKEN)
    lower = {"Authorization": f"bearer {_TOKEN}"}
    assert client.get("/nodes", headers=lower).status_code == 200
    wrong_case_token = {"Authorization": f"Bearer {_TOKEN.upper()}"}
    assert client.get("/nodes", headers=wrong_case_token).status_code == 401


def test_admin_shutdown_requires_token(project_root: Path) -> None:
    """The one destructive route is covered like every other."""
    _service, client = _client(project_root, token=_TOKEN)
    assert client.post("/admin/shutdown").status_code == 401


def test_unauthenticated_request_does_not_reset_idle_clock(project_root: Path) -> None:
    """The bearer middleware front-runs request marking: an unauthenticated
    caller is rejected before it can keep an idle daemon alive."""
    service = BackendService(project_root)
    service.initialize_project()
    runtime = DaemonRuntime(
        project_root,
        host="127.0.0.1",
        port=42,
        idle_timeout_seconds=0.2,
        lock_check_interval_seconds=1.0,
    )
    client = TestClient(create_app(service=service, runtime=runtime, auth_token=_TOKEN))
    time.sleep(0.25)
    assert runtime.should_stop_for_idle() is True
    assert client.get("/nodes", headers=_WRONG).status_code == 401
    assert runtime.should_stop_for_idle() is True  # 401 never marked the request
    assert client.get("/nodes", headers=_AUTH).status_code == 200
    assert runtime.should_stop_for_idle() is False  # authenticated call did
