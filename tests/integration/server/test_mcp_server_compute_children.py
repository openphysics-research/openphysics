"""A compute kernel the MCP server started does not outlive the server.

Each server test drives a real ``python -m openphysics.mcp.server`` over pipes
against an initialized project whose Maple capability runs in ``script`` mode
with an inert stand-in: a script that records its process id, starts a child
of its own that records its id, and sleeps past its 16 s backstop. A
``cap.maple.evaluate`` call over the stdio session keeps one stand-in busy; a
standing kernel pool keeps two more waiting. The server is then ended by one of
its routes, and every recorded process must be gone within the exit margin,
with one ``mcp_server_stopped`` line naming the route.

The deadline tests run a smaller child that sets ``_EXIT_DEADLINE_S`` to one
second, starts a stand-in through the registry and takes one route with a
stream or the log's lock made to block, as ``_EXIT_PATH_PROBE`` does in the
process-exit tests.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import IO, Any

import psutil
import pytest
from test_mcp_server_process_exit import (
    _EXIT_MARGIN_S,
    _LOADED_HOST_ALLOWANCE_S,
    _STARTUP_BOUND_S,
    _child_env,
    _initialize_line,
)

from openphysics.logging import read_log_records
from openphysics.mcp import server
from openphysics.oscompat import FileLock
from openphysics.project import ProjectPaths
from openphysics.service import BackendService

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="POSIX signals, re-parenting and shell stand-ins"
)

#: How long the stand-ins of one session may take to appear once the
#: evaluation has been sent.
_KERNELS_BOUND_S = 30.0
#: The deadline the deadline tests' child arms, and the bound on its exit.
_SHORT_DEADLINE_S = 1.0
_SHORT_DEADLINE_BOUND_S = _SHORT_DEADLINE_S + _LOADED_HOST_ALLOWANCE_S


# --------------------------------------------------------------------------- #
# The project, the stand-in, the session                                       #
# --------------------------------------------------------------------------- #


class _Kernels:
    """The stand-in kernel and the ids it records."""

    def __init__(self, root: Path) -> None:
        self.records = root / "kernel-records"
        self.records.mkdir()
        self.script = root / "standin-cmaple"
        sleep = shutil.which("sleep") or "/bin/sleep"
        self.script.write_text(
            "#!/bin/sh\n"
            f': > "{self.records}/kernel-$$"\n'
            f"{sleep} 300 &\n"
            f': > "{self.records}/child-$!"\n'
            f"exec {sleep} 60\n"
        )
        self.script.chmod(0o755)

    def pids(self, kind: str) -> list[int]:
        return sorted(int(path.name.split("-", 1)[1]) for path in self.records.glob(f"{kind}-*"))

    def all_pids(self) -> list[int]:
        return [*self.pids("kernel"), *self.pids("child")]

    def wait_for(self, kernels: int, bound: float = _KERNELS_BOUND_S) -> None:
        deadline = time.monotonic() + bound
        while len(self.pids("kernel")) < kernels or len(self.pids("child")) < kernels:
            if time.monotonic() > deadline:
                pytest.fail(
                    f"{kernels} stand-in kernels did not start within {bound:.0f} s: "
                    f"{self.pids('kernel')} {self.pids('child')}"
                )
            time.sleep(0.05)
        # A refill the pool started at the same moment lands here as well.
        time.sleep(0.3)

    def assert_gone(self, bound: float) -> None:
        deadline = time.monotonic() + bound
        while True:
            alive = [pid for pid in self.all_pids() if not _gone(pid)]
            if not alive:
                return
            if time.monotonic() > deadline:
                pytest.fail(f"stand-in processes outlived the server: {alive}")
            time.sleep(0.05)

    def kill_leftovers(self) -> None:
        for pid in self.all_pids():
            if not _gone(pid):
                try:
                    psutil.Process(pid).kill()
                except psutil.NoSuchProcess:
                    pass


def _gone(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def _configure(project_root: Path, kernels: _Kernels, *, pool: bool) -> None:
    path = project_root / ".openphysics" / "config.json"
    config = json.loads(path.read_text())
    capabilities = config.setdefault("capabilities", {})
    capabilities.setdefault("mathematica", {})["enabled"] = False
    maple = capabilities.setdefault("maple", {})
    maple.update(
        {
            "enabled": True,
            "operating_mode": "script",
            "maple_command": [str(kernels.script)],
            # The wall-time backstop is the bound plus 15 s: 16 s.
            "timeout_seconds": 1,
            "ram_limit_mb": 0,
            "kernel_pool": {"enabled": pool, "always_on": pool, "count": 2},
        }
    )
    path.write_text(json.dumps(config, indent=2))


@pytest.fixture
def project(project_root: Path, hermetic_identity_env: None) -> Path:
    BackendService(project_root).initialize_project()
    return project_root


@pytest.fixture
def kernels(tmp_path: Path) -> Iterator[_Kernels]:
    standins = _Kernels(tmp_path)
    try:
        yield standins
    finally:
        standins.kill_leftovers()


def _stop_lines(project_root: Path) -> list[dict[str, Any]]:
    paths = ProjectPaths(project_root)
    if not paths.log_path.exists():
        return []
    return [
        record["context"]
        for record in read_log_records(paths)
        if record.get("event") == "mcp_server_stopped"
    ]


def _server_args(project_root: Path) -> list[str]:
    return ["--project-root", str(project_root)]


def _module_command(project_root: Path) -> list[str]:
    return [sys.executable, "-m", "openphysics.mcp.server", *_server_args(project_root)]


def _wrapped_command(wrapper: str, *args: str) -> list[str]:
    return [sys.executable, "-c", wrapper, *args]


_RUN_THE_SERVER = """
sys.argv = ["openphysics.mcp.server", *sys.argv[{first}:]]
runpy.run_module("openphysics.mcp.server", run_name="__main__", alter_sys=True)
"""


class _Session:
    """A JSON-RPC session over the server's stdin and stdout descriptors."""

    def __init__(self, stdin: IO[bytes] | int, stdout: IO[bytes] | int) -> None:
        self._stdin = stdin
        self._lines: queue.Queue[bytes] = queue.Queue()
        reader = stdout if not isinstance(stdout, int) else os.fdopen(stdout, "rb")
        threading.Thread(target=self._read, args=(reader,), daemon=True).start()

    def _read(self, stream: IO[bytes]) -> None:
        for line in iter(stream.readline, b""):
            self._lines.put(line)

    def send(self, message: dict[str, Any] | bytes) -> None:
        data = message if isinstance(message, bytes) else (json.dumps(message) + "\n").encode()
        if isinstance(self._stdin, int):
            os.write(self._stdin, data)
        else:
            self._stdin.write(data)
            self._stdin.flush()

    def answer(self, request_id: int, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                pytest.fail(f"no answer to request {request_id} within {timeout:.0f} s")
            try:
                line = self._lines.get(timeout=remaining)
            except queue.Empty:
                continue
            message = json.loads(line)
            if message.get("id") == request_id:
                return message

    def initialize(self) -> None:
        self.send(_initialize_line())
        answer = self.answer(1, _STARTUP_BOUND_S)
        assert "result" in answer, answer
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def call_tool(self, request_id: int, name: str, arguments: dict[str, Any]) -> None:
        self.send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )

    def evaluate(self) -> None:
        self.call_tool(2, "cap.maple.evaluate", {"expression": "1+1"})


class _Server:
    """A server process started with pipes, killed at teardown if still alive."""

    def __init__(self, command: list[str], project_root: Path, stderr_path: Path) -> None:
        self._stderr = stderr_path.open("wb")
        self.stderr_path = stderr_path
        self.proc = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._stderr,
            env=_child_env(),
            cwd=project_root,
        )
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.session = _Session(self.proc.stdin, self.proc.stdout)

    def signal(self, signum: int) -> float:
        self.proc.send_signal(signum)
        return time.monotonic()

    def wait(self, since: float, margin: float = _EXIT_MARGIN_S) -> int:
        remaining = margin - (time.monotonic() - since)
        try:
            return self.proc.wait(timeout=max(remaining, 0.01))
        except subprocess.TimeoutExpired:
            pytest.fail(f"the server was still running {margin:.0f} s after it was told to end")

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        self._stderr.close()

    def stderr(self) -> str:
        return self.stderr_path.read_text(errors="replace")


@pytest.fixture
def start_server(project: Path, tmp_path: Path) -> Iterator[Any]:
    started: list[_Server] = []

    def start(command: list[str] | None = None) -> _Server:
        running = _Server(
            command or _module_command(project), project, tmp_path / f"stderr-{len(started)}.log"
        )
        started.append(running)
        return running

    try:
        yield start
    finally:
        for running in started:
            running.close()


# --------------------------------------------------------------------------- #
# Every route takes the kernels with it                                       #
# --------------------------------------------------------------------------- #


_SIGNALS = [signal.SIGTERM, *([signal.SIGHUP] if hasattr(signal, "SIGHUP") else [])]


@pytest.mark.parametrize("signum", _SIGNALS, ids=[signal.Signals(n).name.lower() for n in _SIGNALS])
def test_a_signal_ends_the_server_and_takes_its_kernels(
    project: Path, kernels: _Kernels, start_server: Any, signum: int
) -> None:
    """Fails on a server with no handler: the signal ends it with no exit hook
    run, and the busy kernel and the pool's waiting ones are left running."""
    _configure(project, kernels, pool=True)
    running = start_server()
    running.session.initialize()
    running.session.evaluate()
    kernels.wait_for(3)

    sent = running.signal(signum)
    status = running.wait(sent)
    print(f"exit {time.monotonic() - sent:.2f} s after the signal")
    assert status == 128 + signum, running.stderr()
    kernels.assert_gone(max(_EXIT_MARGIN_S - (time.monotonic() - sent), 0.5))
    [line] = _stop_lines(project)
    assert line["reason"] == "signal"
    assert line["signal"] == signal.Signals(signum).name


#: Starts the server on the descriptors it is handed, reports the server's id,
#: and waits on its own stdin until the test kills it.
_SPAWNER = """
import subprocess, sys
stdin_fd, stdout_fd, stderr_path = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
with open(stderr_path, "wb") as err:
    proc = subprocess.Popen(sys.argv[4:], stdin=stdin_fd, stdout=stdout_fd, stderr=err)
print(proc.pid, flush=True)
sys.stdin.read()
"""


class _Orphan:
    """A server whose spawner the test kills while holding its pipes."""

    def __init__(self, command: list[str], project_root: Path, stderr_path: Path) -> None:
        self.pid: int | None = None
        stdin_read, self._stdin_write = os.pipe()
        stdout_read, stdout_write = os.pipe()
        try:
            self._spawner = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    _SPAWNER,
                    str(stdin_read),
                    str(stdout_write),
                    str(stderr_path),
                    *command,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                pass_fds=(stdin_read, stdout_write),
                env=_child_env(),
                cwd=project_root,
            )
        finally:
            os.close(stdin_read)
            os.close(stdout_write)
        assert self._spawner.stdout is not None
        self.pid = int(self._spawner.stdout.readline())
        self.session = _Session(self._stdin_write, stdout_read)

    def kill_the_spawner(self) -> float:
        self._spawner.kill()
        self._spawner.wait()
        return time.monotonic()

    def wait_gone(self, since: float, bound: float) -> None:
        assert self.pid is not None
        while not _gone(self.pid):
            if time.monotonic() - since > bound:
                pytest.fail(f"the orphaned server was still alive {bound:.0f} s after its parent died")
            time.sleep(0.05)

    def close(self) -> None:
        if self._spawner.poll() is None:
            self._spawner.kill()
            self._spawner.wait()
        os.close(self._stdin_write)
        if self.pid is not None and not _gone(self.pid):
            psutil.Process(self.pid).kill()


@pytest.fixture
def start_orphan(project: Path, tmp_path: Path) -> Iterator[Any]:
    started: list[_Orphan] = []

    def start(command: list[str] | None = None) -> _Orphan:
        orphan = _Orphan(command or _module_command(project), project, tmp_path / "orphan-stderr.log")
        started.append(orphan)
        return orphan

    try:
        yield start
    finally:
        for orphan in started:
            orphan.close()


def test_the_parent_going_ends_the_server_and_takes_its_kernels(
    project: Path, kernels: _Kernels, start_orphan: Any
) -> None:
    """Fails where the watchdog's exit runs the exit hooks alone: the pools'
    hooks kill a waiting kernel's launcher and nothing stops a busy one, which
    its evaluation's coroutine would have stopped had it run."""
    _configure(project, kernels, pool=True)
    orphan = start_orphan()
    orphan.session.initialize()
    orphan.session.evaluate()
    kernels.wait_for(3)

    orphaned = orphan.kill_the_spawner()
    bound = server._PARENT_POLL_SECONDS + _EXIT_MARGIN_S
    orphan.wait_gone(orphaned, bound)
    print(f"exit {time.monotonic() - orphaned:.2f} s after the parent died")
    kernels.assert_gone(max(bound - (time.monotonic() - orphaned), 0.5))
    assert [line["reason"] for line in _stop_lines(project)] == ["parent_gone"]


def test_end_of_file_during_an_evaluation_leaves_no_kernel(
    project: Path, kernels: _Kernels, start_server: Any
) -> None:
    """End-of-file cancels a running coroutine tool, and a cancelled CAS
    evaluation stops its kernel before the server's session returns."""
    _configure(project, kernels, pool=False)
    running = start_server()
    running.session.initialize()
    running.session.evaluate()
    kernels.wait_for(1)

    closed = time.monotonic()
    assert running.proc.stdin is not None
    running.proc.stdin.close()
    status = running.wait(closed)
    assert status == 0, running.stderr()
    kernels.assert_gone(max(_EXIT_MARGIN_S - (time.monotonic() - closed), 0.5))
    assert [line["reason"] for line in _stop_lines(project)] == ["stdin_eof"]


# --------------------------------------------------------------------------- #
# One stop, one line                                                           #
# --------------------------------------------------------------------------- #


#: Runs the server with an exit hook that takes a second and marks its start,
#: so the test can signal while the exit hooks run.
_WITH_A_SLOW_EXIT_HOOK = (
    """
import atexit, runpy, sys, time
marker = sys.argv[1]
def slow_hook():
    open(marker, "w").close()
    time.sleep(1.0)
atexit.register(slow_hook)
"""
    + _RUN_THE_SERVER.format(first=2)
)


def _wait_for_file(path: Path, bound: float) -> None:
    deadline = time.monotonic() + bound
    while not path.exists():
        if time.monotonic() > deadline:
            pytest.fail(f"{path.name} did not appear within {bound:.0f} s")
        time.sleep(0.01)


def test_a_second_signal_ends_the_server_once(
    project: Path, kernels: _Kernels, start_server: Any, tmp_path: Path
) -> None:
    """The later signals arrive while the first one's exit, which holds the
    claim, runs its hooks. Fails where a later signal runs an exit of its own:
    on the thread that holds the claim it deadlocks, and anywhere else it
    writes a second line or ends the server with its own status."""
    hooks_running = tmp_path / "hooks-running"
    _configure(project, kernels, pool=False)
    running = start_server(
        _wrapped_command(_WITH_A_SLOW_EXIT_HOOK, str(hooks_running), *_server_args(project))
    )
    running.session.initialize()
    running.session.evaluate()
    kernels.wait_for(1)

    sent = running.signal(signal.SIGTERM)
    _wait_for_file(hooks_running, _EXIT_MARGIN_S)
    for later in (signal.SIGTERM, signal.SIGHUP):
        if running.proc.poll() is None:
            running.proc.send_signal(later)
    status = running.wait(sent)
    assert status == 128 + signal.SIGTERM, running.stderr()
    kernels.assert_gone(max(_EXIT_MARGIN_S - (time.monotonic() - sent), 0.5))
    assert [line["reason"] for line in _stop_lines(project)] == ["signal"]


def test_a_signal_while_the_end_of_file_exit_runs_its_hooks_leaves_that_exit(
    project: Path, kernels: _Kernels, start_server: Any, tmp_path: Path
) -> None:
    """Fails where a signal during another route's exit runs one of its own:
    a second line, another status, or a deadlock on the claim."""
    hooks_running = tmp_path / "hooks-running"
    _configure(project, kernels, pool=True)
    running = start_server(
        _wrapped_command(_WITH_A_SLOW_EXIT_HOOK, str(hooks_running), *_server_args(project))
    )
    running.session.initialize()
    running.session.evaluate()
    kernels.wait_for(3)

    closed = time.monotonic()
    assert running.proc.stdin is not None
    running.proc.stdin.close()
    _wait_for_file(hooks_running, _EXIT_MARGIN_S)
    running.proc.send_signal(signal.SIGTERM)
    status = running.wait(closed)
    assert status == 0, running.stderr()
    kernels.assert_gone(max(_EXIT_MARGIN_S - (time.monotonic() - closed), 0.5))
    assert [line["reason"] for line in _stop_lines(project)] == ["stdin_eof"]


def test_end_of_file_while_the_signal_exit_runs_its_hooks_leaves_that_exit(
    project: Path, kernels: _Kernels, start_server: Any, tmp_path: Path
) -> None:
    """The reverse order: the signal's exit holds the claim when the session
    ends. Fails where the main thread, having lost the claim, does not wait:
    it writes a line of its own and leaves with its own status."""
    hooks_running = tmp_path / "hooks-running"
    _configure(project, kernels, pool=True)
    running = start_server(
        _wrapped_command(_WITH_A_SLOW_EXIT_HOOK, str(hooks_running), *_server_args(project))
    )
    running.session.initialize()
    running.session.evaluate()
    kernels.wait_for(3)

    sent = running.signal(signal.SIGTERM)
    _wait_for_file(hooks_running, _EXIT_MARGIN_S)
    assert running.proc.stdin is not None
    running.proc.stdin.close()
    status = running.wait(sent)
    assert status == 128 + signal.SIGTERM, running.stderr()
    kernels.assert_gone(max(_EXIT_MARGIN_S - (time.monotonic() - sent), 0.5))
    assert [line["reason"] for line in _stop_lines(project)] == ["signal"]


#: Runs the server with ``workflow.get_status``, a synchronous tool, held from
#: the moment it is called until the test creates the release file.
_WITH_A_HELD_SYNCHRONOUS_TOOL = (
    """
import os, runpy, sys, time
import openphysics.service
started, release = sys.argv[1], sys.argv[2]
real_status = openphysics.service.BackendService.get_workflow_status
def held_status(self, *args, **kwargs):
    open(started, "w").close()
    while not os.path.exists(release):
        time.sleep(0.01)
    return real_status(self, *args, **kwargs)
openphysics.service.BackendService.get_workflow_status = held_status
"""
    + _RUN_THE_SERVER.format(first=3)
)


def test_end_of_file_waits_for_a_running_synchronous_tool(
    project: Path, kernels: _Kernels, start_server: Any, tmp_path: Path
) -> None:
    """The server exits once a synchronous tool still running when the pipe
    closes has returned. Fails where end-of-file cuts the tool, and where the
    exit after it leaves a kernel."""
    started, release = tmp_path / "tool-started", tmp_path / "tool-release"
    _configure(project, kernels, pool=True)
    running = start_server(
        _wrapped_command(
            _WITH_A_HELD_SYNCHRONOUS_TOOL, str(started), str(release), *_server_args(project)
        )
    )
    running.session.initialize()
    running.session.evaluate()
    kernels.wait_for(3)
    running.session.call_tool(3, "workflow.get_status", {"role_set": "orchestrator"})
    _wait_for_file(started, _STARTUP_BOUND_S)

    assert running.proc.stdin is not None
    running.proc.stdin.close()
    time.sleep(0.5)
    assert running.proc.poll() is None, "the server ended while the tool ran"
    released = time.monotonic()
    release.touch()
    status = running.wait(released)
    assert status == 0, running.stderr()
    kernels.assert_gone(max(_EXIT_MARGIN_S - (time.monotonic() - released), 0.5))
    assert [line["reason"] for line in _stop_lines(project)] == ["stdin_eof"]


def test_a_signal_while_the_watchdog_exit_runs_its_hooks_leaves_that_exit(
    project: Path, kernels: _Kernels, start_orphan: Any, tmp_path: Path
) -> None:
    """As the end-of-file case, for the watchdog's exit. The status is not
    visible to the test, whose child the orphan no longer is."""
    hooks_running = tmp_path / "hooks-running"
    _configure(project, kernels, pool=True)
    orphan = start_orphan(
        _wrapped_command(_WITH_A_SLOW_EXIT_HOOK, str(hooks_running), *_server_args(project))
    )
    orphan.session.initialize()
    orphan.session.evaluate()
    kernels.wait_for(3)

    orphaned = orphan.kill_the_spawner()
    bound = server._PARENT_POLL_SECONDS + _EXIT_MARGIN_S
    _wait_for_file(hooks_running, bound)
    assert orphan.pid is not None
    os.kill(orphan.pid, signal.SIGTERM)
    orphan.wait_gone(orphaned, bound)
    kernels.assert_gone(max(bound - (time.monotonic() - orphaned), 0.5))
    assert [line["reason"] for line in _stop_lines(project)] == ["parent_gone"]


# --------------------------------------------------------------------------- #
# A spawn in flight; a signal before the backend; an ignored signal            #
# --------------------------------------------------------------------------- #


#: Runs the server with every compute spawn held between the child's start and
#: the spawn's return until the server's sweep begins, which writes the
#: release file before it does anything else.
_WITH_A_HELD_SPAWN = (
    """
import asyncio, os, runpy, sys
from openphysics.capabilities import _compute_children
held, release = sys.argv[1], sys.argv[2]
real_spawn = asyncio.create_subprocess_exec
async def held_spawn(*args, **kwargs):
    process = await real_spawn(*args, **kwargs)
    open(held, "w").close()
    while not os.path.exists(release):
        await asyncio.sleep(0.005)
    return process
asyncio.create_subprocess_exec = held_spawn
real_stop_all = _compute_children.stop_all
def marking_stop_all(*args, **kwargs):
    open(release, "w").close()
    return real_stop_all(*args, **kwargs)
_compute_children.stop_all = marking_stop_all
"""
    + _RUN_THE_SERVER.format(first=3)
)


def test_a_kernel_spawned_while_a_signal_arrives_is_taken_with_its_child(
    project: Path, kernels: _Kernels, start_server: Any, tmp_path: Path
) -> None:
    """A child exists before its spawn returns. Fails where the server ends
    without waiting for the spawn in flight, and where the late child is
    killed at its root only."""
    held, release = tmp_path / "spawn-held", tmp_path / "spawn-release"
    _configure(project, kernels, pool=False)
    running = start_server(
        _wrapped_command(_WITH_A_HELD_SPAWN, str(held), str(release), *_server_args(project))
    )
    running.session.initialize()
    running.session.evaluate()
    _wait_for_file(held, _KERNELS_BOUND_S)
    kernels.wait_for(1)

    sent = running.signal(signal.SIGTERM)
    status = running.wait(sent)
    assert status == 128 + signal.SIGTERM, running.stderr()
    assert release.exists()
    kernels.assert_gone(max(_EXIT_MARGIN_S - (time.monotonic() - sent), 0.5))
    assert [line["reason"] for line in _stop_lines(project)] == ["signal"]


_WITH_SIGTERM_IGNORED = (
    """
import runpy, signal, sys
signal.signal(signal.SIGTERM, signal.SIG_IGN)
"""
    + _RUN_THE_SERVER.format(first=1)
)


def test_a_signal_ignored_at_start_stays_ignored(project: Path, start_server: Any) -> None:
    """Fails where the handler is installed over ``SIG_IGN``: whoever started
    the server asked for the signal to be ignored."""
    running = start_server(_wrapped_command(_WITH_SIGTERM_IGNORED, *_server_args(project)))
    running.session.initialize()
    running.proc.send_signal(signal.SIGTERM)
    running.session.send({"jsonrpc": "2.0", "id": 7, "method": "ping"})
    answer = running.session.answer(7, _EXIT_MARGIN_S)
    assert "result" in answer, answer
    assert running.proc.poll() is None, running.stderr()

    closed = time.monotonic()
    assert running.proc.stdin is not None
    running.proc.stdin.close()
    assert running.wait(closed) == 0, running.stderr()
    assert [line["reason"] for line in _stop_lines(project)] == ["stdin_eof"]


#: Runs the server's entry point on the imported module, whose backend is never
#: built and whose exit deadline is 600 s: an exit left to the deadline is no
#: exit within the margin. (Run through ``runpy`` as ``__main__``, the module
#: would be executed anew and the deadline set here lost.)
_WITH_NO_BACKEND_YET = """
import sys, time
from openphysics.mcp import server
marker = sys.argv[1]
class _NoBackendYet:
    def __init__(self, *args, **kwargs):
        open(marker, "w").close()
        time.sleep(60)
server.BackendService = _NoBackendYet
server._EXIT_DEADLINE_S = 600.0
sys.argv = ["openphysics.mcp.server", *sys.argv[2:]]
server._run_as_process()
"""


def test_a_signal_before_the_backend_exists_ends_the_server_with_no_line(
    project: Path, start_server: Any, tmp_path: Path
) -> None:
    """Fails on a server with no handler (the signal's default disposition)
    and where the signal route needs a backend to end the process, which only
    the deadline, far past the margin here, would then end."""
    building = tmp_path / "building-the-backend"
    running = start_server(
        _wrapped_command(_WITH_NO_BACKEND_YET, str(building), *_server_args(project))
    )
    _wait_for_file(building, _STARTUP_BOUND_S)
    sent = running.signal(signal.SIGTERM)
    assert running.wait(sent) == 128 + signal.SIGTERM, running.stderr()
    assert _stop_lines(project) == []


#: How long the next test holds the server stopped around its signal.
_HELD_S = 5.0


def test_a_server_held_around_its_signal_ends_inside_the_margin(
    project: Path, start_server: Any
) -> None:
    """The server is stopped when the signal is sent and resumed 5 s later,
    as a loaded host can keep a process from running: the margin counts from
    the send, so it holds the server's deadline and the allowance. Fails on a
    margin of the deadline and one second."""
    running = start_server()
    running.session.initialize()
    running.proc.send_signal(signal.SIGSTOP)
    sent = running.signal(signal.SIGTERM)
    time.sleep(_HELD_S)
    running.proc.send_signal(signal.SIGCONT)
    assert running.wait(sent) == 128 + signal.SIGTERM, running.stderr()
    print(f"exit {time.monotonic() - sent:.2f} s after the signal, held {_HELD_S:.0f} s")
    assert [line["reason"] for line in _stop_lines(project)] == ["signal"]


# --------------------------------------------------------------------------- #
# The sweep comes before anything that can block                               #
# --------------------------------------------------------------------------- #


#: Sets a one-second deadline, then takes one route with a stream made to
#: block. ``fill`` leaves a pipe so full that the next write to it blocks.
_DEADLINE_PROBE = """
import asyncio, fcntl, os, sys, threading, time
from pathlib import Path
from types import SimpleNamespace
from openphysics.capabilities import _compute_children
from openphysics.logging import ProjectLogger
from openphysics.mcp import server
from openphysics.project import ProjectPaths

mode, root, standin, ready, records = sys.argv[1:6]
server._EXIT_DEADLINE_S = float(sys.argv[6])

def fill(fd):
    flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    fcntl.fcntl(fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)
    for size in (65536, 1):
        try:
            while True:
                os.write(fd, b"x" * size)
        except BlockingIOError:
            pass
    fcntl.fcntl(fd, fcntl.F_SETFL, flags)

def start_kernel():
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    spawn = asyncio.run_coroutine_threadsafe(_compute_children.spawn(standin), loop)
    kernel = spawn.result(10)
    # The route begins once the stand-in has started its own child.
    deadline = time.monotonic() + 10
    while not any(name.startswith("child-") for name in os.listdir(records)):
        if time.monotonic() > deadline:
            raise RuntimeError("the stand-in started no child")
        time.sleep(0.01)
    return kernel

def mark_ready():
    open(ready, "w").close()

backend = SimpleNamespace(
    initialized=lambda: True,
    logger=ProjectLogger(ProjectPaths(Path(root)), process="mcp"),
    prewarm_readiness=lambda: None,
)
sys.argv = ["openphysics.mcp.server", "--project-root", root]

if mode in ("signal", "signal-stdout-full", "signal-no-deadline"):
    kernel = start_kernel()
    server._EXIT_BACKEND = backend
    server._install_exit_signal_handlers()
    if mode == "signal-no-deadline":
        def no_thread(self):
            raise RuntimeError("can't start new thread")
        threading.Timer.start = no_thread
    if mode in ("signal", "signal-no-deadline"):
        fill(2)
    else:
        fill(1)
        sys.stdout.write("held in the buffer")
    mark_ready()
    while True:
        time.sleep(1)
elif mode == "crash":
    class _Session:
        def run(self):
            start_kernel()
            fill(2)
            mark_ready()
            raise RuntimeError("the transport broke")
    server.BackendService = lambda *args, **kwargs: backend
    server.create_mcp_server = lambda service=None: _Session()
    server._post_startup_handshake = lambda backend: None
    server._resolve_harness_version = lambda backend: None
    server._start_parent_watchdog = lambda parent_pid, backend: None
    server._run_as_process()
elif mode == "crash-before-backend":
    def no_backend(*args, **kwargs):
        fill(2)
        mark_ready()
        raise RuntimeError("no backend")
    server.BackendService = no_backend
    server._run_as_process()
"""


def _run_deadline_probe(
    mode: str, project_root: Path, kernels: _Kernels, tmp_path: Path, *, signum: int | None
) -> tuple[int, float]:
    """Run the probe child to its end; return its status and the seconds from
    the moment its route began to its exit."""
    ready = tmp_path / f"{mode}-ready"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            _DEADLINE_PROBE,
            mode,
            str(project_root),
            str(kernels.script),
            str(ready),
            str(kernels.records),
            str(_SHORT_DEADLINE_S),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_child_env(),
        cwd=project_root,
    )
    try:
        _wait_for_file(ready, _STARTUP_BOUND_S)
        began = time.monotonic()
        if signum is not None:
            proc.send_signal(signum)
        try:
            status: int | None = proc.wait(timeout=_SHORT_DEADLINE_BOUND_S + 2)
        except subprocess.TimeoutExpired:
            status = None
        if status is None:
            pytest.fail(f"the {mode} route was still running past its deadline")
        return status, time.monotonic() - began
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()


def test_a_line_that_blocks_comes_after_the_sweep(
    project: Path, kernels: _Kernels, tmp_path: Path
) -> None:
    """With the log's lock held and stderr a full pipe, the line waits for the
    lock, falls back to stderr and blocks there. Fails where the line comes
    before the sweep: the deadline ends the process with the kernel alive."""
    paths = ProjectPaths(project)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    with FileLock(paths.log_lock_path).acquire():
        status, seconds = _run_deadline_probe(
            "signal", project, kernels, tmp_path, signum=signal.SIGTERM
        )
    print(f"exit {seconds:.2f} s after the signal")
    assert status == 128 + signal.SIGTERM
    assert _SHORT_DEADLINE_S * 0.8 <= seconds < _SHORT_DEADLINE_BOUND_S
    kernels.assert_gone(1.0)
    assert len(kernels.pids("kernel")) == 1
    assert _stop_lines(project) == []


def test_a_crash_traceback_that_blocks_comes_after_the_sweep(
    project: Path, kernels: _Kernels, tmp_path: Path
) -> None:
    """Fails where the crash route prints its traceback before the sweep: the
    print blocks on the full stderr pipe and the deadline leaves the kernel."""
    status, seconds = _run_deadline_probe("crash", project, kernels, tmp_path, signum=None)
    print(f"exit {seconds:.2f} s after the crash")
    assert status == 1
    assert _SHORT_DEADLINE_S * 0.8 <= seconds < _SHORT_DEADLINE_BOUND_S
    kernels.assert_gone(1.0)
    assert len(kernels.pids("kernel")) == 1
    assert [line["reason"] for line in _stop_lines(project)] == ["exception"]


def test_a_crash_before_the_backend_exists_ends_at_the_deadline(
    project: Path, kernels: _Kernels, tmp_path: Path
) -> None:
    """Fails where the crash route prints its traceback before it has armed the
    deadline: on a full stderr pipe the process never ends."""
    status, seconds = _run_deadline_probe(
        "crash-before-backend", project, kernels, tmp_path, signum=None
    )
    print(f"exit {seconds:.2f} s after the crash")
    assert status == 1
    assert _SHORT_DEADLINE_S * 0.8 <= seconds < _SHORT_DEADLINE_BOUND_S
    assert _stop_lines(project) == []


def test_a_full_stdout_pipe_ends_at_the_deadline(
    project: Path, kernels: _Kernels, tmp_path: Path
) -> None:
    """The exit's last step flushes stdout, which a full pipe nobody reads
    blocks. Fails where the deadline does not cover the flush."""
    status, seconds = _run_deadline_probe(
        "signal-stdout-full", project, kernels, tmp_path, signum=signal.SIGTERM
    )
    print(f"exit {seconds:.2f} s after the signal")
    assert status == 128 + signal.SIGTERM
    assert _SHORT_DEADLINE_S * 0.8 <= seconds < _SHORT_DEADLINE_BOUND_S
    kernels.assert_gone(1.0)
    assert [line["reason"] for line in _stop_lines(project)] == ["signal"]


def test_a_deadline_that_cannot_be_armed_still_ends_the_exit(
    project: Path, kernels: _Kernels, tmp_path: Path
) -> None:
    """With the log's lock held and stderr a full pipe, the line would block
    for good. Fails where the exit goes on without its deadline when the
    timer cannot be started."""
    paths = ProjectPaths(project)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    with FileLock(paths.log_lock_path).acquire():
        status, seconds = _run_deadline_probe(
            "signal-no-deadline", project, kernels, tmp_path, signum=signal.SIGTERM
        )
    print(f"exit {seconds:.2f} s after the signal")
    assert status == 128 + signal.SIGTERM
    kernels.assert_gone(1.0)
    assert len(kernels.pids("kernel")) == 1
    assert _stop_lines(project) == []


# --------------------------------------------------------------------------- #
# An ordinary interpreter exit                                                 #
# --------------------------------------------------------------------------- #


#: Starts kernels through the registry on a loop thread, then lets the
#: interpreter exit the ordinary way. ``kernel``: one kernel, and an exit hook
#: registered after the registry's import that kills the kernel's launcher
#: alone, as the kernel pools' hooks do. ``pool``: a standing Maple kernel pool
#: of two, whose own exit hook does that; the interpreter ends once the
#: registry holds both. ``held``: one kernel whose spawn has started it and
#: returns it only once the registry is closing, so the interpreter ends with
#: the first spawn in flight.
_ORDINARY_EXIT = """
import asyncio, atexit, os, signal, sys, threading, time
from openphysics.capabilities import _compute_children, maple
mode, standin, records = sys.argv[1:4]

def wait_for_children(count):
    deadline = time.monotonic() + 10
    while sum(name.startswith("child-") for name in os.listdir(records)) < count:
        if time.monotonic() > deadline:
            raise RuntimeError("the stand-ins started no child")
        time.sleep(0.01)

def wait_for_recorded(count):
    deadline = time.monotonic() + 10
    while len(_compute_children._REGISTRY.children) != count:
        if time.monotonic() > deadline:
            raise RuntimeError("the registry did not record the kernels")
        time.sleep(0.01)

loop = asyncio.new_event_loop()
threading.Thread(target=loop.run_forever, daemon=True).start()
if mode == "held":
    real_spawn = asyncio.create_subprocess_exec
    async def held_spawn(*args, **kwargs):
        process = await real_spawn(*args, **kwargs)
        deadline = time.monotonic() + 10
        while not _compute_children._REGISTRY.closing and time.monotonic() < deadline:
            await asyncio.sleep(0.005)
        return process
    asyncio.create_subprocess_exec = held_spawn
    asyncio.run_coroutine_threadsafe(_compute_children.spawn(standin), loop)
    wait_for_children(1)
elif mode == "kernel":
    launchers = []
    def kill_the_launchers():
        for pid in launchers:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    atexit.register(kill_the_launchers)
    spawn = asyncio.run_coroutine_threadsafe(_compute_children.spawn(standin), loop)
    launchers.append(spawn.result(10).pid)
    wait_for_children(1)
else:
    async def warm_kernel():
        process = await _compute_children.spawn(standin, stdin=asyncio.subprocess.PIPE)
        return maple._WarmKernel(
            process=process, command=[standin], signature=(standin,), spawned_at=time.monotonic()
        )
    async def start_pool():
        pool = maple._KernelPool()
        pool.prewarm((standin,), count=2, idle_timeout=600, spawn=warm_kernel)
        return pool
    pool = asyncio.run_coroutine_threadsafe(start_pool(), loop).result(10)
    wait_for_children(2)
    wait_for_recorded(2)
"""


@pytest.mark.parametrize(("mode", "count"), [("kernel", 1), ("pool", 2), ("held", 1)])
def test_an_ordinary_interpreter_exit_leaves_no_kernel(
    kernels: _Kernels, tmp_path: Path, mode: str, count: int
) -> None:
    """Fails where the registry is no exit hook, and where it is registered at
    its import: it then runs after the hooks registered later, which kill a
    kernel's launcher alone, and finds no tree to stop. Fails as well where it
    is registered only once a child is recorded: a child exists before its
    spawn returns, and an exit while the first spawn is in flight finds no
    hook and leaves that kernel."""
    # The streams go to a file: a kernel left behind would hold a pipe open.
    stderr_path = tmp_path / f"ordinary-exit-{mode}.log"
    with stderr_path.open("wb") as stderr:
        result = subprocess.run(
            [sys.executable, "-c", _ORDINARY_EXIT, mode, str(kernels.script), str(kernels.records)],
            stdin=subprocess.DEVNULL,
            stdout=stderr,
            stderr=stderr,
            env=_child_env(),
            cwd=tmp_path,
            timeout=60,
        )
    assert result.returncode == 0, stderr_path.read_text(errors="replace")
    assert len(kernels.pids("kernel")) == count
    kernels.assert_gone(2.0)


#: Collects this file with ``signal.SIGHUP`` taken away, as on a platform
#: that has none.
_COLLECT_WITHOUT_SIGHUP = """
import signal, sys
del signal.SIGHUP
import pytest
sys.exit(pytest.main(["--collect-only", "-q", "-p", "no:cacheprovider", "-n", "0", sys.argv[1]]))
"""


def test_the_file_collects_where_the_platform_has_no_sighup() -> None:
    """Fails where the file reads ``signal.SIGHUP`` as it is imported: the
    whole session then stops on a collection error, ahead of the skip."""
    public_root = Path(__file__).resolve().parents[3]
    result = subprocess.run(
        [sys.executable, "-c", _COLLECT_WITHOUT_SIGHUP, str(Path(__file__).resolve())],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=_child_env(),
        cwd=public_root,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
