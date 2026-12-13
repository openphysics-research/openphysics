"""The fake family serializers the sharing framework's tests are driven through.

These carry the declarations the registry validates and the `APPLY` the
dispatch reads, and their payloads and plans are whatever a test hands them; a
fake file family carries every path it is handed.
Each takes the name of a real family, so a checkpoint's rows name a family this
build knows. A fake unit family carries no `APPLY` unless a test gives it one,
since no real install helper takes the payloads it is handed; its units are
then not written into a checkpoint's database, and its `serialize` answers them
over any store. A fake directory family publishes each unit a checkpoint's
database holds as its plan's fields beside the listing the database names.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from openphysics.sharing.types import CaptureContext, DirectoryPlan, FileAnchor, FilePlan


@dataclass
class FakeUnitFamily:
    """A unit family whose payloads are handed to it."""

    units: dict[str, dict[str, Any]] = field(default_factory=dict)
    name: str = "node"
    category: str = "research_state"
    shape: str = "unit"
    references: dict[str, str] = field(default_factory=dict)
    APPLY: str | None = None

    #: Every context `serialize` was called with, so a test can assert what the
    #: capture handed the serializer.
    contexts: list[CaptureContext] = field(default_factory=list)

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        return tuple(sorted(self.units))

    def serialize(self, context: CaptureContext, unit_id: str) -> dict[str, Any]:
        self.contexts.append(context)
        return dict(self.units[unit_id])

    def deserialize(self, payload: dict[str, Any]) -> dict[str, Any]:
        return dict(payload)


@dataclass
class FakeFileFamily:
    """A file family whose plans are handed to it."""

    file_plans: tuple[FilePlan, ...] = ()
    name: str = "research_file"
    category: str = "research_state"
    shape: str = "file"
    anchor: str = "project"
    anchors: tuple[str, ...] = ()
    APPLY: str | None = None

    def __post_init__(self) -> None:
        if not self.anchors:
            self.anchors = (self.anchor,)

    def plans(self, context: CaptureContext) -> tuple[FilePlan, ...]:
        return self.file_plans

    def carries(self, anchor: FileAnchor, path: str) -> bool:
        """Every path under every anchor: what a real family carries is held by
        that family's own tests."""
        return True


@dataclass
class FakeDirectoryFamily:
    """A directory family whose plans are handed to it."""

    directory_plans: tuple[DirectoryPlan, ...] = ()
    name: str = "record_directory"
    category: str = "research_state"
    shape: str = "directory"
    root_field: str = "path"
    references: dict[str, str] = field(default_factory=dict)
    APPLY: str | None = None

    def plans(self, context: CaptureContext) -> tuple[DirectoryPlan, ...]:
        return self.directory_plans

    def root_is_file(self, unit: dict[str, Any]) -> bool:
        return False

    def file_root_object(self, listing: dict[str, Any]) -> str | None:
        return None

    def published(
        self,
        context: CaptureContext,
        roots: dict[str, Any],
        read: Any,
    ) -> dict[str, dict[str, Any]]:
        fields = {plan.unit_id: dict(plan.fields) for plan in self.directory_plans}
        return {
            unit_id: {**fields.get(unit_id, {}), "entries": entries}
            for unit_id, (_, entries) in roots.items()
        }

    def deserialize(self, payload: dict[str, Any]) -> dict[str, Any]:
        return dict(payload)
