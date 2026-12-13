"""Sample the daemon's three files while real WAL connections come and go."""

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from types import SimpleNamespace

import pytest

from openphysics.daemon import _state_signature


@pytest.fixture
def backend(tmp_path):
    return SimpleNamespace(paths=SimpleNamespace(
        db_path=tmp_path / "graph.db", config_path=tmp_path / "config.json",
    ))


@pytest.fixture
def db(backend):
    path = backend.paths.db_path
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        conn.execute("CREATE TABLE sample(value)")
    return path


@pytest.mark.parametrize("open_first", [False, True])
def test_reader_straddles_samples(backend, db, open_first):
    wal = db.with_suffix(".db-wal")
    assert not wal.exists()
    if not open_first:
        before = _state_signature(backend)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("SELECT * FROM sample").fetchall()
        assert wal.stat().st_size == 0
        during = _state_signature(backend)
    assert not wal.exists()
    if open_first:
        assert _state_signature(backend) == during
    else:
        assert during == before


def test_settled_database_reads_rollback_and_empty_commit(backend, db):
    before = _state_signature(backend)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("BEGIN")
        conn.execute("SELECT * FROM sample").fetchall()
        assert _state_signature(backend) == before
        conn.execute("INSERT INTO sample VALUES (1)")
        conn.rollback()
        assert _state_signature(backend) == before
        conn.execute("BEGIN IMMEDIATE")
        conn.commit()
        assert _state_signature(backend) == before
    assert _state_signature(backend) == before


def test_commit_checkpoint_then_reads(backend, db):
    os.utime(db, (1000, 1000))
    before = _state_signature(backend)
    with closing(sqlite3.connect(db)) as writer:
        writer.execute("INSERT INTO sample VALUES (1)")
        writer.commit()
        assert _state_signature(backend) != before
        assert db.with_suffix(".db-wal").stat().st_size > 0
    assert not db.with_suffix(".db-wal").exists()
    settled = _state_signature(backend)
    assert settled[str(db)] != before[str(db)]
    with closing(sqlite3.connect(db)) as reader:
        assert reader.execute("SELECT * FROM sample").fetchall() == [(1,)]
        assert _state_signature(backend) == settled
    assert _state_signature(backend) == settled


def test_commits_move_a_wal_held_by_a_reader(backend, db):
    with closing(sqlite3.connect(db)) as reader, closing(sqlite3.connect(db)) as writer:
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM sample").fetchall()
        for value in range(3):
            before = _state_signature(backend)
            writer.execute("INSERT INTO sample VALUES (?)", (value,))
            writer.commit()
            after = _state_signature(backend)
            assert after != before
            with closing(sqlite3.connect(db)) as other:
                assert other.execute("SELECT max(value) FROM sample").fetchone() == (value,)
            assert _state_signature(backend) == after


def test_commit_from_fresh_interpreter(backend, db):
    os.utime(db, (1000, 1000))
    before = _state_signature(backend)
    subprocess.run([sys.executable, "-c", """
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
conn.execute("INSERT INTO sample VALUES (1)")
conn.commit()
conn.close()
""", str(db)], check=True)
    assert _state_signature(backend) != before


def test_config_rewrite(backend):
    path = backend.paths.config_path
    path.write_text("{}")
    before = _state_signature(backend)
    path.write_text("[]")
    os.utime(path, (1000, 1000))
    assert _state_signature(backend) != before
    before = _state_signature(backend)
    path.write_text("[1]")
    os.utime(path, (1000, 1000))
    assert _state_signature(backend) != before


def test_signature_entries(backend):
    db, config = backend.paths.db_path, backend.paths.config_path
    wal = db.with_suffix(".db-wal")
    assert _state_signature(backend) == {str(path): None for path in (db, wal, config)}
    config.write_text("{}")
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE sample(value)")
        expected = {}
        for path in (db, wal, config):
            stat = path.stat()
            expected[str(path)] = (stat.st_mtime_ns, stat.st_size)
        assert _state_signature(backend) == expected
    with closing(sqlite3.connect(db)) as reader:
        reader.execute("SELECT * FROM sample").fetchall()
        assert wal.stat().st_size == 0
        assert _state_signature(backend)[str(wal)] is None
