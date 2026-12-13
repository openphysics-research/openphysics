"""Warm CAS kernels are started by the process that serves evaluations.

``capabilities.<cas>.kernel_pool.always_on`` asks for kernels standing before
the first call. They can only be started here: a pooled kernel is claimed from
the event loop it was spawned on, and the MCP server owns both that loop and
every ``cap.*.evaluate``. The daemon builds its own capability registry for
readiness and must never spawn a kernel, which is why the trigger lives in this
module rather than in the capability or the service.
"""

from __future__ import annotations

import asyncio

import pytest

from openphysics.mcp import server
from openphysics.mcp._signatures import tool_signature
from openphysics.mcp.registry import ToolMetadata


class _Paths:
    root = "/tmp/openphysics-prewarm-test"


class _Pooled:
    """A capability that offers the prewarm hook."""

    def __init__(self, explodes: bool = False) -> None:
        self.prewarms = 0
        self._explodes = explodes

    def prewarm_kernel_pool(self) -> None:
        self.prewarms += 1
        if self._explodes:
            raise RuntimeError("no kernel here")


class _Unpooled:
    """A capability with no kernels to start — latex, git, literature."""


class _Registry:
    def __init__(self, *capabilities: object) -> None:
        self._capabilities = list(capabilities)

    def list(self) -> list[object]:
        return self._capabilities


class _Backend:
    paths = _Paths()

    def __init__(self, registry: _Registry) -> None:
        self.capabilities = registry

    def initialized(self) -> bool:
        return True

    def log_tool_call(self, *args: object, **kwargs: object) -> None:
        return None


def _wrapped(handler, *, backend):
    metadata = ToolMetadata(
        tool_id="graph.prewarm_probe",
        namespace="graph",
        classification="graph_walking",
        signature=tool_signature(),
        description="probe",
        handler_module=__name__,
    )
    return server._wrap_for_fastmcp(metadata, handler, backend)


@pytest.fixture(autouse=True)
def _no_poke(monkeypatch):
    """The poke is a separate per-call side effect; keep it out of these runs."""
    monkeypatch.setattr(server, "_poke_daemon", lambda backend: None)


def test_a_tool_call_offers_the_prewarm_to_every_capability() -> None:
    pooled = _Pooled()
    other = _Pooled()
    backend = _Backend(_Registry(pooled, _Unpooled(), other))

    asyncio.run(_wrapped(lambda backend: "ok", backend=backend)())

    assert pooled.prewarms == 1
    assert other.prewarms == 1


def test_a_capability_that_cannot_prewarm_never_breaks_the_call() -> None:
    exploding = _Pooled(explodes=True)
    after = _Pooled()
    backend = _Backend(_Registry(exploding, after))

    result = asyncio.run(_wrapped(lambda backend: "ok", backend=backend)())

    assert result == "ok"
    assert exploding.prewarms == 1
    assert after.prewarms == 1  # the walk continued past the failure


def test_a_registry_that_cannot_be_built_never_breaks_the_call() -> None:
    """A backend whose capability registry raises on read (an unreadable config,
    a plugin that fails to import) still serves the tool call it arrived on."""

    class _ExplodingRegistry:
        def __init__(self) -> None:
            self.reads = 0

        def list(self) -> list[object]:
            self.reads += 1
            raise RuntimeError("registry could not be built")

    registry = _ExplodingRegistry()
    backend = _Backend(registry)

    assert asyncio.run(_wrapped(lambda backend: "ok", backend=backend)()) == "ok"
    # The walk was reached and the failure was absorbed there, not skipped.
    assert registry.reads == 1


def test_an_uninitialized_project_starts_no_kernels() -> None:
    """The initialized check runs first: a project that is not set up yet gets
    no kernels started behind the error."""
    pooled = _Pooled()

    class _Uninitialized(_Backend):
        def initialized(self) -> bool:
            return False

    backend = _Uninitialized(_Registry(pooled))

    with pytest.raises(Exception):
        asyncio.run(_wrapped(lambda backend: "ok", backend=backend)())

    assert pooled.prewarms == 0

    # Same capability, same wrapper: once the project is initialized the call
    # does reach it, so the zero above is the gate and not a missing offer.
    asyncio.run(_wrapped(lambda backend: "ok", backend=_Backend(_Registry(pooled)))())
    assert pooled.prewarms == 1
