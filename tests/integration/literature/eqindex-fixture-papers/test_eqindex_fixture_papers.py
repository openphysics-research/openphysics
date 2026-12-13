r"""Equation indexing end to end, one staged project per fixture paper.

Each fixture is staged as a real tier-2 paper — a `literature/<folder>/` with
`source/` and `paper.pdf` — and resolved through the real
`LiteratureCapability.resolve_equation`, not a mock of it. The numbers and lines
asserted here were read off the fixtures' own PDFs and, for the LaTeX ones,
cross-checked against LaTeX's aux file, so a regression in the scanner or the
extractor fails against ground truth rather than against itself.

The LaTeX capability is disabled for every scan-tier test. That is the point: a
paper the scan verifies indexes with no engine at all, whatever its format. The
probe-tier tests enable it, because both compile fallbacks — the LaTeX engine
and pdftex for plain TeX — are TeX execution behind that one toggle, and the
fixture the scan *cannot* read is served or refused according to it. The routing
is pinned from both sides that way.
"""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from openphysics.capabilities.literature import Identifiers, Paper
from openphysics.capabilities.literature.latex import LatexError
from openphysics.errors import ValidationError
from openphysics.mcp.lit_tools import lit_resolve_equation
from openphysics.service import BackendService


FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "papers"
_PAPER_KEY = "Fixture:2026aaa"
_FOLDER = "Fixture_2026aaa"


class _FakeInspire:
    async def __aenter__(self) -> "_FakeInspire":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def resolve(self, identifier: str) -> Paper:
        ids = Identifiers(inspire_texkey=_PAPER_KEY, arxiv_id="2601.00002")
        return Paper(
            identifiers=ids,
            folder=ids.folder_base(),
            title="A fixture paper",
            authors=["Alice"],
            abstract="",
            publication_year=2026,
            bibtex="",
            tier=1,
        )

    async def fetch_bibtex(self, identifiers: Identifiers) -> str:
        return ""


class _FixtureArxiv:
    """Serves one committed fixture as if it were an arXiv download."""

    def __init__(self, fixture: str) -> None:
        self._fixture = FIXTURES / fixture

    async def __aenter__(self) -> "_FixtureArxiv":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def download_source(self, arxiv_id: str, dest: Path) -> Path:
        source = dest / "source"
        if source.exists():
            return source
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copytree(self._fixture / "source", source)
        return source

    async def download_pdf(self, arxiv_id: str, dest: Path) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        out = dest / "paper.pdf"
        shutil.copy(self._fixture / "paper.pdf", out)
        return out


def _service(project_root: Path, *, latex_enabled: bool = False) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.patch_config_setting(
        path="capabilities",
        value={
            "literature": {"enabled": True},
            "latex": {"enabled": latex_enabled},
            "mathematica": {"enabled": False},
        },
    )
    return service


def _staged(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    fixture: str,
    *,
    latex_enabled: bool = False,
) -> BackendService:
    """A tier-2 paper carrying ``fixture``'s source and PDF, fully fetched."""
    service = _service(project_root, latex_enabled=latex_enabled)
    literature = service._literature()
    monkeypatch.setattr(literature, "_inspire_client", lambda: _FakeInspire())
    monkeypatch.setattr(literature, "_arxiv_client", lambda: _FixtureArxiv(fixture))
    service.fetch_both(_PAPER_KEY)
    return service


def _resolve(service: BackendService, **kwargs) -> dict:
    return asyncio.run(service._literature().resolve_equation(_PAPER_KEY, **kwargs))


# --- plain TeX: the literal primitives ------------------------------------------


def test_plain_literal_resolves_by_line_with_hand_verified_numbers(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _staged(project_root, monkeypatch, "plain-literal")

    result = _resolve(service, file_line="main.tex:8")

    assert [r["number"] for r in result["records"]] == ["1.1"]
    assert result["records"][0]["file"] == "main.tex"
    assert result["records"][0]["line"] == 8
    # No aux file exists off a scan-built map, so there is no page to report.
    assert result["records"][0]["page"] is None
    assert result["index_method"] == "source_scan"
    assert result["verified"] is True


def test_a_line_range_returns_every_equation_on_it(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _staged(project_root, monkeypatch, "plain-literal")

    result = _resolve(service, file_line="main.tex:1-30")

    assert [r["number"] for r in result["records"]] == ["1.1", "1.2", "2.1", "2.2"]


def test_plain_leqno_resolves(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`\\leqno` tags sit at the left margin, where the right-margin rule cannot
    see them; the standalone-box rule finds them and the sequence verifies."""
    service = _staged(project_root, monkeypatch, "plain-leqno")

    result = _resolve(service, file_line="main.tex:1-30")

    assert [r["number"] for r in result["records"]] == ["1", "2", "3", "4"]


# --- harvmac: labels, multi-file attribution, the full vocabulary -----------------


def test_harvmac_resolves_by_label_across_the_input_tree(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`\\eqn\\NAME` names make `resolve_equation(label=…)` work on a harvmac
    paper, which had no label surface at all before the scanner."""
    service = _staged(project_root, monkeypatch, "harvmac-basic")

    assert [r["number"] for r in _resolve(service, label="firsteq")["records"]] == ["1.1"]
    assert [r["number"] for r in _resolve(service, label="thirdeq")["records"]] == ["2.1"]
    assert [r["number"] for r in _resolve(service, label="appendixeq")["records"]] == ["A.1"]


def test_harvmac_attributes_sites_to_the_file_they_are_written_in(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _staged(project_root, monkeypatch, "harvmac-basic")

    record = _resolve(service, label="thirdeq")["records"][0]

    assert record["file"] == "parts/second.tex"
    assert record["line"] == 5


def test_harvmac_eqnn_is_reported_at_its_allocation_line(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r"""`\eqnn\lateplaced` fixes its number on line 14 and the display that
    finally prints it sits five lines below, at 19. The site is reported at the
    allocation: that is where the number was decided, and where a reader
    following the source has to go to find out which equation `\lateplaced`
    names."""
    service = _staged(project_root, monkeypatch, "harvmac-basic")

    assert [
        r["number"] for r in _resolve(service, file_line="main.tex:14")["records"]
    ] == ["1.3"]
    assert _resolve(service, file_line="main.tex:19")["records"] == []
    assert _resolve(service, label="lateplaced")["records"][0]["line"] == 14


def test_harvmac_lettered_sub_equations_share_one_line(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An `\\eqna` allocates once and places several lettered tags in one
    display, so every letter resolves to that display's line."""
    service = _staged(project_root, monkeypatch, "harvmac-basic")

    result = _resolve(service, file_line="parts/second.tex:8")

    assert [r["number"] for r in result["records"]] == ["2.2a", "2.2b"]


def test_harvmac_full_sequence_is_the_printed_one(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _staged(project_root, monkeypatch, "harvmac-basic")

    numbers = [
        r["number"]
        for span in ("main.tex:1-40", "parts/second.tex:1-40")
        for r in _resolve(service, file_line=span)["records"]
    ]

    assert sorted(numbers) == sorted(
        ["1.1", "1.2", "1.3", "2.1", "2.2a", "2.2b", "2.3", "A.1", "A.2"]
    )


# --- LaTeX: both sides of the routing ---------------------------------------------


def test_a_latex_paper_the_scan_reads_indexes_without_any_engine(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The C70-class rescue: a LaTeX paper whose scan verifies needs no compile,
    so a host missing the paper's TeX packages indexes it anyway."""
    service = _staged(project_root, monkeypatch, "latex-scan-verified")

    result = _resolve(service, label="eq:energy")

    assert [r["number"] for r in result["records"]] == ["1"]
    assert result["index_method"] == "source_scan"


def test_a_label_between_two_align_rows_binds_to_the_following_row(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ground truth is LaTeX's own aux file for this fixture:
    `\\newlabel{eq:between}{{4}…}`. Labels are the one record field the PDF gate
    cannot check, so this binding is pinned end to end."""
    service = _staged(project_root, monkeypatch, "latex-scan-verified")

    assert [r["number"] for r in _resolve(service, label="eq:between")["records"]] == ["4"]
    assert [r["number"] for r in _resolve(service, label="eq:onrow")["records"]] == ["5"]


def test_each_align_row_is_addressable_by_the_line_it_is_written_on(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r"""The `align` block of `latex-scan-verified` runs

    ::

        31  \begin{align}
        32    a &= b \\
        33    \label{eq:between}
        34    c &= d \\
        35    e &= f \nonumber \\
        36    g &= h \label{eq:onrow}

    so each numbered row answers to its own source line, and to no other row's.
    A row's binding span opens at the previous line's `\\`, so an off-by-one
    here would answer `main.tex:32` with the equation written on line 34.
    """
    service = _staged(project_root, monkeypatch, "latex-scan-verified")

    assert [r["number"] for r in _resolve(service, file_line="main.tex:32")["records"]] == ["3"]
    assert [
        (r["number"], r["label"])
        for r in _resolve(service, file_line="main.tex:34")["records"]
    ] == [("4", "eq:between")]
    assert [
        (r["number"], r["label"])
        for r in _resolve(service, file_line="main.tex:36")["records"]
    ] == [("5", "eq:onrow")]
    # Line 33 carries only the label; the equation it names is on line 34.
    assert _resolve(service, file_line="main.tex:33")["records"] == []


def test_a_hand_written_tag_prints_verbatim_without_advancing_the_counter(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _staged(project_root, monkeypatch, "latex-scan-verified")

    result = _resolve(service, file_line="main.tex:1-60")

    assert [r["number"] for r in result["records"]] == [
        "1", "1b", "2", "3", "4", "5", "6",
    ]


def test_a_paper_whose_displays_are_written_as_macros_indexes_end_to_end(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r"""`latex-alias-verified` opens and closes every display through its own
    `\be`/`\ee`/`\bea` macros — the commonest idiom in the corpus, and one that
    a scanner reading only literal `\begin` sees as a paper with no equations
    at all.

    Ground truth is the fixture's own compile: it prints `(1) (2) (3) (3b) (4)`
    and its aux file binds `eq:energy` to 1, `eq:first` to 2 and `eq:momentum`
    to 4. The starred alias numbers nothing, but the starred display carrying a
    `\tag` still prints it.
    """
    service = _staged(project_root, monkeypatch, "latex-alias-verified")

    result = _resolve(service, file_line="main.tex:1-60")

    assert [r["number"] for r in result["records"]] == ["1", "2", "3", "3b", "4"]
    assert result["index_method"] == "source_scan"
    assert [r["number"] for r in _resolve(service, label="eq:energy")["records"]] == ["1"]
    assert [r["number"] for r in _resolve(service, label="eq:first")["records"]] == ["2"]
    assert [r["number"] for r in _resolve(service, label="eq:momentum")["records"]] == [
        "4"
    ]


def test_a_custom_wrapper_falls_through_to_the_compile_probe(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fixture that keeps the probe path pinned. The scan cannot see the
    wrapper's displays, the gate refuses, the paper is LaTeX-classified — so the
    resolver asks for an engine, and with the capability disabled that refusal
    is what surfaces."""
    service = _staged(project_root, monkeypatch, "latex-scan-refused")

    with pytest.raises(ValidationError, match="LaTeX capability"):
        _resolve(service, label="eq:energy")


# --- the terminal refusals ----------------------------------------------------------


def test_a_two_column_page_that_folds_to_y_order_refuses_when_it_interleaves(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This page's columns hold too few lines to separate, so it is read in
    descending y — and its columns' equations interleave vertically, so that
    fold recovers (1),(3),(2),(4). The filter keeps the increasing run
    (1),(2),(4), which is not what the paper prints, and the gate refuses.
    Plain TeX has no probe tier, so the refusal is terminal and no map is
    written."""
    service = _staged(project_root, monkeypatch, "harvmac-unsupported-twocol")

    with pytest.raises(LatexError) as excinfo:
        _resolve(service, file_line="main.tex:1-40")

    assert "could not be verified" in str(excinfo.value)
    assert "lit.extract_pdf_text" in str(excinfo.value)
    assert not (project_root / "literature" / _FOLDER / ".eqmap.json").exists()
    assert (
        service.get_paper(_PAPER_KEY)["eq_index_status"]
        == "index_unverified:sequence_mismatch"
    )


def test_a_two_column_page_whose_bands_separate_is_read_column_wise(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other side of the band threshold. This page's columns each hold well
    over `_MIN_BAND_LINES` lines and stand far enough apart to merge into two
    intervals, so the real separation path runs and the page is read column by
    column — which is this paper's printing order. Its equations interleave
    vertically, so a y-fold would have recovered (1),(3),(2),(4) and refused;
    band separation is what lets it verify."""
    service = _staged(project_root, monkeypatch, "twocol-banded")

    result = _resolve(service, file_line="main.tex:1-60")

    assert [r["number"] for r in result["records"]] == ["1", "2", "3", "4"]
    assert result["verified"] is True
    assert result["index_method"] == "source_scan"


def test_a_folded_two_column_page_verifies_when_its_columns_do_not_interleave(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Below the band threshold the page folds to y-ordering, and that fold is
    only wrong where the columns' equations interleave. Here both of the left
    column's displays sit above both of the right column's, so descending y and
    column order coincide, the sequences match, and the gate verifies.

    The cached map is right rather than lucky: in a hand-boxed two-column page
    the displays' source order is their column order, so wherever the fold
    agrees with column order the sites pair with the numbers they printed."""
    service = _staged(project_root, monkeypatch, "twocol-folded-verifies")

    result = _resolve(service, file_line="main.tex:1-60")

    assert [(r["number"], r["line"]) for r in result["records"]] == [
        ("1", 22), ("2", 24), ("3", 31), ("4", 33),
    ]
    assert result["verified"] is True


def test_a_gate_refusal_reaches_the_agent_as_a_structured_envelope(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refusal is a domain answer, not a crash. Routed through the MCP tool it
    renders as the write surface's error envelope — the refusal text the gate
    wrote, carrying its remedy — rather than escaping as an unhandled
    exception."""
    service = _staged(project_root, monkeypatch, "harvmac-unsupported-twocol")

    rendered = asyncio.run(
        lit_resolve_equation(service, paper_key=_PAPER_KEY, file_line="main.tex:1-40")
    )

    assert "could not be verified" in rendered
    assert "lit.extract_pdf_text" in rendered


# --- the cache path ------------------------------------------------------------------


def test_the_fetch_prewarms_the_cache_so_the_first_resolve_is_a_hit(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The build is paid inside the fetch, against an already-seconds network
    operation, so `resolve_equation` stays a cache read."""
    service = _staged(project_root, monkeypatch, "plain-literal")

    assert (project_root / "literature" / _FOLDER / ".eqmap.json").is_file()
    assert service.get_paper(_PAPER_KEY)["eq_index_status"] == "ready"

    first = _resolve(service, file_line="main.tex:8")
    second = _resolve(service, file_line="main.tex:8")

    assert first["cache_hit"] is True
    assert second["cache_hit"] is True
    # The provenance the build recorded survives the cache, so the render does
    # not degrade the moment the cache warms.
    assert (first["index_method"], first["verified"]) == ("source_scan", True)
    assert second["records"] == first["records"]


def test_replacing_the_pdf_invalidates_a_scan_built_map(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scan map is a claim about the PDF it was verified against, so a
    different PDF is a different claim."""
    service = _staged(project_root, monkeypatch, "plain-literal")
    _resolve(service, file_line="main.tex:8")

    pdf = project_root / "literature" / _FOLDER / "paper.pdf"
    shutil.copy(FIXTURES / "plain-leqno" / "paper.pdf", pdf)

    with pytest.raises(LatexError, match="could not be verified"):
        _resolve(service, file_line="main.tex:8")


# --- plain TeX: the compile-probe tier ------------------------------------------


def test_a_plain_tex_paper_the_scan_cannot_read_is_served_by_the_probe(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r"""The whole plain-TeX fallback, end to end. This fixture numbers through a
    `\display` wrapper of its own: nothing in the source text spells a printed
    tag, so the scan predicts nothing and the gate refuses it. The probe then
    compiles the paper and reads the numbers off TeX itself — and those face the
    same gate before anything is cached."""
    if shutil.which("pdftex") is None:
        pytest.skip("no local pdftex")
    service = _staged(
        project_root, monkeypatch, "plain-probe-verified", latex_enabled=True
    )

    result = _resolve(service, file_line="main.tex:29")

    assert [r["number"] for r in result["records"]] == ["A.1"]
    assert result["index_method"] == "plain_tex_probe"
    assert result["verified"] is True


def test_the_probes_whole_sequence_is_the_printed_one(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Including the part-counter reset, which is the paper's own scheme and
    nothing the indexer was taught."""
    if shutil.which("pdftex") is None:
        pytest.skip("no local pdftex")
    service = _staged(
        project_root, monkeypatch, "plain-probe-verified", latex_enabled=True
    )

    result = _resolve(service, file_line="main.tex:1-60")

    assert [r["number"] for r in result["records"]] == [
        "A.1",
        "A.2",
        "A.3",
        "B.1",
        "B.2",
    ]


def test_a_probe_built_map_caches_as_v5_naming_its_adapter(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cache records which indexer produced a map and what it verified
    against, so a later cache hit reports the same provenance the build did."""
    if shutil.which("pdftex") is None:
        pytest.skip("no local pdftex")
    import json

    from openphysics.capabilities.literature.plain_tex_probe import PROBE_VERSION

    service = _staged(
        project_root, monkeypatch, "plain-probe-verified", latex_enabled=True
    )
    _resolve(service, file_line="main.tex:29")

    cache = json.loads(
        (project_root / "literature" / _FOLDER / ".eqmap.json").read_text()
    )
    assert cache["version"] == 5
    meta = cache["metadata"]
    assert meta["adapter"] == "plain_tex_probe"
    assert meta["verified"] is True
    assert meta["verified_against"] == "pdf_sequence"
    assert meta["probe_version"] == PROBE_VERSION
    assert meta["pdf_tag_count"] == 5


def test_a_cache_hit_reports_the_probe_that_built_it(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if shutil.which("pdftex") is None:
        pytest.skip("no local pdftex")
    service = _staged(
        project_root, monkeypatch, "plain-probe-verified", latex_enabled=True
    )
    first = _resolve(service, file_line="main.tex:29")
    second = _resolve(service, file_line="main.tex:29")

    assert (second["index_method"], second["verified"]) == ("plain_tex_probe", True)
    assert second["records"] == first["records"]


def test_a_disabled_latex_capability_withholds_the_probe(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The capability toggle is the user's one knob over every TeX child the
    backend spawns, the plain-TeX probe included. Disabled, the probe is skipped
    exactly as on a host with no pdftex, and the scan's refusal stands terminal —
    a fixture that indexes cleanly with the capability enabled."""
    if shutil.which("pdftex") is None:
        pytest.skip("no local pdftex")
    service = _staged(project_root, monkeypatch, "plain-probe-verified")

    with pytest.raises(LatexError, match="unsupported|not recognize") as excinfo:
        _resolve(service, file_line="main.tex:29")
    # Skipped, not run-and-failed: no second failure is reported.
    assert "compile-probe attempt" not in str(excinfo.value)


def test_a_disabled_latex_capability_never_serves_a_probe_built_map(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same paper, asked for through every entry point a caller has: nothing
    reachable with the capability off carries `plain_tex_probe` provenance."""
    if shutil.which("pdftex") is None:
        pytest.skip("no local pdftex")
    service = _staged(project_root, monkeypatch, "plain-probe-verified")

    for coordinate in ("main.tex:29", "main.tex:32", "main.tex:1-60"):
        with pytest.raises(LatexError):
            _resolve(service, file_line=coordinate)

    # And the row records the refusal rather than a probe-built index.
    paper = asyncio.run(service._literature().catalog.find(_PAPER_KEY))
    assert paper is not None
    assert "plain_tex_probe" not in str(paper.eq_index_status or "")


def test_without_a_plain_tex_engine_the_scan_refusal_stands(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A host with no pdftex keeps the honest verdict: the scan could not read
    this paper's numbering. Naming a missing engine instead would describe the
    host where the caller asked about the paper."""
    from openphysics.capabilities.literature.capability import LiteratureCapability

    # Patched before staging: the fetch prewarms the index, so an engine
    # withdrawn afterwards would only be tested against a cache hit.
    monkeypatch.setattr(
        LiteratureCapability, "_plain_tex_engine", lambda self: None
    )
    service = _staged(
        project_root, monkeypatch, "plain-probe-verified", latex_enabled=True
    )

    with pytest.raises(LatexError, match="unsupported|not recognize") as excinfo:
        _resolve(service, file_line="main.tex:29")
    # The probe never ran, so there is no second failure to report.
    assert "compile-probe attempt" not in str(excinfo.value)


def test_a_probe_that_ran_and_missed_names_its_own_failure_too(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two tiers spent, two failures reported. Shown only the scan's verdict, a
    reader cannot tell a probe that was skipped from one that compiled the paper
    and still disagreed with the PDF — so the probe's own cause is appended."""
    import openphysics.capabilities.literature.plain_tex_probe as probe_module
    from openphysics.capabilities.literature.plain_tex import EqSite

    # A sequence the probe "read" that the PDF does not print: the gate refuses
    # it, which is the probe failing on its own terms rather than not running.
    monkeypatch.setattr(
        probe_module,
        "probe_equation_sites",
        lambda source_dir, main_tex, engine: [
            EqSite(number="99.9", file="main", line=29, label=None)
        ],
    )
    service = _staged(
        project_root, monkeypatch, "plain-probe-verified", latex_enabled=True
    )

    with pytest.raises(LatexError) as excinfo:
        _resolve(service, file_line="main.tex:29")

    message = str(excinfo.value)
    assert "A compile-probe attempt also failed to verify:" in message
    head, _, tail = message.partition(
        "A compile-probe attempt also failed to verify:"
    )
    # The scan's own verdict still leads; the probe's is a second diagnosis, and
    # both sit ahead of the closing advice rather than after it.
    assert "Equation indexing for" in head
    assert tail.rstrip().endswith(
        "lit.extract_pdf_text reads the printed equation numbers from the PDF instead."
    )
    clause = tail.split(". lit.extract_pdf_text", 1)[0]
    # The probe's own gate verdict, bounded to one sentence and stripped of the
    # framing preamble the outer message already carries.
    assert "different sequence" in clause
    assert "Equation indexing for" not in clause
    # The shared gate words its verdict for the scan tier; quoted here it is
    # re-attributed to the probe that actually predicted the sequence.
    assert "the source scan predicted" not in clause
    assert "it predicted 1 numbered equations" in clause
    # The recorded-status parenthetical now lands at the end of the body, which
    # is this clause, so the budget covers the gate substance plus that arm.
    assert len(clause) <= 240


def test_a_probe_that_cannot_compile_names_that_as_its_failure(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other way a run probe fails: the compile itself does not complete."""
    import openphysics.capabilities.literature.plain_tex_probe as probe_module

    def _boom(source_dir, main_tex, engine):
        raise probe_module.ProbeFailed("pdftex stopped on an interactive prompt")

    monkeypatch.setattr(probe_module, "probe_equation_sites", _boom)
    service = _staged(
        project_root, monkeypatch, "plain-probe-verified", latex_enabled=True
    )

    with pytest.raises(LatexError) as excinfo:
        _resolve(service, file_line="main.tex:29")

    # The paper carries a recorded status, so the parenthetical quoting it takes
    # the body's closing position — which on this message is the probe cause's
    # own full stop. The clause itself is unchanged.
    assert (
        "A compile-probe attempt also failed to verify: pdftex stopped on an "
        "interactive prompt (equation indexing for this paper was last recorded "
        "as 'plain_tex_index_unsupported')." in str(excinfo.value)
    )


def test_a_probe_built_map_says_what_it_cannot_tell_you(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Plain TeX reports no source filename and numbers a multi-row display at
    its closing line. Both are stated rather than left for the caller to
    discover from records that look exact."""
    if shutil.which("pdftex") is None:
        pytest.skip("no local pdftex")
    service = _staged(
        project_root, monkeypatch, "plain-probe-verified", latex_enabled=True
    )

    result = _resolve(service, file_line="main.tex:29")

    warnings = " ".join(result.get("warnings", []))
    assert "plain TeX" in warnings
    assert "closing line" in warnings


def test_a_missing_pdf_refuses_without_spending_a_compile(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gate has nothing to check a probe's answer against, so running the
    engine could not settle anything. The scan's refusal already names the PDF
    and the one call that fetches it."""
    service = _staged(
        project_root, monkeypatch, "plain-probe-verified", latex_enabled=True
    )
    (project_root / "literature" / _FOLDER / "paper.pdf").unlink()
    (project_root / "literature" / _FOLDER / ".eqmap.json").unlink()

    spent: list[str] = []
    monkeypatch.setattr(
        service._literature(),
        "_plain_tex_engine",
        lambda: (spent.append("resolved"), "/usr/bin/pdftex")[1],
    )

    with pytest.raises(LatexError, match="requires the paper's PDF"):
        _resolve(service, file_line="main.tex:29")
    assert not spent, "no engine should have been resolved, let alone run"
