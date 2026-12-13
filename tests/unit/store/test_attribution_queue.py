"""The attribution queue read is indexed on `attribution_status`.

`list_change_rows_for_attribution` is what the transcript sync sweeps: the
rows whose attribution is still open. The predicate is a status filter, so
without an index on `attribution_status` SQLite reads the whole change log to
find them and the sweep's cost tracks total project history instead of the
queue it works on.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from openphysics.store import ensure_project


def _seed(store, count: int) -> None:
    for index in range(count):
        store.store_node(
            label=f"NODE_{index}",
            description="d",
            content=r"$x$",
            variables_introduced=[],
            variables_used=[],
            assumptions=[],
            actor="agent",
        )


def _queue_read_sql(store, monkeypatch: pytest.MonkeyPatch) -> str:
    """The SQL the real queue read executes, captured off the live connection.

    Traced rather than restated so the plan below is asserted against the
    query the sweep actually runs.
    """
    statements: list[str] = []
    real_connect = store._connect

    def traced(**kwargs):
        conn = real_connect(**kwargs)
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(store, "_connect", traced)
    store.list_change_rows_for_attribution(
        windows=[("2026-01-01T00:00:00Z", "9999-12-31T23:59:59Z")]
    )
    return next(sql for sql in statements if "FROM change_log" in sql)


def test_attribution_queue_read_uses_the_status_index(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = ensure_project(project_root)
    _seed(store, 40)
    sql = _queue_read_sql(store, monkeypatch)

    with sqlite3.connect(store.paths.db_path) as conn:
        indexes = {
            row[1] for row in conn.execute("PRAGMA index_list('change_log')")
        }
        plan = "\n".join(
            " ".join(str(field) for field in row)
            for row in conn.execute("EXPLAIN QUERY PLAN " + sql)
        )

    assert "idx_changelog_attribution" in indexes
    assert "idx_changelog_attribution" in plan
    assert "SCAN change_log" not in plan
