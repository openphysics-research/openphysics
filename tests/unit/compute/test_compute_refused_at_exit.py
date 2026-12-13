"""An evaluation that reaches its kernel's start after the server has begun to
end is refused, and its failure result says why."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from openphysics.capabilities import _compute_children
from openphysics.capabilities.maple import MapleConfig, MapleKernelBackend


def test_an_evaluation_refused_at_the_exit_names_the_reason(
    project_paths: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fails where the refusal carries no message: the agent is answered
    "Compute failed:" with nothing after it."""
    started: list[tuple[Any, ...]] = []

    async def no_spawn(*args: Any, **kwargs: Any) -> Any:
        started.append(args)
        raise AssertionError("a kernel was started after the registry closed")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", no_spawn)
    backend = MapleKernelBackend(
        project_paths,
        MapleConfig(
            operating_mode="script",
            maple_command=["/bin/sh"],
            sandbox_enabled=False,
            ram_limit_mb=0,
            timeout_seconds=0,
        ),
    )
    _compute_children.stop_all()

    result = asyncio.run(backend.evaluate("1+1"))
    assert started == []
    assert result.success is False
    assert result.error == "OpenPhysics is shutting down; no kernel was started."
