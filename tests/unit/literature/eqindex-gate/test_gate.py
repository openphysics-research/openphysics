r"""The verification gate: what caches, what refuses, and why nothing else can.

Two independent derivations of one paper's printed equation numbers — a static
source scan and a layout read of the paper's own PDF — sharing no code and no
inputs beyond the paper itself. The gate caches a map only when the two agree in
full.

Why full-sequence equality is the right test, rather than a per-record check:
the predicted sequence is refused outright if it repeats a tag, and the PDF side
cannot repeat one (it is a strictly increasing subsequence by construction), so
both sides are duplicate-free. The scanner's emission is monotone by
construction — the state machine only ever advances its counters and literal
tags are emitted in source order — so positional equality between the two
sequences means site-for-site equality, not merely the same multiset. That is
what makes the site-to-number pairing sound.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.capabilities.literature.plain_tex import (
    CAUSE_DUPLICATE_TAGS,
    CAUSE_PDF_MISSING,
    CAUSE_SEQUENCE_MISMATCH,
    STATUS_UNSUPPORTED,
    STATUS_UNVERIFIED_PREFIX,
    EqSite,
    scan_equation_sites,
    verify_and_build,
)


FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "papers"
KEY = "Smith:2026abc"


def _sites(*numbers: str) -> list[EqSite]:
    return [
        EqSite(number=number, file="main.tex", line=index + 1, label=None)
        for index, number in enumerate(numbers)
    ]


def _fixture(name: str):
    folder = FIXTURES / name
    return list(scan_equation_sites(folder / "source", "main.tex")), folder / "paper.pdf"


# --- the four policy outcomes ---------------------------------------------------


def test_matching_sequences_verify_and_become_the_map() -> None:
    sites, pdf = _fixture("plain-literal")
    result = verify_and_build(sites, pdf, paper_key=KEY)
    assert result.verified is True
    assert [site.number for site in result.sites] == ["1.1", "1.2", "2.1", "2.2"]
    assert result.pdf_tag_count == 4


def test_an_empty_scan_against_an_empty_pdf_caches_as_verified_empty(
    monkeypatch,
) -> None:
    """A paper with genuinely no numbered equations gets an honest empty map.

    The threshold is exactly zero, not a small tolerance: the corpus negative
    control (Kontsevich, q-alg/9709040 — a paper with no numbered equations at
    all) yields zero surviving tags under this extractor, so any surviving tag
    is a printed number the scan failed to see.
    """
    monkeypatch.setattr(
        "openphysics.capabilities.literature.pdf_tags.extract_printed_tags",
        lambda path: [],
    )
    result = verify_and_build([], FIXTURES / "plain-literal" / "paper.pdf", paper_key=KEY)
    assert result.verified is True
    assert result.sites == ()
    assert result.pdf_tag_count == 0


def test_one_surviving_tag_is_enough_to_refuse_an_empty_scan(monkeypatch) -> None:
    """The tightened threshold, from the other side: the scan claiming nothing
    while the PDF prints even one number is a scheme the scanner did not read."""
    monkeypatch.setattr(
        "openphysics.capabilities.literature.pdf_tags.extract_printed_tags",
        lambda path: ["1"],
    )
    result = verify_and_build([], FIXTURES / "plain-literal" / "paper.pdf", paper_key=KEY)
    assert result.verified is False
    assert result.status == STATUS_UNSUPPORTED


def test_scan_empty_while_the_pdf_prints_numbers_is_unsupported() -> None:
    """The source uses a numbering idiom the scanner does not read at all — a
    different fact from the two derivations disagreeing, and a different status."""
    _, pdf = _fixture("plain-literal")
    result = verify_and_build([], pdf, paper_key=KEY)
    assert result.verified is False
    assert result.cause == CAUSE_SEQUENCE_MISMATCH
    assert result.status == STATUS_UNSUPPORTED
    assert "no equation-numbering macros the indexer recognizes" in result.detail
    assert "lit.extract_pdf_text" in result.detail


def test_diverging_sequences_refuse_and_name_the_first_divergence() -> None:
    _, pdf = _fixture("plain-literal")
    result = verify_and_build(_sites("1.1", "9.9", "2.1", "2.2"), pdf, paper_key=KEY)
    assert result.verified is False
    assert result.cause == CAUSE_SEQUENCE_MISMATCH
    assert result.status == f"{STATUS_UNVERIFIED_PREFIX}{CAUSE_SEQUENCE_MISMATCH}"
    # Both sides of the first disagreement, so the reader can see which
    # derivation went wrong.
    assert "#1" in result.detail
    assert "'(9.9)'" in result.detail
    assert "'(1.2)'" in result.detail


def test_a_missing_pdf_refuses_with_a_one_call_remedy() -> None:
    result = verify_and_build(_sites("1"), FIXTURES / "nosuch" / "paper.pdf", paper_key=KEY)
    assert result.verified is False
    assert result.cause == CAUSE_PDF_MISSING
    assert result.status == f"{STATUS_UNVERIFIED_PREFIX}{CAUSE_PDF_MISSING}"
    assert "lit.fetch_paper" in result.detail
    assert "kind='pdf'" in result.detail


def test_an_unparseable_pdf_is_treated_exactly_like_a_missing_one(
    tmp_path: Path,
) -> None:
    """Both carry the same amount of evidence: none. Existing unit suites write
    stub `paper.pdf` bytes beside their LaTeX fixtures, and this rule is what
    keeps those fixtures reaching the compile probe as they always did."""
    stub = tmp_path / "paper.pdf"
    stub.write_bytes(b"%PDF-1.4 stub\n")
    result = verify_and_build(_sites("1"), stub, paper_key=KEY)
    assert (result.verified, result.cause) == (False, CAUSE_PDF_MISSING)


# --- the duplicate-tag invariant ------------------------------------------------


def test_a_predicted_duplicate_refuses_before_the_pdf_is_even_read() -> None:
    """The premise the pairing argument needs, enforced rather than assumed.

    A paper that genuinely prints the same tag twice (an author typo, or a
    literal `\\eqno` colliding with the macro counter) can never cache: no
    site-to-number pairing is well defined, so refusing is the honest answer.
    """
    _, pdf = _fixture("plain-literal")
    result = verify_and_build(_sites("1.1", "1.2", "1.2"), pdf, paper_key=KEY)
    assert result.verified is False
    assert result.cause == CAUSE_DUPLICATE_TAGS
    assert "'(1.2)'" in result.detail
    assert "more than once" in result.detail


def test_the_duplicate_check_precedes_the_pdf_read() -> None:
    """Refusing on a duplicate does not depend on there being a PDF at all —
    the prediction is already unusable."""
    result = verify_and_build(
        _sites("1", "1"), FIXTURES / "nosuch" / "paper.pdf", paper_key=KEY
    )
    assert result.cause == CAUSE_DUPLICATE_TAGS


# --- the fixtures, end to end ----------------------------------------------------


def test_the_full_harvmac_vocabulary_verifies() -> None:
    sites, pdf = _fixture("harvmac-basic")
    result = verify_and_build(sites, pdf, paper_key=KEY)
    assert result.verified is True
    assert [site.number for site in result.sites] == [
        "1.1", "1.2", "1.3", "2.1", "2.2a", "2.2b", "2.3", "A.1", "A.2",
    ]


def test_the_standard_latex_idiom_verifies() -> None:
    """A LaTeX paper the scan reads indexes with no compile at all — the change
    that rescues every scan-verifiable paper on a host missing its TeX files."""
    sites, pdf = _fixture("latex-scan-verified")
    assert verify_and_build(sites, pdf, paper_key=KEY).verified is True


def test_a_two_column_layout_refuses() -> None:
    """Both PDF extractors read a genuinely two-column page in the wrong order,
    so the extracted sequence is not the printed one. The scan's prediction is
    correct and the gate still refuses — which is the v1 contract: an
    unverifiable map is not served."""
    sites, pdf = _fixture("harvmac-unsupported-twocol")
    result = verify_and_build(sites, pdf, paper_key=KEY)
    assert result.verified is False
    assert result.cause == CAUSE_SEQUENCE_MISMATCH


def test_a_custom_display_wrapper_refuses() -> None:
    """A paper numbering through its own macro is statically invisible: the
    sites are simply missing from the prediction, the gate mismatches, and the
    LaTeX compile probe takes over. Nothing here can cache a wrong map."""
    sites, pdf = _fixture("latex-scan-refused")
    assert verify_and_build(sites, pdf, paper_key=KEY).verified is False
