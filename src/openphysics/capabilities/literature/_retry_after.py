"""``Retry-After`` header parsing shared by the INSPIRE and arXiv clients.

RFC 9110 §10.2.3 permits two forms, and upstreams send both:

- ``delta-seconds`` — a non-negative integer count of seconds (``Retry-After: 120``)
- ``HTTP-date`` — an absolute instant (``Retry-After: Wed, 21 Oct 2015 07:28:00 GMT``)

Both retry loops honor server-advised backoff on 429 and 5xx, so both must read
both forms. The header is attacker-adjacent input on the failure path — it arrives
precisely when things are already going wrong — so parsing never raises: an
unreadable, negative, or absurd value yields ``None`` and the caller falls back to
its own backoff schedule.

Sleeps are budgeted against the caller's wall-clock deadline rather than a fixed
ceiling: see :func:`backoff_ceiling_s` and :func:`clamp_sleep_s`.
"""

from __future__ import annotations

import time
from email.utils import parsedate_to_datetime


#: Fraction of the total deadline any single backoff sleep may occupy. At 1/3, a
#: clamped sleep leaves room for the retry that the clamp exists to preserve.
_BACKOFF_DEADLINE_FRACTION = 1.0 / 3.0


def backoff_ceiling_s(deadline_s: float) -> float:
    """Largest single backoff sleep permitted under a ``deadline_s`` budget.

    A ceiling at or above the deadline defeats itself: one clamped sleep consumes
    the entire budget and the loop degenerates to a single attempt. Capping a
    sleep at a third of the deadline keeps at least two attempts reachable.
    """
    return max(0.0, deadline_s) * _BACKOFF_DEADLINE_FRACTION


def clamp_sleep_s(desired_s: float, *, deadline_s: float, elapsed_s: float) -> float:
    """``desired_s`` reduced to what the remaining deadline budget can afford.

    Bounded by the per-sleep ceiling and by the time actually left, so a sleep
    can never run past the deadline and strand the attempt it was waiting for.
    Returns ``0.0`` once the budget is spent — the caller's loop is about to be
    cancelled by its own ``wait_for`` regardless.
    """
    remaining = max(0.0, deadline_s - max(0.0, elapsed_s))
    return max(0.0, min(desired_s, backoff_ceiling_s(deadline_s), remaining))


def budget_spent(*, deadline_s: float, elapsed_s: float) -> bool:
    """Whether the wall-clock budget leaves no room for a further attempt.

    Distinct from ``clamp_sleep_s(...) == 0.0``, which is ambiguous: a clamp of
    zero also arises from a legitimate ``Retry-After: 0`` ("retry immediately")
    while the budget is untouched. A retry loop must keep going in that case and
    stop in this one, so it tests the budget rather than the clamped value.
    """
    return max(0.0, elapsed_s) >= deadline_s


def parse_retry_after(value: str | None, *, max_wait_s: float) -> float | None:
    """Seconds to wait per a ``Retry-After`` header, or ``None`` if unusable.

    Returns a value in ``[0, max_wait_s]``. ``None`` means "no usable advice" —
    the header was absent, malformed, or named an instant already past — and the
    caller should use its own backoff delay. An advised wait longer than
    ``max_wait_s`` is clamped rather than honored in full: a retry loop under a
    wall-clock deadline must not spend the whole budget asleep on one hint.
    Callers derive ``max_wait_s`` from their deadline via
    :func:`backoff_ceiling_s`.
    """
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None

    # delta-seconds. RFC 9110 specifies an integer, but a fractional value is
    # unambiguous and costs nothing to accept.
    try:
        seconds = float(text)
    except ValueError:
        pass
    else:
        if seconds != seconds or seconds in (float("inf"), float("-inf")):  # NaN / inf
            return None
        return max(0.0, min(seconds, max_wait_s))

    # HTTP-date. ``parsedate_to_datetime`` handles IMF-fixdate and the obsolete
    # RFC 850 / asctime forms, and yields an aware datetime for the ``GMT``
    # timezone HTTP mandates.
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        # A date with no zone is not usable as an absolute instant without
        # guessing the server's clock; treat it as no advice.
        return None
    seconds = when.timestamp() - time.time()
    if seconds <= 0:
        # The instant has already passed: retry now, but say so as "no advice"
        # so the caller keeps its own escalating schedule instead of hot-looping.
        return None
    return min(seconds, max_wait_s)
