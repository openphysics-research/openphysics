"""Stopping the engine waits for the work already writing into the project.

``POST /admin/shutdown`` used to answer at once while a compose pass kept
writing the harness's agent files on a detached thread. A user who stops the
engine to move the project, or to edit those files by hand, was racing a writer
they had been told was gone. The lifespan's ``finally`` now holds shutdown until
the compose seam is idle and nothing is writing the project's Python
environment, both inside one bound.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from openphysics import daemon
from openphysics.daemon_runtime import DaemonRuntime
from openphysics.skills.compose_coordinator import ComposeCoordinator


class _Logger:
    """Captures the rows the wait writes, in order."""

    def __init__(self) -> None:
        self.rows: list[tuple[str, str, dict[str, Any]]] = []

    def _record(self, level: str):
        def _log(_area: str, event: str, _message: str, context=None) -> None:
            self.rows.append((level, event, dict(context or {})))

        return _log

    def __getattr__(self, level: str):
        if level in {"info", "warning", "error", "debug"}:
            return self._record(level)
        raise AttributeError(level)


class _Paths:
    def __init__(self, root: Path) -> None:
        self.root = root


class _Backend:
    """The three things the wait reads off a backend."""

    def __init__(
        self,
        root: Path,
        *,
        coordinator: ComposeCoordinator | None = None,
        writing: threading.Event | None = None,
    ) -> None:
        self.paths = _Paths(root)
        self.logger = _Logger()
        self._compose_coordinator = coordinator
        self._writing = writing

    def initialized(self) -> bool:
        return True

    def project_venv_write_in_flight(self) -> bool:
        return self._writing is not None and self._writing.is_set()


def _coordinator(
    hashes: list[str], gate: dict[str, threading.Event]
) -> ComposeCoordinator:
    """A seam whose passes block until the test releases them by inputs hash."""

    def _signals(_options: dict[str, Any]) -> tuple[str, str | None]:
        return hashes[-1], None

    def _compose(trigger: str, _options: dict[str, Any]) -> dict[str, Any]:
        gate[hashes[-1]].wait(10.0)
        return {"ok": True, "trigger": trigger}

    return ComposeCoordinator(signals=_signals, compose=_compose)


async def _settled(task: asyncio.Task[None], *, ticks: int = 400) -> bool:
    for _ in range(ticks):
        if task.done():
            return True
        await asyncio.sleep(0.005)
    return task.done()


@pytest.mark.asyncio
async def test_no_work_in_flight_is_not_delayed(project_root: Path) -> None:
    backend = _Backend(project_root)
    await asyncio.wait_for(daemon._await_work_in_flight(backend, None), timeout=2.0)
    assert backend.logger.rows == []


@pytest.mark.asyncio
async def test_shutdown_waits_for_a_compose_pass_in_flight(project_root: Path) -> None:
    gate = {"h1": threading.Event()}
    coordinator = _coordinator(["h1"], gate)
    backend = _Backend(project_root, coordinator=coordinator)
    coordinator.request(trigger="reconcile", wait=False)
    await _settled(asyncio.ensure_future(asyncio.sleep(0)), ticks=1)
    assert coordinator.state() in {"pending", "running"}

    wait = asyncio.ensure_future(daemon._await_work_in_flight(backend, None))
    assert not await _settled(wait, ticks=20), "shutdown ran over a live compose pass"
    gate["h1"].set()
    assert await _settled(wait), "shutdown never resumed after the pass settled"
    await wait


@pytest.mark.asyncio
async def test_a_retained_rerun_extends_the_wait(project_root: Path) -> None:
    """The case a single wait on one flight's event passes and the loop catches.

    ``_settle`` clears the flight and sets its event *before* it starts the
    rerun a retained demand asked for, so one wait returns at exactly the
    moment the next writer begins.
    """
    gate = {"h1": threading.Event(), "h2": threading.Event()}
    hashes = ["h1"]
    coordinator = _coordinator(hashes, gate)
    backend = _Backend(project_root, coordinator=coordinator)
    coordinator.request(trigger="startup", wait=False)
    # A demand the running pass does not cover: retained as the one rerun.
    hashes.append("h2")
    assert coordinator.request(trigger="settings", wait=False).status == "queued"

    wait = asyncio.ensure_future(daemon._await_work_in_flight(backend, None))
    gate["h1"].set()
    assert not await _settled(wait, ticks=60), "the wait missed the retained rerun"
    gate["h2"].set()
    assert await _settled(wait), "shutdown never resumed after the rerun settled"
    await wait


@pytest.mark.asyncio
async def test_a_pass_that_raises_still_releases_the_wait(project_root: Path) -> None:
    release = threading.Event()

    def _signals(_options: dict[str, Any]) -> tuple[str, str | None]:
        return "h1", None

    def _compose(_trigger: str, _options: dict[str, Any]) -> dict[str, Any]:
        release.wait(10.0)
        raise RuntimeError("the pass exploded")

    coordinator = ComposeCoordinator(signals=_signals, compose=_compose)
    backend = _Backend(project_root, coordinator=coordinator)
    coordinator.request(trigger="reconcile", wait=False)

    wait = asyncio.ensure_future(daemon._await_work_in_flight(backend, None))
    assert not await _settled(wait, ticks=20)
    release.set()
    assert await _settled(wait), "a crashed pass left shutdown parked"
    await wait


@pytest.mark.asyncio
async def test_shutdown_waits_for_a_project_environment_write(project_root: Path) -> None:
    writing = threading.Event()
    writing.set()
    backend = _Backend(project_root, writing=writing)

    wait = asyncio.ensure_future(daemon._await_work_in_flight(backend, None))
    assert not await _settled(wait, ticks=20), "shutdown ran over a live writer"
    writing.clear()
    assert await _settled(wait), "shutdown never resumed after the write settled"
    await wait


@pytest.mark.asyncio
async def test_both_in_flight_are_waited_out_inside_one_bound(
    project_root: Path,
) -> None:
    gate = {"h1": threading.Event()}
    coordinator = _coordinator(["h1"], gate)
    writing = threading.Event()
    writing.set()
    backend = _Backend(project_root, coordinator=coordinator, writing=writing)
    coordinator.request(trigger="reconcile", wait=False)

    wait = asyncio.ensure_future(daemon._await_work_in_flight(backend, None))
    assert not await _settled(wait, ticks=20)
    gate["h1"].set()
    # The compose leg is clear; the environment leg is not, so the wait stands.
    assert not await _settled(wait, ticks=40), "the environment leg was skipped"
    writing.clear()
    assert await _settled(wait), "shutdown never resumed after both settled"
    await wait


@pytest.mark.asyncio
async def test_the_bound_expires_and_shutdown_proceeds(
    project_root: Path, monkeypatch
) -> None:
    monkeypatch.setattr(daemon, "_SHUTDOWN_WAIT_BOUND_SECONDS", 0.25)
    monkeypatch.setattr(daemon, "_SHUTDOWN_WAIT_PROGRESS_SECONDS", 0.05)
    gate = {"h1": threading.Event()}
    coordinator = _coordinator(["h1"], gate)
    backend = _Backend(project_root, coordinator=coordinator)
    coordinator.request(trigger="reconcile", wait=False)

    try:
        await asyncio.wait_for(daemon._await_work_in_flight(backend, None), timeout=5.0)
    finally:
        gate["h1"].set()

    expired = [row for row in backend.logger.rows if row[1] == "daemon_shutdown_wait_expired"]
    assert expired, "a wait that ran out is never silent"
    level, _event, context = expired[0]
    assert level == "error"
    assert context["wait"] == "compose"
    assert context["trigger"] == "reconcile"
    assert context["age_seconds"] >= 0.0
    assert context["bound_seconds"] == 0.25
    progress = [row for row in backend.logger.rows if row[1] == "daemon_shutdown_waiting"]
    assert progress, "a wait that outlives its progress cadence says so"


@pytest.mark.asyncio
async def test_the_environment_bound_expires_and_shutdown_proceeds(
    project_root: Path, monkeypatch
) -> None:
    monkeypatch.setattr(daemon, "_SHUTDOWN_WAIT_BOUND_SECONDS", 0.25)
    monkeypatch.setattr(daemon, "_SHUTDOWN_WAIT_PROGRESS_SECONDS", 0.05)
    writing = threading.Event()
    writing.set()
    backend = _Backend(project_root, writing=writing)

    await asyncio.wait_for(daemon._await_work_in_flight(backend, None), timeout=5.0)

    expired = [row for row in backend.logger.rows if row[1] == "daemon_shutdown_wait_expired"]
    assert expired, "an environment wait that ran out is never silent"
    assert expired[0][0] == "error"
    assert expired[0][2]["wait"] == "project_venv"


@pytest.mark.asyncio
async def test_the_wait_runs_before_the_stop_flag_and_the_cancellations(
    project_root: Path, monkeypatch
) -> None:
    """Order matters: the compose thread is not a task the loop can cancel, so
    setting the stop flag first would race a pass mid-write."""
    from openphysics.service import BackendService

    service = BackendService(project_root, process="daemon")
    service.initialize_project()
    order: list[str] = []

    async def _no_startup(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(daemon, "_startup_derivations", _no_startup)
    monkeypatch.setattr(service, "wait_for_readiness_refresh", lambda: None)

    class _RecordingFlag:
        def set(self) -> None:
            order.append("stop_flag")

        def is_set(self) -> bool:
            return False

    monkeypatch.setattr(service, "_stop_requested", _RecordingFlag(), raising=False)

    gate = {"h1": threading.Event()}
    hashes = ["h1"]

    def _signals(_options: dict[str, Any]) -> tuple[str, str | None]:
        return hashes[-1], None

    def _compose(trigger: str, _options: dict[str, Any]) -> dict[str, Any]:
        gate["h1"].wait(10.0)
        order.append("pass_settled")
        return {"ok": True, "trigger": trigger}

    coordinator = ComposeCoordinator(signals=_signals, compose=_compose)
    service._compose_coordinator = coordinator

    app = daemon.create_app(service=service)
    context = app.router.lifespan_context(app)
    await context.__aenter__()
    coordinator.request(trigger="reconcile", wait=False)
    exiting = asyncio.ensure_future(context.__aexit__(None, None, None))
    assert not await _settled(exiting, ticks=20), "the lifespan exited over a live pass"
    gate["h1"].set()
    assert await _settled(exiting, ticks=600), "the lifespan never finished shutting down"
    await exiting

    assert order[:2] == ["pass_settled", "stop_flag"]


def test_the_environment_leg_reads_a_reader_the_service_actually_has() -> None:
    """The leg skips a backend that cannot answer, which is right for a double
    and wrong for a rename: a renamed reader would disable the wait in silence."""
    from openphysics.service import BackendService

    assert callable(getattr(BackendService, "project_venv_write_in_flight", None))


# --- the stream that would otherwise park the shutdown ahead of the wait -----
#
# `uvicorn.Server.shutdown()` drains its open connections before it calls
# `lifespan.shutdown()`, and an `/events` stream that watches only
# `request.is_disconnected()` never ends — so a second editor window's stream
# held the drain, and the wait above never started at all. The stream now checks
# the server's exit flag on the same tick.


class _ConnectedRequest:
    async def is_disconnected(self) -> bool:
        return False


async def _events_frames(app: Any) -> Any:
    endpoint = next(
        route.endpoint
        for route in app.routes
        if getattr(route, "path", None) == "/events"
    )
    response = await endpoint(_ConnectedRequest())
    return response.body_iterator.__aiter__()


async def _next_frame(frames: Any) -> str | None:
    """The next frame, or ``None`` when the stream ended instead."""
    try:
        return await asyncio.wait_for(frames.__anext__(), timeout=5)
    except StopAsyncIteration:
        return None


def _sse_app(project_root: Path, monkeypatch, runtime: Any = None) -> Any:
    from openphysics.service import BackendService
    from openphysics.store import ensure_project

    async def _immediate_tick(_waiter: Any, **_kwargs: Any) -> bool:
        await asyncio.sleep(0)
        return False

    monkeypatch.setattr(daemon, "_wait_for_tick", _immediate_tick)
    ensure_project(project_root)
    backend = BackendService(project_root, process="daemon")
    return daemon.create_app(service=backend, runtime=runtime)


@pytest.mark.asyncio
async def test_the_events_stream_ends_when_the_server_is_exiting(
    project_root: Path, monkeypatch
) -> None:
    app = _sse_app(project_root, monkeypatch)
    server = SimpleNamespace(should_exit=False)
    app.state.server = server

    frames = await _events_frames(app)
    try:
        for _ in range(3):
            assert await _next_frame(frames) is not None, (
                "a stream must not end while the server is running"
            )
        server.should_exit = True
        assert await _next_frame(frames) is None, (
            "an open stream parks uvicorn's connection drain, which runs before "
            "the lifespan shutdown the wait lives in"
        )
    finally:
        with contextlib.suppress(Exception):
            await frames.aclose()


@pytest.mark.asyncio
async def test_the_stream_deregisters_on_the_shutdown_exit_too(
    project_root: Path, monkeypatch
) -> None:
    """The new exit runs the same ``finally`` the disconnect exit does."""
    runtime = DaemonRuntime(
        project_root,
        host="127.0.0.1",
        port=0,
        idle_timeout_seconds=0.0,
        lock_check_interval_seconds=2.0,
    )
    app = _sse_app(project_root, monkeypatch, runtime=runtime)
    server = SimpleNamespace(should_exit=False)
    app.state.server = server

    frames = await _events_frames(app)
    assert await _next_frame(frames) is not None
    assert runtime.open_streams == 1
    assert len(runtime._waiters) == 1

    server.should_exit = True
    assert await _next_frame(frames) is None
    assert runtime.open_streams == 0, "the stream never deregistered"
    assert runtime._waiters == set(), "the wake channel outlived its loop"


@pytest.mark.asyncio
async def test_an_app_with_no_server_reference_is_never_exiting(
    project_root: Path, monkeypatch
) -> None:
    """``create_app`` alone registers no server; a stream must read that as
    running rather than raising or ending at once."""
    app = _sse_app(project_root, monkeypatch)
    assert getattr(app.state, "server", None) is None

    frames = await _events_frames(app)
    try:
        for _ in range(3):
            assert await _next_frame(frames) is not None
    finally:
        with contextlib.suppress(Exception):
            await frames.aclose()


def test_the_connection_drain_is_bounded() -> None:
    """The backstop under the stream fix, for any other long-lived connection.

    The extension gives the stop ``ENGINE_STOP_CONFIRM_MS`` (130 s); the wait is
    bounded at 120 s and the drain runs before it, so the drain's own ceiling is
    what has to keep the pair inside that budget.
    """
    import inspect

    source = inspect.getsource(daemon.run_daemon)
    assert "timeout_graceful_shutdown=5" in source
    assert 5 + daemon._SHUTDOWN_WAIT_BOUND_SECONDS <= 130.0


# --- the environment leg's own completion can start a compose ----------------
#
# The two legs ran once each, compose first. But a writer finishing the project
# environment is itself a reason for a compose to start: both workers end by
# bumping the `settings` revision, and the reconcile loop — which this wait runs
# *ahead of*, so it is still live — turns that into a `request_compose` on a
# later tick. A compose that starts then began after the compose leg had already
# returned idle, and the daemon shut down over it.


class _VenvWriterThatStartsACompose:
    """A backend whose environment write, on clearing, lets a compose begin.

    Models the real sequence without the reconcile loop's machinery: the
    environment worker's terminal step bumps the `settings` revision, and the
    still-running reconciler composes for it. What matters to the wait is only
    that the compose becomes in-flight *after* the compose leg has passed.
    """

    def __init__(self, root: Path, coordinator: ComposeCoordinator) -> None:
        self.paths = _Paths(root)
        self.logger = _Logger()
        self._compose_coordinator = coordinator
        self._writes_left = 3
        self.compose_started = False

    def initialized(self) -> bool:
        return True

    def project_venv_write_in_flight(self) -> bool:
        if self._writes_left > 0:
            self._writes_left -= 1
            return True
        if not self.compose_started:
            self.compose_started = True
            # The revision bump the finishing worker just made, picked up.
            self._compose_coordinator.request(trigger="derivation:settings", wait=False)
        return False


@pytest.mark.asyncio
async def test_a_compose_started_by_the_environment_leg_still_holds_the_shutdown(
    project_root: Path,
) -> None:
    gate = {"h1": threading.Event()}
    coordinator = _coordinator(["h1"], gate)
    backend = _VenvWriterThatStartsACompose(project_root, coordinator)

    wait = asyncio.ensure_future(daemon._await_work_in_flight(backend, None))
    assert not await _settled(wait, ticks=60), (
        "the daemon shut down while a compose pass it had already stopped "
        "watching for was writing the harness's agent files"
    )
    assert backend.compose_started, "the case under test never armed"
    assert coordinator.state() != "idle"
    gate["h1"].set()
    assert await _settled(wait), "shutdown never resumed after the late pass settled"
    await wait


@pytest.mark.asyncio
async def test_the_loop_does_not_extend_the_bound(
    project_root: Path, monkeypatch
) -> None:
    """One deadline, computed once. Legs that keep feeding each other must not
    buy themselves a fresh bound each time round."""
    monkeypatch.setattr(daemon, "_SHUTDOWN_WAIT_BOUND_SECONDS", 0.4)
    monkeypatch.setattr(daemon, "_SHUTDOWN_WAIT_PROGRESS_SECONDS", 0.05)

    class _NeverSettles:
        """Both readers always report work, so only the bound can end this."""

        def __init__(self, root: Path) -> None:
            self.paths = _Paths(root)
            self.logger = _Logger()
            self._compose_coordinator = None

        def initialized(self) -> bool:
            return True

        def project_venv_write_in_flight(self) -> bool:
            return True

    backend = _NeverSettles(project_root)
    started = time.monotonic()
    await asyncio.wait_for(daemon._await_work_in_flight(backend, None), timeout=10.0)
    elapsed = time.monotonic() - started

    assert elapsed < 2.0, f"the loop extended the bound: {elapsed:.2f}s for a 0.4s bound"
    expired = [
        row for row in backend.logger.rows if row[1] == "daemon_shutdown_wait_expired"
    ]
    assert expired, "a wait that ran out is never silent"
    assert expired[0][2]["wait"] == "project_venv"


def test_the_install_actions_own_compose_runs_inside_the_environment_window() -> None:
    """Why the Install route needs no loop of its own, pinned so it stays true.

    ``_finish_install_job`` composes through ``request_compose`` with ``wait``
    left true, and an owning demand runs its pass *inline on the calling
    thread* — the install worker, still inside the write-counter window. Were
    that hand-off ever made detached, the install would start a compose the
    environment leg no longer covers, and this file's other new test is what
    would then be carrying the daemon.
    """
    import inspect

    from openphysics.service import BackendService
    from openphysics.skills.compose_coordinator import ComposeCoordinator

    finish = inspect.getsource(BackendService._finish_install_job)
    assert "request_compose(" in finish
    assert "wait=" not in finish, "an install compose that stopped waiting"
    request = inspect.getsource(ComposeCoordinator.request)
    assert "if wait:\n                    return self._run_pass(owner, options)" in request


@pytest.mark.asyncio
async def test_a_blown_bound_records_both_legs(project_root: Path, monkeypatch) -> None:
    """What the daemon walked out over, not just what it noticed first.

    The compose leg gives up and ends the wait, but the environment was being
    written too. Returning on the first give-up would report only the compose
    and lose the more alarming half.
    """
    monkeypatch.setattr(daemon, "_SHUTDOWN_WAIT_BOUND_SECONDS", 0.25)
    monkeypatch.setattr(daemon, "_SHUTDOWN_WAIT_PROGRESS_SECONDS", 0.05)
    gate = {"h1": threading.Event()}
    coordinator = _coordinator(["h1"], gate)
    writing = threading.Event()
    writing.set()
    backend = _Backend(project_root, coordinator=coordinator, writing=writing)
    coordinator.request(trigger="reconcile", wait=False)

    try:
        await asyncio.wait_for(daemon._await_work_in_flight(backend, None), timeout=5.0)
    finally:
        gate["h1"].set()

    legs = [
        row[2]["wait"]
        for row in backend.logger.rows
        if row[1] == "daemon_shutdown_wait_expired"
    ]
    assert legs == ["compose", "project_venv"], (
        f"both writers were live when the bound blew; recorded: {legs}"
    )


@pytest.mark.asyncio
async def test_a_clear_second_leg_adds_no_expiry_row(
    project_root: Path, monkeypatch
) -> None:
    """The other half of the same rule: nothing was writing, nothing is said."""
    monkeypatch.setattr(daemon, "_SHUTDOWN_WAIT_BOUND_SECONDS", 0.25)
    monkeypatch.setattr(daemon, "_SHUTDOWN_WAIT_PROGRESS_SECONDS", 0.05)
    gate = {"h1": threading.Event()}
    coordinator = _coordinator(["h1"], gate)
    backend = _Backend(project_root, coordinator=coordinator)
    coordinator.request(trigger="reconcile", wait=False)

    try:
        await asyncio.wait_for(daemon._await_work_in_flight(backend, None), timeout=5.0)
    finally:
        gate["h1"].set()

    legs = [
        row[2]["wait"]
        for row in backend.logger.rows
        if row[1] == "daemon_shutdown_wait_expired"
    ]
    assert legs == ["compose"]


@pytest.mark.asyncio
async def test_the_progress_cadence_belongs_to_the_wait_not_to_a_leg(
    project_root: Path, monkeypatch
) -> None:
    """One wait, one cadence, measured from when the user asked to stop.

    The environment writer here settles and restarts faster than the progress
    interval, so the loop re-enters the leg again and again without any single
    entry lasting 5 s. A cadence owned by the leg restarts on each entry and so
    reports nothing at all, however long the user has been waiting; a cadence
    owned by the wait keeps firing, and its `waited_seconds` keeps climbing.
    """
    monkeypatch.setattr(daemon, "_SHUTDOWN_WAIT_BOUND_SECONDS", 1.0)
    monkeypatch.setattr(daemon, "_SHUTDOWN_WAIT_PROGRESS_SECONDS", 0.1)

    class _StutteringWriter:
        """Clears twice, at known readings, then writes on to the bound.

        The two clearings send the loop round, so the environment leg is
        entered three times over one wait — which is the whole point: no entry
        is the wait.
        """

        def __init__(self, root: Path) -> None:
            self.paths = _Paths(root)
            self.logger = _Logger()
            self._compose_coordinator = None
            self._calls = 0

        def initialized(self) -> bool:
            return True

        def project_venv_write_in_flight(self) -> bool:
            self._calls += 1
            return self._calls not in (8, 16)

    backend = _StutteringWriter(project_root)
    await asyncio.wait_for(daemon._await_work_in_flight(backend, None), timeout=10.0)

    waited = [
        row[2]["waited_seconds"]
        for row in backend.logger.rows
        if row[1] == "daemon_shutdown_waiting"
    ]
    assert len(waited) >= 4, (
        "no leg entry lasts a whole interval, so a per-leg cadence reports "
        f"nothing however long the stop takes: {waited}"
    )
    assert waited == sorted(waited), f"the cadence restarted mid-wait: {waited}"
    assert waited[-1] >= 0.5, (
        f"`waited_seconds` is reporting a leg's age, not the wait's: {waited}"
    )


def test_every_settings_bump_composes_inline() -> None:
    """The repeat loop is not what keeps a terminal worker's compose covered.

    It rechecks once, immediately, so it catches only an arming simultaneous
    with the legs settling. What covers these workers is that each composes on
    its own thread, inside the write-counter window, rather than leaving a
    `settings` bump for the reconcile loop to act on a tick later — by which
    time the counter has dropped and the wait has returned.

    So every writer that bumps the revision must also compose inline. Two do
    today; a third added without one would reopen the gap `fc7eb2b7` closed,
    and would do it silently.
    """
    import inspect
    import re

    from openphysics import service as service_module

    source = inspect.getsource(service_module)
    bumpers = {
        name
        for name, obj in vars(service_module.BackendService).items()
        if inspect.isfunction(obj)
        and "bump_settings_revision()" in inspect.getsource(obj)
    }
    assert bumpers == {"_finish_install_job", "_finish_project_venv_rebuild"}, (
        "a new `settings` bumper: it must request its own compose inline, on "
        f"the thread holding the write counter, not leave it to the reconciler ({bumpers})"
    )
    for name in bumpers:
        body = inspect.getsource(getattr(service_module.BackendService, name))
        assert "request_compose(" in body, f"{name} bumps the revision and never composes"
        assert not re.search(r"request_compose\([^)]*wait\s*=", body), (
            f"{name} overrides `wait`, so its pass may not run on this thread"
        )
    # And the count itself, so the set above cannot be widened by editing it
    # without someone noticing the other half of the rule.
    assert source.count("bump_settings_revision()") == 2
