"""The compile-failure diagnostic names the missing TeX file(s).

A bare "LaTeX returned non-zero" sends the reader hunting through the paper's
own macros for a fault that is actually an incomplete local TeX install — the
misdiagnosis this extraction exists to prevent. Pure unit test over log text:
no pdflatex needed, so it runs in the default suite.

Two disjoint buckets, because the remedies are opposites: ``_missing_files``
names TeX-installation files (install the package), ``_missing_source_files``
names the paper's own files (the e-print tarball is incomplete — no install
fixes it).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.capabilities.literature import latex as lit_latex
from openphysics.capabilities.literature.latex import (
    LatexError,
    _load_or_build,
    _missing_files,
    _missing_source_files,
)


# Real pdflatex output: the paper's style file `\usepackage{feynmp}` against a
# TeX install without the feynmf bundle.
_LATEX_NOT_FOUND = r"""
! LaTeX Error: File `feynmp.sty' not found.

Type X to quit or <RETURN> to proceed,
l.37 \usepackage
                {feynmp}
! Emergency stop.
"""

# textgreek phrases its own missing-file error differently — it does not use
# LaTeX's `File ... not found` form, so a regex keyed only on that misses it.
_PACKAGE_CANNOT_FIND = r"""
! Package textgreek Error: Cannot find the file lgrenc.def.

See the textgreek package documentation for explanation.
l.39 ....  Maybe it comes with the babel package.}}
! LaTeX Error: File `jheppub.sty' not found.

l.54 ^^M
"""


def test_extracts_latex_file_not_found() -> None:
    assert _missing_files(_LATEX_NOT_FOUND) == ["feynmp.sty"]


def test_extracts_package_cannot_find_the_file_variant() -> None:
    """Both phrasings, in log order, from one compile."""
    assert _missing_files(_PACKAGE_CANNOT_FIND) == ["lgrenc.def", "jheppub.sty"]


def test_no_missing_files_on_a_clean_log() -> None:
    assert _missing_files("This is pdfTeX\nOutput written on main.pdf (3 pages).\n") == []


def test_unrelated_errors_do_not_produce_names() -> None:
    """A genuine source error must not be reported as a missing package."""
    log = "! Undefined control sequence.\nl.12 \\badmacro\n"
    assert _missing_files(log) == []


def test_extracts_a_name_tex_wrapped_across_lines() -> None:
    """TeX hard-wraps at `max_print_line` (79) with no continuation marker, mid-token.

    Without unwrapping, a long package name is invisible to a single-line regex and
    the diagnostic degrades silently to the bare "returned non-zero" it replaces.
    """
    name = "averyveryverylongpackagenamethatexceedsthelimit.sty"
    full = f"! LaTeX Error: File `{name}' not found."
    wrapped = "\n".join(full[i : i + 79] for i in range(0, len(full), 79))
    assert "\n" in wrapped, "fixture must actually wrap"
    assert _missing_files(wrapped) == [name]


def test_unwrapping_does_not_disturb_ordinary_logs() -> None:
    """A line shorter than the wrap width ended naturally; leave it alone."""
    assert _missing_files(_LATEX_NOT_FOUND) == ["feynmp.sty"]
    assert _missing_files(_PACKAGE_CANNOT_FIND) == ["lgrenc.def", "jheppub.sty"]


def test_missing_figure_is_not_reported_as_a_missing_package() -> None:
    """A missing figure is a fault in the paper's tarball, not the TeX install.

    Real pdftex.def output. Reporting it as a missing package inverts the
    diagnosis: no package supplies the author's figure, so "install the package"
    is advice that cannot work — the misdiagnosis this extraction exists to end.
    """
    log = "! Package pdftex.def Error: File `nosuch.pdf' not found: using draft setting."
    assert _missing_files(log) == []


def test_covers_language_and_bibliography_data_files() -> None:
    """`.ldf`/`.mld`/`.dbx` are the same class as the `lgrenc.def` that motivated
    this check — babel/biblatex components from `texlive-lang*`, not paper assets.
    A `\\usepackage[french]{babel}` against a thin install lands here."""
    for name in ("nosuchlang.ldf", "frenchb.mld", "biblatex-foo.dbx"):
        assert _missing_files(f"! LaTeX Error: File `{name}' not found.") == [name]


def test_missing_input_tex_is_not_reported_as_a_missing_package() -> None:
    """A broken `\\input` is likewise a paper-side fault, not an install gap."""
    assert _missing_files("! LaTeX Error: File `nosuchfile.tex' not found.") == []


def test_capture_stops_at_the_filename_not_trailing_punctuation() -> None:
    """`Cannot find the file X` continues into prose; the name must not absorb it."""
    assert _missing_files("! Package foo Error: Cannot find the file bar.def, hmm") == ["bar.def"]


def test_reports_every_missing_file_in_the_log() -> None:
    """`-halt-on-error=0` means the compile continues, so one log carries several.

    pdflatex emits one `! ... not found.` per error, each on its own line — the
    real shape, rather than several names crammed onto one line.
    """
    log = (
        "! LaTeX Error: File `a.sty' not found.\n"
        "l.10 \\usepackage{a}\n"
        "! LaTeX Error: File `b.cls' not found.\n"
        "l.20 \\documentclass{b}\n"
    )
    assert _missing_files(log) == ["a.sty", "b.cls"]


def test_names_are_deduplicated_preserving_order() -> None:
    """pdflatex is run twice, so each missing file appears once per pass."""
    doubled = _LATEX_NOT_FOUND + _LATEX_NOT_FOUND
    assert _missing_files(doubled) == ["feynmp.sty"]


# --- The paper's own missing files ------------------------------------------


def test_missing_input_sub_file_is_a_source_file() -> None:
    """`\\input{sections/intro}` on a file the tarball never shipped. LaTeX
    supplies the default extension, so the name arrives as `.tex`."""
    log = (
        "! LaTeX Error: File `sections/intro.tex' not found.\n"
        "l.42 \\input{sections/intro}\n"
    )
    assert _missing_source_files(log) == ["sections/intro.tex"]
    assert _missing_files(log) == []


def test_extensionless_input_target_is_captured() -> None:
    """TeX's own primitive (`\\input mydefs`, the plain-TeX/harvmac spelling)
    reports the name with no extension at all — the form an extension-anchored
    regex cannot see, which is how this case degraded to "returned non-zero"."""
    log = "! I can't find file `mydefs'.\nl.3 \\input mydefs\n"
    assert _missing_source_files(log) == ["mydefs"]
    assert _missing_files(log) == []


def test_missing_figure_is_a_source_file_not_an_install_file() -> None:
    log = "! Package pdftex.def Error: File `figs/plot.pdf' not found: using draft setting."
    assert _missing_source_files(log) == ["figs/plot.pdf"]
    assert _missing_files(log) == []


def test_install_files_are_excluded_from_the_source_bucket() -> None:
    """The two buckets are disjoint: a `.sty`/`.def` never reads as a tarball gap."""
    assert _missing_source_files(_LATEX_NOT_FOUND) == []
    assert _missing_source_files(_PACKAGE_CANNOT_FIND) == []


def test_a_mixed_log_splits_across_the_two_buckets() -> None:
    log = (
        "! LaTeX Error: File `jheppub.sty' not found.\n"
        "l.1 \\documentclass{article}\n"
        "! LaTeX Error: File `appendix.tex' not found.\n"
        "l.90 \\input{appendix}\n"
    )
    assert _missing_files(log) == ["jheppub.sty"]
    assert _missing_source_files(log) == ["appendix.tex"]


def test_clean_log_yields_no_source_files() -> None:
    assert _missing_source_files("Output written on main.pdf (3 pages).\n") == []
    assert _missing_source_files("! Undefined control sequence.\nl.12 \\bad\n") == []


# --- What `_build` returns ---------------------------------------------------

# Verbatim from a real `pdflatex -interaction=nonstopmode -halt-on-error=0
# -draftmode` run on a paper whose `\input{sections/intro}` is not in the tree.
_REAL_MISSING_INPUT_LOG = r"""LaTeX Font Info:    Checking defaults for U/cmr/m/n on input line 3.
LaTeX Font Info:    ... okay on input line 3.

! LaTeX Error: File `sections/intro.tex' not found.

Type X to quit or <RETURN> to proceed,
or enter new name. (Default extension: tex)

Enter file name:
! Emergency stop.
<read *>

l.5 \input{sections/intro}
                          ^^M
*** (cannot \read from terminal in nonstop modes)

Here is how much of TeX's memory you used:
 1130 strings out of 467538
"""


def test_build_reads_the_missing_source_files_out_of_the_compile_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_build``'s fourth element is parsed from the log it just produced.

    The log lives in the temp work tree and is deleted with it, so the names
    have to be extracted inside ``_build`` — a caller cannot go back for them.
    The engine is stubbed (the log is a captured one); the parse under test is
    the real one.
    """
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    (source_dir / "main.tex").write_text(
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "\\input{sections/intro}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )

    runs: list[Path] = []

    class _Completed:
        returncode = 1

    def _fake_run(cmd, cwd=None, **kwargs):  # type: ignore[no-untyped-def]
        work = Path(cwd)
        runs.append(work)
        # pdflatex writes `<jobname>.log` beside the sources it was run on.
        (work / "main.log").write_text(_REAL_MISSING_INPUT_LOG, encoding="utf-8")
        return _Completed()

    monkeypatch.setattr(lit_latex.subprocess, "run", _fake_run)

    records, ok, missing, missing_source, _stop = lit_latex._build(
        source_dir, "main.tex", ["/usr/bin/pdflatex"]
    )

    assert missing_source == ["sections/intro.tex"]
    assert missing == []  # the paper's own file is not an install gap
    assert records == []
    assert ok is False
    assert runs  # the log came from a compile, not from the fixture directly
    # The work tree the log was read from is gone by now.
    assert not runs[-1].exists()


# --- The message the resolver raises ----------------------------------------


def _failing_build(missing: list[str], missing_source: list[str]):
    def _build(source_dir, main_tex, latex_argv):  # type: ignore[no-untyped-def]
        return [], False, missing, missing_source, None

    return _build


def _raise_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing, missing_source
) -> str:
    source_dir = tmp_path / "source"
    source_dir.mkdir(exist_ok=True)
    # A LaTeX document, so the routing reaches the compile probe: the source
    # scan runs first for every paper and only a LaTeX-classified refusal falls
    # through to here.
    (source_dir / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n\\input{gone}\n\\end{document}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        lit_latex, "_build", _failing_build(missing, missing_source)
    )
    with pytest.raises(LatexError) as excinfo:
        _load_or_build(
            source_dir=source_dir,
            main_tex="main.tex",
            cache_path=tmp_path / ".eqmap.json",
            pdf_path=tmp_path / "paper.pdf",  # absent: the scan cannot verify
            latex_argv=[__file__],  # any existing file passes the executable check
            paper_key="Test:2026",
        )
    return str(excinfo.value)


def test_incomplete_archive_message_rules_out_a_local_install_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No package supplies the author's own file, so the message must not send
    the reader to install one — the inverted diagnosis this replaces."""
    message = _raise_for(tmp_path, monkeypatch, [], ["appendix.tex"])

    assert "appendix.tex" in message
    assert "incomplete" in message
    assert "extract_pdf_text" in message
    assert "no package installation" in message.lower()
    # The install remedy the sibling branch gives is *absent*, not merely
    # accompanied by a disclaimer: no package supplies the author's own file.
    install_remedy = _raise_for(tmp_path, monkeypatch, ["feynmp.sty"], [])
    assert "install the missing package" in install_remedy.lower()
    assert "install the missing package" not in message.lower()
    assert "TeX Live" in install_remedy
    assert "TeX Live" not in message
    assert "retry" not in message.lower()


def test_missing_install_package_keeps_the_install_remedy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When both buckets are non-empty the install gap is reported: it is the
    one the reader can act on locally."""
    message = _raise_for(tmp_path, monkeypatch, ["feynmp.sty"], ["appendix.tex"])

    assert "feynmp.sty" in message
    assert "TeX Live" in message


def test_bare_non_zero_remains_when_nothing_was_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    message = _raise_for(tmp_path, monkeypatch, [], [])

    assert "returned non-zero" in message
