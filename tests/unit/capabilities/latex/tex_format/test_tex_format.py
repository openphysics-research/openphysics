"""``classify_source`` — which TeX format a source is written in.

One decision shared by everything that picks a format-specific mechanism. The
rule is asymmetric on purpose: any LaTeX evidence wins outright, because a
document carrying `\\documentclass` is a LaTeX document whatever else it also
contains and the existing LaTeX machinery is the one that handles it. Only in
the absence of LaTeX evidence does plain-TeX evidence decide, and neither is
``unknown`` rather than a guess.
"""

from __future__ import annotations

from openphysics.capabilities.latex.tex_format import (
    LATEX,
    PLAIN_TEX,
    UNKNOWN,
    classify_source,
    strip_comments,
)


def test_documentclass_is_latex() -> None:
    assert classify_source("\\documentclass{article}\n") == LATEX


def test_documentstyle_is_latex() -> None:
    """LaTeX 2.09 is old but genuine LaTeX; it routes to the existing path.

    Corpus evidence: hep-th/9411028 (Polchinski, *What is string theory?*) is a
    `\\documentstyle[12pt]{article}` paper.
    """
    assert classify_source("\\documentstyle[12pt]{article}\n") == LATEX


def test_begin_document_alone_is_latex() -> None:
    assert classify_source("\\begin{document}\nhi\n\\end{document}\n") == LATEX


def test_magnification_is_plain_tex() -> None:
    assert classify_source("\\magnification=1200\n$$a=b$$\n\\bye\n") == PLAIN_TEX


def test_input_harvmac_is_plain_tex() -> None:
    assert classify_source("\\input harvmac\n\\Title{}{T}\n") == PLAIN_TEX


def test_input_phyzzx_is_plain_tex() -> None:
    assert classify_source("\\input phyzzx\n\\titlepage\n") == PLAIN_TEX


def test_bare_eqno_is_plain_tex() -> None:
    """TeX's own display-number primitive; LaTeX papers do not write it."""
    assert classify_source("$$ a = b \\eqno(1) $$\n") == PLAIN_TEX


def test_harvmac_loaded_but_numbered_literally_is_still_plain_tex() -> None:
    """A package-load is not a numbering idiom.

    Erdmenger:1996yc loads harvmac and numbers its displays with literal
    `\\eqno`. The classifier deliberately does not tell the two apart: the
    adapters recognize every site kind in source order, so nothing downstream
    needs the distinction.
    """
    source = "\\input harvmac\n\\Title{}{T}\n$$ a = b \\eqno(1.1) $$\n"
    assert classify_source(source) == PLAIN_TEX


def test_latex_evidence_wins_over_plain_evidence() -> None:
    """A LaTeX paper that also writes a bare `\\eqno` is still a LaTeX paper."""
    source = "\\documentclass{article}\n\\begin{document}\n$$a\\eqno(1)$$\n"
    assert classify_source(source) == LATEX


def test_neither_kind_of_evidence_is_unknown() -> None:
    assert classify_source("Just some prose with $inline$ math.\n") == UNKNOWN


def test_empty_source_is_unknown() -> None:
    assert classify_source("") == UNKNOWN


def test_commented_out_evidence_does_not_count() -> None:
    """The classification runs on comment-stripped text, so a `\\documentclass`
    mentioned in a comment cannot make a plain-TeX paper read as LaTeX."""
    source = "% \\documentclass{article} -- what this would be in LaTeX\n" \
             "\\magnification=1200\n\\bye\n"
    assert classify_source(source) == PLAIN_TEX


def test_escaped_percent_does_not_open_a_comment() -> None:
    """`\\%` is a literal percent sign, not a comment opener."""
    assert strip_comments(r"100\% sure \documentclass{a}") == r"100\% sure \documentclass{a}"


def test_strip_comments_preserves_line_count() -> None:
    """Line numbers are computed over the stripped text, so stripping must not
    delete a newline — the scanner's `(file, line)` depends on it."""
    text = "a % tail\nb\n% whole line\nc\n"
    assert strip_comments(text).count("\n") == text.count("\n")
