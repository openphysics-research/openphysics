"""Google Scholar best-effort HTML scrape."""

from __future__ import annotations

import asyncio
import contextlib
import html
import re
import time
import urllib.parse
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

import httpx

from openphysics.errors import LiteratureTimeoutError

from .models import Identifiers


SCHOLAR_BASE = "https://scholar.google.com/scholar"
SCHOLAR_PAGE_SIZE = 10
SCHOLAR_MIN_INTERVAL_S = 3.0
SCHOLAR_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# Upstream parity: explicit substring markers that Scholar serves on block /
# CAPTCHA / "sorry" pages. Detect any of these in the response HTML and
# raise ``ScholarBlocked`` so callers see the silent-block path clearly
# rather than treating it as a zero-result query.
_BLOCK_MARKERS: tuple[str, ...] = (
    "Our systems have detected unusual traffic",
    "Please show you're not a robot",
    "/sorry/index",
    'id="captcha-form"',
    "Sorry, we can",
)

# Upstream parity: Scholar emits this string on real zero-result responses so we
# can append a positive-confirmation warning. Lets callers distinguish
# "Scholar confirms no match" from "parser found nothing — possibly a
# silent block we did not catch".
_ZERO_RESULTS_MARKER = "did not match any articles"


@dataclass(slots=True)
class ScholarResult:
    title: str
    url: str = ""
    snippet: str = ""
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    venue: str = ""
    identifiers: Identifiers = field(default_factory=Identifiers)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "title": self.title,
            "url": self.url,
            "snippet": self.snippet,
            "authors": list(self.authors),
            "venue": self.venue,
        }
        if self.year is not None:
            payload["publication_year"] = self.year
        ids = self.identifiers.to_dict()
        if ids:
            payload["identifiers"] = ids
        return payload


class ScholarBlocked(RuntimeError):
    def __init__(self, message: str, *, attempted_query: str = ""):
        super().__init__(message)
        self.attempted_query = attempted_query


class ScholarClient:
    """Best-effort Scholar client. Use as an async context manager."""

    def __init__(
        self,
        *,
        timeout_s: float = 30.0,
        semaphore: asyncio.Semaphore | None = None,
        deadline_s: float = 30.0,
    ):
        self._semaphore = semaphore
        self._deadline_s = deadline_s
        self._client = httpx.AsyncClient(
            timeout=timeout_s,
            headers={
                "User-Agent": SCHOLAR_UA,
                "Accept-Language": "en-US,en;q=0.9",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            },
            follow_redirects=True,
        )
        self._last_fetch = 0.0
        self._lock = asyncio.Lock()

    async def __aenter__(self) -> "ScholarClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._client.aclose()

    async def _wait(self, extra: float = 0.0) -> None:
        async with self._lock:
            now = time.monotonic()
            wait = SCHOLAR_MIN_INTERVAL_S + extra - (now - self._last_fetch)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_fetch = time.monotonic()

    async def search(self, query: str, *, max_results: int = 20) -> dict[str, Any]:
        # Total wall-clock deadline over the whole paginated scrape (all page
        # fetches and inter-page waits), so a slow/blocking Scholar cannot hang
        # the tool. httpx's timeout is per-read, not total.
        try:
            return await asyncio.wait_for(
                self._search_inner(query, max_results=max_results), self._deadline_s
            )
        except TimeoutError as exc:
            raise LiteratureTimeoutError(
                f"Scholar search timed out after {self._deadline_s:g}s (provider slow or throttled)"
            ) from exc

    async def _search_inner(self, query: str, *, max_results: int = 20) -> dict[str, Any]:
        out: list[ScholarResult] = []
        warnings: list[str] = []
        start = 0
        while len(out) < max_results:
            await self._wait()
            async with (self._semaphore or contextlib.nullcontext()):
                resp = await self._client.get(
                    SCHOLAR_BASE,
                    params={"q": query, "hl": "en", "start": start},
                )
            # Upstream parity: 403 / 429 indicate Scholar block / rate-limit;
            # surface as ScholarBlocked rather than an opaque partial.
            if _is_blocked(resp.status_code, resp.text):
                raise ScholarBlocked(
                    f"Scholar block detected (HTTP {resp.status_code}).",
                    attempted_query=query,
                )
            if resp.status_code >= 400:
                warnings.append(f"Scholar returned HTTP {resp.status_code}; results may be partial.")
                break
            try:
                results = parse_scholar_html(resp.text, attempted_query=query)
            except ScholarBlocked as exc:
                warnings.append(str(exc))
                break
            if not results:
                # Upstream parity: append a positive zero-results confirmation when
                # Scholar's HTML carries the "did not match any articles" string.
                if _ZERO_RESULTS_MARKER in resp.text:
                    warnings.append("info: zero results, query confirmed by Scholar")
                break
            out.extend(results)
            start += SCHOLAR_PAGE_SIZE
        return {
            "hits": [result.to_dict() for result in out[:max_results]],
            "count": min(len(out), max_results),
            "warnings": warnings,
            "partial": bool(warnings),
        }


def _is_blocked(status_code: int, body: str) -> bool:
    """Upstream parity: explicit block detection per upstream's tuple."""
    if status_code in (403, 429):
        return True
    return any(marker in body for marker in _BLOCK_MARKERS)


def parse_scholar_html(html_text: str, *, attempted_query: str = "") -> list[ScholarResult]:
    if _is_blocked(200, html_text):
        raise ScholarBlocked(
            "Scholar served a block / CAPTCHA / 'sorry' page.",
            attempted_query=attempted_query,
        )
    parser = _ScholarParser()
    parser.feed(html_text)
    return parser.results


class _ScholarParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.results: list[ScholarResult] = []
        self._in_result = False
        self._in_title = False
        self._in_meta = False
        self._in_snippet = False
        self._title_href = ""
        self._text: list[str] = []
        self._current: dict[str, Any] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = dict(attrs)
        classes = set((attr.get("class") or "").split())
        # Upstream parity: watch the inner ``gs_ri`` info column where
        # ``gs_rt``/``gs_a``/``gs_rs`` actually live as direct children.
        # The outer ``gs_r`` card boundary fires on the first inner
        # ``</div>``, which is structurally wrong.
        if tag == "div" and "gs_ri" in classes:
            self._in_result = True
            self._current = {"title": "", "url": "", "meta": "", "snippet": ""}
        elif self._in_result and tag == "h3" and "gs_rt" in classes:
            self._in_title = True
            self._text = []
        elif self._in_title and tag == "a":
            self._title_href = attr.get("href") or ""
        elif self._in_result and tag == "div" and "gs_a" in classes:
            self._in_meta = True
            self._text = []
        elif self._in_result and tag == "div" and "gs_rs" in classes:
            self._in_snippet = True
            self._text = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "h3" and self._in_title:
            self._current["title"] = _clean(" ".join(self._text))
            self._current["url"] = self._title_href
            self._in_title = False
            self._title_href = ""
        elif tag == "div" and self._in_meta:
            self._current["meta"] = _clean(" ".join(self._text))
            self._in_meta = False
        elif tag == "div" and self._in_snippet:
            self._current["snippet"] = _clean(" ".join(self._text))
            self._in_snippet = False
        elif tag == "div" and self._in_result and self._current.get("title"):
            self.results.append(_result_from_current(self._current))
            self._in_result = False
            self._current = {}

    def handle_data(self, data: str) -> None:
        if self._in_title or self._in_meta or self._in_snippet:
            self._text.append(html.unescape(data))


def _result_from_current(current: dict[str, Any]) -> ScholarResult:
    meta = str(current.get("meta") or "")
    authors, venue, year = _parse_meta(meta)
    url = str(current.get("url") or "")
    return ScholarResult(
        title=str(current.get("title") or ""),
        url=url,
        snippet=str(current.get("snippet") or ""),
        authors=authors,
        venue=venue,
        year=year,
        identifiers=Identifiers(arxiv_id=_extract_arxiv_id(url)),
    )


def _parse_meta(meta: str) -> tuple[list[str], str, int | None]:
    parts = [part.strip() for part in meta.split(" - ") if part.strip()]
    authors = [item.strip() for item in parts[0].split(",")] if parts else []
    rest = " - ".join(parts[1:])
    match = re.search(r"\b(19|20)\d{2}\b", rest)
    return authors, rest, int(match.group(0)) if match else None


def _extract_arxiv_id(url: str) -> str | None:
    parsed = urllib.parse.urlparse(url)
    match = re.search(r"/abs/(\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?", parsed.path, re.IGNORECASE)
    return match.group(1) if match else None


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()
