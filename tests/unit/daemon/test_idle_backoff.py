"""The idle backoff: a daemon nobody is writing to must stop paying for it.

Both polling loops spend nearly all of their life on ticks where nothing moved.
The backoff makes those ticks cheap without making a real change slow, which is
three separate properties and one test each:

* a quiet window costs far fewer full reads than it used to;
* a poke is honoured on the *next* tick even at full stretch, not at the end of
  the stretched window;
* a write nobody poked for is still picked up on the base cadence, because the
  cheap ``_state_signature`` gate sees the changed file signature.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from pathlib import Path
from typing import Any

import pytest

from openphysics import daemon
from openphysics.daemon_runtime import DaemonRuntime
from openphysics.service import BackendService
from openphysics.store import ensure_project


def _runtime(tmp_path: Path) -> DaemonRuntime:
    return DaemonRuntime(
        tmp_path,
        host="127.0.0.1",
        port=0,
        idle_timeout_seconds=0.0,
        lock_check_interval_seconds=2.0,
    )


def test_backoff_multiple_holds_the_base_cadence_through_the_grace_window() -> None:
    for quiet in range(daemon._IDLE_BACKOFF_GRACE_TICKS + 1):
        assert daemon._idle_backoff_multiple(quiet) == 1


def test_backoff_multiple_grows_to_the_cap_and_stops() -> None:
    grace = daemon._IDLE_BACKOFF_GRACE_TICKS
    grown = [daemon._idle_backoff_multiple(grace + n) for n in range(1, 12)]
    assert grown[0] == daemon._IDLE_BACKOFF_GROWTH
    assert grown == sorted(grown), "the ladder must be monotonic"
    assert max(grown) == daemon._IDLE_BACKOFF_MAX_MULTIPLE
    assert grown[-1] == daemon._IDLE_BACKOFF_MAX_MULTIPLE


def test_the_cap_is_thirty_seconds_of_quiet() -> None:
    """The owner-facing number: how long a fully idle loop goes between reads."""
    assert (
        daemon._SSE_TICK_INTERVAL_SECONDS * daemon._IDLE_BACKOFF_MAX_MULTIPLE == 30.0
    )
    assert (
        daemon._DERIVATION_RECONCILE_INTERVAL_SECONDS
        * daemon._IDLE_BACKOFF_MAX_MULTIPLE
        == 30.0
    )


class _CountingBackend:
    """A backend whose only observable behaviour is how often it was read."""

    def __init__(self, project_root: Path) -> None:
        ensure_project(project_root)
        self._real = BackendService(project_root, process="daemon")
        self.paths = self._real.paths
        self.reconciles = 0
        self.recompose_next = False

    # The loop's other passenger, the dependency-cycle sweep, reads the real
    # store and logs through the real logger; neither touches the read counter
    # these tests measure.
    @property
    def store(self) -> Any:
        return self._real.store

    @property
    def logger(self) -> Any:
        return self._real.logger

    def reconcile_derivations(self, _revisions: Any) -> list[str]:
        self.reconciles += 1
        if self.recompose_next:
            self.recompose_next = False
            return ["skills"]
        return []


@pytest.fixture()
def held_gate(monkeypatch: pytest.MonkeyPatch) -> daemon._StateSignature:
    """Pin ``_state_signature`` to a value the test owns.

    A checkpoint can move the sampled times and sizes. Tests of the schedule
    hold the gate still and tests of the gate use the real one.
    """
    held: daemon._StateSignature = {"held": (1, 0)}
    monkeypatch.setattr(daemon, "_state_signature", lambda _backend: dict(held))
    return held


@pytest.fixture()
def counting_backend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    backend = _CountingBackend(tmp_path)
    monkeypatch.setattr(
        daemon, "_composition_revisions", lambda _b: {"skills": (0, 0.0), "settings": 0}
    )
    return backend


async def _run_quiet_window(backend: Any, runtime: Any, *, ticks: int) -> None:
    """Drive the reconcile loop for ``ticks`` base intervals of simulated time.

    The loop's own ``asyncio.sleep`` is replaced by a counter, so the window is
    exact and the test takes milliseconds rather than the minute it models.
    """
    elapsed = {"ticks": 0}
    stop = asyncio.Event()

    async def _fake_wait(waiter: Any, **kwargs: Any) -> bool:
        elapsed["ticks"] += 1
        if elapsed["ticks"] >= ticks:
            stop.set()
            await asyncio.sleep(3600)
        await asyncio.sleep(0)
        return False

    original = daemon._wait_for_tick
    daemon._wait_for_tick = _fake_wait  # type: ignore[assignment]
    task = asyncio.create_task(daemon._reconcile_loop(backend, runtime))
    try:
        await asyncio.wait_for(stop.wait(), timeout=10)
    finally:
        daemon._wait_for_tick = original  # type: ignore[assignment]
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_a_quiet_window_costs_far_fewer_full_reads(
    counting_backend: Any, tmp_path: Path
) -> None:
    """The headline measurement: over a 300-base-interval quiet window (ten
    minutes of wall time at the shipped cadence) the loop reconciles a couple of
    dozen times instead of three hundred."""
    ticks = 300
    runtime = _runtime(tmp_path)
    await _run_quiet_window(counting_backend, runtime, ticks=ticks)

    before = ticks  # the pre-backoff cost: one full read per tick
    after = counting_backend.reconciles
    assert after < before / 5, (after, before)
    # The grace window is paid in full, then the ladder: one read per 2, 4, 8 …
    # ticks up to the cap.
    assert after >= daemon._IDLE_BACKOFF_GRACE_TICKS


@pytest.mark.asyncio
async def test_a_moved_input_mtime_reconciles_on_the_base_cadence(
    counting_backend: Any, tmp_path: Path, held_gate: daemon._StateSignature
) -> None:
    """The gate in front of the stretch. A ``config.json`` edit is the case this
    loop exists for and nothing pokes for it, so the stretch must not swallow
    it: the next base-interval tick sees the mtime and reads in full."""
    runtime = _runtime(tmp_path)
    seen: list[int] = []

    async def _fake_wait(waiter: Any, **kwargs: Any) -> bool:
        seen.append(counting_backend.reconciles)
        if len(seen) == 20:
            # Fully stretched by now. Move the mtime the way a hand edit does.
            held_gate["held"] = (2, 0)
        if len(seen) >= 22:
            await asyncio.sleep(3600)
        await asyncio.sleep(0)
        return False

    original = daemon._wait_for_tick
    daemon._wait_for_tick = _fake_wait  # type: ignore[assignment]
    task = asyncio.create_task(daemon._reconcile_loop(counting_backend, runtime))
    try:
        for _ in range(400):
            await asyncio.sleep(0.005)
            if len(seen) >= 22:
                break
    finally:
        daemon._wait_for_tick = original  # type: ignore[assignment]
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    assert len(seen) >= 22, seen
    assert daemon._idle_backoff_multiple(18) == daemon._IDLE_BACKOFF_MAX_MULTIPLE
    # One extra reconcile within one tick of the edit, not fifteen ticks later.
    assert seen[21] == seen[19] + 1, seen[18:22]


@pytest.mark.asyncio
async def test_a_poke_is_honoured_on_the_next_tick_at_full_stretch(
    counting_backend: Any, tmp_path: Path, held_gate: daemon._StateSignature
) -> None:
    """Wake latency. However far the reads have stretched, "look now" costs at
    most one base interval — the stretch resets, it is not waited out."""
    runtime = _runtime(tmp_path)
    seen: list[int] = []

    async def _fake_wait(waiter: Any, **kwargs: Any) -> bool:
        seen.append(counting_backend.reconciles)
        poked = len(seen) == 20
        if len(seen) >= 22:
            await asyncio.sleep(3600)
        await asyncio.sleep(0)
        return poked

    original = daemon._wait_for_tick
    daemon._wait_for_tick = _fake_wait  # type: ignore[assignment]
    task = asyncio.create_task(daemon._reconcile_loop(counting_backend, runtime))
    try:
        for _ in range(400):
            await asyncio.sleep(0.005)
            if len(seen) >= 22:
                break
    finally:
        daemon._wait_for_tick = original  # type: ignore[assignment]
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    assert len(seen) >= 22, seen
    # Fully stretched before the poke: ticks 19 and 20 read nothing.
    assert seen[19] == seen[18], seen[17:21]
    # The tick after the poke reads in full.
    assert seen[21] == seen[20] + 1, seen[19:22]


@pytest.mark.asyncio
async def test_a_failing_tick_is_not_a_quiet_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A loop that cannot read its inputs must not back off: the recovery line
    it owes the log would wait out the stretch."""
    ensure_project(tmp_path)
    backend = BackendService(tmp_path, process="daemon")
    calls = {"n": 0}

    def _always_fails(_backend: Any) -> None:
        calls["n"] += 1
        raise RuntimeError("locked")

    monkeypatch.setattr(daemon, "_reconcile_once", _always_fails)
    seen: list[int] = []

    async def _fake_wait(waiter: Any, **kwargs: Any) -> bool:
        seen.append(calls["n"])
        if len(seen) >= 30:
            await asyncio.sleep(3600)
        await asyncio.sleep(0)
        return False

    monkeypatch.setattr(daemon, "_wait_for_tick", _fake_wait)
    task = asyncio.create_task(daemon._reconcile_loop(backend, _runtime(tmp_path)))
    try:
        for _ in range(400):
            await asyncio.sleep(0.005)
            if len(seen) >= 30:
                break
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    assert len(seen) >= 30
    assert calls["n"] >= 30, "a failing loop kept its base cadence"


@pytest.mark.asyncio
async def test_wait_for_tick_reports_whether_a_poke_ended_the_wait(
    tmp_path: Path,
) -> None:
    """The signal the backoff resets on."""
    runtime = _runtime(tmp_path)
    waiter = runtime.register_waiter()

    timed_out = await daemon._wait_for_tick(
        waiter, ceiling=0.02, floor=0.0, last_check=time.monotonic()
    )
    assert timed_out is False

    task = asyncio.create_task(
        daemon._wait_for_tick(
            waiter, ceiling=5.0, floor=0.0, last_check=time.monotonic() - 1.0
        )
    )
    await asyncio.sleep(0)
    runtime.poke()
    assert await asyncio.wait_for(task, timeout=1.0) is True

    assert await daemon._wait_for_tick(None, ceiling=0.01, floor=0.0, last_check=0.0) is False


class _ConnectedRequest:
    async def is_disconnected(self) -> bool:
        return False


async def _open_events_stream(app: Any) -> Any:
    endpoint = next(
        route.endpoint
        for route in app.routes
        if getattr(route, "path", None) == "/events"
    )
    response = await endpoint(_ConnectedRequest())
    return response.body_iterator.__aiter__()


async def _drive_sse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    ticks: int,
    on_tick: Any = None,
) -> tuple[list[str], list[int]]:
    """Pull ``ticks`` frames out of a live ``/events`` generator with the wait
    replaced by a counter, and record how many full signature reads each frame
    cost. ``on_tick(tick, backend)`` runs at the top of each wait and returns
    truthy to simulate a poke ending it. Returns ``(frames,
    reads_seen_before_each_wait)``."""
    from openphysics import service as service_module

    ensure_project(tmp_path)
    backend = BackendService(tmp_path, process="daemon")
    reads = {"n": 0}
    real_snapshot = service_module.sse_revision_snapshot

    def _counted(b: Any) -> dict[str, int]:
        reads["n"] += 1
        return real_snapshot(b)

    monkeypatch.setattr(service_module, "sse_revision_snapshot", _counted)

    seen: list[int] = []

    async def _fake_wait(waiter: Any, **kwargs: Any) -> bool:
        seen.append(reads["n"])
        poked = bool(on_tick(len(seen), backend)) if on_tick is not None else False
        await asyncio.sleep(0)
        return poked

    monkeypatch.setattr(daemon, "_wait_for_tick", _fake_wait)

    app = daemon.create_app(service=backend, runtime=_runtime(tmp_path))
    frames = await _open_events_stream(app)
    collected: list[str] = []
    try:
        for _ in range(ticks):
            collected.append(await asyncio.wait_for(frames.__anext__(), timeout=5))
    finally:
        with contextlib.suppress(Exception):
            await frames.aclose()
    return collected, seen


@pytest.mark.asyncio
async def test_sse_quiet_window_costs_far_fewer_full_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The SSE half of the headline measurement, over 300 base intervals — ten
    minutes of wall time at the shipped cadence, against the real gate on a real
    project, so any mtime the daemon's own reads move counts against us."""
    ticks = 300
    frames, seen = await _drive_sse(tmp_path, monkeypatch, ticks=ticks)

    assert len(frames) == ticks
    before = ticks
    after = seen[-1]
    assert after < before / 5, (after, before)


@pytest.mark.asyncio
async def test_a_held_gate_reaches_the_capped_read_rate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held_gate: daemon._StateSignature
) -> None:
    """The schedule on its own, with the gate held still: the settled tail runs
    at the cap — one full read per ``_IDLE_BACKOFF_MAX_MULTIPLE`` ticks — rather
    than somewhere partway up the ladder."""
    ticks = 300
    _frames, seen = await _drive_sse(tmp_path, monkeypatch, ticks=ticks)

    tail = 150
    tail_reads = seen[-1] - seen[-tail]
    assert tail_reads <= tail / daemon._IDLE_BACKOFF_MAX_MULTIPLE + 1, tail_reads
    assert tail_reads >= 1, "the loop must still read periodically"


@pytest.mark.asyncio
async def test_every_quiet_sse_tick_still_yields_a_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The frame cadence is the webview's liveness signal and does not back off.

    Any frame proves the daemon alive, and the webview injects a daemon-absence
    item after 8 s without one — shorter than the backoff cap, so a stretched
    *wake* would light up a false absence on a perfectly healthy idle dashboard.
    A backed-off tick therefore still wakes and still yields the ``heartbeat``
    an unchanged full read would have produced: over a quiet window the wire
    output is what it always was."""
    ticks = 100
    frames, _ = await _drive_sse(tmp_path, monkeypatch, ticks=ticks)

    assert len(frames) == ticks, "a backed-off tick must still yield its frame"
    assert all(frame.startswith("event: ") for frame in frames)
    assert "event: hello" in frames[0]
    # Heartbeats account for at least nine out of ten frames in this quiet window.
    heartbeats = sum("event: heartbeat" in frame for frame in frames)
    assert heartbeats >= ticks * 0.9, [
        frame.splitlines()[0] for frame in frames if "event: heartbeat" not in frame
    ]


@pytest.mark.asyncio
async def test_an_unpoked_write_still_reaches_the_stream_on_the_base_cadence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Change-delivery latency. Nothing pokes for a daemon-route write, so at
    full stretch the gate is the only thing standing between the write and a
    30s wait: it sees the file signature move and reads in full on the next tick."""

    def _write_on_tick(tick: int, backend: Any) -> None:
        if tick == 30:
            backend.store.bump_settings_revision()

    frames, _seen = await _drive_sse(
        tmp_path, monkeypatch, ticks=34, on_tick=_write_on_tick
    )

    assert daemon._idle_backoff_multiple(29) == daemon._IDLE_BACKOFF_MAX_MULTIPLE
    # Frames are 0-indexed and the write lands after frame 29 was emitted, so
    # frame 30 is the next tick. Allow the one intervening frame a concurrent
    # WAL checkpoint could claim through ``state_changed``; what must not happen
    # is the write waiting out the fifteen-tick stretch.
    delivered = next(
        (i for i, f in enumerate(frames) if "event: settings_changed" in f), None
    )
    assert delivered is not None, [f.splitlines()[0] for f in frames[29:]]
    assert 30 <= delivered <= 31, delivered


@pytest.mark.asyncio
async def test_a_poke_reaches_a_fully_stretched_sse_stream_on_the_next_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held_gate: daemon._StateSignature
) -> None:
    """SSE wake latency. At full stretch the reads are 15 base intervals apart;
    a poke must be answered by the very next one."""
    poked_at = 30

    def _poke_on_tick(tick: int, _backend: Any) -> bool:
        return tick == poked_at

    _frames, seen = await _drive_sse(
        tmp_path, monkeypatch, ticks=33, on_tick=_poke_on_tick
    )

    assert daemon._idle_backoff_multiple(poked_at - 1) == (
        daemon._IDLE_BACKOFF_MAX_MULTIPLE
    )
    # Stretched: the ticks either side of the poke read nothing on their own.
    assert seen[poked_at - 1] == seen[poked_at - 2], seen[poked_at - 3 : poked_at]
    # The tick after the poke reads in full — one base interval, not fifteen.
    assert seen[poked_at + 1] == seen[poked_at] + 1, seen[poked_at - 1 : poked_at + 2]
