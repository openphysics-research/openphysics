"""The `goal` family: one unit per `targets` row.

`label_key` is a projection of
`label` and `active` is local, so neither travels; the pending edit is its own
family.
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
        "label": "snapshot",
        "suggested_nodes": "snapshot",
        "suggested_artifacts": "snapshot",
        "deliverables": "prose",
        "suggested_stages": "prose",
        "one_off_instructions": "prose",
    }
)


#: The published object's fields and their shapes.
_FIELDS: Mapping[str, _rows.Shape] = MappingProxyType(
    {
        "id": _rows.TEXT,
        "label": _rows.TEXT,
        "type": _rows.TEXT,
        "deliverables": _rows.TEXT_LIST,
        "suggested_stages": _rows.TEXT_LIST,
        "suggested_nodes": _rows.TEXT_LIST,
        "suggested_artifacts": _rows.TEXT_LIST,
        "one_off_instructions": _rows.TEXT_LIST,
        "make_plan_if_none_present": _rows.BOOLEAN,
        "state": _rows.TEXT,
        "revision": _rows.INTEGER,
        "dependencies": _rows.TEXT_LIST,
        "author_user": _rows.TEXT,
        "created_at": _rows.TEXT,
        "last_modified_at": _rows.TEXT,
    }
)


class _GoalFamily:
    """Serializer for the Goals: definitions, instructions and progress."""

    name = "goal"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "unit"
    references = _REFERENCES
    APPLY: str | None = "apply_shared_goals"

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        with _rows.read_connection(context) as conn:
            return tuple(
                str(row["id"])
                for row in conn.execute("SELECT id FROM targets ORDER BY id").fetchall()
            )

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        with _rows.read_connection(context) as conn:
            row = conn.execute(
                "SELECT * FROM targets WHERE id = ?", (str(unit_id),)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"goal unit not found: {unit_id}")
            return {
                "id": str(row["id"]),
                "label": row["label"],
                "type": row["type"],
                "deliverables": _rows.json_list(row["deliverables"]),
                "suggested_stages": _rows.json_list(row["suggested_stages"]),
                "suggested_nodes": _rows.json_list(row["suggested_nodes"]),
                "suggested_artifacts": _rows.json_list(row["suggested_artifacts"]),
                "one_off_instructions": _rows.json_list(row["one_off_instructions"]),
                "make_plan_if_none_present": _rows.as_bool(row["make_plan_if_none_present"]),
                "state": row["state"],
                "revision": int(row["revision"]),
                "dependencies": _rows.json_list(row["dependencies"]),
                "author_user": row["author_user"],
                "created_at": row["created_at"],
                "last_modified_at": row["last_modified_at"],
            }

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        """`targets` columns. `label_key` is derived by the helper from `label`."""
        _rows.check_shape(payload, self.name, _FIELDS)
        return {
            "id": _rows.require(payload, "id", self.name),
            "label": payload.get("label"),
            "type": payload.get("type"),
            "deliverables": list(payload["deliverables"]),
            "suggested_stages": list(payload["suggested_stages"]),
            "suggested_nodes": list(payload["suggested_nodes"]),
            "suggested_artifacts": list(payload["suggested_artifacts"]),
            "one_off_instructions": list(payload["one_off_instructions"]),
            "make_plan_if_none_present": _rows.as_flag(
                payload.get("make_plan_if_none_present")
            ),
            "state": payload.get("state"),
            "revision": payload["revision"],
            "dependencies": list(payload["dependencies"]),
            "author_user": payload.get("author_user"),
            "created_at": payload.get("created_at"),
            "last_modified_at": payload.get("last_modified_at"),
        }


FAMILY = _GoalFamily()

#: The owner's bulk helper that takes this family's ``SharedRow``s.
APPLY = FAMILY.APPLY
