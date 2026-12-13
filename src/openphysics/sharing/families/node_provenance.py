"""The `node_provenance` family: one unit per `provenance` row.

The node and session are live references; input, output and library values are
snapshots.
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
        "session": "live",
        "input": "snapshot",
        "output": "snapshot",
        "libraries": "snapshot",
    }
)


#: The published object's fields and their shapes.
_FIELDS: Mapping[str, _rows.Shape] = MappingProxyType(
    {
        "uid": _rows.TEXT,
        "node": _rows.TEXT,
        "backend": _rows.TEXT,
        "input": _rows.TEXT,
        "output": _rows.TEXT,
        "libraries": _rows.LIST,
        "session": _rows.nullable(_rows.TEXT),
        "created_at": _rows.TEXT,
    }
)


class _NodeProvenanceFamily:
    """Serializer for the recorded calculation inputs and outputs."""

    name = "node_provenance"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "unit"
    references = _REFERENCES
    APPLY: str | None = "apply_shared_node_provenance"

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        with _rows.read_connection(context) as conn:
            return tuple(
                str(row["uid"])
                for row in conn.execute("SELECT uid FROM provenance ORDER BY uid").fetchall()
            )

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        with _rows.read_connection(context) as conn:
            row = conn.execute(
                "SELECT * FROM provenance WHERE uid = ?", (str(unit_id),)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"node_provenance unit not found: {unit_id}")
            return {
                "uid": str(row["uid"]),
                "node": _rows.node_uid(conn, row["node_id"]),
                "backend": row["backend"],
                "input": row["input"],
                "output": row["output"],
                "libraries": _rows.json_list(row["libraries_json"]),
                "session": row["session_id"],
                "created_at": row["created_at"],
            }

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        """`provenance` columns; `node_id` carries the node's travel identity."""
        _rows.check_shape(payload, self.name, _FIELDS)
        return {
            "uid": _rows.require(payload, "uid", self.name),
            "node_id": payload.get("node"),
            "backend": payload.get("backend"),
            "input": payload.get("input"),
            "output": payload.get("output"),
            "libraries_json": list(payload["libraries"]),
            "session_id": payload.get("session"),
            "created_at": payload.get("created_at"),
        }


FAMILY = _NodeProvenanceFamily()

#: The owner's bulk helper that takes this family's ``SharedRow``s.
APPLY = FAMILY.APPLY
