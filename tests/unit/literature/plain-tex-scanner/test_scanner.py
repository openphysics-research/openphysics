r"""The source scanner: what it emits, and where it refuses.

The scanner predicts a paper's printed equation-number sequence from its source
without compiling. Everything it emits is checked against the paper's own PDF
before anything is cached, so a wrong prediction becomes a refusal rather than a
wrong map — but the prediction still has to be right on the idioms the corpus
actually uses, because a needless refusal costs the paper its zero-install index.

Every numbering rule asserted here was verified by compiling the construct and
reading the printed output, not by reasoning about TeX's internals.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.capabilities.literature.plain_tex import (
    ScanRefused,
    _alias_table,
    scan_equation_sites,
)


def _scan(tmp_path: Path, files: dict[str, str], main: str = "main.tex"):
    for name, body in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return scan_equation_sites(tmp_path, main)


def _numbers(sites) -> list[str]:
    return [site.number for site in sites]


# --- plain TeX: the display-number primitives --------------------------------


def test_literal_eqno_tags_are_taken_verbatim(tmp_path: Path) -> None:
    sites = _scan(
        tmp_path,
        {"main.tex": "$$ a \\eqno(1.1) $$\n$$ b \\eqno(1.2) $$\n"},
    )
    assert _numbers(sites) == ["1.1", "1.2"]
    assert [s.line for s in sites] == [1, 2]


def test_leqno_is_recognized_like_eqno(tmp_path: Path) -> None:
    assert _numbers(_scan(tmp_path, {"main.tex": "$$ a \\leqno(3) $$\n"})) == ["3"]


def test_a_commented_out_display_is_not_a_site(tmp_path: Path) -> None:
    """The scan runs on comment-stripped text, so a display the author commented
    out cannot contribute a number the paper never prints."""
    sites = _scan(
        tmp_path,
        {"main.tex": "$$ a \\eqno(1) $$\n% $$ x \\eqno(9) $$\n$$ b \\eqno(2) $$\n"},
    )
    assert _numbers(sites) == ["1", "2"]


def test_line_numbers_survive_comment_stripping(tmp_path: Path) -> None:
    """Stripping preserves newlines, so a site's line is its original-source
    line — the coordinate the whole `file_line` surface is built on."""
    body = "% a comment\n% another\n$$ a \\eqno(1) $$\n"
    assert _scan(tmp_path, {"main.tex": body})[0].line == 3


def test_eqalignno_row_tags_are_sites(tmp_path: Path) -> None:
    """`\\eqalignno` tags are ordinary right-column material that never touches
    `\\eqno`; the scanner reads them from the row separator instead."""
    body = "$$ \\eqalignno{ a &= b & (1.1) \\cr\n c &= d & (1.2) \\cr} $$\n"
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1.1", "1.2"]


# --- harvmac ------------------------------------------------------------------


def test_newsec_advances_the_prefix_and_resets_the_counter(tmp_path: Path) -> None:
    body = (
        "\\newsec{One}\n"
        "\\eqn\\a{ x }\n"
        "\\eqn\\b{ y }\n"
        "\\newsec{Two}\n"
        "\\eqn\\c{ z }\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1.1", "1.2", "2.1"]


def test_appendix_letters_the_prefix_and_resets(tmp_path: Path) -> None:
    body = "\\newsec{One}\n\\eqn\\a{ x }\n\\appendix{A}{App}\n\\eqn\\b{ y }\n"
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1.1", "A.1"]


def test_eqn_captures_its_control_sequence_as_the_label(tmp_path: Path) -> None:
    """The `\\eqn\\NAME` name is what `resolve_equation(label=…)` matches on for
    a harvmac paper — the field the PDF gate cannot check."""
    site = _scan(tmp_path, {"main.tex": "\\newsec{S}\n\\eqn\\myeq{ x }\n"})[0]
    assert (site.number, site.label) == ("1.1", "myeq")


def test_eqnn_allocates_at_its_definition(tmp_path: Path) -> None:
    """`\\eqnn` fixes the number where it is defined and places it later, so a
    following `\\eqn` takes the *next* number, not the same one."""
    body = "\\newsec{S}\n\\eqnn\\later\n$$ \\eqalignno{ a &= b & \\later \\cr} $$\n\\eqn\\next{ y }\n"
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1.1", "1.2"]


def test_eqna_emits_one_site_per_lettered_placement(tmp_path: Path) -> None:
    body = (
        "\\newsec{S}\n"
        "\\eqna\\pair\n"
        "$$ \\eqalignno{ a &= b & \\pair a \\cr c &= d & \\pair b \\cr} $$\n"
        "\\eqn\\after{ z }\n"
    )
    # One allocation, two lettered placements, and the counter advanced once.
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1.1a", "1.1b", "1.2"]


def test_eqna_letters_come_only_from_the_following_display(tmp_path: Path) -> None:
    """A later use of the same control sequence is an in-text citation of the
    equation, not a second placement — an unbounded search would bind it."""
    body = (
        "\\newsec{S}\n"
        "\\eqna\\pair\n"
        "$$ \\eqalignno{ a &= b & \\pair a \\cr} $$\n"
        "As shown in \\pair b above, the result follows.\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1.1a"]


def test_eqna_with_no_display_in_range_falls_back_to_one_unlettered_site(
    tmp_path: Path,
) -> None:
    """Defensive only: real harvmac `\\eqna` always takes a letter at placement
    (harvmac.tex:127-129). The fallback's phantom site can only make the gate
    refuse, never produce a wrong number, which is why it is safe to keep."""
    body = "\\newsec{S}\n\\eqna\\lonely\n" + ("filler " * 200) + "\n$$ a $$\n"
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1.1"]


def test_phyzzx_chapter_and_braceless_eqn(tmp_path: Path) -> None:
    body = "\\input phyzzx\n\\chapter{One}\n$$ a = b \\eqn\\first $$\n\\chapter{Two}\n$$ c \\eqn\\second $$\n"
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1.1", "2.1"]


# --- \input recursion, confinement, cycles ------------------------------------


def test_input_is_followed_with_per_file_attribution(tmp_path: Path) -> None:
    sites = _scan(
        tmp_path,
        {
            "main.tex": "$$ a \\eqno(1) $$\n\\input parts/second\n$$ c \\eqno(3) $$\n",
            "parts/second.tex": "$$ b \\eqno(2) $$\n",
        },
    )
    assert [(s.number, s.file, s.line) for s in sites] == [
        ("1", "main.tex", 1),
        ("2", "parts/second.tex", 1),
        ("3", "main.tex", 3),
    ]


def test_braced_input_form_is_followed_too(tmp_path: Path) -> None:
    sites = _scan(
        tmp_path,
        {"main.tex": "\\input{sub}\n", "sub.tex": "$$ a \\eqno(1) $$\n"},
    )
    assert [(s.number, s.file) for s in sites] == [("1", "sub.tex")]


def test_input_targets_outside_the_source_tree_are_never_read(
    tmp_path: Path,
) -> None:
    """The hostile-source posture: a target resolving outside the paper's own
    tree is a macro package, not part of the paper. It is skipped, not opened."""
    outside = tmp_path.parent / "outside.tex"
    outside.write_text("$$ leaked \\eqno(99) $$\n", encoding="utf-8")
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.tex").write_text(
        "\\input ../outside\n\\input /etc/passwd\n\\input harvmac\n"
        "$$ a \\eqno(1) $$\n",
        encoding="utf-8",
    )
    assert _numbers(scan_equation_sites(source, "main.tex")) == ["1"]


def test_an_input_cycle_terminates(tmp_path: Path) -> None:
    sites = _scan(
        tmp_path,
        {
            "main.tex": "$$ a \\eqno(1) $$\n\\input other\n",
            "other.tex": "$$ b \\eqno(2) $$\n\\input main\n",
        },
    )
    assert _numbers(sites) == ["1", "2"]


# --- LaTeX environments --------------------------------------------------------


def test_equation_environment_counts_sequentially(tmp_path: Path) -> None:
    body = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{equation} a \\end{equation}\n"
        "\\begin{equation} b \\end{equation}\n"
        "\\end{document}\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1", "2"]


def test_align_emits_one_site_per_row(tmp_path: Path) -> None:
    body = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{align}\n a &= b \\\\\n c &= d \\\\\n e &= f\n\\end{align}\n"
        "\\end{document}\n"
    )
    sites = _scan(tmp_path, {"main.tex": body})
    assert _numbers(sites) == ["1", "2", "3"]
    # Row-exact lines: each row reports the line its own mathematics is typed
    # on, not the display's end, which is the coordinate the amsmath probe can
    # only approximate. The body starts on line 3 (`\begin{align}` is line 3 of
    # the six-line document, so `a &= b` is line 4).
    assert [s.line for s in sites] == [4, 5, 6]


def test_a_rows_line_is_its_own_content_not_the_row_separator(
    tmp_path: Path,
) -> None:
    r"""The `\\` that opens a row's binding span sits at the end of the
    *previous* source line, and the first row's span opens on the `\begin`
    line. Reporting the span's start would put every row one line early — the
    line a reader would find the previous equation on."""
    body = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{align}\n"
        "  a &= b \\\\\n"
        "  c &= d \\\\\n"
        "  e &= f\n"
        "\\end{align}\n\\end{document}\n"
    )
    sites = _scan(tmp_path, {"main.tex": body})
    assert [s.line for s in sites] == [4, 5, 6]


@pytest.mark.parametrize(
    ("environment", "opening", "first_row", "second_row"),
    [
        ("eqnarray", "\\begin{eqnarray}", "  a &=& b", "  c &=& d"),
        ("align", "\\begin{align}", "  a &= b", "  c &= d"),
        ("gather", "\\begin{gather}", "  a = b", "  c = d"),
        ("flalign", "\\begin{flalign}", "  a &= b &", "  c &= d &"),
        ("alignat", "\\begin{alignat}{2}", "  a &= b &\\quad c &= d", "  e &= f &\\quad g &= h"),
    ],
)
def test_every_row_environment_reports_each_rows_own_line(
    tmp_path: Path,
    environment: str,
    opening: str,
    first_row: str,
    second_row: str,
) -> None:
    r"""Every declared row environment, including the one whose opening carries
    an argument.

    `alignat` takes a mandatory column count, and an opening match that stopped
    at the `}` of the environment name would leave `{2}` sitting at the head of
    row 1's span: the row's apparent content would be the argument, and the
    reported line would fall back to the `\begin` line — a `file_line` query on
    the row's own line missing it, and one on the `\begin` line wrongly hitting.
    Asserted per environment rather than only for the one that broke.

    Compile-verified: all five environments in one document print `(1)`…`(10)`,
    two numbered rows each.
    """
    body = (
        "\\documentclass{article}\n\\usepackage{amsmath}\n\\begin{document}\n"
        f"{opening}\n{first_row} \\\\\n{second_row}\n"
        f"\\end{{{environment}}}\n\\end{{document}}\n"
    )
    sites = _scan(tmp_path, {"main.tex": body})
    assert _numbers(sites) == ["1", "2"]
    assert [s.line for s in sites] == [5, 6]


def test_a_label_written_between_rows_does_not_move_the_rows_line(
    tmp_path: Path,
) -> None:
    r"""A `\label` on its own line belongs to the following row's span (that is
    the counter timing), but it is not the row's mathematics: the line reported
    is where `c &= d` is typed, so a `file_line` query by the equation's own
    line finds it."""
    body = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{align}\n"
        "  a &= b \\\\\n"
        "  \\label{eq:between}\n"
        "  c &= d\n"
        "\\end{align}\n\\end{document}\n"
    )
    sites = _scan(tmp_path, {"main.tex": body})
    assert [(s.number, s.label, s.line) for s in sites] == [
        ("1", None, 4),
        ("2", "eq:between", 6),
    ]


def test_a_single_equation_environment_reports_its_begin_line(
    tmp_path: Path,
) -> None:
    """One-site environments keep reporting the `\\begin` line: there are no
    rows to distinguish, and the display is addressed as a whole."""
    body = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{equation}\n  a = b\n\\end{equation}\n"
        "\\begin{multline}\n  c = d \\\\ + e\n\\end{multline}\n"
        "\\end{document}\n"
    )
    sites = _scan(tmp_path, {"main.tex": body})
    assert [s.line for s in sites] == [3, 6]


def test_nonumber_and_notag_rows_are_skipped(tmp_path: Path) -> None:
    body = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{align}\n a &= b \\nonumber \\\\\n c &= d \\\\\n e &= f \\notag\n"
        "\\end{align}\n\\end{document}\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1"]


def test_multline_is_one_site_however_many_rows(tmp_path: Path) -> None:
    body = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{multline}\n a = b \\\\ + c \\\\ + d\n\\end{multline}\n"
        "\\end{document}\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1"]


def test_tag_prints_verbatim_and_does_not_advance_the_counter(
    tmp_path: Path,
) -> None:
    """Verified by compiling: `(1),(X),(2)` — the tagged display prints its own
    argument and the automatic numbering carries on from where it was."""
    body = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{equation} a \\end{equation}\n"
        "\\begin{equation} b \\tag{X} \\end{equation}\n"
        "\\begin{equation} c \\end{equation}\n"
        "\\end{document}\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1", "X", "2"]


def test_starred_environments_number_nothing(tmp_path: Path) -> None:
    body = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{align*}\n a &= b \\\\ c &= d\n\\end{align*}\n"
        "\\begin{equation} e \\end{equation}\n\\end{document}\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1"]


def test_a_tagged_row_inside_a_starred_environment_still_prints(
    tmp_path: Path,
) -> None:
    """Verified by compiling: `align*` prints a `\\tag`'d row's tag. The star
    suppresses automatic numbering, not an explicitly written one."""
    body = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{align*}\n a &= b \\\\ c &= d \\tag{Z}\n\\end{align*}\n"
        "\\end{document}\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["Z"]


# --- LaTeX numbering schemes ---------------------------------------------------


def test_numberwithin_switches_to_section_prefixed_numbering(
    tmp_path: Path,
) -> None:
    body = (
        "\\documentclass{article}\n\\numberwithin{equation}{section}\n"
        "\\begin{document}\n\\section{One}\n"
        "\\begin{equation} a \\end{equation}\n"
        "\\begin{equation} b \\end{equation}\n"
        "\\section{Two}\n\\begin{equation} c \\end{equation}\n"
        "\\end{document}\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1.1", "1.2", "2.1"]


def test_a_preamble_scheme_governs_from_the_first_equation(
    tmp_path: Path,
) -> None:
    r"""A `\numberwithin` in the preamble is in force for the whole document, so
    the very first equation already prints its section prefix. Compile-verified
    against the printed PDF."""
    body = (
        "\\documentclass{article}\n"
        "\\numberwithin{equation}{section}\n"
        "\\def\\unrelated{x}\n"
        "\\begin{document}\n\\section{One}\n"
        "\\begin{equation} a \\end{equation}\n"
        "\\begin{equation} b \\end{equation}\n"
        "\\section{Two}\n\\begin{equation} c \\end{equation}\n"
        "\\end{document}\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1.1", "1.2", "2.1"]


def test_a_mid_document_scheme_applies_only_from_where_it_stands(
    tmp_path: Path,
) -> None:
    r"""Compile-verified: `(1)`, `(1.2)`, `(2.1)`. A `\numberwithin` written
    after `\begin{document}` starts prefixing with the section already in force
    and does not renumber the equations ahead of it, nor reset the counter."""
    body = (
        "\\documentclass{article}\n\\begin{document}\n\\section{One}\n"
        "\\begin{equation} a \\end{equation}\n"
        "\\numberwithin{equation}{section}\n"
        "\\begin{equation} b \\end{equation}\n"
        "\\section{Two}\n\\begin{equation} c \\end{equation}\n"
        "\\end{document}\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1", "1.2", "2.1"]


def test_a_display_written_inside_a_macro_definition_is_not_a_site(
    tmp_path: Path,
) -> None:
    r"""`\newcommand{\be}{\begin{equation}}` typesets nothing: the `\begin` is
    the macro's replacement text. Counting it inserts a phantom equation ahead
    of every real one and shifts the whole predicted sequence — which is what
    made a real corpus paper predict `(1),(2),(1.1)…` against a PDF printing
    `(1.1)` from its first display."""
    body = (
        "\\documentclass{article}\n"
        "\\newcommand{\\be}{\\begin{equation}}\n"
        "\\newcommand{\\ee}{\\end{equation}}\n"
        "\\newcommand{\\bea}[1]{\\begin{eqnarray} #1}\n"
        "\\def\\bal{\\begin{align}}\n"
        "\\numberwithin{equation}{section}\n"
        "\\begin{document}\n\\section{One}\n"
        "\\begin{equation} a \\end{equation}\n"
        "\\end{document}\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1.1"]


def test_a_plain_tex_papers_own_section_macro_does_not_touch_its_numbering(
    tmp_path: Path,
) -> None:
    r"""`\section` is a LaTeX sectioning command, but it is also an ordinary
    macro name a plain-TeX paper may define for its own headings. Such a paper
    numbers by its literal `\eqno` tags, and the headings must leave that
    numbering completely alone — corpus evidence: hep-th/9207094, which prints
    (3.24) then (4.1) and defines nine `\section`s of its own."""
    body = (
        "\\magnification=1000\n"
        "\\def\\section#1{\\bigskip\\noindent{\\bf #1}\\par}\n"
        "\\section{First}\n"
        "$$ a \\eqno(3.24) $$\n"
        "\\section{Second}\n"
        "$$ b \\eqno(4.1) $$\n"
        "\\bye\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["3.24", "4.1"]


def test_a_theequation_redefinition_stays_visible_as_a_scheme(
    tmp_path: Path,
) -> None:
    r"""Skipping macro-definition bodies must not swallow the one definition
    that *is* a numbering declaration: `\renewcommand{\theequation}{…}` is the
    document's scheme, and an unrecognized shape still refuses."""
    recognized = (
        "\\documentclass{article}\n"
        "\\def\\theequation{\\thesection.\\arabic{equation}}\n"
        "\\begin{document}\n\\section{One}\n"
        "\\begin{equation} a \\end{equation}\n\\end{document}\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": recognized})) == ["1.1"]

    unrecognized = (
        "\\documentclass{article}\n"
        "\\renewcommand{\\theequation}{\\thesubsection.\\arabic{equation}}\n"
        "\\begin{document}\n\\begin{equation} a \\end{equation}\n\\end{document}\n"
    )
    with pytest.raises(ScanRefused):
        _scan(tmp_path, {"main.tex": unrecognized})


def test_appendix_letters_the_latex_section_prefix(tmp_path: Path) -> None:
    body = (
        "\\documentclass{article}\n\\numberwithin{equation}{section}\n"
        "\\begin{document}\n\\section{One}\n"
        "\\begin{equation} a \\end{equation}\n"
        "\\appendix\n\\section{App}\n"
        "\\begin{equation} b \\end{equation}\n\\end{document}\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1.1", "A.1"]


def test_equations_before_the_first_section_carry_the_zero_prefix(
    tmp_path: Path,
) -> None:
    r"""Compile-verified: `(0.1) (0.2) (1.1) (1.2) (2.1)`.

    A `\numberwithin{equation}{section}` in the preamble is in force from the
    document's first display, and a display written before any `\section` prints
    the section counter as it stands — zero.
    """
    body = (
        "\\documentclass{article}\n\\usepackage{amsmath}\n"
        "\\numberwithin{equation}{section}\n"
        "\\begin{document}\n"
        "\\begin{equation} a \\end{equation}\n"
        "\\begin{equation} b \\end{equation}\n"
        "\\section{First}\n"
        "\\begin{equation} c \\end{equation}\n"
        "\\begin{equation} d \\end{equation}\n"
        "\\section{Second}\n"
        "\\begin{equation} e \\end{equation}\n\\end{document}\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == [
        "0.1",
        "0.2",
        "1.1",
        "1.2",
        "2.1",
    ]


def test_equations_between_appendix_and_its_first_section_carry_an_empty_prefix(
    tmp_path: Path,
) -> None:
    r"""Compile-verified: `(0.1) (0.2) (1.1) (1.2) (.3) (.4) (A.1) (B.1)`.

    `\appendix` resets the section counter to zero and switches it to letters,
    and `\Alph{0}` renders as nothing at all — so a display written before the
    first appendix `\section` prints a bare `.n`, with the equation counter
    carrying on because only a `\section` resets it.
    """
    body = (
        "\\documentclass{article}\n\\usepackage{amsmath}\n"
        "\\numberwithin{equation}{section}\n"
        "\\begin{document}\n"
        "\\begin{equation} a \\end{equation}\n"
        "\\begin{equation} b \\end{equation}\n"
        "\\section{First}\n"
        "\\begin{equation} c \\end{equation}\n"
        "\\begin{equation} d \\end{equation}\n"
        "\\appendix\n"
        "\\begin{equation} p \\end{equation}\n"
        "\\begin{equation} q \\end{equation}\n"
        "\\section{App}\n"
        "\\begin{equation} e \\end{equation}\n"
        "\\section{AppTwo}\n"
        "\\begin{equation} f \\end{equation}\n\\end{document}\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == [
        "0.1",
        "0.2",
        "1.1",
        "1.2",
        ".3",
        ".4",
        "A.1",
        "B.1",
    ]


def test_a_latex_appendix_followed_by_braces_is_not_a_harvmac_appendix(
    tmp_path: Path,
) -> None:
    r"""harvmac spells its appendix `\appendix{A}{Title}`; LaTeX's takes no
    argument at all. Matching a lone `\appendix` against whatever brace group
    happens to follow read a LaTeX heading's text as an equation-number prefix
    — and suppressed the LaTeX appendix handling that should have run.
    """
    body = (
        "\\documentclass{article}\n\\usepackage{amsmath}\n"
        "\\numberwithin{equation}{section}\n"
        "\\begin{document}\n\\section{One}\n"
        "\\begin{equation} x \\end{equation}\n"
        "\\appendix\n"
        "{\\bf Appendix A: conventions}\n"
        "\\section{Extra}\n"
        "\\begin{equation} y \\end{equation}\n\\end{document}\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1.1", "A.1"]


def test_a_harvmac_appendix_still_letters_the_prefix(tmp_path: Path) -> None:
    r"""The other direction of the same guard: the real two-argument harvmac
    shape keeps naming the section symbol."""
    body = (
        "\\input harvmac\n"
        "\\newsec{Intro}\n"
        "\\eqn\\aa{ x }\n"
        "\\appendix{A}{Conventions}\n"
        "\\eqn\\bb{ y }\n\\bye\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1.1", "A.1"]


def test_a_theequation_redefinition_inside_a_wrapper_macro_refuses(
    tmp_path: Path,
) -> None:
    r"""An `\appendix`-style wrapper whose body redefines `\theequation` fires
    wherever the wrapper is *invoked*, and a static scan cannot see where that
    is. Skipping the body as ordinary replacement text would leave the scan
    predicting the outgoing scheme for equations the paper prints under the new
    one, so the redefinition stays visible and the paper refuses.
    """
    body = (
        "\\documentclass{article}\n\\usepackage{amsmath}\n"
        "\\newcommand{\\startapp}{\\setcounter{equation}{0}"
        "\\renewcommand{\\theequation}{A.\\arabic{equation}}}\n"
        "\\begin{document}\n"
        "\\begin{equation} a \\end{equation}\n\\end{document}\n"
    )
    with pytest.raises(ScanRefused):
        _scan(tmp_path, {"main.tex": body})


def test_sections_do_not_reset_the_counter_without_a_prefix_scheme(
    tmp_path: Path,
) -> None:
    """Default LaTeX numbers equations straight through the document; only a
    declared section-prefixed scheme makes a section reset the counter."""
    body = (
        "\\documentclass{article}\n\\begin{document}\n\\section{One}\n"
        "\\begin{equation} a \\end{equation}\n\\section{Two}\n"
        "\\begin{equation} b \\end{equation}\n\\end{document}\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1", "2"]


def test_subequations_makes_the_scan_refuse(tmp_path: Path) -> None:
    """A scheme the scanner cannot reproduce is a refusal, not a guess: the
    paper falls through to the LaTeX compile probe, which is today's behavior."""
    body = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{subequations}\n\\begin{equation} a \\end{equation}\n"
        "\\end{subequations}\n\\end{document}\n"
    )
    with pytest.raises(ScanRefused):
        _scan(tmp_path, {"main.tex": body})


def test_an_aliased_subequations_makes_the_scan_refuse(tmp_path: Path) -> None:
    """The delimiter's spelling does not change the numbering scheme. Read only
    as literal `\\begin{subequations}`, a paper aliasing it would predict a flat
    `1`, `2` where it prints `1a`, `1b`."""
    body = (
        "\\documentclass{article}\n"
        "\\def\\bsub{\\begin{subequations}}\n"
        "\\def\\esub{\\end{subequations}}\n"
        "\\begin{document}\n\\bsub\n"
        "\\begin{equation} a \\end{equation}\n"
        "\\begin{equation} b \\end{equation}\n"
        "\\esub\n\\end{document}\n"
    )
    with pytest.raises(ScanRefused):
        _scan(tmp_path, {"main.tex": body})


def test_an_unrecognized_theequation_redefinition_makes_the_scan_refuse(
    tmp_path: Path,
) -> None:
    """A subsection-level three-part scheme prints `(1.1.1)`, which the tag
    lexer's two-part shape cannot even represent. Corpus evidence:
    hep-th/9411028."""
    body = (
        "\\documentclass{article}\n"
        "\\renewcommand{\\theequation}{\\thesubsection.\\arabic{equation}}\n"
        "\\begin{document}\n\\begin{equation} a \\end{equation}\n\\end{document}\n"
    )
    with pytest.raises(ScanRefused):
        _scan(tmp_path, {"main.tex": body})


# --- label binding: the one field the PDF gate cannot check --------------------


def test_a_label_on_a_row_binds_to_that_row(tmp_path: Path) -> None:
    body = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{align}\n a &= b \\label{eq:one} \\\\\n c &= d \\label{eq:two}\n"
        "\\end{align}\n\\end{document}\n"
    )
    sites = _scan(tmp_path, {"main.tex": body})
    assert [(s.number, s.label) for s in sites] == [("1", "eq:one"), ("2", "eq:two")]


def test_a_label_between_two_rows_binds_to_the_following_row(
    tmp_path: Path,
) -> None:
    """LaTeX's real counter timing, verified against the aux file: a `\\label`
    written after a `\\\\` and before the next row's content takes the FOLLOWING
    row's number — which is exactly the row whose span contains it.

    Normative rather than heuristic: labels are the one record field the PDF
    gate cannot check, so a wrong binding here would cache silently.
    """
    body = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{align}\n a &= b \\\\\n \\label{eq:between}\n c &= d\n"
        "\\end{align}\n\\end{document}\n"
    )
    sites = _scan(tmp_path, {"main.tex": body})
    assert [(s.number, s.label) for s in sites] == [("1", None), ("2", "eq:between")]


def test_a_label_containing_braces_is_read_whole(tmp_path: Path) -> None:
    r"""`\label{eq:a_{ij}}` is ordinary subscript notation. Reading the argument
    up to the first `}` truncates the key to `eq:a_{ij`, and a `label` query
    arriving with the name the author wrote would never match it. A `\tag`
    argument is read the same way.
    """
    body = (
        "\\documentclass{article}\n\\usepackage{amsmath}\n\\begin{document}\n"
        "\\begin{equation}\\label{eq:a_{ij}} x \\end{equation}\n"
        "\\begin{align}\n"
        "  y &= z \\label{eq:b_{kl}} \\\\\n"
        "  u &= v \\tag{$\\star_{1}$}\n"
        "\\end{align}\n\\end{document}\n"
    )
    sites = _scan(tmp_path, {"main.tex": body})
    assert [(s.number, s.label) for s in sites] == [
        ("1", "eq:a_{ij}"),
        ("2", "eq:b_{kl}"),
        ("$\\star_{1}$", None),
    ]


def test_a_label_on_an_unnumbered_row_is_dropped_not_reattached(
    tmp_path: Path,
) -> None:
    body = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{align}\n a &= b \\nonumber \\label{eq:nowhere} \\\\\n c &= d\n"
        "\\end{align}\n\\end{document}\n"
    )
    sites = _scan(tmp_path, {"main.tex": body})
    assert [(s.number, s.label) for s in sites] == [("1", None)]


# --- user aliases for environment delimiters -----------------------------------


def _alias(source: str) -> dict[str, tuple[bool, str, str]]:
    return {
        name: (alias.opens, alias.env, alias.star)
        for name, alias in _alias_table(source).items()
    }


@pytest.mark.parametrize(
    ("definition", "expected"),
    [
        ("\\def\\be{\\begin{equation}}", {"be": (True, "equation", "")}),
        ("\\def\\ee{\\end{equation}}", {"ee": (False, "equation", "")}),
        (
            "\\newcommand{\\beq}{\\begin{equation}}",
            {"beq": (True, "equation", "")},
        ),
        ("\\def \\beq { \\begin{equation}}", {"beq": (True, "equation", "")}),
        ("\\def\\bat{\\begin{alignat}{2}}", {"bat": (True, "alignat", "")}),
        ("\\def\\bes{\\begin{equation*}}", {"bes": (True, "equation", "*")}),
    ],
)
def test_a_body_that_is_exactly_one_delimiter_registers_an_alias(
    definition: str, expected: dict[str, tuple[bool, str, str]]
) -> None:
    r"""`\def\be{\begin{equation}}` and its kin are the corpus's most common way
    of writing displays. `alignat`'s column-count argument is part of the
    delimiter, and a starred body registers its star so the environment keeps
    the starred numbering rules."""
    assert _alias(definition) == expected


@pytest.mark.parametrize(
    "definition",
    [
        "\\def\\bel{\\begin{equation}\\label{x}}",
        "\\def\\ben{\\begin{equation}\\nonumber}",
        "\\def\\bt{text\\begin{equation}}",
        "\\newcommand{\\bea}[1]{\\begin{eqnarray} #1}",
        "\\def\\bex#1{\\begin{equation}#1}",
    ],
)
def test_a_body_carrying_anything_else_registers_nothing(definition: str) -> None:
    """The body must be the delimiter and nothing besides. A macro that wraps a
    display in further markup, or takes an argument, is doing something the
    scanner does not model, and guessing at it would mispredict."""
    assert _alias(definition) == {}


def test_alias_expansion_is_one_level_only() -> None:
    r"""`\def\bb{\be}` names another alias rather than a literal `\begin`, so it
    registers nothing and no chain is ever followed."""
    source = "\\def\\be{\\begin{equation}}\n\\def\\bb{\\be}\n"
    assert _alias(source) == {"be": (True, "equation", "")}


def test_aliased_displays_are_counted_like_written_out_ones(
    tmp_path: Path,
) -> None:
    r"""Compile-verified: this document prints `(1) (2) (3) (4)`, and its aux
    file binds `eq:one` to 1. To a scanner reading only literal `\begin`, the
    same paper has no numbered equations at all."""
    body = (
        "\\documentclass{article}\n\\usepackage{amsmath}\n"
        "\\def\\be{\\begin{equation}}\n"
        "\\def\\ee{\\end{equation}}\n"
        "\\def\\bea{\\begin{eqnarray}}\n"
        "\\def\\eea{\\end{eqnarray}}\n"
        "\\begin{document}\n"
        "\\be\n  a = 1 \\label{eq:one}\n\\ee\n"
        "\\bea\n  b &=& 2 \\\\\n  c &=& 3\n\\eea\n"
        "\\be\n  d = 4\n\\ee\n"
        "\\end{document}\n"
    )
    sites = _scan(tmp_path, {"main.tex": body})
    assert [(s.number, s.line, s.label) for s in sites] == [
        ("1", 8, "eq:one"),
        ("2", 12, None),
        ("3", 13, None),
        ("4", 15, None),
    ]


def test_an_aliased_environment_closes_at_its_closer_alias(
    tmp_path: Path,
) -> None:
    r"""A source opening displays with `\be` closes them with `\ee`. Reading
    past that to some later literal `\end{equation}` would swallow every display
    in between into one body — the two `\bea` rows would vanish."""
    body = (
        "\\documentclass{article}\n\\usepackage{amsmath}\n"
        "\\def\\be{\\begin{equation}}\n"
        "\\def\\ee{\\end{equation}}\n"
        "\\begin{document}\n"
        "\\be a = 1 \\ee\n"
        "\\be b = 2 \\ee\n"
        "\\begin{equation} c = 3 \\end{equation}\n"
        "\\end{document}\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1", "2", "3"]


def test_many_displays_each_keep_their_own_line_and_closer(
    tmp_path: Path,
) -> None:
    r"""Delimiters and lines are indexed once per file and looked up by
    bisection, so every display after the first is found rather than scanned
    for. Each of these closes at its own `\ee` and reports the line it is
    written on, however deep into the file it sits."""
    header = [
        "\\documentclass{article}",
        "\\def\\be{\\begin{equation}}",
        "\\def\\ee{\\end{equation}}",
        "\\begin{document}",
    ]
    lines = list(header)
    expected: list[tuple[str, int]] = []
    for index in range(40):
        expected.append((str(index + 1), len(lines) + 1))
        lines += [f"\\be x_{{{index}}} = {index} \\ee", "Intervening prose."]
    lines.append("\\end{document}")
    sites = _scan(tmp_path, {"main.tex": "\n".join(lines) + "\n"})
    assert [(site.number, site.line) for site in sites] == expected


def test_a_starred_alias_keeps_the_starred_numbering_rules(
    tmp_path: Path,
) -> None:
    """Compile-verified: `(1) (Q) (2)` — the starred displays number nothing,
    but the one carrying a `\\tag` still prints it."""
    body = (
        "\\documentclass{article}\n\\usepackage{amsmath}\n"
        "\\def\\bes{\\begin{equation*}}\n"
        "\\def\\ees{\\end{equation*}}\n"
        "\\def\\be{\\begin{equation}}\n"
        "\\def\\ee{\\end{equation}}\n"
        "\\begin{document}\n"
        "\\be a = 1 \\ee\n"
        "\\bes b = 2 \\ees\n"
        "\\bes c = 3 \\tag{Q} \\ees\n"
        "\\be d = 4 \\ee\n"
        "\\end{document}\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1", "Q", "2"]


def test_an_alias_for_an_unnumbered_environment_contributes_nothing(
    tmp_path: Path,
) -> None:
    r"""`\def\ba{\begin{array}}` registers as an alias like any other, and then
    simply never matches a numbered environment. Corpus evidence that the
    binding must be per-source: one paper's `\ba` is `array`, another's is
    `eqnarray`."""
    body = (
        "\\documentclass{article}\n\\usepackage{amsmath}\n"
        "\\def\\ba{\\begin{array}}\n"
        "\\def\\ea{\\end{array}}\n"
        "\\begin{document}\n"
        "\\begin{equation} \\left( \\ba{cc} a & b \\ea \\right) \\end{equation}\n"
        "\\end{document}\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1"]


def test_a_theequation_redefinition_is_still_not_an_alias(tmp_path: Path) -> None:
    r"""Alias extraction reads definition bodies, which is exactly what the
    scheme rules must keep seeing: a `\theequation` redefinition is not a
    delimiter, registers no alias, and still declares the numbering scheme."""
    assert _alias("\\def\\theequation{\\thesection.\\arabic{equation}}") == {}
    body = (
        "\\documentclass{article}\n"
        "\\def\\be{\\begin{equation}}\n"
        "\\def\\ee{\\end{equation}}\n"
        "\\def\\theequation{\\thesection.\\arabic{equation}}\n"
        "\\begin{document}\n\\section{One}\n"
        "\\be a \\ee\n\\end{document}\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1.1"]


def test_aliases_defined_in_one_file_reach_displays_in_another(
    tmp_path: Path,
) -> None:
    """Papers routinely keep their macro definitions in one file and their
    displays in another, so the table accumulates across the `\\input` chain."""
    files = {
        "main.tex": (
            "\\documentclass{article}\n\\usepackage{amsmath}\n"
            "\\input{macros}\n\\begin{document}\n"
            "\\input{body}\n\\end{document}\n"
        ),
        "macros.tex": "\\def\\be{\\begin{equation}}\n\\def\\ee{\\end{equation}}\n",
        "body.tex": "\\be a = 1 \\ee\n\\be b = 2 \\ee\n",
    }
    sites = _scan(tmp_path, files)
    assert [(s.number, s.file, s.line) for s in sites] == [
        ("1", "body.tex", 1),
        ("2", "body.tex", 2),
    ]


def test_a_longer_alias_name_is_not_read_as_a_shorter_one(
    tmp_path: Path,
) -> None:
    r"""Control-sequence names run to the first non-letter, so `\beqa` is its
    own macro and never a use of `\beq`."""
    body = (
        "\\documentclass{article}\n\\usepackage{amsmath}\n"
        "\\def\\beq{\\begin{equation}}\n"
        "\\def\\eeq{\\end{equation}}\n"
        "\\def\\beqa{\\begin{eqnarray}}\n"
        "\\def\\eeqa{\\end{eqnarray}}\n"
        "\\begin{document}\n"
        "\\beqa a &=& b \\\\ c &=& d \\eeqa\n"
        "\\beq e = f \\eeq\n"
        "\\end{document}\n"
    )
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1", "2", "3"]


# --- both vocabularies in one paper --------------------------------------------


def test_sites_of_every_kind_arrive_in_source_order(tmp_path: Path) -> None:
    """One pass over merged offsets, so the emitted order is source order
    whichever idiom each site uses — which is what makes the sequence monotone
    and the gate's positional comparison meaningful."""
    body = (
        "\\newsec{One}\n"
        "\\eqn\\first{ a }\n"
        "$$ b \\eqno(1.5) $$\n"
        "\\eqn\\third{ c }\n"
    )
    # A literal `\eqno` prints its own tag without touching harvmac's counter,
    # so the following `\eqn` resumes from where the macro sites left off.
    # Compile-verified.
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1.1", "1.5", "1.2"]


def test_a_literal_tag_does_not_advance_the_harvmac_counter(
    tmp_path: Path,
) -> None:
    """Compile-verified: `\\eqn`, then a literal `(1.2)`, then `\\eqn` prints
    `(1.1) (1.2) (1.2)`. The literal tag is typeset material, not a counter
    operation, so the macro sites number as if it were not there.

    A paper written this way prints a duplicate, which the gate refuses by the
    duplicate-tag rule — the honest answer, since no site-to-number pairing is
    well defined. The scanner reproduces the paper rather than repairing it.
    """
    body = "\\newsec{One}\n\\eqn\\a{ x }\n$$ y \\eqno(1.2) $$\n\\eqn\\b{ z }\n"
    assert _numbers(_scan(tmp_path, {"main.tex": body})) == ["1.1", "1.2", "1.2"]


def test_zero_sites_is_not_an_error(tmp_path: Path) -> None:
    """A paper with no numbered equations scans to nothing; the gate, not the
    scanner, decides whether that is honest or a scheme it failed to read."""
    assert _scan(tmp_path, {"main.tex": "Just prose.\n"}) == []
