"""The MCP side of the poke: tell the daemon a write landed, without paying for it.

``post_to_daemon`` spends a ``/health`` identity round-trip plus the POST, each
under its own timeout, so the send is handed to a worker thread — inline, an
unreachable daemon would cost the agent more latency than the poke removes. The
single-slot queue is the coalescer: a burst of tool calls collapses into one
in-flight poke plus at most one trailing repeat.
"""

from __future__ import annotations

import asyncio
import inspect
import threading
import time

import pytest

from openphysics.hooks import _post as hooks_post
from openphysics.mcp import server
from openphysics.mcp._signatures import tool_signature
from openphysics.mcp.registry import ToolMetadata


class _Paths:
    root = "/tmp/openphysics-poke-test"


class _Backend:
    paths = _Paths()

    def initialized(self) -> bool:
        return True

    def log_tool_call(self, *args: object, **kwargs: object) -> None:
        return None


class _Recorder:
    """Stand-in for ``post_to_daemon`` that records every send."""

    def __init__(self, delay: float = 0.0) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.first = threading.Event()
        self._delay = delay

    def __call__(self, path: str, payload: dict, *, cwd_hint: str | None) -> None:
        if self._delay:
            time.sleep(self._delay)
        self.calls.append((path, payload))
        self.first.set()


@pytest.fixture
def recorder(monkeypatch):
    """Install a recording sender and give each test a fresh worker + queue."""

    rec = _Recorder()
    monkeypatch.setattr(hooks_post, "post_to_daemon", rec)
    monkeypatch.setattr(server, "_POKE_QUEUE", None)
    return rec


def test_poke_posts_a_contentless_body_to_the_poke_route(recorder) -> None:
    server._poke_daemon(_Backend())
    assert recorder.first.wait(timeout=2.0)
    path, payload = recorder.calls[0]
    assert path == "/mcp/poke"
    assert payload == {}


def test_poke_returns_without_waiting_on_the_send(monkeypatch) -> None:
    """The property the whole design rests on: a tool reply never blocks on the
    daemon being reachable."""
    slow = _Recorder(delay=0.5)
    monkeypatch.setattr(hooks_post, "post_to_daemon", slow)
    monkeypatch.setattr(server, "_POKE_QUEUE", None)

    started = time.monotonic()
    server._poke_daemon(_Backend())
    assert time.monotonic() - started < 0.1


def test_a_burst_coalesces_into_far_fewer_sends(monkeypatch) -> None:
    """The single slot bounds in-flight work: 200 tool calls must not mean 200
    round-trips."""
    slow = _Recorder(delay=0.02)
    monkeypatch.setattr(hooks_post, "post_to_daemon", slow)
    monkeypatch.setattr(server, "_POKE_QUEUE", None)

    for _ in range(200):
        server._poke_daemon(_Backend())
    assert slow.first.wait(timeout=2.0)
    time.sleep(0.2)

    assert len(slow.calls) < 40, len(slow.calls)


def test_a_send_failure_never_reaches_the_caller(monkeypatch) -> None:
    """Best-effort end to end: the worker keeps running after a failed post."""
    calls: list[str] = []
    done = threading.Event()

    def exploding(path: str, payload: dict, *, cwd_hint: str | None) -> None:
        calls.append(path)
        done.set()
        raise RuntimeError("daemon unreachable")

    monkeypatch.setattr(hooks_post, "post_to_daemon", exploding)
    monkeypatch.setattr(server, "_POKE_QUEUE", None)

    server._poke_daemon(_Backend())  # must not raise
    assert done.wait(timeout=2.0)
    assert calls == ["/mcp/poke"]


def test_a_backend_without_paths_is_swallowed(recorder) -> None:
    """Stub backends (and a pre-init service) must not turn a poke into a crash."""

    class _Bare:
        pass

    server._poke_daemon(_Bare())  # must not raise


def _wrapped(handler, *, backend):
    metadata = ToolMetadata(
        tool_id="graph.poke_probe",
        namespace="graph",
        classification="graph_walking",
        signature=tool_signature(),
        description="probe",
        handler_module=__name__,
    )
    return server._wrap_for_fastmcp(metadata, handler, backend)


def test_successful_tool_call_pokes(recorder) -> None:
    asyncio.run(_wrapped(lambda backend: "ok", backend=_Backend())())
    assert recorder.first.wait(timeout=2.0)
    assert [path for path, _ in recorder.calls] == ["/mcp/poke"]


def test_failed_tool_call_does_not_poke(recorder) -> None:
    def boom(backend):
        raise RuntimeError("handler failed")

    with pytest.raises(RuntimeError):
        asyncio.run(_wrapped(boom, backend=_Backend())())

    assert not recorder.first.wait(timeout=0.3)
    assert recorder.calls == []
