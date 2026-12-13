"""The MCP server process ends with its stdio session or with its parent.

Each test drives a real ``python -m openphysics.mcp.server`` over pipes against
an initialized temporary project. The child has the environment of
``server_process._child_env``, so the literature capability's reachability
probes fail fast without leaving the host.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

from openphysics.mcp import server
from openphysics.service import BackendService
from tests.integration.server.server_process import (
    _STARTUP_BOUND_S,
    _child_env,
    _initialize_line,
    _read_line,
)

#: What a loaded host may add to the time an exit takes: the tests' own
#: allowance, counted with the time from the test's act to the server seeing it.
_LOADED_HOST_ALLOWANCE_S = 12.0
#: How long the server may take to exit once its session or its parent is gone:
#: its own deadline for an exit, and the allowance.
_EXIT_MARGIN_S = server._EXIT_DEADLINE_S + _LOADED_HOST_ALLOWANCE_S


def _server_command(project_root: Path) -> list[str]:
    return [sys.executable, "-m", "openphysics.mcp.server", "--project-root", str(project_root)]


@pytest.fixture
def initialized_project(project_root: Path, hermetic_identity_env: None) -> Path:
    BackendService(project_root).initialize_project()
    return project_root


def _assert_initialize_answer(line: bytes) -> None:
    answer = json.loads(line)
    assert answer["id"] == 1
    assert "result" in answer, answer


def _stop_reasons(project_root: Path) -> list[str]:
    log = project_root / ".openphysics" / "logs" / "openphysics.jsonl"
    reasons = []
    for line in log.read_text().splitlines():
        record = json.loads(line)
        if record.get("event") == "mcp_server_stopped":
            reasons.append(record["context"]["reason"])
    return reasons


def _gone(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def test_the_server_exits_promptly_once_stdin_closes(
    initialized_project: Path, tmp_path: Path
) -> None:
    with (tmp_path / "server-stderr.log").open("wb") as stderr:
        started = time.monotonic()
        proc = subprocess.Popen(
            _server_command(initialized_project),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
            env=_child_env(),
            cwd=initialized_project,
        )
        try:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(_initialize_line())
            proc.stdin.flush()
            _assert_initialize_answer(_read_line(proc.stdout, _STARTUP_BOUND_S))
            startup = time.monotonic() - started

            closed = time.monotonic()
            proc.stdin.close()
            try:
                status = proc.wait(timeout=_EXIT_MARGIN_S)
            except subprocess.TimeoutExpired:
                pytest.fail(f"the server outlived its stdio session by {_EXIT_MARGIN_S} s")
            exit_after = time.monotonic() - closed
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    print(f"startup {startup:.2f} s; exit {exit_after:.2f} s after stdin closed")
    assert status == 0, (tmp_path / "server-stderr.log").read_text(errors="replace")
    assert _stop_reasons(initialized_project) == ["stdin_eof"]


#: Runs the module as ``__main__`` the way ``python -m`` does, with a non-daemon
#: thread alive the whole session — what an ordinary interpreter exit would wait
#: on.
_ENTRY_POINT_WITH_LINGERING_THREAD = """
import runpy, sys, threading, time
threading.Thread(target=time.sleep, args=(600,), name="lingering-worker").start()
sys.argv = ["openphysics.mcp.server", *sys.argv[1:]]
runpy.run_module("openphysics.mcp.server", run_name="__main__", alter_sys=True)
"""


def test_the_entry_point_exits_on_end_of_file_despite_a_lingering_thread(
    initialized_project: Path, tmp_path: Path
) -> None:
    with (tmp_path / "server-stderr.log").open("wb") as stderr:
        started = time.monotonic()
        proc = subprocess.Popen(
            [
                sys.executable,
                "-c",
                _ENTRY_POINT_WITH_LINGERING_THREAD,
                "--project-root",
                str(initialized_project),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
            env=_child_env(),
            cwd=initialized_project,
        )
        try:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(_initialize_line())
            proc.stdin.flush()
            _assert_initialize_answer(_read_line(proc.stdout, _STARTUP_BOUND_S))
            startup = time.monotonic() - started

            closed = time.monotonic()
            proc.stdin.close()
            try:
                status = proc.wait(timeout=_EXIT_MARGIN_S)
            except subprocess.TimeoutExpired:
                pytest.fail(
                    f"a lingering non-daemon thread held the server {_EXIT_MARGIN_S} s "
                    "past its stdio session"
                )
            exit_after = time.monotonic() - closed
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    print(f"startup {startup:.2f} s; exit {exit_after:.2f} s after stdin closed (lingering thread)")
    assert status == 0, (tmp_path / "server-stderr.log").read_text(errors="replace")


#: Starts the server on the stdin it is handed, reports the server's pid, and
#: waits on its own stdin until the test kills it.
_SPAWNER = """
import subprocess, sys
stdin_fd, stdout_path, stderr_path = int(sys.argv[1]), sys.argv[2], sys.argv[3]
with open(stdout_path, "wb") as out, open(stderr_path, "wb") as err:
    proc = subprocess.Popen(sys.argv[4:], stdin=stdin_fd, stdout=out, stderr=err)
print(proc.pid, flush=True)
sys.stdin.read()
"""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not re-parent an orphan")
def test_the_server_exits_once_its_parent_dies_with_stdin_still_open(
    initialized_project: Path, tmp_path: Path
) -> None:
    stdout_path = tmp_path / "server-stdout.jsonl"
    stderr_path = tmp_path / "server-stderr.log"
    read_end, write_end = os.pipe()
    server_pid: int | None = None
    try:
        spawner = subprocess.Popen(
            [
                sys.executable,
                "-c",
                _SPAWNER,
                str(read_end),
                str(stdout_path),
                str(stderr_path),
                *_server_command(initialized_project),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            pass_fds=(read_end,),
            env=_child_env(),
            cwd=initialized_project,
        )
        os.close(read_end)
        read_end = -1
        try:
            assert spawner.stdout is not None
            server_pid = int(_read_line(spawner.stdout, 30.0))
            os.write(write_end, _initialize_line())
            deadline = time.monotonic() + _STARTUP_BOUND_S
            while not stdout_path.read_bytes().endswith(b"\n"):
                if time.monotonic() > deadline:
                    pytest.fail("the server did not answer initialize")
                time.sleep(0.05)
            _assert_initialize_answer(stdout_path.read_bytes().splitlines()[0])
        finally:
            spawner.kill()
            spawner.wait()
        orphaned = time.monotonic()

        bound = server._PARENT_POLL_SECONDS + _EXIT_MARGIN_S
        while not _gone(server_pid):
            if time.monotonic() - orphaned > bound:
                pytest.fail(f"the orphaned server was still alive {bound:.0f} s after its parent died")
            time.sleep(0.05)
        exit_after = time.monotonic() - orphaned
        print(f"exit {exit_after:.2f} s after the parent died")
        assert _stop_reasons(initialized_project) == ["parent_gone"]
    finally:
        if read_end >= 0:
            os.close(read_end)
        os.close(write_end)
        if server_pid is not None and not _gone(server_pid):
            psutil.Process(server_pid).kill()


_EXIT_PATH_PROBE = """
import atexit, sys, threading, time
from openphysics.mcp import server
marker = sys.argv[1]
atexit.register(lambda: open(marker, "w").write("exit hooks ran"))
threading.Thread(target=time.sleep, args=(600,), name="lingering-worker").start()
print("buffered", end="")
server._exit_process(3)
"""


def test_the_exit_path_runs_exit_hooks_and_does_not_wait_on_threads(tmp_path: Path) -> None:
    marker = tmp_path / "exit-hooks.txt"
    result = subprocess.run(
        [sys.executable, "-c", _EXIT_PATH_PROBE, str(marker)],
        capture_output=True,
        env=_child_env(),
        timeout=60,
    )
    assert result.returncode == 3, result.stderr.decode(errors="replace")
    assert result.stdout == b"buffered"
    assert marker.read_text() == "exit hooks ran"
