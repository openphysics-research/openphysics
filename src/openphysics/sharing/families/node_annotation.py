"""The `node_annotation` family: one unit per `node_annotations` row.

Its live node reference names the annotated node; `content` travels as prose.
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
        "node": "live",
        "content": "prose",
    }
)


#: The published object's fields and their shapes.
_FIELDS: Mapping[str, _rows.Shape] = MappingProxyType(
    {
        "uid": _rows.TEXT,
        "node": _rows.TEXT,
        "content": _rows.TEXT,
        "actor": _rows.TEXT,
        "created_at": _rows.TEXT,
        "updated_at": _rows.TEXT,
    }
)


class _NodeAnnotationFamily:
    """Serializer for the human/system annotations on a node."""

    name = "node_annotation"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "unit"
    references = _REFERENCES
    APPLY: str | None = "apply_shared_node_annotations"

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        with _rows.read_connection(context) as conn:
            return tuple(
                str(row["uid"])
                for row in conn.execute(
                    "SELECT uid FROM node_annotations ORDER BY uid"
                ).fetchall()
            )

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        with _rows.read_connection(context) as conn:
            row = conn.execute(
                "SELECT * FROM node_annotations WHERE uid = ?", (str(unit_id),)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"node_annotation unit not found: {unit_id}")
            return {
                "uid": str(row["uid"]),
                "node": _rows.node_uid(conn, row["node_id"]),
                "content": row["content"],
                "actor": row["actor"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        """`node_annotations` columns; `node_id` carries the node's travel identity."""
        _rows.check_shape(payload, self.name, _FIELDS)
        return {
            "uid": _rows.require(payload, "uid", self.name),
            "node_id": payload.get("node"),
            "content": payload.get("content"),
            "actor": payload.get("actor"),
            "created_at": payload.get("created_at"),
            "updated_at": payload.get("updated_at"),
        }


FAMILY = _NodeAnnotationFamily()

#: The owner's bulk helper that takes this family's ``SharedRow``s.
APPLY = FAMILY.APPLY
