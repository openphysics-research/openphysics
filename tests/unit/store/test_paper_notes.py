"""paper_notes schema tests.

The SQL schema is in place; the PostToolUse hook that inserts
rows lands later. These tests exercise the schema invariants
(FK to papers, nullable target_id, kind/column shape).
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from openphysics.store import ensure_project


def _insert_paper(conn: sqlite3.Connection) -> int:
    conn.execute(
        """
        INSERT INTO papers (
            inspire_texkey, arxiv_id, doi, folder, title, authors_json, abstract,
            publication_year, bibtex, tier, added_at, updated_at
        ) VALUES (
            'weinberg.1973', NULL, NULL, 'weinberg-1973', 'Mixing Angle',
            '["Weinberg"]', '', 1973, '', 1, '2026-04-01T00:00:00Z',
            '2026-04-01T00:00:00Z'
        )
        """
    )
    return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def test_paper_notes_columns(project_root: Path) -> None:
    store = ensure_project(project_root)
    with sqlite3.connect(store.paths.db_path) as conn:
        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(paper_notes)").fetchall()
        }
    assert columns == {
        "note_id",
        "paper_id",
        "author_role",
        "author_user",
        "file_path",
        "target_id",
        "created_at",
        "updated_at",
    }


def test_paper_notes_fk_to_papers(project_root: Path) -> None:
    store = ensure_project(project_root)
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        paper_id = _insert_paper(conn)
        conn.execute(
            "INSERT INTO paper_notes (note_id, paper_id, author_role, file_path, created_at, updated_at)"
            " VALUES ('note-1', ?, 'digester',"
            " 'literature/weinberg-1973/initial-read.md', '2026-05-01T00:00:00Z',"
            " '2026-05-01T00:00:00Z')",
            (paper_id,),
        )
        # Bogus FK should be rejected.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO paper_notes (note_id, paper_id, author_role, file_path, created_at, updated_at)"
                " VALUES ('note-bogus', 9999, 'digester',"
                " 'literature/none/note.md', '2026-05-01T00:00:00Z',"
                " '2026-05-01T00:00:00Z')"
            )


def test_paper_notes_target_id_is_nullable(project_root: Path) -> None:
    store = ensure_project(project_root)
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        paper_id = _insert_paper(conn)
        conn.execute(
            "INSERT INTO paper_notes (note_id, paper_id, author_role, file_path, target_id, created_at, updated_at)"
            " VALUES ('note-noTarget', ?, 'digester',"
            " 'literature/weinberg-1973/note.md', NULL, '2026-05-01T00:00:00Z',"
            " '2026-05-01T00:00:00Z')",
            (paper_id,),
        )
        row = conn.execute(
            "SELECT target_id FROM paper_notes WHERE note_id = 'note-noTarget'"
        ).fetchone()
        assert row[0] is None


def test_paper_notes_target_id_set_null_when_target_deleted(project_root: Path) -> None:
    store = ensure_project(project_root)
    target = store.target_create(label="Some target")
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        paper_id = _insert_paper(conn)
        conn.execute(
            "INSERT INTO paper_notes (note_id, paper_id, author_role, file_path, target_id, created_at, updated_at)"
            " VALUES ('note-T', ?, 'digester',"
            " 'literature/weinberg-1973/note.md', ?, '2026-05-01T00:00:00Z',"
            " '2026-05-01T00:00:00Z')",
            (paper_id, target["id"]),
        )
        conn.execute("DELETE FROM targets WHERE id = ?", (target["id"],))
        row = conn.execute(
            "SELECT target_id FROM paper_notes WHERE note_id = 'note-T'"
        ).fetchone()
        assert row[0] is None


@pytest.mark.parametrize(
    ("created_at", "recorded"),
    [
        ("2026-05-01T10:00:00Z", True),
        ("2026-05-01T10:00:00.250Z", True),
        ("2026-05-01T12:00:00+02:00", True),
        ("2026-05-01T09:59:59Z", False),
        ("2026-05-01T09:59:59.999Z", False),
        ("2026-05-01T11:59:59+02:00", False),
        ("not a time", False),
    ],
)
def test_a_row_counts_from_the_instant_it_was_written(
    project_root: Path, created_at: str, recorded: bool
) -> None:
    """The instant is read from whatever ISO-8601 form the row holds, so a hook's
    row with a fraction or an offset compares with a brief's ``created_at``."""
    store = ensure_project(project_root)
    with sqlite3.connect(store.paths.db_path) as conn:
        paper_id = _insert_paper(conn)
    store.insert_paper_note(
        paper_id=paper_id,
        author_role="digester",
        file_path="literature/weinberg-1973/note.md",
        created_at=created_at,
    )

    assert store.paper_note_recorded_since(
        file_path="literature/weinberg-1973/note.md", since="2026-05-01T10:00:00Z"
    ) is recorded


def test_a_row_counts_for_its_own_path_alone(project_root: Path) -> None:
    store = ensure_project(project_root)
    with sqlite3.connect(store.paths.db_path) as conn:
        paper_id = _insert_paper(conn)
    store.insert_paper_note(
        paper_id=paper_id,
        author_role="digester",
        file_path="literature/weinberg-1973/note.md",
        created_at="2026-05-01T10:00:00Z",
    )

    assert not store.paper_note_recorded_since(
        file_path="literature/weinberg-1973/other.md", since="2026-05-01T00:00:00Z"
    )
    assert not store.paper_note_recorded_since(
        file_path="literature/weinberg-1973/note.md", since="2026-05-02T00:00:00Z"
    )
