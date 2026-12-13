"""Add-time prefetch cache for chat share links.

The Literature panel fetches a share link the moment the user pastes it
(`POST /wizard/share-link/prefetch`) and imports it only when the user
commits the staged rows, so the raw payload lives here in between: a
process-wide, in-memory cache keyed by canonical URL. Single-flight semantics
make the commit-while-fetching edge safe — an import that arrives mid-fetch
joins the in-flight fetch instead of starting a second one — and TTL eviction
keeps an abandoned staging list from holding payloads forever. Nothing touches
disk until the import. An import of a link nobody prefetched fetches here on
the spot.

Failed fetches are not cached: re-adding the same link retries.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from .fetch import DEFAULT_TIMEOUT, FetchedShare, fetch_share
from .links import (
    ChatImportError,
    ShareFetchError,
    ShareLinkError,
    UnsupportedSourceError,
    parse_share_link,
)

DEFAULT_TTL_SECONDS = 30 * 60.0


@dataclass(frozen=True, slots=True)
class PrefetchOutcome:
    """The row-UI verdict for one pasted link."""

    url: str
    status: str  # "ok" | "unsupported" | "error"
    canonical_url: str | None = None
    source: str | None = None
    title: str | None = None
    error: str | None = None

    def to_payload(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "canonical_url": self.canonical_url,
            "source": self.source,
            "status": self.status,
            "title": self.title,
            "error": self.error,
        }


class _Entry:
    __slots__ = ("done", "fetched", "error", "expires_at")

    def __init__(self) -> None:
        self.done = threading.Event()
        self.fetched: FetchedShare | None = None
        self.error: str | None = None
        self.expires_at: float = float("inf")  # in-flight entries never expire


class SharePrefetchCache:
    """Single-flight, TTL-evicted fetch cache keyed by canonical share URL."""

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        fetcher: Callable[..., FetchedShare] = fetch_share,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl_seconds
        self._fetcher = fetcher
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: dict[str, _Entry] = {}

    def prefetch(self, url: str, *, timeout: float = DEFAULT_TIMEOUT) -> PrefetchOutcome:
        """Fetch-or-join a pasted link and report the row verdict."""
        try:
            link = parse_share_link(url)
        except ShareLinkError as exc:
            return PrefetchOutcome(url=url, status="error", error=str(exc))
        if not link.supported:
            return PrefetchOutcome(
                url=url,
                status="unsupported",
                canonical_url=link.canonical_url,
                source=link.source,
                error=link.unsupported_reason,
            )
        try:
            fetched = self._get_or_fetch(link.canonical_url, timeout=timeout)
        except ChatImportError as exc:
            return PrefetchOutcome(
                url=url,
                status="error",
                canonical_url=link.canonical_url,
                source=link.source,
                error=str(exc),
            )
        return PrefetchOutcome(
            url=url,
            status="ok",
            canonical_url=link.canonical_url,
            source=link.source,
            title=fetched.title,
        )

    def get_fetched(self, url: str, *, timeout: float = DEFAULT_TIMEOUT) -> FetchedShare:
        """The fetched payload for a link, for the import path.

        Joins an in-flight prefetch, reuses a cached one, or fetches fresh on
        a miss (a link nobody prefetched, or a daemon restarted between add
        and Import). Raises
        :class:`ChatImportError` subclasses on parse/unsupported/fetch
        failures.
        """
        link = parse_share_link(url)
        if not link.supported:
            raise UnsupportedSourceError(
                link.unsupported_reason or f"{link.source} share links are not supported."
            )
        return self._get_or_fetch(link.canonical_url, timeout=timeout)

    def _get_or_fetch(self, canonical_url: str, *, timeout: float) -> FetchedShare:
        while True:
            with self._lock:
                self._evict_expired()
                entry = self._entries.get(canonical_url)
                if entry is None:
                    entry = _Entry()
                    self._entries[canonical_url] = entry
                    owner = True
                else:
                    owner = False

            if owner:
                return self._run_fetch(canonical_url, entry, timeout=timeout)

            # Join: generous grace over the fetch timeout so the owner's own
            # timeout error propagates rather than a join timeout.
            entry.done.wait(timeout=timeout + 10.0)
            with self._lock:
                if entry.fetched is not None:
                    entry.expires_at = self._clock() + self._ttl  # sliding TTL
                    return entry.fetched
                # Owner failed (entry dropped) or join timed out: retry the
                # loop — the next pass fetches fresh or joins a newer flight.
                if self._entries.get(canonical_url) is entry:
                    self._entries.pop(canonical_url, None)

    def _run_fetch(self, canonical_url: str, entry: _Entry, *, timeout: float) -> FetchedShare:
        try:
            parsed = parse_share_link(canonical_url)
            fetched = self._fetcher(parsed, timeout=timeout)
        except Exception as exc:
            with self._lock:
                entry.error = str(exc)
                if self._entries.get(canonical_url) is entry:
                    self._entries.pop(canonical_url, None)  # failures retry
                entry.done.set()
            if isinstance(exc, ChatImportError):
                raise
            raise ShareFetchError(f"share fetch failed: {exc}") from exc
        with self._lock:
            entry.fetched = fetched
            entry.expires_at = self._clock() + self._ttl
            entry.done.set()
        return fetched

    def _evict_expired(self) -> None:
        now = self._clock()
        for key in [k for k, e in self._entries.items() if e.expires_at <= now]:
            self._entries.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


# One process-wide cache: share payloads are project-agnostic (same URL, same
# content), and the daemon may serve the prefetch against a different backend
# scope than the eventual init.
shared_prefetch_cache = SharePrefetchCache()
