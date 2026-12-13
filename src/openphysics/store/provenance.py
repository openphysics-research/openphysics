"""Table owner for `provenance`."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Mapping, Sequence

from ..common import utc_now
from ..errors import ValidationError
from ._internal import new_uid
from .node_models import ProvenanceRecord


class _ProvenanceMixin:
    """Provenance writes/reads, including passive-provenance attribution."""

    def get_provenance_count(self, label: str) -> int:
        self._require_initialized()
        with self._connect() as conn:
            node_id = self._resolve_node_id(conn, label, allow_drafts=False)
            return conn.execute(
                "SELECT COUNT(*) FROM provenance WHERE node_id = ?",
                (node_id,),
            ).fetchone()[0]

    def record_provenance(
        self,
        *,
        label: str,
        backend: str,
        input_text: str,
        output_text: str,
        libraries: Sequence[str] | None = None,
        session_id: str | None = None,
    ) -> None:
        """Record one computation behind a stable node. ``libraries`` nested
        deeper than the sharing bound is refused."""
        from ..sharing.canonical import NESTING_BOUND, nesting

        self._require_initialized()
        if nesting(list(libraries or [])) > NESTING_BOUND:
            # The bound's refusal at a writer, the sharing
            # library's sentence.
            raise ValidationError(f"{'libraries'!r} nests deeper than {NESTING_BOUND} levels")
        with self._write_transaction() as conn:
            node_id = self._resolve_node_id(conn, label, allow_drafts=False)
            conn.execute(
                """
                INSERT INTO provenance (uid, node_id, backend, input, output, libraries_json, session_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_uid("prov"),
                    node_id,
                    backend,
                    input_text,
                    output_text,
                    json.dumps(list(libraries or [])),
                    session_id,
                    utc_now(),
                ),
            )
            self._bump_revision_in_conn(conn, "graph", actor="system")

    def record_passive_provenance(
        self,
        *,
        session_id: str,
        turn_id: str,
        backend: str,
        input_text: str,
        output_text: str,
        libraries: Sequence[str] | None = None,
    ) -> int:
        self._require_initialized()
        inserted = 0
        libraries_json = json.dumps(list(libraries or []))
        with self._write_transaction() as conn:
            node_rows = conn.execute(
                """
                SELECT DISTINCT n.node_id
                FROM change_log c
                JOIN nodes n ON n.node_id = c.node_id
                WHERE c.session_id = ?
                  AND c.turn_id = ?
                  AND n.status != 'prenode'
                """,
                (session_id, turn_id),
            ).fetchall()
            for row in node_rows:
                exists = conn.execute(
                    """
                    SELECT 1
                    FROM provenance
                    WHERE node_id = ?
                      AND backend = ?
                      AND input = ?
                      AND output = ?
                      AND libraries_json = ?
                    """,
                    (row["node_id"], backend, input_text, output_text, libraries_json),
                ).fetchone()
                if exists is not None:
                    continue
                conn.execute(
                    """
                    INSERT INTO provenance (uid, node_id, backend, input, output, libraries_json, session_id, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_uid("prov"),
                        row["node_id"],
                        backend,
                        input_text,
                        output_text,
                        libraries_json,
                        session_id,
                        utc_now(),
                    ),
                )
                inserted += 1
            if inserted:
                self._bump_revision_in_conn(conn, "graph", actor="system")
        return inserted

    def get_passive_provenance_targets(self, *, session_id: str, turn_id: str) -> dict[str, int]:
        self._require_initialized()
        with self._connect() as conn:
            stable_count = conn.execute(
                """
                SELECT COUNT(DISTINCT n.node_id)
                FROM change_log c
                JOIN nodes n ON n.node_id = c.node_id
                WHERE c.session_id = ?
                  AND c.turn_id = ?
                  AND n.status != 'prenode'
                """,
                (session_id, turn_id),
            ).fetchone()[0]
            prenode_count = conn.execute(
                """
                SELECT COUNT(DISTINCT n.node_id)
                FROM change_log c
                JOIN nodes n ON n.node_id = c.node_id
                WHERE c.session_id = ?
                  AND c.turn_id = ?
                  AND n.status = 'prenode'
                """,
                (session_id, turn_id),
            ).fetchone()[0]
        return {
            "stable_count": stable_count,
            "prenode_count": prenode_count,
        }

    def _load_provenance_records(self, conn: sqlite3.Connection, node_id: int) -> list[ProvenanceRecord]:
        records: list[ProvenanceRecord] = []
        rows = conn.execute(
            """
            SELECT provenance_id, backend, input, output, libraries_json, session_id, created_at
            FROM provenance
            WHERE node_id = ?
            ORDER BY created_at ASC, provenance_id ASC
            """,
            (node_id,),
        ).fetchall()
        for row in rows:
            try:
                libraries = json.loads(row["libraries_json"] or "[]")
            except json.JSONDecodeError:
                libraries = []
            if not isinstance(libraries, list):
                libraries = []
            records.append(
                ProvenanceRecord(
                    provenance_id=row["provenance_id"],
                    backend=row["backend"],
                    input=row["input"],
                    output=row["output"],
                    libraries=[str(item) for item in libraries if isinstance(item, str)],
                    session_id=row["session_id"],
                    created_at=row["created_at"],
                )
            )
        return records

    # --- shared-material install ------------------------------------------

    def apply_shared_node_provenance(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """Write one `provenance` row per `node_provenance` unit.

        `uid` is a portable identity, so the write is an upsert; `node_id`
        arrives as the node's uid and resolves to the local row id
        (sharing.md §"Bulk helpers and their order").
        """
        if not rows:
            return
        with self._write_transaction() as conn:
            index = self._node_ids_by_uid(conn)
            for row in rows:
                uid = str(row["uid"])
                conn.execute(
                    """
                    INSERT INTO provenance (
                        uid, node_id, backend, input, output, libraries_json,
                        session_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(uid) DO UPDATE SET
                        node_id = excluded.node_id,
                        backend = excluded.backend,
                        input = excluded.input,
                        output = excluded.output,
                        libraries_json = excluded.libraries_json,
                        session_id = excluded.session_id,
                        created_at = excluded.created_at
                    """,
                    (
                        uid,
                        self._shared_node_id(
                            index, row.get("node_id"), subject=f"provenance {uid}"
                        ),
                        row.get("backend"),
                        row.get("input"),
                        row.get("output"),
                        json.dumps(list(row.get("libraries_json") or [])),
                        row.get("session_id"),
                        row.get("created_at"),
                    ),
                )

    def delete_shared_node_provenance(self, unit_ids: Sequence[str]) -> None:
        """Delete the `provenance` rows a sharing install's result drops.

        One row per `node_provenance` unit, by its portable identity (sharing.md
        §"Bulk helpers and their order").
        """
        ids = sorted({str(unit_id) for unit_id in unit_ids})
        if not ids:
            return
        with self._write_transaction() as conn:
            conn.executemany(
                "DELETE FROM provenance WHERE uid = ?", [(unit_id,) for unit_id in ids]
            )
