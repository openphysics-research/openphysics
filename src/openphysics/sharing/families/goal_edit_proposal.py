"""The `goal_edit_proposal` family: one unit per staged `targets.pending_edit`.

A proposal remains a proposal: it travels as the staged patch, not as an applied
edit.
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
        "goal": "live",
        "fields": "snapshot",
    }
)


#: The published object's fields and their shapes.
_FIELDS: Mapping[str, _rows.Shape] = MappingProxyType(
    {
        "goal": _rows.TEXT,
        "fields": _rows.OBJECT,
        "proposed_at": _rows.TEXT,
        "actor": _rows.TEXT,
    }
)


class _GoalEditProposalFamily:
    """Serializer for the agent patch awaiting the user's review on a Goal."""

    name = "goal_edit_proposal"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "unit"
    references = _REFERENCES
    APPLY: str | None = "apply_shared_goal_edit_proposals"

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        with _rows.read_connection(context) as conn:
            return tuple(
                str(row["id"])
                for row in conn.execute(
                    "SELECT id FROM targets WHERE pending_edit IS NOT NULL ORDER BY id"
                ).fetchall()
            )

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        with _rows.read_connection(context) as conn:
            row = conn.execute(
                "SELECT id, pending_edit FROM targets WHERE id = ?", (str(unit_id),)
            ).fetchone()
            if row is None or row["pending_edit"] is None:
                raise NotFoundError(f"goal_edit_proposal unit not found: {unit_id}")
            pending = _rows.json_object(row["pending_edit"])
            return {
                "goal": str(row["id"]),
                "fields": pending.get("fields"),
                "proposed_at": pending.get("proposed_at"),
                "actor": pending.get("actor"),
            }

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        """The `targets` identity and the `pending_edit` value it carries."""
        _rows.check_shape(payload, self.name, _FIELDS)
        return {
            "id": _rows.require(payload, "goal", self.name),
            "pending_edit": {
                "fields": payload.get("fields"),
                "proposed_at": payload.get("proposed_at"),
                "actor": payload.get("actor"),
            },
        }


FAMILY = _GoalEditProposalFamily()

#: The owner's bulk helper that takes this family's ``SharedRow``s.
APPLY = FAMILY.APPLY
