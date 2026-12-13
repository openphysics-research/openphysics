"""The `node_review_judgment` family: one unit per `node_review_judgments` row.

The node reference is live; label and role-set values are snapshots, and the
suggested diff and feedback travel as prose.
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
        "node_label_snapshot": "snapshot",
        "role_set": "snapshot",
        "suggested_diff": "prose",
        "feedback": "prose",
    }
)


#: The published object's fields and their shapes.
_FIELDS: Mapping[str, _rows.Shape] = MappingProxyType(
    {
        "judgment_id": _rows.TEXT,
        "node": _rows.nullable(_rows.TEXT),
        "node_label_snapshot": _rows.TEXT,
        "role_set": _rows.nullable(_rows.TEXT),
        "actor": _rows.TEXT,
        "author_user": _rows.TEXT,
        "origin": _rows.TEXT,
        "verdict": _rows.TEXT,
        "suggested_diff": _rows.nullable(_rows.TEXT),
        "feedback": _rows.TEXT,
        "created_at": _rows.TEXT,
    }
)


class _NodeReviewJudgmentFamily:
    """Serializer for the reviewer verdicts behind review state and flags."""

    name = "node_review_judgment"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "unit"
    references = _REFERENCES
    APPLY: str | None = "apply_shared_node_review_judgments"

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        with _rows.read_connection(context) as conn:
            return tuple(
                str(row["judgment_id"])
                for row in conn.execute(
                    "SELECT judgment_id FROM node_review_judgments ORDER BY judgment_id"
                ).fetchall()
            )

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        with _rows.read_connection(context) as conn:
            row = conn.execute(
                "SELECT * FROM node_review_judgments WHERE judgment_id = ?",
                (str(unit_id),),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"node_review_judgment unit not found: {unit_id}")
            return {
                "judgment_id": str(row["judgment_id"]),
                "node": _rows.node_uid(conn, row["node_id"]),
                "node_label_snapshot": row["node_label_snapshot"],
                "role_set": row["role_set"],
                "actor": row["actor"],
                "author_user": row["author_user"],
                "origin": row["origin"],
                "verdict": row["verdict"],
                "suggested_diff": row["suggested_diff"],
                "feedback": row["feedback"],
                "created_at": row["created_at"],
            }

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        """`node_review_judgments` columns; `node_id` carries a travel identity."""
        _rows.check_shape(payload, self.name, _FIELDS)
        return {
            "judgment_id": _rows.require(payload, "judgment_id", self.name),
            "node_id": payload.get("node"),
            "node_label_snapshot": payload.get("node_label_snapshot"),
            "role_set": payload.get("role_set"),
            "actor": payload.get("actor"),
            "author_user": payload.get("author_user"),
            "origin": payload.get("origin"),
            "verdict": payload.get("verdict"),
            "suggested_diff": payload.get("suggested_diff"),
            "feedback": payload.get("feedback"),
            "created_at": payload.get("created_at"),
        }


FAMILY = _NodeReviewJudgmentFamily()

#: The owner's bulk helper that takes this family's ``SharedRow``s.
APPLY = FAMILY.APPLY
