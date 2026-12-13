"""The `presentation_state` family: saved personal presentation state.

Optional accompanying material on the `presentation` scope key. The family
has one unit per project. Node positions, the viewer's frozen fold blob and the
dismissed attention items are how one researcher looks at the graph, so they
travel to a personal origin by default.

One unit rather than one per node: moving a single node in the viewer mints a
fresh object for the whole family, so this family dedupes across checkpoints the
least of any.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ...errors import NotFoundError
from ...store.project_state import GRAPH_FOLD_STATE_KEY
from . import SINGLETON_UNIT_ID, _rows
from ..types import (
    CaptureContext,
    FamilyCategory,
    FamilyShape,
    ReferenceKind,
    SharedRow,
)



#: The family's rows of the Reference Classification table.
REFERENCES: Mapping[str, ReferenceKind] = {
    "layout[].node": "live",
    "graph_fold_state": "snapshot",
    "dismissed_attention": "snapshot",
}


#: The published object's fields and their shapes.
_FIELDS: Mapping[str, _rows.Shape] = {
    "layout": _rows.records(
        {
            "node": _rows.TEXT,
            "x": _rows.NUMBER,
            "y": _rows.NUMBER,
            "updated_at": _rows.TEXT,
        }
    ),
    "graph_fold_state": _rows.ANY,
    "dismissed_attention": _rows.TEXT_LIST,
}


class _PresentationStateFamily:
    """Positions, fold state and dismissals, as one project-wide unit."""

    name = "presentation_state"
    category: FamilyCategory = "optional"
    shape: FamilyShape = "unit"
    APPLY: str | None = "apply_shared_presentation_states"
    references = REFERENCES

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        return (SINGLETON_UNIT_ID,)

    @staticmethod
    def _require_singleton(unit_id: str) -> None:
        """Refuse an id that is not the singleton's own.

        The family is one unit per project, so an id naming anything else is not
        its unit and must not be answered with the local project's.
        """
        if unit_id != SINGLETON_UNIT_ID:
            raise NotFoundError(
                f"presentation_state is published under the single unit id "
                f"{SINGLETON_UNIT_ID!r}, not {unit_id!r}."
            )

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        self._require_singleton(unit_id)
        store = context.store
        with _rows.read_connection(context) as conn:
            return {
                "layout": store.list_node_layout_positions(conn=conn),
                "graph_fold_state": store.get_state_value(
                    GRAPH_FOLD_STATE_KEY, conn=conn
                ),
                "dismissed_attention": sorted(
                    store.list_acked_attention_ids(conn=conn)
                ),
            }

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        """The three parts, a layout coordinate a finite number as the interactive
        writer requires."""
        _rows.check_shape(payload, self.name, _FIELDS)
        layout: list[dict[str, Any]] = [
            {
                "node": entry["node"],
                "x": float(entry["x"]),
                "y": float(entry["y"]),
                "updated_at": entry["updated_at"],
            }
            for entry in payload["layout"]
        ]
        return {
            "layout": layout,
            "graph_fold_state": payload["graph_fold_state"],
            "dismissed_attention": list(payload["dismissed_attention"]),
        }


FAMILY = _PresentationStateFamily()

#: The store method that takes this family's rows (`sharing.md` §"Bulk helpers
#: and their order": the layout at step 6, the ack-set and the fold blob at 15).
APPLY = FAMILY.APPLY


__all__ = ["APPLY", "FAMILY", "REFERENCES"]
