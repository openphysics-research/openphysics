"""Verify the daemon registers the surfaces the extension boots against.

The extension's ``backendClient.streamEvents()`` opens ``GET /events``
and relies on the daemon emitting the ``hello`` event as the first
frame so it can prime its "last revision seen" cache before subscribing
to per-event refresh handlers.

End-to-end SSE-frame consumption is left to ad-hoc smoke runs (the
daemon's ``_stream()`` generator is infinite and ``TestClient`` does
not cleanly simulate disconnects). Per the pattern in
``tests/integration/wizard/test_bootstrap_live_writes.py``, we
assert the source-level wiring instead:

- ``GET /events`` is registered.
- ``/health`` responds 200 on a fresh app — the extension's connect
  probe before subscribing to ``/events``.
- The SSE generator source contains a ``hello`` emit and the
  ``initialized`` payload key the extension reads.
"""

from __future__ import annotations

import inspect

from fastapi.testclient import TestClient

from openphysics import daemon as daemon_module
from openphysics.daemon import create_app


def test_events_route_is_registered(project_root) -> None:
    app = create_app(project_root=project_root)
    routes = {
        (method, route.path)
        for route in app.routes
        for method in (getattr(route, "methods", set()) or set())
    }
    assert ("GET", "/events") in routes
    assert ("GET", "/health") in routes


def test_health_responds_for_extension_connect_probe(project_root) -> None:
    client = TestClient(create_app(project_root=project_root))
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert "ok" in body
    assert "initialized" in body


def test_sse_generator_emits_hello_with_initialized_payload() -> None:
    source = inspect.getsource(daemon_module.create_app)
    assert '"hello"' in source, "GET /events does not emit a 'hello' frame"
    assert '_sse("hello", {"initialized"' in source, (
        "'hello' payload does not include the 'initialized' key the "
        "extension reads to prime its boot state"
    )
