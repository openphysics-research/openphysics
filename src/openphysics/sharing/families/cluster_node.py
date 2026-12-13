"""The `cluster_node` family: one unit per `cluster_nodes` row.

Membership is stored by identity, so `members` carries node uids and nested
`cluster_node` uids in their authored order.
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
        "graph": "live",
        "members": "live",
        "parent": "live",
        "cluster_id": "snapshot",
        "label": "snapshot",
        "summary": "prose",
        "quality_warnings": "prose",
    }
)


#: The published object's fields and their shapes.
_FIELDS: Mapping[str, _rows.Shape] = MappingProxyType(
    {
        "uid": _rows.TEXT,
        "cluster_id": _rows.TEXT,
        "graph": _rows.TEXT,
        "label": _rows.TEXT,
        "summary": _rows.TEXT,
        "members": _rows.TEXT_LIST,
        "parent": _rows.nullable(_rows.TEXT),
        "quality_warnings": _rows.LIST,
        "created_at": _rows.TEXT,
        "updated_at": _rows.TEXT,
    }
)


class _ClusterNodeFamily:
    """Serializer for the authored cluster records."""

    name = "cluster_node"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "unit"
    references = _REFERENCES
    APPLY: str | None = "apply_shared_cluster_nodes"

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        with _rows.read_connection(context) as conn:
            return tuple(
                str(row["uid"])
                for row in conn.execute("SELECT uid FROM cluster_nodes ORDER BY uid").fetchall()
            )

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        with _rows.read_connection(context) as conn:
            row = conn.execute(
                "SELECT * FROM cluster_nodes WHERE uid = ?", (str(unit_id),)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"cluster_node unit not found: {unit_id}")
            return {
                "uid": str(row["uid"]),
                "cluster_id": row["cluster_id"],
                "graph": _graph_uid(conn, row["cluster_graph_id"]),
                "label": row["label"],
                "summary": row["summary"],
                "members": _rows.str_list(_rows.json_list(row["member_ids"])),
                "parent": _cluster_uid(conn, row["parent_cluster_id"]),
                "quality_warnings": _rows.json_list(row["quality_warnings"]),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        """`cluster_nodes` columns; the graph and parent keys carry uids."""
        _rows.check_shape(payload, self.name, _FIELDS)
        return {
            "uid": _rows.require(payload, "uid", self.name),
            "cluster_id": payload.get("cluster_id"),
            "cluster_graph_id": payload.get("graph"),
            "label": payload.get("label"),
            "summary": payload.get("summary"),
            "member_ids": list(payload["members"]),
            "parent_cluster_id": payload.get("parent"),
            "quality_warnings": list(payload["quality_warnings"]),
            "created_at": payload.get("created_at"),
            "updated_at": payload.get("updated_at"),
        }


def _graph_uid(conn, cluster_graph_id: Any) -> str | None:
    if cluster_graph_id is None:
        return None
    row = conn.execute(
        "SELECT uid FROM cluster_graphs WHERE cluster_graph_id = ?", (str(cluster_graph_id),)
    ).fetchone()
    return None if row is None else str(row["uid"])


def _cluster_uid(conn, cluster_id: Any) -> str | None:
    if cluster_id is None:
        return None
    row = conn.execute(
        "SELECT uid FROM cluster_nodes WHERE cluster_id = ?", (str(cluster_id),)
    ).fetchone()
    return None if row is None else str(row["uid"])


FAMILY = _ClusterNodeFamily()

#: The owner's bulk helper that takes this family's ``SharedRow``s.
APPLY = FAMILY.APPLY
