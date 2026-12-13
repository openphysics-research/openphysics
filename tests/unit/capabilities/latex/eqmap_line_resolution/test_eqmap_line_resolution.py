"""Single-line / range lookup over resolved equation records.

Records carry original-source `(file, line)` — the wrapper compile reads every
source file verbatim, so no offset correction is applied at this layer.
``_lookup`` matches a single line or an inclusive range against them.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.capabilities.literature.latex import (
    INDEX_METHOD_LATEX_PROBE,
    INDEX_METHOD_SOURCE_SCAN,
    EqRecord,
    IndexMeta,
    LatexError,
    _diagnose,
    _lookup,
)


def _records() -> list[EqRecord]:
    return [
        EqRecord(number="1", file="main.tex", line=10, label="eq:a"),
        EqRecord(number="2", file="main.tex", line=12, label="eq:b"),
        EqRecord(number="3", file="main.tex", line=20, label=None),
        EqRecord(number="4", file="sub.tex", line=12, label="eq:c"),
    ]


def test_lookup_by_label_returns_singleton() -> None:
    assert [r.number for r in _lookup(_records(), label="eq:b", file_line=None)] == ["2"]


def test_lookup_by_label_absent_returns_empty() -> None:
    assert _lookup(_records(), label="eq:missing", file_line=None) == []


def test_lookup_single_line_exact() -> None:
    got = _lookup(_records(), label=None, file_line="main.tex:12")
    assert [r.number for r in got] == ["2"]


def test_lookup_single_line_no_equation_there_is_empty() -> None:
    # Line 11 sits between two equations — a valid empty answer, no nearest-match.
    assert _lookup(_records(), label=None, file_line="main.tex:11") == []


def test_lookup_range_returns_all_in_span_source_order() -> None:
    got = _lookup(_records(), label=None, file_line="main.tex:10-20")
    assert [r.number for r in got] == ["1", "2", "3"]


def test_lookup_range_is_file_scoped() -> None:
    # sub.tex:12 must not leak into a main.tex range covering line 12.
    got = _lookup(_records(), label=None, file_line="main.tex:12-12")
    assert [r.number for r in got] == ["2"]


def test_lookup_range_empty_when_nothing_in_span() -> None:
    assert _lookup(_records(), label=None, file_line="main.tex:13-19") == []


def test_lookup_range_swaps_reversed_bounds() -> None:
    got = _lookup(_records(), label=None, file_line="main.tex:20-10")
    assert [r.number for r in got] == ["1", "2", "3"]


def test_lookup_range_by_basename() -> None:
    got = _lookup(_records(), label=None, file_line="./main.tex:10-12")
    assert [r.number for r in got] == ["1", "2"]


def test_lookup_rejects_missing_colon() -> None:
    with pytest.raises(LatexError):
        _lookup(_records(), label=None, file_line="main.tex")


def test_lookup_rejects_non_integer_line() -> None:
    with pytest.raises(LatexError):
        _lookup(_records(), label=None, file_line="main.tex:abc")


def test_lookup_rejects_non_integer_range() -> None:
    with pytest.raises(LatexError):
        _lookup(_records(), label=None, file_line="main.tex:10-x")


# --- currfile-absent degradation (records carry the extensionless jobname) ---


def _jobname_records() -> list[EqRecord]:
    # What the probe logs when `currfile` is unavailable: FILE is the jobname
    # stem for every file, no `.tex`.
    return [
        EqRecord(number="1", file="main", line=10, label="eq:a"),
        EqRecord(number="2", file="main", line=20, label=None),
    ]


def test_lookup_stem_fallback_resolves_jobname_records() -> None:
    # A query by the real filename must still hit a jobname-only record — the
    # single-file common case fails closed to the right answer, not a silent [].
    got = _lookup(_jobname_records(), label=None, file_line="main.tex:10")
    assert [r.number for r in got] == ["1"]


def test_lookup_stem_fallback_range() -> None:
    got = _lookup(_jobname_records(), label=None, file_line="main.tex:1-20")
    assert [r.number for r in got] == ["1", "2"]


def test_lookup_exact_path_wins_over_same_basename() -> None:
    # A directory-qualified query must not pull a same-basename file in another
    # dir: exact match wins, the basename/stem fallbacks stay dormant.
    recs = [
        EqRecord(number="1", file="chapters/intro.tex", line=5, label=None),
        EqRecord(number="2", file="appendix/intro.tex", line=5, label=None),
    ]
    got = _lookup(recs, label=None, file_line="chapters/intro.tex:5")
    assert [r.number for r in got] == ["1"]


def test_lookup_stem_fallback_only_when_no_tighter_match() -> None:
    # When a real filename record exists, a jobname-only record is NOT also
    # pulled — the tighter (basename) tier matches and the stem tier stays off.
    recs = [
        EqRecord(number="1", file="main.tex", line=5, label=None),
        EqRecord(number="2", file="main", line=5, label=None),  # stray jobname dup
    ]
    got = _lookup(recs, label=None, file_line="main.tex:5")
    assert [r.number for r in got] == ["1"]


# The closing-line/range note the LaTeX-probe branch states on every map it
# built — the parallel of the plain-TeX branch's own closing-line sentence.
_RANGE_NOTE = (
    "Every row of a multi-row display reports the display's closing line — "
    "amsmath issues the numbers at the environment end. Cite a line range "
    "to cover the intended row."
)


def _probe_meta(*, compiled: bool = True) -> IndexMeta:
    return IndexMeta(
        adapter=INDEX_METHOD_LATEX_PROBE, verified=False, compiled=compiled
    )


def test_diagnose_flags_jobname_only_attribution() -> None:
    warnings = _diagnose(_jobname_records(), main_tex="main.tex", meta=_probe_meta())
    assert any("currfile" in w for w in warnings)


def test_diagnose_no_degradation_warning_on_real_filenames() -> None:
    # An undegraded LaTeX-probe map still carries the closing-line note: the
    # coordinate is a property of the map, not a fault in this one.
    assert _diagnose(_records(), main_tex="main.tex", meta=_probe_meta()) == [
        _RANGE_NOTE
    ]


def test_diagnose_flags_empty_after_compile() -> None:
    warnings = _diagnose([], main_tex="main.tex", meta=_probe_meta())
    assert any("indexed no equations" in w for w in warnings)


def test_diagnose_quiet_on_empty_cache_hit() -> None:
    # A cache hit (compiled=False) does not re-warn about emptiness — but the
    # closing-line note is not gated on `compiled`, and a cache hit is the
    # common case, so it stands.
    assert _diagnose([], main_tex="main.tex", meta=_probe_meta(compiled=False)) == [
        _RANGE_NOTE
    ]


def test_diagnose_states_the_closing_line_range_note_on_a_latex_probe_map() -> None:
    """amsmath numbers a multi-row display at the environment end, so a
    line-only citation of an unlabeled row lands on the closing line. The
    plain-TeX branch says so; the LaTeX probe, which has the same behavior,
    must say it too — otherwise nothing prompts the agent for the range that
    both improves the citation and clears the scaffolding flag."""
    for meta in (_probe_meta(), _probe_meta(compiled=False)):
        warnings = _diagnose(_records(), main_tex="main.tex", meta=meta)
        assert _RANGE_NOTE in warnings
    # It rides alongside the degradation warnings rather than displacing them.
    degraded = _diagnose(_jobname_records(), main_tex="main.tex", meta=_probe_meta())
    assert _RANGE_NOTE in degraded
    assert any("currfile" in w for w in degraded)


def test_diagnose_plain_tex_branch_is_unchanged() -> None:
    """The plain-TeX probe returns its own single combined warning, which
    already carries the closing-line sentence — the LaTeX-probe note is not
    appended to it."""
    from openphysics.capabilities.literature.latex import INDEX_METHOD_PLAIN_TEX_PROBE

    plain_meta = IndexMeta(
        adapter=INDEX_METHOD_PLAIN_TEX_PROBE, verified=True, compiled=True
    )
    (warning,) = _diagnose(_records(), main_tex="main.tex", meta=plain_meta)
    assert "plain TeX" in warning
    assert "closing line" in warning
    assert _RANGE_NOTE not in warning


def test_diagnose_silent_for_a_scan_built_map() -> None:
    """Every warning here describes the compile probes.

    A scan-built map was checked against the paper's PDF before it was cached
    and carries exact per-row filenames and lines, so no degradation mode can
    apply — and its rows are per-row exact, so the closing-line note would be
    false rather than merely noisy.
    """
    scan_meta = IndexMeta(
        adapter=INDEX_METHOD_SOURCE_SCAN, verified=True, compiled=False
    )
    assert _diagnose(_jobname_records(), main_tex="main.tex", meta=scan_meta) == []
    assert _diagnose([], main_tex="main.tex", meta=scan_meta) == []


# --- \include'd aux labels are collected via \@input pointers ---


def test_parse_aux_labels_follows_include_pointer(tmp_path: Path) -> None:
    from openphysics.capabilities.literature.latex import _parse_aux_labels

    (tmp_path / "main.aux").write_text(
        r"\newlabel{eq:main}{{1}{1}{}{equation.1}{}}"
        "\n"
        r"\@input{chap.aux}"
        "\n",
        encoding="utf-8",
    )
    (tmp_path / "chap.aux").write_text(
        r"\newlabel{eq:chap}{{2}{1}{}{equation.2}{}}" "\n", encoding="utf-8"
    )
    labels = _parse_aux_labels(tmp_path / "main.aux", tmp_path)
    assert labels["eq:main"] == ("1", "1")
    assert labels["eq:chap"] == ("2", "1")  # pulled from the \@input'd child aux


def test_parse_aux_labels_cyclic_input_terminates(tmp_path: Path) -> None:
    from openphysics.capabilities.literature.latex import _parse_aux_labels

    (tmp_path / "a.aux").write_text(
        r"\newlabel{eq:a}{{1}{1}{}{}{}}" "\n" r"\@input{b.aux}" "\n", encoding="utf-8"
    )
    (tmp_path / "b.aux").write_text(
        r"\newlabel{eq:b}{{2}{1}{}{}{}}" "\n" r"\@input{a.aux}" "\n", encoding="utf-8"
    )
    labels = _parse_aux_labels(tmp_path / "a.aux", tmp_path)  # must not recurse forever
    assert labels["eq:a"] == ("1", "1")
    assert labels["eq:b"] == ("2", "1")


def test_parse_aux_labels_blocks_out_of_tree_input(tmp_path: Path) -> None:
    """A hostile paper can write arbitrary `\\@input{...}` into its own aux; an
    escaping (absolute or `..`) target must be skipped, never read outside the
    compile root — the hostile-source posture on the aux side-channel."""
    from openphysics.capabilities.literature.latex import _parse_aux_labels

    work = tmp_path / "work"
    work.mkdir()
    # A secret aux OUTSIDE the work root that must never be read.
    (tmp_path / "secret.aux").write_text(
        r"\newlabel{leaked}{{99}{1}{}{}{}}" "\n", encoding="utf-8"
    )
    outside_abs = tmp_path / "secret.aux"
    (work / "main.aux").write_text(
        r"\newlabel{eq:main}{{1}{1}{}{}{}}" "\n"
        + rf"\@input{{{outside_abs}}}" "\n"  # absolute-path escape
        + r"\@input{../secret.aux}" "\n"  # relative-traversal escape
        + r"\@input{chap.aux}" "\n",  # legit in-tree
        encoding="utf-8",
    )
    (work / "chap.aux").write_text(
        r"\newlabel{eq:chap}{{2}{1}{}{}{}}" "\n", encoding="utf-8"
    )
    labels = _parse_aux_labels(work / "main.aux", work)
    assert "leaked" not in labels, "out-of-tree \\@input must be blocked"
    assert labels["eq:main"] == ("1", "1")
    assert labels["eq:chap"] == ("2", "1"), "in-tree \\@input still followed"
