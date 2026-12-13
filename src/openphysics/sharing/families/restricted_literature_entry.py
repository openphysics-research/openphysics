"""The `restricted_literature_entry` family: a paper marked "do not build upon".

The `literature_entry` fields over the `papers` rows whose `build_policy` is
`do_not_build`. It is a separate
family because it is optional accompanying material: it travels only while a
checkpoint's effective scope holds `restricted_literature`, which a
collaborators origin excludes by default.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..types import CaptureContext, FamilyCategory, FamilyShape, SharedRow
from .literature_entry import (
    REFERENCES,
    deserialize_entry,
    paper_for_identity,
    serialize_paper,
    unit_ids_for_policy,
)


class _RestrictedLiteratureEntryFamily:
    """Restricted literature: the `do_not_build` rows of the paper catalog."""

    name = "restricted_literature_entry"
    category: FamilyCategory = "optional"
    shape: FamilyShape = "unit"
    APPLY: str | None = "apply_shared_restricted_literature_entries"
    references = REFERENCES
    build_policy = "do_not_build"

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        return unit_ids_for_policy(context, self.build_policy)

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        return serialize_paper(
            context, paper_for_identity(context, unit_id, self.build_policy)
        )

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        return deserialize_entry(payload, self.name)


FAMILY = _RestrictedLiteratureEntryFamily()

#: The store method that takes this family's rows (`sharing.md` §"Bulk helpers
#: and their order", step 11).
APPLY = FAMILY.APPLY


__all__ = ["APPLY", "FAMILY"]
