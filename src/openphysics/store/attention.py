"""Table owner for `attention_acks`, the inbox's dismissible-FYI ack-set.

The only durable state the attention summary keeps: the rest of the inbox is a
pure derivation over on-disk state (flag tips, target states, pending lessons),
so a respawn recomputes the identical queue. Acks survive respawn so a dismissed
FYI item does not reappear. Every write bumps the `attention_ack` revision, which
feeds the attention RAM cache's invalidation key, and a write that changes the
set bumps `presentation`, the revision the `presentation_state` family signs.
"""

from __future__ import annotations

import sqlite3
from typing import Sequence


class _AttentionAcksMixin:
    """Reads + writes for the dismissible-FYI ack-set."""

    def ack_attention_item(self, item_id: str) -> None:
        """Record a dismissal of the attention item `item_id` (idempotent)."""
        self._require_initialized()
        item_id = self._require_text("item_id", item_id)
        with self._write_transaction() as conn:
            inserted = conn.execute(
                "INSERT OR IGNORE INTO attention_acks (item_id) VALUES (?)",
                (item_id,),
            ).rowcount
            self._bump_revision_in_conn(conn, "attention_ack", actor="human")
            if inserted:
                self._bump_revision_in_conn(conn, "presentation", actor="human")

    def unack_attention_item(self, item_id: str) -> None:
        """Undo a dismissal so the item can resurface (idempotent)."""
        self._require_initialized()
        item_id = self._require_text("item_id", item_id)
        with self._write_transaction() as conn:
            self._unack_attention_item_in_conn(conn, item_id)

    def _unack_attention_item_in_conn(
        self, conn: sqlite3.Connection, item_id: str
    ) -> None:
        """Undo a dismissal on the caller's open write transaction.

        The connection-scoped form, so a lifecycle write that retires an ack
        (a target leaving ``completed``) commits both together — the ack-set
        and the state it describes can never disagree, even across a crash."""
        cursor = conn.execute(
            "DELETE FROM attention_acks WHERE item_id = ?", (item_id,)
        )
        if cursor.rowcount:
            self._bump_revision_in_conn(conn, "attention_ack", actor="human")
            self._bump_revision_in_conn(conn, "presentation", actor="human")

    def list_acked_attention_ids(
        self, *, conn: sqlite3.Connection | None = None
    ) -> set[str]:
        """The set of dismissed attention item ids; on ``conn``'s snapshot when handed one."""
        self._require_initialized()
        with self._reading(conn) as reading:
            return {
                row["item_id"]
                for row in reading.execute("SELECT item_id FROM attention_acks").fetchall()
            }

    def _apply_shared_attention_acks_in_conn(
        self, conn: sqlite3.Connection, item_ids: Sequence[str]
    ) -> None:
        """Record published dismissals on the caller's write transaction.

        `attention_acks`'s share of the `presentation_state` family's install
        (`sharing.md` §"Bulk helpers and their order"). Insert-or-ignore, like
        the interactive dismissal, and one revision bump when anything landed so
        the attention cache's invalidation key moves.
        """
        inserted = 0
        for item_id in item_ids:
            cleaned = str(item_id or "").strip()
            if not cleaned:
                continue
            cursor = conn.execute(
                "INSERT OR IGNORE INTO attention_acks (item_id) VALUES (?)",
                (cleaned,),
            )
            inserted += cursor.rowcount
        if inserted:
            self._bump_revision_in_conn(conn, "attention_ack", actor="human")
