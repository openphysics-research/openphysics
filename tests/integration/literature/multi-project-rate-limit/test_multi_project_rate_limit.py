"""Shared cross-project INSPIRE / arXiv rate-limiter state.

Two ``TokenBucket`` instances pointed at the same state file behave
as a single bucket: tokens consumed by one are visible to the other.
Same for ``MinIntervalLimiter``: the second instance's first call sees
the first instance's recent take and waits the remaining interval.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.capabilities.literature.arxiv import MinIntervalLimiter
from openphysics.capabilities.literature.inspire import TokenBucket


@pytest.mark.asyncio
async def test_two_buckets_share_quota_via_state_file(tmp_path: Path) -> None:
    """Tokens taken from instance A reduce the budget instance B sees."""
    state = tmp_path / "inspire.json"

    bucket_a = TokenBucket(tokens=3, window_s=1.0, state_path=state)
    bucket_b = TokenBucket(tokens=3, window_s=1.0, state_path=state)

    # Capacity is 3. A takes 2 immediately; B then takes 1 immediately;
    # the next take from either side must block waiting for refill.
    await bucket_a.take()
    await bucket_a.take()
    await bucket_b.take()

    # Wait should now be positive (no tokens left until refill).
    wait = await bucket_b._take_once()  # pyright: ignore[reportPrivateUsage]
    assert wait > 0, f"expected non-zero wait after exhausting shared quota; got {wait}"


@pytest.mark.asyncio
async def test_min_interval_limiter_shares_last_request_timestamp(tmp_path: Path) -> None:
    """B's first take after A's must see A's recent request and wait."""
    state = tmp_path / "arxiv.json"

    limiter_a = MinIntervalLimiter(min_interval_s=0.5, state_path=state)
    limiter_b = MinIntervalLimiter(min_interval_s=0.5, state_path=state)

    await limiter_a.take()
    wait = await limiter_b._take_once()  # pyright: ignore[reportPrivateUsage]
    assert 0.0 < wait <= 0.5, f"expected residual interval; got {wait}"


@pytest.mark.asyncio
async def test_per_process_mode_remains_unshared(tmp_path: Path) -> None:
    """No ``state_path`` keeps the in-memory behavior."""
    a = TokenBucket(tokens=2, window_s=1.0)
    b = TokenBucket(tokens=2, window_s=1.0)

    # A exhausts its own bucket; B still has full capacity.
    await a.take()
    await a.take()
    wait_a = await a._take_once()  # pyright: ignore[reportPrivateUsage]
    wait_b = await b._take_once()  # pyright: ignore[reportPrivateUsage]

    assert wait_a > 0
    assert wait_b == 0.0
