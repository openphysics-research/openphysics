"""Regression coverage for the ``project`` readiness table-shape check.

This guards against the case where ``agent_sessions.last_served_digest`` landed
in ``SCHEMA_SQL`` on 2026-08-03
with no ``SCHEMA_VERSION`` bump, so a database created before that date
still reads ``user_version == SCHEMA_VERSION`` under current code — the
version check alone cannot see the drift. ``_project_readiness_checks``
additionally diffs the database's actual table/column shape against
``SCHEMA_SQL`` (independent of ``user_version``), so this class of drift
reports a blocking row instead of ``ready``.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from openphysics.service import BackendService
from openphysics.store import ensure_project


def _project_check(backend: BackendService):
    checks = backend._project_readiness_checks()
    assert len(checks) == 1, checks
    return checks[0]


def test_fresh_database_reports_no_shape_gap(project_root: Path) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")

    check = _project_check(backend)

    assert check.status == "ready", check.message


def test_database_missing_column_reports_blocking_shape_row(project_root: Path) -> None:
    """Reproduces the issue: a database built before ``last_served_digest``
    landed, then opened by current code as an upgrade would.

    ``ensure_project``'s bootstrap DDL is ``CREATE TABLE IF NOT EXISTS``, so
    re-running it against an existing table never adds a column the table
    lacks (`store/migration.py::ensure_project`) — dropping the column and
    re-running `ensure_project` is exactly the pre-08-03-database stand-in
    the issue's own reproduction uses.
    """
    store = ensure_project(project_root)
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute("ALTER TABLE agent_sessions DROP COLUMN last_served_digest")
        conn.commit()

    # Re-run ensure_project as an upgrade would: the column does not come back.
    ensure_project(project_root)

    backend = BackendService(project_root, process="mcp")
    check = _project_check(backend)

    assert check.status == "blocking", check.message
    assert "agent_sessions.last_served_digest" in check.message
    assert check.remedy


def test_database_with_extra_column_reports_no_shape_gap(project_root: Path) -> None:
    """A column ``SCHEMA_SQL`` doesn't know about is tolerated, not reported."""
    store = ensure_project(project_root)
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute(
            "ALTER TABLE agent_sessions ADD COLUMN not_in_schema_sql TEXT"
        )
        conn.commit()

    backend = BackendService(project_root, process="mcp")
    check = _project_check(backend)

    assert check.status == "ready", check.message
