"""``SearchHit.to_dict()`` abstract contract: absent unless requested, capped when full.

Pins the include_abstract contract: ``False`` omits abstract text entirely
(no snippet fallback); ``True`` includes the full abstract, truncated at
``truncate()``'s limit on a word boundary rather than mid-word.
"""

from __future__ import annotations

from openphysics.capabilities.literature.models import (
    Identifiers,
    SearchHit,
    extract_paper_identifiers,
    truncate,
)


def _hit(abstract: str = "") -> SearchHit:
    return SearchHit(
        identifiers=Identifiers(arxiv_id="hep-th/9806087"),
        title="Anti-de Sitter Space and Holography",
        authors=["Witten, Edward"],
        abstract=abstract,
    )


def test_include_abstract_false_omits_abstract_key():
    payload = _hit("A real abstract.").to_dict(include_abstract=False)
    assert "abstract" not in payload
    assert "abstract_snippet" not in payload


def test_include_abstract_true_includes_full_text():
    payload = _hit("A real abstract.").to_dict(include_abstract=True)
    assert payload["abstract"] == "A real abstract."


def test_include_abstract_true_with_empty_abstract_omits_key():
    payload = _hit("").to_dict(include_abstract=True)
    assert "abstract" not in payload


def test_include_abstract_true_with_whitespace_only_abstract_omits_key():
    payload = _hit("   \n  ").to_dict(include_abstract=True)
    assert "abstract" not in payload


def test_abstract_at_exactly_the_limit_is_not_truncated():
    text = "a" * 5000
    payload = _hit(text).to_dict(include_abstract=True)
    assert payload["abstract"] == text


def test_abstract_over_the_limit_is_truncated_at_a_word_boundary():
    text = "word " * 2000  # far over the 5000-char limit
    payload = _hit(text).to_dict(include_abstract=True)
    truncated = payload["abstract"]
    assert len(truncated) <= 5000
    assert truncated.endswith("...")
    # a naive mid-word cut (e.g. "...word wo...") would fail this: the
    # word-boundary backoff always leaves a complete final word before "..."
    assert truncated[:-3].rstrip().endswith("word")


def test_truncate_preserves_paragraph_structure():
    text = "Para one.\n\nPara two."
    assert truncate(text) == text


# ------------------------------------------------ extract_paper_identifiers (GUI #13)


def test_extract_arxiv_url_yields_bare_id():
    assert extract_paper_identifiers(
        "Reproduce the calculations in https://arxiv.org/abs/2512.21255"
    ) == ["2512.21255"]


def test_extract_arxiv_pdf_url_and_version():
    assert extract_paper_identifiers("see https://arxiv.org/pdf/2409.02982v2") == [
        "2409.02982"
    ]


def test_extract_mixed_identifiers_ordered_and_typed():
    text = (
        "Uses 2409.02982, doi:10.1103/PhysRevD.99.016004, the INSPIRE key "
        "Firat:2024ajp, and the old-style hep-th/9901001."
    )
    got = extract_paper_identifiers(text)
    assert "2409.02982" in got
    assert "10.1103/PhysRevD.99.016004" in got
    assert "Firat:2024ajp" in got
    assert "hep-th/9901001" in got


def test_extract_doi_org_url_strips_trailing_punctuation():
    assert extract_paper_identifiers("paper at https://doi.org/10.1000/example.") == [
        "10.1000/example"
    ]


def test_extract_dedupes_url_and_bare_form():
    assert extract_paper_identifiers(
        "https://arxiv.org/abs/2512.21255 and also 2512.21255"
    ) == ["2512.21255"]


def test_extract_returns_empty_on_plain_prose():
    assert extract_paper_identifiers(
        "Work in D=4 dimensions to 2 loops; no references here."
    ) == []
    assert extract_paper_identifiers("") == []
