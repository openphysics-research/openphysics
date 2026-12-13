"""``lit.*`` MCP tools — literature search, catalog, paper-reference resolution.

Backed by ``backend.capabilities.get("literature")``. Each tool routes its
result through its formatter in :mod:`openphysics.formatting.lit`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from ..errors import ProjectNotInitializedError, ValidationError
from ._error_envelope import envelope_domain_errors
from ._signatures import optional_param, required_param, tool_signature
from .registry import mcp_tool


def _require_literature(backend: Any) -> Any:
    capability = backend.capabilities.get("literature")
    if capability is None:
        raise ProjectNotInitializedError("literature capability not available")
    return capability


@mcp_tool(
    tool_id="lit.search_inspire",
    namespace="lit",
    classification="capability",
    capability_owner="literature",
    capability_tool_name="search_inspire",
    signature=tool_signature(
        required_param("query", str),
        optional_param("max_results", int | None),
        optional_param("include_abstracts", bool | None),
        optional_param("sort", Literal["mostcited", "mostrecent"] | None),
        optional_param("max_authors", int | None),
    ),
    description=(
        "Search INSPIRE-HEP. `query` is forwarded to INSPIRE's `q=`. "
        'Fielded syntax: `title:"..."`, `author:Witten`, '
        "`texkey:Firat:2024ajp`, `eprint:2401.12345`, "
        "`refersto:recid:NNN` (papers citing record NNN), `de 2024` "
        "(year, range `de 2020->2024`). Quoted phrases for multi-word "
        "values. Boolean `AND` / `OR` / `NOT` — join fielded clauses "
        "explicitly; space-joining them (`author:Smith author:Jones`) is "
        "parsed as free text, not AND, and can return unrelated results. "
        "Example: "
        '`title:"open string field" AND author:Witten AND de 2020->2024`. '
        "Default `max_results=20`. `sort` is `mostcited` (default) or "
        "`mostrecent`. An author-count cap of 20 is applied by default (via "
        "INSPIRE's `ac` operator) to exclude large experimental "
        "collaborations, unless `query` already contains an `ac` clause. "
        "Pass `max_authors=N` to force `ac 1->N`, or `max_authors=0` to "
        "disable the cap and include large collaborations. The response "
        "reports `total_count` and `truncated` against INSPIRE's full match "
        "count, so a slice is distinguishable from a complete result; each "
        "hit carries `citation_count` when INSPIRE reports it. "
        "Reference: https://inspirehep.net/help/knowledge-base/inspire-search."
    ),
)
async def lit_search_inspire(
    backend: Any,
    *,
    query: str,
    max_results: int | None = None,
    include_abstracts: bool | None = None,
    sort: Literal["mostcited", "mostrecent"] | None = None,
    max_authors: int | None = None,
) -> str:
    result = await _require_literature(backend).search_inspire(
        query,
        max_results=max_results,
        include_abstracts=include_abstracts,
        sort=sort if sort is not None else "mostcited",
        max_authors=max_authors,
    )
    return backend.formatting.format_lit_search_inspire(result)


@mcp_tool(
    tool_id="lit.search_arxiv",
    namespace="lit",
    classification="capability",
    capability_owner="literature",
    capability_tool_name="search_arxiv",
    signature=tool_signature(
        required_param("query", str),
        optional_param("category", str | None),
        optional_param("max_results", int | None),
        optional_param("include_abstracts", bool | None),
    ),
    description=(
        "Search arXiv. `query` passes verbatim to arXiv's `search_query=`. "
        'Fielded prefixes: `ti:"..."` (title), `au:Witten` (author), '
        "`abs:tachyon` (abstract), `cat:hep-th` (category), `id:2401.12345`, "
        "`submittedDate:[202001010000 TO 202412312359]` (range). Quoted "
        "phrases for multi-word values. Boolean `AND` / `OR` / `ANDNOT` — join "
        "fielded clauses explicitly; space-joining them (`au:Smith au:Jones`) "
        "is parsed as free text, not AND, and can return hundreds of thousands "
        "of unrelated results. "
        "The optional `category` arg restricts to one or more arXiv categories "
        "(comma-separated, e.g. `hep-th,gr-qc`), wrapping `query` as "
        "`(cat:hep-th OR cat:gr-qc) AND (<query>)` — multiple categories are "
        "OR-ed, so an interdisciplinary search is not silently narrowed to one. "
        'Example: `ti:"tachyon condensation" AND au:Sen ANDNOT cat:hep-ph`. '
        "Default `max_results=20`. The response reports `total_count` and "
        "`truncated` against arXiv's full match count, so a slice is "
        "distinguishable from a complete result. "
        "Reference: https://info.arxiv.org/help/api/user-manual.html#query_details."
    ),
)
async def lit_search_arxiv(
    backend: Any,
    *,
    query: str,
    category: str | None = None,
    max_results: int | None = None,
    include_abstracts: bool | None = None,
) -> str:
    result = await _require_literature(backend).search_arxiv(
        query,
        category=category,
        max_results=max_results,
        include_abstracts=include_abstracts,
    )
    return backend.formatting.format_lit_search_arxiv(result)


@mcp_tool(
    tool_id="lit.search_scholar",
    namespace="lit",
    classification="capability",
    capability_owner="literature",
    capability_tool_name="search_scholar",
    signature=tool_signature(
        required_param("query", str),
        optional_param("max_results", int | None),
    ),
    description=(
        "Search Google Scholar for matching papers (opt-in surface). "
        "Default `max_results=20`. Scholar exposes no total match count: the "
        "response reports `count` and `partial` rather than a `truncated` flag."
    ),
)
async def lit_search_scholar(
    backend: Any,
    *,
    query: str,
    max_results: int | None = None,
) -> str:
    result = await _require_literature(backend).search_scholar(
        query, max_results=max_results
    )
    return backend.formatting.format_lit_search_scholar(result)


@mcp_tool(
    tool_id="lit.register_papers",
    namespace="lit",
    classification="capability",
    capability_owner="literature",
    capability_tool_name="register_papers",
    signature=tool_signature(
        required_param("papers", list[dict[str, Any]]),
    ),
    description=(
        "Register papers into the local literature catalog. `papers` is a list "
        "of entries {identifiers: [str], relevance: str, tier?: 1|2, tags?: "
        "[str]} (tier defaults to 1; tags are added to the catalog entry at "
        "registration — a union with any existing tags, the same as "
        "lit.update_paper's add_tags); each entry registers one paper, with `identifiers` "
        "holding that paper's aliases (INSPIRE texkey, arXiv id, …) tried in "
        "order until one resolves. One call may mix tiers and relevances. At "
        "tier 2 the paper's source and PDF are both fetched inline. "
        "Per-paper failures don't block others; the response "
        "separates `registered`, `errors`, and `fetch_failures` lists, each "
        "entry carrying `paper_index` for cross-attribution."
    ),
)
@envelope_domain_errors(formatter="format_lit_register_papers")
async def lit_register_papers(
    backend: Any,
    *,
    papers: list[Mapping[str, Any]],
) -> str:
    result = await _require_literature(backend).register_papers(papers)
    return backend.formatting.format_lit_register_papers(result)


@mcp_tool(
    tool_id="lit.fetch_paper",
    namespace="lit",
    classification="capability",
    capability_owner="literature",
    capability_tool_name="fetch_paper",
    signature=tool_signature(
        required_param("identifier", str),
        optional_param("kind", Literal["source", "pdf", "both"] | None),
    ),
    description=(
        "Download a paper's content and mark it tier-2 in the catalog, "
        "registering a paper the catalog does not hold. "
        "`kind='both'` (the default) fetches both the arXiv source tree (the "
        ".tex needed for equation, line, and quote work) and the PDF (for the "
        "user to read). `kind='source'` or `kind='pdf'` fetches that one alone."
    ),
)
@envelope_domain_errors(formatter="format_lit_fetch_paper")
async def lit_fetch_paper(
    backend: Any,
    *,
    identifier: str,
    kind: Literal["source", "pdf", "both"] | None = None,
) -> str:
    which = kind or "both"
    if which not in ("source", "pdf", "both"):
        raise ValidationError("kind must be 'source', 'pdf', or 'both'.")
    literature = _require_literature(backend)
    if which == "pdf":
        result = await literature.fetch_pdf(identifier)
    elif which == "source":
        result = await literature.fetch_source(identifier)
    else:
        result = await literature.fetch_both(identifier)
    return backend.formatting.format_lit_fetch_paper(result)


@mcp_tool(
    tool_id="lit.extract_pdf_text",
    namespace="lit",
    classification="capability",
    capability_owner="literature",
    capability_tool_name="extract_pdf_text",
    signature=tool_signature(
        required_param("path_or_identifier", str),
        optional_param("max_pages", int | None),
    ),
    description=(
        "Extract text from a local literature PDF path, or from a paper "
        "identifier (arXiv id / INSPIRE key / DOI / paper_key) "
        "— fetching the PDF if it is not already downloaded, which registers a "
        "paper the catalog does not hold and promotes the paper to tier 2. "
        "Use only when `.tex` source is unavailable or inadequate."
    ),
)
@envelope_domain_errors(formatter="format_lit_extract_pdf_text")
async def lit_extract_pdf_text(
    backend: Any,
    *,
    path_or_identifier: str,
    max_pages: int | None = None,
) -> str:
    result = await _require_literature(backend).extract_pdf_text(
        path_or_identifier, max_pages=max_pages
    )
    return backend.formatting.format_lit_extract_pdf_text(result)


@mcp_tool(
    tool_id="lit.get_references",
    namespace="lit",
    classification="capability",
    capability_owner="literature",
    capability_tool_name="get_references",
    signature=tool_signature(
        required_param("identifier", str),
        optional_param("max_results", int | None),
    ),
    description=(
        "Retrieve the INSPIRE references for a paper (what the given paper "
        "cites). Requires an INSPIRE-resolved catalog row; arXiv-only entries "
        "must resolve through INSPIRE first."
        # The sentence on max_results.
        " `max_results` defaults to the `citation_result_limit` setting and "
        "cannot exceed it; `-1` means no limit."
    ),
)
async def lit_get_references(
    backend: Any,
    *,
    identifier: str,
    max_results: int | None = None,
) -> str:
    result = await _require_literature(backend).get_references(
        identifier, max_results=max_results
    )
    return backend.formatting.format_lit_get_references(result)


@mcp_tool(
    tool_id="lit.get_citations",
    namespace="lit",
    classification="capability",
    capability_owner="literature",
    capability_tool_name="get_citations",
    signature=tool_signature(
        required_param("identifier", str),
        optional_param("max_results", int | None),
    ),
    description=(
        "Retrieve INSPIRE papers citing this paper. Requires an "
        "INSPIRE-resolved catalog row; arXiv-only entries must resolve "
        "through INSPIRE first."
        # The sentence on max_results.
        " `max_results` defaults to the `citation_result_limit` setting and "
        "cannot exceed it; `-1` lifts that limit, and the read then stops at "
        "`citation_page_size` × `citation_max_pages` papers (1,000 by default)."
    ),
)
async def lit_get_citations(
    backend: Any,
    *,
    identifier: str,
    max_results: int | None = None,
) -> str:
    result = await _require_literature(backend).get_citations(
        identifier, max_results=max_results
    )
    return backend.formatting.format_lit_get_citations(result)


@mcp_tool(
    tool_id="lit.find_papers_citing_all",
    namespace="lit",
    classification="capability",
    capability_owner="literature",
    capability_tool_name="find_papers_citing_all",
    signature=tool_signature(
        required_param("identifiers", list[str]),
        optional_param("max_results", int | None),
    ),
    description=(
        "Find papers citing every paper in ``identifiers``. Each identifier "
        "requires an INSPIRE-resolved catalog row."
        # The sentence on max_results.
        " `max_results` defaults to the `citation_result_limit` setting and "
        "cannot exceed it; `-1` lifts that limit, and the read then stops at "
        "`citation_page_size` × `citation_max_pages` papers (1,000 by default)."
    ),
)
async def lit_find_papers_citing_all(
    backend: Any,
    *,
    identifiers: list[str],
    max_results: int | None = None,
) -> str:
    result = await _require_literature(backend).find_papers_citing_all(
        identifiers, max_results=max_results
    )
    return backend.formatting.format_lit_find_papers_citing_all(result)


@mcp_tool(
    tool_id="lit.find_papers_cited_by_all",
    namespace="lit",
    classification="capability",
    capability_owner="literature",
    capability_tool_name="find_papers_cited_by_all",
    signature=tool_signature(
        required_param("identifiers", list[str]),
        optional_param("max_results", int | None),
    ),
    description=(
        "Find papers cited by every paper in ``identifiers``. Each identifier "
        "requires an INSPIRE-resolved catalog row."
        # The sentence on max_results.
        " `max_results` defaults to the `citation_result_limit` setting and "
        "cannot exceed it; `-1` means no limit."
    ),
)
async def lit_find_papers_cited_by_all(
    backend: Any,
    *,
    identifiers: list[str],
    max_results: int | None = None,
) -> str:
    result = await _require_literature(backend).find_papers_cited_by_all(
        identifiers, max_results=max_results
    )
    return backend.formatting.format_lit_find_papers_cited_by_all(result)


@mcp_tool(
    tool_id="lit.list_papers",
    namespace="lit",
    classification="capability",
    capability_owner="literature",
    capability_tool_name="list_papers",
    signature=tool_signature(
        optional_param("tier", Literal[1, 2] | None),
        optional_param("tag", str | None),
        optional_param("author", str | None),
        optional_param("year", int | None),
        optional_param("limit", int | None, 100),
        optional_param("fields", str | None),
    ),
    description=(
        "List entries in the local literature catalog with filters. Each row is "
        "a compact projection (paper_key, identifiers, title, publication_year, "
        "tier, build_policy, tags, relevance, folder, first_three_authors, "
        "author_count, timestamps); the full author list, abstract, and bibtex are omitted so a "
        'single many-author paper cannot blow the token budget. Pass fields="all" '
        "for the full records, or lit.get_paper_metadata for one. "
        "author matches an author whose name holds every word you give as a "
        "whole word, in any order, so a family name alone finds that author's "
        'papers (author="Damgaard"); a name is matched as the catalog stores '
        "it, accents and initials included."
    ),
)
async def lit_list_papers(
    backend: Any,
    *,
    tier: Literal[1, 2] | None = None,
    tag: str | None = None,
    author: str | None = None,
    year: int | None = None,
    limit: int | None = 100,
    fields: str | None = None,
) -> str:
    result = await _require_literature(backend).list_papers(
        tier=tier, tag=tag, author=author, year=year, limit=limit, fields=fields
    )
    return backend.formatting.format_lit_list_papers(result)


@mcp_tool(
    tool_id="lit.get_paper_metadata",
    namespace="lit",
    classification="capability",
    capability_owner="literature",
    capability_tool_name="get_paper_metadata",
    signature=tool_signature(required_param("identifier", str)),
    description=(
        "Get a paper's catalog metadata by identifier. Content downloads are "
        "`lit.fetch_paper`."
    ),
)
async def lit_get_paper_metadata(backend: Any, *, identifier: str) -> str:
    result = await _require_literature(backend).get_paper(identifier)
    return backend.formatting.format_lit_get_paper_metadata(result)


@mcp_tool(
    tool_id="lit.update_paper",
    namespace="lit",
    classification="capability",
    capability_owner="literature",
    capability_tool_name="update_paper",
    signature=tool_signature(
        required_param("identifier", str),
        optional_param("relevance", str | None),
        optional_param("add_tags", list[str] | None),
        optional_param("remove_tags", list[str] | None),
        optional_param("set_tier", Literal[1, 2] | None),
        optional_param("set_build_policy", Literal["buildable", "do_not_build"] | None),
        optional_param("main_tex", str | None),
    ),
    description=(
        "Update a paper's catalog entry (relevance / tags / tier / build policy / "
        "main TeX file). "
        "`build_policy` is the user's standing stance on citing the paper as a "
        "dependency: 'buildable' (the default) or 'do_not_build' — set it only on "
        "the user's instruction. "
        "`main_tex` names the paper's root .tex file, as a path under its "
        "`literature/<folder>/source/` directory; it is the file "
        "`lit.resolve_equation` indexes equation numbers from. Set it when a "
        "fetched paper has no main TeX file recorded and you can identify the root "
        "file yourself; the path must exist in the downloaded source tree."
    ),
)
@envelope_domain_errors(formatter="format_lit_update_paper")
async def lit_update_paper(
    backend: Any,
    *,
    identifier: str,
    relevance: str | None = None,
    add_tags: list[str] | None = None,
    remove_tags: list[str] | None = None,
    set_tier: Literal[1, 2] | None = None,
    set_build_policy: Literal["buildable", "do_not_build"] | None = None,
    main_tex: str | None = None,
) -> str:
    result = await _require_literature(backend).update_paper(
        identifier,
        relevance=relevance,
        add_tags=add_tags,
        remove_tags=remove_tags,
        set_tier=set_tier,
        set_build_policy=set_build_policy,
        main_tex=main_tex,
    )
    return backend.formatting.format_lit_update_paper(result)


@mcp_tool(
    tool_id="lit.resolve_equation",
    namespace="lit",
    classification="capability",
    capability_owner="literature",
    capability_tool_name="resolve_equation",
    signature=tool_signature(
        required_param("paper_key", str),
        optional_param("label", str | None),
        optional_param("file_line", str | None),
        optional_param("auto_promote", bool | None),
    ),
    description=(
        "Resolve an equation reference in a paper's TeX source to its printed "
        "number(s). Pass exactly one of label (the equation's \\label or harvmac "
        "\\eqn name) or file_line — 'path:line' for one source line, or "
        "'path:lo-hi' for an inclusive line range (returns every numbered "
        "equation on those lines: zero, one, or several). Line numbers are "
        "original-source lines. "
        "Requires tier-2 source: if the row is still tier 1, auto_promote=true "
        "fetches the source and PDF first (a network call that writes the "
        "catalog and disk); the default errors without fetching. On a tier-2 "
        "row with no main TeX file recorded, a .tex found in the downloaded "
        "source tree is written to the row along with the equation-index status "
        "of this resolution."
    ),
)
@envelope_domain_errors(formatter="format_lit_resolve_equation")
async def lit_resolve_equation(
    backend: Any,
    *,
    paper_key: str,
    label: str | None = None,
    file_line: str | None = None,
    auto_promote: bool | None = None,
) -> str:
    result = await _require_literature(backend).resolve_equation(
        paper_key,
        label=label,
        file_line=file_line,
        auto_promote=bool(auto_promote),
    )
    return backend.formatting.format_lit_resolve_equation(result)


@mcp_tool(
    tool_id="lit.check_literature_consistency",
    namespace="lit",
    classification="capability",
    capability_owner="literature",
    capability_tool_name="check_literature_consistency",
    signature=tool_signature(optional_param("check_inspire", bool, False)),
    description="Validate local-catalog consistency, optionally cross-checking INSPIRE.",
)
async def lit_check_literature_consistency(
    backend: Any,
    *,
    check_inspire: bool = False,
) -> str:
    result = await _require_literature(backend).check_literature_consistency(
        check_inspire=check_inspire
    )
    rendered = backend.formatting.format_lit_check_literature_consistency(result)
    return "\n".join([rendered, *result.get("inaccessible_paths", [])])


@mcp_tool(
    tool_id="lit.check_citations",
    namespace="lit",
    classification="capability",
    capability_owner="literature",
    capability_tool_name="check_citations",
    signature=tool_signature(optional_param("label", str | None)),
    description=(
        "Check that each `paper_references` entry on graph nodes resolves against "
        "its cited source: the paper is registered, the file and line exist, and "
        "(when an eqLabel is given) the label appears near the cited line. Scans "
        "all nodes carrying `paper_references`, or one node when a `label` is "
        "given. Read-only; warns, never rejects."
    ),
)
async def lit_check_citations(
    backend: Any,
    *,
    label: str | None = None,
) -> str:
    result = await _require_literature(backend).check_citations(label=label)
    rendered = backend.formatting.format_lit_check_citations(result)
    return "\n".join([rendered, *result.get("inaccessible_paths", [])])
