"""The `node` family: one unit per `nodes` row, prenode or stable.

The published `kind` and the `node_assessment` family's `locked` are the two
halves the `nodes.status` column is rebuilt from on the receiving side.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from ...errors import NotFoundError
from ..types import CaptureContext, FamilyCategory, FamilyShape, ReferenceKind, SharedRow
from . import _rows


_REFERENCES: Mapping[str, ReferenceKind] = MappingProxyType(
    {
        "dependencies": "live",
        "target": "live",
        "provenance_report": "live",
        "origin_report": "live",
        "label": "snapshot",
        "paper_references": "snapshot",
        "origin_role_set": "snapshot",
        "description": "prose",
        "content": "prose",
        "notes": "prose",
    }
)


#: The published object's fields and their shapes.
_FIELDS: Mapping[str, _rows.Shape] = MappingProxyType(
    {
        "uid": _rows.TEXT,
        "kind": _rows.one_of("prenode", "stable"),
        "label": _rows.TEXT,
        "description": _rows.TEXT,
        "content": _rows.TEXT,
        "notes": _rows.TEXT,
        "paper_references": _rows.TEXT_LIST,
        "dependencies": _rows.TEXT_LIST,
        "tags": _rows.TEXT_LIST,
        "variables_introduced": _rows.TEXT_LIST,
        "variables_used": _rows.TEXT_LIST,
        "assumptions": _rows.TEXT_LIST,
        "target": _rows.TEXT,
        "revision": _rows.INTEGER,
        "origin_role_set": _rows.nullable(_rows.TEXT),
        "provenance_report": _rows.nullable(_rows.TEXT),
        "origin_report": _rows.nullable(_rows.TEXT),
        "author_user": _rows.TEXT,
        "created_at": _rows.TEXT,
        "created_by": _rows.TEXT,
        "updated_at": _rows.TEXT,
        "status_changed_at": _rows.TEXT,
        "status_changed_by": _rows.TEXT,
    }
)


class _NodeFamily:
    """Serializer for the scientific nodes, prenodes included."""

    name = "node"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "unit"
    references = _REFERENCES
    APPLY: str | None = "apply_shared_nodes"

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        with _rows.read_connection(context) as conn:
            return tuple(
                str(row["uid"])
                for row in conn.execute("SELECT uid FROM nodes ORDER BY uid").fetchall()
            )

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        with _rows.read_connection(context) as conn:
            row = conn.execute(
                "SELECT * FROM nodes WHERE uid = ?", (str(unit_id),)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"node unit not found: {unit_id}")
            node_id = int(row["node_id"])
            return {
                "uid": str(row["uid"]),
                "kind": "prenode" if row["status"] == "prenode" else "stable",
                "label": row["label"],
                "description": row["description"],
                "content": row["content"],
                "notes": row["notes"],
                "paper_references": _rows.json_list(row["paper_references"]),
                "dependencies": _dependencies(conn, node_id),
                "tags": _column(conn, "SELECT tag FROM tags WHERE node_id = ? ORDER BY tag", node_id),
                "variables_introduced": _variables(conn, node_id, "introduced"),
                "variables_used": _variables(conn, node_id, "used"),
                "assumptions": _column(
                    conn,
                    "SELECT assumption FROM node_assumptions WHERE node_id = ? ORDER BY assumption",
                    node_id,
                ),
                "target": row["target_id"],
                "revision": int(row["revision"]),
                "origin_role_set": row["origin_role_set"],
                "provenance_report": row["provenance_report_id"],
                "origin_report": row["origin_report_id"],
                "author_user": row["author_user"],
                "created_at": row["created_at"],
                "created_by": row["created_by"],
                "updated_at": row["updated_at"],
                "status_changed_at": row["status_changed_at"],
                "status_changed_by": row["status_changed_by"],
            }

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        """`nodes` columns plus the four child collections, by table name.

        `status` carries the `prenode` / `provisional` half of the inverse; the
        `locked` half arrives with the node's `node_assessment`.
        """
        _rows.check_shape(payload, self.name, _FIELDS)
        kind = payload.get("kind")
        variables = [
            {"variable": value, "role": "introduced"}
            for value in payload["variables_introduced"]
        ] + [
            {"variable": value, "role": "used"} for value in payload["variables_used"]
        ]
        return {
            "uid": _rows.require(payload, "uid", self.name),
            "label": payload.get("label"),
            "description": payload.get("description"),
            "content": payload.get("content"),
            "notes": payload.get("notes"),
            "paper_references": list(payload["paper_references"]),
            "status": "prenode" if kind == "prenode" else "provisional",
            "target_id": payload.get("target"),
            "revision": payload["revision"],
            "origin_role_set": payload.get("origin_role_set"),
            "provenance_report_id": payload.get("provenance_report"),
            "origin_report_id": payload.get("origin_report"),
            "author_user": payload.get("author_user"),
            "created_at": payload.get("created_at"),
            "created_by": payload.get("created_by"),
            "updated_at": payload.get("updated_at"),
            "status_changed_at": payload.get("status_changed_at"),
            "status_changed_by": payload.get("status_changed_by"),
            "dependencies": list(payload["dependencies"]),
            "tags": list(payload["tags"]),
            "node_variables": variables,
            "node_assumptions": list(payload["assumptions"]),
        }


def _column(conn, sql: str, node_id: int) -> list[str]:
    return [str(row[0]) for row in conn.execute(sql, (node_id,)).fetchall()]


def _variables(conn, node_id: int, role: str) -> list[str]:
    return [
        str(row["variable"])
        for row in conn.execute(
            "SELECT variable FROM node_variables WHERE node_id = ? AND role = ? "
            "ORDER BY variable",
            (node_id, role),
        ).fetchall()
    ]


def _dependencies(conn, node_id: int) -> list[str]:
    return [
        str(row["uid"])
        for row in conn.execute(
            """
            SELECT n.uid AS uid
            FROM dependencies d
            JOIN nodes n ON n.node_id = d.depends_on_node_id
            WHERE d.node_id = ?
            ORDER BY n.uid
            """,
            (node_id,),
        ).fetchall()
    ]


FAMILY = _NodeFamily()

#: The owner's bulk helper that takes this family's ``SharedRow``s.
APPLY = FAMILY.APPLY
