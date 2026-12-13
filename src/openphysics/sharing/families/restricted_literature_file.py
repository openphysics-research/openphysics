"""The `restricted_literature_file` family: the notes beside a restricted paper.

Optional accompanying material on the `restricted_literature` scope key,
anchored to a paper directory. It carries
exactly what `research_file` carries under a `paper_dir` anchor, over the
`do_not_build` papers instead of the buildable ones, so a checkpoint that
excludes restricted literature excludes its notes with it.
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
from .research_file import carried_paper_note, paper_note_plans


class _RestrictedLiteratureFileFamily:
    """The note files in a `do_not_build` paper's projection folder."""

    name = "restricted_literature_file"
    category: FamilyCategory = "optional"
    shape: FamilyShape = "file"
    APPLY: str | None = None
    anchor: AnchorKind = "paper_dir"
    anchors: tuple[AnchorKind, ...] = ("paper_dir",)
    build_policy = "do_not_build"

    def plans(self, context: CaptureContext) -> tuple[FilePlan, ...]:
        return tuple(paper_note_plans(context, self.name, self.build_policy))

    def carries(self, anchor: FileAnchor, path: str) -> bool:
        """A note directly in a paper's folder, under a `paper_dir` anchor."""
        return anchor.kind in self.anchors and carried_paper_note(path)


FAMILY = _RestrictedLiteratureFileFamily()

#: A file family's object is its raw bytes, so no store method takes rows for it.
APPLY = FAMILY.APPLY


__all__ = ["APPLY", "FAMILY"]
