"""The MCP poke path: an early wake for the daemon's polling loops, floored so a
burst of agent writes cannot drive the signature reads at the rate of the writes.

``_wait_for_tick`` is the whole mechanism. The properties that matter are that a
poke never delays past the timed ceiling, never lands sooner than the floor, and
never loses a change — the loops re-read their own signatures, so the poke only
decides *when* that read happens.
"""

from __future__ import annotations

import asyncio
import contextlib
import time

import pytest

from openphysics import daemon
from openphysics.daemon_runtime import DaemonRuntime


def _runtime(tmp_path) -> DaemonRuntime:
    return DaemonRuntime(
        tmp_path,
        host="127.0.0.1",
        port=0,
        idle_timeout_seconds=0.0,
        lock_check_interval_seconds=2.0,
    )


@pytest.mark.asyncio
async def test_poke_after_the_floor_wakes_immediately(tmp_path) -> None:
    """The dominant case: an isolated write against an otherwise idle daemon.

    The previous read is already older than the floor, so the poke pays nothing.
    """
    runtime = _runtime(tmp_path)
    waiter = runtime.register_waiter()
    last_check = time.monotonic() - 1.0  # a floor-and-then-some ago

    started = time.monotonic()
    task = asyncio.create_task(
        daemon._wait_for_tick(waiter, ceiling=2.0, floor=0.25, last_check=last_check)
    )
    await asyncio.sleep(0)
    runtime.poke()
    await task

    assert time.monotonic() - started < 0.1


@pytest.mark.asyncio
async def test_poke_inside_the_floor_defers_to_the_window_end(tmp_path) -> None:
    """A poke in the shadow of a just-completed read waits out the remainder."""
    runtime = _runtime(tmp_path)
    waiter = runtime.register_waiter()
    last_check = time.monotonic()

    started = time.monotonic()
    task = asyncio.create_task(
        daemon._wait_for_tick(waiter, ceiling=2.0, floor=0.25, last_check=last_check)
    )
    await asyncio.sleep(0)
    runtime.poke()
    await task

    elapsed = time.monotonic() - started
    assert 0.2 <= elapsed < 0.5, elapsed


@pytest.mark.asyncio
async def test_unpoked_wait_falls_back_to_the_ceiling(tmp_path) -> None:
    """With no poke the loop keeps its timed cadence — the poke is additive."""
    runtime = _runtime(tmp_path)
    waiter = runtime.register_waiter()

    started = time.monotonic()
    await daemon._wait_for_tick(
        waiter, ceiling=0.2, floor=0.05, last_check=time.monotonic()
    )
    assert time.monotonic() - started >= 0.2


@pytest.mark.asyncio
async def test_missing_runtime_keeps_the_timed_cadence(tmp_path) -> None:
    """``create_app`` callers that supplied no runtime have no waker to wait on."""
    started = time.monotonic()
    await daemon._wait_for_tick(None, ceiling=0.15, floor=0.05, last_check=0.0)
    assert time.monotonic() - started >= 0.15


@pytest.mark.asyncio
async def test_poke_storm_is_bounded_by_the_floor_and_still_observes_the_last_write(
    tmp_path,
) -> None:
    """The guard this exists for: many pokes must not mean many reads.

    Drives a write-storm against a loop whose "read" records the current state,
    then asserts both halves of the contract — the read rate is bounded by the
    floor, and the final write is still observed.
    """
    runtime = _runtime(tmp_path)
    floor = 0.05
    reads: list[int] = []
    state = {"value": 0}
    stop = asyncio.Event()

    async def loop() -> None:
        waiter = runtime.register_waiter()
        try:
            while not stop.is_set():
                reads.append(state["value"])
                last_check = time.monotonic()
                await daemon._wait_for_tick(
                    waiter, ceiling=2.0, floor=floor, last_check=last_check
                )
        finally:
            runtime.unregister_waiter(waiter)

    task = asyncio.create_task(loop())
    await asyncio.sleep(0)

    storm_started = time.monotonic()
    for index in range(200):
        state["value"] = index + 1
        runtime.poke()
        await asyncio.sleep(0.002)
    storm_seconds = time.monotonic() - storm_started

    final = state["value"]
    await asyncio.sleep(floor * 3)
    stop.set()
    runtime.poke()
    await task

    ceiling_on_reads = storm_seconds / floor + 3
    assert len(reads) <= ceiling_on_reads, (len(reads), ceiling_on_reads)
    assert len(reads) < 200 / 4, "the floor did not collapse the storm"
    assert max(reads) >= final, "the last write never reached a read"


@pytest.mark.asyncio
async def test_every_registered_loop_wakes_on_one_poke(tmp_path) -> None:
    """Per-waiter registration: a shared Event would let the first loop to clear
    it swallow the wake for every other open editor window."""
    runtime = _runtime(tmp_path)
    woke: list[int] = []

    async def loop(index: int) -> None:
        waiter = runtime.register_waiter()
        try:
            await daemon._wait_for_tick(
                waiter, ceiling=2.0, floor=0.0, last_check=time.monotonic() - 1.0
            )
            woke.append(index)
        finally:
            runtime.unregister_waiter(waiter)

    tasks = [asyncio.create_task(loop(i)) for i in range(3)]
    await asyncio.sleep(0.02)
    runtime.poke()
    await asyncio.wait_for(asyncio.gather(*tasks), timeout=1.0)

    assert sorted(woke) == [0, 1, 2]


@pytest.mark.asyncio
async def test_unregistered_waiter_stops_receiving_pokes(tmp_path) -> None:
    """A closed stream must not leak its Event into the waker set."""
    runtime = _runtime(tmp_path)
    waiter = runtime.register_waiter()
    runtime.unregister_waiter(waiter)

    runtime.poke()
    assert not waiter.is_set()


@pytest.mark.asyncio
async def test_reconcile_loop_wakes_on_a_poke(tmp_path, monkeypatch) -> None:
    """The reconciler rides the same waker as the SSE stream, so a write
    recomposes the bundle as promptly as it repaints the UI."""
    monkeypatch.setattr(daemon, "_RECONCILE_POKE_FLOOR_SECONDS", 0.01)
    ticks: list[float] = []
    monkeypatch.setattr(
        daemon, "_reconcile_once", lambda backend: ticks.append(time.monotonic())
    )

    runtime = _runtime(tmp_path)
    task = asyncio.create_task(daemon._reconcile_loop(object(), runtime))
    try:
        await asyncio.sleep(0.05)
        assert len(ticks) == 1, "the loop should have reconciled once and parked"

        runtime.poke()
        await asyncio.sleep(0.1)
        assert len(ticks) == 2, "the poke did not reach the reconciler"
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_reconcile_loop_unregisters_its_waiter_on_exit(tmp_path, monkeypatch) -> None:
    """A cancelled loop must not leave its Event in the waker set."""
    monkeypatch.setattr(daemon, "_reconcile_once", lambda backend: None)
    runtime = _runtime(tmp_path)
    task = asyncio.create_task(daemon._reconcile_loop(object(), runtime))
    await asyncio.sleep(0.05)
    assert runtime._waiters, "the loop should have registered a waiter"

    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert not runtime._waiters


@pytest.mark.asyncio
async def test_reconcile_loop_without_a_runtime_still_runs(monkeypatch) -> None:
    """``_reconcile_loop`` keeps its pre-poke signature for callers with no runtime."""
    monkeypatch.setattr(daemon, "_reconcile_once", lambda backend: None)
    task = asyncio.create_task(daemon._reconcile_loop(object()))
    await asyncio.sleep(0.05)
    assert not task.done()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_poke_racing_the_read_survives_into_the_next_tick(tmp_path) -> None:
    """The clear lands before the caller's next read, so a poke arriving while
    that read is in flight wakes the following tick rather than being dropped."""
    runtime = _runtime(tmp_path)
    waiter = runtime.register_waiter()

    # Poke before the wait is even entered — the Event is already set.
    runtime.poke()
    started = time.monotonic()
    await daemon._wait_for_tick(
        waiter, ceiling=2.0, floor=0.0, last_check=time.monotonic() - 1.0
    )
    assert time.monotonic() - started < 0.1
    assert not waiter.is_set(), "the wait must clear the Event it consumed"
