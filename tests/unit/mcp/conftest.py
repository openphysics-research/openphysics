"""The MCP server's exit functions and its migration start are inert in the
test process.

Several tests call ``main()``, ``_watch_parent`` or ``_run_as_process`` here. The
real ``_begin_exit`` takes a claim that is never released, arms a timer that
ends the process and closes the compute-children registry, so each test gets
one that does nothing and answers that the claim is the caller's; and
``_install_exit_signal_handlers`` would leave this process's SIGTERM and SIGHUP
running the server's exit, so it does nothing either. The backend ``main()``
hands the signal route is put back after each test. The tests of those
functions take the real ones and undo what they did.

The gate calls ``_schema_migration.start_schema_migration`` each time it
refuses a call for a database older than the server, and the real one starts a
migration process where no engine is running. Each test gets a recorder in its place, appending
the backend it was called with to the list the ``migration_starts`` fixture
returns, and a fresh record of what the server keeps. A test of the real
function requests ``real_migration_start``.
"""

from __future__ import annotations

from typing import Any

import pytest

from openphysics.mcp import _schema_migration, server

_REAL_START_SCHEMA_MIGRATION = _schema_migration.start_schema_migration


@pytest.fixture(autouse=True)
def _inert_exit_functions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "_begin_exit", lambda status: True)
    monkeypatch.setattr(server, "_install_exit_signal_handlers", lambda: None)
    monkeypatch.setattr(server, "_EXIT_BACKEND", None)


@pytest.fixture(autouse=True)
def migration_starts(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    calls: list[Any] = []
    monkeypatch.setattr(_schema_migration, "STATE", _schema_migration.MigrationState())
    monkeypatch.setattr(_schema_migration, "start_schema_migration", calls.append)
    return calls


@pytest.fixture
def real_migration_start(
    monkeypatch: pytest.MonkeyPatch, migration_starts: list[Any]
) -> None:
    monkeypatch.setattr(
        _schema_migration, "start_schema_migration", _REAL_START_SCHEMA_MIGRATION
    )
