"""Paper-metadata writes land in indexed columns (half 1).

`concerns-coverage-matrix.md` pins the contract: literature
metadata is indexed at write time so per-identifier lookups stay
O(log n) as the catalog scales. The schema (`migration.py:papers`)
declares UNIQUE on `inspire_texkey`, `arxiv_id`, `doi`, `folder`
(each backed by a SQLite auto-index) plus explicit indexes on
`publication_year`, `paper_authors.name_normalized`,
`paper_notes.paper_id`, and `paper_notes.target_id`.

This test exercises the live DB after an upsert and asserts the
indexes are populated against the values just written, so a per-key
SELECT uses the index path (not a table scan).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from openphysics.capabilities.literature import Identifiers, Paper
from openphysics.store import ensure_project


def _paper(**fields: str | int | list[str] | None) -> Paper:
    return Paper(
        identifiers=Identifiers(
            inspire_texkey=fields.get("inspire_texkey"),  # type: ignore[arg-type]
            arxiv_id=fields.get("arxiv_id"),  # type: ignore[arg-type]
            doi=fields.get("doi"),  # type: ignore[arg-type]
        ),
        folder="",
        title=fields.get("title", "T"),  # type: ignore[arg-type]
        authors=fields.get("authors") or ["Alice Example", "Bob Example"],  # type: ignore[arg-type]
        abstract="",
        publication_year=fields.get("publication_year", 2024),  # type: ignore[arg-type]
        bibtex="",
        relevance=None,
        tier=1,
        tags=[],
    )


def _explain(conn: sqlite3.Connection, sql: str, params: tuple) -> str:
    rows = conn.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()
    return "\n".join(" ".join(str(field) for field in row) for row in rows)


def test_identifier_lookups_use_indexes(project_root: Path) -> None:
    """Per-identifier SELECTs must use the UNIQUE-backed index, not
    SCAN. SQLite's `EXPLAIN QUERY PLAN` exposes the chosen access
    method; if SQLite scanned the table the plan reads SCAN papers."""
    store = ensure_project(project_root)
    store.upsert_paper_metadata(
        _paper(
            inspire_texkey="Firat:2024ajp",
            arxiv_id="2409.02982",
            doi="10.1000/example",
        ).to_store_dict()
    )

    with sqlite3.connect(store.paths.db_path) as conn:
        for field, value in (
            ("inspire_texkey", "Firat:2024ajp"),
            ("arxiv_id", "2409.02982"),
            ("doi", "10.1000/example"),
        ):
            plan = _explain(
                conn, f"SELECT paper_id FROM papers WHERE {field} = ?", (value,)
            )
            assert "SCAN papers" not in plan, (
                f"S24: SELECT by {field} fell back to SCAN; index missing or unused.\n"
                f"plan: {plan}"
            )
            assert "USING" in plan and "INDEX" in plan, (
                f"S24: SELECT by {field} did not use an index. plan: {plan}"
            )


def test_publication_year_lookup_uses_index(project_root: Path) -> None:
    """`idx_papers_year` covers per-year listings (used by the
    capability's `list_papers` filter)."""
    store = ensure_project(project_root)
    store.upsert_paper_metadata(
        _paper(arxiv_id="2401.00001", publication_year=2025).to_store_dict()
    )
    store.upsert_paper_metadata(
        _paper(arxiv_id="2402.00002", publication_year=2024).to_store_dict()
    )
    with sqlite3.connect(store.paths.db_path) as conn:
        plan = _explain(
            conn, "SELECT paper_id FROM papers WHERE publication_year = ?", (2024,)
        )
    assert "SCAN papers" not in plan, plan
    assert "idx_papers_year" in plan, plan


def test_paper_authors_name_lookup_uses_index(project_root: Path) -> None:
    """`idx_paper_authors_name` covers author-name searches."""
    store = ensure_project(project_root)
    store.upsert_paper_metadata(
        _paper(arxiv_id="2403.00003", authors=["Alice Example"]).to_store_dict()
    )
    with sqlite3.connect(store.paths.db_path) as conn:
        plan = _explain(
            conn,
            "SELECT paper_id FROM paper_authors WHERE name_normalized = ?",
            ("alice example",),
        )
    assert "SCAN" not in plan, plan
    assert "idx_paper_authors_name" in plan, plan
