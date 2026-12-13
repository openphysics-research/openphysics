"""Node and graph read composition (no table ownership)."""

from __future__ import annotations

import sqlite3
from collections import Counter

from ..common import DraftHandleRecord, NodeRecord
from ..errors import NotFoundError, ValidationError
from .flag_state import FlagState, flag_states, flagged_stable_labels, own_flag_state
from .node_models import GraphIndex, HumanNodeDetail, NodeDetail, NodeLinkRecord


class _NodeReadsMixin:
    """Read-only composition of node + graph views."""

    def list_nodes(self) -> list[NodeRecord]:
        self._require_initialized()
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM nodes ORDER BY label ASC").fetchall()
            return self._load_nodes(conn, rows)

    def count_nodes(self) -> int:
        """Total node count without materializing rows."""
        self._require_initialized()
        with self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0])

    def flagged_node_labels(self) -> list[str]:
        """Labels of currently-flagged stable nodes, in label order.

        The listing surfaces that warn about flagged nodes need only the labels.
        """
        self._require_initialized()
        with self._connect() as conn:
            return flagged_stable_labels(conn)

    def get_node(self, label: str) -> NodeDetail | DraftHandleRecord:
        self._require_initialized()
        with self._connect() as conn:
            if self._is_draft_label(label):
                draft_handle = self._normalize_draft_handle(label)
                draft_row = self._get_draft_row(conn, draft_handle)
                if draft_row is None:
                    raise NotFoundError(f"Draft handle not found: {draft_handle}")
                return self._draft_record(conn, draft_row)

            node_id = self._resolve_node_id(conn, label, allow_drafts=False)
            node = self._load_node(conn, node_id)
            provenance_summary = dict(
                Counter(
                    row["backend"]
                    for row in conn.execute(
                        "SELECT backend FROM provenance WHERE node_id = ?",
                        (node_id,),
                    ).fetchall()
                )
            )
            draft_row = conn.execute(
                """
                SELECT dh.*
                FROM draft_handles dh
                JOIN draft_resolution_targets drt ON drt.draft_handle = dh.draft_handle
                WHERE drt.resolved_node_id = ?
                ORDER BY dh.draft_handle ASC
                LIMIT 1
                """,
                (node_id,),
            ).fetchone()
            detail = NodeDetail(node=node, provenance_summary=provenance_summary)
            if draft_row is not None:
                detail.draft_handle = draft_row["draft_handle"]
                detail.draft_resolution_state = draft_row["resolution_state"]
                detail.draft_target_labels = self._load_draft_target_labels(conn, draft_row["draft_handle"])
            detail.annotations = self._load_annotations(conn, node_id)
            if node.flagged:
                detail.active_flag_judgment = self._load_active_flag_judgment(conn, node_id)
            if node.flag_source == "direct":
                detail.flag_token = self._own_flag_token(conn, own_flag_state(self._get_node_row(conn, node_id)))
            return detail

    def get_node_full(self, label: str) -> HumanNodeDetail | DraftHandleRecord:
        self._require_initialized()
        with self._connect() as conn:
            if self._is_draft_label(label):
                draft_handle = self._normalize_draft_handle(label)
                draft_row = self._get_draft_row(conn, draft_handle)
                if draft_row is None:
                    raise NotFoundError(f"Draft handle not found: {draft_handle}")
                target_labels = self._load_draft_target_labels(conn, draft_handle)
                if draft_row["origin_node_id"] is not None and (
                    draft_row["resolution_state"] != "resolved" or len(target_labels) <= 1
                ):
                    return self._load_human_node_detail(conn, draft_row["origin_node_id"], draft_row=draft_row)
                return self._draft_record(conn, draft_row)

            node_id = self._resolve_node_id(conn, label, allow_drafts=False)
            draft_row = conn.execute(
                """
                SELECT dh.*
                FROM draft_handles dh
                JOIN draft_resolution_targets drt ON drt.draft_handle = dh.draft_handle
                WHERE drt.resolved_node_id = ?
                ORDER BY dh.draft_handle ASC
                LIMIT 1
                """,
                (node_id,),
            ).fetchone()
            return self._load_human_node_detail(conn, node_id, draft_row=draft_row)

    def get_graph_index(self) -> GraphIndex:
        self._require_initialized()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT *
                FROM nodes
                WHERE status IN ('provisional', 'verified', 'locked')
                ORDER BY CASE status
                    WHEN 'locked' THEN 0
                    WHEN 'verified' THEN 1
                    ELSE 2
                END, label ASC
                """
            ).fetchall()
            nodes = self._load_nodes(conn, rows)
            total = len(nodes)
            counts = Counter(node.status for node in nodes)
            flagged_count = sum(1 for node in nodes if node.flagged)
            roots = conn.execute(
                """
                SELECT COUNT(*)
                FROM nodes n
                WHERE n.status IN ('provisional', 'verified', 'locked')
                  AND NOT EXISTS (
                      SELECT 1 FROM dependencies d WHERE d.node_id = n.node_id
                  )
                """
            ).fetchone()[0]
            leaves = conn.execute(
                """
                SELECT COUNT(*)
                FROM nodes n
                WHERE n.status IN ('provisional', 'verified', 'locked')
                  AND NOT EXISTS (
                      SELECT 1
                      FROM dependencies d
                      JOIN nodes child ON child.node_id = d.node_id
                      WHERE d.depends_on_node_id = n.node_id
                        AND child.status IN ('provisional', 'verified', 'locked')
                  )
                """
            ).fetchone()[0]
            open_drafts = conn.execute(
                "SELECT COUNT(*) FROM draft_handles WHERE resolution_state = 'open'"
            ).fetchone()[0]
        return GraphIndex(
            nodes=nodes,
            summary={
                "total_stable_nodes": total,
                "locked": counts.get("locked", 0),
                "verified": counts.get("verified", 0),
                "provisional": counts.get("provisional", 0),
                "flagged": flagged_count,
                "roots": roots,
                "leaves": leaves,
                "open_drafts": open_drafts,
            },
        )

    def _node_link_rows(
        self,
        conn: sqlite3.Connection,
        node_id: int,
        *,
        direction: str,
    ) -> list[sqlite3.Row]:
        if direction == "dependencies":
            query = """
                SELECT n.node_id, n.label, n.status
                FROM dependencies d
                JOIN nodes n ON n.node_id = d.depends_on_node_id
                WHERE d.node_id = ?
                ORDER BY n.label ASC
            """
        elif direction == "dependents":
            query = """
                SELECT n.node_id, n.label, n.status
                FROM dependencies d
                JOIN nodes n ON n.node_id = d.node_id
                WHERE d.depends_on_node_id = ?
                  AND n.status != 'prenode'
                ORDER BY n.label ASC
            """
        else:
            raise ValidationError("direction must be 'dependencies' or 'dependents'")
        return conn.execute(query, (node_id,)).fetchall()

    @staticmethod
    def _node_link_records(
        rows: list[sqlite3.Row], flags: dict[int, FlagState],
    ) -> list[NodeLinkRecord]:
        return [
            NodeLinkRecord(
                label=row["label"],
                status=row["status"],
                flagged=flags[row["node_id"]].flagged,
                flag_reason=flags[row["node_id"]].reason,
                flag_source=flags[row["node_id"]].source,
                flag_inherited_from=flags[row["node_id"]].inherited_from_label,
            )
            for row in rows
        ]
