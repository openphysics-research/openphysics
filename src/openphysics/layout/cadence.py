"""Pure batching state: one pending invalidation, no queue of graph snapshots."""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class LayoutPolicy:
    quiet_seconds: float = 0.150
    maximum_batch_seconds: float = 1.0
    poll_seconds: float = 0.250
    interest_seconds: float = 60.0
    retained_generations: int = 2

    def __post_init__(self) -> None:
        durations = (self.quiet_seconds, self.maximum_batch_seconds,
                     self.poll_seconds, self.interest_seconds)
        if (not all(isfinite(value) for value in durations)
                or type(self.retained_generations) is not int
                or self.quiet_seconds < 0 or self.maximum_batch_seconds < 0
                or self.poll_seconds <= 0 or self.interest_seconds <= 0
                or self.retained_generations < 1):
            raise ValueError("invalid layout coordinator policy")


@dataclass
class Pending:
    """Invalidations carry a serial so completion cannot clear a later edit."""

    serial: int = 0
    first: float | None = None
    last: float | None = None
    immediate: bool = False
    retry: bool = False
    fresh: bool = False

    def invalidate(self, now: float, *, immediate: bool = False,
                   retry: bool = False, fresh: bool = False) -> None:
        # Repeated commands share the one pending fresh solve, including while
        # its snapshot is being captured. Ordinary source changes still advance
        # the serial so a later edit cannot be cleared by that capture.
        if fresh and self.fresh:
            self.immediate |= immediate
            self.retry |= retry
            return
        self.serial += 1
        if self.first is None:
            self.first = now
        self.last = now
        self.immediate |= immediate
        self.retry |= retry
        self.fresh |= fresh

    def due(self, now: float, policy: LayoutPolicy) -> bool:
        return self.first is not None and (
            self.immediate or now >= min(self.last + policy.quiet_seconds,
                                         self.first + policy.maximum_batch_seconds)
        )

    def clear(self, serial: int, *, consumed_fresh: bool = False) -> None:
        # A launched fresh solve consumes its command even if a later source
        # invalidation remains pending. That follow-up can use the new basis.
        if consumed_fresh:
            self.fresh = False
        if self.serial == serial:
            self.first = self.last = None
            self.immediate = self.retry = self.fresh = False
