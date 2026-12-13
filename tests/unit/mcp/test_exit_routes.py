"""Every way the MCP server ends begins the same way.

``_begin_exit`` claims the exit without waiting, arms a deadline that ends the
process, and stops the compute children, in that order, before the route
writes its line or prints a traceback, either of which can block. A route that
does not get the claim writes nothing and waits for the process to end.

A SIGTERM or SIGHUP is handled by starting a thread that runs the same ending,
with status 128 plus the signal's number; the handler itself does no work on
the thread it interrupted.

The directory's conftest replaces ``_begin_exit`` and
``_install_exit_signal_handlers`` for every test; the tests of the real
functions take them back and undo what they did.
"""

from __future__ import annotations

import os
import signal
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from openphysics.capabilities import _compute_children
from openphysics.mcp import server

#: The real functions, read before any test's fixture replaces them.
_REAL_BEGIN_EXIT = server._begin_exit
_REAL_INSTALL_HANDLERS = server._install_exit_signal_handlers


class _Exited(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status


class _Waited(Exception):
    pass


def _raise_exited(status: int) -> None:
    raise _Exited(status)


def _raise_waited() -> None:
    raise _Waited()


class _Logger:
    def __init__(self) -> None:
        self.records: list[tuple[str, dict[str, Any]]] = []

    def info(self, component: str, event: str, message: str, *, context: dict[str, Any]) -> bool:
        self.records.append((event, context))
        return True


class _Backend:
    def __init__(self) -> None:
        self.logger = _Logger()

    def initialized(self) -> bool:
        return True

    def prewarm_readiness(self) -> None:
        return None


@pytest.fixture
def real_begin_exit(monkeypatch: pytest.MonkeyPatch):
    """The real ``_begin_exit`` over a registry of the test's own, with a
    deadline far enough out that the test ends first; afterwards the timer is
    cancelled, the claim released and its thread forgotten."""
    monkeypatch.setattr(server, "_begin_exit", _REAL_BEGIN_EXIT)
    monkeypatch.setattr(server, "_EXIT_DEADLINE_S", 600.0)
    monkeypatch.setattr(_compute_children, "_REGISTRY", _compute_children._Registry())
    try:
        yield
    finally:
        timer = server._EXIT_DEADLINE
        if timer is not None:
            timer.cancel()
        server._EXIT_DEADLINE = None
        server._EXIT_CLAIM_THREAD = None
        if server._EXIT_LOCK.locked():
            server._EXIT_LOCK.release()


def _record_sweeps(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    sweeps: list[dict[str, Any]] = []

    def stop_all(grace_seconds: float = 0.5) -> None:
        timer = server._EXIT_DEADLINE
        sweeps.append(
            {
                "armed": timer is not None and timer.is_alive(),
                "claimed": server._EXIT_LOCK.locked(),
                "thread": threading.get_ident(),
            }
        )

    monkeypatch.setattr(_compute_children, "stop_all", stop_all)
    return sweeps


def test_the_first_caller_claims_arms_the_deadline_and_then_sweeps(
    real_begin_exit: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fails where the sweep runs before the deadline is armed: a sweep that
    blocks then holds the process with nothing to end it."""
    sweeps = _record_sweeps(monkeypatch)
    assert server._begin_exit(7) is True
    assert sweeps == [{"armed": True, "claimed": True, "thread": threading.get_ident()}]
    timer = server._EXIT_DEADLINE
    assert timer is not None and timer.daemon
    assert timer.interval == 600.0
    assert timer.args == (7,)
    assert server._EXIT_CLAIM_THREAD == threading.get_ident()


def test_the_claimant_calling_again_does_nothing(
    real_begin_exit: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fails where a second call by the claimant arms another deadline or
    sweeps again: ``_exit_process`` calls it after every route has."""
    sweeps = _record_sweeps(monkeypatch)
    assert server._begin_exit(0) is True
    timer = server._EXIT_DEADLINE
    assert server._begin_exit(1) is True
    assert server._EXIT_DEADLINE is timer
    assert len(sweeps) == 1


def test_another_thread_finds_the_claim_taken_without_waiting(
    real_begin_exit: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fails where the claim is taken by waiting: the losing thread, a signal's
    among them, would block on a lock that is never released."""
    sweeps = _record_sweeps(monkeypatch)
    assert server._begin_exit(0) is True
    answers: list[bool] = []
    other = threading.Thread(
        target=lambda: answers.append(server._begin_exit(143)), daemon=True
    )
    other.start()
    other.join(2)
    assert not other.is_alive(), "the second caller waited on the claim"
    assert answers == [False]
    assert len(sweeps) == 1
    assert server._EXIT_DEADLINE is not None and server._EXIT_DEADLINE.args == (0,)


def test_the_deadline_is_three_seconds() -> None:
    """Fails where the deadline is not three seconds, the bound inside which
    the sweep, the line, the hooks and the flush run, and to which the process
    tests' margin adds their allowance for a loaded host."""
    assert server._EXIT_DEADLINE_S == 3.0


def test_a_deadline_that_cannot_be_armed_sweeps_and_leaves_at_once(
    real_begin_exit: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fails where a timer that cannot be started is passed over: nothing
    then bounds the line, the hooks or the flush, and a full pipe holds the
    process for ever."""
    sweeps = _record_sweeps(monkeypatch)

    class _NoTimer:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.daemon = False

        def start(self) -> None:
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(
        server,
        "threading",
        SimpleNamespace(get_ident=threading.get_ident, Timer=_NoTimer),
    )
    monkeypatch.setattr(server, "os", SimpleNamespace(_exit=_raise_exited))
    with pytest.raises(_Exited) as exited:
        server._begin_exit(143)
    assert exited.value.status == 143
    assert len(sweeps) == 1


def test_a_thread_that_lost_the_claim_waits_for_good(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fails where the wait of a route that lost the claim returns: that route
    then writes its own line and leaves, with its own status, in the middle of
    the exit that holds the claim."""
    naps: list[float] = []

    class _Done(Exception):
        pass

    def sleep(seconds: float) -> None:
        naps.append(seconds)
        if len(naps) == 3:
            raise _Done()

    monkeypatch.setattr(server, "time", SimpleNamespace(sleep=sleep))
    with pytest.raises(_Done):
        server._wait_for_the_exit()
    assert len(naps) == 3


def _order_recorder(
    monkeypatch: pytest.MonkeyPatch, backend: _Backend, answer: bool = True
) -> list[tuple[str, Any]]:
    order: list[tuple[str, Any]] = []

    def begin_exit(status: int) -> bool:
        order.append(("begin", status, len(backend.logger.records)))
        return answer

    monkeypatch.setattr(server, "_begin_exit", begin_exit)
    return order


def test_the_watchdog_claims_the_exit_before_its_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fails where the watchdog writes its line before it claims the exit:
    the line can block, with no deadline armed and no kernel stopped."""
    backend = _Backend()
    order = _order_recorder(monkeypatch, backend)
    monkeypatch.setattr(server, "_PARENT_POLL_SECONDS", 0.0)
    monkeypatch.setattr(server, "_exit_process", _raise_exited)
    with pytest.raises(_Exited):
        server._watch_parent(4242, backend, lambda: 1)
    assert order == [("begin", 0, 0)]
    assert [event for event, _ in backend.logger.records] == ["mcp_server_stopped"]


def _serve(monkeypatch: pytest.MonkeyPatch, backend: _Backend, run: Any) -> None:
    class _Server:
        def run(self) -> None:
            run()

    monkeypatch.setattr(server, "BackendService", lambda *a, **k: backend)
    monkeypatch.setattr(server, "create_mcp_server", lambda service=None: _Server())
    monkeypatch.setattr(server, "_post_startup_handshake", lambda backend: None)
    monkeypatch.setattr(server, "_resolve_harness_version", lambda backend: None)
    monkeypatch.setattr(server, "_start_parent_watchdog", lambda parent_pid, backend: None)


def test_end_of_file_claims_the_exit_before_its_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fails where the end-of-file line comes before the claim."""
    backend = _Backend()
    order = _order_recorder(monkeypatch, backend)
    _serve(monkeypatch, backend, lambda: None)
    assert server.main(["--project-root", str(tmp_path)]) == 0
    assert order == [("begin", 0, 0)]
    assert [context["reason"] for _, context in backend.logger.records] == ["stdin_eof"]


def test_a_crash_in_the_session_claims_the_exit_before_its_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fails where the crash line comes before the claim, or the claim
    arms another status than the crash route's."""
    backend = _Backend()
    order = _order_recorder(monkeypatch, backend)

    def run() -> None:
        raise RuntimeError("the transport broke")

    _serve(monkeypatch, backend, run)
    with pytest.raises(RuntimeError):
        server.main(["--project-root", str(tmp_path)])
    assert order == [("begin", 1, 0)]
    assert [context["reason"] for _, context in backend.logger.records] == ["exception"]


@pytest.mark.parametrize(
    ("code", "status"), [(5, 5), (None, 0), ("a message", 1)], ids=["int", "none", "text"]
)
def test_a_system_exit_out_of_the_session_keeps_its_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: Any, status: int
) -> None:
    """A ``SystemExit`` leaves by the ordinary interpreter exit. Fails where
    the deadline armed on its way would end the process with another status
    than the interpreter gives it."""
    backend = _Backend()
    order = _order_recorder(monkeypatch, backend)

    def run() -> None:
        raise SystemExit(code)

    _serve(monkeypatch, backend, run)
    with pytest.raises(SystemExit):
        server.main(["--project-root", str(tmp_path)])
    assert order == [("begin", status, 0)]


def test_a_crash_before_main_could_claim_claims_before_its_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Fails where the traceback is printed before the claim: on a stderr
    pipe nobody reads the print blocks with nothing armed."""
    order: list[tuple[str, Any]] = []

    def begin_exit(status: int) -> bool:
        order.append(("begin", status, capsys.readouterr().err))
        return True

    def main() -> int:
        raise RuntimeError("no backend")

    monkeypatch.setattr(server, "_begin_exit", begin_exit)
    monkeypatch.setattr(server, "main", main)
    monkeypatch.setattr(server, "_exit_process", _raise_exited)
    with pytest.raises(_Exited) as exited:
        server._run_as_process()
    assert exited.value.status == 1
    assert order == [("begin", 1, "")]
    assert "no backend" in capsys.readouterr().err


def test_a_route_that_loses_the_claim_writes_nothing_and_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fails where a route that lost the claim writes its own line: one stop
    writes one line."""
    backend = _Backend()
    _order_recorder(monkeypatch, backend, answer=False)
    monkeypatch.setattr(server, "_wait_for_the_exit", _raise_waited)
    monkeypatch.setattr(server, "_exit_process", _raise_exited)
    monkeypatch.setattr(server, "_PARENT_POLL_SECONDS", 0.0)
    with pytest.raises(_Waited):
        server._watch_parent(4242, backend, lambda: 1)
    _serve(monkeypatch, backend, lambda: None)
    with pytest.raises(_Waited):
        server.main(["--project-root", str(tmp_path)])
    assert backend.logger.records == []


def test_exit_process_begins_the_exit_where_its_thread_holds_no_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fails where ``_exit_process`` takes the claim by waiting, or leaves
    without one: a thread that lost the claim must wait for the exit."""
    calls: list[Any] = []

    def begin_exit(status: int) -> bool:
        calls.append(("begin", status))
        return False

    monkeypatch.setattr(server, "_begin_exit", begin_exit)
    monkeypatch.setattr(server, "_wait_for_the_exit", _raise_waited)
    with pytest.raises(_Waited):
        server._exit_process(3)
    assert calls == [("begin", 3)]


_HANDLED_SIGNALS = [signal.SIGTERM, *([signal.SIGHUP] if hasattr(signal, "SIGHUP") else [])]


@pytest.fixture
def restored_dispositions():
    saved = {signum: signal.getsignal(signum) for signum in _HANDLED_SIGNALS}
    try:
        yield
    finally:
        for signum, disposition in saved.items():
            signal.signal(signum, disposition)


def test_the_handlers_take_sigterm_and_sighup(restored_dispositions: None) -> None:
    """Fails where a signal is left at its default disposition, which ends the
    process with no exit hook run."""
    for signum in _HANDLED_SIGNALS:
        signal.signal(signum, signal.SIG_DFL)
    _REAL_INSTALL_HANDLERS()
    for signum in _HANDLED_SIGNALS:
        assert signal.getsignal(signum) is server._on_exit_signal


@pytest.mark.skipif(sys.platform == "win32", reason="no SIGHUP")
def test_a_signal_ignored_at_start_stays_ignored(restored_dispositions: None) -> None:
    """Fails where the handler replaces ``SIG_IGN``."""
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    _REAL_INSTALL_HANDLERS()
    assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
    assert signal.getsignal(signal.SIGTERM) is server._on_exit_signal


def test_the_handler_starts_the_exit_on_another_thread_and_returns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fails where the handler runs the exit itself: it runs on the thread it
    interrupted, which may hold a lock the exit takes or be writing to a pipe
    nobody reads."""
    ran = threading.Event()
    seen: list[tuple[int, int]] = []

    def exit_on_signal(signum: int) -> None:
        seen.append((signum, threading.get_ident()))
        ran.set()

    monkeypatch.setattr(server, "_exit_on_signal", exit_on_signal)
    assert server._on_exit_signal(signal.SIGTERM, None) is None
    assert ran.wait(5)
    [(signum, ident)] = seen
    assert signum == signal.SIGTERM
    assert ident != threading.get_ident()


def test_a_handler_that_cannot_start_a_thread_leaves_with_the_signal_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fails where a handler that cannot start its thread returns, leaving a
    signal that asked the process to end without effect."""
    left: list[int] = []

    def no_thread(*args: Any) -> None:
        raise RuntimeError("can't start new thread")

    def leave(status: int) -> None:
        left.append(status)

    with monkeypatch.context() as patched:
        patched.setattr(server._thread, "start_new_thread", no_thread)
        patched.setattr(os, "_exit", leave)
        server._on_exit_signal(signal.SIGTERM, None)
    assert left == [128 + signal.SIGTERM]


def test_the_signal_route_claims_then_writes_one_line_naming_the_signal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fails where the signal's line comes before the claim, or does not name
    the signal."""
    backend = _Backend()
    order = _order_recorder(monkeypatch, backend)
    monkeypatch.setattr(server, "_EXIT_BACKEND", backend)
    monkeypatch.setattr(server, "_exit_process", _raise_exited)
    with pytest.raises(_Exited) as exited:
        server._exit_on_signal(signal.SIGTERM)
    assert exited.value.status == 128 + signal.SIGTERM
    assert order == [("begin", 128 + signal.SIGTERM, 0)]
    [(event, context)] = backend.logger.records
    assert event == "mcp_server_stopped"
    assert (context["reason"], context["signal"]) == ("signal", "SIGTERM")


def test_a_signal_before_the_backend_exists_ends_with_no_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fails where the signal route needs a backend to end the process."""
    logged: list[Any] = []
    monkeypatch.setattr(server, "_log_self_exit", lambda *a, **k: logged.append(a))
    monkeypatch.setattr(server, "_exit_process", _raise_exited)
    with pytest.raises(_Exited) as exited:
        server._exit_on_signal(signal.SIGTERM)
    assert exited.value.status == 128 + signal.SIGTERM
    assert logged == []


def test_a_signal_that_finds_the_exit_claimed_ends_its_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fails where a later signal, or a signal during another route's exit,
    goes on to write a line of its own or to change the status."""
    backend = _Backend()
    _order_recorder(monkeypatch, backend, answer=False)
    monkeypatch.setattr(server, "_EXIT_BACKEND", backend)
    monkeypatch.setattr(server, "_exit_process", _raise_exited)
    assert server._exit_on_signal(signal.SIGTERM) is None
    assert backend.logger.records == []


def test_the_entry_point_installs_the_handlers_before_main(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fails where the handlers are installed late: a signal during the start
    would end the process with no exit run."""
    order: list[str] = []
    monkeypatch.setattr(server, "_install_exit_signal_handlers", lambda: order.append("handlers"))
    monkeypatch.setattr(server, "main", lambda: order.append("main") or 0)
    monkeypatch.setattr(server, "_exit_process", _raise_exited)
    with pytest.raises(_Exited):
        server._run_as_process()
    assert order == ["handlers", "main"]
