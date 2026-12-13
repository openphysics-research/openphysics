"""Unit tests for :mod:`openphysics.mcp.lit_tools`."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import openphysics.formatting as _formatting
from openphysics.errors import ProjectNotInitializedError
from openphysics.mcp import lit_tools
from openphysics.mcp.registry import collect_registry


def _tools_for_capability(registry, capability_id):
    return [
        tool_id
        for tool_id, (metadata, _) in registry.items()
        if metadata.capability_owner == capability_id
    ]


class _FakeLiterature:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple, dict]] = []

    def _record(self, name: str, *args, **kwargs):
        self.calls.append((name, args, kwargs))

    async def search_inspire(self, query, **kwargs):
        self._record("search_inspire", query, **kwargs)
        return {"hits": []}

    async def search_arxiv(self, query, **kwargs):
        self._record("search_arxiv", query, **kwargs)
        return {"hits": []}

    async def search_scholar(self, query, **kwargs):
        self._record("search_scholar", query, **kwargs)
        return {"hits": []}

    async def register_papers(self, papers):
        self._record("register_papers", papers)
        return {"registered": list(papers)}

    async def fetch_source(self, identifier):
        self._record("fetch_source", identifier)
        return {"path": "/tmp"}

    async def fetch_pdf(self, identifier):
        self._record("fetch_pdf", identifier)
        return {"path": "/tmp.pdf"}

    async def fetch_both(self, identifier):
        self._record("fetch_both", identifier)
        return {"path": "/tmp", "pdf_path": "/tmp.pdf"}

    async def extract_pdf_text(self, path, **kwargs):
        self._record("extract_pdf_text", path, **kwargs)
        return {"text": ""}

    async def get_references(self, identifier, **kwargs):
        self._record("get_references", identifier, **kwargs)
        return {"refs": []}

    async def get_citations(self, identifier, **kwargs):
        self._record("get_citations", identifier, **kwargs)
        return {"citations": []}

    async def find_papers_citing_all(self, identifiers, **kwargs):
        self._record("find_papers_citing_all", identifiers, **kwargs)
        return []

    async def find_papers_cited_by_all(self, identifiers, **kwargs):
        self._record("find_papers_cited_by_all", identifiers, **kwargs)
        return []

    async def list_papers(self, **kwargs):
        self._record("list_papers", **kwargs)
        return []

    async def get_paper(self, identifier):
        self._record("get_paper", identifier)
        return {"id": identifier}

    async def update_paper(self, identifier, **kwargs):
        self._record("update_paper", identifier, **kwargs)
        return {"id": identifier}

    async def resolve_equation(self, paper_key, **kwargs):
        self._record("resolve_equation", paper_key, **kwargs)
        return {"equation": None}

    async def check_literature_consistency(self, **kwargs):
        self._record("check_literature_consistency", **kwargs)
        return {"ok": True}


class _FakeCapabilities:
    def __init__(self, literature) -> None:
        self._literature = literature

    def get(self, name):
        return {"literature": self._literature}.get(name)


def _backend(literature=None) -> SimpleNamespace:
    return SimpleNamespace(
        capabilities=_FakeCapabilities(literature or _FakeLiterature()),
        formatting=_formatting,
    )


@pytest.mark.asyncio
async def test_lit_search_inspire_routes_to_capability_and_formats() -> None:
    backend = _backend()
    text = await lit_tools.lit_search_inspire(backend, query="higgs", max_results=5, max_authors=50)
    # Authored prose renders the (empty) result set, not raw JSON.
    assert "INSPIRE results: none." in text
    assert backend.capabilities._literature.calls[-1] == (
        "search_inspire",
        ("higgs",),
        {
            "max_results": 5,
            "include_abstracts": None,
            "sort": "mostcited",
            "max_authors": 50,
        },
    )


@pytest.mark.asyncio
async def test_lit_search_inspire_max_authors_defaults_to_none() -> None:
    backend = _backend()
    await lit_tools.lit_search_inspire(backend, query="higgs")
    _, _, kwargs = backend.capabilities._literature.calls[-1]
    assert kwargs["max_authors"] is None


@pytest.mark.asyncio
async def test_lit_register_papers_passes_papers_batch() -> None:
    backend = _backend()
    papers = [
        {"identifiers": ["1234.5678"], "relevance": "primary"},
        {"identifiers": ["Smith:2026abc"], "relevance": "background", "tier": 2},
    ]
    await lit_tools.lit_register_papers(backend, papers=papers)
    name, args, kwargs = backend.capabilities._literature.calls[-1]
    assert name == "register_papers"
    assert args == (papers,)


@pytest.mark.asyncio
async def test_lit_tool_raises_when_capability_missing() -> None:
    backend = SimpleNamespace(capabilities=SimpleNamespace(get=lambda name: None))
    with pytest.raises(ProjectNotInitializedError, match="literature"):
        await lit_tools.lit_search_inspire(backend, query="higgs")


def test_lit_tools_registry_carries_literature_owner_and_flat_name() -> None:
    registry = collect_registry([lit_tools])
    expected_ids = {
        "lit.search_inspire", "lit.search_arxiv", "lit.search_scholar",
        "lit.register_papers", "lit.fetch_paper",
        "lit.extract_pdf_text", "lit.get_references", "lit.get_citations",
        "lit.find_papers_citing_all", "lit.find_papers_cited_by_all",
        "lit.list_papers", "lit.get_paper_metadata", "lit.update_paper",
        "lit.resolve_equation", "lit.check_literature_consistency",
        "lit.check_citations",
    }
    assert set(registry) == expected_ids
    assert set(_tools_for_capability(registry, "literature")) == expected_ids
    for tool_id, (metadata, _) in registry.items():
        # capability_tool_name must equal the segment after ``lit.``.
        assert metadata.capability_tool_name == tool_id.split(".", 1)[1]


_NO_LIMIT_SENTENCE = (
    " `max_results` defaults to the `citation_result_limit` setting and "
    "cannot exceed it; `-1` means no limit."
)

_FETCH_BOUND_SENTENCE = (
    " `max_results` defaults to the `citation_result_limit` setting and "
    "cannot exceed it; `-1` lifts that limit, and the read then stops at "
    "`citation_page_size` × `citation_max_pages` papers (1,000 by default)."
)


@pytest.mark.parametrize(
    ("tool_id", "sentence"),
    [
        ("lit.get_references", _NO_LIMIT_SENTENCE),
        ("lit.get_citations", _FETCH_BOUND_SENTENCE),
        ("lit.find_papers_citing_all", _FETCH_BOUND_SENTENCE),
        ("lit.find_papers_cited_by_all", _NO_LIMIT_SENTENCE),
    ],
)
def test_a_citation_tool_says_what_max_results_defaults_to_and_is_bounded_by(
    tool_id: str, sentence: str
) -> None:
    """The citation tools' ``max_results`` is read against a project setting
    and takes ``-1`` to lift it; a read of citing papers then stops at the
    fetch's own bound. The description is where an agent learns this before
    it calls."""
    metadata, _handler = collect_registry([lit_tools])[tool_id]
    assert metadata.description.endswith(sentence)


@pytest.mark.asyncio
async def test_lit_fetch_paper_defaults_to_both() -> None:
    """An omitted kind fetches both artifacts: the source tree for the agent
    and the PDF for the user."""
    backend = _backend()
    await lit_tools.lit_fetch_paper(backend, identifier="1234.5678")
    name, args, _ = backend.capabilities._literature.calls[-1]
    assert name == "fetch_both"
    assert args == ("1234.5678",)


@pytest.mark.asyncio
async def test_lit_fetch_paper_kind_both_is_the_explicit_form_of_the_default() -> None:
    backend = _backend()
    await lit_tools.lit_fetch_paper(backend, identifier="1234.5678", kind="both")
    name, args, _ = backend.capabilities._literature.calls[-1]
    assert name == "fetch_both"
    assert args == ("1234.5678",)


@pytest.mark.asyncio
async def test_lit_fetch_paper_kind_source_routes_to_fetch_source() -> None:
    backend = _backend()
    await lit_tools.lit_fetch_paper(backend, identifier="1234.5678", kind="source")
    name, args, _ = backend.capabilities._literature.calls[-1]
    assert name == "fetch_source"
    assert args == ("1234.5678",)


@pytest.mark.asyncio
async def test_lit_fetch_paper_kind_pdf_routes_to_fetch_pdf() -> None:
    backend = _backend()
    await lit_tools.lit_fetch_paper(backend, identifier="1234.5678", kind="pdf")
    name, args, _ = backend.capabilities._literature.calls[-1]
    assert name == "fetch_pdf"
    assert args == ("1234.5678",)


@pytest.mark.asyncio
async def test_lit_fetch_paper_rejects_unknown_kind() -> None:
    backend = _backend()
    text = await lit_tools.lit_fetch_paper(
        backend, identifier="1234.5678", kind="tarball"
    )
    assert "lit.fetch_paper rejected" in text
    assert "source" in text
    assert backend.capabilities._literature.calls == []
