"""The MCP server process resolves the installed harness version on a
background thread started before it listens, and the thread swallows a
failure."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from openphysics.mcp import server


def test_the_resolution_thread_starts_before_the_server_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    resolved = threading.Event()

    def resolve(root):
        order.append(f"resolve:{root}")
        resolved.set()
        return 2

    backend = SimpleNamespace(
        provider=SimpleNamespace(resolve_harness_version=resolve),
        paths=SimpleNamespace(root=tmp_path),
        prewarm_readiness=lambda: order.append("prewarm"),
    )

    class _Server:
        def run(self) -> None:
            assert resolved.wait(5), "the resolution thread never ran"
            order.append("run")

    started: list[str] = []
    real_start = threading.Thread.start

    def recording_start(self):
        started.append(self.name)
        return real_start(self)

    monkeypatch.setattr(threading.Thread, "start", recording_start)
    monkeypatch.setattr(server, "BackendService", lambda *a, **k: backend)
    monkeypatch.setattr(server, "create_mcp_server", lambda service=None: _Server())
    monkeypatch.setattr(server, "_post_startup_handshake", lambda backend: None)
    monkeypatch.setattr(server, "_start_parent_watchdog", lambda parent_pid, backend: None)

    assert server.main(["--project-root", str(tmp_path)]) == 0
    assert "openphysics-harness-version" in started
    assert order[-1] == "run"
    assert f"resolve:{tmp_path}" in order


def test_the_thread_swallows_a_raising_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uncaught: list[BaseException] = []
    monkeypatch.setattr(threading, "excepthook", lambda args: uncaught.append(args.exc_value))
    done = threading.Event()

    class _Backend:
        paths = SimpleNamespace(root=tmp_path)

        @property
        def provider(self):
            done.set()
            raise RuntimeError("the provider exploded")

    server._resolve_harness_version(_Backend())
    assert done.wait(5)
    for thread in threading.enumerate():
        if thread.name == "openphysics-harness-version":
            thread.join(5)
    assert uncaught == []
