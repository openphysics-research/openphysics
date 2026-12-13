"""The start-up migration runs the chain under a lock and says what it did.

An engine starting and the process an MCP server starts for an older database
can meet the same database at once; two unlocked runs of the chain lose one
side to a locked database. ``_migrate_persisted_schema`` takes the migration
lock (``.openphysics/migration.lock``) only for a stamp below this build's:
first without waiting, and where another process holds it, after logging the
waiting row and writing its sentence on standard error once, for up to
``_MIGRATION_LOCK_WAIT_S``. Under the lock it reads the stamp again and runs the
chain only where that is still a lower one, so the process that waited finds
the database current. Whatever fails it answers, and it lets nothing out.

A project's initialization (``BackendService.initialize_project``) runs the
chain too where it meets an older database, and does so under the same lock,
waited for with the same bound (``project.MIGRATION_LOCK_WAIT_S``); on any other
stamp, or none, it takes no lock.

Two threads, each with a backend of its own, stand for the two processes; the
operating system's lock tells two opens of the file apart within one process as
it does across processes. A thread is held inside the chain by a v3 to v4 step
that waits on an event.
"""

from __future__ import annotations

import sqlite3
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

import pytest
from test_startup_schema_migration import _start_daemon

from openphysics import daemon, project
from openphysics.logging import read_log_records
from openphysics.oscompat import FileLock
from openphysics.service import BackendService
from openphysics.store import migration as migration_module
from openphysics.store import migrations as migrations_module
from openphysics.store.migration import SCHEMA_VERSION
from tests.integration.server.v3_project import make_v3_project, stamp, write_v3_database

_WAITING = "Waiting for another process to finish migrating the project's database."
#: How long a test waits for another thread to reach a point.
_BOUND_S = 30.0


@pytest.fixture(autouse=True)
def _fast_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENPHYSICS_SUPPRESS_AUTONOMOUS_COMPOSE", "1")


@pytest.fixture
def v3_root(project_root: Path, tmp_path: Path) -> Path:
    return make_v3_project(project_root, tmp_path / "stand-ins")


def _records(root: Path, event: str) -> list[dict[str, Any]]:
    return [
        record
        for record in read_log_records(BackendService(root).paths)
        if record["event"] == event
    ]


def _wait_for(condition: Any, what: str) -> None:
    deadline = time.monotonic() + _BOUND_S
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail(f"{what} within {_BOUND_S:.0f} s")
        time.sleep(0.02)


class _CountedStep:
    """The v3 to v4 step, counted, and held on an event where asked."""

    def __init__(self, hold: bool) -> None:
        self.real = migrations_module.MIGRATORS[3]
        self.calls = 0
        self.inside = threading.Event()
        self.release = threading.Event()
        if not hold:
            self.release.set()

    def __call__(self, conn: sqlite3.Connection) -> None:
        self.calls += 1
        self.inside.set()
        if not self.release.wait(_BOUND_S):
            raise AssertionError("the held step was never released")
        self.real(conn)


@pytest.fixture
def step(monkeypatch: pytest.MonkeyPatch) -> _CountedStep:
    counted = _CountedStep(hold=True)
    monkeypatch.setitem(migrations_module.MIGRATORS, 3, counted)
    return counted


@contextmanager
def _migration_held_inside_the_chain(root: Path, step: _CountedStep) -> Iterator[list[Any]]:
    """A thread migrating ``root`` and held inside the chain until the block
    ends; yields the list its outcome is appended to."""
    outcomes: list[Any] = []
    holder = threading.Thread(
        target=lambda: outcomes.append(
            daemon._migrate_persisted_schema(BackendService(root, process="daemon"))
        ),
        daemon=True,
    )
    holder.start()
    try:
        assert step.inside.wait(_BOUND_S), "the holder never reached the chain"
        yield outcomes
    finally:
        step.release.set()
        holder.join(_BOUND_S)
        assert not holder.is_alive()


def test_a_second_migration_waits_for_the_first_and_finds_the_database_current(
    v3_root: Path, step: _CountedStep, capsys: pytest.CaptureFixture[str]
) -> None:
    second: list[Any] = []
    with _migration_held_inside_the_chain(v3_root, step) as first:
        waiter = threading.Thread(
            target=lambda: second.append(
                daemon._migrate_persisted_schema(BackendService(v3_root, process="daemon"))
            ),
            daemon=True,
        )
        waiter.start()
        _wait_for(
            lambda: _records(v3_root, "schema_migration_waiting"),
            "the second migration did not log that it waits",
        )
        assert waiter.is_alive()
        assert second == []
    waiter.join(_BOUND_S)

    assert first == [daemon.MigrationOutcome.MIGRATED]
    assert second == [daemon.MigrationOutcome.CURRENT]
    assert step.calls == 1
    db_path = v3_root / ".openphysics" / "graph.db"
    assert stamp(db_path) == SCHEMA_VERSION

    [waiting] = _records(v3_root, "schema_migration_waiting")
    assert waiting["level"] == "info"
    assert waiting["component"] == "daemon"
    assert waiting["message"] == _WAITING
    assert waiting["context"] == {
        "path": str(db_path),
        "operation": "migrate",
        "timeout_s": project.MIGRATION_LOCK_WAIT_S,
        "schema_version": 3,
        "expected_schema_version": SCHEMA_VERSION,
    }
    assert capsys.readouterr().err.count(_WAITING) == 1

    [migrated] = _records(v3_root, "schema_migrated")
    assert migrated["context"]["path"] == str(db_path)
    assert migrated["context"]["operation"] == "migrate"
    assert isinstance(migrated["context"]["pid"], int)
    assert migrated["context"]["from_version"] == 3
    assert migrated["context"]["to_version"] == SCHEMA_VERSION


def test_a_wait_that_runs_out_answers_timed_out_and_leaves_the_database(
    v3_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(project, "MIGRATION_LOCK_WAIT_S", 0.3)
    paths = BackendService(v3_root).paths
    with FileLock(paths.migration_lock_path, timeout_seconds=5).acquire():
        outcome = daemon._migrate_persisted_schema(BackendService(v3_root, process="daemon"))

    assert outcome is daemon.MigrationOutcome.TIMED_OUT
    assert stamp(paths.db_path) == 3
    [failed] = _records(v3_root, "schema_migration_failed")
    assert failed["level"] == "error"
    assert failed["context"]["exception_type"] == "TimeoutError"
    assert failed["context"]["path"] == str(paths.db_path)
    assert failed["context"]["operation"] == "migrate"
    assert isinstance(failed["context"]["pid"], int)
    assert _records(v3_root, "schema_migrated") == []


def test_a_timeout_raised_inside_the_chain_is_the_chains_failure(
    v3_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = BackendService(v3_root, process="daemon")
    calls: list[None] = []

    def times_out() -> None:
        calls.append(None)
        raise TimeoutError("a lock inside the chain")

    monkeypatch.setattr(service.store, "ensure_project", times_out)

    assert daemon._migrate_persisted_schema(service) is daemon.MigrationOutcome.FAILED
    assert calls == [None]
    assert _records(v3_root, "schema_migration_waiting") == []
    [failed] = _records(v3_root, "schema_migration_failed")
    assert failed["context"]["exception_type"] == "TimeoutError"


class _UnopenableLock(FileLock):
    @contextmanager
    def acquire(self) -> Iterator[Any]:
        raise PermissionError(13, "Permission denied", str(self.path))
        yield  # pragma: no cover


def test_a_lock_that_cannot_be_opened_runs_no_chain(
    v3_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(daemon, "FileLock", _UnopenableLock)
    service = BackendService(v3_root, process="daemon")
    monkeypatch.setattr(
        service.store, "ensure_project", lambda: pytest.fail("the chain ran without the lock")
    )

    assert daemon._migrate_persisted_schema(service) is daemon.MigrationOutcome.FAILED
    assert stamp(service.paths.db_path) == 3
    [failed] = _records(v3_root, "schema_migration_failed")
    assert failed["context"]["exception_type"] == "PermissionError"


class _BrokenStream:
    def __init__(self) -> None:
        self.written = threading.Event()

    def write(self, text: str) -> int:
        self.written.set()
        raise BrokenPipeError(32, "Broken pipe")

    def flush(self) -> None:
        raise BrokenPipeError(32, "Broken pipe")


def test_a_write_on_standard_error_that_fails_does_not_stop_the_wait(
    v3_root: Path, step: _CountedStep, monkeypatch: pytest.MonkeyPatch
) -> None:
    second: list[Any] = []
    with _migration_held_inside_the_chain(v3_root, step) as first:
        service = BackendService(v3_root, process="daemon")
        stream = _BrokenStream()
        monkeypatch.setattr(sys, "stderr", stream)
        waiter = threading.Thread(
            target=lambda: second.append(daemon._migrate_persisted_schema(service)),
            daemon=True,
        )
        waiter.start()
        _wait_for(
            lambda: _records(v3_root, "schema_migration_waiting"),
            "the second migration did not log that it waits",
        )
        _wait_for(stream.written.is_set, "the second migration did not try its line")
        assert waiter.is_alive()
    waiter.join(_BOUND_S)

    assert first == [daemon.MigrationOutcome.MIGRATED]
    assert second == [daemon.MigrationOutcome.CURRENT]
    assert _records(v3_root, "schema_migration_failed") == []


def _set_stamp(db_path: Path, value: int) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(f"PRAGMA user_version = {value}")
        conn.commit()


def _replace_by_bytes(db_path: Path) -> None:
    for suffix in ("-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)
    db_path.write_bytes(b"this is not an SQLite database, only some bytes " * 40)


@pytest.mark.parametrize(
    ("replace", "outcome"),
    [
        (lambda db: _set_stamp(db, 0), daemon.MigrationOutcome.UNSTAMPED),
        (lambda db: _set_stamp(db, SCHEMA_VERSION + 4), daemon.MigrationOutcome.NEWER),
        (_replace_by_bytes, daemon.MigrationOutcome.UNREADABLE),
    ],
    ids=["unstamped", "newer", "no-database"],
)
def test_a_stamp_replaced_between_the_two_reads_answers_its_own_outcome(
    v3_root: Path, monkeypatch: pytest.MonkeyPatch, replace: Any, outcome: Any
) -> None:
    service = BackendService(v3_root, process="daemon")
    db_path = service.paths.db_path
    real_read = migration_module.stamped_schema_version
    reads: list[int | None] = []

    def read_then_replace(path: Path) -> int | None:
        value = real_read(path)
        reads.append(value)
        if len(reads) == 1:
            replace(db_path)
        return value

    monkeypatch.setattr(migration_module, "stamped_schema_version", read_then_replace)
    monkeypatch.setattr(
        service.store, "ensure_project", lambda: pytest.fail("the chain ran")
    )

    assert daemon._migrate_persisted_schema(service) is outcome
    assert reads[0] == 3 and len(reads) == 2
    unreadable = _records(v3_root, "schema_version_unreadable")
    assert len(unreadable) == (1 if outcome is daemon.MigrationOutcome.UNREADABLE else 0)
    assert _records(v3_root, "schema_migration_failed") == []


@pytest.mark.parametrize(
    ("prepare", "outcome"),
    [
        (lambda db: _set_stamp(db, SCHEMA_VERSION), daemon.MigrationOutcome.CURRENT),
        (lambda db: _set_stamp(db, SCHEMA_VERSION + 1), daemon.MigrationOutcome.NEWER),
        (lambda db: _set_stamp(db, 0), daemon.MigrationOutcome.UNSTAMPED),
        (lambda db: _set_stamp(db, -1), daemon.MigrationOutcome.UNSTAMPED),
        (lambda db: [Path(f"{db}{s}").unlink(missing_ok=True) for s in ("", "-wal", "-shm")],
         daemon.MigrationOutcome.NO_DATABASE),
    ],
    ids=["current", "newer", "unstamped", "negative", "missing"],
)
def test_a_database_that_needs_no_migration_takes_no_lock(
    v3_root: Path, monkeypatch: pytest.MonkeyPatch, prepare: Any, outcome: Any
) -> None:
    service = BackendService(v3_root, process="daemon")
    prepare(service.paths.db_path)
    monkeypatch.setattr(
        service.store, "ensure_project", lambda: pytest.fail("the chain ran")
    )

    assert daemon._migrate_persisted_schema(service) is outcome
    assert not service.paths.migration_lock_path.exists()
    assert _records(v3_root, "schema_migration_failed") == []
    assert _records(v3_root, "schema_migrated") == []


def test_an_engine_waits_for_another_processs_migration_and_goes_on(
    v3_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The lifespan in this thread; a helper thread holds the lock, migrates
    the database once the engine has logged that it waits, and releases it."""
    service = BackendService(v3_root, process="daemon")
    paths = service.paths
    held = threading.Event()
    failures: list[BaseException] = []

    def hold_and_migrate() -> None:
        try:
            with FileLock(paths.migration_lock_path, timeout_seconds=5).acquire():
                held.set()
                _wait_for(
                    lambda: _records(v3_root, "schema_migration_waiting"),
                    "the engine did not log that it waits",
                )
                with closing(sqlite3.connect(paths.db_path)) as conn:
                    conn.execute("PRAGMA foreign_keys = ON")
                    migration_module.upgrade_schema(conn, 3)
                    conn.commit()
        except BaseException as exc:  # pragma: no cover - reported below
            failures.append(exc)
            held.set()

    helper = threading.Thread(target=hold_and_migrate, daemon=True)
    helper.start()
    assert held.wait(_BOUND_S)

    _start_daemon(v3_root, service=service)
    helper.join(_BOUND_S)

    assert failures == []
    assert stamp(paths.db_path) == SCHEMA_VERSION
    assert len(_records(v3_root, "schema_migration_waiting")) == 1
    assert _WAITING + "\n" in capsys.readouterr().err
    assert _records(v3_root, "schema_migrated") == []
    assert _records(v3_root, "schema_migration_failed") == []
    assert _records(v3_root, "daemon_started")
    assert _records(v3_root, "daemon_stopped")


def test_an_engine_whose_migration_lock_cannot_be_opened_goes_on(
    v3_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(daemon, "FileLock", _UnopenableLock)
    service = BackendService(v3_root, process="daemon")

    _start_daemon(v3_root, service=service)

    assert stamp(service.paths.db_path) == 3
    [failed] = _records(v3_root, "schema_migration_failed")
    assert failed["context"]["exception_type"] == "PermissionError"
    assert _records(v3_root, "daemon_started")
    assert _records(v3_root, "daemon_stopped")


def test_a_v3_database_without_the_lock_is_migrated_once(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The builder's own database migrates, through the lock, in one run."""
    counted = _CountedStep(hold=False)
    monkeypatch.setitem(migrations_module.MIGRATORS, 3, counted)
    make_v3_project(project_root, tmp_path / "stand-ins")
    service = BackendService(project_root, process="daemon")

    assert daemon._migrate_persisted_schema(service) is daemon.MigrationOutcome.MIGRATED
    assert counted.calls == 1
    assert stamp(service.paths.db_path) == SCHEMA_VERSION
    assert service.paths.migration_lock_path.exists()


def test_the_lock_file_and_the_bound(project_root: Path) -> None:
    paths = BackendService(project_root).paths
    assert paths.migration_lock_path == project_root / ".openphysics" / "migration.lock"
    assert project.MIGRATION_LOCK_WAIT_S == 300


# --- a project's initialization ---------------------------------------------------


@contextmanager
def _asked_for(lock_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[threading.Event]:
    """An event set each time a ``FileLock`` on ``lock_path`` is asked for."""
    asked = threading.Event()
    real_acquire = FileLock.acquire

    @contextmanager
    def acquire(self: FileLock) -> Iterator[Any]:
        if self.path == lock_path:
            asked.set()
        with real_acquire(self) as handle:
            yield handle

    with monkeypatch.context() as patched:
        patched.setattr(FileLock, "acquire", acquire)
        yield asked


def _older_database_without_config(root: Path) -> Path:
    write_v3_database(root / ".openphysics" / "graph.db")
    assert not (root / ".openphysics" / "config.json").exists()
    return root


def test_initialization_on_an_older_database_waits_for_the_lock_and_runs_the_chain_once(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    counted = _CountedStep(hold=False)
    monkeypatch.setitem(migrations_module.MIGRATORS, 3, counted)
    root = _older_database_without_config(project_root)
    paths = BackendService(root).paths
    failures: list[BaseException] = []

    def initialize() -> None:
        try:
            BackendService(root).initialize_project()
        except BaseException as exc:  # pragma: no cover - reported below
            failures.append(exc)

    with FileLock(paths.migration_lock_path, timeout_seconds=5).acquire():
        with _asked_for(paths.migration_lock_path, monkeypatch) as asked:
            helper = threading.Thread(target=initialize, daemon=True)
            helper.start()
            assert asked.wait(_BOUND_S), "the initialization did not ask for the lock"
            assert helper.is_alive()
            assert counted.calls == 0
            assert stamp(paths.db_path) == 3
    helper.join(_BOUND_S)

    assert not helper.is_alive()
    assert failures == []
    assert counted.calls == 1
    assert stamp(paths.db_path) == SCHEMA_VERSION
    assert paths.config_path.exists()


def test_initialization_whose_wait_runs_out_raises_and_leaves_the_stamp(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(project, "MIGRATION_LOCK_WAIT_S", 0.3)
    root = _older_database_without_config(project_root)
    paths = BackendService(root).paths
    with FileLock(paths.migration_lock_path, timeout_seconds=5).acquire():
        with pytest.raises(TimeoutError):
            BackendService(root).initialize_project()
    assert stamp(paths.db_path) == 3


def test_initialization_of_a_fresh_folder_takes_no_lock(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    assert stamp(service.paths.db_path) == SCHEMA_VERSION
    assert not service.paths.migration_lock_path.exists()


def test_initialization_of_a_current_database_takes_no_lock(project_root: Path) -> None:
    BackendService(project_root).initialize_project()
    service = BackendService(project_root)
    service.initialize_project()
    assert stamp(service.paths.db_path) == SCHEMA_VERSION
    assert not service.paths.migration_lock_path.exists()


def test_initialization_beside_the_start_up_migration_runs_the_chain_once(
    v3_root: Path, step: _CountedStep
) -> None:
    """The initialization is held inside the chain; the start-up migration, on a
    thread of its own, waits for the lock and finds the database current."""
    failures: list[BaseException] = []

    def initialize() -> None:
        try:
            BackendService(v3_root).initialize_project()
        except BaseException as exc:  # pragma: no cover - reported below
            failures.append(exc)

    initializer = threading.Thread(target=initialize, daemon=True)
    initializer.start()
    outcomes: list[Any] = []
    migrator = threading.Thread(
        target=lambda: outcomes.append(
            daemon._migrate_persisted_schema(BackendService(v3_root, process="daemon"))
        ),
        daemon=True,
    )
    try:
        assert step.inside.wait(_BOUND_S), "the initialization never reached the chain"
        migrator.start()
        _wait_for(
            lambda: _records(v3_root, "schema_migration_waiting"),
            "the start-up migration did not log that it waits",
        )
    finally:
        step.release.set()
    initializer.join(_BOUND_S)
    migrator.join(_BOUND_S)
    assert not initializer.is_alive() and not migrator.is_alive()

    assert failures == []
    assert outcomes == [daemon.MigrationOutcome.CURRENT]
    assert step.calls == 1
    assert stamp(v3_root / ".openphysics" / "graph.db") == SCHEMA_VERSION
    assert _records(v3_root, "schema_migrated") == []
