"""The compose seam's single-flight contract.

One settings change used to start up to three full compose passes — the
readiness read, the reconcile loop, and skill diagnostics — each redoing the
work the last had just finished (``compose-passes-have-no-single-flight``).
The coordinator is the join: one pass per project at a time, demands the pass
satisfies join it, and a demand it does not satisfy becomes the one rerun.

Every test here drives the coordinator with a controllable ``compose`` and a
``spawn`` the test owns, so nothing depends on thread scheduling.
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from openphysics.skills.compose_coordinator import ComposeCoordinator


class _Harness:
    """A coordinator whose inputs hash, pass and thread spawning are scripted."""

    def __init__(self) -> None:
        self.current = "hash-a"
        self.latest: str | None = None
        self.passes: list[str] = []
        self.gate: threading.Event | None = None
        self.fail_with: BaseException | None = None
        self.result: dict[str, Any] = {"ok": True, "diagnostics": []}
        self.spawned: list[Callable[[], None]] = []
        self.coordinator = ComposeCoordinator(
            signals=lambda options: (self.current, self.latest),
            compose=self._compose,
            spawn=lambda target, name: self.spawned.append(target),
        )

    def _compose(self, trigger: str, options: dict[str, Any]) -> dict[str, Any]:
        # A real pass composes the inputs as they stand when it starts and
        # stamps the manifest at that hash, whatever the inputs do meanwhile.
        composing = self.current
        self.passes.append(trigger)
        if self.gate is not None:
            self.gate.wait(5)
        if self.fail_with is not None:
            raise self.fail_with
        self.latest = composing
        return self.result

    def run_spawned(self) -> None:
        """Run every thread the coordinator asked for, on this thread."""
        while self.spawned:
            self.spawned.pop(0)()


class _ParkWatchingEvent(threading.Event):
    """A flight's completion event that reports when a waiter parks on it.

    Swapped onto the registered flight so the test can release the owner's pass
    only once the second demand is genuinely waiting, rather than guessing at
    thread scheduling.
    """

    def __init__(self, parked: threading.Event) -> None:
        super().__init__()
        self._parked = parked

    def wait(self, timeout: float | None = None) -> bool:
        self._parked.set()
        return super().wait(timeout)


def test_two_concurrent_demands_for_one_hash_run_one_pass() -> None:
    harness = _Harness()
    harness.gate = threading.Event()

    owner_outcome: list[Any] = []
    joined: list[Any] = []

    owner = threading.Thread(
        target=lambda: owner_outcome.append(
            harness.coordinator.request(trigger="settings_write", wait=True)
        )
    )
    owner.start()
    while harness.coordinator.state() != "running":
        pass

    parked = threading.Event()
    harness.coordinator._flight.done = _ParkWatchingEvent(parked)
    waiter = threading.Thread(
        target=lambda: joined.append(
            harness.coordinator.request(trigger="reconcile", wait=True)
        )
    )
    waiter.start()
    assert parked.wait(5), "the second demand must wait on the running pass"

    harness.gate.set()
    owner.join(5)
    waiter.join(5)

    assert harness.passes == ["settings_write"], "one pass answered both demands"
    assert owner_outcome[0].status == "composed"
    assert joined[0].status == "joined"
    assert joined[0].result == harness.result


def test_a_demand_for_new_inputs_runs_exactly_one_more_pass() -> None:
    harness = _Harness()
    assert harness.coordinator.request(trigger="first", wait=True).composed
    assert harness.passes == ["first"]

    # Same inputs: nothing to do, and the recorded result answers the demand.
    unchanged = harness.coordinator.request(trigger="second", wait=True)
    assert unchanged.status == "unchanged"
    assert unchanged.result == harness.result
    assert harness.passes == ["first"]

    harness.current = "hash-b"
    assert harness.coordinator.request(trigger="third", wait=True).composed
    assert harness.passes == ["first", "third"]


def test_a_burst_of_distinct_hashes_runs_the_flight_and_one_rerun() -> None:
    """Every waiting demander returns after a pass that started at or after it
    arrived, and the burst costs two passes, not one per demand."""
    harness = _Harness()
    harness.gate = threading.Event()

    outcomes: dict[str, Any] = {}

    def _demand(name: str) -> None:
        outcomes[name] = harness.coordinator.request(trigger=name, wait=True)

    owner = threading.Thread(target=_demand, args=("owner",))
    owner.start()
    while harness.coordinator.state() != "running":
        pass

    # Three more demands arrive for inputs the running pass is not composing.
    harness.current = "hash-b"
    late = [threading.Thread(target=_demand, args=(f"late-{i}",)) for i in range(3)]
    for thread in late:
        thread.start()
    while harness.coordinator._retained is None:
        pass

    # Release the owner. Its settle hands the one retained rerun to a thread,
    # which this test runs itself; the waiting demands re-enter and join it.
    harness.gate.set()
    owner.join(5)
    for _ in range(500):
        if harness.spawned:
            break
        threading.Event().wait(0.01)
    harness.run_spawned()
    for thread in late:
        thread.join(5)
    harness.run_spawned()

    assert len(harness.passes) == 2, harness.passes
    assert harness.passes[0] == "owner"
    for name in ("late-0", "late-1", "late-2"):
        assert outcomes[name].status in {"composed", "joined", "unchanged"}
        assert outcomes[name].failed is False


def test_a_failed_hash_is_memoized_and_not_retried_until_it_moves() -> None:
    harness = _Harness()
    harness.fail_with = RuntimeError("compose exploded")

    first = harness.coordinator.request(trigger="first", wait=True)
    assert first.failed is True
    assert isinstance(first.error, RuntimeError)
    assert harness.passes == ["first"]

    second = harness.coordinator.request(trigger="second", wait=True)
    assert second.status == "memoized"
    assert second.failed is True
    assert harness.passes == ["first"], "a failed hash is not retried"

    harness.fail_with = None
    harness.current = "hash-b"
    assert harness.coordinator.request(trigger="third", wait=True).composed
    assert harness.passes == ["first", "third"]


def test_a_pass_reporting_diagnostics_is_a_failure_carrying_them() -> None:
    """``compose_skills`` returns rather than raises on a composer diagnostic,
    so ``ok: False`` is the failure shape initialization reads."""
    harness = _Harness()
    harness.result = {
        "ok": False,
        "diagnostics": [
            {"severity": "warning", "code": "W1", "message": "cosmetic"},
            {"severity": "error", "code": "E7", "message": "missing fragment"},
        ],
    }

    outcome = harness.coordinator.request(trigger="init", wait=True)
    assert outcome.failed is True
    assert outcome.first_error_diagnostic() == "E7: missing fragment"
    assert harness.coordinator.request(trigger="retry", wait=True).status == "memoized"


def test_an_unwaited_demand_leaves_the_pass_to_an_owner_thread() -> None:
    harness = _Harness()
    outcome = harness.coordinator.request(trigger="readiness", wait=False)

    assert outcome.status == "queued"
    assert harness.passes == [], "the caller ran nothing itself"
    assert harness.coordinator.state() == "pending", (
        "a registered flight whose owner has not started reads pending"
    )

    harness.run_spawned()
    assert harness.passes == ["readiness"]
    assert harness.coordinator.state() == "idle"


def test_state_reads_pending_while_a_rerun_is_retained() -> None:
    harness = _Harness()
    harness.gate = threading.Event()

    def _own() -> None:
        harness.coordinator.request(trigger="owner", wait=True)

    owner = threading.Thread(target=_own)
    owner.start()
    while harness.coordinator.state() != "running":
        pass

    harness.current = "hash-b"
    assert harness.coordinator.request(trigger="late", wait=False).status == "queued"
    assert harness.coordinator._retained is not None

    harness.gate.set()
    owner.join(5)
    # The rerun is handed to a thread; until it registers its own flight the
    # seam still reads pending rather than idle.
    assert harness.coordinator.state() == "pending"
    harness.run_spawned()
    assert harness.coordinator.state() == "idle"
    assert harness.passes == ["owner", "late"]


def test_last_result_answers_only_for_the_hash_it_was_composed_over() -> None:
    harness = _Harness()
    harness.coordinator.request(trigger="first", wait=True)

    assert harness.coordinator.last_result("hash-a") == harness.result
    assert harness.coordinator.last_result("hash-b") is None
    assert harness.coordinator.last_result(None) is None


def test_a_failure_the_owner_declines_to_memoize_is_retried() -> None:
    """A pass that never ran — the project's compose lock was held elsewhere —
    is not a verdict on these inputs. Remembering it would leave the project
    un-composable until something else moved the hash."""

    class _LockHeld(RuntimeError):
        pass

    harness = _Harness()
    harness.coordinator._memoizable = lambda error: not isinstance(error, _LockHeld)
    harness.fail_with = _LockHeld("another process is composing")

    first = harness.coordinator.request(trigger="first", wait=True)
    assert first.failed is True

    harness.fail_with = None
    second = harness.coordinator.request(trigger="second", wait=True)
    assert second.status == "composed"
    assert harness.passes == ["first", "second"]


def test_a_raising_memoizable_still_wakes_waiters_and_frees_the_seam() -> None:
    """`_settle` is the only path out of a parked `request`.

    A raise anywhere in its critical section used to skip `done.set()` and
    leave `self._flight` registered, so every waiter on that flight — and
    every later demand, for any inputs — blocked forever with nothing logged.
    """
    harness = _Harness()
    harness.gate = threading.Event()
    harness.coordinator._memoizable = _raise_boom
    harness.fail_with = RuntimeError("the pass itself failed")

    owner_outcome: list[Any] = []

    def _own() -> None:
        try:
            owner_outcome.append(
                harness.coordinator.request(trigger="owner", wait=True)
            )
        except BaseException as exc:  # the owner may legitimately see the raise
            owner_outcome.append(exc)

    owner = threading.Thread(target=_own)
    owner.start()
    while harness.coordinator.state() != "running":
        pass

    parked = threading.Event()
    harness.coordinator._flight.done = _ParkWatchingEvent(parked)
    joined: list[Any] = []
    waiter = threading.Thread(
        target=lambda: joined.append(
            harness.coordinator.request(trigger="waiter", wait=True)
        )
    )
    waiter.start()
    assert parked.wait(5)

    harness.gate.set()
    owner.join(5)
    waiter.join(5)

    assert not owner.is_alive()
    assert not waiter.is_alive(), "a waiter must never be stranded on a dead flight"
    assert joined and joined[0].failed is True
    assert harness.coordinator.state() == "idle", "the flight is always cleared"

    # And the seam still works: a later demand for different inputs proceeds.
    harness.coordinator._memoizable = lambda _error: True
    harness.fail_with = None
    harness.current = "hash-b"
    later = harness.coordinator.request(trigger="later", wait=True)
    assert later.status == "composed"


def _raise_boom(_error: BaseException) -> bool:
    raise ValueError("boom inside settle's critical section")


def test_a_detached_owner_that_crashes_outside_its_pass_is_logged_and_settled() -> None:
    """An unhandled exception in a bare daemon thread reaches Python's own
    hook, not the project log, and leaves the flight registered."""
    harness = _Harness()
    logged: list[dict[str, Any]] = []
    harness.coordinator._log = lambda **kwargs: logged.append(kwargs)

    # Crash the thread outside the compose call itself, where `_run_pass`'s
    # own guard cannot see it.
    def _explode(_flight: Any, _options: Any) -> None:
        raise RuntimeError("thread frame exploded")

    harness.coordinator._run_pass = _explode
    assert harness.coordinator.request(trigger="readiness", wait=False).status == "queued"
    harness.run_spawned()

    assert harness.coordinator.state() == "idle"
    assert [entry["event"] for entry in logged] == ["skill_auto_compose_failed"]
    assert logged[0]["trigger"] == "readiness"


def test_a_pass_is_handed_to_the_completion_callback_exactly_once() -> None:
    """Waited, detached and rerun completions all reach it, each once, with
    the trigger of the pass that ran rather than of the demand that asked."""
    harness = _Harness()
    settled: list[tuple[str, str]] = []
    harness.coordinator._on_settled = lambda trigger, outcome: settled.append(
        (trigger, outcome.status)
    )

    harness.coordinator.request(trigger="waited", wait=True)
    harness.current = "hash-b"
    harness.coordinator.request(trigger="detached", wait=False)
    harness.run_spawned()

    assert settled == [("waited", "composed"), ("detached", "composed")]


def test_in_flight_returns_the_status_and_the_flight_from_one_lock_scope() -> None:
    """``state()`` returns a string, not the flight. A caller that asks for the
    status and then reaches for the pass can meet a flight that settled between
    the two acquisitions, so the pair is read together — and a non-idle status
    with no flight means "look again", never "idle"."""
    harness = _Harness()

    idle = harness.coordinator.in_flight()
    assert idle.state == "idle"
    assert idle.done is None and idle.trigger is None

    harness.coordinator.request(trigger="readiness", wait=False)
    registered = harness.coordinator.in_flight()
    assert registered.state == "pending", "a flight whose owner has not started"
    assert registered.trigger == "readiness"
    assert registered.done is not None and not registered.done.is_set()
    assert registered.started_at is not None

    harness.run_spawned()
    settled = harness.coordinator.in_flight()
    assert settled.state == "idle"
    assert settled.done is None


def test_in_flight_reads_pending_with_no_flight_while_a_rerun_is_scheduled() -> None:
    """The gap the shutdown wait must not read as idle: ``_settle`` clears the
    flight and counts the rerun in one lock scope, then sets the event, and only
    then hands the rerun to a thread."""
    harness = _Harness()
    harness.gate = threading.Event()

    def _own() -> None:
        harness.coordinator.request(trigger="owner", wait=True)

    owner = threading.Thread(target=_own)
    owner.start()
    while harness.coordinator.state() != "running":
        pass

    harness.current = "hash-b"
    harness.coordinator.request(trigger="late", wait=False)
    harness.gate.set()
    owner.join(5)

    gap = harness.coordinator.in_flight()
    assert gap.state == "pending"
    assert gap.done is None, "the settled flight is cleared before its rerun registers"
