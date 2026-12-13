"""The `cluster_graph` family: one unit per `cluster_graphs` row.

The authored `cluster_graph:<slug>` id is a local naming convention and travels
as a snapshot; the uid is the identity.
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
        "cluster_graph_id": "snapshot",
        "label": "snapshot",
    }
)


#: The published object's fields and their shapes.
_FIELDS: Mapping[str, _rows.Shape] = MappingProxyType(
    {
        "uid": _rows.TEXT,
        "cluster_graph_id": _rows.TEXT,
        "label": _rows.TEXT,
        "created_at": _rows.TEXT,
        "updated_at": _rows.TEXT,
    }
)


class _ClusterGraphFamily:
    """Serializer for the authored Cartographer graphs."""

    name = "cluster_graph"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "unit"
    references = _REFERENCES
    APPLY: str | None = "apply_shared_cluster_graphs"

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        with _rows.read_connection(context) as conn:
            return tuple(
                str(row["uid"])
                for row in conn.execute("SELECT uid FROM cluster_graphs ORDER BY uid").fetchall()
            )

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        with _rows.read_connection(context) as conn:
            row = conn.execute(
                "SELECT * FROM cluster_graphs WHERE uid = ?", (str(unit_id),)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"cluster_graph unit not found: {unit_id}")
            return {
                "uid": str(row["uid"]),
                "cluster_graph_id": row["cluster_graph_id"],
                "label": row["label"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        """`cluster_graphs` columns."""
        _rows.check_shape(payload, self.name, _FIELDS)
        return {
            "uid": _rows.require(payload, "uid", self.name),
            "cluster_graph_id": payload.get("cluster_graph_id"),
            "label": payload.get("label"),
            "created_at": payload.get("created_at"),
            "updated_at": payload.get("updated_at"),
        }


FAMILY = _ClusterGraphFamily()

#: The owner's bulk helper that takes this family's ``SharedRow``s.
APPLY = FAMILY.APPLY
