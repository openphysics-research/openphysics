"""The `attribution_delegation` family: one unit per `delegation_events` row.

The transcript-drift pair is local and no published field names it.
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
        "parent_session": "live",
        "child_session": "live",
        "prompt_hash": "snapshot",
        "inferred_roles": "snapshot",
        "inferred_targets": "snapshot",
        "inferred_deliverables": "snapshot",
        "requested_model": "snapshot",
        "requested_effort": "snapshot",
        "requested_context_policy": "snapshot",
        "evidence_note": "prose",
    }
)

#: The inferred-attribution columns, each a JSON array.
_LIST_FIELDS = ("inferred_roles", "inferred_targets", "inferred_deliverables")


#: The published object's fields and their shapes.
_FIELDS: Mapping[str, _rows.Shape] = MappingProxyType(
    {
        "delegation_event_id": _rows.TEXT,
        "provider": _rows.TEXT,
        "parent_session": _rows.nullable(_rows.TEXT),
        "child_session": _rows.nullable(_rows.TEXT),
        "spawn_at": _rows.nullable(_rows.TEXT),
        "observed_at": _rows.TEXT,
        "provider_action": _rows.nullable(_rows.TEXT),
        "prompt_hash": _rows.nullable(_rows.TEXT),
        "requested_model": _rows.nullable(_rows.TEXT),
        "requested_effort": _rows.nullable(_rows.TEXT),
        "requested_context_policy": _rows.nullable(_rows.TEXT),
        "inferred_roles": _rows.nullable(_rows.LIST),
        "inferred_targets": _rows.nullable(_rows.LIST),
        "inferred_deliverables": _rows.nullable(_rows.LIST),
        "confidence": _rows.TEXT,
        "evidence_note": _rows.nullable(_rows.TEXT),
    }
)


class _AttributionDelegationFamily:
    """Serializer for the observed delegation events between sessions."""

    name = "attribution_delegation"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "unit"
    references = _REFERENCES
    APPLY: str | None = "apply_shared_attribution_delegations"

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        with _rows.read_connection(context) as conn:
            return tuple(
                str(row["delegation_event_id"])
                for row in conn.execute(
                    "SELECT delegation_event_id FROM delegation_events "
                    "ORDER BY delegation_event_id"
                ).fetchall()
            )

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        with _rows.read_connection(context) as conn:
            row = conn.execute(
                "SELECT * FROM delegation_events WHERE delegation_event_id = ?",
                (str(unit_id),),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"attribution_delegation unit not found: {unit_id}")
            unit: dict[str, Any] = {
                "delegation_event_id": str(row["delegation_event_id"]),
                "provider": row["provider"],
                "parent_session": row["parent_session_id"],
                "child_session": row["child_session_id"],
                "spawn_at": row["spawn_at"],
                "observed_at": row["observed_at"],
                "provider_action": row["provider_action"],
                "prompt_hash": row["prompt_hash"],
                "requested_model": row["requested_model"],
                "requested_effort": row["requested_effort"],
                "requested_context_policy": row["requested_context_policy"],
                "confidence": row["confidence"],
                "evidence_note": row["evidence_note"],
            }
            for field in _LIST_FIELDS:
                unit[field] = _rows.optional_json_list(row[field])
            return unit

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        """`delegation_events` columns; the two session keys are already portable."""
        _rows.check_shape(payload, self.name, _FIELDS)
        row: dict[str, Any] = {
            "delegation_event_id": _rows.require(
                payload, "delegation_event_id", self.name
            ),
            "provider": payload.get("provider"),
            "parent_session_id": payload.get("parent_session"),
            "child_session_id": payload.get("child_session"),
            "spawn_at": payload.get("spawn_at"),
            "observed_at": payload.get("observed_at"),
            "provider_action": payload.get("provider_action"),
            "prompt_hash": payload.get("prompt_hash"),
            "requested_model": payload.get("requested_model"),
            "requested_effort": payload.get("requested_effort"),
            "requested_context_policy": payload.get("requested_context_policy"),
            "confidence": payload.get("confidence"),
            "evidence_note": payload.get("evidence_note"),
        }
        for field in _LIST_FIELDS:
            value = payload.get(field)
            row[field] = None if value is None else list(value)
        return row


FAMILY = _AttributionDelegationFamily()

#: The owner's bulk helper that takes this family's ``SharedRow``s.
APPLY = FAMILY.APPLY
