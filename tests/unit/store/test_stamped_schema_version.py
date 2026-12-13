"""``stamped_schema_version``: a database's stamp, read without opening it for writing.

The MCP server reads the stamp before every tool call, and the daemon reads it
at its start, through the same function, to decide whether to migrate. A plain
``sqlite3.connect`` on a missing path creates an empty database and reads it as
stamp 0, so the read is made read-only by URI: a missing file stays missing and
reads ``None``, as do a file that is no database, a path that cannot be
resolved and a lock held past the quarter second the read waits. The
connection is closed before the read returns. A database in WAL mode is read
while another connection holds a write transaction open. Where the daemon
finds a database whose stamp it cannot read, it migrates nothing and logs one
warning; a missing database logs nothing.
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from openphysics import daemon as daemon_module
from openphysics.store import migration as migration_module
from openphysics.store.migration import stamped_schema_version


def _database(path: Path, stamp: int, *, wal: bool = True) -> Path:
    with closing(sqlite3.connect(path)) as conn:
        if wal:
            conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("CREATE TABLE t (x INTEGER)")
        conn.execute(f"PRAGMA user_version = {stamp}")
        conn.commit()
    return path


def test_a_database_stamped_at_the_current_version(tmp_path: Path) -> None:
    assert stamped_schema_version(_database(tmp_path / "graph.db", 5)) == 5


def test_a_database_stamped_below_it(tmp_path: Path) -> None:
    assert stamped_schema_version(_database(tmp_path / "graph.db", 3)) == 3


def test_a_database_another_connection_is_writing(tmp_path: Path) -> None:
    db = _database(tmp_path / "graph.db", 5)
    with closing(sqlite3.connect(db, isolation_level=None)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("INSERT INTO t VALUES (1)")
        assert stamped_schema_version(db) == 5
        writer.execute("ROLLBACK")


def test_a_missing_file_reads_none_and_is_still_missing(tmp_path: Path) -> None:
    db = tmp_path / ".openphysics" / "graph.db"
    db.parent.mkdir()
    assert stamped_schema_version(db) is None
    assert not db.exists()
    assert list(db.parent.iterdir()) == []


def test_a_file_that_is_no_database_reads_none(tmp_path: Path) -> None:
    db = tmp_path / "graph.db"
    db.write_bytes(b"this is not an SQLite database, only some bytes " * 40)
    assert stamped_schema_version(db) is None


def test_a_path_with_characters_a_uri_escapes(tmp_path: Path) -> None:
    directory = tmp_path / "a project #1 ?x=%20"
    directory.mkdir()
    assert stamped_schema_version(_database(directory / "graph.db", 4)) == 4


def test_a_path_that_cannot_be_resolved_reads_none(tmp_path: Path) -> None:
    (tmp_path / "one").symlink_to(tmp_path / "two")
    (tmp_path / "two").symlink_to(tmp_path / "one")
    assert stamped_schema_version(tmp_path / "one" / "graph.db") is None


class _Recorded(sqlite3.Connection):
    closed = False

    def close(self) -> None:
        self.closed = True
        super().close()


def test_the_connection_is_closed_and_waits_a_quarter_second(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _database(tmp_path / "graph.db", 5)
    opened: list[tuple[_Recorded, dict[str, Any]]] = []
    real_connect = sqlite3.connect

    def connect(database: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        connection = real_connect(database, *args, factory=_Recorded, **kwargs)
        opened.append((connection, kwargs))
        return connection

    monkeypatch.setattr(sqlite3, "connect", connect)

    assert stamped_schema_version(db) == 5

    [(connection, kwargs)] = opened
    assert connection.closed
    assert kwargs["timeout"] == 0.25


def test_a_lock_held_past_the_wait_reads_none_within_it(tmp_path: Path) -> None:
    """A rollback-journal database under an exclusive lock: the read gives up
    after its quarter second. (A WAL database never holds a reader back.)"""
    db = _database(tmp_path / "graph.db", 5, wal=False)
    with closing(sqlite3.connect(db, isolation_level=None)) as holder:
        holder.execute("BEGIN EXCLUSIVE")
        started = time.monotonic()
        assert stamped_schema_version(db) is None
        waited = time.monotonic() - started
        holder.execute("ROLLBACK")
    assert 0.2 <= waited < 2.5


class _Logger:
    def __init__(self) -> None:
        self.records: list[tuple[str, str, str, str, dict]] = []

    def info(self, component: str, event: str, message: str, *, context: dict) -> None:
        self.records.append(("info", component, event, message, context))

    def warning(self, component: str, event: str, message: str, *, context: dict) -> None:
        self.records.append(("warning", component, event, message, context))

    def error(self, component: str, event: str, message: str, *, context: dict) -> None:
        self.records.append(("error", component, event, message, context))


def _daemon_backend(db_path: Path) -> SimpleNamespace:
    def no_migration() -> None:
        pytest.fail("the daemon's start ran a migration")

    return SimpleNamespace(
        paths=SimpleNamespace(db_path=db_path),
        logger=_Logger(),
        store=SimpleNamespace(ensure_project=no_migration),
    )


def test_the_daemons_start_reads_the_stamp_through_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing database: the read goes through the stamp function, creates
    nothing and logs nothing."""
    db = tmp_path / ".openphysics" / "graph.db"
    db.parent.mkdir()
    read: list[Path] = []
    real_read = migration_module.stamped_schema_version

    def recorded(path: Path) -> int | None:
        read.append(path)
        return real_read(path)

    monkeypatch.setattr(migration_module, "stamped_schema_version", recorded)
    backend = _daemon_backend(db)

    daemon_module._migrate_persisted_schema(backend)

    assert read == [db]
    assert not db.exists()
    assert list(db.parent.iterdir()) == []
    assert backend.logger.records == []


def test_the_daemons_start_logs_a_stamp_it_cannot_read_and_migrates_nothing(
    tmp_path: Path,
) -> None:
    db = tmp_path / "graph.db"
    db.write_bytes(b"this is not an SQLite database, only some bytes " * 40)
    backend = _daemon_backend(db)

    daemon_module._migrate_persisted_schema(backend)

    assert backend.logger.records == [
        (
            "warning",
            "daemon",
            "schema_version_unreadable",
            "Could not read the database's schema version; no migration was run.",
            {"path": str(db), "operation": "migrate"},
        )
    ]
