"""The MCP server has an older database migrated where no engine is running.

Each time the gate refuses a call for a stamp below the server's schema version
it calls ``_schema_migration.start_schema_migration``, which waits for nothing:
in the idle phase it starts a thread that looks for an engine
(``running_engine``) and, where there is none and the stamp is still the lower
one, starts the engine's start-up migration as a detached process
(``start_migration_process``, a recorder here) and waits for it. The refusal's sentence follows what the
server knows: the migration it started did not succeed; an engine it found is
still recorded; or nothing known. Once the gate reads the server's own version
after a lower stamp it refreshes the readiness result and forgets the attempt,
and a thread's late word under an older generation goes nowhere.

The engine check is decided by the record and one request: there is no engine
only where there is no usable record, the connection is refused while the
recorded process is no engine, or ``/health`` answers for another project. Its
stand-ins are listeners on loopback ports (``tests/unit/daemon/engine_stand_ins.py``),
and for the address a record is asked at, or that it is asked nothing, a
recorder of the request's URL in place of the HTTP handler's open.
"""

from __future__ import annotations

import copy
import errno
import json
import os
import pickle
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psutil
import pytest

from openphysics import daemon_runtime
from openphysics.common import utc_now
from openphysics.errors import SchemaVersionMismatchError
from openphysics.mcp import _schema_migration, server
from openphysics.store.migration import SCHEMA_VERSION
from tests.unit.daemon.engine_stand_ins import (
    STAND_IN_READY,
    Listener,
    closed_port,
    health_body,
    hold,
    ipv6_loopback_unusable,
    listening,
    reset,
    respond,
    stand_in_engine,
    stand_in_process,
)

_HEAD = (
    "This project's database is at schema version 3; this OpenPhysics build "
    f"needs version {SCHEMA_VERSION}. "
)
_FIRST = _HEAD + (
    "OpenPhysics updates it where no engine from before the update is running: "
    "call the tool again in about 10 seconds. A large project can take a minute, "
    "and this message stays until the update is done."
)
_SECOND = _HEAD + (
    "An OpenPhysics engine is running and has not updated it. Ask the user to "
    "restart the engine, which updates the database as it starts: in VS Code, "
    "OpenPhysics: Restart Engine; in a terminal, `openphysics daemon stop`, then "
    "`openphysics target list`. If this message stays after that, the update "
    "failed and the project log says why."
)
_THIRD = _HEAD + (
    "OpenPhysics tried to update it and did not succeed. Tell the user; the "
    "project log is the place to look first. Once the cause is fixed, a restart "
    "of the OpenPhysics engine or of this agent session runs the update again."
)
_BOUND_S = 10.0


@pytest.fixture(autouse=True)
def short_engine_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_schema_migration, "ENGINE_CHECK_TIMEOUT_S", 0.3)
    monkeypatch.setattr(_schema_migration, "ENGINE_CHECK_DEADLINE_S", 0.3)


# --- stand-ins ---------------------------------------------------------------


class _Logger:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str, str, dict[str, Any]]] = []

    def _row(self, level: str, component: str, event: str, message: str, context: Any) -> bool:
        self.rows.append((level, component, event, message, dict(context or {})))
        return True

    def info(self, component: str, event: str, message: str, *, context: Any = None) -> bool:
        return self._row("info", component, event, message, context)

    def warning(self, component: str, event: str, message: str, *, context: Any = None) -> bool:
        return self._row("warning", component, event, message, context)

    def error(self, component: str, event: str, message: str, *, context: Any = None) -> bool:
        return self._row("error", component, event, message, context)

    def degraded(
        self, level: str, component: str, event: str, message: str, *,
        context: Any = None, dedupe_key: Any = None,
    ) -> bool:
        return self._row(level, component, event, message, context)

    def events(self, event: str) -> list[tuple[str, str, str, str, dict[str, Any]]]:
        return [row for row in self.rows if row[2] == event]


class _Backend:
    """A backend with a database whose stamp a test sets, a recording logger
    and counting readiness methods."""

    def __init__(self, root: Path) -> None:
        openphysics_dir = root / ".openphysics"
        openphysics_dir.mkdir(parents=True, exist_ok=True)
        self.paths = SimpleNamespace(
            root=root,
            db_path=openphysics_dir / "graph.db",
            daemon_path=openphysics_dir / "daemon.json",
        )
        self.logger = _Logger()
        self.invalidations = 0
        self.prewarms = 0
        self.refresh_raises = False
        with closing(sqlite3.connect(self.paths.db_path)) as conn:
            conn.execute("CREATE TABLE t (x INTEGER)")
            conn.commit()
        self.set_stamp(3)

    def set_stamp(self, value: int) -> None:
        with closing(sqlite3.connect(self.paths.db_path)) as conn:
            conn.execute(f"PRAGMA user_version = {value}")
            conn.commit()

    def invalidate_readiness_report(self) -> int:
        self.invalidations += 1
        if self.refresh_raises:
            raise RuntimeError("no readiness here")
        return self.invalidations

    def prewarm_readiness(self) -> None:
        self.prewarms += 1
        if self.refresh_raises:
            raise RuntimeError("no readiness here")


@pytest.fixture
def backend(tmp_path: Path) -> _Backend:
    return _Backend((tmp_path / "project").resolve())


def _state() -> Any:
    return _schema_migration.STATE


def _refusal(backend: Any) -> str:
    with pytest.raises(SchemaVersionMismatchError) as refused:
        server._refuse_another_schema_version(backend, "graph.get_index")
    return str(refused.value)


def _wait_until(condition: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + _BOUND_S
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail(f"{what} within {_BOUND_S:.0f} s")
        time.sleep(0.01)


def _no_attempt_thread() -> bool:
    return not any(
        thread.name == "openphysics-mcp-schema-migration" for thread in threading.enumerate()
    )


def _settled() -> None:
    _wait_until(_no_attempt_thread, "the attempt's thread did not end")


class _Child:
    def __init__(self, pid: int, status: int, stamp_after: int | None, backend: _Backend,
                 hold: threading.Event | None, wait_raises: BaseException | None) -> None:
        self.pid = pid
        self._status = status
        self._stamp_after = stamp_after
        self._backend = backend
        self._hold = hold
        self._wait_raises = wait_raises

    def wait(self) -> int:
        if self._hold is not None:
            assert self._hold.wait(_BOUND_S)
        if self._wait_raises is not None:
            raise self._wait_raises
        if self._stamp_after is not None:
            self._backend.set_stamp(self._stamp_after)
        return self._status


class _Starts:
    """The recorder in place of ``_start_migration_process``."""

    def __init__(self, backend: _Backend) -> None:
        self.backend = backend
        self.roots: list[Path] = []
        self.status = 0
        self.stamp_after: int | None = SCHEMA_VERSION
        self.hold: threading.Event | None = None
        self.raises: BaseException | None = None
        self.wait_raises: BaseException | None = None

    def __call__(self, root: Path) -> _Child:
        self.roots.append(root)
        if self.raises is not None:
            raise self.raises
        return _Child(
            4100 + len(self.roots), self.status, self.stamp_after, self.backend, self.hold,
            self.wait_raises,
        )


@pytest.fixture
def starts(
    backend: _Backend, monkeypatch: pytest.MonkeyPatch, real_migration_start: None
) -> _Starts:
    recorder = _Starts(backend)
    monkeypatch.setattr(_schema_migration, "start_migration_process", recorder)
    return recorder


def _write_record(backend: _Backend, **fields: Any) -> dict[str, Any]:
    record = {"pid": 777, "port": 1, "host": "127.0.0.1", "started_at": "2026-11-15T10:00:00Z"}
    record.update(fields)
    backend.paths.daemon_path.write_text(json.dumps(record))
    return record


# --- the engine check ----------------------------------------------------------


@pytest.mark.parametrize(
    "write",
    [
        lambda path: None,
        lambda path: path.write_text("{not json"),
        lambda path: path.write_text(json.dumps({"pid": os.getpid(), "host": "127.0.0.1"})),
        lambda path: path.write_text(json.dumps({"pid": os.getpid(), "port": True})),
        lambda path: path.write_bytes(b'{"port": 1, "host": "\xff\xfe"}'),
        lambda path: path.write_text(json.dumps([1, 2])),
    ],
    ids=["no-record", "unreadable", "no-port", "port-true", "not-utf8", "not-a-mapping"],
)
def test_no_usable_record_is_no_engine(backend: _Backend, write: Any) -> None:
    write(backend.paths.daemon_path)
    assert _schema_migration.running_engine(backend.paths) is None


def _refused_record(backend: _Backend, port: int, **fields: Any) -> dict[str, Any]:
    record = _write_record(backend, port=port, **fields)
    if "pid" not in fields:
        record.pop("pid")
        backend.paths.daemon_path.write_text(json.dumps(record))
    return record


def test_the_stand_in_yields_after_reading_its_ready_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guard the stand-in's readiness handshake."""
    real_popen = subprocess.Popen
    lines = []

    def slow_stand_in(argv, **kwargs):
        executable, flag, script, *arguments = argv
        proc = real_popen([executable, flag, f"import time; time.sleep(0.1); {script}", *arguments], **kwargs)
        stdout = proc.stdout

        def readline():
            line = stdout.readline()
            lines.append(line)
            return line

        proc.stdout = SimpleNamespace(readline=readline, close=stdout.close)
        return proc

    monkeypatch.setattr(subprocess, "Popen", slow_stand_in)
    with stand_in_process("openphysics.daemon") as engine:
        assert lines == [STAND_IN_READY + b"\n"]
        assert "openphysics.daemon" in psutil.Process(engine.pid).cmdline()


def test_a_held_closed_port_is_bound_by_nothing_else_and_refuses_a_connection() -> None:
    with closed_port() as port:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as second:
            with pytest.raises(OSError):
                second.bind(("127.0.0.1", port))
        with pytest.raises(ConnectionRefusedError):
            socket.create_connection(("127.0.0.1", port), timeout=_BOUND_S).close()


def test_a_refused_connection_with_no_pid_is_no_engine(backend: _Backend) -> None:
    with closed_port() as port:
        _refused_record(backend, port)
        assert _schema_migration.running_engine(backend.paths) is None


def test_a_refused_connection_whose_engine_process_runs_is_an_engine(backend: _Backend) -> None:
    """An engine that is stopping has closed its port and removes its record
    last."""
    with stand_in_engine(backend.paths.root) as engine, closed_port() as port:
        record = _refused_record(backend, port, pid=engine.pid, started_at=utc_now())
        assert _schema_migration.running_engine(backend.paths) == record


def test_a_refused_connection_whose_engine_process_has_ended_is_no_engine(
    backend: _Backend,
) -> None:
    with stand_in_engine(backend.paths.root) as engine:
        pass
    assert engine.returncode is not None
    with closed_port() as port:
        _refused_record(backend, port, pid=engine.pid)
        assert _schema_migration.running_engine(backend.paths) is None


def test_a_refused_connection_whose_pid_is_another_program_is_no_engine(
    backend: _Backend,
) -> None:
    with stand_in_process("openphysics.daemonless") as other, closed_port() as port:
        _refused_record(backend, port, pid=other.pid)
        assert _schema_migration.running_engine(backend.paths) is None


def test_a_refused_connection_whose_process_cannot_be_read_is_an_engine(
    backend: _Backend, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Unreadable:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def status(self) -> str:
            return psutil.STATUS_SLEEPING

        def cmdline(self) -> list[str]:
            raise psutil.AccessDenied(self.pid)

    monkeypatch.setattr(psutil, "Process", _Unreadable)
    with closed_port() as port:
        record = _refused_record(backend, port, pid=4242)
        assert _schema_migration.running_engine(backend.paths) == record


def test_an_answer_for_another_project_is_no_engine(backend: _Backend, tmp_path: Path) -> None:
    with listening(respond("200 OK", health_body(tmp_path / "another"))) as listener:
        _write_record(backend, port=listener.port)
        assert _schema_migration.running_engine(backend.paths) is None
        assert listener.accepted == 1


def test_a_record_naming_another_host_is_an_engine_and_is_not_asked(
    backend: _Backend, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A host that is neither the loopback nor every interface. The lookup
    asks through a handler of its own, so the recorder sits on
    ``urllib``'s HTTP handler."""
    asked: list[str] = []

    def recorded(_handler: Any, request: Any) -> Any:
        asked.append(request.full_url)
        raise urllib.error.URLError(OSError("recorded"))

    monkeypatch.setattr(urllib.request.HTTPHandler, "http_open", recorded)
    record = _write_record(backend, port=8765, host="192.0.2.1")

    assert _schema_migration.running_engine(backend.paths) == record
    assert asked == []


@pytest.mark.parametrize("host", [None, ""], ids=["null", "empty"])
def test_a_record_with_no_host_is_asked_on_the_loopback(backend: _Backend, host: Any) -> None:
    with listening(respond("200 OK", health_body(backend.paths.root))) as listener:
        record = _write_record(backend, port=listener.port, host=host)
        assert _schema_migration.running_engine(backend.paths) == record
        assert listener.accepted == 1


def test_a_record_naming_the_ipv6_loopback_is_asked_there(backend: _Backend) -> None:
    unusable = ipv6_loopback_unusable()
    if unusable is not None:
        pytest.skip(unusable)
    try:
        listener = Listener(respond("200 OK", health_body(backend.paths.root)), socket.AF_INET6)
    except OSError:
        pytest.skip("no IPv6 loopback on this host")
    try:
        record = _write_record(backend, port=listener.port, host="::1")
        assert _schema_migration.running_engine(backend.paths) == record
        assert listener.accepted == 1
    finally:
        listener.close()


def test_a_record_naming_the_ipv6_loopback_is_asked_at_its_bracketed_address(
    backend: _Backend, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    def recorded(_handler: Any, request: Any) -> Any:
        asked.append(request.full_url)
        raise urllib.error.URLError(OSError("recorded"))

    monkeypatch.setattr(urllib.request.HTTPHandler, "http_open", recorded)
    record = _write_record(backend, port=8765, host="::1")

    assert _schema_migration.running_engine(backend.paths) == record
    assert asked == ["http://[::1]:8765/health"]


def test_an_answer_for_this_project_is_an_engine(backend: _Backend) -> None:
    with listening(respond("200 OK", health_body(backend.paths.root))) as listener:
        record = _write_record(backend, port=listener.port)
        assert _schema_migration.running_engine(backend.paths) == record


def test_an_answer_that_does_not_come_within_the_bound_is_an_engine(
    backend: _Backend,
) -> None:
    held = threading.Event()
    try:
        with listening(hold(held)) as listener:
            record = _write_record(backend, port=listener.port)
            started = time.monotonic()
            assert _schema_migration.running_engine(backend.paths) == record
            assert time.monotonic() - started < 0.9
    finally:
        held.set()


@pytest.mark.parametrize(
    "behave_for",
    [
        lambda root: reset,
        lambda root: respond("500 Internal Server Error", health_body(root)),
        lambda root: respond("200 OK", b"<html>not json</html>"),
        lambda root: respond("200 OK", b"[1, 2, 3]"),
        lambda root: respond("200 OK", b'{"ok": true}'),
    ],
    ids=["reset", "status-500", "not-json", "json-list", "no-fields"],
)
def test_every_other_answer_is_an_engine(backend: _Backend, behave_for: Any) -> None:
    with listening(behave_for(backend.paths.root)) as listener:
        record = _write_record(backend, port=listener.port)
        assert _schema_migration.running_engine(backend.paths) == record


def _padded_to(body: bytes, size: int) -> bytes:
    return body + b" " * (size - len(body))


def test_a_body_longer_than_the_bound_is_an_engine(backend: _Backend, tmp_path: Path) -> None:
    """Another project's ``/health`` body, valid JSON, followed by blanks past the
    bound: the length decides, not the parse."""
    body = _padded_to(health_body(tmp_path / "another"), 64 * 1024 + 1)
    with listening(respond("200 OK", body)) as listener:
        record = _write_record(backend, port=listener.port)
        assert _schema_migration.running_engine(backend.paths) == record


def test_a_body_of_exactly_the_bound_is_read(backend: _Backend, tmp_path: Path) -> None:
    body = _padded_to(health_body(tmp_path / "another"), 64 * 1024)
    with listening(respond("200 OK", body)) as listener:
        _write_record(backend, port=listener.port)
        assert _schema_migration.running_engine(backend.paths) is None


def test_a_record_naming_localhost_is_asked_on_the_loopback(backend: _Backend) -> None:
    with listening(respond("200 OK", health_body(backend.paths.root))) as listener:
        record = _write_record(backend, port=listener.port, host="localhost")
        assert _schema_migration.running_engine(backend.paths) == record
        assert listener.accepted == 1


def test_a_redirect_is_not_followed(backend: _Backend) -> None:
    with listening(respond("200 OK", health_body(backend.paths.root))) as target:
        location = f"Location: http://127.0.0.1:{target.port}/health\r\n"
        with listening(respond("302 Found", b"", location)) as redirecting:
            record = _write_record(backend, port=redirecting.port)
            assert _schema_migration.running_engine(backend.paths) == record
        assert target.accepted == 0


def test_a_proxy_in_the_environment_is_not_used(
    backend: _Backend, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closed_port() as proxy_port:
        closed = f"http://127.0.0.1:{proxy_port}"
        for key in ("HTTP_PROXY", "http_proxy"):
            monkeypatch.setenv(key, closed)
        for key in ("NO_PROXY", "no_proxy"):
            monkeypatch.delenv(key, raising=False)
        with listening(respond("200 OK", health_body(backend.paths.root))) as listener:
            record = _write_record(backend, port=listener.port)
            assert _schema_migration.running_engine(backend.paths) == record
            assert listener.accepted == 1


# --- the server's function ------------------------------------------------------


def test_no_engine_starts_one_process_and_a_current_database_refreshes_readiness(
    backend: _Backend, starts: _Starts
) -> None:
    assert _refusal(backend) == _FIRST
    _settled()

    assert starts.roots == [backend.paths.root]
    [started] = backend.logger.events("schema_migration_started")
    assert started[:2] == ("info", "store")
    assert started[3] == "Started the migration of the project's database: no engine is running."
    assert started[4] == {
        "path": str(backend.paths.db_path),
        "operation": "migrate",
        "pid": 4101,
        "schema_version": 3,
        "expected_schema_version": SCHEMA_VERSION,
    }
    assert (backend.invalidations, backend.prewarms) == (1, 1)
    assert _state().phase == _schema_migration.PHASE_IDLE
    assert backend.logger.events("schema_migration_not_done") == []


def test_an_engine_found_starts_nothing_until_its_record_is_gone(
    backend: _Backend, starts: _Starts, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = _write_record(backend)
    checks: list[None] = []

    def engine(paths: Any) -> Any:
        checks.append(None)
        return record if paths.daemon_path.exists() else None

    monkeypatch.setattr(_schema_migration, "running_engine", engine)

    assert _refusal(backend) == _FIRST
    _settled()
    assert _refusal(backend) == _SECOND
    _settled()
    assert len(checks) == 2
    assert starts.roots == []

    backend.paths.daemon_path.unlink()
    assert _refusal(backend) == _FIRST
    _settled()
    assert len(checks) == 3
    assert starts.roots == [backend.paths.root]


def test_a_call_while_the_check_runs_starts_no_second_process(
    backend: _Backend, starts: _Starts, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()

    def held_check(paths: Any) -> None:
        assert release.wait(_BOUND_S)
        return None

    monkeypatch.setattr(_schema_migration, "running_engine", held_check)
    started = time.monotonic()
    assert _refusal(backend) == _FIRST
    assert _refusal(backend) == _FIRST
    assert time.monotonic() - started < 2
    assert _state().phase == _schema_migration.PHASE_CHECKING
    release.set()
    _settled()
    assert len(starts.roots) == 1


def test_an_engine_that_a_check_finds_gone_is_forgotten_though_its_record_stays(
    backend: _Backend, starts: _Starts, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine died and left its record: the check finds none, the migration
    starts, and the refusals meanwhile are the first sentence."""
    record = _write_record(backend)
    answers = iter([record])
    monkeypatch.setattr(_schema_migration, "running_engine", lambda paths: next(answers, None))
    starts.hold = threading.Event()

    assert _refusal(backend) == _FIRST
    _settled()
    assert _refusal(backend) == _SECOND
    _wait_until(
        lambda: _state().phase == _schema_migration.PHASE_MIGRATING, "the child was not started"
    )
    assert backend.paths.daemon_path.exists()
    assert _refusal(backend) == _FIRST
    starts.hold.set()
    _settled()
    assert len(starts.roots) == 1


def test_two_calls_released_together_from_two_threads_start_one_process(
    backend: _Backend, starts: _Starts, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    monkeypatch.setattr(
        _schema_migration, "running_engine", lambda paths: release.wait(_BOUND_S) and None
    )
    together = threading.Barrier(2)
    answers: list[str] = []

    def call() -> None:
        together.wait(_BOUND_S)
        try:
            server._refuse_another_schema_version(backend, "graph.get_index")
        except SchemaVersionMismatchError as exc:
            answers.append(str(exc))

    callers = [threading.Thread(target=call, daemon=True) for _ in range(2)]
    try:
        for caller in callers:
            caller.start()
        for caller in callers:
            caller.join(_BOUND_S)
        assert answers == [_FIRST, _FIRST]
        assert _state().phase == _schema_migration.PHASE_CHECKING
    finally:
        release.set()
    _settled()
    assert len(starts.roots) == 1


def test_a_stamp_current_between_the_check_and_the_start_starts_nothing(
    backend: _Backend, starts: _Starts, monkeypatch: pytest.MonkeyPatch
) -> None:
    def migrated_meanwhile(paths: Any) -> None:
        backend.set_stamp(SCHEMA_VERSION)
        return None

    monkeypatch.setattr(_schema_migration, "running_engine", migrated_meanwhile)
    assert _refusal(backend) == _FIRST
    _settled()
    assert starts.roots == []
    assert _state().phase == _schema_migration.PHASE_IDLE
    assert backend.logger.events("schema_migration_started") == []

    monkeypatch.setattr(_schema_migration, "running_engine", lambda paths: None)
    backend.set_stamp(3)
    assert _refusal(backend) == _FIRST
    _settled()
    assert len(starts.roots) == 1


def test_a_start_that_raises_is_not_succeeded(backend: _Backend, starts: _Starts) -> None:
    starts.raises = OSError(8, "Exec format error")
    assert _refusal(backend) == _FIRST
    _settled()

    assert _state().phase == _schema_migration.PHASE_NOT_SUCCEEDED
    [row] = backend.logger.events("schema_migration_not_done")
    assert row[:2] == ("error", "store")
    assert row[3] == (
        "The migration this server started did not bring the database to this "
        "build's schema version."
    )
    assert row[4]["pid"] is None and row[4]["status"] is None
    assert row[4]["exception_type"] == "OSError"
    assert row[4]["schema_version"] == 3
    assert backend.logger.events("schema_migration_started") == []
    assert _refusal(backend) == _THIRD
    _settled()
    assert len(starts.roots) == 1


@pytest.mark.parametrize("status", [1, -9, 0])
def test_a_child_that_leaves_the_database_older_is_not_succeeded(
    backend: _Backend, starts: _Starts, status: int
) -> None:
    starts.status = status
    starts.stamp_after = None
    assert _refusal(backend) == _FIRST
    _settled()

    assert _state().phase == _schema_migration.PHASE_NOT_SUCCEEDED
    [row] = backend.logger.events("schema_migration_not_done")
    assert row[4]["status"] == status
    assert row[4]["pid"] == 4101
    assert "exception_type" not in row[4]
    assert (backend.invalidations, backend.prewarms) == (0, 0)
    assert _refusal(backend) == _THIRD
    _settled()
    assert len(starts.roots) == 1


def test_a_current_database_after_the_child_is_success_whatever_its_status(
    backend: _Backend, starts: _Starts
) -> None:
    starts.status = 7
    assert _refusal(backend) == _FIRST
    _settled()
    assert _state().phase == _schema_migration.PHASE_IDLE
    assert (backend.invalidations, backend.prewarms) == (1, 1)
    assert backend.logger.events("schema_migration_not_done") == []


def test_an_exception_after_the_start_leaves_the_phase_not_succeeded(
    backend: _Backend, starts: _Starts
) -> None:
    starts.wait_raises = OSError(10, "No child processes")
    assert _refusal(backend) == _FIRST
    _settled()
    assert _state().phase == _schema_migration.PHASE_NOT_SUCCEEDED
    assert _refusal(backend) == _THIRD
    _settled()
    assert len(starts.roots) == 1


def test_an_exception_in_the_engine_check_leaves_the_phase_idle(
    backend: _Backend, starts: _Starts, monkeypatch: pytest.MonkeyPatch
) -> None:
    def raises(paths: Any) -> None:
        raise ValueError("a defect")

    monkeypatch.setattr(_schema_migration, "running_engine", raises)
    assert _refusal(backend) == _FIRST
    _settled()
    assert _state().phase == _schema_migration.PHASE_IDLE
    assert starts.roots == []


class _UnstartableThread(threading.Thread):
    def start(self) -> None:
        raise RuntimeError("can't start new thread")


def test_a_thread_that_cannot_be_started_leaves_the_phase_idle(
    backend: _Backend, starts: _Starts, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patched:
        patched.setattr(
            _schema_migration, "threading", SimpleNamespace(Thread=_UnstartableThread)
        )
        assert _refusal(backend) == _FIRST
    assert _state().phase == _schema_migration.PHASE_IDLE

    assert _refusal(backend) == _FIRST
    _settled()
    assert len(starts.roots) == 1


def test_a_readiness_method_that_raises_after_a_migration_changes_nothing(
    backend: _Backend, starts: _Starts
) -> None:
    backend.refresh_raises = True
    assert _refusal(backend) == _FIRST
    _settled()
    assert _state().phase == _schema_migration.PHASE_IDLE
    assert backend.logger.events("schema_migration_not_done") == []
    assert (backend.invalidations, backend.prewarms) == (1, 1)


def test_the_gate_waits_for_nothing(
    backend: _Backend, starts: _Starts, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    monkeypatch.setattr(
        _schema_migration, "running_engine", lambda paths: release.wait(_BOUND_S) and None
    )
    try:
        started = time.monotonic()
        assert _refusal(backend) == _FIRST
        assert time.monotonic() - started < 2
        assert starts.roots == []
    finally:
        release.set()
    _settled()


@pytest.mark.parametrize(
    "prepare",
    [
        lambda b: b.set_stamp(SCHEMA_VERSION + 1),
        lambda b: b.set_stamp(0),
        lambda b: b.paths.db_path.unlink(),
        lambda b: b.paths.db_path.write_bytes(b"this is not an SQLite database " * 40),
    ],
    ids=["higher", "zero", "missing", "no-database"],
)
def test_no_other_stamp_calls_the_function(
    backend: _Backend, migration_starts: list[Any], prepare: Any
) -> None:
    prepare(backend)
    try:
        server._refuse_another_schema_version(backend, "graph.get_index")
    except SchemaVersionMismatchError:
        pass
    assert migration_starts == []


def test_a_negative_stamp_refuses_the_call_without_starting_migration(
    backend: _Backend, migration_starts: list[Any]
) -> None:
    backend.set_stamp(-1)
    with pytest.raises(SchemaVersionMismatchError) as refusal:
        server._refuse_another_schema_version(backend, "graph.get_index")
    assert refusal.value.stamped == -1
    assert migration_starts == []


class _Options:
    """The recorder in place of ``subprocess.Popen`` for the detached start."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, argv: list[str], **options: Any) -> str:
        self.calls.append((argv, options))
        return "started"


def _detached_start(
    monkeypatch: pytest.MonkeyPatch, os_name: str, **flags: int
) -> tuple[list[str], dict[str, Any]]:
    popen = _Options()
    monkeypatch.setattr(_schema_migration, "os", SimpleNamespace(name=os_name))
    monkeypatch.setattr(
        _schema_migration,
        "subprocess",
        SimpleNamespace(Popen=popen, DEVNULL=subprocess.DEVNULL, **flags),
    )
    assert _schema_migration.start_migration_process(Path("/project")) == "started"
    [call] = popen.calls
    return call


def test_the_detached_start_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    argv, options = _detached_start(
        monkeypatch, "nt", DETACHED_PROCESS=0x8, CREATE_NEW_PROCESS_GROUP=0x200
    )
    assert argv == [
        sys.executable, "-P", "-m", "openphysics.daemon", "--project-root", "/project", "--migrate",
    ]
    assert options == {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        "creationflags": 0x8 | 0x200,
    }


def test_the_detached_start_on_posix(monkeypatch: pytest.MonkeyPatch) -> None:
    _, options = _detached_start(monkeypatch, "posix")
    assert options == {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        "start_new_session": True,
    }


def test_a_backend_with_no_database_calls_the_function_zero_times(
    migration_starts: list[Any],
) -> None:
    server._refuse_another_schema_version(SimpleNamespace(paths=SimpleNamespace()), "x")
    assert migration_starts == []


# --- the gate's sentences and its refresh ----------------------------------------


def test_each_sentence_for_its_state(backend: _Backend, migration_starts: list[Any]) -> None:
    assert _refusal(backend) == _FIRST

    record = _write_record(backend)
    _state().engine = (record["pid"], record["started_at"])
    assert _refusal(backend) == _SECOND
    _state().phase = _schema_migration.PHASE_CHECKING
    assert _refusal(backend) == _SECOND

    _state().phase = _schema_migration.PHASE_NOT_SUCCEEDED
    assert _refusal(backend) == _THIRD
    assert len(migration_starts) == 4


def test_a_record_removed_or_replaced_is_the_first_sentence(
    backend: _Backend, migration_starts: list[Any]
) -> None:
    record = _write_record(backend)
    _state().engine = (record["pid"], record["started_at"])
    _write_record(backend, started_at="2026-11-15T11:00:00Z")
    assert _refusal(backend) == _FIRST
    _write_record(backend, pid=778)
    assert _refusal(backend) == _FIRST
    backend.paths.daemon_path.unlink()
    assert _refusal(backend) == _FIRST


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="unprivileged POSIX permissions")
def test_an_inaccessible_record_names_the_path_and_reason(backend: _Backend, starts: _Starts):
    _write_record(backend)
    path = backend.paths.daemon_path
    path.chmod(0)
    try:
        message = _refusal(backend)
        _settled()
        assert str(path) in message and os.strerror(errno.EACCES) in message
        assert "restore access" in message and starts.roots == []
        assert _refusal(backend) == message
        _settled()
    finally:
        path.chmod(0o600)
    path.unlink()
    assert _refusal(backend) == _FIRST
    _settled()
    assert starts.roots == [backend.paths.root]


def test_a_record_read_that_raises_leaves_the_refusal(
    backend: _Backend, migration_starts: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _state().engine = (777, "2026-11-15T10:00:00Z")

    def raises(path: Any) -> None:
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    monkeypatch.setattr(daemon_runtime, "read_daemon_lock_or_raise", raises)
    assert _refusal(backend) == _FIRST


def test_a_function_that_raises_leaves_the_refusal(
    backend: _Backend, monkeypatch: pytest.MonkeyPatch
) -> None:
    def raises(given: Any) -> None:
        raise RuntimeError("a defect")

    monkeypatch.setattr(_schema_migration, "start_schema_migration", raises)
    assert _refusal(backend) == _FIRST


@pytest.mark.parametrize(
    ("situation", "sentence"),
    [
        (SchemaVersionMismatchError.UPDATING, _FIRST),
        (SchemaVersionMismatchError.ENGINE_RUNNING, _SECOND),
        (SchemaVersionMismatchError.NOT_UPDATED, _THIRD),
    ],
)
def test_the_error_copied_and_pickled_keeps_its_sentence(situation: str, sentence: str) -> None:
    error = SchemaVersionMismatchError(3, SCHEMA_VERSION, situation)
    assert str(error) == sentence
    assert str(copy.copy(error)) == sentence
    assert str(pickle.loads(pickle.dumps(error))) == sentence


def test_the_error_of_two_values_is_the_first_sentence() -> None:
    assert str(SchemaVersionMismatchError(3, SCHEMA_VERSION)) == _FIRST


def _current_call(backend: _Backend) -> None:
    server._refuse_another_schema_version(backend, "graph.get_index")


def test_a_lower_stamp_then_a_current_one_refreshes_readiness_once(
    backend: _Backend, migration_starts: list[Any]
) -> None:
    _refusal(backend)
    backend.set_stamp(SCHEMA_VERSION)
    _current_call(backend)
    _current_call(backend)
    assert (backend.invalidations, backend.prewarms) == (1, 1)


def test_a_server_that_never_saw_a_lower_stamp_leaves_readiness_alone(
    backend: _Backend, migration_starts: list[Any]
) -> None:
    backend.set_stamp(SCHEMA_VERSION)
    _current_call(backend)
    _current_call(backend)
    assert (backend.invalidations, backend.prewarms) == (0, 0)
    _schema_migration.note_schema_stamp(backend)
    _current_call(backend)
    assert (backend.invalidations, backend.prewarms) == (0, 0)
    assert not _state().lower_seen


def test_the_read_main_makes_marks_a_lower_stamp(backend: _Backend) -> None:
    _schema_migration.note_schema_stamp(backend)
    backend.set_stamp(SCHEMA_VERSION)
    _current_call(backend)
    _current_call(backend)
    assert (backend.invalidations, backend.prewarms) == (1, 1)


def test_a_read_that_yields_no_stamp_leaves_the_mark(
    backend: _Backend, migration_starts: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _refusal(backend)
    real = server.stamped_schema_version
    monkeypatch.setattr(server, "stamped_schema_version", lambda path: None)
    with pytest.raises(SchemaVersionMismatchError) as unreadable:
        _current_call(backend)
    assert unreadable.value.stamped is None
    monkeypatch.setattr(server, "stamped_schema_version", real)
    backend.set_stamp(0)
    with pytest.raises(SchemaVersionMismatchError) as unstamped:
        _current_call(backend)
    assert unstamped.value.stamped == 0
    backend.set_stamp(SCHEMA_VERSION)
    _current_call(backend)
    assert (backend.invalidations, backend.prewarms) == (1, 1)


def test_main_reads_the_stamp_before_the_prewarm(
    backend: _Backend, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []

    class _Server:
        def run(self) -> None:
            order.append("run")

    real_note = _schema_migration.note_schema_stamp
    monkeypatch.setattr(server, "BackendService", lambda *a, **k: backend)
    monkeypatch.setattr(server, "create_mcp_server", lambda service=None: _Server())
    monkeypatch.setattr(server, "_post_startup_handshake", lambda backend: None)
    monkeypatch.setattr(server, "_start_parent_watchdog", lambda parent_pid, backend: None)
    monkeypatch.setattr(server, "_resolve_harness_version", lambda backend: None)
    monkeypatch.setattr(
        _schema_migration, "note_schema_stamp", lambda b: (order.append("stamp"), real_note(b))
    )
    monkeypatch.setattr(server, "_prewarm_readiness", lambda b: order.append("prewarm"))
    monkeypatch.setattr(server, "_log_self_exit", lambda *a, **k: None)

    assert server.main(["--project-root", str(backend.paths.root)]) == 0
    assert order == ["stamp", "prewarm", "run"]
    assert _state().lower_seen


def test_a_later_lower_stamp_starts_a_new_attempt(
    backend: _Backend, migration_starts: list[Any]
) -> None:
    _refusal(backend)
    _state().phase = _schema_migration.PHASE_NOT_SUCCEEDED
    _state().engine = (1, "x")
    backend.set_stamp(SCHEMA_VERSION)
    _current_call(backend)
    assert _state().phase == _schema_migration.PHASE_IDLE
    assert _state().engine is None

    backend.set_stamp(3)
    assert _refusal(backend) == _FIRST
    assert len(migration_starts) == 2


def test_a_thread_that_ends_after_the_gate_has_forgotten_changes_nothing(
    backend: _Backend, starts: _Starts
) -> None:
    starts.hold = threading.Event()
    starts.status = 1
    starts.stamp_after = None
    assert _refusal(backend) == _FIRST
    _wait_until(lambda: _state().phase == _schema_migration.PHASE_MIGRATING, "the child was not started")

    backend.set_stamp(SCHEMA_VERSION)
    _current_call(backend)
    backend.set_stamp(3)
    starts.hold.set()
    _settled()

    assert _state().phase == _schema_migration.PHASE_IDLE
    assert _refusal(backend) == _FIRST
    _settled()
    assert len(starts.roots) == 2


def test_a_readiness_method_that_raises_leaves_the_call_served(
    backend: _Backend, migration_starts: list[Any]
) -> None:
    backend.refresh_raises = True
    _refusal(backend)
    backend.set_stamp(SCHEMA_VERSION)
    _current_call(backend)
    assert (backend.invalidations, backend.prewarms) == (1, 1)
