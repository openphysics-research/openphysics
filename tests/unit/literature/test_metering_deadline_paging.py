"""Regression tests for the literature-hang fix.

Covers the total per-request wall-clock deadline, the per-provider outbound
concurrency gate, the API-side citation cap + bounded paging, arXiv
multi-category search, and the cross-process rate-limiter wall-clock fix.
Network is faked with ``httpx.MockTransport`` — no real calls, no real sleeps.
"""

from __future__ import annotations

import asyncio
import dataclasses
from types import SimpleNamespace

import httpx
import pytest

from openphysics.capabilities.literature import _rate_limit_state
from openphysics.capabilities.literature import inspire as inspire_mod
from openphysics.capabilities.literature._retry_after import backoff_ceiling_s
from openphysics.capabilities.literature.arxiv import ArxivClient, _apply_categories
from openphysics.capabilities.literature.capability import LiteratureConfig
from openphysics.capabilities.literature.inspire import InspireClient
from openphysics.capabilities.literature.models import Identifiers
from openphysics.errors import LiteratureTimeoutError
from openphysics.project import DEFAULT_CONFIG

_EMPTY_ATOM = (
    '<?xml version="1.0"?>'
    '<feed xmlns="http://www.w3.org/2005/Atom" '
    'xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">'
    "<opensearch:totalResults>0</opensearch:totalResults></feed>"
)


async def _no_wait() -> None:
    return None


def _inspire(**kwargs: object) -> InspireClient:
    client = InspireClient(user_agent="test", **kwargs)  # type: ignore[arg-type]
    client._bucket.take = _no_wait  # type: ignore[assignment]  # skip rate-limit sleeps
    return client


# --- config parity (no contract gate guards this drift) --------------------
def test_literature_config_fields_match_default_config() -> None:
    fields = {f.name for f in dataclasses.fields(LiteratureConfig)}
    default_keys = set(DEFAULT_CONFIG["capabilities"]["literature"])
    assert fields == default_keys


# --- total per-request deadline --------------------------------------------
@pytest.mark.asyncio
async def test_request_total_deadline_raises_literature_timeout() -> None:
    async def stall(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)  # a trickling / half-open upstream
        return httpx.Response(200, json={})

    client = _inspire(deadline_s=0.2)
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(stall))
    try:
        with pytest.raises(LiteratureTimeoutError):
            await client._request("GET", "https://inspirehep.net/api/literature")
    finally:
        await client._client.aclose()


# --- per-provider concurrency gate -----------------------------------------
async def _drive_concurrency(client: InspireClient, n: int) -> int:
    live = peak = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal live, peak
        live += 1
        peak = max(peak, live)
        await asyncio.sleep(0.02)
        live -= 1
        return httpx.Response(200, json={"hits": {"hits": [], "total": 0}})

    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        await asyncio.gather(*[client._request("GET", "https://x/lit") for _ in range(n)])
    finally:
        await client._client.aclose()
    return peak


@pytest.mark.asyncio
async def test_concurrency_gate_bounds_in_flight_requests() -> None:
    assert await _drive_concurrency(_inspire(semaphore=asyncio.Semaphore(2)), 8) <= 2
    assert await _drive_concurrency(_inspire(semaphore=asyncio.Semaphore(1)), 6) == 1


@pytest.mark.asyncio
async def test_no_gate_allows_full_concurrency() -> None:
    assert await _drive_concurrency(_inspire(), 5) == 5


# --- Retry-After: both RFC 9110 forms, and no crash on garbage --------------
def _throttling_transport(header: str | None) -> httpx.MockTransport:
    """Always answers 429, optionally with a ``Retry-After``."""

    def handler(request: httpx.Request) -> httpx.Response:
        headers = {} if header is None else {"Retry-After": header}
        return httpx.Response(429, headers=headers, json={})

    return httpx.MockTransport(handler)


async def _drive_throttled(client, header: str | None, *, monkeypatch, attempts: int):
    """Exhaust the retry loop against a throttling upstream, returning the sleeps."""
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    client._client = httpx.AsyncClient(transport=_throttling_transport(header))
    try:
        with pytest.raises(Exception) as excinfo:
            await client._request("GET", "https://x/lit", max_attempts=attempts)
    finally:
        await client._client.aclose()
    return slept, excinfo.value


@pytest.mark.asyncio
@pytest.mark.parametrize("header", ["Wed, 21 Oct 2015 07:28:00 GMT", "not-a-number", "-1"])
async def test_http_date_retry_after_does_not_crash_the_retry_loop(
    header: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """RFC 9110 allows ``Retry-After`` as an HTTP-date, and both clients' comments
    claim support. ``float()`` on one raised an uncaught ValueError straight out of
    the tool call instead of backing off — the retry loop never ran."""
    for client in (_inspire(), ArxivClient(user_agent="test")):
        if hasattr(client, "_limiter"):
            client._limiter.take = _no_wait  # type: ignore[assignment]
        _, error = await _drive_throttled(client, header, monkeypatch=monkeypatch, attempts=2)
        assert not isinstance(error, ValueError)
        assert "after 2 attempts" in str(error)


@pytest.mark.asyncio
async def test_delta_seconds_retry_after_is_honored(monkeypatch: pytest.MonkeyPatch) -> None:
    """The delta-seconds form still drives the sleep, clamped to the backoff
    ceiling so one server hint cannot consume the whole request deadline."""
    client = _inspire()
    slept, _ = await _drive_throttled(client, "7", monkeypatch=monkeypatch, attempts=2)
    assert slept[0] == 7.0

    client = _inspire()
    slept, _ = await _drive_throttled(client, "99999", monkeypatch=monkeypatch, attempts=2)
    # Clamped to the deadline-derived ceiling, which must stay strictly under the
    # deadline: a sleep equal to it would consume the whole budget in one wait.
    assert slept[0] == backoff_ceiling_s(client._deadline_s)
    assert slept[0] < client._deadline_s


@pytest.mark.asyncio
async def test_a_clamped_retry_after_still_leaves_room_for_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A huge ``Retry-After`` must not collapse the loop to a single attempt.

    With the ceiling set equal to ``request_deadline_s`` the first clamped sleep
    alone consumed the entire deadline, so ``wait_for`` cancelled the loop before
    any retry ran. Driven here against a fake clock that advances by each slept
    amount, so the elapsed-budget arithmetic is genuinely exercised.
    """
    client = _inspire()
    clock = {"t": 0.0}
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)
        clock["t"] += seconds

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(inspire_mod.time, "monotonic", lambda: clock["t"])
    client._client = httpx.AsyncClient(transport=_throttling_transport("99999"))
    try:
        with pytest.raises(Exception):
            await client._request_inner("GET", "https://x/lit", max_attempts=5)
    finally:
        await client._client.aclose()

    assert sum(slept) <= client._deadline_s, "backoff overran the request deadline"
    assert len([s for s in slept if s > 0]) >= 2, "no retry survived the clamped wait"


@pytest.mark.asyncio
async def test_future_http_date_retry_after_is_honored(monkeypatch: pytest.MonkeyPatch) -> None:
    """A date form the server means is respected as an absolute instant."""
    import email.utils
    import time

    header = email.utils.formatdate(time.time() + 5, usegmt=True)
    slept, _ = await _drive_throttled(_inspire(), header, monkeypatch=monkeypatch, attempts=2)
    assert 0 < slept[0] <= 6


@pytest.mark.asyncio
async def test_unusable_retry_after_falls_back_to_local_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No usable advice means the client's own escalating schedule, not zero — a
    past date must not turn the retry loop into a hot loop."""
    past, _ = await _drive_throttled(
        _inspire(), "Wed, 21 Oct 2015 07:28:00 GMT", monkeypatch=monkeypatch, attempts=3
    )
    absent, _ = await _drive_throttled(_inspire(), None, monkeypatch=monkeypatch, attempts=3)
    assert past == absent
    assert past[0] > 0 and past[1] > past[0]


# --- API-side citation cap + bounded paging --------------------------------
def _citation_handler(sizes: list[int]):
    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        if params.get("q", "").startswith("refersto"):
            n = int(params["size"])
            sizes.append(n)
            hits = [
                {
                    "metadata": {
                        "control_number": 1000 + i,
                        "texkeys": [f"C:2020{i:04d}"],
                        "titles": [{"title": f"c{i}"}],
                    }
                }
                for i in range(n)
            ]
            return httpx.Response(200, json={"hits": {"hits": hits, "total": 5000}})
        return httpx.Response(200, json={"metadata": {"control_number": 42}})

    return handler


@pytest.mark.asyncio
async def test_citation_cap_reaches_api_size_and_bounds_pages() -> None:
    sizes: list[int] = []
    client = _inspire(page_size=250, max_pages=4)
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(_citation_handler(sizes)))
    try:
        # A display cap of 100 must be sent to INSPIRE as size=100 (not 1000),
        # satisfied in a single page.
        hits, total = await client.citations(Identifiers(inspire_texkey="X:2020a"), max_results=100)
        assert sizes == [100]
        assert len(hits) == 100
        assert total == 5000  # INSPIRE's true count is preserved for the payload

        # An unlimited fetch is bounded by page_size * max_pages, not the universe.
        sizes.clear()
        hits, total = await client.citations(Identifiers(inspire_texkey="X:2020a"), max_results=-1)
        assert sizes == [250, 250, 250, 250]
        assert len(hits) == 1000
    finally:
        await client._client.aclose()


# --- arXiv multi-category --------------------------------------------------
def test_apply_categories_forms() -> None:
    assert _apply_categories("all:x", None) == "all:x"
    assert _apply_categories("all:x", "hep-th") == "cat:hep-th AND (all:x)"
    assert _apply_categories("all:x", "hep-th,gr-qc") == "(cat:hep-th OR cat:gr-qc) AND (all:x)"
    assert _apply_categories("all:x", ["hep-th", "gr-qc"]) == "(cat:hep-th OR cat:gr-qc) AND (all:x)"
    assert _apply_categories("all:x", "hep-th, hep-th  gr-qc") == "(cat:hep-th OR cat:gr-qc) AND (all:x)"


@pytest.mark.asyncio
async def test_search_arxiv_multi_category_reaches_the_query() -> None:
    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["q"] = dict(request.url.params).get("search_query", "")
        return httpx.Response(200, text=_EMPTY_ATOM)

    client = ArxivClient(user_agent="test")
    client._limiter.take = _no_wait  # type: ignore[assignment]
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        await client.search("all:TTbar", category="hep-th,gr-qc")
    finally:
        await client._client.aclose()
    assert captured["q"] == "(cat:hep-th OR cat:gr-qc) AND (all:TTbar)"


# --- cross-process rate limiter: wall-clock, not monotonic -----------------
def test_claim_min_interval_uses_wallclock_and_guards_backward_steps(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "arxiv.json"
    clock = {"t": 1_000_000.0}
    monkeypatch.setattr(_rate_limit_state.time, "time", lambda: clock["t"])

    # First claim proceeds immediately and records the timestamp.
    assert _rate_limit_state.claim_min_interval(state, min_interval_s=3.0) == 0.0
    # Immediately after, the caller must wait ~the interval.
    wait = _rate_limit_state.claim_min_interval(state, min_interval_s=3.0)
    assert 2.9 < wait <= 3.0
    # Once the interval has elapsed in wall-clock terms, it proceeds again.
    clock["t"] += 3.0
    assert _rate_limit_state.claim_min_interval(state, min_interval_s=3.0) == 0.0
    # A backward clock step (NTP) must not inflate the wait beyond min_interval.
    clock["t"] -= 100.0
    assert _rate_limit_state.claim_min_interval(state, min_interval_s=3.0) <= 3.0


# --- papers_cited_by_all: intersect over FULL bibliographies ----------------
@pytest.mark.asyncio
async def test_papers_cited_by_all_intersects_over_full_bibliographies() -> None:
    """The client-side intersection must fetch each input's *complete*
    bibliography, not the display-capped slice. A paper cited by all inputs but
    sorted past the cap in some bibliography would otherwise be dropped, so a
    hostile display cap must not corrupt the intersection."""
    client = _inspire()

    def _stub(key: str) -> SimpleNamespace:
        return SimpleNamespace(
            identifiers=SimpleNamespace(canonical=lambda k=key: ("texkey", k)),
            paper_key=key,
        )

    common = "Common:2019xyz"
    # The shared paper sorts LAST in each bibliography, so any finite input cap
    # would exclude it from the intersection.
    biblios = {
        "A": [_stub("A:only1"), _stub("A:only2"), _stub(common)],
        "B": [_stub("B:only1"), _stub("B:only2"), _stub(common)],
    }
    seen_caps: list[int] = []

    async def fake_references(identifiers: Identifiers, *, max_results: int = -1):
        seen_caps.append(max_results)
        full = biblios["A" if identifiers.inspire_texkey.startswith("A") else "B"]
        return (full if max_results < 0 else full[:max_results]), len(full)

    client.references = fake_references  # type: ignore[assignment]
    ids_a = Identifiers(inspire_texkey="A:2019")
    ids_b = Identifiers(inspire_texkey="B:2019")

    hits, total = await client.papers_cited_by_all([ids_a, ids_b], max_results=1)

    assert seen_caps == [-1, -1]  # inputs fetched in full, not display-capped
    assert [hit.paper_key for hit in hits] == [common]
    assert total == 1
    await client._client.aclose()


@pytest.mark.asyncio
async def test_spent_budget_stops_the_loop_rather_than_sleeping_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once the deadline is spent the loop breaks instead of firing zero-delay
    requests for its remaining attempts.

    Previously a spent budget clamped every further sleep to 0.0 and the loop
    kept issuing requests, relying entirely on the enclosing ``wait_for`` to
    cancel it. Inert on a real clock, but it made request count a function of
    ``max_attempts`` rather than of the budget — visible the moment the clock is
    faked, and a hazard for any future caller raising ``max_attempts``.
    """
    requests = {"n": 0}
    clock = {"t": 0.0}
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)
        clock["t"] += seconds

    def handler(request: httpx.Request) -> httpx.Response:
        requests["n"] += 1
        return httpx.Response(429, headers={"Retry-After": "600"}, json={})

    client = _inspire()
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(inspire_mod.time, "monotonic", lambda: clock["t"])
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(Exception):
            await client._request_inner("GET", "https://x/lit", max_attempts=20)
    finally:
        await client._client.aclose()

    # Three full-ceiling sleeps exhaust the 30s budget; the loop then stops.
    assert slept == [10.0, 10.0, 10.0]
    assert 0.0 not in slept, "a spent budget must not produce zero-delay retries"
    # Four requests: one per sleep, plus the one that found the budget spent.
    # Crucially this is independent of max_attempts=20.
    assert requests["n"] == 4


@pytest.mark.asyncio
async def test_retry_after_zero_still_retries_immediately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``Retry-After: 0`` clamps to a 0.0 sleep but means "retry now".

    The budget-spent exit must not conflate the two: keying the break on the
    clamped sleep value would abandon the retry a server explicitly invited.
    """
    calls = {"n": 0}

    async def fake_sleep(seconds: float) -> None:
        return None

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0"}, json={})
        return httpx.Response(200, json={"hits": {"hits": [], "total": 0}})

    client = _inspire()
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        resp = await client._request_inner("GET", "https://x/lit", max_attempts=5)
    finally:
        await client._client.aclose()

    assert resp.status_code == 200
    assert calls["n"] == 2, "the invited immediate retry must still happen"
