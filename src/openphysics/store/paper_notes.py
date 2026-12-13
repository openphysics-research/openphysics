"""Table owner for `paper_notes`: the write hook's rows and the report-time index's."""

from __future__ import annotations

import sqlite3
from pathlib import PurePosixPath
from typing import Any, Mapping, Sequence
from uuid import uuid4

from ..common import utc_now
from ..errors import NotFoundError


class _PaperNotesMixin:
    """Paper-note insert, list and recorded-since helpers."""

    def insert_paper_note(
        self,
        *,
        paper_id: int,
        author_role: str,
        file_path: str,
        author_user: str = "",
        target_id: str | None = None,
        note_id: str | None = None,
        created_at: str | None = None,
        updated_at: str | None = None,
    ) -> dict[str, Any]:
        self._require_initialized()
        ident = note_id or f"note-{uuid4().hex[:16]}"
        when = created_at or utc_now()
        modified = updated_at or when
        with self._write_transaction() as conn:
            paper_row = conn.execute(
                "SELECT paper_id FROM papers WHERE paper_id = ?",
                (int(paper_id),),
            ).fetchone()
            if paper_row is None:
                raise NotFoundError(f"Paper not found: {paper_id}")
            conn.execute(
                """
                INSERT INTO paper_notes (
                    note_id, paper_id, author_role, author_user, file_path,
                    target_id, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ident,
                    int(paper_id),
                    author_role,
                    author_user,
                    file_path,
                    target_id,
                    when,
                    modified,
                ),
            )
            # A paper's notes are part of its `literature_entry` unit.
            self._bump_revision_in_conn(conn, "literature", actor="system")
        return {
            "note_id": ident,
            "paper_id": int(paper_id),
            "author_role": author_role,
            "author_user": author_user,
            "file_path": file_path,
            "target_id": target_id,
            "created_at": when,
            "updated_at": modified,
        }

    def list_paper_notes(
        self,
        *,
        paper_id: int | None = None,
        target_id: str | None = None,
        limit: int | None = 100,
        conn: sqlite3.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Paper notes, oldest first; ``None`` reads the complete collection.

        Snapshots need all child rows, rather than a presentation page. Both
        reads use ``conn``'s snapshot when handed one.
        """
        self._require_initialized()
        clauses: list[str] = []
        params: list[Any] = []
        if paper_id is not None:
            clauses.append("paper_id = ?")
            params.append(int(paper_id))
        if target_id is not None:
            clauses.append("target_id = ?")
            params.append(target_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        paging = "" if limit is None else "LIMIT ?"
        if limit is not None:
            params.append(int(limit))
        with self._reading(conn) as reading:
            rows = reading.execute(
                f"""
                SELECT note_id, paper_id, author_role, author_user, file_path,
                       target_id, created_at, updated_at
                FROM paper_notes
                {where}
                ORDER BY created_at ASC, note_id ASC
                {paging}
                """,
                params,
            ).fetchall()
        return [
            {
                "note_id": row["note_id"],
                "paper_id": row["paper_id"],
                "author_role": row["author_role"],
                "author_user": row["author_user"],
                "file_path": row["file_path"],
                "target_id": row["target_id"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]

    def paper_note_recorded_since(self, *, file_path: str, since: str) -> bool:
        """Whether ``file_path`` has a row written at or after ``since``.

        The two are compared as instants, whatever ISO-8601 form each is
        written in: a hook's row carries the harness's event time, which may
        hold a fraction of a second or an offset. A row whose time does not
        read as one is not counted.
        """
        self._require_initialized()
        with self._reading(None) as reading:
            row = reading.execute(
                """
                SELECT 1
                FROM paper_notes
                WHERE file_path = ?
                  AND julianday(created_at) >= julianday(?)
                LIMIT 1
                """,
                (file_path, since),
            ).fetchone()
        return row is not None

    def _apply_shared_paper_notes_in_conn(
        self,
        conn: sqlite3.Connection,
        *,
        paper_id: int,
        folder: str,
        notes: Sequence[Mapping[str, Any]],
    ) -> None:
        """Write one published paper's notes on the caller's write transaction.

        `paper_notes`'s share of the `literature_entry` install (`sharing.md`
        §"Bulk helpers and their order", step 11). A note travels by ``name`` —
        its file name within the paper's folder — so the local ``file_path`` is
        rebuilt against the folder this workspace allocated. The note's Goal is a
        live reference; a Goal this workspace does not hold leaves the row
        unbound, which is what the column's ``ON DELETE SET NULL`` already means
        locally.
        """
        for note in notes:
            note_id = str(note.get("note_id") or "").strip()
            name = str(note.get("name") or "").strip()
            if not note_id or not name:
                continue
            target_id = str(note.get("target") or "").strip() or None
            if target_id is not None:
                known = conn.execute(
                    "SELECT 1 FROM targets WHERE id = ?", (target_id,)
                ).fetchone()
                if known is None:
                    target_id = None
            # The published field is "the note file's name within the paper's
            # folder", which is what the serializer writes and what the local
            # path is rebuilt from, so a separator in it is not a path here.
            name = PurePosixPath(name.replace("\\", "/")).name
            if not name:
                continue
            created_at = str(note.get("created_at") or utc_now())
            conn.execute(
                """
                INSERT INTO paper_notes (
                    note_id, paper_id, author_role, author_user, file_path,
                    target_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(note_id) DO UPDATE SET
                    paper_id = excluded.paper_id,
                    author_role = excluded.author_role,
                    author_user = excluded.author_user,
                    file_path = excluded.file_path,
                    target_id = excluded.target_id,
                    created_at = excluded.created_at,
                    updated_at = excluded.updated_at
                """,
                (
                    note_id,
                    int(paper_id),
                    str(note.get("author_role") or ""),
                    str(note.get("author_user") or ""),
                    f"literature/{folder}/{name}",
                    target_id,
                    created_at,
                    str(note.get("updated_at") or created_at),
                ),
            )

    def _reparent_shared_paper_notes_in_conn(
        self,
        conn: sqlite3.Connection,
        *,
        paper_id: int,
        old_folder: str,
        new_folder: str,
    ) -> None:
        """Move one paper's note paths onto the folder its projection moved to.

        A shared install that raises a row's `paper_key` reallocates
        `papers.folder`, and the caller moves the directory in the `finishing`
        phase; the rows naming files inside it move here, in the same write, so
        a note this workspace authored keeps a path that resolves.
        """
        conn.execute(
            """
            UPDATE paper_notes
            SET file_path = ? || substr(file_path, ?)
            WHERE paper_id = ? AND file_path LIKE ? ESCAPE '\\'
            """,
            (
                f"literature/{new_folder}/",
                len(f"literature/{old_folder}/") + 1,
                int(paper_id),
                f"literature/{_like_escape(old_folder)}/%",
            ),
        )


def _like_escape(value: str) -> str:
    """Escape the LIKE wildcards a folder name may legitimately contain."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
