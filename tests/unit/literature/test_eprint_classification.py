"""A single-file e-print is named ``main.tex`` whenever its bytes are TeX.

The name decides whether the paper ever gets an equation index: ``find_main_tex``
globs ``*.tex``, so a payload written as ``main.txt`` reaches the catalog with a
NULL ``main_tex`` and ``lit.resolve_equation`` has nothing to compile. Keying the
decision on ``\\documentclass`` / ``\\begin{document}`` alone misfiles every
plain-TeX and harvmac paper — neither macro appears in one.

Pure unit tests over bytes: no network, no LaTeX.
"""

from __future__ import annotations

import gzip
from pathlib import Path

from openphysics.capabilities.literature.arxiv import (
    _extract_eprint,
    find_main_tex,
    looks_like_tex,
)


_HARVMAC = (
    b"\\input harvmac\n"
    b"\\Title{\\vbox{\\baselineskip12pt\\hbox{HUTP-91/A001}}}"
    b"{An Old Paper}\n"
    b"\\centerline{A. Author}\n"
    b"\\bigskip\n"
    b"We consider $\\phi^4$ theory.\n"
    b"\\eqn\\eone{ S = \\int d^4x \\, {\\cal L}. }\n"
    b"\\bye\n"
)

_PLAIN_TEX_NO_MARKERS = (
    b"\\magnification=1200\n"
    b"\\hsize=6.5truein\n"
    b"\\baselineskip=14pt\n"
    b"\\font\\bigrm=cmr10 scaled 1200\n"
    b"\\centerline{\\bigrm A Title}\n"
    b"\\medskip\n"
    b"\\noindent Some text with $\\alpha$ and \\hbox{a box}.\n"
    b"\\vfill\\eject\n"
)

_LATEX = b"\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n"


def test_latex_markers_still_classify_as_tex() -> None:
    assert looks_like_tex(_LATEX) is True
    assert looks_like_tex(b"\\documentstyle[12pt]{article}\n\\begin{document}\n") is True


def test_harvmac_style_plain_tex_is_tex() -> None:
    """No `\\documentclass`, no `\\begin{document}` — `\\input` and `\\bye` are
    the markers a plain-TeX paper actually carries."""
    assert looks_like_tex(_HARVMAC) is True


def test_plain_tex_without_any_marker_is_tex_by_control_sequence_density() -> None:
    """A `\\input`-less, `\\bye`-less preamble is still unmistakably TeX."""
    assert b"\\input" not in _PLAIN_TEX_NO_MARKERS
    assert b"\\bye" not in _PLAIN_TEX_NO_MARKERS
    assert looks_like_tex(_PLAIN_TEX_NO_MARKERS) is True


def test_prose_with_an_occasional_backslash_is_not_tex() -> None:
    prose = (
        b"This is a plain README describing the data files in this archive.\n"
        b"Paths are written with a backslash on Windows, e.g. data\\runs.\n"
    ) * 20
    assert looks_like_tex(prose) is False


def test_prose_naming_an_input_path_is_not_tex() -> None:
    """`\\input` is a marker as the control sequence, not as a substring: a README
    naming `data\\inputs\\run1` carries the bytes but none of the TeX."""
    prose = (
        b"README for the supplementary data archive accompanying this paper.\n"
        b"Each run directory holds the raw traces, the reduced spectra, and a\n"
        b"log of the fitting procedure behind the numbers quoted in the text.\n"
        b"Timings are wall-clock seconds on a single core. The archive was\n"
        b"assembled on Windows, so the paths below are written with backslashes.\n"
        b"Raw traces: data\\inputs\\run1\n"
    )
    assert b"\\input" in prose
    assert looks_like_tex(prose) is False


def test_input_as_a_control_sequence_is_still_a_marker() -> None:
    assert looks_like_tex(b"\\input harvmac\n\\centerline{A Title}\n") is True
    assert looks_like_tex(b"\\input{preamble}\nSome text.\n") is True


def test_binary_payload_is_not_tex() -> None:
    """A PDF-only submission: the bytes carry `\\` runs but are not source."""
    assert looks_like_tex(b"%PDF-1.5\n%\xc3\xa4\xc3\xbc\n1 0 obj\n") is False
    assert looks_like_tex(b"\x00\x01\x02" + b"\\alpha" * 50) is False


def test_empty_payload_is_not_tex() -> None:
    assert looks_like_tex(b"") is False
    assert looks_like_tex(b"   \n\n") is False


def test_gzipped_single_file_eprint_lands_as_main_tex(tmp_path: Path) -> None:
    """End of the chain: a plain-TeX e-print is extracted as `main.tex`, so
    `find_main_tex` sees it and the paper can be indexed."""
    _extract_eprint(gzip.compress(_HARVMAC), tmp_path)

    assert (tmp_path / "main.tex").is_file()
    assert not (tmp_path / "main.txt").exists()
    assert find_main_tex(tmp_path) == "main.tex"


def test_non_tex_single_file_eprint_still_lands_as_main_txt(tmp_path: Path) -> None:
    _extract_eprint(b"Just an accompanying note, no source here.\n", tmp_path)

    assert (tmp_path / "main.txt").is_file()
    assert find_main_tex(tmp_path) is None
