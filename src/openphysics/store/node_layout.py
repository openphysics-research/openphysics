"""Table owner for `node_layout` (extension-saved graph positions)."""

from __future__ import annotations

import math
import sqlite3
from typing import Any, Mapping, Sequence

from ..common import utc_now
from ..errors import ValidationError


class _NodeLayoutMixin:
    """Node layout (x, y) persistence for the extension graph view."""

    def get_node_layouts(self) -> dict[str, dict[str, float | None]]:
        self._require_initialized()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT n.label, nl.x, nl.y
                FROM nodes n
                LEFT JOIN node_layout nl ON nl.node_id = n.node_id
                ORDER BY n.label ASC
                """
            ).fetchall()
        return {
            row["label"]: {"x": row["x"], "y": row["y"]}
            for row in rows
        }

    def save_node_layouts(self, positions: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        self._require_initialized()
        if isinstance(positions, Mapping):
            raise ValidationError("positions must be a list of {label, x, y} records.")
        saved: list[str] = []
        now = utc_now()
        with self._write_transaction() as conn:
            for position in positions:
                if not isinstance(position, Mapping):
                    raise ValidationError("Each layout position must be a mapping.")
                label = self._require_text("label", str(position.get("label") or ""))
                try:
                    x = float(position.get("x"))
                    y = float(position.get("y"))
                except (TypeError, ValueError) as exc:
                    raise ValidationError(f"Invalid layout coordinates for {label}.") from exc
                if not math.isfinite(x) or not math.isfinite(y):
                    raise ValidationError(f"Invalid layout coordinates for {label}.")
                node_id = self._resolve_node_id(conn, label, allow_drafts=True)
                row = self._get_node_row(conn, node_id)
                conn.execute(
                    """
                    INSERT INTO node_layout (node_id, x, y, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(node_id) DO UPDATE SET x = excluded.x, y = excluded.y, updated_at = excluded.updated_at
                    """,
                    (node_id, x, y, now),
                )
                saved.append(row["label"])
            if saved:
                # The layout is part of the `presentation_state` unit.
                self._bump_revision_in_conn(conn, "presentation", actor="human")
        return {"saved": saved, "count": len(saved)}

    def list_node_layout_positions(
        self, *, conn: sqlite3.Connection | None = None
    ) -> list[dict[str, Any]]:
        """Saved viewer positions as ``{node, x, y, updated_at}``, by node uid.

        The identity-keyed read the `presentation_state` unit family publishes.
        :meth:`get_node_layouts`
        is the extension's label-keyed view of the same rows, and carries no
        ``updated_at``. ``conn`` runs the read on a caller's snapshot.
        """
        self._require_initialized()
        with self._reading(conn) as reading:
            rows = reading.execute(
                """
                SELECT n.uid AS node, nl.x, nl.y, nl.updated_at
                FROM node_layout nl
                JOIN nodes n ON n.node_id = nl.node_id
                ORDER BY n.uid ASC
                """
            ).fetchall()
        return [
            {
                "node": row["node"],
                "x": row["x"],
                "y": row["y"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]

    def _apply_shared_node_layout_in_conn(
        self, conn: sqlite3.Connection, entries: Sequence[Mapping[str, Any]]
    ) -> None:
        """Upsert published layout positions on the caller's write transaction.

        `node_layout`'s share of the `presentation_state` family's install
        (`sharing.md` §"Bulk helpers and their order"). Each entry names its
        node by uid; the row is written for whichever nodes this workspace
        holds, so a position for a node the operation did not carry places
        nothing.
        """
        for entry in entries:
            uid = str(entry.get("node") or "")
            if not uid:
                continue
            row = conn.execute(
                "SELECT node_id FROM nodes WHERE uid = ?", (uid,)
            ).fetchone()
            if row is None:
                continue
            conn.execute(
                """
                INSERT INTO node_layout (node_id, x, y, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(node_id) DO UPDATE SET
                    x = excluded.x, y = excluded.y, updated_at = excluded.updated_at
                """,
                (
                    int(row["node_id"]),
                    float(entry["x"]),
                    float(entry["y"]),
                    str(entry.get("updated_at") or utc_now()),
                ),
            )
