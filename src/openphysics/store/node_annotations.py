"""Table owner for `node_annotations`."""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping, Sequence

from ..common import Actor, utc_now
from ._internal import new_uid
from ..errors import NotFoundError
from .node_models import AnnotationRecord


class _NodeAnnotationsMixin:
    """Annotation CRUD + row helpers; writes through `change_log`."""

    def annotate_node(self, *, label: str, content: str, actor: Actor = "human") -> dict[str, Any]:
        self._require_initialized()
        content = self._require_text("content", content)
        with self._write_transaction() as conn:
            node_id = self._resolve_node_id(conn, label, allow_drafts=False)
            row = self._get_node_row(conn, node_id)
            now = utc_now()
            conn.execute(
                """
                INSERT INTO node_annotations (uid, node_id, content, actor, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (new_uid("ann"), node_id, content, actor, now, now),
            )
            annotation_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            self._log_change(conn, node_id, row["label"], "annotate", actor, new_value=content, created_at=now)
            annotation = self._get_annotation(conn, annotation_id)
        return annotation

    def update_annotation(
        self,
        *,
        annotation_id: int,
        content: str,
        actor: Actor = "human",
        label: str | None = None,
    ) -> dict[str, Any]:
        self._require_initialized()
        content = self._require_text("content", content)
        with self._write_transaction() as conn:
            existing = self._get_annotation_row(conn, annotation_id)
            node_row = self._get_node_row(conn, existing["node_id"])
            if label is not None and node_row["label"] != label:
                raise NotFoundError(
                    f"Annotation {annotation_id} does not belong to node {label!r}."
                )
            now = utc_now()
            conn.execute(
                "UPDATE node_annotations SET content = ?, updated_at = ? WHERE annotation_id = ?",
                (content, now, annotation_id),
            )
            self._log_change(
                conn,
                existing["node_id"],
                node_row["label"],
                "update_annotation",
                actor,
                field="content",
                old_value=existing["content"],
                new_value=content,
                created_at=now,
            )
            annotation = self._get_annotation(conn, annotation_id)
        return annotation

    def delete_annotation(
        self,
        *,
        annotation_id: int,
        actor: Actor = "human",
        label: str | None = None,
    ) -> dict[str, Any]:
        self._require_initialized()
        with self._write_transaction() as conn:
            existing = self._get_annotation_row(conn, annotation_id)
            node_row = self._get_node_row(conn, existing["node_id"])
            if label is not None and node_row["label"] != label:
                raise NotFoundError(
                    f"Annotation {annotation_id} does not belong to node {label!r}."
                )
            now = utc_now()
            conn.execute("DELETE FROM node_annotations WHERE annotation_id = ?", (annotation_id,))
            self._log_change(
                conn,
                existing["node_id"],
                node_row["label"],
                "delete_annotation",
                actor,
                old_value=existing["content"],
                created_at=now,
            )
        return {"annotation_id": annotation_id, "deleted": True}

    def _load_annotations(self, conn: sqlite3.Connection, node_id: int) -> list[AnnotationRecord]:
        return [
            AnnotationRecord(
                annotation_id=row["annotation_id"],
                content=row["content"],
                actor=row["actor"],
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )
            for row in conn.execute(
                """
                SELECT annotation_id, content, actor, created_at, updated_at
                FROM node_annotations
                WHERE node_id = ?
                ORDER BY created_at ASC, annotation_id ASC
                """,
                (node_id,),
            ).fetchall()
        ]

    def _get_annotation_row(self, conn: sqlite3.Connection, annotation_id: int) -> sqlite3.Row:
        row = conn.execute(
            """
            SELECT annotation_id, node_id, content, actor, created_at, updated_at
            FROM node_annotations
            WHERE annotation_id = ?
            """,
            (annotation_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Annotation not found: {annotation_id}")
        return row

    def _get_annotation(self, conn: sqlite3.Connection, annotation_id: int) -> dict[str, Any]:
        row = self._get_annotation_row(conn, annotation_id)
        return {
            "annotation_id": row["annotation_id"],
            "node_id": row["node_id"],
            "content": row["content"],
            "actor": row["actor"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    # --- shared-material install ------------------------------------------

    def apply_shared_node_annotations(
        self, rows: Sequence[Mapping[str, Any]]
    ) -> None:
        """Write one `node_annotations` row per `node_annotation` unit.

        `uid` is a portable identity, so the write is an upsert; `node_id`
        arrives as the annotated node's uid and resolves to the local row id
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
                    INSERT INTO node_annotations (
                        uid, node_id, content, actor, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(uid) DO UPDATE SET
                        node_id = excluded.node_id,
                        content = excluded.content,
                        actor = excluded.actor,
                        created_at = excluded.created_at,
                        updated_at = excluded.updated_at
                    """,
                    (
                        uid,
                        self._shared_node_id(
                            index, row.get("node_id"), subject=f"annotation {uid}"
                        ),
                        row.get("content"),
                        row.get("actor"),
                        row.get("created_at"),
                        row.get("updated_at"),
                    ),
                )

    def delete_shared_node_annotations(self, unit_ids: Sequence[str]) -> None:
        """Delete the `node_annotations` rows a sharing install's result drops.

        One row per `node_annotation` unit, by its portable identity (sharing.md
        §"Bulk helpers and their order").
        """
        ids = sorted({str(unit_id) for unit_id in unit_ids})
        if not ids:
            return
        with self._write_transaction() as conn:
            conn.executemany(
                "DELETE FROM node_annotations WHERE uid = ?", [(unit_id,) for unit_id in ids]
            )
