"""The MCP server has an older database migrated where no engine is running.

Real ``python -m openphysics.mcp.server`` processes over pipes, in the
environment of the process-exit tests, on a project whose database is at
schema version 3. With no engine running, the first tool call is refused and
the server starts the engine's start-up migration as a process of its own,
detached: in a session of its own, with the null device on its standard
streams and no pipe or socket of the server's. With a stand-in engine answering ``/health`` for the project, the
server starts nothing and says that an engine is running. A migration that
fails leaves the third sentence and no second attempt. A server ended while
its migration waits leaves the migration to finish.

The migration lock is what keeps two runs of the chain apart: two migration
processes, one held inside the chain by a test entry point that replaces the
v3 to v4 step by a wait on a file, run the chain once, and a holder that is
killed leaves the lock to the one that waits. ``--migrate`` run as a process
migrates the database and writes nothing on standard output.

Every migration process a test starts, or that a server starts for it, is
ended by its process id in a ``finally``.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import psutil
import pytest

from openphysics.logging import read_log_records
from openphysics.oscompat import FileLock
from openphysics.project import ProjectPaths
from openphysics.store.migration import SCHEMA_VERSION
from tests.integration.server.server_process import Session, StandInEngine, _child_env
from tests.integration.server.v3_project import make_v3_project, stamp

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="POSIX sessions, /proc and shell stand-ins"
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
#: How long a test waits for another process to reach a point.
_BOUND_S = 90.0


@pytest.fixture
def v3_root(project_root: Path, tmp_path: Path, hermetic_identity_env: None) -> Path:
    return make_v3_project(project_root, tmp_path / "stand-ins")


@pytest.fixture
def orphan_root(project_root: Path, tmp_path: Path, hermetic_identity_env: None) -> Path:
    return make_v3_project(project_root, tmp_path / "stand-ins", orphan=True)


def _events(root: Path, event: str) -> list[dict[str, Any]]:
    return [r for r in read_log_records(ProjectPaths(root)) if r["event"] == event]


def _poll(condition: Callable[[], Any], what: str, bound: float = _BOUND_S) -> Any:
    deadline = time.monotonic() + bound
    while True:
        value = condition()
        if value:
            return value
        if time.monotonic() > deadline:
            pytest.fail(f"{what} within {bound:.0f} s")
        time.sleep(0.05)


def _alive(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def _kill(pid: int) -> None:
    try:
        psutil.Process(pid).kill()
    except psutil.NoSuchProcess:
        pass


def _migration_children(server_pid: int) -> list[psutil.Process]:
    try:
        children = psutil.Process(server_pid).children(recursive=True)
    except psutil.NoSuchProcess:
        return []
    found = []
    for child in children:
        try:
            if "--migrate" in child.cmdline():
                found.append(child)
        except psutil.Error:
            continue
    return found


class _Server:
    """A server process, its session, and every migration process it was seen
    to start, each ended by its process id."""

    def __init__(self, root: Path, stderr_path: Path, *, own_session: bool = False) -> None:
        self._stderr = stderr_path.open("wb")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "openphysics.mcp.server", "--project-root", str(root)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._stderr,
            env=_child_env(),
            cwd=root,
            start_new_session=own_session,
        )
        self.migrations: set[int] = set()
        try:
            self.session = Session(self.proc)
            self.session.initialize()
        except BaseException:
            self.close()
            raise

    def call(self, name: str = "graph.get_index", arguments: Any = None) -> tuple[bool, str]:
        return self.session.call(name, arguments)

    def refusal(self) -> str:
        refused, text = self.call()
        assert refused, text
        prefix = "Error executing tool graph.get_index: "
        assert text.startswith(prefix), text
        return text.removeprefix(prefix)

    def migration_child(self, *, while_waiting: Callable[[], Any] | None = None) -> psutil.Process:
        def found() -> psutil.Process | None:
            children = _migration_children(self.proc.pid)
            for child in children:
                self.migrations.add(child.pid)
            if not children and while_waiting is not None:
                while_waiting()
            return children[0] if children else None

        return _poll(found, "the server started no migration process")

    def close(self) -> None:
        try:
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait()
        finally:
            self._stderr.close()
            for pid in self.migrations:
                _kill(pid)


@contextmanager
def _server(root: Path, tmp_path: Path, **options: Any) -> Iterator[_Server]:
    server = _Server(root, tmp_path / "server-stderr.log", **options)
    try:
        yield server
    finally:
        server.close()


def _null_device_streams(pid: int) -> list[str]:
    return [os.readlink(f"/proc/{pid}/fd/{fd}") for fd in (0, 1, 2)]


def _descriptor_targets(pid: int) -> list[str]:
    """What each descriptor the process holds names. One that closes between
    the listing and the read of its link is passed over: a descriptor that
    closed is no pipe or socket the process holds."""
    targets = []
    for entry in Path(f"/proc/{pid}/fd").iterdir():
        try:
            targets.append(os.readlink(entry))
        except FileNotFoundError:
            continue
    return targets


def test_with_no_engine_the_first_call_starts_the_migration_and_later_calls_are_served(
    v3_root: Path, tmp_path: Path
) -> None:
    paths = ProjectPaths(v3_root)
    with _server(v3_root, tmp_path) as server:
        with FileLock(paths.migration_lock_path, timeout_seconds=5).acquire():
            assert server.refusal() == _FIRST
            child = server.migration_child()
            assert _null_device_streams(child.pid) == [os.devnull] * 3
            held = _descriptor_targets(child.pid)
            assert not [t for t in held if t.startswith(("pipe:", "socket:"))], held
            assert os.getsid(child.pid) == child.pid
            assert os.getsid(child.pid) != os.getsid(server.proc.pid)
            _poll(lambda: _events(v3_root, "schema_migration_waiting"), "the migration did not wait")
            assert stamp(paths.db_path) == 3
        _poll(lambda: not _alive(child.pid), "the migration process did not end")

        assert stamp(paths.db_path) == SCHEMA_VERSION
        refused, text = server.call()
        assert not refused, text

        def readiness_is_current() -> bool:
            refused, text = server.call("workflow.get_readiness")
            assert not refused, text
            return "graph.db schema version" not in text

        _poll(readiness_is_current, "readiness still reported the old schema version")

    [started] = _events(v3_root, "schema_migration_started")
    assert started["process"] == "mcp"
    assert started["context"]["pid"] == child.pid
    assert started["context"]["schema_version"] == 3
    [migrated] = _events(v3_root, "schema_migrated")
    assert migrated["context"]["pid"] == child.pid
    assert migrated["process"] == "daemon"


def test_with_an_engine_running_nothing_is_started_until_it_is_gone(
    v3_root: Path, tmp_path: Path
) -> None:
    """Guard migration across shutdown while an engine check may still be active."""
    paths = ProjectPaths(v3_root)
    engine = StandInEngine(v3_root).start()
    try:
        with _server(v3_root, tmp_path) as server:
            assert server.refusal() == _FIRST
            _poll(lambda: server.refusal() == _SECOND, "the server did not find the engine")
            assert server.refusal() == _SECOND
            assert _migration_children(server.proc.pid) == []
            assert stamp(paths.db_path) == 3

            engine.stop()
            with FileLock(paths.migration_lock_path, timeout_seconds=5).acquire():
                assert server.refusal() == _FIRST
                child = server.migration_child(while_waiting=server.refusal)
            _poll(lambda: not _alive(child.pid), "the migration process did not end")
            assert stamp(paths.db_path) == SCHEMA_VERSION
            refused, text = server.call()
            assert not refused, text
    finally:
        engine.stop()
    assert len(_events(v3_root, "schema_migration_started")) == 1


def test_a_migration_that_fails_leaves_the_third_sentence_and_no_second_attempt(
    orphan_root: Path, tmp_path: Path
) -> None:
    with _server(orphan_root, tmp_path) as server:
        assert server.refusal() == _FIRST
        child = server.migration_child()
        _poll(lambda: not _alive(child.pid), "the migration process did not end")
        _poll(lambda: _events(orphan_root, "schema_migration_not_done"), "no not-done row")

        assert server.refusal() == _THIRD
        assert server.refusal() == _THIRD
        assert _migration_children(server.proc.pid) == []

    [not_done] = _events(orphan_root, "schema_migration_not_done")
    assert not_done["level"] == "error"
    assert not_done["context"]["pid"] == child.pid
    assert not_done["context"]["status"] == 1
    assert len(_events(orphan_root, "schema_migration_started")) == 1
    assert len(_events(orphan_root, "schema_migration_failed")) == 1
    assert stamp(ProjectPaths(orphan_root).db_path) == 3


def test_a_server_ended_while_its_migration_waits_leaves_it_to_finish(
    v3_root: Path, tmp_path: Path
) -> None:
    paths = ProjectPaths(v3_root)
    child_pid: int | None = None
    with _server(v3_root, tmp_path, own_session=True) as server:
        try:
            with FileLock(paths.migration_lock_path, timeout_seconds=5).acquire():
                assert server.refusal() == _FIRST
                child = server.migration_child()
                child_pid = child.pid
                _poll(
                    lambda: _events(v3_root, "schema_migration_waiting"),
                    "the migration did not wait",
                )
                os.killpg(server.proc.pid, signal.SIGKILL)
                server.proc.wait(30)
                assert _alive(child_pid)
            _poll(lambda: not _alive(child_pid), "the migration process did not end")
            assert stamp(paths.db_path) == SCHEMA_VERSION
        finally:
            if child_pid is not None:
                _kill(child_pid)


#: Runs ``daemon.main`` with the v3 to v4 step replaced: the replacement notes
#: each run in a count file and marks that it is inside the chain, then waits
#: until a release file exists before it runs the real step.
_HELD_ENTRY_POINT = """
import sys, time
from pathlib import Path
from openphysics.store import migrations
inside, release, count = (Path(arg) for arg in sys.argv[1:4])
real = migrations.MIGRATORS[3]

def held(conn):
    with count.open("a") as handle:
        handle.write("step\\n")
    inside.touch()
    deadline = time.monotonic() + 120
    while not release.exists():
        if time.monotonic() > deadline:
            raise RuntimeError("the held step was never released")
        time.sleep(0.02)
    real(conn)

migrations.MIGRATORS[3] = held
from openphysics import daemon
raise SystemExit(daemon.main(sys.argv[4:]))
"""


class _Migrations:
    """Migration processes started through the held entry point, each ended
    by its process id."""

    def __init__(self, root: Path, files: Path) -> None:
        self.root = root
        self.files = files
        files.mkdir(parents=True, exist_ok=True)
        self.count = files / "steps"
        self.release = files / "release"
        self.procs: list[subprocess.Popen[bytes]] = []

    def start(self, name: str) -> tuple[subprocess.Popen[bytes], Path]:
        inside = self.files / f"{name}-inside"
        proc = subprocess.Popen(
            [
                sys.executable,
                "-c",
                _HELD_ENTRY_POINT,
                str(inside),
                str(self.release),
                str(self.count),
                "--project-root",
                str(self.root),
                "--migrate",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            env=_child_env(),
        )
        self.procs.append(proc)
        return proc, inside

    def steps(self) -> int:
        return len(self.count.read_text().splitlines()) if self.count.exists() else 0

    def close(self) -> None:
        for proc in self.procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


@pytest.fixture
def migrations(v3_root: Path, tmp_path: Path) -> Iterator[_Migrations]:
    started = _Migrations(v3_root, tmp_path / "held")
    try:
        yield started
    finally:
        started.close()


def test_two_migration_processes_run_the_chain_once(
    v3_root: Path, migrations: _Migrations
) -> None:
    holder, inside = migrations.start("holder")
    _poll(inside.exists, "the holder did not reach the chain")
    waiter, _ = migrations.start("waiter")
    _poll(lambda: _events(v3_root, "schema_migration_waiting"), "the second did not wait")
    migrations.release.touch()

    assert holder.wait(_BOUND_S) == 0
    _, waiter_err = waiter.communicate(timeout=_BOUND_S)
    assert waiter.returncode == 0
    assert waiter_err.decode() == (
        "Waiting for another process to finish migrating the project's database.\n"
    )
    assert migrations.steps() == 1
    [migrated] = _events(v3_root, "schema_migrated")
    assert migrated["context"]["pid"] == holder.pid
    assert stamp(ProjectPaths(v3_root).db_path) == SCHEMA_VERSION


def test_a_holder_that_is_killed_leaves_the_lock_to_the_one_that_waits(
    v3_root: Path, migrations: _Migrations
) -> None:
    holder, inside = migrations.start("holder")
    _poll(inside.exists, "the holder did not reach the chain")
    waiter, _ = migrations.start("waiter")
    _poll(lambda: _events(v3_root, "schema_migration_waiting"), "the second did not wait")
    holder.kill()
    holder.wait(_BOUND_S)
    migrations.release.touch()

    waiter.communicate(timeout=_BOUND_S)
    assert waiter.returncode == 0
    assert migrations.steps() == 2
    [migrated] = _events(v3_root, "schema_migrated")
    assert migrated["context"]["pid"] == waiter.pid
    assert stamp(ProjectPaths(v3_root).db_path) == SCHEMA_VERSION


def test_the_migration_process_migrates_and_writes_nothing_on_standard_output(
    v3_root: Path,
) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "openphysics.daemon", "--project-root", str(v3_root), "--migrate"],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        env=_child_env(),
        timeout=120,
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert result.stdout == b""
    assert stamp(v3_root / ".openphysics" / "graph.db") == SCHEMA_VERSION
    assert not (v3_root / ".openphysics" / "daemon.json").exists()
    assert len(_events(v3_root, "schema_migrated")) == 1
