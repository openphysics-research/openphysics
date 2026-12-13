"""The `stage` family: one unit per `draft_handles` row with its products.

`products[].resolved_hash` is a snapshot: capture copies the stored watermark
and never recomputes one
(`sharing.md` §"Product hashes").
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
        "prenode": "live",
        "target": "live",
        "products[].node": "live",
        "handle": "snapshot",
        "declared_dependencies": "snapshot",
        "products[].label_snapshot": "snapshot",
        "products[].resolved_hash": "snapshot",
        "products[].content_dirty": "snapshot",
        "description": "prose",
        "resolution_note": "prose",
    }
)


#: The published object's fields and their shapes.
_FIELDS: Mapping[str, _rows.Shape] = MappingProxyType(
    {
        "uid": _rows.TEXT,
        "handle": _rows.TEXT,
        "prenode": _rows.nullable(_rows.TEXT),
        "target": _rows.TEXT,
        "revision": _rows.INTEGER,
        "resolution_state": _rows.TEXT,
        "description": _rows.TEXT,
        "resolution_note": _rows.nullable(_rows.TEXT),
        "declared_dependencies": _rows.TEXT_LIST,
        "products": _rows.records(
            {
                "node": _rows.TEXT,
                "label_snapshot": _rows.TEXT,
                "sort_order": _rows.INTEGER,
                "resolved_hash": _rows.nullable(_rows.TEXT),
                "content_dirty": _rows.BOOLEAN,
            },
            optional=("content_dirty",),
        ),
        "created_at": _rows.TEXT,
        "updated_at": _rows.nullable(_rows.TEXT),
        "resolved_at": _rows.nullable(_rows.TEXT),
        "resolved_by": _rows.nullable(_rows.TEXT),
    }
)


class _StageFamily:
    """Serializer for the Stage records and their product memberships."""

    name = "stage"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "unit"
    references = _REFERENCES
    APPLY: str | None = "apply_shared_stages"

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        with _rows.read_connection(context) as conn:
            return tuple(
                str(row["uid"])
                for row in conn.execute("SELECT uid FROM draft_handles ORDER BY uid").fetchall()
            )

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        with _rows.read_connection(context) as conn:
            row = conn.execute(
                "SELECT * FROM draft_handles WHERE uid = ?", (str(unit_id),)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"stage unit not found: {unit_id}")
            return {
                "uid": str(row["uid"]),
                "handle": row["draft_handle"],
                "prenode": _rows.node_uid(conn, row["origin_node_id"]),
                "target": row["target_id"],
                "revision": int(row["revision"]),
                "resolution_state": row["resolution_state"],
                "description": row["description"],
                "resolution_note": row["resolution_note"],
                "declared_dependencies": _rows.json_list(row["declared_dependencies"]),
                "products": _products(conn, row["draft_handle"]),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "resolved_at": row["resolved_at"],
                "resolved_by": row["resolved_by"],
            }

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        """`draft_handles` columns plus `products`, its resolution-row collection.

        `origin_node_id` carries the prenode's travel identity; a product's
        `resolved_node_uid` is already one.
        """
        _rows.check_shape(payload, self.name, _FIELDS)
        products = [
            {
                "resolved_node_uid": product.get("node"),
                "resolved_label_snapshot": product.get("label_snapshot"),
                "sort_order": product["sort_order"],
                "resolved_hash": product.get("resolved_hash"),
                "content_dirty": _rows.as_flag(product.get("content_dirty", False)),
            }
            for product in payload.get("products") or ()
        ]
        return {
            "uid": _rows.require(payload, "uid", self.name),
            "draft_handle": payload.get("handle"),
            "origin_node_id": payload.get("prenode"),
            "target_id": payload.get("target"),
            "revision": payload["revision"],
            "resolution_state": payload.get("resolution_state"),
            "description": payload.get("description"),
            "resolution_note": payload.get("resolution_note"),
            "declared_dependencies": list(payload["declared_dependencies"]),
            "created_at": payload.get("created_at"),
            "updated_at": payload.get("updated_at"),
            "resolved_at": payload.get("resolved_at"),
            "resolved_by": payload.get("resolved_by"),
            "products": products,
        }


def _products(conn, draft_handle: str) -> list[dict[str, Any]]:
    """The Stage's resolution rows in their stored order.

    Ordered by `(sort_order, resolved_node_uid)`: the order the field list
    names, with the identity as the tiebreak so the published bytes are the same
    whichever order the rows come back in.
    """
    return [
        {
            "node": str(row["resolved_node_uid"]),
            "label_snapshot": row["resolved_label_snapshot"],
            "sort_order": int(row["sort_order"]),
            "resolved_hash": row["resolved_hash"],
            "content_dirty": _rows.as_bool(row["content_dirty"]),
        }
        for row in conn.execute(
            """
            SELECT resolved_node_uid, resolved_label_snapshot, sort_order,
                   resolved_hash, content_dirty
            FROM draft_resolution_targets
            WHERE draft_handle = ?
            ORDER BY sort_order, resolved_node_uid
            """,
            (draft_handle,),
        ).fetchall()
    ]


FAMILY = _StageFamily()

#: The owner's bulk helper that takes this family's ``SharedRow``s.
APPLY = FAMILY.APPLY
