r"""Live end-to-end on three plain-TeX papers.

Two harvmac papers and one bare plain-TeX paper, all three of which
OpenPhysics compiled as LaTeX and failed to index. They now index with no
compile at all — the source scan predicts the printed sequence and the paper's
own PDF confirms it.

The LaTeX capability is disabled throughout, which is the sharpest available
statement of the fix: not merely that these papers index, but that they index
without the engine whose format mismatch was the bug.

The pinned counts and labels were read off each paper's arXiv PDF. No paper is
committed here — arXiv licensing keeps the corpus out of the tree — so the
network fetch is part of what this test exercises.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.service import BackendService


_LIVE_REASON = (
    "the plain-TeX regression requires --live (it fetches three real "
    "papers from arXiv/INSPIRE)"
)

# (paper_key, expected equation count, a hand-verified (label|None, number))
_PAPERS = [
    ("Berkovits:1994vy", 75, ("doubalg", "2.1")),
    ("Berkovits:1999im", 204, ("brsm", "2.1")),
    ("Zamolodchikov:1995aa", 172, (None, "2.1")),
]


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.patch_config_setting(
        path="capabilities",
        value={
            "literature": {"enabled": True},
            # Disabled on purpose: a scan-verified paper needs no engine,
            # whatever its format. Before this change every one of these papers
            # failed here.
            "latex": {"enabled": False},
        },
    )
    return service


@pytest.mark.parametrize("paper_key,expected_count,expected_equation", _PAPERS)
@pytest.mark.asyncio
async def test_a_packet_plain_tex_paper_indexes_without_compiling(
    project_root: Path,
    paper_key: str,
    expected_count: int,
    expected_equation: tuple[str | None, str],
) -> None:
    service = _service(project_root)
    capability = service.capabilities.get("literature")
    assert capability is not None, "literature capability must be registered"

    await capability.register_papers(
        [{"identifiers": [paper_key], "relevance": "plain-TeX regression."}]
    )
    # Both artifacts: the index is verified against the paper's own PDF.
    await capability.fetch_both(paper_key)

    paper = await capability.catalog.find(paper_key)
    assert paper is not None
    assert paper.tier == 2
    assert paper.main_tex, "the fetch must have identified a main TeX file"
    assert paper.eq_index_status == "ready", (
        f"{paper_key} did not index: {paper.eq_index_status!r}. Before this "
        "change it failed under a LaTeX-format engine; it should now index from "
        "the source scan with no compile at all."
    )

    main_len = len(
        (capability.catalog.literature_dir / paper.folder / "source" / paper.main_tex)
        .read_text(encoding="utf-8", errors="replace")
        .splitlines()
    )
    whole_file = await capability.resolve_equation(
        paper_key, file_line=f"{paper.main_tex}:1-{main_len}"
    )

    records = whole_file["records"]
    assert len(records) == expected_count, (
        f"{paper_key}: indexed {len(records)} equations, expected "
        f"{expected_count} (the count read off the arXiv PDF)."
    )
    assert whole_file["index_method"] == "source_scan"
    assert whole_file["verified"] is True
    # Every record names the real source file and a real line in it.
    assert all(r["file"] == paper.main_tex for r in records)
    assert all(1 <= r["line"] <= main_len for r in records)
    # No aux file exists off a scan-built map, so there is no page coordinate.
    assert all(r["page"] is None for r in records)

    label, number = expected_equation
    assert records[0]["number"] == number
    if label is not None:
        by_label = await capability.resolve_equation(paper_key, label=label)
        assert [r["number"] for r in by_label["records"]] == [number], (
            f"{paper_key}: the harvmac \\eqn name {label!r} must resolve — "
            "labels are what make resolve_equation(label=…) work on these papers."
        )


@pytest.mark.asyncio
async def test_a_packet_paper_reindexes_from_cache_without_rewriting_its_status(
    project_root: Path,
) -> None:
    """A second resolve is a cache read carrying the same provenance, and it
    settles no new verdict, so it leaves the row exactly as the build left it."""
    paper_key = "Zamolodchikov:1995aa"
    service = _service(project_root)
    capability = service.capabilities.get("literature")
    assert capability is not None

    await capability.register_papers(
        [{"identifiers": [paper_key], "relevance": "plain-TeX regression."}]
    )
    await capability.fetch_both(paper_key)

    first = await capability.resolve_equation(paper_key, file_line="1:1")
    assert first["cache_hit"] is True
    assert (first["index_method"], first["verified"]) == ("source_scan", True)

    paper = await capability.catalog.find(paper_key)
    assert paper is not None and paper.eq_index_status == "ready"


# --- compilation --------------------------------------------------------------


_COMPILE_PAPERS = [
    ("Berkovits:1994vy", "hep-th/9407190"),
    ("Berkovits:1999im", "hep-th/9902098"),
]


@pytest.mark.parametrize("paper_key,arxiv_id", _COMPILE_PAPERS)
@pytest.mark.asyncio
async def test_compile_latex_produces_a_pdf_for_a_harvmac_paper(
    project_root: Path, paper_key: str, arxiv_id: str
) -> None:
    """The compilation criterion. These sources were being handed to a
    LaTeX engine that cannot typeset them at all, and harvmac then blocked on an
    interactive page-size prompt no daemon can answer. They now compile: routed
    to pdftex by format, with the prompt answered ahead of the run."""
    import shutil

    if shutil.which("pdftex") is None:
        pytest.skip("no local pdftex")

    service = _service(project_root)
    capability = service.capabilities.get("literature")
    assert capability is not None
    latex = service.capabilities.get("latex")
    assert latex is not None

    await capability.register_papers(
        [{"identifiers": [paper_key], "relevance": "plain-TeX regression."}]
    )
    await capability.fetch_source(paper_key)
    paper = await capability.catalog.find(paper_key)
    assert paper is not None and paper.main_tex

    source = capability.catalog.literature_dir / paper.folder / "source"
    target = Path(project_root) / "compile-check"
    shutil.copytree(source, target)
    rel = Path("compile-check") / paper.main_tex

    result = latex.compile(str(rel))

    # Routed by format, whatever the outcome: a LaTeX engine cannot typeset
    # these sources at all, and that misrouting was the bug.
    assert result.get("error") != "unsupported_format"
    assert result["engine"] == "pdftex", (
        "a plain-TeX paper must be routed to pdftex, not a LaTeX engine"
    )
    # Nor may it stop at harvmac's page-size prompt, which is the other half of
    # what made these papers unprocessable.
    assert result.get("error") != "interactive_prompt", (
        f"{paper_key} stopped at an interactive prompt: {result.get('detail')}"
    )

    if not result["ok"]:
        # A paper needing a TeX package this host lacks is a statement about the
        # host, not about the routing. hep-th/9902098 `\input psfig` on line 2,
        # and psfig is not in TeX Live — the C70 failure class the vendored tree
        # addresses one file at a time, not something compile routing can fix.
        missing = _missing_tex_files(Path(project_root) / result["log_path"])
        assert missing, (
            f"{paper_key} ({arxiv_id}) failed to compile for a reason other than "
            f"a missing TeX file: {result.get('report')}"
        )
        pytest.skip(f"{paper_key} needs TeX file(s) absent on this host: {missing}")

    assert (Path(project_root) / result["pdf"]).is_file()


def _missing_tex_files(log: Path) -> list[str]:
    r"""Every file the run could not find, read off its own log.

    Both classifications are taken. Plain TeX `\input`s its macro packages by
    bare name — `\input psfig` — so a missing one carries no `.sty`/`.cls`
    suffix to recognize it by and lands on the "paper's own files" side of the
    LaTeX-shaped split.
    """
    from openphysics.capabilities.literature.latex import (
        _missing_files,
        _missing_source_files,
    )

    if not log.is_file():
        return []
    text = log.read_text(encoding="utf-8", errors="replace")
    return _missing_files(text) + _missing_source_files(text)
