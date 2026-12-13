"""The daemon resolves the installed harness version first, behind its ready
line, and a failed resolution costs the startup nothing else."""

from __future__ import annotations

from typing import Any

import pytest

from openphysics import daemon
from openphysics.daemon import create_app


def _patch_startup(service, monkeypatch, order: list[str]) -> None:
    monkeypatch.setattr(
        service, "ensure_project_venv", lambda *, trigger: order.append(f"venv:{trigger}")
    )
    monkeypatch.setattr(
        daemon, "_request_compose", lambda backend, *, trigger: order.append(f"compose:{trigger}")
    )
    monkeypatch.setattr(daemon, "_reconcile_once", lambda backend: order.append("reconcile"))
    monkeypatch.setattr(service, "prewarm_readiness", lambda: order.append("prewarm"))
    monkeypatch.setattr(service, "wait_for_readiness_refresh", lambda: None)
    monkeypatch.setattr(service, "reconcile_git_identity", lambda: None)

    async def _inline(func: Any, *args: Any, **kwargs: Any) -> Any:
        return func(*args, **kwargs)

    monkeypatch.setattr(daemon.asyncio, "to_thread", _inline)


@pytest.mark.asyncio
async def test_the_version_is_resolved_before_the_environment_and_the_compose(
    project_root, monkeypatch
) -> None:
    from openphysics.service import BackendService

    service = BackendService(project_root, process="daemon")
    service.initialize_project()
    order: list[str] = []
    _patch_startup(service, monkeypatch, order)
    monkeypatch.setattr(
        type(service.provider),
        "resolve_harness_version",
        lambda self, root=None: order.append(f"resolve:{root}") or 0,
    )

    app = create_app(service=service)
    async with app.router.lifespan_context(app):
        assert order == []
        await app.state.startup_task
        assert order[:3] == [f"resolve:{project_root}", "venv:startup", "compose:startup"]


@pytest.mark.asyncio
async def test_a_failed_resolution_is_swallowed_and_the_startup_goes_on(
    project_root, monkeypatch
) -> None:
    from openphysics.service import BackendService

    service = BackendService(project_root, process="daemon")
    service.initialize_project()
    order: list[str] = []
    _patch_startup(service, monkeypatch, order)

    def explode(backend: Any) -> None:
        raise RuntimeError("the resolver exploded")

    monkeypatch.setattr(daemon, "_resolve_harness_version", explode)

    app = create_app(service=service)
    async with app.router.lifespan_context(app):
        await app.state.startup_task
        assert order[:2] == ["venv:startup", "compose:startup"]
        assert app.state.reconcile_task is not None
        assert app.state.transcript_task is not None
