"""A compile probe whose TeX run stopped before the end of the document.

``-interaction=nonstopmode`` exits non-zero on any error, including the
harmless ones a run completes past, so the exit code says nothing about where
the run ended. TeX's own stop phrases do. A run that stopped early indexed
everything before the stop; the map is kept, stamped with its horizon, and
every read of it says so.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from openphysics.capabilities.literature.latex import (
    EXTRACT_PDF_ADVICE,
    INDEX_METHOD_LATEX_PROBE,
    CompileStop,
    IndexMeta,
    _build,
    _compile_stop,
    _diagnose,
    _load_cache,
    _save_cache,
)

_STOPPED_LOG = """\
LaTeX Warning: Reference `feb6-2' on page 20 undefined on input line 977.

! Missing $ inserted.
<inserted text>
                $
l.983
! Extra }, or forgotten $.
l.985 \\vspace
(That makes 100 errors; please try again.)
"""

_COMPLETED_LOG = """\
! Undefined control sequence.
l.12 \\foo
Output written on main.pdf (20 pages).
"""


def test_compile_stop_reads_the_error_cap_and_the_last_input_line() -> None:
    assert _compile_stop(_STOPPED_LOG) == CompileStop(
        reason="TeX stopped after 100 errors", line=985
    )


def test_compile_stop_is_none_for_a_run_that_completed_past_its_errors() -> None:
    assert _compile_stop(_COMPLETED_LOG) is None


def test_compile_stop_names_an_emergency_stop_and_a_fatal_error() -> None:
    assert _compile_stop("l.40 \\x\n! Emergency stop.\n") == CompileStop(
        reason="TeX emergency stop", line=40
    )
    assert _compile_stop("!  ==> Fatal error occurred, no output PDF file produced!") == CompileStop(
        reason="fatal TeX error", line=None
    )


def test_build_keeps_the_records_before_the_stop_and_reports_the_horizon(
    tmp_path: Path, monkeypatch,
) -> None:
    """The Campiglia:2019wxe shape: 131 equations logged, then the 100-error cap
    at l.985, pdflatex exits 1. The map is accepted with its horizon rather
    than refused, and rather than served as complete."""
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.tex").write_text("\\documentclass{article}\\begin{document}x\\end{document}")

    def fake_run(cmd, *, cwd, **kwargs):
        work = Path(cwd)
        (work / "main.eqmap").write_text(
            "NUM=1.1 FILE=main.tex LINE=89\nNUM=5.59 FILE=main.tex LINE=979\n"
        )
        (work / "main.aux").write_text("\\newlabel{ss-log}{{1.1}{1}}\n")
        (work / "main.log").write_text(_STOPPED_LOG)
        return subprocess.CompletedProcess(cmd, 1, b"", b"")

    monkeypatch.setattr(subprocess, "run", fake_run)

    records, ok, missing, missing_source, stop = _build(source, "main.tex", ["/usr/bin/pdflatex"])

    assert ok is True
    assert [r.number for r in records] == ["1.1", "5.59"]
    assert records[0].label == "ss-log"
    assert missing == [] and missing_source == []
    assert stop == CompileStop(reason="TeX stopped after 100 errors", line=985)


def test_build_reports_no_stop_for_a_run_that_completed(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.tex").write_text("x")

    def fake_run(cmd, *, cwd, **kwargs):
        work = Path(cwd)
        (work / "main.eqmap").write_text("NUM=1.1 FILE=main.tex LINE=89\n")
        (work / "main.aux").write_text("")
        (work / "main.log").write_text(_COMPLETED_LOG)
        return subprocess.CompletedProcess(cmd, 1, b"", b"")

    monkeypatch.setattr(subprocess, "run", fake_run)

    _records, ok, _missing, _missing_source, stop = _build(source, "main.tex", ["/usr/bin/pdflatex"])
    assert ok is True
    assert stop is None


def test_the_horizon_survives_the_cache_round_trip(tmp_path: Path) -> None:
    meta = IndexMeta(
        adapter=INDEX_METHOD_LATEX_PROBE,
        verified=False,
        compiled=True,
        stopped_at_line=985,
        stop_reason="TeX stopped after 100 errors",
    )
    cache = tmp_path / ".eqmap.json"
    _save_cache(cache, [], source_hash="abc", meta=meta)

    written = json.loads(cache.read_text())["metadata"]
    assert written["stopped_at_line"] == 985
    assert written["stop_reason"] == "TeX stopped after 100 errors"

    _records, loaded = _load_cache(cache)
    assert loaded.partial is True
    assert loaded.stopped_at_line == 985
    assert loaded.stop_reason == "TeX stopped after 100 errors"
    assert loaded.horizon() == (
        "the compile stopped at input line 985 (TeX stopped after 100 errors)"
    )


def test_a_complete_map_is_not_partial(tmp_path: Path) -> None:
    meta = IndexMeta(adapter=INDEX_METHOD_LATEX_PROBE, verified=False, compiled=True)
    cache = tmp_path / ".eqmap.json"
    _save_cache(cache, [], source_hash="abc", meta=meta)
    _records, loaded = _load_cache(cache)
    assert loaded.partial is False
    assert loaded.stopped_at_line is None


def test_diagnose_states_the_horizon_on_a_partial_map() -> None:
    meta = IndexMeta(
        adapter=INDEX_METHOD_LATEX_PROBE,
        verified=False,
        compiled=False,
        stopped_at_line=985,
        stop_reason="TeX stopped after 100 errors",
    )
    warnings = _diagnose([], main_tex="main.tex", meta=meta)
    partial = [w for w in warnings if w.startswith("This map is partial")]
    assert len(partial) == 1
    assert "input line 985" in partial[0]
    assert "not indexed" in partial[0]
    assert EXTRACT_PDF_ADVICE in partial[0]

    whole = IndexMeta(adapter=INDEX_METHOD_LATEX_PROBE, verified=False, compiled=False)
    assert not [w for w in _diagnose([], main_tex="main.tex", meta=whole) if "partial" in w]
