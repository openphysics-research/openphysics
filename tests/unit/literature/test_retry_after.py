"""``Retry-After`` parsing (RFC 9110 §10.2.3).

The header arrives on the failure path, from a server that is already
misbehaving, so the parser's contract is: return usable seconds or ``None``,
never raise, never advise a wait outside ``[0, max_wait_s]``.
"""

from __future__ import annotations

import email.utils
import time

import pytest

from openphysics.capabilities.literature._retry_after import (
    backoff_ceiling_s,
    clamp_sleep_s,
    parse_retry_after,
)


MAX = 30.0


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("120", MAX),  # clamped
        ("7", 7.0),
        ("  7 ", 7.0),  # OWS around the value
        ("0", 0.0),
        ("-5", 0.0),  # a negative delta means "now", not a negative sleep
    ],
)
def test_delta_seconds_form(header: str, expected: float) -> None:
    assert parse_retry_after(header, max_wait_s=MAX) == expected


def test_future_http_date_form() -> None:
    header = email.utils.formatdate(time.time() + 5, usegmt=True)
    advised = parse_retry_after(header, max_wait_s=MAX)
    assert advised is not None
    assert 0 < advised <= 6


def test_far_future_http_date_is_clamped() -> None:
    header = email.utils.formatdate(time.time() + 86_400, usegmt=True)
    assert parse_retry_after(header, max_wait_s=MAX) == MAX


@pytest.mark.parametrize(
    "header",
    [
        None,
        "",
        "   ",
        "not a date at all",
        "Wed, 21 Oct 2015 07:28:00 GMT",  # already past
        "1e400",  # inf
        "nan",
        "Mon, 99 Xxx 9999 99:99:99 GMT",
    ],
)
def test_unusable_headers_yield_no_advice(header: str | None) -> None:
    """``None`` tells the caller to keep its own escalating backoff. Returning 0 for
    these would turn a throttled upstream into a hot retry loop."""
    assert parse_retry_after(header, max_wait_s=MAX) is None


def test_obsolete_rfc850_date_form_is_accepted() -> None:
    """RFC 9110 requires recipients to accept the obsolete date formats too."""
    when = time.gmtime(time.time() + 10)
    header = time.strftime("%A, %d-%b-%y %H:%M:%S GMT", when)
    advised = parse_retry_after(header, max_wait_s=MAX)
    assert advised is not None
    assert 0 < advised <= 11


class TestDeadlineBudget:
    """A backoff sleep is budgeted against the caller's wall-clock deadline.

    The retry loop runs inside ``asyncio.wait_for(..., deadline_s)``. A ceiling at
    or above the deadline defeats the clamp it implements: one clamped sleep
    consumes the whole budget and the loop yields a single attempt.
    """

    def test_ceiling_leaves_room_for_further_attempts(self) -> None:
        ceiling = backoff_ceiling_s(30.0)
        assert ceiling < 30.0
        # At least two sleeps of the ceiling must fit inside the deadline,
        # otherwise a clamped Retry-After still collapses the loop.
        assert ceiling * 2 <= 30.0

    def test_ceiling_scales_with_the_deadline(self) -> None:
        assert backoff_ceiling_s(60.0) == pytest.approx(2 * backoff_ceiling_s(30.0))

    def test_ceiling_of_a_nonpositive_deadline_is_zero(self) -> None:
        assert backoff_ceiling_s(0.0) == 0.0
        assert backoff_ceiling_s(-5.0) == 0.0

    def test_sleep_is_capped_by_the_ceiling(self) -> None:
        assert clamp_sleep_s(600.0, deadline_s=30.0, elapsed_s=0.0) == backoff_ceiling_s(30.0)

    def test_sleep_shrinks_to_the_remaining_budget(self) -> None:
        """Late in the deadline the ceiling is no longer the binding constraint."""
        assert clamp_sleep_s(10.0, deadline_s=30.0, elapsed_s=28.0) == pytest.approx(2.0)

    def test_sleep_is_zero_once_the_budget_is_spent(self) -> None:
        assert clamp_sleep_s(10.0, deadline_s=30.0, elapsed_s=30.0) == 0.0
        assert clamp_sleep_s(10.0, deadline_s=30.0, elapsed_s=99.0) == 0.0

    def test_a_short_desired_sleep_passes_through(self) -> None:
        assert clamp_sleep_s(2.0, deadline_s=30.0, elapsed_s=0.0) == 2.0

    def test_cumulative_sleeps_never_exceed_the_deadline(self) -> None:
        """Simulated against a fake clock: the honored waits sum within budget."""
        deadline, elapsed = 30.0, 0.0
        honored = []
        for _ in range(5):
            slept = clamp_sleep_s(600.0, deadline_s=deadline, elapsed_s=elapsed)
            honored.append(slept)
            elapsed += slept
        assert sum(honored) <= deadline
        # A clamped Retry-After still leaves multiple non-zero waits, i.e. the
        # retries the clamp exists to preserve actually happen.
        assert len([s for s in honored if s > 0]) >= 2
