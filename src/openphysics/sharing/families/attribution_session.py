"""The `attribution_session` family: the portable half of an `agent_sessions` row.

The live serving, liveness and transcript-drift columns are local and no
published field names them.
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
        "brief": "live",
        "staffing_snapshot_hash": "snapshot",
        "display_name": "snapshot",
        "role_attribution": "snapshot",
        "provider": "snapshot",
        "model": "snapshot",
    }
)


#: The published object's fields and their shapes.
_FIELDS: Mapping[str, _rows.Shape] = MappingProxyType(
    {
        "session_id": _rows.TEXT,
        "display_name": _rows.nullable(_rows.TEXT),
        "session_kind": _rows.TEXT,
        "brief": _rows.nullable(_rows.TEXT),
        "staffing_snapshot_hash": _rows.TEXT,
        "role_attribution": _rows.nullable(_rows.TEXT),
        "role_attribution_confidence": _rows.TEXT,
        "provider": _rows.nullable(_rows.TEXT),
        "model": _rows.nullable(_rows.TEXT),
        "started_at": _rows.TEXT,
        "ended_at": _rows.nullable(_rows.TEXT),
    }
)


class _AttributionSessionFamily:
    """Serializer for the historical attribution a research record needs."""

    name = "attribution_session"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "unit"
    references = _REFERENCES
    APPLY: str | None = "apply_shared_attribution_sessions"

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        with _rows.read_connection(context) as conn:
            return tuple(
                str(row["session_id"])
                for row in conn.execute(
                    "SELECT session_id FROM agent_sessions ORDER BY session_id"
                ).fetchall()
            )

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        with _rows.read_connection(context) as conn:
            row = conn.execute(
                "SELECT * FROM agent_sessions WHERE session_id = ?", (str(unit_id),)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"attribution_session unit not found: {unit_id}")
            return {
                "session_id": str(row["session_id"]),
                "display_name": row["display_name"],
                "session_kind": row["session_kind"],
                "brief": row["brief_id"],
                "staffing_snapshot_hash": row["staffing_snapshot_hash"],
                "role_attribution": row["role_attribution"],
                "role_attribution_confidence": row["role_attribution_confidence"],
                "provider": row["provider"],
                "model": row["model"],
                "started_at": row["started_at"],
                "ended_at": row["ended_at"],
            }

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        """`agent_sessions` columns. The roster the hash names does not travel.

        The hash is carried as published, so a unit must carry one: the session
        row is written under it.
        """
        _rows.check_shape(payload, self.name, _FIELDS)
        return {
            "session_id": _rows.require(payload, "session_id", self.name),
            "display_name": payload.get("display_name"),
            "session_kind": payload.get("session_kind"),
            "brief_id": payload.get("brief"),
            "staffing_snapshot_hash": _rows.require(
                payload, "staffing_snapshot_hash", self.name
            ),
            "role_attribution": payload.get("role_attribution"),
            "role_attribution_confidence": payload.get("role_attribution_confidence"),
            "provider": payload.get("provider"),
            "model": payload.get("model"),
            "started_at": payload.get("started_at"),
            "ended_at": payload.get("ended_at"),
        }


FAMILY = _AttributionSessionFamily()

#: The owner's bulk helper that takes this family's ``SharedRow``s.
APPLY = FAMILY.APPLY
