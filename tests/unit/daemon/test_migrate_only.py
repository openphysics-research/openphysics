"""``python -m openphysics.daemon --project-root <root> --migrate``.

The engine's start-up migration alone, in a process of its own: what the MCP
server starts where the database is older than it and no engine is running.
The engine's guard comes first, so a folder that is not an initialized project
is left untouched. The status is 0 exactly where the database ends at this
build's schema version; otherwise it is 1 and one line on standard error says
why. It binds no port, writes no ``daemon.json`` and prints nothing on standard
output, and it leaves the process's SIGTERM handler as it found it. Each case
runs ``main([...])`` in this process; the process itself is run in
``tests/integration/server/test_mcp_server_migrates_an_older_database.py``.
"""

from __future__ import annotations

import json
import signal
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

import pytest

from openphysics import daemon, project
from openphysics.authoring_mode import MARKER_KIND, marker_path
from openphysics.logging import read_log_records
from openphysics.oscompat import FileLock
from openphysics.project import ProjectPaths
from openphysics.store.migration import SCHEMA_VERSION
from tests.integration.server.v3_project import make_v3_project, stamp, write_v3_database


@pytest.fixture(autouse=True)
def _fast_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENPHYSICS_SUPPRESS_AUTONOMOUS_COMPOSE", "1")


@pytest.fixture
def v3_root(project_root: Path, tmp_path: Path) -> Path:
    return make_v3_project(project_root, tmp_path / "stand-ins")


def _events(root: Path, event: str) -> list[dict[str, Any]]:
    return [r for r in read_log_records(ProjectPaths(root)) if r["event"] == event]


def _migrate(root: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    handler = signal.getsignal(signal.SIGTERM)
    status = daemon.main(["--project-root", str(root), "--migrate"])
    assert signal.getsignal(signal.SIGTERM) == handler
    captured = capsys.readouterr()
    assert captured.out == ""
    return status, captured.err


def _set_stamp(db_path: Path, value: int) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(f"PRAGMA user_version = {value}")
        conn.commit()


def test_an_older_database_is_migrated(v3_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _migrate(v3_root, capsys) == (0, "")
    assert stamp(v3_root / ".openphysics" / "graph.db") == SCHEMA_VERSION
    assert len(_events(v3_root, "schema_migrated")) == 1
    assert not (v3_root / ".openphysics" / "daemon.json").exists()


def test_a_current_database_is_left_as_it_is(
    v3_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_stamp(v3_root / ".openphysics" / "graph.db", SCHEMA_VERSION)
    assert _migrate(v3_root, capsys) == (0, "")
    assert _events(v3_root, "schema_migrated") == []


def test_a_newer_database(v3_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _set_stamp(v3_root / ".openphysics" / "graph.db", SCHEMA_VERSION + 2)
    assert _migrate(v3_root, capsys) == (
        1,
        f"Not migrated: the database is at schema version {SCHEMA_VERSION + 2}, "
        f"newer than this build's ({SCHEMA_VERSION}).\n",
    )


def test_an_unstamped_database(v3_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _set_stamp(v3_root / ".openphysics" / "graph.db", 0)
    assert _migrate(v3_root, capsys) == (
        1,
        "Not migrated: the database carries no schema version.\n",
    )


def test_a_database_the_chain_cannot_carry(
    v3_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_v3_database(v3_root / ".openphysics" / "graph.db", orphan=True)
    assert _migrate(v3_root, capsys) == (
        1,
        "Not migrated: the migration from schema version 3 failed; the project "
        "log says why.\n",
    )
    assert stamp(v3_root / ".openphysics" / "graph.db") == 3
    assert len(_events(v3_root, "schema_migration_failed")) == 1


def test_a_file_that_is_no_database(v3_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db_path = v3_root / ".openphysics" / "graph.db"
    for suffix in ("-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)
    db_path.write_bytes(b"this is not an SQLite database, only some bytes " * 40)
    assert _migrate(v3_root, capsys) == (
        1,
        f"Not migrated: the database at {db_path} could not be read.\n",
    )
    assert len(_events(v3_root, "schema_version_unreadable")) == 1


def test_the_lock_held_past_the_bound(
    v3_root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(project, "MIGRATION_LOCK_WAIT_S", 1.0)
    paths = ProjectPaths(v3_root)
    with FileLock(paths.migration_lock_path, timeout_seconds=5).acquire():
        status, err = _migrate(v3_root, capsys)
    assert status == 1
    assert err == (
        "Waiting for another process to finish migrating the project's database.\n"
        "Not migrated: another process was migrating the database and had not "
        "finished after 1 s.\n"
    )
    assert stamp(paths.db_path) == 3


class _UnopenableLock(FileLock):
    @contextmanager
    def acquire(self) -> Iterator[Any]:
        raise PermissionError(13, "Permission denied", str(self.path))
        yield  # pragma: no cover


def test_a_lock_that_cannot_be_opened(
    v3_root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(daemon, "FileLock", _UnopenableLock)
    assert _migrate(v3_root, capsys) == (
        1,
        "Not migrated: the migration from schema version 3 failed; the project "
        "log says why.\n",
    )
    assert stamp(v3_root / ".openphysics" / "graph.db") == 3


def test_a_backend_that_cannot_be_built(
    v3_root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def cannot_build(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("no backend here")

    monkeypatch.setattr(daemon, "BackendService", cannot_build)
    assert _migrate(v3_root, capsys) == (
        1,
        "Not migrated: the migration from schema version 3 failed; the project "
        "log says why.\n",
    )
    [failed] = _events(v3_root, "schema_migration_failed")
    assert failed["context"]["exception_type"] == "RuntimeError"
    assert failed["context"]["from_version"] == 3
    assert failed["process"] == "daemon"


def _tree(root: Path) -> list[str]:
    return sorted(str(path.relative_to(root)) for path in root.rglob("*"))


def _empty_folder(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)


def _no_database(root: Path) -> None:
    (root / ".openphysics").mkdir(parents=True)
    (root / ".openphysics" / "config.json").write_text("{}")


def _no_config(root: Path) -> None:
    write_v3_database(root / ".openphysics" / "graph.db")


def _authoring(root: Path) -> None:
    marker = marker_path(root)
    marker.parent.mkdir(parents=True)
    marker.write_text(json.dumps({"kind": MARKER_KIND, "version": 1}))
    write_v3_database(root / ".openphysics" / "graph.db")


@pytest.mark.parametrize(
    "prepare",
    [_empty_folder, _no_database, _no_config, _authoring],
    ids=["empty-folder", "no-database", "no-config", "authoring-mode"],
)
def test_a_folder_that_is_not_an_initialized_project_is_left_untouched(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], prepare: Any
) -> None:
    root = tmp_path / "folder"
    prepare(root)
    before = _tree(root)
    db_path = root / ".openphysics" / "graph.db"
    stamp_before = stamp(db_path) if db_path.exists() else None

    assert _migrate(root, capsys) == (
        1,
        f"Not migrated: there is no initialized OpenPhysics project at {root.resolve()}.\n",
    )
    assert _tree(root) == before
    if stamp_before is not None:
        assert stamp(db_path) == stamp_before
    assert (root / ".openphysics" / "config.json").exists() == (prepare is _no_database)


def test_without_a_project_root_it_is_a_usage_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as usage:
        daemon.main(["--migrate"])
    assert usage.value.code == 2
    assert "--project-root is required" in capsys.readouterr().err


def test_a_negative_stamp_is_no_schema_version_and_takes_no_lock(
    v3_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = v3_root / ".openphysics" / "graph.db"
    _set_stamp(db_path, -1)
    assert _migrate(v3_root, capsys) == (
        1,
        "Not migrated: the database carries no schema version.\n",
    )
    assert stamp(db_path) == -1
    assert not ProjectPaths(v3_root).migration_lock_path.exists()


def _answering(outcome: daemon.MigrationOutcome, leave: Any) -> Any:
    """A start-up migration that answers ``outcome`` and leaves the database as
    ``leave`` makes it."""

    def migrate(backend: Any) -> daemon.MigrationOutcome:
        leave(backend.paths.db_path)
        return outcome

    return migrate


@pytest.mark.parametrize(
    "outcome", [daemon.MigrationOutcome.FAILED, daemon.MigrationOutcome.TIMED_OUT]
)
def test_the_status_is_the_last_reads_and_not_the_outcomes(
    v3_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    outcome: daemon.MigrationOutcome,
) -> None:
    monkeypatch.setattr(
        daemon,
        "_migrate_persisted_schema",
        _answering(outcome, lambda db: _set_stamp(db, SCHEMA_VERSION)),
    )
    assert _migrate(v3_root, capsys) == (0, "")


def _replace_by_bytes(db_path: Path) -> None:
    for suffix in ("-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)
    db_path.write_bytes(b"this is not an SQLite database, only some bytes " * 40)


def test_a_failed_migration_that_leaves_the_database_unreadable(
    v3_root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = v3_root / ".openphysics" / "graph.db"
    monkeypatch.setattr(
        daemon,
        "_migrate_persisted_schema",
        _answering(daemon.MigrationOutcome.FAILED, _replace_by_bytes),
    )
    assert _migrate(v3_root, capsys) == (
        1,
        f"Not migrated: the database at {db_path} could not be read.\n",
    )
