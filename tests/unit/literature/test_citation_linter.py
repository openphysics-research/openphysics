"""Citation linter (lit.check_citations).

Line-anchor audit of ``paper_references`` against cited sources: paper registered,
file+line present, and (with an eqLabel) the label near the cited line. The
headline signal is drift — a label far from the line it is cited at.
Warn-don't-reject; no compilation.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.capabilities.literature import Identifiers, LiteratureCatalog, Paper
from openphysics.capabilities.literature.citations import check_citations
from openphysics.store import ensure_project


def _paper(folder_id: str = "Test:2026key") -> Paper:
    return Paper(
        identifiers=Identifiers(inspire_texkey=folder_id),
        folder="",
        title="T",
        authors=["A"],
        abstract="",
        publication_year=2026,
        bibtex="",
        relevance="primary",
        tier=2,
    )


async def _setup(project_root: Path, source_lines: list[str]):
    store = ensure_project(project_root)
    catalog = LiteratureCatalog(store, store.paths)
    paper = await catalog.upsert_metadata(_paper())
    source_dir = catalog.literature_dir / paper.folder / "source"
    source_dir.mkdir(parents=True, exist_ok=True)
    (source_dir / "main.txt").write_text("\n".join(source_lines), encoding="utf-8")
    return store, catalog, paper


def _node(store, refs: list[str], label: str = "NODE_A") -> None:
    store.store_node(
        label=label, description="d", content="c", status="provisional",
        variables_introduced=[], variables_used=[], assumptions=[],
        dependencies=[], paper_references=refs, actor="agent",
    )


# 20 lines; label at line 5, a different label at line 18.
_SRC = [f"line {i}" for i in range(1, 21)]
_SRC[4] = r"\eqn\QSQS{ J = 0 }"       # line 5
_SRC[17] = r"\eqn\QQSS{ K = 0 }"      # line 18


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["unsearchable", "unreadable"])
async def test_citation_distinguishes_a_missing_source_from_a_failed_read(
    project_root: Path, chmod, mode: str,
) -> None:
    store, catalog, paper = await _setup(project_root, _SRC)
    source = catalog.literature_dir / paper.folder / "source"
    missing = f"{paper.paper_key}:absent.tex:1"
    inaccessible_file = "main.txt"
    if mode == "unsearchable":
        (source / "inner").mkdir()
        (source / "main.txt").rename(source / "inner" / "main.txt")
        inaccessible_file = "inner/main.txt"
        chmod(source / "inner", 0)
    else:
        chmod(source / "main.txt", 0)
    inaccessible = f"{paper.paper_key}:{inaccessible_file}:5:QSQS"
    _node(store, [missing, inaccessible])

    report = await check_citations(store, catalog)

    assert not report["ok"]
    assert [entry["reference"] for entry in report["missing_source_file"]] == [missing]
    assert report["inaccessible_paths"] == [
        f"The source for `NODE_A` ({inaccessible}) could not be accessed (Permission denied)."
    ]

    from types import SimpleNamespace

    from openphysics import formatting
    from openphysics.capabilities.literature import LiteratureCapability, LiteratureConfig
    from openphysics.mcp.lit_tools import lit_check_citations

    backend = SimpleNamespace(
        formatting=formatting,
        capabilities={"literature": LiteratureCapability(
            store.paths, store, config=LiteratureConfig(enabled=True),
        )},
    )
    rendered = await lit_check_citations(backend)
    assert f"Missing source file (1):\n  - `NODE_A`: {missing}" in rendered
    assert report["inaccessible_paths"][0] in rendered


@pytest.mark.asyncio
async def test_citation_on_correct_line_is_clean(project_root: Path) -> None:
    store, catalog, paper = await _setup(project_root, _SRC)
    _node(store, [f"{paper.paper_key}:main.txt:5:QSQS"])
    report = await check_citations(store, catalog)
    assert report["ok"] is True
    assert report["drift"] == []
    assert report["checked"] == 1


@pytest.mark.asyncio
async def test_drifted_citation_is_flagged(project_root: Path) -> None:
    # QQSS is at line 18, cited at line 5 (window 8 → search 1..13, misses 18).
    store, catalog, paper = await _setup(project_root, _SRC)
    _node(store, [f"{paper.paper_key}:main.txt:5:QQSS"])
    report = await check_citations(store, catalog, window=8)
    assert report["ok"] is False
    assert len(report["drift"]) == 1
    assert report["drift"][0]["eq_label"] == "QQSS"


@pytest.mark.asyncio
async def test_label_within_window_is_clean(project_root: Path) -> None:
    # QQSS at line 18 cited at line 15 with window 8 → search 7..23, hits 18.
    store, catalog, paper = await _setup(project_root, _SRC)
    _node(store, [f"{paper.paper_key}:main.txt:15:QQSS"])
    report = await check_citations(store, catalog, window=8)
    assert report["drift"] == []


@pytest.mark.asyncio
async def test_no_eqlabel_is_line_only_not_flagged(project_root: Path) -> None:
    store, catalog, paper = await _setup(project_root, _SRC)
    _node(store, [f"{paper.paper_key}:main.txt:5"])
    report = await check_citations(store, catalog)
    assert report["ok"] is True
    assert report["drift"] == []
    assert len(report["unverified_no_eqlabel"]) == 1
    assert report["line_only_on_scaffolding"] == []


# The beta-review shape: a hand-found reference pointing at the `\end{align}` of
# the wrong correlator. The line exists and is in bounds, so every existing check
# passes it; only the line's own shape betrays it.
_SCAFFOLD_SRC = [f"line {i}" for i in range(1, 21)]
_SCAFFOLD_SRC[9] = r"\end{align}"      # line 10
_SCAFFOLD_SRC[10] = "  }"              # line 11
_SCAFFOLD_SRC[11] = ""                 # line 12
_SCAFFOLD_SRC[12] = r"\eqno{2.14}"     # line 13
_SCAFFOLD_SRC[13] = r"\end{align} }"   # line 14


@pytest.mark.parametrize("line", ["10", "11", "12", "13", "14", "10-14"])
@pytest.mark.asyncio
async def test_line_only_citation_on_scaffolding_is_warned(
    project_root: Path, line: str
) -> None:
    store, catalog, paper = await _setup(project_root, _SCAFFOLD_SRC)
    _node(store, [f"{paper.paper_key}:main.txt:{line}"])
    report = await check_citations(store, catalog)
    # A suspicion, not a finding: the verdict stays clean and the reference is
    # still counted as line-only.
    assert report["ok"] is True
    assert len(report["unverified_no_eqlabel"]) == 1
    assert len(report["line_only_on_scaffolding"]) == 1
    assert report["line_only_on_scaffolding"][0]["node"] == "NODE_A"


@pytest.mark.parametrize("line", ["5", "9", "9-11"])
@pytest.mark.asyncio
async def test_line_only_citation_on_substance_is_not_warned(
    project_root: Path, line: str
) -> None:
    # A line with content, and a span that merely *ends* on scaffolding, are on
    # target: only a span empty of substance throughout draws the warning.
    store, catalog, paper = await _setup(project_root, _SCAFFOLD_SRC)
    _node(store, [f"{paper.paper_key}:main.txt:{line}"])
    report = await check_citations(store, catalog)
    assert len(report["unverified_no_eqlabel"]) == 1
    assert report["line_only_on_scaffolding"] == []


@pytest.mark.asyncio
async def test_eqlabel_citation_on_scaffolding_is_not_warned(project_root: Path) -> None:
    # The scaffolding heuristic covers what the label check cannot. A reference
    # carrying an eqLabel is content-checked on its own terms.
    source = list(_SCAFFOLD_SRC)
    source[8] = r"\label{eq:corr}"  # line 9, inside the window of line 10
    store, catalog, paper = await _setup(project_root, source)
    _node(store, [f"{paper.paper_key}:main.txt:10:eq:corr"])
    report = await check_citations(store, catalog)
    assert report["ok"] is True
    assert report["unverified_no_eqlabel"] == []
    assert report["line_only_on_scaffolding"] == []


@pytest.mark.asyncio
async def test_unresolved_paper_flagged(project_root: Path) -> None:
    store, catalog, _ = await _setup(project_root, _SRC)
    _node(store, ["Nonexistent:9999zz:main.txt:5:QSQS"])
    report = await check_citations(store, catalog)
    assert len(report["unresolved_paper"]) == 1


@pytest.mark.asyncio
async def test_missing_source_file_flagged(project_root: Path) -> None:
    store, catalog, paper = await _setup(project_root, _SRC)
    _node(store, [f"{paper.paper_key}:other.txt:5:QSQS"])
    report = await check_citations(store, catalog)
    assert len(report["missing_source_file"]) == 1


@pytest.mark.asyncio
async def test_leading_source_segment_resolves(project_root: Path) -> None:
    # The file component names the file inside the paper's source tree, so the
    # canonical form is bare. A reference that wrote the projection path instead
    # names the same file: it resolves rather than reading as a missing file.
    store, catalog, paper = await _setup(project_root, _SRC)
    _node(store, [f"{paper.paper_key}:source/main.txt:5:QSQS"])
    report = await check_citations(store, catalog)
    assert report["missing_source_file"] == []
    assert report["drift"] == []
    assert report["ok"] is True
    assert report["checked"] == 1


@pytest.mark.asyncio
async def test_leading_source_segment_does_not_mask_a_missing_file(
    project_root: Path,
) -> None:
    # Tolerating the prefix must not turn every prefixed reference clean: a file
    # that is genuinely absent is still reported.
    store, catalog, paper = await _setup(project_root, _SRC)
    _node(store, [f"{paper.paper_key}:source/other.txt:5:QSQS"])
    report = await check_citations(store, catalog)
    assert len(report["missing_source_file"]) == 1
    assert report["missing_source_file"][0]["reference"].endswith("source/other.txt:5:QSQS")


@pytest.mark.asyncio
async def test_leading_source_segment_does_not_open_a_traversal(
    project_root: Path,
) -> None:
    # The prefix is stripped before the join, so the containment guard still sees
    # the escaping path and refuses to read outside the paper's source tree.
    store, catalog, paper = await _setup(project_root, _SRC)
    outside = catalog.literature_dir.parent / "SECRET.txt"
    outside.write_text("OUTSIDE_SECRET_TOKEN\n", encoding="utf-8")
    _node(store, [f"{paper.paper_key}:source/../../../SECRET.txt:1:OUTSIDE_SECRET_TOKEN"])
    report = await check_citations(store, catalog)
    assert len(report["missing_source_file"]) == 1
    assert report["drift"] == []


@pytest.mark.asyncio
async def test_only_one_leading_source_segment_is_stripped(project_root: Path) -> None:
    # One segment of tolerance, not a search: `source/source/main.txt` addresses a
    # nested path that does not exist.
    store, catalog, paper = await _setup(project_root, _SRC)
    _node(store, [f"{paper.paper_key}:source/source/main.txt:5:QSQS"])
    report = await check_citations(store, catalog)
    assert len(report["missing_source_file"]) == 1


@pytest.mark.asyncio
async def test_line_out_of_range_flagged(project_root: Path) -> None:
    store, catalog, paper = await _setup(project_root, _SRC)
    _node(store, [f"{paper.paper_key}:main.txt:999:QSQS"])
    report = await check_citations(store, catalog)
    assert len(report["line_out_of_range"]) == 1


@pytest.mark.asyncio
async def test_range_line_and_label_scope(project_root: Path) -> None:
    # A range citation 3-6 with QSQS at line 5: label falls inside the span.
    store, catalog, paper = await _setup(project_root, _SRC)
    _node(store, [f"{paper.paper_key}:main.txt:3-6:QSQS"])
    report = await check_citations(store, catalog)
    assert report["drift"] == []


@pytest.mark.asyncio
async def test_label_scopes_to_one_node(project_root: Path) -> None:
    store, catalog, paper = await _setup(project_root, _SRC)
    _node(store, [f"{paper.paper_key}:main.txt:5:QQSS"], label="DRIFTY")   # drift
    _node(store, [f"{paper.paper_key}:main.txt:5:QSQS"], label="CLEAN")    # clean
    scoped = await check_citations(store, catalog, label="CLEAN")
    assert scoped["checked"] == 1
    assert scoped["drift"] == []


@pytest.mark.asyncio
async def test_substring_label_is_not_a_false_match(project_root: Path) -> None:
    # Cited label QS is a substring of the nearby real label QSQS. It must NOT be
    # treated as present — the boundary guard rejects it, so QS is a token that
    # appears NOWHERE in the file: label_not_in_source, not drift.
    store, catalog, paper = await _setup(project_root, _SRC)
    _node(store, [f"{paper.paper_key}:main.txt:5:QS"])
    report = await check_citations(store, catalog)
    assert report["drift"] == []
    assert len(report["label_not_in_source"]) == 1
    assert report["label_not_in_source"][0]["eq_label"] == "QS"


@pytest.mark.asyncio
async def test_path_traversal_is_blocked(project_root: Path) -> None:
    # A `file` field escaping the source/ tree must not be read — routed to
    # missing_source_file, never a read outside the sandbox. Target the EXACT file
    # we provision (SECRET.txt at literature_dir.parent, i.e. ../../../ up from
    # <lit>/<folder>/source/) and assert its content never reaches the report.
    store, catalog, paper = await _setup(project_root, _SRC)
    outside = catalog.literature_dir.parent / "SECRET.txt"
    outside.write_text("OUTSIDE_SECRET_TOKEN\n", encoding="utf-8")
    _node(store, [f"{paper.paper_key}:../../../SECRET.txt:1:OUTSIDE_SECRET_TOKEN"])
    report = await check_citations(store, catalog)
    assert len(report["missing_source_file"]) == 1
    # The out-of-tree file was never read: its content (the eqLabel token we'd
    # otherwise "find") never produced a match, and no drift/clean read occurred.
    assert report["drift"] == []


@pytest.mark.asyncio
async def test_unknown_label_scope_raises(project_root: Path) -> None:
    from openphysics.errors import NotFoundError

    store, catalog, paper = await _setup(project_root, _SRC)
    _node(store, [f"{paper.paper_key}:main.txt:5:QSQS"])
    with pytest.raises(NotFoundError):
        await check_citations(store, catalog, label="NO_SUCH_NODE")


@pytest.mark.asyncio
async def test_citation_near_end_of_file_windows_correctly(project_root: Path) -> None:
    # Label at line 18, cited at line 20 (near EOF): window must clamp, not overrun.
    store, catalog, paper = await _setup(project_root, _SRC)
    _node(store, [f"{paper.paper_key}:main.txt:20:QQSS"])
    report = await check_citations(store, catalog, window=8)
    assert report["drift"] == []  # QQSS at 18 is within 8 of 20


@pytest.mark.asyncio
async def test_directory_as_file_is_missing_source(project_root: Path) -> None:
    store, catalog, paper = await _setup(project_root, _SRC)
    (catalog.literature_dir / paper.folder / "source" / "subdir").mkdir()
    _node(store, [f"{paper.paper_key}:subdir:5:QSQS"])
    report = await check_citations(store, catalog)
    assert len(report["missing_source_file"]) == 1


@pytest.mark.asyncio
async def test_draft_handle_label_scope(project_root: Path) -> None:
    # A prenode is addressable by its `draft:` handle (the documented form), and
    # the scope normalizes it to the stored handle (case-folded) — not a false
    # NotFoundError.
    store, catalog, paper = await _setup(project_root, _SRC)
    store.store_prenode(
        label_stem="draft:MyResult", description="d", content="c",
        paper_references=[f"{paper.paper_key}:main.txt:5:QSQS"],
    )
    report = await check_citations(store, catalog, label="draft:MyResult")
    assert report["checked"] == 1
    assert report["drift"] == []


@pytest.mark.asyncio
async def test_backslash_label_at_definition_site_is_clean(project_root: Path) -> None:
    # A harvmac label is defined as `\eqn\QSQS{...}`; the citation's eqLabel is the
    # macro `\QSQS`. The char left of `\QSQS` is `n` (from `\eqn`), a label char —
    # a left lookbehind would wrongly reject the label at the exact line it is cited
    # at. The backslash is the label's own left boundary, so this must be clean.
    store, catalog, paper = await _setup(project_root, _SRC)
    _node(store, [f"{paper.paper_key}:main.txt:5:\\QSQS"])
    report = await check_citations(store, catalog)
    assert report["drift"] == []
    assert report["label_not_in_source"] == []
    assert report["ok"] is True


@pytest.mark.asyncio
async def test_backslash_label_boundary_still_guards_longer_token(project_root: Path) -> None:
    # Dropping the LEFT lookbehind for a backslash-label must not lose the RIGHT
    # guard: `\QS` cited where the source only has `\QSQS` is not present (the right
    # lookahead rejects the longer token) — so it is label_not_in_source, not clean.
    store, catalog, paper = await _setup(project_root, _SRC)
    _node(store, [f"{paper.paper_key}:main.txt:5:\\QS"])
    report = await check_citations(store, catalog)
    assert report["drift"] == []
    assert len(report["label_not_in_source"]) == 1
    assert report["label_not_in_source"][0]["eq_label"] == "\\QS"


@pytest.mark.asyncio
async def test_label_absent_from_file_is_label_not_in_source(project_root: Path) -> None:
    # A printed equation number ("2.17") never appears as a source token; it is a
    # different defect from drift (a label present but far from the cited line).
    store, catalog, paper = await _setup(project_root, _SRC)
    _node(store, [f"{paper.paper_key}:main.txt:5:2.17"])
    report = await check_citations(store, catalog)
    assert report["drift"] == []
    assert len(report["label_not_in_source"]) == 1
    assert report["label_not_in_source"][0]["eq_label"] == "2.17"


@pytest.mark.asyncio
async def test_resolved_husk_is_excluded_from_the_unscoped_sweep(project_root: Path, make_curatable) -> None:
    # A resolved prenode is a superseded husk: its citations were promoted to the
    # stable node, so the unscoped sweep must not lint it (double-counting). An
    # explicit scope to the husk is still honored (the user asked for that node).
    store, catalog, paper = await _setup(project_root, _SRC)
    drift_ref = f"{paper.paper_key}:main.txt:5:QQSS"  # QQSS is at line 18 → drift
    result = store.store_prenode(
        label_stem="draft:Husk", description="d", content="c",
        paper_references=[drift_ref],
    )
    handle = result.draft.draft_handle
    make_curatable(store, handle)
    store.store_node(
        label="PROMOTED", description="p", content="c", draft_handle=handle,
        variables_introduced=[], variables_used=[], assumptions=[],
        paper_references=[f"{paper.paper_key}:main.txt:5:QSQS"],  # clean
    )
    store.mark_draft_resolved(
        draft_handle=handle, resolution_state="resolved", actor="agent"
    )

    unscoped = await check_citations(store, catalog)
    # The husk's drifted ref is not counted; only the promoted node's clean ref is.
    assert all(entry["node"] != handle for entry in unscoped["drift"])

    scoped = await check_citations(store, catalog, label="draft:Husk")
    assert scoped["checked"] == 1
    assert len(scoped["drift"]) == 1  # explicit scope still lints the husk


# A reference may read several ways: each line-shaped field with a key and a file
# before it is a reading. The linter takes the first reading whose key is a
# registered paper, and the first reading where none is.


async def _register(catalog, key: str, files: dict[str, list[str]]) -> None:
    paper = await catalog.upsert_metadata(_paper(key))
    source_dir = catalog.literature_dir / paper.folder / "source"
    source_dir.mkdir(parents=True, exist_ok=True)
    for name, lines in files.items():
        (source_dir / name).write_text("\n".join(lines), encoding="utf-8")


# `Lee:2020ab:main.txt:12:5` reads as Lee:2020ab / main.txt / line 12 / label 5,
# or as Lee:2020ab:main.txt / 12 / line 5 / no label. The two readings land on
# different outcomes: the first is a clean label check, the second a line-only one.
_TWO_READINGS = "Lee:2020ab:main.txt:12:5"
_FIRST_PAPER = ("Lee:2020ab", {"main.txt": [*(f"line {i}" for i in range(1, 12)), r"\label{5}"]})
_SECOND_PAPER = ("Lee:2020ab:main.txt", {"12": [f"line {i}" for i in range(1, 10)]})


async def _lint(project_root: Path, papers, refs: list[str]) -> dict:
    store = ensure_project(project_root)
    catalog = LiteratureCatalog(store, store.paths)
    for key, files in papers:
        await _register(catalog, key, files)
    _node(store, refs)
    return await check_citations(store, catalog)


@pytest.mark.parametrize(
    ("papers", "expected"),
    [
        ([_FIRST_PAPER], "first"),
        ([_SECOND_PAPER], "second"),
        ([_FIRST_PAPER, _SECOND_PAPER], "first"),
        ([], "neither"),
    ],
    ids=["first-registered", "second-registered", "both-registered", "neither-registered"],
)
@pytest.mark.asyncio
async def test_two_readings_take_the_first_registered_key(
    project_root: Path, papers, expected: str
) -> None:
    report = await _lint(project_root, papers, [_TWO_READINGS])
    assert report["checked"] == 1
    assert report["malformed"] == []
    if expected == "first":
        assert report["ok"] is True
        assert report["unverified_no_eqlabel"] == []
        assert report["unresolved_paper"] == []
    elif expected == "second":
        assert report["unresolved_paper"] == []
        assert [entry["reference"] for entry in report["unverified_no_eqlabel"]] == [_TWO_READINGS]
    else:
        assert [entry["paper_key"] for entry in report["unresolved_paper"]] == ["Lee:2020ab"]


@pytest.mark.asyncio
async def test_three_readings_with_the_third_registered(project_root: Path) -> None:
    third = ("Lee:2020ab:main.txt:12", {"5": [f"line {i}" for i in range(1, 10)]})
    report = await _lint(project_root, [third], ["Lee:2020ab:main.txt:12:5:7"])
    assert report["unresolved_paper"] == []
    assert len(report["unverified_no_eqlabel"]) == 1
    assert report["line_out_of_range"] == []


@pytest.mark.asyncio
async def test_a_key_the_catalogue_refuses_counts_as_not_registered(project_root: Path) -> None:
    # `smith` is no identifier: the catalogue refuses it. The linter reads past
    # it to the next reading, and a string with no other reading is reported as
    # an unresolved paper rather than failing the audit.
    second = ("smith:notes.txt", {"3": [f"line {i}" for i in range(1, 10)]})
    report = await _lint(project_root, [second], ["smith:notes.txt:3:4", "smith:main.txt:12"])
    assert len(report["unverified_no_eqlabel"]) == 1
    assert report["unverified_no_eqlabel"][0]["reference"] == "smith:notes.txt:3:4"
    assert [entry["paper_key"] for entry in report["unresolved_paper"]] == ["smith"]


@pytest.mark.asyncio
async def test_a_numeric_label_resolves_to_its_paper(project_root: Path) -> None:
    source = [f"line {i}" for i in range(1, 171)]
    source[167] = r"\begin{equation}\label{1} G_{\mu\nu} = 0"  # line 168
    report = await _lint(
        project_root, [("Dvali:2000hr", {"ind.tex": source})], ["Dvali:2000hr:ind.tex:168:1"]
    )
    assert report["ok"] is True
    assert report["checked"] == 1
    assert report["unresolved_paper"] == []
    assert report["label_not_in_source"] == []
    assert report["drift"] == []


@pytest.mark.asyncio
async def test_a_string_with_no_reading_is_malformed(project_root: Path) -> None:
    report = await _lint(
        project_root, [_FIRST_PAPER], ["Lee:2020ab:main.txt", "Lee:2020ab:main\n.txt:12:5"]
    )
    assert report["checked"] == 0
    assert len(report["malformed"]) == 2


# `K:f:1:2:3:4:5:6:7:8:9` has nine readings: the n-th takes the field `n` as its
# line, the field before it as its file, and everything before that as its key.
_NINE_READINGS = "K:f:1:2:3:4:5:6:7:8:9"


class _CountingCatalog:
    """The catalogue, counting the keys it is asked for."""

    def __init__(self, catalog) -> None:
        self._catalog = catalog
        self.literature_dir = catalog.literature_dir
        self.asked: list[str] = []

    async def find(self, key: str):
        self.asked.append(key)
        return await self._catalog.find(key)


async def _lint_counting(project_root: Path, papers, refs: list[str]):
    store = ensure_project(project_root)
    catalog = LiteratureCatalog(store, store.paths)
    for key, files in papers:
        await _register(catalog, key, files)
    _node(store, refs)
    counting = _CountingCatalog(catalog)
    return await check_citations(store, counting), counting


@pytest.mark.asyncio
async def test_the_eighth_readings_registered_key_is_taken(project_root: Path) -> None:
    eighth = ("K:f:1:2:3:4:5:6", {"7": [*(f"line {i}" for i in range(1, 8)), r"\label{9}"]})
    report, _ = await _lint_counting(project_root, [eighth], [_NINE_READINGS])
    assert report["ok"] is True
    assert report["unresolved_paper"] == []


@pytest.mark.asyncio
async def test_a_ninth_readings_registered_key_is_not_taken(project_root: Path) -> None:
    ninth = ("K:f:1:2:3:4:5:6:7", {"8": [f"line {i}" for i in range(1, 12)]})
    report, counting = await _lint_counting(project_root, [ninth], [_NINE_READINGS])
    assert [entry["paper_key"] for entry in report["unresolved_paper"]] == ["K"]
    assert report["unverified_no_eqlabel"] == []
    assert len(counting.asked) == 8
    assert "K:f:1:2:3:4:5:6:7" not in counting.asked


@pytest.mark.parametrize(
    "line",
    ["1" * 20, "1-" + "1" * 20, "1" * 5000],
    ids=["twenty-digits", "a-range-to-twenty-digits", "five-thousand-digits"],
)
@pytest.mark.asyncio
async def test_a_line_of_more_than_fifteen_digits_is_out_of_range(
    project_root: Path, line: str
) -> None:
    store, catalog, paper = await _setup(project_root, _SRC)
    _node(store, [f"{paper.paper_key}:main.txt:{line}:QSQS"])
    report = await check_citations(store, catalog)
    assert [entry["line"] for entry in report["line_out_of_range"]] == [line]
    assert report["ok"] is False


@pytest.mark.asyncio
async def test_an_entry_under_a_second_reading_carries_that_readings_line(
    project_root: Path,
) -> None:
    # `Lee:2020ab:main.txt:12:50`: the second reading, the registered one, cites
    # line 50 of a file of nine lines.
    report = await _lint(project_root, [_SECOND_PAPER], ["Lee:2020ab:main.txt:12:50"])
    assert [(entry["line"], entry["file_lines"]) for entry in report["line_out_of_range"]] == [
        ("50", 9)
    ]
