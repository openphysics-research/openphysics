"""INSPIRE upsert deduplicates the same paper cited two ways.

`concerns-coverage-matrix.md` pins the contract: when the same
paper is registered via two different identifier subsets (e.g., once
by arXiv id and once by INSPIRE texkey + DOI), `upsert_paper_metadata`
recognizes the duplicate and merges identifiers into a single
`papers` row — no second `papers` row, no spurious `paper_register`
audit entry.

This protects against the historical bug where citing a paper under
its arXiv shortname and again under its INSPIRE texkey produced two
catalog entries.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from openphysics.capabilities.literature import Identifiers, Paper
from openphysics.store import ensure_project


def _paper(**identifiers: str | None) -> Paper:
    return Paper(
        identifiers=Identifiers(
            inspire_texkey=identifiers.get("inspire_texkey"),
            arxiv_id=identifiers.get("arxiv_id"),
            doi=identifiers.get("doi"),
        ),
        folder="",
        title="Multi-cited paper",
        authors=["Alice Example", "Bob Example"],
        abstract="",
        publication_year=2024,
        bibtex="",
        relevance=None,
        tier=1,
        tags=[],
    )


def test_arxiv_then_inspire_merges_into_single_row(project_root: Path) -> None:
    """First registration via arXiv id, second via INSPIRE texkey +
    arXiv id (same paper, fuller identifier set) must merge — not
    create a duplicate row."""
    store = ensure_project(project_root)

    first = store.upsert_paper_metadata(
        _paper(arxiv_id="2409.02982").to_store_dict()
    )
    second = store.upsert_paper_metadata(
        _paper(inspire_texkey="Firat:2024ajp", arxiv_id="2409.02982").to_store_dict()
    )

    assert first["paper_id"] == second["paper_id"], (
        "S11: same paper cited two ways must collapse into one row"
    )
    # Identifier merge: the INSPIRE texkey is now on the surviving row.
    assert second["inspire_texkey"] == "Firat:2024ajp"
    assert second["arxiv_id"] == "2409.02982"

    with sqlite3.connect(store.paths.db_path) as conn:
        rows = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        registers = conn.execute(
            "SELECT COUNT(*) FROM change_log WHERE operation = 'paper_register'"
        ).fetchone()[0]
    assert rows == 1, "expected exactly one papers row after the dedup merge"
    assert registers == 1, "second upsert is a merge, not a new register"


def test_doi_then_inspire_via_arxiv_collapses_three_into_one(project_root: Path) -> None:
    """Three sequential registrations (DOI-only, arXiv-only, INSPIRE +
    arXiv) all referring to the same underlying paper collapse into a
    single row with all three identifiers populated.

    The first two upserts share no identifiers, so they create two
    separate rows. The third upsert carries an identifier set that
    matches both — that's when `_find_paper_rows` returns multiple
    rows and `_merge_duplicate_paper_rows` collapses them into one.
    """
    store = ensure_project(project_root)

    store.upsert_paper_metadata(_paper(doi="10.1000/example").to_store_dict())
    store.upsert_paper_metadata(_paper(arxiv_id="2409.02982").to_store_dict())

    with sqlite3.connect(store.paths.db_path) as conn:
        rows_before = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    assert rows_before == 2, (
        "two disjoint upserts should still create two rows before the "
        "third (joining) citation arrives"
    )

    c = store.upsert_paper_metadata(
        _paper(
            inspire_texkey="Firat:2024ajp",
            arxiv_id="2409.02982",
            doi="10.1000/example",
        ).to_store_dict()
    )

    # The joining upsert merges the two pre-existing rows; surviving row
    # carries all three identifiers and the catalog has only one papers row.
    assert c["inspire_texkey"] == "Firat:2024ajp"
    assert c["arxiv_id"] == "2409.02982"
    assert c["doi"] == "10.1000/example"

    with sqlite3.connect(store.paths.db_path) as conn:
        rows_after = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    assert rows_after == 1, (
        f"S11: the joining upsert must collapse the two earlier rows; got {rows_after}"
    )


def test_distinct_papers_do_not_merge(project_root: Path) -> None:
    """Negative control: two genuinely different papers must remain
    two rows. Without this, an over-eager dedup would silently
    collapse unrelated entries."""
    store = ensure_project(project_root)

    store.upsert_paper_metadata(_paper(arxiv_id="2409.02982").to_store_dict())
    store.upsert_paper_metadata(_paper(arxiv_id="2410.99999").to_store_dict())

    with sqlite3.connect(store.paths.db_path) as conn:
        rows = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    assert rows == 2
