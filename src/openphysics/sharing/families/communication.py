"""The `communication` family: one unit per `communications` row.

Briefs, reports and relays are one family; their Goal, revision and round
relationships travel with them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any

from ...errors import NotFoundError
from ..types import CaptureContext, FamilyCategory, FamilyShape, ReferenceKind, SharedRow
from . import _rows


_REFERENCES: Mapping[str, ReferenceKind] = MappingProxyType(
    {
        "target": "live",
        "brief": "live",
        "provenance_ids": "live",
        "payload.artifacts[].ref": "live",
        "payload.git_commit": "snapshot",
        "payload": "prose",
        "role_set": "snapshot",
    }
)


#: The published object's fields and their shapes.
_FIELDS: Mapping[str, _rows.Shape] = MappingProxyType(
    {
        "id": _rows.TEXT,
        "kind": _rows.TEXT,
        "target": _rows.nullable(_rows.TEXT),
        "revision": _rows.nullable(_rows.INTEGER),
        "round": _rows.nullable(_rows.INTEGER),
        "role_set": _rows.TEXT,
        "author_user": _rows.TEXT,
        "payload": _rows.OBJECT,
        "provenance_ids": _rows.TEXT_LIST,
        "brief": _rows.nullable(_rows.TEXT),
        "created_at": _rows.TEXT,
    }
)


class _CommunicationFamily:
    """Serializer for the research communications."""

    name = "communication"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "unit"
    references = _REFERENCES
    APPLY: str | None = "apply_shared_communications"

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        with _rows.read_connection(context) as conn:
            return tuple(
                str(row["id"])
                for row in conn.execute("SELECT id FROM communications ORDER BY id").fetchall()
            )

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        with _rows.read_connection(context) as conn:
            row = conn.execute(
                "SELECT * FROM communications WHERE id = ?", (str(unit_id),)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"communication unit not found: {unit_id}")
            return {
                "id": str(row["id"]),
                "kind": row["kind"],
                "target": row["target_id"],
                "revision": _rows.int_or_none(row["revision"]),
                "round": _rows.int_or_none(row["round"]),
                "role_set": row["role_set"],
                "author_user": row["author_user"],
                "payload": _rows.json_object(row["payload_json"]),
                "provenance_ids": _provenance_uids(
                    conn, _rows.json_list(row["provenance_ids_json"])
                ),
                "brief": row["brief_id"],
                "created_at": row["created_at"],
            }

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        """`communications` columns; `provenance_ids_json` carries `provenance` uids."""
        _rows.check_shape(payload, self.name, _FIELDS)
        return {
            "id": _rows.require(payload, "id", self.name),
            "kind": payload.get("kind"),
            "target_id": payload.get("target"),
            "revision": payload["revision"],
            "round": payload["round"],
            "role_set": payload.get("role_set"),
            "author_user": payload.get("author_user"),
            "payload_json": dict(payload["payload"]),
            "provenance_ids_json": list(payload["provenance_ids"]),
            "brief_id": payload.get("brief"),
            "created_at": payload.get("created_at"),
        }


def _provenance_uids(conn, values: Sequence[Any]) -> list[str]:
    """Each stored provenance reference as the `node_provenance` unit's identity.

    The column holds whatever its writer put there, and the classification makes
    the published field the referenced unit's portable identity, so a stored row
    id resolves to that row's uid. A value naming no local row is already an
    identity of its own and travels as it stands.
    """
    resolved: list[str] = []
    for value in values:
        row = conn.execute(
            "SELECT uid FROM provenance WHERE provenance_id = ?", (value,)
        ).fetchone()
        resolved.append(str(row["uid"]) if row is not None else str(value))
    return resolved


FAMILY = _CommunicationFamily()

#: The owner's bulk helper that takes this family's ``SharedRow``s.
APPLY = FAMILY.APPLY
