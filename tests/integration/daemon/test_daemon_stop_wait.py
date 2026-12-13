"""``openphysics daemon stop`` waits for the daemon to release the project.

The command posts ``/admin/shutdown`` and then polls the lockfile. The stop is
confirmed when the lock is gone or holds another daemon's record, and by
nothing else; otherwise the wait ends at its bound and the command says the
stop was not confirmed. ``--no-wait`` returns once the route has answered.

Most cases run against a stand-in daemon (a thread that answers the route and
leaves the lock as the case says), with the two wait constants shortened where
the case runs in this process. One case runs a real daemon process on an
initialized project, with no Mathematica, Maple, OpenCode or Codex executable
on its ``PATH`` and proxy variables naming a closed local port, so its
readiness probes neither start a kernel nor leave the host.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import IO, Any

import pytest

from openphysics import cli
from openphysics.service import BackendService

_FIRST = "Requested daemon shutdown on 127.0.0.1:{port}; waiting for it to finish."
_SECOND = "The daemon has stopped."
_UNCONFIRMED = (
    "The daemon did not confirm that it stopped within {n} s; "
    "it may still be finishing work in the project."
)
_TODAY = "Requested daemon shutdown on 127.0.0.1:{port}."

_SHORT_WAIT_SECONDS = 0.6
_STARTED_AT = "2026-11-15T00:00:00Z"

#: Executables the child processes must not find: no kernel, no harness.
_KEPT_OFF_PATH = ("wolframscript", "maple", "cmaple", "opencode", "opencode1", "codex")
_CLOSED_PROXY = "http://127.0.0.1:9"
#: Ceilings on a child: the real daemon's start, a command's run, one line.
_DAEMON_START_BOUND_S = 90.0
_COMMAND_BOUND_S = 150.0
_LINE_BOUND_S = 60.0

_COMMAND = (
    "import sys; from openphysics.cli import main; sys.exit(main(sys.argv[1:]))"
)
#: The command with SIGINT's default handler restored first: a child inherits
#: an ignored SIGINT from a parent that ignores it, as a test runner started in
#: the background of a non-interactive shell does.
_INTERRUPTIBLE_COMMAND = (
    "import signal; signal.signal(signal.SIGINT, signal.default_int_handler); "
    + _COMMAND
)


def _lock_path(project_root: Path) -> Path:
    return project_root / ".openphysics" / "daemon.json"


def _record(project_root: Path, *, port: int) -> dict[str, Any]:
    return {
        "version": 1,
        "host": "127.0.0.1",
        "pid": os.getpid(),
        "port": port,
        "project_root": str(project_root),
        "started_at": _STARTED_AT,
        "token": "stand-in-token",
    }


def _write_lock(project_root: Path, record: dict[str, Any]) -> None:
    lock = _lock_path(project_root)
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(json.dumps(record), encoding="utf-8")


@pytest.fixture
def stand_in(project_root: Path) -> Iterator[dict[str, Any]]:
    """A thread answering ``POST /admin/shutdown`` with ``{"ok": true}``.

    ``on_shutdown`` runs inside the handler, before the answer, so a case can
    change the lock the way a daemon would.
    """
    state: dict[str, Any] = {"on_shutdown": None, "requests": 0}

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - http.server's name
            state["requests"] += 1
            hook: Callable[[], None] | None = state["on_shutdown"]
            if self.path == "/admin/shutdown" and hook is not None:
                hook()
            body = b'{"ok": true}'
            self.send_response(200 if self.path == "/admin/shutdown" else 404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: Any) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state["port"] = server.server_address[1]
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture
def short_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_STOP_WAIT_SECONDS", _SHORT_WAIT_SECONDS)
    monkeypatch.setattr(cli, "_STOP_POLL_SECONDS", 0.05)


def _stop(project_root: Path, *extra: str) -> int:
    return cli.main(["daemon", "stop", "--project-root", str(project_root), *extra])


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("OPENPHYSICS_PROJECT_ROOT", None)
    env["PATH"] = os.pathsep.join(
        entry
        for entry in env.get("PATH", "").split(os.pathsep)
        if entry and not any(shutil.which(name, path=entry) for name in _KEPT_OFF_PATH)
    )
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env[key] = env[key.lower()] = _CLOSED_PROXY
    env["NO_PROXY"] = env["no_proxy"] = "localhost,127.0.0.1"
    return env


def _spawn_stop(project_root: Path, command: str = _COMMAND) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-c", command, "daemon", "stop", "--project-root", str(project_root)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_child_env(),
        text=True,
    )


def _read_line(stream: IO[str], timeout: float) -> str:
    lines: queue.Queue[str] = queue.Queue()
    threading.Thread(target=lambda: lines.put(stream.readline()), daemon=True).start()
    try:
        return lines.get(timeout=timeout)
    except queue.Empty:
        raise AssertionError("no line within the bound") from None


def _end(process: subprocess.Popen[str]) -> None:
    if process.poll() is None:
        process.kill()
        process.wait(timeout=30)


# --------------------------------------------------------------- the numbers


def test_the_wait_is_bounded_at_130_s_and_polls_every_quarter_second() -> None:
    assert cli._STOP_WAIT_SECONDS == 130.0
    assert cli._STOP_POLL_SECONDS == 0.25


# ------------------------------------------------------------- the stand-in


def test_a_lock_that_stays_is_not_confirmed(
    project_root: Path, stand_in: dict[str, Any], short_wait: None, capsys
) -> None:
    port = stand_in["port"]
    _write_lock(project_root, _record(project_root, port=port))

    started = time.monotonic()
    rc = _stop(project_root)
    elapsed = time.monotonic() - started

    out, err = capsys.readouterr()
    assert rc == 1
    assert out.splitlines() == [_FIRST.format(port=port)]
    assert err.splitlines() == [_UNCONFIRMED.format(n="0.6")]
    assert stand_in["requests"] == 1
    assert elapsed >= _SHORT_WAIT_SECONDS


def test_a_lock_whose_process_is_gone_is_not_confirmed(
    project_root: Path, stand_in: dict[str, Any], short_wait: None, capsys
) -> None:
    """The lock alone confirms a stop: a process id that names nothing here may
    name a live daemon seen from another process namespace."""
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(timeout=30)
    port = stand_in["port"]
    _write_lock(project_root, {**_record(project_root, port=port), "pid": child.pid})

    rc = _stop(project_root)

    out, err = capsys.readouterr()
    assert rc == 1
    assert out.splitlines() == [_FIRST.format(port=port)]
    assert err.splitlines() == [_UNCONFIRMED.format(n="0.6")]


def _remove_the_lock_after_the_first_poll(
    monkeypatch: pytest.MonkeyPatch, project_root: Path
) -> list[bool]:
    """Each poll's answer; the lock is removed once the first has answered."""
    polled = cli._daemon_record_released
    answers: list[bool] = []

    def poll(lock: Path, record: dict[str, Any]) -> bool:
        released = polled(lock, record)
        answers.append(released)
        if len(answers) == 1:
            _lock_path(project_root).unlink()
        return released

    monkeypatch.setattr(cli, "_daemon_record_released", poll)
    # Only an unconfirmed stop waits out the bound.
    monkeypatch.setattr(cli, "_STOP_WAIT_SECONDS", 30.0)
    return answers


def test_a_lock_removed_during_the_wait_confirms_the_stop(
    project_root: Path,
    stand_in: dict[str, Any],
    short_wait: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
) -> None:
    port = stand_in["port"]
    _write_lock(project_root, _record(project_root, port=port))
    answers = _remove_the_lock_after_the_first_poll(monkeypatch, project_root)

    rc = _stop(project_root)

    out, err = capsys.readouterr()
    assert rc == 0
    assert out.splitlines() == [_FIRST.format(port=port), _SECOND]
    assert err == ""
    assert answers[0] is False and answers[-1] is True
    assert not _lock_path(project_root).exists()


_UNREADABLE_LOCKS = ['{"version": 1, "host": "127.0', "[1, 2]", ""]


@pytest.mark.parametrize("content", _UNREADABLE_LOCKS)
def test_a_lock_that_cannot_be_read_is_not_confirmed(
    project_root: Path,
    stand_in: dict[str, Any],
    short_wait: None,
    capsys,
    content: str,
) -> None:
    """A lock that is present but cannot be read is neither gone nor another
    daemon's."""
    port = stand_in["port"]
    _write_lock(project_root, _record(project_root, port=port))
    stand_in["on_shutdown"] = lambda: _lock_path(project_root).write_text(
        content, encoding="utf-8"
    )

    rc = _stop(project_root)

    out, err = capsys.readouterr()
    assert rc == 1
    assert out.splitlines() == [_FIRST.format(port=port)]
    assert err.splitlines() == [_UNCONFIRMED.format(n="0.6")]
    assert _lock_path(project_root).read_text(encoding="utf-8") == content


@pytest.mark.parametrize("content", _UNREADABLE_LOCKS)
def test_a_lock_that_cannot_be_read_counts_as_gone_once_it_is_removed(
    project_root: Path,
    stand_in: dict[str, Any],
    short_wait: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
    content: str,
) -> None:
    port = stand_in["port"]
    _write_lock(project_root, _record(project_root, port=port))
    stand_in["on_shutdown"] = lambda: _lock_path(project_root).write_text(
        content, encoding="utf-8"
    )
    answers = _remove_the_lock_after_the_first_poll(monkeypatch, project_root)

    rc = _stop(project_root)

    out, err = capsys.readouterr()
    assert rc == 0
    assert out.splitlines() == [_FIRST.format(port=port), _SECOND]
    assert err == ""
    assert answers[0] is False and answers[-1] is True


@pytest.mark.parametrize("field", ["pid", "port", "project_root", "started_at"])
def test_a_lock_replaced_by_a_record_differing_in_one_field_confirms_the_stop(
    project_root: Path,
    stand_in: dict[str, Any],
    short_wait: None,
    capsys,
    field: str,
) -> None:
    port = stand_in["port"]
    record = _record(project_root, port=port)
    _write_lock(project_root, record)
    other = {
        "pid": record["pid"] + 1,
        "port": port + 1,
        "project_root": str(project_root / "elsewhere"),
        "started_at": "2026-11-15T00:00:09Z",
    }[field]
    stand_in["on_shutdown"] = lambda: _write_lock(
        project_root, {**record, field: other}
    )

    rc = _stop(project_root)

    out, err = capsys.readouterr()
    assert rc == 0
    assert out.splitlines() == [_FIRST.format(port=port), _SECOND]
    assert err == ""


def test_a_lock_rewritten_with_the_same_record_is_not_confirmed(
    project_root: Path, stand_in: dict[str, Any], short_wait: None, capsys
) -> None:
    """Only the four fields identify the daemon: a token rotated in place is the
    same daemon."""
    port = stand_in["port"]
    record = _record(project_root, port=port)
    _write_lock(project_root, record)
    stand_in["on_shutdown"] = lambda: _write_lock(
        project_root, {**record, "token": "rotated"}
    )

    assert _stop(project_root) == 1
    capsys.readouterr()


def test_no_wait_returns_at_once_with_the_request_line(
    project_root: Path, stand_in: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    port = stand_in["port"]
    _write_lock(project_root, _record(project_root, port=port))
    monkeypatch.setattr(cli, "_STOP_WAIT_SECONDS", 30.0)

    started = time.monotonic()
    rc = _stop(project_root, "--no-wait")
    elapsed = time.monotonic() - started

    out, err = capsys.readouterr()
    assert rc == 0
    assert out.splitlines() == [_TODAY.format(port=port)]
    assert err == ""
    assert stand_in["requests"] == 1
    assert elapsed < 10.0


def test_a_failed_request_reports_as_before(
    project_root: Path, short_wait: None, capsys
) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        unused_port = probe.getsockname()[1]
    _write_lock(project_root, _record(project_root, port=unused_port))

    rc = _stop(project_root)

    out, err = capsys.readouterr()
    assert rc == 1
    assert out == ""
    assert err.startswith("Shutdown request failed: ")


# ------------------------------------------- the command as its own process


def test_the_first_line_reaches_a_pipe_while_the_command_waits(
    project_root: Path, stand_in: dict[str, Any]
) -> None:
    port = stand_in["port"]
    _write_lock(project_root, _record(project_root, port=port))
    command = _spawn_stop(project_root)
    try:
        assert command.stdout is not None
        assert _read_line(command.stdout, _LINE_BOUND_S).rstrip("\n") == _FIRST.format(
            port=port
        )
        assert command.poll() is None

        _lock_path(project_root).unlink()

        out, err = command.communicate(timeout=_COMMAND_BOUND_S)
        assert command.returncode == 0, err
        assert out.splitlines() == [_SECOND]
    finally:
        _end(command)


@pytest.mark.skipif(os.name != "posix", reason="SIGINT is delivered on POSIX hosts")
def test_an_interrupt_during_the_wait_ends_with_status_130(
    project_root: Path, stand_in: dict[str, Any]
) -> None:
    port = stand_in["port"]
    _write_lock(project_root, _record(project_root, port=port))
    command = _spawn_stop(project_root, _INTERRUPTIBLE_COMMAND)
    try:
        assert command.stdout is not None
        assert _read_line(command.stdout, _LINE_BOUND_S).rstrip("\n") == _FIRST.format(
            port=port
        )

        os.kill(command.pid, signal.SIGINT)

        _out, err = command.communicate(timeout=_COMMAND_BOUND_S)
        assert command.returncode == 130
        assert "Traceback" not in err
    finally:
        _end(command)


#: The command's process sends itself SIGINT as the waiting line is written.
_INTERRUPTED_AT_THE_WAITING_LINE = (
    "import builtins, os, signal\n"
    "_print = builtins.print\n"
    "def _interrupting_print(*args, **kwargs):\n"
    "    _print(*args, **kwargs)\n"
    "    if args and str(args[0]).endswith("
    + repr(_FIRST.split("{port}", 1)[1])
    + "):\n"
    "        os.kill(os.getpid(), signal.SIGINT)\n"
    "builtins.print = _interrupting_print\n"
    + _INTERRUPTIBLE_COMMAND
)

#: The command's process sends itself SIGINT as it enters the request that
#: asks the engine to stop, which every opener makes through
#: ``OpenerDirector.open``.
_INTERRUPTED_AS_THE_REQUEST_IS_MADE = (
    "import os, signal, urllib.request\n"
    "_open = urllib.request.OpenerDirector.open\n"
    "def _interrupted_open(*args, **kwargs):\n"
    "    os.kill(os.getpid(), signal.SIGINT)\n"
    "    return _open(*args, **kwargs)\n"
    "urllib.request.OpenerDirector.open = _interrupted_open\n"
    + _INTERRUPTIBLE_COMMAND
)


@pytest.mark.skipif(os.name != "posix", reason="SIGINT is delivered on POSIX hosts")
@pytest.mark.parametrize(
    "command_text",
    [_INTERRUPTED_AT_THE_WAITING_LINE, _INTERRUPTED_AS_THE_REQUEST_IS_MADE],
    ids=["at-the-waiting-line", "as-the-request-is-made"],
)
def test_an_interrupt_before_the_wait_ends_with_status_130(
    project_root: Path, stand_in: dict[str, Any], command_text: str
) -> None:
    port = stand_in["port"]
    _write_lock(project_root, _record(project_root, port=port))
    command = _spawn_stop(project_root, command_text)
    try:
        _out, err = command.communicate(timeout=_COMMAND_BOUND_S)
        assert command.returncode == 130, err
        assert "Traceback" not in err
    finally:
        _end(command)


# ------------------------------------------------------------ a real daemon


def _wait_for_own_lock(lock: Path, pid: int, process: subprocess.Popen[bytes]) -> dict:
    deadline = time.monotonic() + _DAEMON_START_BOUND_S
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError(f"the daemon exited before publishing its lock: {process.returncode}")
        try:
            record = json.loads(lock.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            record = None
        if isinstance(record, dict) and record.get("pid") == pid:
            return record
        time.sleep(0.1)
    raise AssertionError("the daemon did not publish its lock")


def test_against_a_real_daemon_the_command_returns_once_the_lock_is_gone(
    project_root: Path, hermetic_identity_env: None
) -> None:
    BackendService(project_root).initialize_project()
    lock = _lock_path(project_root)
    lock.unlink(missing_ok=True)
    env = _child_env()
    daemon = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "openphysics.daemon",
            "--project-root",
            str(project_root),
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            "--idle-timeout-seconds",
            "0",
            "--log-level",
            "warning",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
    )
    try:
        record = _wait_for_own_lock(lock, daemon.pid, daemon)

        completed = subprocess.run(
            [sys.executable, "-c", _COMMAND, "daemon", "stop", "--project-root", str(project_root)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=env,
            timeout=_COMMAND_BOUND_S,
        )

        assert completed.returncode == 0, completed.stderr
        assert completed.stdout.splitlines() == [
            _FIRST.format(port=record["port"]),
            _SECOND,
        ]
        assert not lock.exists()
        daemon.wait(timeout=30)
    finally:
        if daemon.poll() is None:
            daemon.kill()
            daemon.wait(timeout=30)
