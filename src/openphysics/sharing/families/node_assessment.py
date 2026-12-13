"""The `node_assessment` family: the trust half of a `nodes` row.

An inherited flag is a projection and does not travel, so `concern` is present
only while the node carries a direct flag.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from ...errors import NotFoundError
from ...store.flag_state import flag_reason_sql, own_flag_sql
from ..types import CaptureContext, FamilyCategory, FamilyShape, ReferenceKind, SharedRow
from . import _rows


_REFERENCES: Mapping[str, ReferenceKind] = MappingProxyType(
    {
        "node": "live",
        "concern.reason": "prose",
    }
)


#: The published object's fields and their shapes; `concern` is present only on
#: a direct flag.
_FIELDS: Mapping[str, _rows.Shape] = MappingProxyType(
    {
        "node": _rows.TEXT,
        "locked": _rows.BOOLEAN,
        "review_state": _rows.TEXT,
        "reviewed_at": _rows.nullable(_rows.TEXT),
        "reviewed_by": _rows.nullable(_rows.TEXT),
        "concern": _rows.record({"reason": _rows.nullable(_rows.TEXT)}),
    }
)


class _NodeAssessmentFamily:
    """Serializer for standing review state, locks and direct flags."""

    name = "node_assessment"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "unit"
    references = _REFERENCES
    APPLY: str | None = "apply_shared_node_assessments"

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        with _rows.read_connection(context) as conn:
            return tuple(
                str(row["uid"])
                for row in conn.execute("SELECT uid FROM nodes ORDER BY uid").fetchall()
            )

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        with _rows.read_connection(context) as conn:
            row = conn.execute(
                f"""
                SELECT n.uid, n.status, n.review_state, n.reviewed_at, n.reviewed_by,
                       {own_flag_sql('n')} AS has_own_flag, {flag_reason_sql('n')} AS reason
                FROM nodes n WHERE n.uid = ?
                """,
                (str(unit_id),),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"node_assessment unit not found: {unit_id}")
            unit: dict[str, Any] = {
                "node": str(row["uid"]),
                "locked": row["status"] == "locked",
                "review_state": row["review_state"],
                "reviewed_at": row["reviewed_at"],
                "reviewed_by": row["reviewed_by"],
            }
            if row["has_own_flag"]:
                unit["concern"] = {"reason": row["reason"]}
            return unit

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        """The assessment columns of `nodes`, keyed by the node's travel identity.

        `locked` is the second half of the `nodes.status` inverse rather than a
        column of its own (sharing.md §"Bulk helpers and their order").
        """
        _rows.check_shape(payload, self.name, _FIELDS, optional=("concern",))
        concern = payload.get("concern")
        flagged = isinstance(concern, Mapping)
        return {
            "uid": _rows.require(payload, "node", self.name),
            "locked": payload["locked"],
            "review_state": payload.get("review_state"),
            "reviewed_at": payload.get("reviewed_at"),
            "reviewed_by": payload.get("reviewed_by"),
            "flagged": 1 if flagged else 0,
            "flag_reason": concern.get("reason") if flagged else None,
        }


FAMILY = _NodeAssessmentFamily()

#: The owner's bulk helper that takes this family's ``SharedRow``s.
APPLY = FAMILY.APPLY
