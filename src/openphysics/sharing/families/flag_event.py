"""The `flag_event` family: one unit per `flag_history` row.

The family carries a node reference, any source node and judgment reference,
and the reason as prose.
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
        "source_node": "live",
        "judgment": "live",
        "reason": "prose",
    }
)


#: The published object's fields and their shapes.
_FIELDS: Mapping[str, _rows.Shape] = MappingProxyType(
    {
        "uid": _rows.TEXT,
        "node": _rows.TEXT,
        "action": _rows.TEXT,
        "reason": _rows.nullable(_rows.TEXT),
        "source_node": _rows.nullable(_rows.TEXT),
        "actor": _rows.TEXT,
        "author_user": _rows.TEXT,
        "judgment": _rows.nullable(_rows.TEXT),
        "created_at": _rows.TEXT,
    }
)


class _FlagEventFamily:
    """Serializer for the flag and unflag history a repair pass reads."""

    name = "flag_event"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "unit"
    references = _REFERENCES
    APPLY: str | None = "apply_shared_flag_events"

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        with _rows.read_connection(context) as conn:
            return tuple(
                str(row["uid"])
                for row in conn.execute("SELECT uid FROM flag_history ORDER BY uid").fetchall()
            )

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        with _rows.read_connection(context) as conn:
            row = conn.execute(
                "SELECT * FROM flag_history WHERE uid = ?", (str(unit_id),)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"flag_event unit not found: {unit_id}")
            return {
                "uid": str(row["uid"]),
                "node": _rows.node_uid(conn, row["node_id"]),
                "action": row["action"],
                "reason": row["reason"],
                "source_node": _rows.node_uid(conn, row["source_node_id"]),
                "actor": row["actor"],
                "author_user": row["author_user"],
                "judgment": row["judgment_id"],
                "created_at": row["created_at"],
            }

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        """`flag_history` columns; the two node keys carry travel identities."""
        _rows.check_shape(payload, self.name, _FIELDS)
        return {
            "uid": _rows.require(payload, "uid", self.name),
            "node_id": payload.get("node"),
            "action": payload.get("action"),
            "reason": payload.get("reason"),
            "source_node_id": payload.get("source_node"),
            "actor": payload.get("actor"),
            "author_user": payload.get("author_user"),
            "judgment_id": payload.get("judgment"),
            "created_at": payload.get("created_at"),
        }


FAMILY = _FlagEventFamily()

#: The owner's bulk helper that takes this family's ``SharedRow``s.
APPLY = FAMILY.APPLY
