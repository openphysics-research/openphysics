"""Single-flight seam for skill composition.

Every autonomous compose — startup, the reconcile loop, install completion, a
provider switch, a post-write recompute, initialization — arrives here as a
*demand* rather than as a pass of its own. One pass runs at a time per project;
demands the running pass satisfies join it; a demand it does not satisfy is
retained as the one rerun that follows.

The idiom is the host report's owner-and-waiter machinery
(``service._HostReportFlight``), keyed by the composition's inputs hash instead
of by an epoch. A pass composes the inputs as they stand when it starts, so it
answers every demand that had already arrived — the ``mark`` below — and every
demand naming the hash it is composing, whenever that demand arrives.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Literal
from uuid import uuid4

#: Failure memos retained. A failed hash is not retried until the inputs move,
#: and a daemon meets only a handful of distinct hashes, so this is a bound
#: against pathological input churn rather than an expected working set.
_FAILURE_MEMO_LIMIT = 8

#: How a demand was answered. ``composed``: this demand owned the pass.
#: ``joined``: another demand's pass answered it. ``unchanged``: the inputs
#: already match the newest manifest. ``memoized``: a pass over these exact
#: inputs already failed and is not retried until they move. ``queued``: a
#: non-waiting demand left a pass running or retained. ``suppressed``: no pass
#: was demanded at all.
ComposeStatus = Literal[
    "composed",
    "joined",
    "unchanged",
    "memoized",
    "queued",
    "suppressed",
]

CoordinatorState = Literal["idle", "pending", "running"]


@dataclass(frozen=True, slots=True)
class ComposeOutcome:
    """What one demand got back.

    ``result`` is the dict :meth:`BackendService.compose_skills` returns —
    including the ``ok: False`` form it returns rather than raises on a composer
    diagnostic. ``error`` carries an exception the pass raised instead.
    """

    status: ComposeStatus
    result: dict[str, Any] | None = None
    error: BaseException | None = None
    #: The inputs hash the demand was made against, when one could be derived.
    inputs_hash: str | None = None

    @property
    def failed(self) -> bool:
        """The pass behind this outcome raised, or reported ``ok: False``."""
        return self.error is not None or (
            isinstance(self.result, dict) and self.result.get("ok") is False
        )

    @property
    def composed(self) -> bool:
        """A pass ran for this demand and produced a usable composition."""
        return self.status in {"composed", "joined"} and not self.failed

    def first_error_diagnostic(self) -> str | None:
        """The first ``error`` diagnostic of a failed pass, ``code: message``.

        Falls back to the raised exception where the pass never produced a
        diagnostic list at all.
        """
        diagnostics = (self.result or {}).get("diagnostics")
        if isinstance(diagnostics, list):
            for diagnostic in diagnostics:
                if not isinstance(diagnostic, dict):
                    continue
                if str(diagnostic.get("severity") or "").lower() != "error":
                    continue
                code = diagnostic.get("code")
                message = diagnostic.get("message")
                if code and message:
                    return f"{code}: {message}"
                return str(message or code or diagnostic)
        if self.error is not None:
            return f"{type(self.error).__name__}: {self.error}"
        return None


@dataclass(slots=True)
class _ComposeFlight:
    """Completion primitive shared by an owner and every demand it satisfies."""

    inputs_hash: str
    trigger: str
    #: The highest demand number issued when this pass started. The pass reads
    #: the inputs after that point, so every demand at or below it is answered.
    mark: int
    done: threading.Event
    #: ``False`` between registration and the owner entering the pass, which is
    #: what :meth:`ComposeCoordinator.state` reports as ``pending``.
    started: bool = False
    #: When this flight was registered, for the age a waiter reports on it.
    started_at: float = field(default_factory=time.monotonic)
    #: Set once, under the lock, by the first settle. A pass can be settled
    #: twice — its owner's own completion and a crash handler above it — and
    #: the completion callback must fire exactly once per flight.
    settled: bool = False
    result: dict[str, Any] | None = None
    error: BaseException | None = None


@dataclass(frozen=True, slots=True)
class ComposeInFlight:
    """The coordinator's status and its running pass, read in one lock scope.

    ``state`` and ``done`` are taken together because they can disagree a
    moment apart: a fast pass settles between two acquisitions, so a caller
    that reads the status and then reaches for the flight can meet ``pending``
    with nothing to wait on. ``done`` is ``None`` in exactly that case and
    means "look again", not "idle".
    """

    state: CoordinatorState
    #: The running pass's completion event, when one is registered.
    done: threading.Event | None = None
    #: That pass's trigger and registration time, for a waiter's own logging.
    trigger: str | None = None
    started_at: float | None = None


@dataclass(frozen=True, slots=True)
class _RetainedDemand:
    """The one rerun an owner starts when its own pass settles."""

    trigger: str
    options: dict[str, Any] = field(default_factory=dict)


class ComposeCoordinator:
    """Owner-and-waiter single flight over one project's skill composition."""

    def __init__(
        self,
        *,
        signals: Callable[[dict[str, Any]], tuple[str | None, str | None]],
        compose: Callable[[str, dict[str, Any]], dict[str, Any]],
        log: Callable[..., None] | None = None,
        spawn: Callable[[Callable[[], None], str], None] | None = None,
        memoizable: Callable[[BaseException], bool] | None = None,
        on_settled: Callable[[str, ComposeOutcome], None] | None = None,
    ) -> None:
        #: ``options -> (current inputs hash, newest manifest's hash)``.
        self._signals = signals
        #: ``(trigger, options) -> the compose_skills result dict``.
        self._compose = compose
        self._log = log
        #: Invoked once per settled flight, on the thread that ran the pass,
        #: with that flight's own trigger. Every completion reaches it —
        #: waited, detached, or retained rerun — which is what makes recording
        #: a pass independent of which demand happened to own it.
        self._on_settled = on_settled
        self._spawn = spawn or _spawn_detached
        #: Whether a raised failure is worth remembering against its hash. A
        #: pass that never ran — the compose mutex was held elsewhere — says
        #: nothing about these inputs, so refusing to retry it would wedge the
        #: project until something else moved them.
        self._memoizable = memoizable or (lambda _error: True)
        self._lock = threading.Lock()
        self._counter = 0
        self._flight: _ComposeFlight | None = None
        self._retained: _RetainedDemand | None = None
        #: Reruns handed to a thread but not yet registered as a flight, so
        #: ``state()`` never reads ``idle`` across that gap.
        self._reruns_scheduled = 0
        self._last_result: tuple[str, dict[str, Any]] | None = None
        self._failures: dict[str, ComposeOutcome] = {}

    # ── Reads ────────────────────────────────────────────────────────────────

    def state(self) -> CoordinatorState:
        """``idle`` | ``pending`` (a rerun retained, or an owner starting) |
        ``running``."""
        return self.in_flight().state

    def in_flight(self) -> ComposeInFlight:
        """The status and the running pass's completion event, read together.

        What a shutdown wait needs: park on ``done``, then read the status
        again. :meth:`_settle` clears the flight and sets its event *before* it
        starts the rerun a retained demand asked for, so one wait on one event
        returns at the moment the next writer begins.
        """
        with self._lock:
            flight = self._flight
            if flight is not None:
                return ComposeInFlight(
                    state="running" if flight.started else "pending",
                    done=flight.done,
                    trigger=flight.trigger,
                    started_at=flight.started_at,
                )
            pending = self._retained is not None or self._reruns_scheduled > 0
            return ComposeInFlight(state="pending" if pending else "idle")

    def last_result(self, inputs_hash: str | None) -> dict[str, Any] | None:
        """The dict the last pass over ``inputs_hash`` returned, if it is still
        the most recent pass."""
        if not inputs_hash:
            return None
        with self._lock:
            recorded = self._last_result
        if recorded is not None and recorded[0] == inputs_hash:
            return recorded[1]
        return None

    # ── The demand ───────────────────────────────────────────────────────────

    def request(
        self,
        *,
        trigger: str,
        wait: bool = True,
        repair_external_drift: bool = False,
        retry_failed: bool = False,
        options: dict[str, Any] | None = None,
    ) -> ComposeOutcome:
        """Demand a composition over the inputs as they stand now."""
        options = dict(options or {})
        number = self._next_number()
        while True:
            inputs_hash, latest_hash = self._current_hashes(options)
            owner: _ComposeFlight | None = None
            waited: _ComposeFlight | None = None
            satisfied = False
            joined_trigger = ""
            with self._lock:
                memo = self._failures.get(inputs_hash)
                if memo is not None and not retry_failed:
                    # A pass over these exact inputs failed. Retrying it before
                    # the inputs move only reproduces the failure; the readiness
                    # `skills` row carries it until then.
                    return replace(memo, status="memoized")
                flight = self._flight
                if flight is not None:
                    satisfied = (
                        number <= flight.mark or inputs_hash == flight.inputs_hash
                    )
                    if not satisfied:
                        # A later demand replaces the retained one: its own
                        # number is higher, so the rerun answers both.
                        self._retained = _RetainedDemand(
                            trigger=trigger, options=options
                        )
                    joined_trigger = flight.trigger
                    waited = flight
                else:
                    if (
                        not repair_external_drift
                        and inputs_hash
                        and inputs_hash == latest_hash
                    ):
                        return ComposeOutcome(
                            status="unchanged",
                            result=self._last_result_locked(inputs_hash),
                            inputs_hash=inputs_hash,
                        )
                    owner = _ComposeFlight(
                        inputs_hash=inputs_hash,
                        trigger=trigger,
                        mark=self._counter,
                        done=threading.Event(),
                    )
                    self._flight = owner

            if owner is not None:
                if wait:
                    return self._run_pass(owner, options)
                self._start_detached(owner, options)
                return ComposeOutcome(status="queued", inputs_hash=inputs_hash)

            assert waited is not None
            if not wait:
                self._log_joined(trigger, joined_trigger)
                return ComposeOutcome(
                    status="joined" if satisfied else "queued",
                    inputs_hash=inputs_hash,
                )
            waited.done.wait()
            if satisfied:
                self._log_joined(trigger, waited.trigger)
                return self._outcome_from(waited, status="joined")
            # This demand arrived for inputs the settled pass did not compose.
            # Re-enter: the rerun it retained is either running now (and this
            # demand's number is at or below its mark) or still to be started,
            # in which case this caller owns it.

    # ── Internals ────────────────────────────────────────────────────────────

    def _next_number(self) -> int:
        with self._lock:
            self._counter += 1
            return self._counter

    def _current_hashes(self, options: dict[str, Any]) -> tuple[str, str | None]:
        """The inputs hash to key on, and the newest manifest's hash.

        A hash the signals could not derive is replaced by a value that matches
        nothing, so the demand composes for real instead of joining or skipping
        against an unknown.
        """
        try:
            current, latest = self._signals(options)
        except Exception:
            return uuid4().hex, None
        return (current or uuid4().hex), latest

    def _last_result_locked(self, inputs_hash: str) -> dict[str, Any] | None:
        recorded = self._last_result
        return recorded[1] if recorded is not None and recorded[0] == inputs_hash else None

    def _start_detached(self, flight: _ComposeFlight, options: dict[str, Any]) -> None:
        """Run an unwaited demand's pass on a short-lived thread, as the host
        report's retained rerun does."""

        def _run() -> None:
            try:
                self._run_pass(flight, options)
            except BaseException as exc:  # noqa: BLE001 — see _crashed
                self._crashed(flight, exc)

        try:
            self._spawn(_run, "openphysics-compose-flight")
        except Exception as exc:  # noqa: BLE001 — the flight must not be left registered
            self._settle(flight, result=None, error=exc)

    def _crashed(self, flight: _ComposeFlight, error: BaseException) -> None:
        """A detached owner's thread raised outside the pass it was running.

        Nothing above this frame will hear it: an unhandled exception in a
        daemon thread reaches Python's own hook, not the project log, and
        leaves the flight registered with waiters parked on it. Record it
        where the rest of the seam records, then settle so the seam moves.
        """
        if self._log is not None:
            try:
                self._log(
                    level="error",
                    event="skill_auto_compose_failed",
                    message="Automatic skill composition failed.",
                    trigger=flight.trigger,
                    exception=error if isinstance(error, Exception) else None,
                )
            except Exception:  # noqa: BLE001 — logging is subordinate
                pass
        self._settle(flight, result=None, error=error)

    def _run_pass(
        self, flight: _ComposeFlight, options: dict[str, Any]
    ) -> ComposeOutcome:
        with self._lock:
            flight.started = True
        try:
            result = self._compose(flight.trigger, options)
        except BaseException as exc:  # noqa: BLE001 — recorded on the flight
            self._settle(flight, result=None, error=exc)
            return self._outcome_from(flight, status="composed")
        self._settle(flight, result=result, error=None)
        return self._outcome_from(flight, status="composed")

    def _settle(
        self,
        flight: _ComposeFlight,
        *,
        result: dict[str, Any] | None,
        error: BaseException | None,
    ) -> None:
        """Publish one owner's completion, memoize it, and start the rerun.

        Every waiter's only way out of :meth:`request` is this flight's event,
        and every later demand's only way past it is the flight being cleared.
        So the bookkeeping that unblocks them runs in a ``finally``: whatever
        the memo or the injected predicate above it does, a flight is never
        left registered with threads parked on it.
        """
        # Recorded before anything fallible runs: a waiter reads these off the
        # flight the instant its event is set.
        flight.result = result
        flight.error = error
        retained: _RetainedDemand | None = None
        first = True
        try:
            failed = self._should_memoize(result, error)
            with self._lock:
                if flight.settled:
                    first = False
                else:
                    flight.settled = True
                    if isinstance(result, dict):
                        self._last_result = (flight.inputs_hash, result)
                    if failed:
                        self._remember_failure_locked(
                            flight.inputs_hash,
                            self._outcome_from(flight, status="composed"),
                        )
                    else:
                        self._failures.pop(flight.inputs_hash, None)
        finally:
            with self._lock:
                if self._flight is flight:
                    self._flight = None
                    retained = self._retained
                    self._retained = None
                    if retained is not None:
                        self._reruns_scheduled += 1
            flight.done.set()
            if first:
                self._notify_settled(flight)
            if retained is not None:
                self._start_retained(retained)

    def _should_memoize(
        self, result: dict[str, Any] | None, error: BaseException | None
    ) -> bool:
        """Whether this completion is a verdict on its inputs worth keeping."""
        if isinstance(result, dict) and result.get("ok") is False:
            return True
        if error is None:
            return False
        try:
            return bool(self._memoizable(error))
        except Exception:  # noqa: BLE001 — a predicate that cannot answer
            # Remembering is the safe answer: a retry over inputs that have
            # not moved would only reproduce the failure.
            return True

    def _notify_settled(self, flight: _ComposeFlight) -> None:
        """Hand one completed pass to the owner service, exactly once."""
        if self._on_settled is None:
            return
        try:
            self._on_settled(
                flight.trigger, self._outcome_from(flight, status="composed")
            )
        except Exception:  # noqa: BLE001 — a completion hook never breaks the seam
            pass

    def _remember_failure_locked(self, inputs_hash: str, outcome: ComposeOutcome) -> None:
        self._failures[inputs_hash] = outcome
        while len(self._failures) > _FAILURE_MEMO_LIMIT:
            self._failures.pop(next(iter(self._failures)))

    def _start_retained(self, retained: _RetainedDemand) -> None:
        def _run() -> None:
            try:
                self.request(
                    trigger=retained.trigger, wait=True, options=retained.options
                )
            except BaseException as exc:  # noqa: BLE001 — a bare thread's last frame
                if self._log is not None:
                    try:
                        self._log(
                            level="error",
                            event="skill_auto_compose_failed",
                            message="Automatic skill composition failed.",
                            trigger=retained.trigger,
                            exception=exc if isinstance(exc, Exception) else None,
                        )
                    except Exception:  # noqa: BLE001 — logging is subordinate
                        pass
            finally:
                self._release_rerun()

        try:
            self._spawn(_run, "openphysics-compose-rerun")
        except Exception:  # noqa: BLE001 — a dropped rerun costs freshness, not state
            self._release_rerun()

    def _release_rerun(self) -> None:
        with self._lock:
            if self._reruns_scheduled > 0:
                self._reruns_scheduled -= 1

    def _outcome_from(
        self, flight: _ComposeFlight, *, status: ComposeStatus
    ) -> ComposeOutcome:
        return ComposeOutcome(
            status=status,
            result=flight.result,
            error=flight.error,
            inputs_hash=flight.inputs_hash,
        )

    def _log_joined(self, trigger: str, joined_trigger: str) -> None:
        if self._log is None:
            return
        try:
            self._log(
                level="info",
                event="skill_auto_compose_joined",
                message="Automatic skill composition joined a pass already running.",
                trigger=trigger,
                joined_trigger=joined_trigger,
            )
        except Exception:  # noqa: BLE001 — logging is subordinate to the pass
            pass


def _spawn_detached(target: Callable[[], None], name: str) -> None:
    threading.Thread(target=target, name=name, daemon=True).start()
