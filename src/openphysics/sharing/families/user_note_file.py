"""The `user_note_file` family: the user's own notes under `user-notes/`.

Optional accompanying material on the `user_notes` scope key, anchored to the
project. The folder is user-visible and
user-owned: agents read it on request and never write to it.
"""

from __future__ import annotations

from ..types import (
    AnchorKind,
    CaptureContext,
    FamilyCategory,
    FamilyShape,
    FileAnchor,
    FilePlan,
)
from .research_file import carried_under, project_file_plans


#: The project-relative folder this family carries.
BASE = "user-notes"


class _UserNoteFileFamily:
    """Every file under `user-notes/`."""

    name = "user_note_file"
    category: FamilyCategory = "optional"
    shape: FamilyShape = "file"
    APPLY: str | None = None
    anchor: AnchorKind = "project"
    anchors: tuple[AnchorKind, ...] = ("project",)

    def plans(self, context: CaptureContext) -> tuple[FilePlan, ...]:
        return tuple(project_file_plans(context, self.name, BASE))

    def carries(self, anchor: FileAnchor, path: str) -> bool:
        """A file under `user-notes/`, under a `project` anchor."""
        return anchor.kind in self.anchors and carried_under(BASE, path)


FAMILY = _UserNoteFileFamily()

#: A file family's object is its raw bytes, so no store method takes rows for it.
APPLY = FAMILY.APPLY


__all__ = ["APPLY", "BASE", "FAMILY"]
