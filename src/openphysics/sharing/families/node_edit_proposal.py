"""The `node_edit_proposal` family: one unit per `node_edit_proposals` row.

A null proposed value means the field was not proposed, which is not the same as
proposing an empty one, so nulls travel as nulls.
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
        "subject": "live",
        "subject_label_snapshot": "snapshot",
        "base_hash": "snapshot",
        "proposer": "snapshot",
        "dependencies": "snapshot",
        "content": "prose",
        "description": "prose",
        "rationale": "prose",
    }
)

#: The proposed list-valued fields, each a JSON array column or NULL.
_LIST_FIELDS = (
    "dependencies",
    "variables_introduced",
    "variables_used",
    "assumptions",
)


#: The published object's fields and their shapes.
_FIELDS: Mapping[str, _rows.Shape] = MappingProxyType(
    {
        "uid": _rows.TEXT,
        "subject": _rows.TEXT,
        "subject_label_snapshot": _rows.TEXT,
        "content": _rows.nullable(_rows.TEXT),
        "description": _rows.nullable(_rows.TEXT),
        "dependencies": _rows.nullable(_rows.TEXT_LIST),
        "variables_introduced": _rows.nullable(_rows.TEXT_LIST),
        "variables_used": _rows.nullable(_rows.TEXT_LIST),
        "assumptions": _rows.nullable(_rows.TEXT_LIST),
        "base_hash": _rows.TEXT,
        "rationale": _rows.TEXT,
        "proposer": _rows.TEXT,
        "created_at": _rows.TEXT,
    }
)


class _NodeEditProposalFamily:
    """Serializer for the pending node-edit vestibule."""

    name = "node_edit_proposal"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "unit"
    references = _REFERENCES
    APPLY: str | None = "apply_shared_node_edit_proposals"

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        with _rows.read_connection(context) as conn:
            return tuple(
                str(row["uid"])
                for row in conn.execute(
                    "SELECT uid FROM node_edit_proposals ORDER BY uid"
                ).fetchall()
            )

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        with _rows.read_connection(context) as conn:
            row = conn.execute(
                "SELECT * FROM node_edit_proposals WHERE uid = ?", (str(unit_id),)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"node_edit_proposal unit not found: {unit_id}")
            unit: dict[str, Any] = {
                "uid": str(row["uid"]),
                "subject": _rows.node_uid(conn, row["subject_node_id"]),
                "subject_label_snapshot": row["subject_label_snapshot"],
                "content": row["content"],
                "description": row["description"],
                "base_hash": row["base_hash"],
                "rationale": row["rationale"],
                "proposer": row["proposer"],
                "created_at": row["created_at"],
            }
            for field in _LIST_FIELDS:
                unit[field] = _rows.optional_json_list(row[field])
            return unit

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        """`node_edit_proposals` columns; `subject_node_id` carries a uid."""
        _rows.check_shape(payload, self.name, _FIELDS)
        row: dict[str, Any] = {
            "uid": _rows.require(payload, "uid", self.name),
            "subject_node_id": payload.get("subject"),
            "subject_label_snapshot": payload.get("subject_label_snapshot"),
            "content": payload.get("content"),
            "description": payload.get("description"),
            "base_hash": payload.get("base_hash"),
            "rationale": payload.get("rationale"),
            "proposer": payload.get("proposer"),
            "created_at": payload.get("created_at"),
        }
        for field in _LIST_FIELDS:
            value = payload.get(field)
            row[field] = None if value is None else list(value)
        return row


FAMILY = _NodeEditProposalFamily()

#: The owner's bulk helper that takes this family's ``SharedRow``s.
APPLY = FAMILY.APPLY
