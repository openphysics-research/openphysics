"""``format_lit_search_inspire`` / ``format_lit_search_arxiv`` hit rendering.

Pins that a search hit's arXiv id and abstract survive into the rendered
text — both were silently dropped by ``_hit_line`` despite being present on
the underlying ``SearchHit`` dict. Also pins that a multi-paragraph abstract
stays indented under its own bullet rather than merging into the next hit.
"""

from __future__ import annotations

from openphysics.formatting import format_lit_search_arxiv, format_lit_search_inspire


def _hit(**overrides: object) -> dict:
    hit = {
        "paper_key": "Witten:1998qj",
        "identifiers": {"inspire_texkey": "Witten:1998qj", "arxiv_id": "hep-th/9806087"},
        "title": "Anti-de Sitter Space and Holography",
        "authors": ["Witten, Edward"],
        "publication_year": 1998,
        "citation_count": 5000,
    }
    hit.update(overrides)
    return hit


def test_search_inspire_renders_arxiv_id_when_present():
    result = {"hits": [_hit()], "total_count": 1}
    text = format_lit_search_inspire(result)
    assert "arXiv:hep-th/9806087" in text


def test_search_inspire_omits_arxiv_id_when_absent():
    result = {"hits": [_hit(identifiers={"inspire_texkey": "Witten:1998qj"})], "total_count": 1}
    text = format_lit_search_inspire(result)
    assert "arXiv:" not in text


def test_search_inspire_renders_full_abstract_when_included():
    result = {
        "hits": [_hit(abstract="We conjecture a duality between string theory and CFT.")],
        "total_count": 1,
    }
    text = format_lit_search_inspire(result)
    assert "We conjecture a duality between string theory and CFT." in text


def test_search_arxiv_renders_arxiv_id_and_abstract():
    result = {
        "hits": [_hit(abstract="A holographic duality.")],
        "total_count": 1,
    }
    text = format_lit_search_arxiv(result)
    assert "arXiv:hep-th/9806087" in text
    assert "A holographic duality." in text


def test_hit_without_abstract_has_no_trailing_blank_line():
    result = {"hits": [_hit()], "total_count": 1}
    text = format_lit_search_inspire(result)
    assert "\n\n" not in text


def test_hit_without_abstract_key_renders_nothing_extra():
    """A hit dict with no ``abstract`` key at all (e.g. include_abstracts=false)."""
    assert "abstract" not in _hit()
    result = {"hits": [_hit()], "total_count": 1}
    text = format_lit_search_inspire(result)
    assert text == "INSPIRE results (1)\n- Witten:1998qj: Anti-de Sitter Space and Holography — Witten, Edward (1998) [5000 cites] arXiv:hep-th/9806087"


def test_multi_paragraph_abstract_stays_indented_and_does_not_merge_next_hit():
    hit1 = _hit(
        paper_key="A:2024x",
        abstract="Para one.\n\nPara two continues here.",
    )
    hit2 = _hit(paper_key="B:2024y", identifiers={})
    result = {"hits": [hit1, hit2], "total_count": 2}
    text = format_lit_search_inspire(result)
    lines = text.split("\n")
    # every abstract line (including the blank separator between paragraphs)
    # is indented or empty, never flush left where it could read as a new bullet
    abstract_lines = lines[2:5]
    assert abstract_lines == ["  Para one.", "", "  Para two continues here."]
    assert lines[5].startswith("- B:2024y:")


def test_build_policy_marker_renders_only_on_deviation():
    from openphysics.formatting import (
        format_lit_get_paper_metadata,
        format_lit_list_papers,
        format_lit_update_paper,
    )

    default_row = {"paper_key": "A:2024", "tier": 1, "title": "T", "build_policy": "buildable"}
    marked_row = {"paper_key": "B:2024", "tier": 2, "title": "U", "build_policy": "do_not_build"}

    listing = format_lit_list_papers({"papers": [default_row, marked_row], "count": 2})
    lines = listing.splitlines()
    assert "[do not build upon]" not in lines[1]
    assert lines[2].startswith("- B:2024 [tier 2] [do not build upon]")

    assert "[do not build upon]" not in format_lit_get_paper_metadata(default_row)
    assert "Paper B:2024 [tier 2] [do not build upon]" in format_lit_get_paper_metadata(marked_row)
    assert format_lit_update_paper(marked_row).startswith("Updated B:2024 [tier 2] [do not build upon]")


# --- Equation-index status ---------------------------------------------------
#
# Whether `lit.resolve_equation` can serve a paper is decided when its source is
# fetched and stored on the row. The renders carry it, so the reader learns it
# from the catalog rather than from a failed resolution.


def _fetched(**overrides) -> dict:
    result = {
        "paper": {"paper_key": "A:2024", "tier": 2},
        "source_dir": "literature/A_2024/source",
        "main_tex": "ms.tex",
        "eq_index_status": "ready",
    }
    result.update(overrides)
    return result


def test_fetch_paper_states_main_tex_none_and_its_consequence():
    """The line used to be omitted when there was no main TeX file, so the one
    fact that decides whether equations resolve was invisible.

    This branch states the absence itself rather than quoting
    ``eq_index_status``: the producer derives both from the same ``main_tex``
    (``fetch_source`` returns ``no_tex_source`` exactly when it found none), so
    the status adds no fact the branch does not already carry — pinned on the
    producer by ``test_source_without_any_tex_records_no_tex_source``.
    """
    from openphysics.formatting import format_lit_fetch_paper

    text = format_lit_fetch_paper(
        _fetched(main_tex=None, eq_index_status="no_tex_source")
    )

    assert "Main TeX: none" in text
    # The branch's own claim — why there is no main TeX, which the status-quoting
    # line never says.
    assert "the source archive contains no .tex file" in text
    assert "lit.extract_pdf_text" in text
    # And no status line, which would be a second, redundant rendering of it.
    assert "Equation index:" not in text


def test_fetch_paper_states_main_tex_when_present():
    from openphysics.formatting import format_lit_fetch_paper

    text = format_lit_fetch_paper(_fetched())

    assert "Main TeX: ms.tex" in text
    assert "Equation index: ready." in text


def test_fetch_paper_reports_a_failed_index_with_its_reason():
    from openphysics.formatting import format_lit_fetch_paper

    text = format_lit_fetch_paper(
        _fetched(eq_index_status="compile_failed: missing TeX file(s) jheppub.sty")
    )

    assert "Main TeX: ms.tex" in text
    # The status line states what happened, in prose: the raw column value is
    # the row's storage form, not the reader's.
    assert "last build failed — missing TeX file(s) jheppub.sty." in text


def test_fetch_paper_renders_both_artifacts_when_both_landed():
    """The default fetch returns source and PDF in one result; a render that
    dispatched on one key would silently drop the other artifact."""
    from openphysics.formatting import format_lit_fetch_paper

    text = format_lit_fetch_paper(
        _fetched(pdf_path="literature/A_2024/paper.pdf", pdf_bytes=2048)
    )

    assert "Fetched source for A:2024 [tier 2]." in text
    assert "Source dir: literature/A_2024/source" in text
    assert "Main TeX: ms.tex" in text
    assert "Fetched PDF for A:2024 [tier 2]: literature/A_2024/paper.pdf (2048 bytes)." in text


def test_fetch_paper_renders_the_artifact_that_landed_with_its_warning():
    """One artifact failing is a warning beside the one that succeeded, not a
    silent omission."""
    from openphysics.formatting import format_lit_fetch_paper

    text = format_lit_fetch_paper(
        {
            "paper": {"paper_key": "A:2024", "tier": 2},
            "pdf_path": "literature/A_2024/paper.pdf",
            "pdf_bytes": 2048,
            "warnings": ["source fetch failed: arXiv source download failed: HTTP 404"],
        }
    )

    assert "Fetched PDF for A:2024" in text
    assert "Fetched source" not in text
    assert "Warnings:" in text
    assert "  - source fetch failed: arXiv source download failed: HTTP 404" in text


def test_register_papers_renders_a_partial_fetch_failure_as_a_warning():
    """A tier-2 registration fetches both artifacts; one failing still leaves
    the other downloaded, so the row is not a FETCH FAILED."""
    from openphysics.formatting import format_lit_register_papers

    text = format_lit_register_papers(
        {
            "registered": [
                {"identifier": "A:2024", "paper": {"paper_key": "A:2024"}, "status": "downloaded_source"}
            ],
            "fetch_failures": [
                {
                    "identifier": "A:2024",
                    "paper_key": "A:2024",
                    "stage": "pdf",
                    "pdf_error": "arXiv PDF download failed: HTTP 404",
                }
            ],
        }
    )

    assert "FETCH FAILED" not in text
    assert (
        "- A:2024: fetch (pdf) failed, the other artifact downloaded — "
        "pdf: arXiv PDF download failed: HTTP 404"
    ) in text


def test_register_papers_renders_a_total_fetch_failure_with_both_causes():
    from openphysics.formatting import format_lit_register_papers

    text = format_lit_register_papers(
        {
            "registered": [
                {"identifier": "A:2024", "paper": {"paper_key": "A:2024"}, "status": "registered"}
            ],
            "fetch_failures": [
                {
                    "identifier": "A:2024",
                    "paper_key": "A:2024",
                    "stage": "source_and_pdf",
                    "source_error": "no arXiv ID",
                    "pdf_error": "no arXiv ID",
                }
            ],
        }
    )

    assert (
        "- FETCH FAILED (source_and_pdf) A:2024: source: no arXiv ID; pdf: no arXiv ID"
    ) in text


def test_get_paper_metadata_reports_the_equation_index_status():
    from openphysics.formatting import format_lit_get_paper_metadata

    ready = format_lit_get_paper_metadata(
        {"paper_key": "A:2024", "tier": 2, "title": "T", "eq_index_status": "ready"}
    )
    assert "Equation index: ready." in ready

    blocked = format_lit_get_paper_metadata(
        {
            "paper_key": "B:2024",
            "tier": 2,
            "title": "U",
            "eq_index_status": "no_tex_source",
        }
    )
    assert "Equation index: none — the downloaded source contains no .tex file." in blocked


def test_paper_with_no_recorded_status_renders_no_equation_index_line():
    """A tier-1 row has never been fetched, so there is no verdict to report."""
    from openphysics.formatting import format_lit_get_paper_metadata

    text = format_lit_get_paper_metadata({"paper_key": "A:2024", "tier": 1, "title": "T"})
    assert "Equation index" not in text


def test_list_papers_marks_only_the_rows_with_no_usable_index():
    from openphysics.formatting import format_lit_list_papers

    rows = [
        {"paper_key": "A:2024", "tier": 2, "title": "T", "eq_index_status": "ready"},
        {"paper_key": "B:2024", "tier": 2, "title": "U", "eq_index_status": "no_tex_source"},
        {"paper_key": "C:2024", "tier": 1, "title": "V"},
    ]
    lines = format_lit_list_papers({"papers": rows, "count": 3}).splitlines()

    assert "no equation index" not in lines[1]
    assert lines[2].startswith("- B:2024 [tier 2] [no equation index: no_tex_source]")
    assert "no equation index" not in lines[3]


# --- lit.check_citations -----------------------------------------------------
#
# The line-only buckets stand outside `ok`, and the papercut was that their
# count vanished behind any issue block — a clean verdict then read as evidence
# that line-only prose citations resolve to supporting text.


def _citation_report(**overrides: object) -> dict:
    report = {
        "ok": True,
        "drift": [],
        "label_not_in_source": [],
        "unresolved_paper": [],
        "missing_source_file": [],
        "line_out_of_range": [],
        "malformed": [],
        "unverified_no_eqlabel": [],
        "line_only_on_scaffolding": [],
        "checked": 0,
        "summary": "Checked 0 reference(s): 0 issue(s).",
    }
    report.update(overrides)
    return report


def test_check_citations_states_the_line_only_count_on_a_clean_report():
    from openphysics.formatting import format_lit_check_citations

    text = format_lit_check_citations(
        _citation_report(
            unverified_no_eqlabel=[{"node": "N", "reference": f"P:main.tex:{n}"}
                                   for n in range(3)],
        )
    )
    assert "Citation check: clean." in text
    assert "Line-only — existence checked, content not checked (3)" in text
    # The backend summary still renders on a clean report.
    assert "Checked 0 reference(s)" in text


def test_check_citations_keeps_the_line_only_count_beside_issue_blocks():
    from openphysics.formatting import format_lit_check_citations

    text = format_lit_check_citations(
        _citation_report(
            ok=False,
            malformed=[{"node": "N", "reference": "see the textbooks"}],
            unverified_no_eqlabel=[{"node": "N", "reference": "P:main.tex:9"}],
        )
    )
    assert "Citation check: issues found." in text
    assert "Malformed reference (1):" in text
    assert "Line-only — existence checked, content not checked (1)" in text


def test_check_citations_renders_the_scaffolding_warning_as_its_own_block():
    from openphysics.formatting import format_lit_check_citations

    text = format_lit_check_citations(
        _citation_report(
            unverified_no_eqlabel=[{"node": "N", "reference": "P:main.tex:412"}],
            line_only_on_scaffolding=[{"node": "N", "reference": "P:main.tex:412"}],
        )
    )
    assert "Line-only citation lands on LaTeX scaffolding (likely off-target)" in text
    assert "  - `N`: P:main.tex:412" in text
    # A warning, not a finding: the verdict and the summary are untouched.
    assert text.startswith("Citation check: clean.")
    assert "Checked 0 reference(s)" in text


def test_check_citations_renders_no_line_only_blocks_when_there_are_none():
    from openphysics.formatting import format_lit_check_citations

    text = format_lit_check_citations(_citation_report())
    assert "Line-only" not in text


def test_get_paper_metadata_names_the_main_tex_by_a_path_that_exists():
    """`main_tex` is stored relative to the paper's `source/` directory; the
    render names the root-relative path, so `Main TeX` and `Folder` no longer
    compose to `literature/<folder>/main.tex`, which does not exist."""
    from openphysics.formatting import format_lit_get_paper_metadata

    text = format_lit_get_paper_metadata(
        {
            "paper_key": "Campiglia:2019wxe",
            "tier": 2,
            "title": "T",
            "folder": "Campiglia_2019wxe",
            "main_tex": "main.tex",
        }
    )

    assert "Main TeX: literature/Campiglia_2019wxe/source/main.tex" in text
    assert "Main TeX: main.tex" not in text


def test_get_paper_metadata_without_a_folder_names_the_bare_main_tex():
    from openphysics.formatting import format_lit_get_paper_metadata

    text = format_lit_get_paper_metadata(
        {"paper_key": "A:2024", "tier": 2, "title": "T", "main_tex": "ms.tex"}
    )

    assert "Main TeX: ms.tex" in text


def test_get_paper_metadata_renders_a_partial_index_with_its_horizon():
    """A compile probe that stopped early records `partial:<horizon>`; the
    detail render says where the index ends and the list row marks it."""
    from openphysics.formatting import format_lit_get_paper_metadata, format_lit_list_papers

    row = {
        "paper_key": "A:2024",
        "tier": 2,
        "title": "T",
        "folder": "A_2024",
        "main_tex": "main.tex",
        "eq_index_status": "partial:the compile stopped at input line 985 (TeX stopped after 100 errors)",
    }

    detail = format_lit_get_paper_metadata(row)
    assert (
        "Equation index: partial — the compile stopped at input line 985 "
        "(TeX stopped after 100 errors); equations after that line are not indexed."
    ) in detail
    assert "lit.extract_pdf_text" in detail

    listing = format_lit_list_papers({"papers": [row], "count": 1})
    assert "[partial equation index: the compile stopped at input line 985" in listing
    assert "[no equation index" not in listing
