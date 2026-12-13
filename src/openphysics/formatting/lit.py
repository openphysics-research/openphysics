"""Agent-facing formatters for the ``lit.*`` literature tools.

Search and citation tools share the ``{hits, total_count, shown_count,
omitted_count, truncated}`` payload (hits are compact ``SearchHit`` dicts);
``list_papers`` returns ``{papers, count}``; ``get_paper`` / ``update_paper``
return a full paper dict; the fetch/extract/register/resolve/check tools return
status dicts. These are reads, so they surface the body the agent fetched;
a counted list truncated by limit says so in its heading — ``(showing N of
M)``, the corpus-wide idiom. See ``_style``.
"""

from __future__ import annotations

from typing import Any, Mapping

from ._style import build_policy_marker, error_block


def _rejection(result: Mapping[str, Any], tool_id: str) -> str | None:
    """The rejection render for ``{ok: false, errors: [{message}]}``, else ``None``.

    Tool id, no tense: nothing was written or fetched on this branch, so the
    header must not read as work that happened and was then rejected."""
    if not result.get("ok", True):
        return error_block(f"{tool_id} rejected", result.get("errors"))
    return None


def _author_text(authors: list[Any]) -> str:
    """One clip policy for every author render: first three, then et al.
    Empty renders empty — the caller drops its author segment."""
    if not authors:
        return ""
    text = ", ".join(str(author) for author in authors[:3])
    return f"{text} et al." if len(authors) > 3 else text


def _indented(text: str) -> str:
    return "\n".join(f"  {part}" if part else "" for part in text.rstrip().split("\n"))


def _hit_line(hit: Mapping[str, Any]) -> str:
    authors = _author_text(hit.get("authors") or [])
    author_text = f" — {authors}" if authors else ""
    year = hit.get("publication_year")
    year_text = f" ({year})" if year else ""
    cites = hit.get("citation_count")
    cite_text = f" [{cites} cites]" if cites is not None else ""
    paper_key = hit.get("paper_key")
    arxiv_id = (hit.get("identifiers") or {}).get("arxiv_id")
    # An arXiv-only hit's paper_key IS its arXiv id; don't print it twice.
    arxiv_text = f" arXiv:{arxiv_id}" if arxiv_id and arxiv_id != paper_key else ""
    line = f"- {paper_key}: {hit.get('title')}{author_text}{year_text}{cite_text}{arxiv_text}"
    abstract = hit.get("abstract")
    if abstract:
        line += f"\n{_indented(abstract)}"
    return line


def _hits_block(heading: str, payload: Mapping[str, Any]) -> str:
    hits = payload.get("hits") or []
    if not hits:
        return f"{heading}: none."
    shown = len(hits)
    total = payload.get("total_count")
    if isinstance(total, int) and total > shown:
        # Truncated by limit: say so, or "exactly N matched" and "cut at N"
        # read identically.
        lines = [f"{heading} (showing {shown} of {total})"]
    else:
        lines = [f"{heading} ({total if isinstance(total, int) else shown})"]
    lines.extend(_hit_line(hit) for hit in hits)
    return "\n".join(lines)


def format_lit_search_inspire(result: Mapping[str, Any]) -> str:
    """``lit.search_inspire`` — result of ``literature.search_inspire``."""
    return _hits_block("INSPIRE results", result)


def format_lit_search_arxiv(result: Mapping[str, Any]) -> str:
    """``lit.search_arxiv`` — result of ``literature.search_arxiv``."""
    return _hits_block("arXiv results", result)


def format_lit_search_scholar(result: Mapping[str, Any]) -> str:
    """``lit.search_scholar`` — ``{hits, count, warnings, partial}``.

    Scholar hits are not catalog rows: ``{title, url, snippet, authors, venue,
    publication_year?, identifiers?}`` — no ``paper_key``. The identifiers (or
    failing those, the URL) are the handle for a follow-up
    ``lit.register_papers``."""
    hits = result.get("hits") or []
    lines: list[str] = []
    if not hits:
        lines.append("Scholar results: none.")
    else:
        lines.append(f"Scholar results ({result.get('count', len(hits))})")
        for hit in hits:
            authors = _author_text(hit.get("authors") or [])
            author_text = f" — {authors}" if authors else ""
            year = hit.get("publication_year")
            year_text = f" ({year})" if year else ""
            venue = hit.get("venue")
            venue_text = f" — {venue}" if venue else ""
            arxiv_id = (hit.get("identifiers") or {}).get("arxiv_id")
            handle = f" arXiv:{arxiv_id}" if arxiv_id else (
                f"\n  {hit.get('url')}" if hit.get("url") else ""
            )
            line = f"- {hit.get('title')}{author_text}{year_text}{venue_text}{handle}"
            snippet = hit.get("snippet")
            if snippet:
                line += f"\n{_indented(snippet)}"
            lines.append(line)
    # ``info:``-prefixed producer notes are confirmations, not failures — they
    # render as plain lines, never under a Warnings heading.
    all_warnings = [str(w) for w in (result.get("warnings") or [])]
    infos = [w for w in all_warnings if w.startswith("info:")]
    warnings = [w for w in all_warnings if not w.startswith("info:")]
    lines.extend(infos)
    if warnings:
        lines.append("Warnings:")
        lines.extend(f"  - {warning}" for warning in warnings)
    if result.get("partial"):
        lines.append("Partial result: Scholar stopped early (see warnings).")
    return "\n".join(lines)


def format_lit_get_references(result: Mapping[str, Any]) -> str:
    """``lit.get_references`` — result of ``literature.get_references``."""
    return _hits_block("References", result)


def format_lit_get_citations(result: Mapping[str, Any]) -> str:
    """``lit.get_citations`` — result of ``literature.get_citations``."""
    return _hits_block("Citations", result)


def format_lit_find_papers_citing_all(result: Mapping[str, Any]) -> str:
    """``lit.find_papers_citing_all`` — result of ``literature.find_papers_citing_all``."""
    return _hits_block("Papers citing all", result)


def format_lit_find_papers_cited_by_all(result: Mapping[str, Any]) -> str:
    """``lit.find_papers_cited_by_all`` — result of ``literature.find_papers_cited_by_all``."""
    return _hits_block("Papers cited by all", result)


# Whether a paper's equation numbers can be indexed is decided when its source
# is fetched and re-decided by any later index build. Every render of a paper
# carries the verdict, so the reader learns that `lit.resolve_equation` cannot
# serve this paper before calling it rather than from its failure.
_EQ_INDEX_READY = "ready"
_EQ_INDEX_NO_TEX_SOURCE = "no_tex_source"
_EQ_INDEX_LATEX_UNAVAILABLE = "latex_unavailable"
_EQ_INDEX_FORMAT_UNKNOWN = "format_unknown"
_EQ_INDEX_UNSUPPORTED = "plain_tex_index_unsupported"
_EQ_INDEX_INTERNAL_ERROR = "internal_error"
_EQ_INDEX_COMPILE_FAILED_PREFIX = "compile_failed:"
_EQ_INDEX_UNVERIFIED_PREFIX = "index_unverified:"
_EQ_INDEX_PARTIAL_PREFIX = "partial:"
_EQ_INDEX_PDF_MISSING = f"{_EQ_INDEX_UNVERIFIED_PREFIX}pdf_missing"

# One line per status, stating what the row's verdict *is*. The remedies belong
# to `lit.resolve_equation`'s own errors, where the agent is actually trying to
# resolve something; the exception is the one status a single fetch completes.
_EQ_INDEX_LINES: dict[str, str] = {
    _EQ_INDEX_READY: "Equation index: ready.",
    _EQ_INDEX_NO_TEX_SOURCE: (
        "Equation index: none — the downloaded source contains no .tex file."
    ),
    _EQ_INDEX_LATEX_UNAVAILABLE: (
        "Equation index: none — the LaTeX capability is disabled or its engine "
        "is missing."
    ),
    _EQ_INDEX_FORMAT_UNKNOWN: (
        "Equation index: none — the source could not be classified as LaTeX or "
        "plain TeX."
    ),
    _EQ_INDEX_UNSUPPORTED: (
        "Equation index: none — unrecognized numbering scheme in the plain-TeX "
        "source."
    ),
    # The one status that is not a verdict on the paper: the reader is told not
    # to go looking for a TeX fault, and the diagnosis is in the daemon log.
    _EQ_INDEX_INTERNAL_ERROR: (
        "Equation index: the last build failed on an internal error (not a TeX "
        "problem with this paper)."
    ),
    _EQ_INDEX_PDF_MISSING: (
        "Equation index: pending — awaiting the paper's PDF for verification. "
        "lit.fetch_paper(kind='pdf') completes it."
    ),
}


def _eq_index_lines(paper: Mapping[str, Any]) -> list[str]:
    """The equation-index status block for a detail render. Empty when the row
    has no recorded status — no source fetch has run, so there is no verdict."""
    status = paper.get("eq_index_status")
    if not status:
        return []
    fixed = _EQ_INDEX_LINES.get(str(status))
    if fixed is not None:
        return [fixed]
    if str(status).startswith(_EQ_INDEX_COMPILE_FAILED_PREFIX):
        cause = str(status)[len(_EQ_INDEX_COMPILE_FAILED_PREFIX) :].strip()
        return [f"Equation index: last build failed — {cause}."]
    if str(status).startswith(_EQ_INDEX_UNVERIFIED_PREFIX):
        cause = str(status)[len(_EQ_INDEX_UNVERIFIED_PREFIX) :].strip()
        return [
            f"Equation index: none — verification against the PDF failed ({cause})."
        ]
    if str(status).startswith(_EQ_INDEX_PARTIAL_PREFIX):
        horizon = str(status)[len(_EQ_INDEX_PARTIAL_PREFIX) :].strip()
        return [
            f"Equation index: partial — {horizon}; equations after that line are "
            "not indexed. lit.extract_pdf_text reads their printed numbers from the PDF."
        ]
    return [f"Equation index: {status}."]


def _eq_index_marker(paper: Mapping[str, Any]) -> str:
    """Compact list-row form of the same fact; ready rows carry no marker."""
    status = paper.get("eq_index_status")
    if not status or status == _EQ_INDEX_READY:
        return ""
    if str(status).startswith(_EQ_INDEX_PARTIAL_PREFIX):
        return f" [partial equation index: {str(status)[len(_EQ_INDEX_PARTIAL_PREFIX):].strip()}]"
    return f" [no equation index: {status}]"


def _paper_line(paper: Mapping[str, Any]) -> str:
    year = paper.get("publication_year")
    year_text = f" ({year})" if year else ""
    tags = paper.get("tags") or []
    tag_text = f" tags={', '.join(tags)}" if tags else ""
    # Relevance is the researcher's own triage note — the field the reader
    # would otherwise pull one get_paper_metadata per candidate to see.
    relevance = f"\n  relevance: {paper['relevance']}" if paper.get("relevance") else ""
    return f"- {paper.get('paper_key')} [tier {paper.get('tier')}]{build_policy_marker(paper)}{_eq_index_marker(paper)}{year_text}: {paper.get('title')}{tag_text}{relevance}"


def format_lit_list_papers(result: Mapping[str, Any]) -> str:
    """``lit.list_papers`` — result of ``literature.list_papers``."""
    papers = result.get("papers") or []
    if not papers:
        return "No papers in the catalog match."
    shown = len(papers)
    total = result.get("count")
    if isinstance(total, int) and total > shown:
        # The sibling idiom: a capped list says so.
        lines = [f"Papers (showing {shown} of {total})"]
    else:
        lines = [f"Papers ({total if isinstance(total, int) else shown})"]
    lines.extend(_paper_line(paper) for paper in papers)
    return "\n".join(lines)


def _paper_detail(paper: Mapping[str, Any]) -> str:
    author_text = _author_text(paper.get("authors") or [])
    lines = [
        f"Paper {paper.get('paper_key')} [tier {paper.get('tier')}]{build_policy_marker(paper)}",
        f"Title: {paper.get('title')}",
    ]
    if author_text:
        lines.append(f"Authors: {author_text}")
    if paper.get("publication_year"):
        lines.append(f"Year: {paper['publication_year']}")
    if paper.get("relevance"):
        lines.append(f"Relevance: {paper['relevance']}")
    tags = paper.get("tags") or []
    if tags:
        lines.append(f"Tags: {', '.join(tags)}")
    # The handles a resolve_equation / citation call needs, so metadata alone
    # answers "can I cite this" without a hard-erroring probe call.
    identifiers = paper.get("identifiers") or {}
    if identifiers.get("arxiv_id"):
        lines.append(f"arXiv: {identifiers['arxiv_id']}")
    if identifiers.get("doi"):
        lines.append(f"DOI: {identifiers['doi']}")
    if paper.get("main_tex"):
        # The source tree sits under `source/`; the bare filename beside the
        # `Folder:` line below composed to a path that does not exist.
        folder = paper.get("folder")
        shown = (
            f"literature/{folder}/source/{paper['main_tex']}"
            if folder
            else paper["main_tex"]
        )
        lines.append(f"Main TeX: {shown}")
    lines.extend(_eq_index_lines(paper))
    if paper.get("folder"):
        lines.append(f"Folder: literature/{paper['folder']}/")
    return "\n".join(lines)


def format_lit_get_paper_metadata(result: Mapping[str, Any]) -> str:
    """``lit.get_paper_metadata`` — result of ``literature.get_paper``."""
    return _paper_detail(result)


def format_lit_update_paper(result: Mapping[str, Any]) -> str:
    """``lit.update_paper`` — result of ``literature.update_paper``."""
    rejected = _rejection(result, "lit.update_paper")
    if rejected is not None:
        return rejected
    paper = result
    return (
        f"Updated {paper.get('paper_key')} [tier {paper.get('tier')}]{build_policy_marker(paper)}"
        + (f", tags: {', '.join(paper['tags'])}" if paper.get("tags") else "")
        + "."
    )


def format_lit_register_papers(result: Mapping[str, Any]) -> str:
    """``lit.register_papers`` — result of ``literature.register_papers``."""
    rejected = _rejection(result, "lit.register_papers")
    if rejected is not None:
        return rejected
    registered = result.get("registered") or []
    errors = result.get("errors") or []
    fetch_failures = result.get("fetch_failures") or []
    lines = [
        f"Registered {len(registered)} paper(s)"
        + (f", {len(errors)} error(s)" if errors else "")
        + (f", {len(fetch_failures)} fetch failure(s)" if fetch_failures else "")
        + ":"
    ]
    for entry in registered:
        paper = entry.get("paper") or {}
        key = paper.get("paper_key")
        identifier = entry.get("identifier")
        # The submitted identifier -> resolved key mapping is the row's one
        # verifiable fact in a batch register; keep it when they differ.
        head = (
            f"{identifier} -> {key}"
            if key and identifier and str(key) != str(identifier)
            else str(key or identifier)
        )
        lines.append(f"- {head} [{entry.get('status')}]")
    for entry in errors:
        lines.append(f"- ERROR {entry.get('identifier')}: {entry.get('message') or entry.get('error')}")
    for entry in fetch_failures:
        # A tier-2 registration fetches source and PDF independently, so a row
        # here reports one artifact or both. One failing while the other landed
        # is a warning; both failing means nothing was downloaded.
        details = []
        if entry.get("source_error") is not None:
            details.append(f"source: {entry['source_error']}")
        if entry.get("pdf_error") is not None:
            details.append(f"pdf: {entry['pdf_error']}")
        detail = "; ".join(details)
        stage = f" ({entry['stage']})" if entry.get("stage") else ""
        if entry.get("source_error") is not None and entry.get("pdf_error") is not None:
            lines.append(f"- FETCH FAILED{stage} {entry.get('identifier')}: {detail}")
        else:
            lines.append(
                f"- {entry.get('identifier')}: fetch{stage} failed, "
                f"the other artifact downloaded — {detail}"
            )
    return "\n".join(lines)


def format_lit_fetch_paper(result: Mapping[str, Any]) -> str:
    """``lit.fetch_paper`` — result of ``literature.fetch_source``
    (``source_dir``), ``literature.fetch_pdf`` (``pdf_path``), or
    ``literature.fetch_both`` (either or both, plus ``warnings`` for an
    artifact that failed while the other landed). Every artifact present in the
    result is rendered."""
    rejected = _rejection(result, "lit.fetch_paper")
    if rejected is not None:
        return rejected
    paper = result.get("paper") or {}
    lines: list[str] = []
    if "source_dir" in result:
        lines.append(
            f"Fetched source for {paper.get('paper_key')} [tier {paper.get('tier')}]."
        )
        lines.append(f"Source dir: {result.get('source_dir')}")
        # Always stated: a silently omitted line reads as "nothing to report",
        # while the absence of a main TeX file is the fact that decides whether
        # equation resolution can work on this paper at all.
        if result.get("main_tex"):
            lines.append(f"Main TeX: {result['main_tex']}")
            lines.extend(_eq_index_lines(result))
        else:
            lines.append(
                "Main TeX: none — the source archive contains no .tex file that "
                "could be the paper's root. lit.extract_pdf_text reads the "
                "printed numbers from the PDF."
            )
    if "pdf_path" in result:
        size = result.get("pdf_bytes")
        size_text = f" ({size} bytes)" if size is not None else ""
        lines.append(
            f"Fetched PDF for {paper.get('paper_key')} [tier {paper.get('tier')}]: "
            f"{result.get('pdf_path')}{size_text}."
        )
    warnings = result.get("warnings") or []
    if warnings:
        lines.append("Warnings:")
        lines.extend(f"  - {warning}" for warning in warnings)
    return "\n".join(lines)


def format_lit_extract_pdf_text(result: Mapping[str, Any]) -> str:
    """``lit.extract_pdf_text`` — result of ``literature.extract_pdf_text``."""
    rejected = _rejection(result, "lit.extract_pdf_text")
    if rejected is not None:
        return rejected
    extracted = result.get("extracted_pages")
    total = result.get("page_count")
    # Extraction always reads from page 1, so "first N" IS the range.
    lines = [f"Extracted PDF text (first {extracted} of {total} pages)"]
    warnings = result.get("warnings") or []
    if warnings:
        lines.append("Warnings:")
        lines.extend(f"  - {warning}" for warning in warnings)
    text = result.get("text")
    if text:
        lines.append(text)
    return "\n".join(lines)


def _resolve_equation_line(record: Mapping[str, Any]) -> str:
    location = f"{record.get('file')}:{record.get('line')}"
    label = f" label={record['label']}" if record.get("label") else ""
    page = f" page={record['page']}" if record.get("page") else ""
    return f"Equation {record.get('number')} at {location}{label}{page}."


def format_lit_resolve_equation(result: Mapping[str, Any]) -> str:
    """``lit.resolve_equation`` — result of ``literature.resolve_equation``.

    A line range resolves to the set of numbered equations on those lines, so
    the result is a list: zero (no match), one, or several records.
    """
    rejected = _rejection(result, "lit.resolve_equation")
    if rejected is not None:
        return rejected
    warnings = [str(w) for w in (result.get("warnings") or [])]
    records = result.get("records") or []
    if not records:
        msg = result.get("message") or "No equation matched."
        body = f"Equation not resolved: {msg}"
    elif len(records) == 1:
        body = _resolve_equation_line(records[0])
    else:
        lines = [f"{len(records)} equations resolved:"]
        lines.extend(f"  - {_resolve_equation_line(record)}" for record in records)
        body = "\n".join(lines)
    index_line = _index_method_line(result)
    if index_line:
        body += "\n" + index_line
    if warnings:
        body += "\n" + "\n".join(f"Warning: {w}" for w in warnings)
    return body


# How the served map was built. A scan-built or plain-TeX-probe map was checked
# against the paper's own PDF before it was cached; a LaTeX-probe map was
# compiled and not PDF-checked, which the `verified` response field carries.
_INDEX_METHOD_LINES: dict[str, str] = {
    "source_scan": "Index: source scan, verified against the paper's PDF.",
    "plain_tex_probe": (
        "Index: plain-TeX compile probe, verified against the paper's PDF."
    ),
    "latex_probe": "Index: LaTeX compile probe.",
}


def _index_method_line(result: Mapping[str, Any]) -> str:
    return _INDEX_METHOD_LINES.get(str(result.get("index_method") or ""), "")


def format_lit_check_literature_consistency(result: Mapping[str, Any]) -> str:
    """``lit.check_literature_consistency`` — result of ``literature.check_literature_consistency``."""
    ok = result.get("ok")
    lines = ["Literature consistency: " + ("clean." if ok else "issues found.")]

    def _issue_detail(issue: Any) -> str:
        if not isinstance(issue, Mapping):
            return str(issue)
        # Latent-duplicate shape: the arxiv-only/indexed split IS the merge
        # direction, so an undifferentiated "shared by" list would discard
        # the one fact the reader acts on.
        if issue.get("arxiv_only_paper_id") or issue.get("indexed_paper_id"):
            head = (
                f"{issue.get('field')}={issue.get('value')}: "
                if issue.get("field") is not None
                else ""
            )
            return (
                f"{head}arxiv-only {issue.get('arxiv_only_paper_id')} "
                f"duplicates indexed {issue.get('indexed_paper_id')}"
            )
        if issue.get("field") is not None:
            # Duplicate shape: {field, value, paper_ids, folders} — name the
            # colliding folders, which is what the reader acts on.
            folders = ", ".join(str(folder) for folder in issue.get("folders") or [])
            return f"{issue.get('field')}={issue.get('value')} shared by: {folders}"
        # {paper_id, folder, issue} shape (schema / missing-file rows). The
        # paper id stands in when the defect is exactly a blank folder field.
        detail = str(issue.get("issue") or issue.get("value") or issue)
        subject = issue.get("folder") or issue.get("paper_id")
        return f"{subject}: {detail}" if subject else detail

    rendered_blocks = False

    def _issue_block(label: str, key: str) -> None:
        nonlocal rendered_blocks
        issues = result.get(key) or []
        if issues:
            rendered_blocks = True
            lines.append(f"{label} ({len(issues)}):")
            lines.extend(f"  - {_issue_detail(issue)}" for issue in issues)

    _issue_block("Direct duplicates", "direct_duplicates")
    _issue_block("Latent duplicates", "latent_duplicates")
    _issue_block("Missing files", "missing_files")
    _issue_block("Orphan folders", "orphan_folders")
    _issue_block("Schema issues", "schema_issues")
    # The backend summary restates the block headings; it renders only when
    # no block carried the content.
    if result.get("summary") and not rendered_blocks:
        lines.append(result["summary"])
    return "\n".join(lines)


def format_lit_check_citations(result: Mapping[str, Any]) -> str:
    """``lit.check_citations`` — result of ``literature.check_citations``."""
    ok = result.get("ok")
    lines = ["Citation check: " + ("clean." if ok else "issues found.")]

    def _ref(issue: Any) -> str:
        if not isinstance(issue, Mapping):
            return str(issue)
        node = issue.get("node")
        ref = issue.get("reference")
        return f"`{node}`: {ref}" if node else str(ref)

    rendered_blocks = False

    def _block(label: str, key: str) -> None:
        nonlocal rendered_blocks
        issues = result.get(key) or []
        if issues:
            rendered_blocks = True
            lines.append(f"{label} ({len(issues)}):")
            lines.extend(f"  - {_ref(issue)}" for issue in issues)

    _block("Citation drift (eqLabel far from cited line)", "drift")
    _block("eqLabel not found in source", "label_not_in_source")
    _block("Unresolved paper", "unresolved_paper")
    _block("Missing source file", "missing_source_file")
    _block("Line out of range", "line_out_of_range")
    _block("Malformed reference", "malformed")

    # Both blocks below stand outside the issue set: a line-only reference is not
    # a defect, and the scaffolding flag is a suspicion rather than a finding.
    # Neither sets `rendered_blocks`, so neither suppresses the summary, and both
    # render whether the check came back clean or dirty — the count vanishing
    # behind other blocks is what let a clean verdict read as content-checked.
    scaffolding = result.get("line_only_on_scaffolding") or []
    if scaffolding:
        lines.append("Line-only citation lands on LaTeX scaffolding (likely off-target)")
        lines.extend(f"  - {_ref(issue)}" for issue in scaffolding)
    line_only = result.get("unverified_no_eqlabel") or []
    if line_only:
        # The count, not the list: on a real graph this is hundreds of entries
        # the reader already holds in its own nodes, and what it needs from here
        # is that they were never content-checked.
        lines.append(
            f"Line-only — existence checked, content not checked ({len(line_only)})"
        )

    # The backend summary restates the block headings; it renders only when
    # no block carried the content.
    if result.get("summary") and not rendered_blocks:
        lines.append(result["summary"])
    return "\n".join(lines)
