"""The daemon's background loops must surface a *persistent* failure (a
corrupt/locked DB, a dead probe) instead of swallowing every exception with a
bare ``pass`` at the 2s / hourly cadence. Failures are logged once per dedupe
key with a recovery line, mirroring ``run_transcript_sync_loop``; the logging
itself must never kill the loop.
"""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
from pathlib import Path

import pytest

from openphysics import daemon
from openphysics.logging import read_log_records
from openphysics.service import BackendService
from openphysics.store import ensure_project


async def _drive_until(predicate, *, step: float = 0.005, ticks: int = 400) -> None:
    for _ in range(ticks):
        await asyncio.sleep(step)
        if predicate():
            return


@pytest.mark.asyncio
async def test_reconcile_loop_logs_persistent_failure_then_recovery(
    project_root: Path, monkeypatch
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="daemon")

    calls = {"n": 0}

    def flaky(_backend: object) -> None:
        calls["n"] += 1
        if calls["n"] <= 2:  # fail twice, then recover
            raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(daemon, "_reconcile_once", flaky)
    monkeypatch.setattr(daemon, "_DERIVATION_RECONCILE_INTERVAL_SECONDS", 0.005)

    task = asyncio.create_task(daemon._reconcile_loop(backend))
    await _drive_until(lambda: calls["n"] >= 4)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    events = [r["event"] for r in read_log_records(backend.paths)]
    # Not swallowed: the persistent failure surfaced (previously the loop logged
    # nothing, so recompose-on-config-change died silently).
    assert "reconcile_loop_failed" in events
    assert "reconcile_loop_recovered" in events
    # Deduped: one failure line despite two failing ticks; one recovery line.
    assert events.count("reconcile_loop_failed") == 1
    assert events.count("reconcile_loop_recovered") == 1

    failure = next(r for r in read_log_records(backend.paths) if r["event"] == "reconcile_loop_failed")
    assert failure["context"]["exception_type"] == "OperationalError"


@pytest.mark.asyncio
async def test_hook_firing_check_loop_logs_persistent_failure(
    project_root: Path, monkeypatch
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="daemon")

    calls = {"n": 0}

    def raising_check() -> None:
        calls["n"] += 1
        raise RuntimeError("hook firing probe failed")

    monkeypatch.setattr(backend, "_hook_firing_cadence_check", raising_check)
    monkeypatch.setattr(daemon, "_HOOK_FIRING_CHECK_INTERVAL_SECONDS", 0.005)

    task = asyncio.create_task(daemon._hook_firing_check_loop(backend))
    await _drive_until(lambda: calls["n"] >= 2)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    events = [r["event"] for r in read_log_records(backend.paths)]
    assert "hook_firing_check_failed" in events
    # Deduped: one failure line despite repeated failing ticks.
    assert events.count("hook_firing_check_failed") == 1



@pytest.mark.asyncio
async def test_inflight_reconcile_loop_sweeps_before_its_first_sleep(
    project_root: Path, monkeypatch
) -> None:
    """A daemon restart is itself a reconcile. With the cadence pinned far out
    of reach, the sweep still runs — so a stop lost while the daemon was down
    settles at boot rather than waiting for the next orchestrator read."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="daemon")

    calls = {"n": 0}
    monkeypatch.setattr(daemon, "_reconcile_inflight_once", lambda _b: calls.__setitem__("n", calls["n"] + 1))
    monkeypatch.setattr(daemon, "_INFLIGHT_RECONCILE_INTERVAL_SECONDS", 1000.0)

    task = asyncio.create_task(daemon._inflight_reconcile_loop(backend))
    await _drive_until(lambda: calls["n"] >= 1)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_inflight_reconcile_loop_logs_persistent_failure_then_recovery(
    project_root: Path, monkeypatch
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="daemon")

    calls = {"n": 0}

    def flaky(_backend: object) -> None:
        calls["n"] += 1
        if calls["n"] <= 2:
            raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(daemon, "_reconcile_inflight_once", flaky)
    monkeypatch.setattr(daemon, "_INFLIGHT_RECONCILE_INTERVAL_SECONDS", 0.005)

    task = asyncio.create_task(daemon._inflight_reconcile_loop(backend))
    await _drive_until(lambda: calls["n"] >= 4)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    events = [r["event"] for r in read_log_records(backend.paths)]
    assert events.count("inflight_reconcile_failed") == 1
    assert events.count("inflight_reconcile_recovered") == 1
