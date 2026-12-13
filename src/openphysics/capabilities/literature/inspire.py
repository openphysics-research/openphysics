"""INSPIRE-HEP client."""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
import urllib.parse
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

from openphysics.errors import LiteratureTimeoutError

from . import _rate_limit_state
from ._retry_after import (
    backoff_ceiling_s,
    budget_spent,
    clamp_sleep_s,
    parse_retry_after,
)
from .models import Identifiers, Paper, SearchHit, parse_identifier


INSPIRE_BASE = "https://inspirehep.net/api"
INSPIRE_MAX_PAGE_SIZE = 1000
ProgressFn = Callable[[dict[str, Any]], Awaitable[None] | None]

# Projection for list searches: exactly the metadata leaves that
# ``_extract_search_hit`` and ``_identifiers_from_metadata`` read. Restricting
# the response to these trims the payload off every search/citation page
# (up to ``INSPIRE_MAX_PAGE_SIZE`` records). It is applied ONLY to the
# multi-hit search endpoints — never to single-record fetches that need the
# full envelope (e.g. ``references()`` reads ``metadata.references``).
SEARCH_FIELDS = ",".join(
    (
        "control_number",
        "titles.title",
        "authors.full_name",
        "abstracts.value",
        "citation_count",
        "texkeys",
        "arxiv_eprints.value",
        "dois.value",
        "preprint_date",
        "earliest_date",
        "imprints",
    )
)


class InspireError(RuntimeError):
    """Wrapped INSPIRE failure with optional upstream detail."""

    def __init__(self, message: str, *, status: int | None = None, payload: Any = None):
        super().__init__(message)
        self.status = status
        self.payload = payload


class TokenBucket:
    """Token bucket limiter for INSPIRE's per-IP request cadence.

    Default mode is per-process (in-memory state). Pass ``state_path`` to
    opt into the cross-process file-backed mode under the user XDG
    cache (``StandardDirs.app_cache_dir("openphysics")/ratelimit/inspire.json``)
    so multiple OpenPhysics daemons cooperate on a single INSPIRE quota.
    """

    def __init__(
        self,
        tokens: int = 14,
        window_s: float = 5.0,
        *,
        state_path: Path | None = None,
    ):
        self._capacity = max(1, int(tokens))
        self._refill_rate = self._capacity / window_s
        self._tokens = float(self._capacity)
        self._last = time.monotonic()
        self._lock = asyncio.Lock()
        self._state_path = state_path

    async def take(self) -> None:
        async with self._lock:
            while True:
                wait = await self._take_once()
                if wait <= 0.0:
                    return
                await asyncio.sleep(wait)

    async def _take_once(self) -> float:
        if self._state_path is not None:
            return await asyncio.to_thread(
                _rate_limit_state.take_token,
                self._state_path,
                capacity=self._capacity,
                refill_rate=self._refill_rate,
            )
        now = time.monotonic()
        elapsed = now - self._last
        self._tokens = min(self._capacity, self._tokens + elapsed * self._refill_rate)
        self._last = now
        if self._tokens >= 1.0:
            self._tokens -= 1.0
            return 0.0
        return (1.0 - self._tokens) / self._refill_rate


class InspireClient:
    """Stateful INSPIRE client. Use as an async context manager."""

    def __init__(
        self,
        *,
        user_agent: str,
        bucket: TokenBucket | None = None,
        timeout_s: float = 30.0,
        semaphore: asyncio.Semaphore | None = None,
        deadline_s: float = 30.0,
        page_size: int = 250,
        max_pages: int = 4,
        inter_page_delay_s: float = 0.0,
    ) -> None:
        self._bucket = bucket or TokenBucket()
        self._semaphore = semaphore
        self._deadline_s = deadline_s
        self._page_size = max(1, page_size)
        self._max_pages = max(1, max_pages)
        self._inter_page_delay_s = max(0.0, inter_page_delay_s)
        self._client = httpx.AsyncClient(
            timeout=timeout_s,
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            follow_redirects=True,
        )

    async def __aenter__(self) -> "InspireClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._client.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        accept: str = "application/json",
        max_attempts: int = 5,
    ) -> httpx.Response:
        # Total wall-clock deadline over the whole retry loop (gate wait, rate
        # wait, connect, and every attempt). httpx's timeout is per-read, not
        # total, so a stalled/throttled upstream would otherwise never self-cancel.
        try:
            return await asyncio.wait_for(
                self._request_inner(
                    method, url, params=params, accept=accept, max_attempts=max_attempts
                ),
                self._deadline_s,
            )
        except TimeoutError as exc:
            raise LiteratureTimeoutError(
                f"INSPIRE request timed out after {self._deadline_s:g}s "
                f"(provider slow or throttled): {url}"
            ) from exc

    async def _request_inner(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        accept: str = "application/json",
        max_attempts: int = 5,
    ) -> httpx.Response:
        delay = 1.0
        ceiling = backoff_ceiling_s(self._deadline_s)
        started = time.monotonic()
        last_exc: Exception | None = None

        def _sleep_for(desired: float) -> float:
            return clamp_sleep_s(
                desired,
                deadline_s=self._deadline_s,
                elapsed_s=time.monotonic() - started,
            )

        def _budget_spent() -> bool:
            return budget_spent(
                deadline_s=self._deadline_s,
                elapsed_s=time.monotonic() - started,
            )

        # Once the wall-clock budget is spent the loop stops rather than
        # sleeping zero and re-requesting. Equivalent on a real clock — the
        # enclosing ``wait_for`` cancellation is already due at that point — but
        # it makes the exit local to the loop instead of a timing dependence, so
        # a larger ``max_attempts`` cannot spend its remaining attempts on
        # zero-delay requests. Keyed on the budget, not on a zero clamp: a
        # ``Retry-After: 0`` clamps to zero too and legitimately means "retry
        # immediately".
        for _attempt in range(max_attempts):
            await self._bucket.take()
            try:
                async with (self._semaphore or contextlib.nullcontext()):
                    resp = await self._client.request(method, url, params=params, headers={"Accept": accept})
            except httpx.TransportError as exc:
                last_exc = exc
                if _budget_spent():
                    break
                await asyncio.sleep(_sleep_for(delay))
                delay = min(delay * 2, ceiling)
                continue
            # Upstream parity: 429 *and* 5xx both honor server-advised
            # ``Retry-After``, in either RFC 9110 form (delta-seconds or
            # HTTP-date). An absent or unusable header falls back to the local
            # escalating schedule.
            if resp.status_code == 429 or resp.status_code >= 500:
                advised = parse_retry_after(
                    resp.headers.get("Retry-After"), max_wait_s=ceiling
                )
                if _budget_spent():
                    break
                await asyncio.sleep(_sleep_for(delay if advised is None else advised))
                delay = min(delay * 2, ceiling)
                continue
            return resp
        raise InspireError(f"INSPIRE request failed after {max_attempts} attempts: {url}") from last_exc

    async def search(
        self, query: str, *, max_results: int = 20, sort: str = "mostcited"
    ) -> tuple[list[SearchHit], int]:
        size = max(1, min(max_results, INSPIRE_MAX_PAGE_SIZE))
        resp = await self._request(
            "GET",
            f"{INSPIRE_BASE}/literature",
            params={"q": query, "size": size, "sort": sort, "fields": SEARCH_FIELDS},
        )
        if resp.status_code != 200:
            raise InspireError(f"INSPIRE search failed: HTTP {resp.status_code}", status=resp.status_code, payload=resp.text)
        envelope = resp.json().get("hits", {})
        hits = [
            hit
            for item in envelope.get("hits", []) or []
            for hit in [self._extract_search_hit(item.get("metadata", {}))]
            if hit is not None
        ]
        total = int(envelope.get("total", len(hits)))
        return hits, total

    async def fetch_by_arxiv(self, arxiv_id: str) -> Paper:
        return await self._fetch_record(f"{INSPIRE_BASE}/arxiv/{arxiv_id}")

    async def fetch_by_doi(self, doi: str) -> Paper:
        return await self._fetch_record(f"{INSPIRE_BASE}/doi/{urllib.parse.quote(doi, safe='')}")

    async def fetch_by_texkey(self, texkey: str) -> Paper:
        resp = await self._request("GET", f"{INSPIRE_BASE}/literature", params={"q": f"texkey:{texkey}", "size": 1})
        if resp.status_code != 200:
            raise InspireError(f"INSPIRE texkey lookup failed: HTTP {resp.status_code}", status=resp.status_code, payload=resp.text)
        hits = resp.json().get("hits", {}).get("hits", []) or []
        if not hits:
            raise InspireError(f"No INSPIRE record for texkey {texkey!r}", status=404)
        return self._extract_paper(hits[0].get("metadata", {}))

    async def fetch_by_title(self, title: str) -> Paper:
        resp = await self._request("GET", f"{INSPIRE_BASE}/literature", params={"q": f'title:"{title}"', "size": 1})
        if resp.status_code != 200:
            raise InspireError(f"INSPIRE title lookup failed: HTTP {resp.status_code}", status=resp.status_code, payload=resp.text)
        hits = resp.json().get("hits", {}).get("hits", []) or []
        if not hits:
            raise InspireError(f"No INSPIRE record for title {title!r}", status=404)
        return self._extract_paper(hits[0].get("metadata", {}))

    async def resolve(self, identifier: str) -> Paper:
        text = identifier.strip()
        try:
            ids = parse_identifier(text)
        except ValueError:
            return await self.fetch_by_title(text)
        if ids.arxiv_id:
            return await self.fetch_by_arxiv(ids.arxiv_id)
        if ids.doi:
            return await self.fetch_by_doi(ids.doi)
        if ids.inspire_texkey:
            return await self.fetch_by_texkey(ids.inspire_texkey)
        return await self.fetch_by_title(text)

    async def fetch_bibtex(self, identifiers: Identifiers) -> str:
        if identifiers.inspire_texkey:
            url = f"{INSPIRE_BASE}/literature"
            params = {"q": f"texkey:{identifiers.inspire_texkey}", "size": 1, "format": "bibtex"}
        elif identifiers.arxiv_id:
            url = f"{INSPIRE_BASE}/arxiv/{identifiers.arxiv_id}"
            params = {"format": "bibtex"}
        elif identifiers.doi:
            url = f"{INSPIRE_BASE}/doi/{urllib.parse.quote(identifiers.doi, safe='')}"
            params = {"format": "bibtex"}
        else:
            raise InspireError("Cannot fetch BibTeX: no identifier given")
        resp = await self._request("GET", url, params=params, accept="application/x-bibtex")
        if resp.status_code != 200:
            raise InspireError(f"BibTeX fetch failed: HTTP {resp.status_code}", status=resp.status_code, payload=resp.text)
        return resp.text

    async def references(
        self, identifiers: Identifiers, *, max_results: int = -1
    ) -> tuple[list[SearchHit], int]:
        recid = await self._resolve_recid(identifiers)
        resp = await self._request("GET", f"{INSPIRE_BASE}/literature/{recid}")
        if resp.status_code != 200:
            raise InspireError(f"INSPIRE record fetch failed: HTTP {resp.status_code}", status=resp.status_code, payload=resp.text)
        refs = resp.json().get("metadata", {}).get("references", []) or []
        recids: list[int] = []
        for ref in refs:
            href = ref.get("record", {}).get("$ref", "")
            if "/literature/" not in href:
                continue
            try:
                recids.append(int(href.rsplit("/", 1)[-1]))
            except ValueError:
                continue
        total = len(recids)
        cap = total if max_results < 0 else min(max_results, total)
        hits = await self._hits_for_recids(recids[:cap])
        return hits, total

    async def citations(
        self, identifiers: Identifiers, *, max_results: int = -1, progress: ProgressFn | None = None
    ) -> tuple[list[SearchHit], int]:
        recid = await self._resolve_recid(identifiers)
        return await self._collect_query(f"refersto:recid:{recid}", max_results=max_results, progress=progress)

    async def papers_citing_all(
        self, identifiers: list[Identifiers], *, max_results: int = -1, progress: ProgressFn | None = None
    ) -> tuple[list[SearchHit], int]:
        recids = [await self._resolve_recid(ids) for ids in identifiers]
        if not recids:
            return [], 0
        query = " AND ".join(f"refersto:recid:{recid}" for recid in recids)
        return await self._collect_query(query, max_results=max_results, progress=progress)

    async def papers_cited_by_all(
        self, identifiers: list[Identifiers], *, max_results: int = -1, progress: ProgressFn | None = None
    ) -> tuple[list[SearchHit], int]:
        if not identifiers:
            return [], 0
        ref_sets: list[set[tuple[str, str]]] = []
        first_refs: list[SearchHit] | None = None
        for ids in identifiers:
            # Intersect over each input's *complete* bibliography — a client-side
            # intersection is only correct over full reference sets. The display
            # cap (``max_results``) is applied to the finished intersection by the
            # capability layer, so it must not truncate the inputs here.
            refs, _ = await self.references(ids, max_results=-1)
            if first_refs is None:
                first_refs = refs
            ref_sets.append({hit.identifiers.canonical() for hit in refs})
            if progress:
                maybe = progress({"resolved_reference_list": ids.to_dict(), "count": len(refs)})
                if maybe is not None:
                    await maybe
        intersection = set.intersection(*ref_sets) if ref_sets else set()
        result = [hit for hit in (first_refs or []) if hit.identifiers.canonical() in intersection]
        return result, len(result)

    async def _fetch_record(self, url: str) -> Paper:
        resp = await self._request("GET", url)
        if resp.status_code != 200:
            raise InspireError(f"INSPIRE record fetch failed: HTTP {resp.status_code}", status=resp.status_code, payload=resp.text)
        return self._extract_paper(resp.json().get("metadata", {}))

    async def _resolve_recid(self, identifiers: Identifiers) -> int:
        if identifiers.inspire_texkey:
            resp = await self._request("GET", f"{INSPIRE_BASE}/literature", params={"q": f"texkey:{identifiers.inspire_texkey}", "size": 1})
        elif identifiers.arxiv_id:
            resp = await self._request("GET", f"{INSPIRE_BASE}/arxiv/{identifiers.arxiv_id}")
        elif identifiers.doi:
            resp = await self._request("GET", f"{INSPIRE_BASE}/doi/{urllib.parse.quote(identifiers.doi, safe='')}")
        else:
            raise InspireError("Cannot resolve INSPIRE recid without INSPIRE, arXiv, or DOI identifier.")
        if resp.status_code != 200:
            raise InspireError(f"INSPIRE recid lookup failed: HTTP {resp.status_code}", status=resp.status_code, payload=resp.text)
        data = resp.json()
        if "metadata" in data:
            recid = data["metadata"].get("control_number")
        else:
            hits = data.get("hits", {}).get("hits", []) or []
            recid = hits[0].get("metadata", {}).get("control_number") if hits else None
        if recid is None:
            raise InspireError(f"Could not resolve INSPIRE recid for {identifiers.to_dict()!r}")
        return int(recid)

    async def _collect_query(
        self, query: str, *, max_results: int = -1, progress: ProgressFn | None = None
    ) -> tuple[list[SearchHit], int]:
        """Page a query with a hard cap that reaches the API.

        The result cap is applied to INSPIRE's ``size`` (so we pull only what we
        will show, not the whole citation universe), and paging stops at
        ``max_pages`` with a polite inter-page delay. Returns ``(hits, total)``
        where ``total`` is INSPIRE's full match count — the capability derives
        ``capped_upstream`` from ``len(hits) < total``."""
        out: list[SearchHit] = []
        page = 1
        total: int | None = None
        hard_cap = self._page_size * self._max_pages
        cap = hard_cap if max_results < 0 else min(max_results, hard_cap)
        while True:
            size = max(1, min(self._page_size, cap - len(out)))
            resp = await self._request(
                "GET",
                f"{INSPIRE_BASE}/literature",
                params={
                    "q": query,
                    "size": size,
                    "page": page,
                    "sort": "mostrecent",
                    "fields": SEARCH_FIELDS,
                },
            )
            if resp.status_code != 200:
                raise InspireError(f"INSPIRE query failed: HTTP {resp.status_code}", status=resp.status_code, payload=resp.text)
            data = resp.json()
            hits = data.get("hits", {}).get("hits", []) or []
            total = total if total is not None else int(data.get("hits", {}).get("total", len(hits)))
            for item in hits:
                hit = self._extract_search_hit(item.get("metadata", {}))
                if hit is not None:
                    out.append(hit)
            if progress:
                maybe = progress({"query": query, "page": page, "seen": len(out), "total": total})
                if maybe is not None:
                    await maybe
            if len(out) >= cap or len(hits) < size or len(out) >= total or page >= self._max_pages:
                break
            page += 1
            if self._inter_page_delay_s > 0:
                await asyncio.sleep(self._inter_page_delay_s)
        return out, (total if total is not None else len(out))

    # Upstream parity: INSPIRE intermittently returns 502 on OR-queries over
    # ~78+ recids in a single chunk; cap at 25 per chunk (matches
    # upstream's empirically tuned value).
    _RECID_CHUNK_SIZE = 25

    async def _hits_for_recids(self, recids: list[int]) -> list[SearchHit]:
        if not recids:
            return []
        out: list[SearchHit] = []
        chunk_size = self._RECID_CHUNK_SIZE
        for chunk_start in range(0, len(recids), chunk_size):
            if chunk_start > 0 and self._inter_page_delay_s > 0:
                await asyncio.sleep(self._inter_page_delay_s)
            chunk = recids[chunk_start : chunk_start + chunk_size]
            query = " OR ".join(f"recid:{recid}" for recid in chunk)
            chunk_hits, _ = await self.search(query, max_results=len(chunk))
            out.extend(chunk_hits)
        return out

    @staticmethod
    def _extract_search_hit(metadata: dict[str, Any]) -> SearchHit | None:
        ids = _identifiers_from_metadata(metadata)
        try:
            ids.canonical()
        except ValueError:
            return None
        titles = metadata.get("titles") or []
        abstracts = metadata.get("abstracts") or []
        return SearchHit(
            identifiers=ids,
            title=titles[0].get("title", "") if titles else "",
            authors=[author.get("full_name", "") for author in metadata.get("authors") or [] if author.get("full_name")],
            abstract=abstracts[0].get("value", "") if abstracts else "",
            publication_year=_year_from_metadata(metadata),
            citation_count=_citation_count_from_metadata(metadata),
            recid=metadata.get("control_number"),
        )

    @classmethod
    def _extract_paper(cls, metadata: dict[str, Any]) -> Paper:
        hit = cls._extract_search_hit(metadata)
        if hit is None:
            raise InspireError("INSPIRE record has no usable identifier", payload=metadata)
        return Paper(
            identifiers=hit.identifiers,
            folder=hit.identifiers.folder_base(),
            title=hit.title,
            authors=hit.authors,
            abstract=hit.abstract,
            publication_year=hit.publication_year,
            tier=1,
        )


def _identifiers_from_metadata(metadata: dict[str, Any]) -> Identifiers:
    texkeys = metadata.get("texkeys") or []
    arxiv_eprints = metadata.get("arxiv_eprints") or []
    dois = metadata.get("dois") or []
    doi_value = None
    if dois:
        first = dois[0]
        doi_value = first.get("value") if isinstance(first, dict) else str(first)
    return Identifiers(
        inspire_texkey=str(texkeys[0]) if texkeys else None,
        arxiv_id=arxiv_eprints[0].get("value") if arxiv_eprints else None,
        doi=doi_value,
    )


def _citation_count_from_metadata(metadata: dict[str, Any]) -> int | None:
    """Read INSPIRE's ``citation_count`` as an int, or ``None`` if absent.

    Coerced defensively: a missing key (older records, or a response without
    the field projected) or a non-numeric value degrades to ``None`` rather
    than raising.
    """
    value = metadata.get("citation_count")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _year_from_metadata(metadata: dict[str, Any]) -> int | None:
    earliest: int | None = None
    for key in ("preprint_date", "earliest_date", "imprints"):
        value = metadata.get(key)
        if isinstance(value, str):
            match = re.search(r"\b(19|20)\d{2}\b", value)
            if match:
                year = int(match.group(0))
                earliest = year if earliest is None else min(earliest, year)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    candidate = item.get("date") or item.get("date_published")
                    if isinstance(candidate, str):
                        match = re.search(r"\b(19|20)\d{2}\b", candidate)
                        if match:
                            year = int(match.group(0))
                            earliest = year if earliest is None else min(earliest, year)
    return earliest
