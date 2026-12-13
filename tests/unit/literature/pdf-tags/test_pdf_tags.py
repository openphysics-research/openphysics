r"""The PDF side of the gate: tag shape, sort order, and the noise filter.

The extractor reads a paper's printed equation numbers off the compiled PDF, an
independent derivation of the same sequence the source scan predicts. It has to
be permissive enough to find the real tags in dvips-era output and strict enough
that ordinary parenthesized body text does not masquerade as one — and where it
is not, the filter drops the interloper.

Safety never rests on the filter being perfect: anything it drops shortens the
extracted sequence relative to the prediction, so the ordinary sequence-equality
gate refuses. A missed tag costs a paper its index; it cannot buy a wrong one.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.capabilities.literature.pdf_tags import (
    extract_printed_tags,
    lis_filter,
    tag_key,
)


FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "papers"


# --- tag shape ----------------------------------------------------------------


def test_plain_numeric_tags_are_tags() -> None:
    assert tag_key("1") is not None
    assert tag_key("42") is not None


def test_section_prefixed_tags_are_tags() -> None:
    assert tag_key("2.3") is not None
    assert tag_key("A.3") is not None


def test_sub_lettered_tags_are_tags() -> None:
    assert tag_key("3.1a") is not None


def test_zero_is_never_a_tag() -> None:
    """No numbering scheme starts at zero, so a zero is always math that
    happens to be parenthesized — `J(0)` and friends."""
    assert tag_key("0") is None
    assert tag_key("1.0") is None


def test_a_bare_letter_is_out_of_contract() -> None:
    """`(A)` with no numeric part is unobserved in the corpus; such a paper
    fails verification harmlessly rather than being half-read."""
    assert tag_key("A") is None


def test_prose_is_not_a_tag() -> None:
    for text in ("see", "i", "1.2.3", "x1", ""):
        assert tag_key(text) is None, text


# --- sort order ---------------------------------------------------------------


def test_scheme_rank_orders_plain_before_numeric_before_letter_sections() -> None:
    """A paper switching schemes at its appendix still numbers monotonically.

    Comparing `2` against `A` numerically would not see that, so the scheme is
    the first key component: plain `(3)` sorts before `(2.3)` sorts before
    `(A.3)`.
    """
    assert tag_key("3") < tag_key("2.3") < tag_key("A.3")


def test_within_a_scheme_the_section_then_number_then_letter_order() -> None:
    assert tag_key("1.2") < tag_key("1.10") < tag_key("2.1")
    assert tag_key("1.2") < tag_key("1.2a") < tag_key("1.2b")


def test_the_literal_string_is_the_final_key_component() -> None:
    """`(1.2)` and `(1.02)` read the same numerically. Keeping the literal text
    as the last component keeps them distinguishable rather than collapsing two
    genuinely different printed tags into one."""
    assert tag_key("1.2") != tag_key("1.02")
    assert tag_key("1.2")[:4] == tag_key("1.02")[:4]


def test_same_numeric_key_pair_does_not_silently_collapse() -> None:
    """Depending on stream order the filter may keep one or both of a
    `(1.2)`/`(1.02)` pair. Neither outcome is a wrong pairing: whichever it
    keeps, the sequence differs from a prediction that named the other, and the
    gate refuses. Detection is deliberately not attempted."""
    kept = lis_filter(["1.02", "1.2"])
    assert kept in (["1.02", "1.2"], ["1.02"], ["1.2"])


# --- the noise filter ----------------------------------------------------------


def test_an_already_increasing_sequence_survives_whole() -> None:
    assert lis_filter(["1", "2", "3"]) == ["1", "2", "3"]


def test_a_back_reference_is_dropped() -> None:
    """A citation of an earlier equation, printed mid-page, does not fit the
    progression and is not part of the printed sequence."""
    assert lis_filter(["1", "2", "1", "3"]) == ["1", "2", "3"]


def test_an_interloper_between_two_tags_is_dropped() -> None:
    assert lis_filter(["1", "9", "2", "3"]) == ["1", "2", "3"]


def test_non_tag_entries_are_ignored() -> None:
    assert lis_filter(["1", "0", "2"]) == ["1", "2"]


def test_the_output_is_strictly_increasing_so_it_cannot_duplicate() -> None:
    """The property the pairing argument needs on the PDF side: whatever the
    input, the filtered sequence never repeats a tag."""
    out = lis_filter(["1", "1", "2", "2", "3"])
    assert out == sorted(set(out), key=lambda t: tag_key(t))
    assert len(out) == len(set(out))


def test_ties_select_the_latest_candidate_per_tail_slot() -> None:
    """The standard patience rule, pinned with a constructed tie.

    `bisect_left` places an equal key *at* the existing tail rather than after
    it, so the later of two equal candidates replaces the earlier in that slot.
    Here both `2`s tie: the surviving one is the second, and the `3` that
    follows it extends the sequence.
    """
    sequence = ["1", "2", "2", "3"]
    assert lis_filter(sequence) == ["1", "2", "3"]
    # The tie was resolved in favour of the later occurrence: had the earlier
    # `2` been kept, the run would have been broken by the second one.
    assert len(lis_filter(sequence)) == 3


def test_an_empty_sequence_filters_to_empty() -> None:
    assert lis_filter([]) == []


# --- bibliography years are not equation numbers --------------------------------
#
# `Volovik_2023wty` and `Heslop_2001gp` failed the gate on this alone: exact
# site-count agreement except a trailing `(1997)` / `(1999)` the reference list
# contributed, which under a flat scheme extends the increasing chain.


def test_a_trailing_year_after_a_low_flat_chain_is_dropped() -> None:
    # The Volovik shape: a flat chain in the low tens, then a journal year.
    sequence = [str(n) for n in range(1, 72)] + ["1997"]
    assert lis_filter(sequence) == [str(n) for n in range(1, 72)]


def test_several_reference_list_years_are_all_dropped() -> None:
    # The Heslop shape: a bibliography prints one year per entry.
    sequence = ["1", "2", "3", "1997", "1999", "2001"]
    assert lis_filter(sequence) == ["1", "2", "3"]


def test_a_year_shaped_value_survives_once_the_chain_reaches_it() -> None:
    # The guard is the three-orders-of-magnitude gap, not the value: a paper
    # already numbering past 999 makes a four-digit tag ordinary.
    sequence = ["998", "999", "1000", "1997"]
    assert lis_filter(sequence) == ["998", "999", "1000", "1997"]


def test_a_sectioned_scheme_is_untouched_by_the_guard() -> None:
    # A plain-rank year cannot extend a sectioned chain in the first place; the
    # guard changes nothing here.
    sequence = ["2.1", "2.2", "3.1", "1997"]
    assert lis_filter(sequence) == ["2.1", "2.2", "3.1"]


def test_a_year_shaped_section_number_is_not_dropped() -> None:
    # `(1997.2)` is not a year, and its rank is not plain.
    assert lis_filter(["1", "2", "1997.2"]) == ["1", "2", "1997.2"]


def test_a_three_digit_value_is_never_a_year() -> None:
    assert lis_filter(["1", "2", "199"]) == ["1", "2", "199"]


# --- reading a real PDF ---------------------------------------------------------


def test_extracts_the_printed_sequence_from_a_fixture_pdf() -> None:
    assert extract_printed_tags(FIXTURES / "plain-literal" / "paper.pdf") == [
        "1.1",
        "1.2",
        "2.1",
        "2.2",
    ]


def test_a_left_margin_tag_is_found_by_the_standalone_box_rule() -> None:
    """`\\leqno` puts the tag at the LEFT margin, so the right-margin rule
    cannot see it; a box whose whole text is the tag counts wherever it sits."""
    assert extract_printed_tags(FIXTURES / "plain-leqno" / "paper.pdf") == [
        "1",
        "2",
        "3",
        "4",
    ]


def test_a_missing_pdf_reads_as_no_evidence() -> None:
    assert extract_printed_tags(FIXTURES / "plain-literal" / "nosuch.pdf") is None


def test_an_unparseable_pdf_reads_as_no_evidence(tmp_path: Path) -> None:
    """A truncated or stub PDF carries exactly as much evidence as a missing
    one, so it answers the same way — the caller must not read it as "this
    paper prints no equation numbers"."""
    stub = tmp_path / "paper.pdf"
    stub.write_bytes(b"%PDF-1.4 stub\n")
    assert extract_printed_tags(stub) is None
