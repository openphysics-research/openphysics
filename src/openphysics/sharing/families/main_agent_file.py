"""The `main_agent_file` family: the main agents' durable workspace.

Optional accompanying material on the `main_agent` scope key, anchored to the
project. `.openphysics/main_agent/` is the
Assistant's and Orchestrator's shared cross-session workspace — the strategic
roadmap and its kin — so it travels to a personal origin by default and to a
collaborators origin only on request.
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
BASE = ".openphysics/main_agent"


class _MainAgentFileFamily:
    """Every file under `.openphysics/main_agent/`."""

    name = "main_agent_file"
    category: FamilyCategory = "optional"
    shape: FamilyShape = "file"
    APPLY: str | None = None
    anchor: AnchorKind = "project"
    anchors: tuple[AnchorKind, ...] = ("project",)

    def plans(self, context: CaptureContext) -> tuple[FilePlan, ...]:
        return tuple(project_file_plans(context, self.name, BASE))

    def carries(self, anchor: FileAnchor, path: str) -> bool:
        """A file under `.openphysics/main_agent/`, under a `project` anchor."""
        return anchor.kind in self.anchors and carried_under(BASE, path)


FAMILY = _MainAgentFileFamily()

#: A file family's object is its raw bytes, so no store method takes rows for it.
APPLY = FAMILY.APPLY


__all__ = ["APPLY", "BASE", "FAMILY"]
