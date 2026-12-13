from __future__ import annotations

import io
import os
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from openphysics.capabilities.literature.arxiv import ArxivClient, ArxivError, find_main_tex, parse_atom
from openphysics.capabilities.literature.inspire import InspireClient, TokenBucket
from openphysics.capabilities.literature.pdf import extract_text
from openphysics.capabilities.literature.scholar import ScholarBlocked, parse_scholar_html


ATOM = """\
<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/2601.00001v2</id>
    <published>2026-01-01T00:00:00Z</published>
    <title> Modern ID Paper </title>
    <summary> A useful abstract. </summary>
    <author><name>Alice Smith</name></author>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/hep-th/9901001v1</id>
    <published>1999-01-01T00:00:00Z</published>
    <title> Old ID Paper </title>
    <summary> Another abstract. </summary>
    <author><name>Bob Jones</name></author>
  </entry>
</feed>
"""


def test_arxiv_atom_parses_modern_and_old_ids() -> None:
    hits, _total = parse_atom(ATOM)

    assert [hit.identifiers.arxiv_id for hit in hits] == ["2601.00001", "hep-th/9901001"]
    assert hits[0].publication_year == 2026
    assert hits[1].title == "Old ID Paper"


def test_find_main_tex_scores_document_roots(tmp_path: Path) -> None:
    (tmp_path / "sections").mkdir()
    (tmp_path / "sections" / "intro.tex").write_text("Intro only")
    (tmp_path / "paper.tex").write_text("\\documentclass{article}\n\\begin{document}\n\\input{sections/intro}\n")

    assert find_main_tex(tmp_path) == "paper.tex"


@pytest.mark.asyncio
async def test_arxiv_download_source_extracts_tar_safely(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        data = b"\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n"
        info = tarfile.TarInfo("main.tex")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))

    async def no_sleep(delay: float) -> None:
        return None

    monkeypatch.setattr("openphysics.capabilities.literature.arxiv.asyncio.sleep", no_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=buffer.getvalue())

    client = ArxivClient(user_agent="openphysics/test")
    await client._client.aclose()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    try:
        source = await client.download_source("2601.00001", tmp_path)
    finally:
        await client.aclose()

    assert (source / "main.tex").is_file()


@pytest.mark.asyncio
async def test_arxiv_download_source_rejects_unsafe_tar_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        data = b"bad"
        info = tarfile.TarInfo("../evil.txt")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))

    async def no_sleep(delay: float) -> None:
        return None

    monkeypatch.setattr("openphysics.capabilities.literature.arxiv.asyncio.sleep", no_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=buffer.getvalue())

    client = ArxivClient(user_agent="openphysics/test")
    await client._client.aclose()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    try:
        with pytest.raises(ArxivError, match="Unsafe path"):
            await client.download_source("2601.00001", tmp_path)
    finally:
        await client.aclose()

    assert not (tmp_path / "evil.txt").exists()


@pytest.mark.asyncio
async def test_inspire_search_retries_after_429(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    async def no_sleep(delay: float) -> None:
        return None

    monkeypatch.setattr("openphysics.capabilities.literature.inspire.asyncio.sleep", no_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(
            200,
            json={
                "hits": {
                    "hits": [
                        {
                            "metadata": {
                                "control_number": 123,
                                "texkeys": ["Smith:2026abc"],
                                "arxiv_eprints": [{"value": "2601.00001"}],
                                "titles": [{"title": "Retried paper"}],
                                "authors": [{"full_name": "Alice Smith"}],
                                "preprint_date": "2026-01-01",
                            }
                        }
                    ]
                }
            },
        )

    client = InspireClient(user_agent="openphysics/test", bucket=TokenBucket(tokens=1000))
    await client._client.aclose()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    try:
        hits, total = await client.search("texkey:Smith:2026abc")
    finally:
        await client.aclose()

    assert calls == 2
    assert hits[0].paper_key == "Smith:2026abc"
    assert total == 1


def test_scholar_parser_and_block_detection() -> None:
    # Parser watches ``gs_ri`` (inner info column) per upstream parity.
    html = """
    <div class="gs_r">
      <div class="gs_ri">
        <h3 class="gs_rt"><a href="https://arxiv.org/abs/2601.00001">Scholar paper</a></h3>
        <div class="gs_a">Alice Smith, Bob Jones - Journal - 2026</div>
        <div class="gs_rs">A scholar snippet.</div>
      </div>
    </div>
    """

    results = parse_scholar_html(html)

    assert results[0].title == "Scholar paper"
    assert results[0].identifiers.arxiv_id == "2601.00001"
    assert results[0].year == 2026
    with pytest.raises(ScholarBlocked):
        parse_scholar_html("Our systems have detected unusual traffic")


def test_pdf_extraction_lazy_import_and_blank_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")

    class FakePage:
        def extract_text(self) -> str:
            return ""

    class FakeReader:
        def __init__(self, path: str) -> None:
            assert path == str(pdf)
            self.pages = [FakePage(), FakePage()]

    monkeypatch.setitem(sys.modules, "pypdf", SimpleNamespace(PdfReader=FakeReader))

    result = extract_text(pdf, max_pages=1)

    assert result["page_count"] == 2
    assert result["extracted_pages"] == 1
    assert result["warnings"] == ["all extracted pages were blank; this PDF may require OCR"]


def test_safe_extract_tar_uses_data_filter_when_available(tmp_path: Path) -> None:
    """Upstream parity: on Python 3.12+ ``_safe_extract_tar`` MUST pass
    ``filter="data"`` so setuid bits are dropped and special files
    are refused (PEP 706). Earlier versions transparently fall back
    via TypeError.
    """
    from openphysics.capabilities.literature import arxiv

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        data = b"hello"
        info = tarfile.TarInfo("plain.txt")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))

    buffer.seek(0)
    seen: dict[str, object] = {}
    real_extractall = tarfile.TarFile.extractall

    def _spy_extractall(self, *args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = dict(kwargs)
        return real_extractall(self, *args, **kwargs)

    monkeypatch_target = tarfile.TarFile
    original = monkeypatch_target.extractall
    monkeypatch_target.extractall = _spy_extractall  # type: ignore[assignment]
    try:
        with tarfile.open(fileobj=buffer, mode="r:gz") as archive:
            arxiv._safe_extract_tar(archive, tmp_path)
    finally:
        monkeypatch_target.extractall = original  # type: ignore[assignment]

    assert seen.get("kwargs", {}).get("filter") == "data", (
        "C12 parity: archive.extractall must be invoked with filter='data' "
        f"on Python 3.12+; observed kwargs={seen.get('kwargs')!r}."
    )
    assert (tmp_path / "plain.txt").is_file()


@pytest.mark.asyncio
async def test_inspire_hits_for_recids_chunks_at_25(monkeypatch: pytest.MonkeyPatch) -> None:
    """Upstream parity: ``_hits_for_recids`` chunks at 25, not 100.

    INSPIRE returns intermittent 502s on OR-queries beyond ~78 recids;
    25 is upstream's empirically tuned value.
    """
    queries: list[str] = []

    async def fake_search(
        self: InspireClient, query: str, *, max_results: int = 20, sort: str = "mostcited"
    ) -> tuple[list, int]:  # noqa: ARG001
        queries.append(query)
        return [], 0

    monkeypatch.setattr(InspireClient, "search", fake_search)

    client = InspireClient(user_agent="openphysics/test", bucket=TokenBucket(tokens=1000))
    try:
        await client._hits_for_recids(list(range(60)))
    finally:
        await client.aclose()

    assert len(queries) == 3  # 60 // 25 == 2 full + 1 partial
    for query in queries:
        recids = query.split(" OR ")
        assert len(recids) <= 25, f"chunk exceeded 25 recids: {len(recids)}"


@pytest.mark.asyncio
async def test_inspire_request_honors_retry_after_on_5xx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Upstream parity: 5xx responses with ``Retry-After`` honor the header.

    Earlier port let 5xx fall through to local backoff, ignoring
    server-advised wait time.
    """
    sleeps: list[float] = []

    async def record_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr("openphysics.capabilities.literature.inspire.asyncio.sleep", record_sleep)

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, headers={"Retry-After": "7"})
        return httpx.Response(200, json={"hits": {"hits": []}})

    client = InspireClient(user_agent="openphysics/test", bucket=TokenBucket(tokens=1000))
    await client._client.aclose()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    try:
        await client.search("texkey:irrelevant")
    finally:
        await client.aclose()

    assert calls == 2
    # The first sleep must reflect the Retry-After value (7s), not the
    # default backoff schedule (which would start at 1.0s and double).
    assert 7.0 in sleeps, f"expected Retry-After sleep of 7.0s; got {sleeps}"


@pytest.mark.asyncio
async def test_inspire_search_extracts_citation_count_and_projects_fields() -> None:
    """``search`` surfaces ``citation_count`` and requests a ``fields=`` projection."""
    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["fields"] = request.url.params.get("fields", "")
        return httpx.Response(
            200,
            json={
                "hits": {
                    "total": 1,
                    "hits": [
                        {
                            "metadata": {
                                "control_number": 42,
                                "texkeys": ["Witten:1986abc"],
                                "titles": [{"title": "Noncommutative geometry"}],
                                "authors": [{"full_name": "Witten, Edward"}],
                                "citation_count": 1234,
                                "preprint_date": "1986-01-01",
                            }
                        }
                    ],
                }
            },
        )

    client = InspireClient(user_agent="openphysics/test", bucket=TokenBucket(tokens=1000))
    await client._client.aclose()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    try:
        hits, _ = await client.search("author:Witten")
    finally:
        await client.aclose()

    assert hits[0].citation_count == 1234
    assert hits[0].to_dict()["citation_count"] == 1234
    # The projection must include the fields the extractor reads.
    assert "citation_count" in captured["fields"]
    assert "titles.title" in captured["fields"]


@pytest.mark.asyncio
async def test_inspire_search_omits_citation_count_when_absent() -> None:
    """A record without ``citation_count`` yields ``None`` and no payload key."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "hits": {
                    "total": 1,
                    "hits": [
                        {
                            "metadata": {
                                "control_number": 7,
                                "texkeys": ["Old:1970xyz"],
                                "titles": [{"title": "Old paper"}],
                                "authors": [{"full_name": "Author, A."}],
                            }
                        }
                    ],
                }
            },
        )

    client = InspireClient(user_agent="openphysics/test", bucket=TokenBucket(tokens=1000))
    await client._client.aclose()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    try:
        hits, _ = await client.search("texkey:Old:1970xyz")
    finally:
        await client.aclose()

    assert hits[0].citation_count is None
    assert "citation_count" not in hits[0].to_dict()


@pytest.mark.asyncio
async def test_inspire_references_fetch_is_not_field_projected() -> None:
    """The single-record fetch behind ``references`` must NOT carry ``fields=``.

    A projection there would drop ``metadata.references`` and silently empty
    the result.
    """
    record_params: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        query = request.url.params.get("q", "")
        if query.startswith("texkey:"):
            # _resolve_recid: texkey lookup → control_number for the citing paper.
            return httpx.Response(
                200,
                json={"hits": {"hits": [{"metadata": {"control_number": 99}}]}},
            )
        if path.endswith("/literature/99"):
            # Single-record fetch — must request the full envelope.
            record_params.append(request.url.params.get("fields", ""))
            return httpx.Response(
                200,
                json={
                    "metadata": {
                        "control_number": 99,
                        "references": [
                            {"record": {"$ref": "https://inspirehep.net/api/literature/123"}}
                        ],
                    }
                },
            )
        # The OR-query that resolves referenced recids back to hits.
        return httpx.Response(
            200,
            json={
                "hits": {
                    "total": 1,
                    "hits": [
                        {
                            "metadata": {
                                "control_number": 123,
                                "texkeys": ["Ref:2000aaa"],
                                "titles": [{"title": "A reference"}],
                                "authors": [{"full_name": "Ref, R."}],
                            }
                        }
                    ],
                }
            },
        )

    from openphysics.capabilities.literature.models import Identifiers

    client = InspireClient(user_agent="openphysics/test", bucket=TokenBucket(tokens=1000))
    await client._client.aclose()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    try:
        hits, total = await client.references(Identifiers(inspire_texkey="Cite:2010ddd"))
    finally:
        await client.aclose()

    assert [hit.paper_key for hit in hits] == ["Ref:2000aaa"]
    assert total == 1
    assert record_params == [""], "references fetch must not project fields"


@pytest.mark.skipif(os.environ.get("OPENPHYSICS_LITERATURE_LIVE") != "1", reason="live literature test disabled")
@pytest.mark.asyncio
async def test_live_inspire_arxiv_smoke(tmp_path: Path) -> None:
    from openphysics.capabilities.literature.arxiv import ArxivClient
    from openphysics.capabilities.literature.inspire import InspireClient

    async with InspireClient(user_agent="openphysics/test-live") as inspire:
        hits, total = await inspire.search("texkey:Planck:2018vyg", max_results=1)
    assert hits
    assert total >= len(hits)

    arxiv_id = hits[0].identifiers.arxiv_id or "1807.06209"
    async with ArxivClient(user_agent="openphysics/test-live") as arxiv:
        paper = await arxiv.fetch_by_arxiv(arxiv_id)
    assert paper.identifiers.arxiv_id == arxiv_id


# --- TLS handshake shape (export.arxiv.org rejects the httpx default) -------
def test_literature_ssl_context_disables_session_tickets() -> None:
    import ssl

    from openphysics.capabilities.literature import _tls

    context = _tls.ssl_context()
    assert context.options & ssl.OP_NO_TICKET
    # The trust store is httpx's own; only resumption is given up.
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_arxiv_client_builds_its_tls_context_from_the_shared_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openphysics.capabilities.literature import _tls
    from openphysics.capabilities.literature import arxiv as arxiv_mod

    calls: list[int] = []
    real = _tls.ssl_context

    def counted():
        calls.append(1)
        return real()

    monkeypatch.setattr(arxiv_mod._tls, "ssl_context", counted)
    ArxivClient(user_agent="test")
    assert calls, "ArxivClient must take its TLS context from _tls.ssl_context()"
