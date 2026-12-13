"""Unit tests for the add-time share-link prefetch cache."""

from __future__ import annotations

import threading
import time

import pytest

from openphysics.chat_import import (
    FetchedShare,
    ShareFetchError,
    ShareLinkError,
    UnsupportedSourceError,
)
from openphysics.chat_import import prefetch as prefetch_module
from openphysics.chat_import.links import ShareLink, parse_share_link
from openphysics.chat_import.prefetch import SharePrefetchCache


def _unsupported_link(url: str) -> ShareLink:
    """A recognized-but-unfetchable source, which the registry has none of."""
    return ShareLink(
        source="somewhere",
        share_id="abc",
        canonical_url=url,
        supported=False,
        unsupported_reason="that source exposes no transcript to fetch.",
    )

CHATGPT_URL = "https://chatgpt.com/share/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


def _fetched(link, title="A chat"):
    return FetchedShare(
        link=link,
        payload={"title": title, "mapping": {"n": {}}},
        title=title,
        fetched_at="2026-07-02T12:00:00Z",
    )


def test_prefetch_ok_caches_and_fetches_once() -> None:
    calls: list[str] = []

    def fetcher(link, *, timeout):
        calls.append(link.canonical_url)
        return _fetched(link)

    cache = SharePrefetchCache(fetcher=fetcher)
    outcome = cache.prefetch(CHATGPT_URL)
    assert outcome.status == "ok"
    assert outcome.title == "A chat"
    assert outcome.source == "chatgpt"
    assert outcome.canonical_url == CHATGPT_URL

    # Same conversation again (query-string variant): served from cache.
    again = cache.prefetch(CHATGPT_URL + "?utm_source=share")
    assert again.status == "ok"
    assert calls == [CHATGPT_URL]

    fetched = cache.get_fetched(CHATGPT_URL)
    assert fetched.title == "A chat"
    assert calls == [CHATGPT_URL]


def test_prefetch_reports_bad_links_without_fetching() -> None:
    def fetcher(link, *, timeout):  # pragma: no cover - must not run
        raise AssertionError("fetch must not be attempted")

    cache = SharePrefetchCache(fetcher=fetcher)
    bad = cache.prefetch("https://example.com/share/xyz")
    assert bad.status == "error"
    assert "Supported" in (bad.error or "")

    unregistered = cache.prefetch("https://share.notes.example/gCIl5T5btB4y")
    assert unregistered.status == "error"
    assert "Supported" in (unregistered.error or "")


def test_failed_fetches_are_not_cached_so_retry_refetches() -> None:
    attempts: list[int] = []

    def fetcher(link, *, timeout):
        attempts.append(1)
        if len(attempts) == 1:
            raise ShareFetchError("boom")
        return _fetched(link, title="second try")

    cache = SharePrefetchCache(fetcher=fetcher)
    first = cache.prefetch(CHATGPT_URL)
    assert first.status == "error"
    assert "boom" in (first.error or "")

    second = cache.prefetch(CHATGPT_URL)
    assert second.status == "ok"
    assert second.title == "second try"
    assert len(attempts) == 2


def test_concurrent_get_fetched_joins_inflight_prefetch() -> None:
    """The submit-while-fetching edge: init joins the in-flight fetch."""
    release = threading.Event()
    calls: list[str] = []

    def fetcher(link, *, timeout):
        calls.append(link.canonical_url)
        assert release.wait(timeout=5.0)
        return _fetched(link, title="joined")

    cache = SharePrefetchCache(fetcher=fetcher)
    results: dict[str, object] = {}

    def prefetch_thread():
        results["prefetch"] = cache.prefetch(CHATGPT_URL)

    def init_thread():
        results["init"] = cache.get_fetched(CHATGPT_URL)

    t1 = threading.Thread(target=prefetch_thread)
    t1.start()
    while not calls:  # the prefetch owns the fetch
        time.sleep(0.005)
    t2 = threading.Thread(target=init_thread)
    t2.start()
    time.sleep(0.05)  # give init time to reach the join
    release.set()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert calls == [CHATGPT_URL], "the joiner must not start a second fetch"
    assert results["prefetch"].status == "ok"  # type: ignore[union-attr]
    assert results["init"].title == "joined"  # type: ignore[union-attr]


def test_ttl_eviction_refetches_after_expiry() -> None:
    now = {"t": 0.0}
    calls: list[int] = []

    def fetcher(link, *, timeout):
        calls.append(1)
        return _fetched(link)

    cache = SharePrefetchCache(ttl_seconds=100.0, fetcher=fetcher, clock=lambda: now["t"])
    assert cache.prefetch(CHATGPT_URL).status == "ok"
    now["t"] = 50.0
    assert cache.prefetch(CHATGPT_URL).status == "ok"
    assert len(calls) == 1  # still cached (and the sliding TTL refreshed)
    now["t"] = 200.0
    assert cache.prefetch(CHATGPT_URL).status == "ok"
    assert len(calls) == 2  # expired → refetched


def test_get_fetched_raises_for_unsupported_and_bad_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = SharePrefetchCache(fetcher=lambda link, *, timeout: _fetched(link))
    with pytest.raises(ShareLinkError):
        cache.get_fetched("not a url at all")
    with pytest.raises(ShareLinkError):
        cache.get_fetched("https://share.notes.example/abc")

    # The `supported=False` arm has no producer in the registry today, so it is
    # reached by standing one in — otherwise the branch and the `unsupported`
    # verdict it feeds would be uncovered rather than merely unused.
    monkeypatch.setattr(
        prefetch_module, "parse_share_link", lambda url: _unsupported_link(url)
    )
    with pytest.raises(UnsupportedSourceError, match="no transcript to fetch"):
        cache.get_fetched("https://somewhere.example/share/abc")
    assert cache.prefetch("https://somewhere.example/share/abc").status == "unsupported"


def test_parse_share_link_roundtrip_used_by_cache_key() -> None:
    link = parse_share_link(CHATGPT_URL)
    assert parse_share_link(link.canonical_url) == link
