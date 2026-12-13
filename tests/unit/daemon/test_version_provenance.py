"""Which backend, paired with which frontend, served this project.

A project whose only version reading is the current process's cannot say
what ran during an earlier run. The daemon closes that gap at startup:
it stamps both versions onto its lifecycle rows, and appends to the project's
version lineage whenever the pair has moved since the last recorded one.

The properties under test are the ones the lineage is worthless without: a
transition names *which* side moved and what it moved from; an unchanged pair
writes nothing, so rows count transitions and not process starts; and an
unobserved frontend (bare CLI, MCP-spawned backend) is recorded as absent
rather than guessed, without displacing the last real reading. The logged
transition is a lifecycle row, so it also carries the daemon's process
context; and the write is telemetry, so a store that fails it costs the
lineage row and not the boot.
"""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest

from openphysics import daemon as daemon_module
from openphysics.daemon import create_app
from openphysics.daemon_runtime import DaemonRuntime
from openphysics.logging import read_log_records
from openphysics.service import BackendService
from openphysics.version import FRONTEND_VERSION_ENV


@pytest.fixture(autouse=True)
def _fast_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENPHYSICS_SUPPRESS_AUTONOMOUS_COMPOSE", "1")


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root, process="daemon")
    service.initialize_project()
    return service


def _start_daemon(
    project_root: Path,
    *,
    service: BackendService | None = None,
    runtime: DaemonRuntime | None = None,
) -> None:
    app = create_app(project_root=project_root, service=service, runtime=runtime)

    async def run() -> None:
        async with app.router.lifespan_context(app):
            return None

    asyncio.run(run())


def _runtime(project_root: Path) -> DaemonRuntime:
    return DaemonRuntime(
        project_root,
        host="127.0.0.1",
        port=0,
        idle_timeout_seconds=900.0,
        lock_check_interval_seconds=2.0,
    )


def _records(service: BackendService, event: str) -> list[dict]:
    return [
        record
        for record in read_log_records(service.paths)
        if record["event"] == event
    ]


def test_the_first_start_records_the_pair_and_stamps_the_startup_row(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    monkeypatch.setattr(daemon_module, "backend_version", lambda: "0.1.11")
    monkeypatch.setenv(FRONTEND_VERSION_ENV, "0.1.13")

    _start_daemon(project_root)

    transitions = service.store.list_version_transitions()
    assert len(transitions) == 1
    recorded_at = transitions[0].pop("recorded_at")
    assert recorded_at.endswith("Z")
    assert transitions[0] == {
        "backend_version": "0.1.11",
        "frontend_version": "0.1.13",
        "previous_backend_version": None,
        "previous_frontend_version": None,
        "changed": "initial",
    }
    started = _records(service, "daemon_started")[-1]
    assert started["context"]["backend_version"] == "0.1.11"
    assert started["context"]["frontend_version"] == "0.1.13"
    logged = _records(service, "version_transition")
    assert len(logged) == 1
    assert logged[0]["context"]["changed"] == "initial"


def test_a_backend_upgrade_lands_a_transition_naming_both_sides(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    service.store.record_version_transition(
        backend_version="0.1.11", frontend_version="0.1.13"
    )
    monkeypatch.setattr(daemon_module, "backend_version", lambda: "0.1.12")
    monkeypatch.setenv(FRONTEND_VERSION_ENV, "0.1.13")

    _start_daemon(project_root)

    transition = service.store.list_version_transitions()[-1]
    assert transition["changed"] == "backend"
    assert transition["previous_backend_version"] == "0.1.11"
    assert transition["backend_version"] == "0.1.12"
    assert transition["previous_frontend_version"] == "0.1.13"
    assert transition["frontend_version"] == "0.1.13"
    context = _records(service, "version_transition")[-1]["context"]
    assert transition.items() <= context.items()


def test_a_frontend_upgrade_is_told_apart_from_a_backend_one(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    service.store.record_version_transition(
        backend_version="0.1.12", frontend_version="0.1.12"
    )
    monkeypatch.setattr(daemon_module, "backend_version", lambda: "0.1.12")
    monkeypatch.setenv(FRONTEND_VERSION_ENV, "0.1.13")

    _start_daemon(project_root)

    transition = service.store.list_version_transitions()[-1]
    assert transition["changed"] == "frontend"
    assert transition["previous_frontend_version"] == "0.1.12"
    assert transition["frontend_version"] == "0.1.13"


def test_both_sides_moving_is_one_transition(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    service.store.record_version_transition(
        backend_version="0.1.11", frontend_version="0.1.11"
    )
    monkeypatch.setattr(daemon_module, "backend_version", lambda: "0.1.13")
    monkeypatch.setenv(FRONTEND_VERSION_ENV, "0.1.13")

    _start_daemon(project_root)

    transitions = service.store.list_version_transitions()
    assert len(transitions) == 2
    assert transitions[-1]["changed"] == "both"


def test_an_unchanged_pair_writes_nothing(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    monkeypatch.setattr(daemon_module, "backend_version", lambda: "0.1.13")
    monkeypatch.setenv(FRONTEND_VERSION_ENV, "0.1.13")

    _start_daemon(project_root)
    _start_daemon(project_root)
    _start_daemon(project_root)

    assert len(service.store.list_version_transitions()) == 1
    assert len(_records(service, "version_transition")) == 1
    assert len(_records(service, "daemon_started")) == 3


def test_an_unspawned_frontend_is_absent_and_does_not_displace_the_last_reading(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    service.store.record_version_transition(
        backend_version="0.1.11", frontend_version="0.1.13"
    )
    monkeypatch.setattr(daemon_module, "backend_version", lambda: "0.1.12")
    monkeypatch.delenv(FRONTEND_VERSION_ENV, raising=False)

    _start_daemon(project_root)

    transition = service.store.list_version_transitions()[-1]
    assert transition["changed"] == "backend"
    assert transition["frontend_version"] is None
    assert transition["previous_frontend_version"] == "0.1.13"
    assert "frontend_version" not in _records(service, "daemon_started")[-1]["context"]

    # The extension host comes back on the same versions: nothing moved, so the
    # null reading must not have been taken for a frontend change.
    monkeypatch.setenv(FRONTEND_VERSION_ENV, "0.1.13")
    _start_daemon(project_root)

    assert len(service.store.list_version_transitions()) == 2


def test_the_transition_row_carries_the_daemon_process_context(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`version_transition` is in the lifecycle family, whose rows are required
    to name the process that emitted them (`architecture.md`, per-area event
    families) — a log reader pairs the transition with the daemon that wrote it."""
    service = _service(project_root)
    monkeypatch.setattr(daemon_module, "backend_version", lambda: "0.1.11")
    monkeypatch.setenv(FRONTEND_VERSION_ENV, "0.1.13")
    runtime = _runtime(project_root)

    _start_daemon(project_root, service=service, runtime=runtime)

    transition = service.store.list_version_transitions()[-1]
    context = _records(service, "version_transition")[-1]["context"]
    assert context["pid"] == runtime.pid
    assert context["backend_version"] == "0.1.11"
    assert context["project_root"] == str(service.paths.root)
    assert transition.items() <= context.items()


def test_a_store_failure_on_the_transition_write_still_lets_the_daemon_boot(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lineage is telemetry the daemon writes on the way up. A locked or
    unreadable store costs the row and a warning, not the daemon."""
    service = _service(project_root)

    def _fail(**_fields: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(service.store, "record_version_transition", _fail)

    _start_daemon(project_root, service=service)

    assert service.store.list_version_transitions() == []
    assert _records(service, "version_transition") == []
    failures = _records(service, "version_transition_record_failed")
    assert len(failures) == 1
    assert failures[0]["level"] == "warning"
    assert failures[0]["context"]["exception_type"] == "OperationalError"
    assert _records(service, "daemon_started")
    assert _records(service, "daemon_stopped")
