r"""The plain-TeX compile probe's wrapper, capture and normalization.

The probe is the tier a plain-TeX paper takes when the source scan cannot
predict its numbering. Everything here is about what the wrapper is made of and
what it does with what TeX hands back; the end-to-end capture against a real
engine lives in the integration suite beside the fixture.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from openphysics.capabilities.literature.plain_tex_probe import (
    PROBE_VERSION,
    ProbeFailed,
    log_shows_interactive_stop,
    normalize_tag,
    probe_equation_sites,
    source_loads_harvmac,
    wrapper_body,
)


# --- tag normalization --------------------------------------------------------
#
# The hooks capture raw token expansion, not printed strings. Every shape below
# was observed coming out of a real corpus paper.


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("(1.1)", "1.1"),
        ("(5.44)", "5.44"),
        # harvmac's \eqna wraps its lettered tags in an hbox of inline math.
        (r"\hbox {$(3.4a)$}", "3.4a"),
        # harvmac's appendix prefix is itself an hbox, inside the parens.
        (r"(\hbox {A.}1)", "A.1"),
        (r"(\hbox {D.}3f)", "D.3f"),
        # Internal spacing survives the round trip through \write.
        ("( 2.1 )", "2.1"),
    ],
)
def test_a_captured_expansion_normalizes_to_its_printed_tag(
    raw: str, expected: str
) -> None:
    assert normalize_tag(raw) == expected


def test_a_row_with_an_empty_tag_column_is_not_a_numbered_equation() -> None:
    r"""An `\eqalignno` row that prints no number still reaches the tag hook,
    logging `NUM=` with nothing after it. Counting it would insert a phantom
    site and shift every number after it."""
    assert normalize_tag("") is None
    assert normalize_tag("   ") is None
    assert normalize_tag(r"\hbox {}") is None


def test_material_with_no_parenthesized_tag_yields_nothing() -> None:
    assert normalize_tag(r"\quad \relax") is None


# --- the wrapper --------------------------------------------------------------


def test_the_eqalignno_clone_uses_one_hash_per_column() -> None:
    r"""TeX rejects a `\halign` template column carrying two `##` outright:
    `! Only one # is allowed per tab.` The tag is therefore captured once, by a
    macro that both logs and typesets it."""
    body = wrapper_body(harvmac=False)
    template_lines = [
        line
        for line in body.splitlines()
        if r"\op@rowtag" in line and (r"\llap" in line or r"\rlap" in line)
    ]
    assert len(template_lines) == 2, "both clones instrument their tag column"
    for line in template_lines:
        assert line.count("##") == 1, line


def test_the_clone_bodies_match_plain_tex_outside_the_tag_column() -> None:
    r"""The bodies are plain.tex's own, so `\@lign`, `\displ@y` and the tabskip
    bookkeeping they reference are the real ones. Only the tag column differs —
    redefining any of the rest would change how the display is set."""
    body = wrapper_body(harvmac=False)
    assert r"\displ@y \tabskip\centering" in body
    assert r"\halign to\displaywidth{\hfil$\@lign\displaystyle{##}$\tabskip\z@skip" in body
    assert r"\kern-\displaywidth\rlap" in body  # \leqalignno's own left placement
    # The clone invokes \@lign; it must never define it.
    assert not re.search(r"\\def\s*\\@lign", body)


def test_every_logged_field_is_separated_by_an_explicit_space() -> None:
    r"""Both the delimited-argument scan and `\the\inputlineno` swallow the
    space token that follows them, so a wrapper relying on literal spaces logs
    `NUM=(1.1)  LINE=3FILE=main` and the reader cannot split it."""
    body = wrapper_body(harvmac=False)
    assert r"NUM=#1\space LINE=\the\inputlineno\space FILE=\op@currfile" in body


def test_the_read_rebind_is_present_only_for_a_harvmac_source() -> None:
    """It answers one package's page-size question. A source that does not load
    harvmac gets no opinion about its own `\\read`."""
    assert r"\def\read-1 to\answ" in wrapper_body(harvmac=True)
    assert r"\def\read-1 to\answ" not in wrapper_body(harvmac=False)


def test_the_read_rebind_matches_harvmacs_own_delimiters() -> None:
    r"""harvmac.tex:51 is `\message{ big or little (b/l)? }\read-1 to\answ`.
    The rebind is delimiter-matched to exactly that; a variant spelling does not
    match, which is the deterministic-stop case rather than a silent wrong
    answer."""
    assert r"\def\read-1 to\answ{\global\def\answ{b }}" in wrapper_body(harvmac=True)


@pytest.mark.parametrize(
    "text",
    [
        "\\input harvmac\n",
        "\\input harvmac.tex\n",
        "\\input{harvmac}\n",
    ],
)
def test_a_harvmac_load_is_recognized_however_it_is_written(text: str) -> None:
    assert source_loads_harvmac(text)


def test_a_paper_that_does_not_load_harvmac_is_not_treated_as_one() -> None:
    assert not source_loads_harvmac("\\input phyzzx\n\\magnification=1200\n")


def test_the_wrapper_hooks_both_display_number_primitives() -> None:
    r"""`\eqno` and `\leqno` are separate primitives; a paper numbering on the
    left goes entirely unseen if only `\eqno` is hooked."""
    body = wrapper_body(harvmac=False)
    assert r"\def\eqno#1$$" in body
    assert r"\def\leqno#1$$" in body
    assert r"\let\op@eqno\eqno" in body
    assert r"\let\op@leqno\leqno" in body


# --- the interactive-stop signature -------------------------------------------


def test_a_terminal_read_under_nonstopmode_is_recognized() -> None:
    """TeX's own report: nonstopmode forbids terminal reads, so the read is an
    emergency stop and the log names it."""
    assert log_shows_interactive_stop(
        "! Emergency stop.\n<read *> \n         \nl.51 ...\\read-1 to\\answ\n"
    )


def test_a_read_that_does_not_match_the_rebind_is_recognized() -> None:
    """The other half: a harvmac variant spelling its prompt differently meets
    our rebound `\\read` as a macro whose delimiters do not match."""
    assert log_shows_interactive_stop(
        "! Use of \\read doesn't match its definition.\n"
    )


def test_an_ordinary_source_error_is_not_read_as_a_prompt() -> None:
    """The remedy for a source error is an edit; the remedy for a prompt is
    not. Conflating them sends the reader the wrong way."""
    assert not log_shows_interactive_stop(
        "! Undefined control sequence.\nl.12 \\notamacro\n"
    )


# --- failure surfaces ---------------------------------------------------------


def test_a_missing_main_tex_fails_rather_than_compiling_nothing(
    tmp_path: Path,
) -> None:
    with pytest.raises(ProbeFailed):
        probe_equation_sites(tmp_path, "absent.tex", "/usr/bin/pdftex")


def test_an_unresolvable_engine_fails_the_probe(tmp_path: Path) -> None:
    (tmp_path / "main.tex").write_text("\\magnification=1200\n\\bye\n")
    with pytest.raises((ProbeFailed, OSError)):
        probe_equation_sites(tmp_path, "main.tex", str(tmp_path / "no-such-engine"))


def test_the_probe_version_is_recorded_for_cache_invalidation() -> None:
    """A wrapper change can alter what the probe captures, so maps built by an
    older one must not be served."""
    assert isinstance(PROBE_VERSION, int) and PROBE_VERSION >= 1
