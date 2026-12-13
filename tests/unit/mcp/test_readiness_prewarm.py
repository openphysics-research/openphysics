"""The MCP server process warms its readiness cache as it comes up.

``comm.get_brief`` and ``workflow.get_status`` serve a cached readiness
envelope, and the first agent-facing read of a fresh process finds that cache
cold and computes inline — the capability probes land on the agent's first tool
call. The server starts the same computation as it binds, which is dead time on
the agent's side, so the envelope is usually already there.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.mcp import server


class _Backend:
    def __init__(self, explodes: bool = False) -> None:
        self.prewarms = 0
        self._explodes = explodes

    def prewarm_readiness(self) -> None:
        self.prewarms += 1
        if self._explodes:
            raise RuntimeError("no store here")


def test_prewarm_reaches_the_service(tmp_path: Path) -> None:
    backend = _Backend()
    server._prewarm_readiness(backend)
    assert backend.prewarms == 1


def test_a_service_that_cannot_prewarm_never_stops_the_server() -> None:
    backend = _Backend(explodes=True)
    server._prewarm_readiness(backend)
    assert backend.prewarms == 1


def test_the_server_process_prewarms_before_it_serves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ordering is the whole point: the prewarm is kicked before ``run()`` takes
    the process over, and it does not stand between the two."""
    order: list[str] = []

    class _Backend:
        def prewarm_readiness(self) -> None:
            order.append("prewarm")

    class _Server:
        def run(self) -> None:
            order.append("run")

    backend = _Backend()
    monkeypatch.setattr(server, "BackendService", lambda *a, **k: backend)
    monkeypatch.setattr(server, "create_mcp_server", lambda service=None: _Server())
    monkeypatch.setattr(server, "_post_startup_handshake", lambda backend: None)
    monkeypatch.setattr(server, "_start_parent_watchdog", lambda parent_pid, backend: None)

    assert server.main(["--project-root", str(tmp_path)]) == 0
    assert order == ["prewarm", "run"]
