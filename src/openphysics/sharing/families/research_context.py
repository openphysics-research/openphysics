"""The `research_context` family: the project's research question and conventions.

One unit per project, projected from the settings file rather than a table, so
it has no
bulk helper: the install applies settings leaves in its `finishing` phase, from
the staged file (sharing.md §"Installing Pull and Move Base").
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from ...errors import NotFoundError
from ..types import CaptureContext, FamilyCategory, FamilyShape, ReferenceKind, SharedRow
from . import SINGLETON_UNIT_ID, _rows
from .research_file import check_settings_files


#: The settings leaves this family carries.
LEAVES: tuple[str, ...] = ("research_question", "conventions")

_REFERENCES: Mapping[str, ReferenceKind] = MappingProxyType(
    {
        "research_question": "prose",
        "conventions": "prose",
    }
)


#: The published object's fields and their shapes.
_FIELDS: Mapping[str, _rows.Shape] = MappingProxyType(
    {
        "research_question": _rows.TEXT,
        "conventions": _rows.LIST,
    }
)


class _ResearchContextFamily:
    """Serializer for the project research context held in the settings file."""

    name = "research_context"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "unit"
    references = _REFERENCES
    APPLY: str | None = None

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        return (SINGLETON_UNIT_ID,)

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        if unit_id != SINGLETON_UNIT_ID:
            raise NotFoundError(f"research_context unit not found: {unit_id}")
        check_settings_files(context.paths.config_path)
        config = context.store.load_config()
        return {
            "research_question": config.get("research_question"),
            "conventions": config.get("conventions"),
        }

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        """The settings leaves, by their dotted paths in the settings file."""
        _rows.check_shape(payload, self.name, _FIELDS)
        return {leaf: payload.get(leaf) for leaf in LEAVES}


FAMILY = _ResearchContextFamily()

#: No bulk helper: the family's leaves are applied with the settings file.
APPLY = FAMILY.APPLY
