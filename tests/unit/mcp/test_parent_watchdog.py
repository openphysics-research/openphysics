"""The MCP server process ends with its stdio session or with its parent.

The module reads the parent process id before its package imports; ``main``
starts a daemon watchdog once the backend exists, and the watchdog exits the
process when the parent id changes, which is how a POSIX system reports that
the parent died. The module entry point leaves through ``_exit_process``
whether ``main`` returns or raises, so no non-daemon thread holds a process
that has no client, and the project log gets one line naming the reason.
"""

from __future__ import annotations

import builtins
import importlib.util
import io
import os
import threading
from pathlib import Path
from typing import Any

import pytest

from openphysics.mcp import server


class _Exited(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status


def _raise_exited(status: int) -> None:
    raise _Exited(status)


class _Logger:
    def __init__(self) -> None:
        self.records: list[tuple[str, str, dict[str, Any]]] = []

    def info(self, component: str, event: str, message: str, *, context: dict[str, Any]) -> bool:
        self.records.append((component, event, context))
        return True


class _LoggingBackend:
    def __init__(self, initialized: bool = True) -> None:
        self.logger = _Logger()
        self._initialized = initialized

    def initialized(self) -> bool:
        return self._initialized

    def prewarm_readiness(self) -> None:
        return None


def test_the_parent_pid_is_read_before_the_package_imports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Executes a fresh copy of the module source and records the order of the
    ``os.getppid()`` read and the package-relative imports."""
    order: list[object] = []
    real_import = builtins.__import__

    def recording_import(name, globals=None, locals=None, fromlist=(), level=0):
        if level > 0:
            order.append(("import", name or ",".join(fromlist or ())))
        return real_import(name, globals, locals, fromlist, level)

    def getppid() -> int:
        order.append("getppid")
        return 4242

    spec = importlib.util.spec_from_file_location(
        "openphysics.mcp._server_import_order_probe", server.__file__
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setattr(os, "getppid", getppid)
    monkeypatch.setattr(builtins, "__import__", recording_import)
    spec.loader.exec_module(module)
    monkeypatch.undo()

    assert order[0] == "getppid"
    assert ("import", "service") in order
    assert order.count("getppid") == 1
    assert module._PARENT_PID_AT_IMPORT == 4242


def test_main_starts_the_watchdog_after_the_backend_and_before_the_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[object] = []
    backend = _LoggingBackend(initialized=False)

    class _Server:
        def run(self) -> None:
            order.append("run")

    def build_backend(*args: object, **kwargs: object) -> _LoggingBackend:
        order.append("backend")
        return backend

    def build_server(service: object = None) -> _Server:
        order.append("server")
        return _Server()

    monkeypatch.setattr(server, "_PARENT_PID_AT_IMPORT", 4242)
    monkeypatch.setattr(os, "getppid", lambda: order.append("getppid") or 1)
    monkeypatch.setattr(server, "BackendService", build_backend)
    monkeypatch.setattr(server, "create_mcp_server", build_server)
    monkeypatch.setattr(server, "_post_startup_handshake", lambda backend: None)
    monkeypatch.setattr(server, "_resolve_harness_version", lambda backend: None)
    monkeypatch.setattr(server, "_prewarm_readiness", lambda backend: order.append("prewarm"))
    monkeypatch.setattr(
        server,
        "_start_parent_watchdog",
        lambda parent_pid, given: order.append(("watchdog", parent_pid, given is backend)),
    )

    assert server.main(["--project-root", str(tmp_path)]) == 0
    assert order == ["backend", ("watchdog", 4242, True), "server", "prewarm", "run"]


def test_main_logs_the_end_of_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _LoggingBackend()

    class _Server:
        def run(self) -> None:
            return None

    monkeypatch.setattr(server, "BackendService", lambda *a, **k: backend)
    monkeypatch.setattr(server, "create_mcp_server", lambda service=None: _Server())
    monkeypatch.setattr(server, "_post_startup_handshake", lambda backend: None)
    monkeypatch.setattr(server, "_resolve_harness_version", lambda backend: None)
    monkeypatch.setattr(server, "_start_parent_watchdog", lambda parent_pid, backend: None)

    assert server.main(["--project-root", str(tmp_path)]) == 0
    [(component, event, context)] = backend.logger.records
    assert (component, event) == ("mcp", "mcp_server_stopped")
    assert context["reason"] == "stdin_eof"
    assert context["pid"] == os.getpid()
    assert context["backend_version"]


def test_main_logs_a_crashed_session_and_reraises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _LoggingBackend()

    class _Server:
        def run(self) -> None:
            raise RuntimeError("the transport broke")

    monkeypatch.setattr(server, "BackendService", lambda *a, **k: backend)
    monkeypatch.setattr(server, "create_mcp_server", lambda service=None: _Server())
    monkeypatch.setattr(server, "_post_startup_handshake", lambda backend: None)
    monkeypatch.setattr(server, "_resolve_harness_version", lambda backend: None)
    monkeypatch.setattr(server, "_start_parent_watchdog", lambda parent_pid, backend: None)

    with pytest.raises(RuntimeError, match="the transport broke"):
        server.main(["--project-root", str(tmp_path)])
    [(_, event, context)] = backend.logger.records
    assert event == "mcp_server_stopped"
    assert context["reason"] == "exception"
    assert context["exception_type"] == "RuntimeError"


def test_an_uninitialized_project_gets_no_log_line() -> None:
    backend = _LoggingBackend(initialized=False)
    server._log_self_exit(backend, "stdin_eof")
    assert backend.logger.records == []


def test_the_watchdog_logs_and_exits_once_the_parent_id_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = iter([4242, 4242, 1])
    calls: list[int] = []
    backend = _LoggingBackend()

    def getppid() -> int:
        calls.append(1)
        return next(seen)

    monkeypatch.setattr(server, "_PARENT_POLL_SECONDS", 0.0)
    monkeypatch.setattr(server, "_exit_process", _raise_exited)

    with pytest.raises(_Exited) as exited:
        server._watch_parent(4242, backend, getppid)
    assert exited.value.status == 0
    assert len(calls) == 3
    [(_, event, context)] = backend.logger.records
    assert (event, context["reason"]) == ("mcp_server_stopped", "parent_gone")


def test_the_watchdog_runs_on_a_daemon_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}
    done = threading.Event()
    backend = _LoggingBackend()

    def record(parent_pid: int, given: object) -> None:
        current = threading.current_thread()
        seen.update(
            parent_pid=parent_pid, backend=given is backend, daemon=current.daemon, name=current.name
        )
        done.set()

    monkeypatch.setattr(server, "_PARENT_WATCHDOG_SUPPORTED", True)
    monkeypatch.setattr(server, "_watch_parent", record)
    server._start_parent_watchdog(4242, backend)
    assert done.wait(5)
    assert seen == {
        "parent_pid": 4242,
        "backend": True,
        "daemon": True,
        "name": "openphysics-mcp-parent-watchdog",
    }


def test_no_watchdog_starts_where_the_os_does_not_reparent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started: list[object] = []
    monkeypatch.setattr(server, "_PARENT_WATCHDOG_SUPPORTED", False)
    monkeypatch.setattr(server, "_watch_parent", lambda *args: started.append(args))
    server._start_parent_watchdog(4242, _LoggingBackend())
    assert not any(
        thread.name == "openphysics-mcp-parent-watchdog" for thread in threading.enumerate()
    )
    assert started == []


def test_the_entry_point_exits_through_the_exit_path_when_main_returns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(server, "main", lambda: 0)
    monkeypatch.setattr(server, "_exit_process", _raise_exited)
    with pytest.raises(_Exited) as exited:
        server._run_as_process()
    assert exited.value.status == 0


def test_the_entry_point_exits_through_the_exit_path_when_main_raises(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def main() -> int:
        raise RuntimeError("the transport broke")

    monkeypatch.setattr(server, "main", main)
    monkeypatch.setattr(server, "_exit_process", _raise_exited)
    with pytest.raises(_Exited) as exited:
        server._run_as_process()
    assert exited.value.status == 1
    assert "the transport broke" in capsys.readouterr().err


class _BrokenPipeStderr(io.TextIOBase):
    def write(self, text: str) -> int:
        raise BrokenPipeError(32, "Broken pipe")

    def flush(self) -> None:
        raise BrokenPipeError(32, "Broken pipe")


def test_a_broken_stderr_does_not_skip_the_exit_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The traceback write is the one unguarded write on the crash path; with
    stderr a broken pipe it must not stand between the crash and the exit,
    or a lingering non-daemon thread holds the process again."""
    release = threading.Event()
    lingering = threading.Thread(target=release.wait, args=(30,), name="lingering-worker")
    lingering.start()
    try:

        def main() -> int:
            raise RuntimeError("the transport broke")

        monkeypatch.setattr(server, "main", main)
        monkeypatch.setattr(server, "_exit_process", _raise_exited)
        monkeypatch.setattr("sys.stderr", _BrokenPipeStderr())
        with pytest.raises(_Exited) as exited:
            server._run_as_process()
        assert exited.value.status == 1
        assert lingering.is_alive()
    finally:
        release.set()
        lingering.join(5)


def test_a_usage_error_exits_the_ordinary_way(monkeypatch: pytest.MonkeyPatch) -> None:
    def main() -> int:
        raise SystemExit(2)

    monkeypatch.setattr(server, "main", main)
    monkeypatch.setattr(server, "_exit_process", _raise_exited)
    with pytest.raises(SystemExit) as exited:
        server._run_as_process()
    assert exited.value.code == 2
