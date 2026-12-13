"""The `guidance_entry` family: one unit per `project_guidance_entries` row.

The rendered mirror and its bookkeeping row are local: the entries are the
authored material.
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
        "author_role": "snapshot",
        "title": "prose",
        "content": "prose",
        "tags": "prose",
    }
)


#: The published object's fields and their shapes.
_FIELDS: Mapping[str, _rows.Shape] = MappingProxyType(
    {
        "id": _rows.TEXT,
        "title": _rows.nullable(_rows.TEXT),
        "content": _rows.TEXT,
        "enabled": _rows.BOOLEAN,
        "ordering": _rows.INTEGER,
        "author_kind": _rows.TEXT,
        "author_role": _rows.nullable(_rows.TEXT),
        "author_user": _rows.TEXT,
        "tags": _rows.TEXT_LIST,
        "created_at": _rows.TEXT,
        "updated_at": _rows.TEXT,
    }
)


class _GuidanceEntryFamily:
    """Serializer for the authored project-guidance entries."""

    name = "guidance_entry"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "unit"
    references = _REFERENCES
    APPLY: str | None = "apply_shared_guidance_entries"

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        with _rows.read_connection(context) as conn:
            return tuple(
                str(row["id"])
                for row in conn.execute(
                    "SELECT id FROM project_guidance_entries ORDER BY id"
                ).fetchall()
            )

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        with _rows.read_connection(context) as conn:
            row = conn.execute(
                "SELECT * FROM project_guidance_entries WHERE id = ?", (str(unit_id),)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"guidance_entry unit not found: {unit_id}")
            return {
                "id": str(row["id"]),
                "title": row["title"],
                "content": row["content"],
                "enabled": _rows.as_bool(row["enabled"]),
                "ordering": int(row["ordering"]),
                "author_kind": row["author_kind"],
                "author_role": row["author_role"],
                "author_user": row["author_user"],
                "tags": _rows.json_list(row["tags"]),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        """`project_guidance_entries` columns."""
        _rows.check_shape(payload, self.name, _FIELDS)
        return {
            "id": _rows.require(payload, "id", self.name),
            "title": payload.get("title"),
            "content": payload.get("content"),
            "enabled": _rows.as_flag(payload.get("enabled")),
            "ordering": payload["ordering"],
            "author_kind": payload.get("author_kind"),
            "author_role": payload.get("author_role"),
            "author_user": payload.get("author_user"),
            "tags": list(payload["tags"]),
            "created_at": payload.get("created_at"),
            "updated_at": payload.get("updated_at"),
        }


FAMILY = _GuidanceEntryFamily()

#: The owner's bulk helper that takes this family's ``SharedRow``s.
APPLY = FAMILY.APPLY
