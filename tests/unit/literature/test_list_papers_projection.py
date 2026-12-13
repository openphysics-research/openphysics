"""GUI #14: lit.list_papers projects a compact list view by default.

A single HEP paper carries thousands of authors; returning the full author list
per row blows the harness token cap. The default list view drops
authors/abstract/bibtex (collapsing authors to first_three + count);
``fields="all"`` opts back into the full record.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.capabilities.literature import Identifiers, Paper
from openphysics.capabilities.literature.capability import (
    LiteratureCapability,
    LiteratureConfig,
)
from openphysics.store import ensure_project


def _capability(project_root: Path) -> LiteratureCapability:
    store = ensure_project(project_root)
    return LiteratureCapability(
        store.paths, store, config=LiteratureConfig(enabled=True)
    )


@pytest.mark.asyncio
async def test_list_papers_defaults_to_compact_projection(project_root: Path) -> None:
    cap = _capability(project_root)
    await cap.catalog.upsert_metadata(
        Paper(
            identifiers=Identifiers(arxiv_id="2401.00001"),
            folder="",
            title="Many-author HEP paper",
            authors=[f"Author {i}" for i in range(2000)],
            abstract="x" * 900,
            bibtex="@article{big}",
            tier=1,
        )
    )

    result = await cap.list_papers()
    assert result["count"] == 1
    row = result["papers"][0]
    # Heavy fields omitted; the author list collapses to first-three + count.
    assert "authors" not in row
    assert "abstract" not in row
    assert "bibtex" not in row
    assert row["first_three_authors"] == ["Author 0", "Author 1", "Author 2"]
    assert row["author_count"] == 2000
    assert row["paper_key"] == "2401.00001"
    assert row["build_policy"] == "buildable"


@pytest.mark.asyncio
async def test_list_papers_fields_all_returns_full_record(project_root: Path) -> None:
    cap = _capability(project_root)
    await cap.catalog.upsert_metadata(
        Paper(
            identifiers=Identifiers(arxiv_id="2401.00002"),
            folder="",
            title="Full record",
            authors=["Alice", "Bob", "Carol", "Dave"],
            abstract="abstract text",
            bibtex="@article{full}",
            tier=1,
        )
    )

    result = await cap.list_papers(fields="all")
    row = result["papers"][0]
    assert row["authors"] == ["Alice", "Bob", "Carol", "Dave"]
    assert row["abstract"] == "abstract text"
    assert row["bibtex"] == "@article{full}"
