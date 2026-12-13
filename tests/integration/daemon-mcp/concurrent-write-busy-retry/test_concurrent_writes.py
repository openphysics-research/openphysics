"""Concurrent split-AO writer tests.

Two writers — modeling the Assistant + Orchestrator threads from the
roadmap's split-AO mode — open independent SQLite connections against
the same project DB and hammer it with concurrent target inserts. The
`_internal._write_transaction` contract (WAL + BEGIN IMMEDIATE +
busy_timeout = 5000 ms) must let every write succeed without
corruption.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path


from openphysics.store import OpenPhysicsStore, ensure_project


WRITES_PER_THREAD = 25


def _run_writes(store: OpenPhysicsStore, label_prefix: str, errors: list[BaseException]) -> None:
    try:
        for i in range(WRITES_PER_THREAD):
            store.target_create(label=f"{label_prefix}-{i:03d}")
    except BaseException as exc:  # noqa: BLE001 — collect any failure
        errors.append(exc)


def test_two_writers_busy_retry_no_corruption(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    store_a = ensure_project(project_root)
    store_b = OpenPhysicsStore(project_root)

    errors: list[BaseException] = []
    t_a = threading.Thread(target=_run_writes, args=(store_a, "A", errors))
    t_b = threading.Thread(target=_run_writes, args=(store_b, "B", errors))
    t_a.start()
    t_b.start()
    t_a.join(timeout=30)
    t_b.join(timeout=30)
    assert not t_a.is_alive() and not t_b.is_alive(), "writers deadlocked"
    assert not errors, f"concurrent writers failed: {errors!r}"

    targets = store_a.list_targets()
    labels = sorted(t["label"] for t in targets)
    expected = sorted(
        [f"A-{i:03d}" for i in range(WRITES_PER_THREAD)]
        + [f"B-{i:03d}" for i in range(WRITES_PER_THREAD)]
    )
    assert labels == expected, "missing writes after concurrent inserts"

    # Verify the DB is not corrupt (PRAGMA integrity_check returns 'ok').
    with sqlite3.connect(store_a.paths.db_path) as conn:
        rows = conn.execute("PRAGMA integrity_check").fetchall()
        assert rows == [("ok",)], f"integrity_check failed: {rows!r}"

    # Each target_create logs a 'create' row in change_log; assert the
    # expected count so we know neither thread silently dropped writes.
    with sqlite3.connect(store_a.paths.db_path) as conn:
        conn.row_factory = sqlite3.Row
        change_rows = conn.execute(
            "SELECT COUNT(*) AS n FROM change_log WHERE target_kind = 'target' "
            "AND operation = 'create'"
        ).fetchone()
        assert change_rows["n"] == 2 * WRITES_PER_THREAD


def test_busy_timeout_lets_blocked_writer_eventually_succeed(tmp_path: Path) -> None:
    """A second writer that finds the DB locked must wait via
    `PRAGMA busy_timeout` and then succeed once the holder commits,
    rather than failing immediately with `sqlite3.OperationalError:
    database is locked`."""

    project_root = tmp_path / "project"
    project_root.mkdir()
    store = ensure_project(project_root)

    started = threading.Event()
    release = threading.Event()
    errors: list[BaseException] = []

    def long_holder() -> None:
        try:
            conn = sqlite3.connect(store.paths.db_path, timeout=10.0)
            try:
                conn.execute("PRAGMA journal_mode = WAL")
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT INTO targets ("
                    "id, label, label_key, type, deliverables, suggested_stages, suggested_nodes, "
                    "one_off_instructions, make_plan_if_none_present, "
                    "state, active, dependencies, created_at, last_modified_at"
                    ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        "blocker-A",
                        "blocker-A",
                        "blocker-a",
                        "essential",
                        "[]",
                        "[]",
                        "[]",
                        "[]",
                        1,
                        "ready",
                        0,
                        "[]",
                        "2026-05-20T00:00:00Z",
                        "2026-05-20T00:00:00Z",
                    ),
                )
                started.set()
                release.wait(timeout=10)
                conn.execute("COMMIT")
            finally:
                conn.close()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
            started.set()

    holder = threading.Thread(target=long_holder)
    holder.start()
    assert started.wait(timeout=5), "holder failed to acquire BEGIN IMMEDIATE"

    # While the holder is mid-transaction, a second writer attempts a
    # store-level write. The busy_timeout in `_connect` should let it
    # block until the holder commits.
    second_result: dict[str, object] = {}

    def second_writer() -> None:
        try:
            row = store.target_create(label="second-writer")
            second_result["row"] = row
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    second_thread = threading.Thread(target=second_writer)
    second_thread.start()
    # Give the second writer a moment to start and block on the lock.
    second_thread.join(timeout=0.5)
    assert second_thread.is_alive(), "second writer should be blocked"
    release.set()
    holder.join(timeout=10)
    second_thread.join(timeout=10)

    assert not errors, f"unexpected concurrent-write failure: {errors!r}"
    assert second_result.get("row"), "second writer never produced a row"

    targets = store.list_targets()
    labels = {t["label"] for t in targets}
    assert "blocker-A" in labels
    assert "second-writer" in labels
