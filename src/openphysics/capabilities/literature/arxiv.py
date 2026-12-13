"""arXiv API client and e-print download helpers."""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import io
import os
import re
import shutil
import tarfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import httpx

from openphysics.errors import LiteratureTimeoutError, OpenPhysicsError
from openphysics.oscompat.regular_files import open_regular_file, path_kind

from ..base import inspection_reason
from . import _rate_limit_state, _tls
from ._retry_after import (
    backoff_ceiling_s,
    budget_spent,
    clamp_sleep_s,
    parse_retry_after,
)
from .models import Identifiers, Paper, SearchHit


ARXIV_API = "https://export.arxiv.org/api/query"
ARXIV_PDF = "https://arxiv.org/pdf"
ARXIV_EPRINT = "https://arxiv.org/e-print"
ARXIV_MAX_PAGE_SIZE = 2000
_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "arxiv": "http://arxiv.org/schemas/atom",
    "opensearch": "http://a9.com/-/spec/opensearch/1.1/",
}


class ArxivError(RuntimeError):
    """Wrapped arXiv failure."""

    def __init__(self, message: str, *, status: int | None = None, payload: Any = None):
        super().__init__(message)
        self.status = status
        self.payload = payload


class MinIntervalLimiter:
    """Enforce a minimum interval between upstream requests.

    Default mode is per-process (in-memory state). Pass ``state_path`` to
    opt into the cross-process file-backed mode under the user XDG
    cache (``StandardDirs.app_cache_dir("openphysics")/ratelimit/arxiv.json``)
    so multiple OpenPhysics daemons cooperate on arXiv's per-IP cadence.
    """

    def __init__(self, min_interval_s: float = 3.0, *, state_path: Path | None = None):
        self._min = min_interval_s
        self._last = 0.0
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
                _rate_limit_state.claim_min_interval,
                self._state_path,
                min_interval_s=self._min,
            )
        now = time.monotonic()
        wait = self._min - (now - self._last)
        if wait > 0:
            return wait
        self._last = time.monotonic()
        return 0.0


class ArxivClient:
    """arXiv API + e-print download client. Use as an async context manager."""

    def __init__(
        self,
        *,
        user_agent: str,
        limiter: MinIntervalLimiter | None = None,
        timeout_s: float = 60.0,
        semaphore: asyncio.Semaphore | None = None,
        deadline_s: float = 30.0,
    ) -> None:
        self._limiter = limiter or MinIntervalLimiter()
        self._semaphore = semaphore
        self._deadline_s = deadline_s
        self._client = httpx.AsyncClient(
            timeout=timeout_s,
            headers={"User-Agent": user_agent},
            follow_redirects=True,
            verify=_tls.ssl_context(),
        )

    async def __aenter__(self) -> "ArxivClient":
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
        max_attempts: int = 4,
    ) -> httpx.Response:
        # Total wall-clock deadline over the whole retry loop (gate wait, rate
        # wait, connect, and every attempt). httpx's timeout is per-read, not
        # total, so a stalled/throttled upstream would otherwise never self-cancel.
        try:
            return await asyncio.wait_for(
                self._request_inner(method, url, params=params, max_attempts=max_attempts),
                self._deadline_s,
            )
        except TimeoutError as exc:
            raise LiteratureTimeoutError(
                f"arXiv request timed out after {self._deadline_s:g}s "
                f"(provider slow or throttled): {url}"
            ) from exc

    async def _request_inner(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        max_attempts: int = 4,
    ) -> httpx.Response:
        delay = 3.0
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
            await self._limiter.take()
            try:
                async with (self._semaphore or contextlib.nullcontext()):
                    resp = await self._client.request(method, url, params=params)
            except httpx.TransportError as exc:
                last_exc = exc
                if _budget_spent():
                    break
                await asyncio.sleep(_sleep_for(delay))
                delay = min(delay * 2, ceiling)
                continue
            if resp.status_code == 429 or resp.status_code >= 500:
                # Server-advised backoff in either RFC 9110 form (delta-seconds
                # or HTTP-date); an absent or unusable header falls back to the
                # local escalating schedule.
                advised = parse_retry_after(
                    resp.headers.get("Retry-After"), max_wait_s=ceiling
                )
                if _budget_spent():
                    break
                await asyncio.sleep(_sleep_for(delay if advised is None else advised))
                delay = min(delay * 2, ceiling)
                continue
            return resp
        raise ArxivError(f"arXiv request failed after {max_attempts} attempts: {url}") from last_exc

    async def search(
        self,
        query: str,
        *,
        max_results: int = 20,
        category: str | list[str] | None = None,
    ) -> tuple[list[SearchHit], int]:
        size = max(1, min(max_results, ARXIV_MAX_PAGE_SIZE))
        search_query = _apply_categories(query, category)
        resp = await self._request(
            "GET",
            ARXIV_API,
            params={
                "search_query": search_query,
                "start": 0,
                "max_results": size,
                "sortBy": "relevance",
                "sortOrder": "descending",
            },
        )
        if resp.status_code != 200:
            raise ArxivError(f"arXiv search failed: HTTP {resp.status_code}", status=resp.status_code, payload=resp.text)
        return parse_atom(resp.text)

    async def fetch_by_arxiv(self, arxiv_id: str) -> Paper:
        resp = await self._request(
            "GET",
            ARXIV_API,
            params={"id_list": arxiv_id, "max_results": 1},
        )
        if resp.status_code != 200:
            raise ArxivError(f"arXiv lookup failed: HTTP {resp.status_code}", status=resp.status_code, payload=resp.text)
        hits, _ = parse_atom(resp.text)
        if not hits:
            raise ArxivError(f"No arXiv record for {arxiv_id!r}")
        hit = hits[0]
        return Paper(
            identifiers=hit.identifiers,
            folder=hit.identifiers.folder_base(),
            title=hit.title,
            authors=hit.authors,
            abstract=hit.abstract,
            publication_year=hit.publication_year,
            bibtex=generate_bibtex(hit),
            tier=1,
        )

    async def download_pdf(self, arxiv_id: str, dest: Path) -> Path:
        out = dest / "paper.pdf"
        found = path_kind(out)
        if found.error is not None:
            raise _download_access_error("PDF", out, found.error) from found.error
        if found.exists:
            try:
                handle, info = open_regular_file(out)
                with handle:
                    if info.st_size > 0 and handle.read(1):
                        return out
            except OSError as exc:
                raise _download_access_error("PDF", out, exc) from exc
        resp = await self._request("GET", f"{ARXIV_PDF}/{arxiv_id}")
        if resp.status_code != 200:
            raise ArxivError(f"arXiv PDF download failed: HTTP {resp.status_code}", status=resp.status_code)
        dest.mkdir(parents=True, exist_ok=True)
        tmp = dest / "paper.pdf.partial"
        tmp.write_bytes(resp.content)
        os.replace(tmp, out)
        return out

    async def download_source(self, arxiv_id: str, dest: Path) -> Path:
        final_dir = dest / "source"
        # A source tree that could not be inspected is not fetched again over.
        found = path_kind(final_dir)
        if found.error is not None:
            raise _download_access_error("source directory", final_dir, found.error) from found.error
        if not found.exists and os.path.islink(final_dir):
            raise OpenPhysicsError(
                f"The source entry at {str(final_dir)!r} is a link without a reachable target."
            )
        if found.exists:
            try:
                with os.scandir(final_dir) as entries:
                    first = next(entries, None)
            except OSError as exc:
                raise OpenPhysicsError(
                    f"The existing source directory {str(final_dir)!r} could not be listed "
                    f"({inspection_reason(exc)})."
                ) from exc
            if first is not None:
                # readdir may see names through a directory that cannot be
                # searched. Establish that entries are reachable before reuse.
                try:
                    first.stat(follow_symlinks=False)
                except OSError as exc:
                    raise _download_access_error("source entry", Path(first.path), exc) from exc
                return final_dir
        resp = await self._request("GET", f"{ARXIV_EPRINT}/{arxiv_id}")
        if resp.status_code != 200:
            raise ArxivError(f"arXiv source download failed: HTTP {resp.status_code}", status=resp.status_code)
        dest.mkdir(parents=True, exist_ok=True)
        partial = dest / "source.partial"
        if os.path.exists(partial):
            await asyncio.to_thread(shutil.rmtree, partial)
        partial.mkdir(parents=True)
        try:
            await asyncio.to_thread(_extract_eprint, resp.content, partial)
            if os.path.exists(final_dir):
                await asyncio.to_thread(shutil.rmtree, final_dir)
            os.replace(partial, final_dir)
        except Exception:
            if os.path.exists(partial):
                await asyncio.to_thread(shutil.rmtree, partial)
            raise
        return final_dir


def _download_access_error(kind: str, path: Path, error: OSError) -> OpenPhysicsError:
    return OpenPhysicsError(
        f"The {kind} at {str(path)!r} could not be accessed ({inspection_reason(error)})."
    )


def _apply_categories(query: str, category: str | list[str] | None) -> str:
    """Restrict a query to one or more arXiv categories.

    ``category`` may be a single category, a list, or a comma/space-separated
    string. Multiple categories are OR-ed — ``(cat:a OR cat:b) AND (query)`` —
    so an interdisciplinary search is not silently narrowed to a single category
    (e.g. a gr-qc paper not cross-listed to hep-th). A single category
    reproduces the historical ``cat:X AND (query)`` form.
    """
    if not category:
        return query
    raw = re.split(r"[,\s]+", category) if isinstance(category, str) else category
    cats: list[str] = []
    for item in raw:
        name = (item or "").strip()
        if name and name not in cats:
            cats.append(name)
    if not cats:
        return query
    clause = f"cat:{cats[0]}" if len(cats) == 1 else "(" + " OR ".join(f"cat:{c}" for c in cats) + ")"
    return f"{clause} AND ({query})"


def parse_atom(xml_text: str) -> tuple[list[SearchHit], int]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ArxivError(f"arXiv returned malformed Atom: {exc}") from exc
    hits: list[SearchHit] = []
    for entry in root.findall("atom:entry", _NS):
        arxiv_id = _extract_arxiv_id(entry)
        if not arxiv_id:
            continue
        title = _entry_text(entry, "atom:title")
        abstract = _entry_text(entry, "atom:summary")
        published = _entry_text(entry, "atom:published")
        authors = [
            name.text.strip()
            for author in entry.findall("atom:author", _NS)
            for name in [author.find("atom:name", _NS)]
            if name is not None and name.text
        ]
        hits.append(
            SearchHit(
                identifiers=Identifiers(arxiv_id=arxiv_id),
                title=title,
                authors=authors,
                abstract=abstract,
                publication_year=_year_from_date(published),
                url=f"https://arxiv.org/abs/{arxiv_id}",
            )
        )
    total_node = root.find("opensearch:totalResults", _NS)
    total = int(total_node.text) if total_node is not None and total_node.text else len(hits)
    return hits, total


def generate_bibtex(hit: SearchHit) -> str:
    key = hit.identifiers.arxiv_id or hit.paper_key
    year = hit.publication_year or "????"
    authors = " and ".join(hit.authors) if hit.authors else "Unknown"
    return (
        f"@misc{{{key.replace('/', '_')},\n"
        f"  title = {{{hit.title}}},\n"
        f"  author = {{{authors}}},\n"
        f"  year = {{{year}}},\n"
        f"  eprint = {{{hit.identifiers.arxiv_id or ''}}},\n"
        f"  archivePrefix = {{arXiv}},\n"
        f"}}\n"
    )


def find_main_tex(source_dir: Path) -> str | None:
    """Check the source tree as it is read and score its readable TeX files."""
    def failed_listing(exc: OSError) -> None:
        raise _download_access_error("source directory", Path(exc.filename or source_dir), exc) from exc

    scored: list[tuple[int, str]] = []
    for folder, directories, files in os.walk(source_dir, onerror=failed_listing):
        # os.walk may silently fail to classify an entry. Probe all the
        # names, including directories it won't descend into through links.
        for name in sorted([*directories, *files]):
            path = Path(folder) / name
            found = path_kind(path)
            if found.error is not None:
                raise _download_access_error("source entry", path, found.error) from found.error
            if found.is_dir:
                continue
            try:
                handle, _ = open_regular_file(path)
                with handle:
                    if path.suffix != ".tex":
                        continue
                    text = handle.read().decode("utf-8", errors="ignore")
            except OSError as exc:
                raise _download_access_error("source entry", path, exc) from exc
            score = 0
            if "\\documentclass" in text:
                score += 100
            if "\\begin{document}" in text:
                score += 80
            if "\\input" in text or "\\include" in text:
                score += 10
            if path.name.lower() in {"main.tex", "ms.tex", "paper.tex"}:
                score += 20
            scored.append((score, str(path.relative_to(source_dir))))
    if not scored:
        return None
    return min(scored, key=lambda item: (-item[0], item[1]))[1]


# The name `_extract_eprint` gives a single-file payload it judged not to be TeX.
_SINGLE_FILE_PAYLOAD_NAME = "main.txt"


def reclassify_single_file_payload(source_dir: Path) -> str | None:
    """Re-run the TeX classifier over an already-extracted single-file e-print.

    ``download_source`` returns a non-empty ``source/`` untouched, so a tree
    extracted before the classifier recognized plain TeX keeps its ``main.txt``
    forever: ``find_main_tex`` globs ``*.tex`` and never sees it, and no
    re-fetch can replace it. Renaming in place is the repair.

    Returns the healed name, or ``None`` when there was nothing to heal.
    """
    payload = source_dir / _SINGLE_FILE_PAYLOAD_NAME
    if not os.path.isfile(payload):
        return None
    healed = payload.with_suffix(".tex")
    if path_kind(healed).exists:
        # Taken, or a name that could not be inspected: nothing is renamed over it.
        return None
    try:
        data = payload.read_bytes()
    except OSError:
        return None
    if not looks_like_tex(data):
        return None
    payload.rename(healed)
    return healed.name


def _extract_eprint(data: bytes, dest: Path) -> None:
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as archive:
            _safe_extract_tar(archive, dest)
            return
    except tarfile.TarError:
        pass
    try:
        decompressed = gzip.decompress(data)
    except OSError:
        decompressed = data
    suffix = ".tex" if looks_like_tex(decompressed) else ".txt"
    (dest / f"main{suffix}").write_bytes(decompressed)


# A single-file e-print is named `main.tex` when its bytes are TeX. The
# alternative name `main.txt` is invisible to `find_main_tex`'s `*.tex` glob, so
# the paper reaches the catalog with a NULL `main_tex` and no equation index.
# LaTeX2e markers alone miss the plain-TeX and harvmac papers that carry no
# `\documentclass` and no `\begin{document}` — hence the wider marker set and
# the control-sequence density fallback below.
_TEX_MARKERS: tuple[bytes, ...] = (
    rb"\documentclass",
    rb"\documentstyle",
    rb"\begin{document}",
    rb"\bye",
)
# `\input` is a marker only where it is the control sequence: TeX's primitive
# `\input file` and LaTeX's `\input{file}`. Matched as a bare substring it also
# fires on prose naming a Windows path (`data\inputs\run1`), which files an
# accompanying README as TeX source.
_TEX_INPUT_MARKER_RE = re.compile(rb"\\input[\s{]")
_CONTROL_SEQUENCE_RE = re.compile(rb"\\[A-Za-z]+")
# Bytes sniffed from the head of the payload. A TeX preamble declares itself
# well inside this; reading further only costs time.
_TEX_SNIFF_BYTES = 65536
# Density floor for the no-marker case: at least this many control sequences,
# and at least one per this many bytes. A marker-less payload that is TeX at all
# is macro source (`\def`, `\font`, `\magnification`) and runs around one control
# sequence per 15 bytes; prose that mentions a Windows path is an order of
# magnitude sparser.
_TEX_MIN_CONTROL_SEQUENCES = 8
_TEX_BYTES_PER_CONTROL_SEQUENCE = 50


def looks_like_tex(data: bytes) -> bool:
    """Whether a single-file e-print payload is TeX source.

    Binary payloads (a PDF-only submission, an image) are never TeX. Text is
    TeX when it carries a TeX document marker, or when control sequences appear
    at a density prose does not reach.
    """
    sample = data[:_TEX_SNIFF_BYTES]
    if not sample.strip():
        return False
    if b"\x00" in sample or sample.lstrip()[:5] == b"%PDF-":
        return False
    if any(marker in sample for marker in _TEX_MARKERS) or _TEX_INPUT_MARKER_RE.search(
        sample
    ):
        return True
    found = len(_CONTROL_SEQUENCE_RE.findall(sample))
    return (
        found >= _TEX_MIN_CONTROL_SEQUENCES
        and found * _TEX_BYTES_PER_CONTROL_SEQUENCE >= len(sample)
    )


def _safe_extract_tar(archive: tarfile.TarFile, dest: Path) -> None:
    dest_resolved = Path(os.path.realpath(dest))
    for member in archive.getmembers():
        target = Path(os.path.realpath(dest / member.name))
        try:
            target.relative_to(dest_resolved)
        except ValueError as exc:
            raise ArxivError(f"Unsafe path in arXiv source archive: {member.name}") from exc
    # ``filter="data"`` (PEP 706) drops setuid bits, refuses special files, and
    # rejects links that resolve outside ``dest`` — the name check above cannot
    # see a symlink member that a later member then writes through. It is the
    # boundary, not a nicety: extract only under it.
    archive.extractall(dest, filter="data")


def _extract_arxiv_id(entry: ET.Element) -> str | None:
    id_el = entry.find("atom:id", _NS)
    raw = id_el.text.strip() if id_el is not None and id_el.text else ""
    match = re.search(r"/abs/(\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?\s*$", raw, re.IGNORECASE)
    return match.group(1) if match else None


def _entry_text(entry: ET.Element, path: str) -> str:
    item = entry.find(path, _NS)
    text = item.text if item is not None and item.text else ""
    return re.sub(r"\s+", " ", text).strip()


def _year_from_date(value: str) -> int | None:
    if len(value) >= 4 and value[:4].isdigit():
        return int(value[:4])
    return None
