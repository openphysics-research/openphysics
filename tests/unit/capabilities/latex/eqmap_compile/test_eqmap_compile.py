"""Hermetic compile test for the equation-number probe.

Gated only on a local `pdflatex` (no `--live`, no network): it compiles a tiny
checked-in fixture paper through the real ``_build`` and asserts the eqmap
carries **original-source lines** and the **real source filename** (with its
`.tex` extension). This is the check the v2 constant-subtraction fix silently
failed — it reported `FILE=<jobname>` (no `.tex`) and drifted lines — and it
only surfaced under the `--live` network test, so it never ran in the default
suite. This test runs on any dev machine with LaTeX.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from openphysics.capabilities.literature.latex import _build


def _pdflatex() -> str | None:
    return shutil.which("pdflatex")


pytestmark = pytest.mark.skipif(
    _pdflatex() is None, reason="requires a local pdflatex (no network needed)"
)


# A self-contained two-file paper with equations on known source lines.
_MAIN = """\\documentclass{article}
\\usepackage{amsmath}
\\begin{document}
Intro.
\\begin{equation}
A = 1
\\end{equation}
\\input{sub}
\\end{document}
"""
# `\begin{equation}` is source line 5 (1-indexed) in _MAIN.
_MAIN_EQ_LINE = 5

_SUB = """Sub intro.
\\begin{equation}
B = 2
\\end{equation}
"""
# `\begin{equation}` is source line 2 in _SUB.
_SUB_EQ_LINE = 2


@pytest.fixture
def source_dir(tmp_path: Path) -> Path:
    d = tmp_path / "source"
    d.mkdir()
    (d / "main.tex").write_text(_MAIN, encoding="utf-8")
    (d / "sub.tex").write_text(_SUB, encoding="utf-8")
    return d


def test_build_reports_real_filenames_and_original_lines(source_dir: Path) -> None:
    records, ok, _missing, _missing_source, _stop = _build(source_dir, "main.tex", [_pdflatex()])
    assert ok, "compile should succeed on a self-contained fixture"
    assert records, "the probe must index the fixture's numbered equations"

    by_file: dict[str, list[int]] = {}
    for r in records:
        by_file.setdefault(r.file, []).append(r.line)

    # The v2 bug: FILE was the extensionless jobname 'main'. With the wrapper
    # compile + currfile, FILE carries the real source filename.
    assert "main.tex" in by_file, (
        f"main-file equation not attributed to 'main.tex'; FILE values: "
        f"{sorted(by_file)}. Probe is reporting the jobname (currfile absent?)."
    )
    assert "sub.tex" in by_file, f"sub-file not attributed; FILE values: {sorted(by_file)}"

    # Lines are the true original-source lines — no injected-preamble drift.
    assert _MAIN_EQ_LINE in by_file["main.tex"], (
        f"main equation reported lines {by_file['main.tex']}, expected {_MAIN_EQ_LINE}"
    )
    assert _SUB_EQ_LINE in by_file["sub.tex"], (
        f"sub equation reported lines {by_file['sub.tex']}, expected {_SUB_EQ_LINE}"
    )


def test_build_does_not_rewrite_source(source_dir: Path) -> None:
    # The wrapper compile reads the source verbatim; the on-disk fixture is
    # untouched (the copy happens in a temp dir).
    _build(source_dir, "main.tex", [_pdflatex()])
    assert (source_dir / "main.tex").read_text(encoding="utf-8") == _MAIN


def test_build_subdir_main_tex_resolves_sibling_input(tmp_path: Path) -> None:
    """Main tex in a subdirectory `\\input`ing a bare-name sibling must
    compile — TEXINPUTS carries the main tex's dir so the sibling resolves."""
    d = tmp_path / "source" / "paperdir"
    d.mkdir(parents=True)
    (d / "main.tex").write_text(
        "\\documentclass{article}\n\\usepackage{amsmath}\n"
        "\\begin{document}\n\\input{helper}\n\\end{document}\n",
        encoding="utf-8",
    )
    (d / "helper.tex").write_text(
        "\\begin{equation}\nA = 1\n\\end{equation}\n", encoding="utf-8"
    )
    records, ok, _missing, _missing_source, _stop = _build(tmp_path / "source", "paperdir/main.tex", [_pdflatex()])
    assert ok, "subdir main tex with a sibling \\input should compile"
    assert records, "the sibling's equation must be indexed"
    assert any("helper.tex" in r.file for r in records), (
        f"sibling equation not attributed to helper.tex; FILE values: "
        f"{sorted({r.file for r in records})}"
    )
