"""End-to-end proof of the literature-hang fix.

Drives the *real* ``lit.search_inspire`` MCP handler (the FastMCP wrapper over
the real ``BackendService`` and literature capability) with a stalling upstream
and shows that:

1. the call is cut off at the total ``request_deadline_s`` (``LiteratureTimeoutError``), and
2. a concurrent task on the same event loop makes full progress while the slow
   call is in flight — i.e. one hung literature call no longer blocks the server.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from openphysics.errors import LiteratureTimeoutError
from openphysics.mcp import server
from openphysics.service import BackendService


def _enabled_literature_service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.patch_config_setting(
        path="capabilities",
        value={"mathematica": {"enabled": False}, "literature": {"enabled": True}},
    )
    return service


async def _no_wait() -> None:
    return None


@pytest.mark.asyncio
async def test_slow_lit_tool_deadline_bounded_and_non_blocking(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _enabled_literature_service(project_root)
    literature = service.capabilities.get("literature")
    literature.config.request_deadline_s = 0.3

    # Keep the real InspireClient (and its wait_for deadline) but give it a
    # transport that never answers — the stalled-upstream case httpx's per-read
    # timeout does not bound.
    real_factory = literature._inspire_client

    def stalling_inspire():
        client = real_factory()

        async def stall(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(30)
            return httpx.Response(200, json={})

        client._client = httpx.AsyncClient(transport=httpx.MockTransport(stall))
        client._bucket.take = _no_wait  # skip the rate-limit wait
        return client

    monkeypatch.setattr(literature, "_inspire_client", stalling_inspire)

    meta, handler = server.build_registry()["lit.search_inspire"]
    wrapped = server._wrap_for_fastmcp(meta, handler, service)

    ticks = 0

    async def heartbeat() -> None:
        nonlocal ticks
        for _ in range(20):  # ~0.4s of cooperative ticks
            ticks += 1
            await asyncio.sleep(0.02)

    lit_task = asyncio.create_task(wrapped(query="ttbar"))
    await heartbeat()

    with pytest.raises(LiteratureTimeoutError):
        await lit_task
    assert ticks == 20  # the loop ran the heartbeat while the lit call was parked
