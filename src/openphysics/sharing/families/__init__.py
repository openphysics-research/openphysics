"""The published unit families: their names, and the protocols they satisfy.

The data-model contract's Published Unit Families section is the authoritative
field mapping between the live store and these families, and its Reference
Classification section fixes each published reference-bearing field as live,
snapshot or prose. The names below are that section's family headings, and a
contract test holds the two in step.

A family is one name, one category, one shape and one field list. A field
travels only when a family's list names it, so exclusion is the default: a
column added to the live store later travels once a family adopts it. An
optional family carries one scope key and travels only while a checkpoint's
effective scope holds that key.

One serializer module per family group carries the behavior, each declaring one
module-level `FAMILY`. The registry below is assembled from them on first use,
and refuses a serializer whose declarations disagree with the tables here.
"""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Callable, Iterator, Mapping
from typing import Any, Protocol, get_args, runtime_checkable

from ...errors import NotFoundError, ValidationError
from ._names import LABELLED_FAMILIES, NameRead, display_name, label_name, unit_references
from ._rows import ShapeError
from ..types import (
    AnchorKind,
    CaptureContext,
    DirectoryPlan,
    FamilyCategory,
    FamilyShape,
    FileAnchor,
    FilePlan,
    ReferenceKind,
    ScopeKey,
)


#: Every anchor kind a file family may plan under.
_ANCHOR_KINDS: tuple[str, ...] = get_args(AnchorKind)

#: Families in the research-state category: published for every origin,
#: whatever its audience.
RESEARCH_STATE_FAMILIES: tuple[str, ...] = (
    "node",
    "node_assessment",
    "node_annotation",
    "node_provenance",
    "flag_event",
    "node_review_judgment",
    "product_judgment",
    "stage",
    "goal",
    "goal_edit_proposal",
    "node_edit_proposal",
    "communication",
    "change_event",
    "attribution_session",
    "attribution_delegation",
    "guidance_entry",
    "research_context",
    "literature_entry",
    "cluster_graph",
    "cluster_node",
    "research_file",
    "record_directory",
    "imported_material",
)

#: Families in the optional-accompanying-material category, each gated on its
#: scope key and on the origin's audience ceiling.
OPTIONAL_FAMILIES: tuple[str, ...] = (
    "operational_preferences",
    "presentation_state",
    "workspace_bookkeeping",
    "restricted_literature_entry",
    "user_note_file",
    "main_agent_file",
    "restricted_literature_file",
)

#: Every family name, research state first.
FAMILY_NAMES: tuple[str, ...] = RESEARCH_STATE_FAMILIES + OPTIONAL_FAMILIES

#: How each family is published.
SHAPE_BY_FAMILY: Mapping[str, FamilyShape] = {
    "node": "unit",
    "node_assessment": "unit",
    "node_annotation": "unit",
    "node_provenance": "unit",
    "flag_event": "unit",
    "node_review_judgment": "unit",
    "product_judgment": "unit",
    "stage": "unit",
    "goal": "unit",
    "goal_edit_proposal": "unit",
    "node_edit_proposal": "unit",
    "communication": "unit",
    "change_event": "unit",
    "attribution_session": "unit",
    "attribution_delegation": "unit",
    "guidance_entry": "unit",
    "research_context": "unit",
    "literature_entry": "unit",
    "cluster_graph": "unit",
    "cluster_node": "unit",
    "research_file": "file",
    "record_directory": "directory",
    "imported_material": "directory",
    "operational_preferences": "unit",
    "presentation_state": "unit",
    "workspace_bookkeeping": "unit",
    "restricted_literature_entry": "unit",
    "user_note_file": "file",
    "main_agent_file": "file",
    "restricted_literature_file": "file",
}

#: The families a contribution provenance entry may name as a unit. Inside the
#: scientific graph the contribution unit is a Goal, which covers its Stages,
#: their nodes and all their evidence; outside it, one independently authored
#: object or one file. Three families are selections over workspace state rather
#: than authored objects and travel under a checkpoint's effective scope without
#: an entry of their own: `operational_preferences` and `presentation_state`, one
#: unit per project each, and `workspace_bookkeeping`, one unit per attached
#: origin. `sharing_source_units.family` carries the same set as a CHECK.
CONTRIBUTION_UNIT_FAMILIES: tuple[str, ...] = (
    "goal",
    "guidance_entry",
    "research_context",
    "literature_entry",
    "restricted_literature_entry",
    "cluster_graph",
    "record_directory",
    "imported_material",
    "research_file",
    "user_note_file",
    "main_agent_file",
)

#: Every family name in the order its rows are applied, which is the sharing
#: contract's bulk-helper order. `capture.py`'s build of a checkpoint's database
#: and `install.py` walk this tuple, dispatching each family's `SharedRow`s with
#: ``getattr(store, family.APPLY)``; a family whose `APPLY` is `None` dispatches
#: nothing. The comments mark the numbered steps of the contract's order, which
#: is what satisfies the foreign keys.
APPLY_ORDER: tuple[str, ...] = (
    "goal",                        # 1. targets
    "goal_edit_proposal",          #    targets.pending_edit
    "communication",               # 2. communications
    "attribution_session",         # 3. staffing placeholders, then agent_sessions
    "node",                        # 4. nodes and its child collections
    "node_assessment",             #    the assessment columns of nodes
    "stage",                       # 5. draft_handles, draft_resolution_targets
    "node_annotation",             # 6. node_annotations
    "node_provenance",             #    provenance; node_layout, the third table of
                                   #    step 6, belongs to presentation_state, which
                                   #    holds one position and takes the later one
    "node_review_judgment",        # 7. node_review_judgments
    "flag_event",                  #    flag_history
    "product_judgment",            # 8. product_judgments
    "node_edit_proposal",          # 9. node_edit_proposals
    "attribution_delegation",      # 10. delegation_events
    "literature_entry",            # 11. papers, paper_authors, paper_tags, paper_notes
    "restricted_literature_entry",
    "cluster_graph",               # 12. cluster_graphs, then cluster_nodes
    "cluster_node",
    "guidance_entry",              # 13. project_guidance_entries
    "change_event",                # 14. change_log
    "presentation_state",          # 15. attention_acks, project_state_values, and
                                   #     step 6's node_layout
    "imported_material",           #     the wizard manifest keys
    "workspace_bookkeeping",       # 16. the sharing bookkeeping tables
    "research_context",            # the settings leaves, applied from the staged file
    "operational_preferences",
    "research_file",               # the file families: bytes, no rows
    "record_directory",
    "user_note_file",
    "main_agent_file",
    "restricted_literature_file",
)

#: The families whose units are settings leaves rather than rows. They carry no
#: `APPLY`: an install applies them in its `finishing` phase, from the staged
#: file, because `config.json` is not part of the SQL transaction, and a
#: materialization writes them into the `config.json` its own paths resolve.
SETTINGS_FAMILIES: tuple[str, ...] = (
    "research_context",
    "operational_preferences",
)

#: The unit id of a singleton unit family, one unit per project (sharing.md
#: §"Types").
SINGLETON_UNIT_ID = "project"

#: The scope key each optional family is gated on.
SCOPE_KEY_BY_FAMILY: Mapping[str, ScopeKey] = {
    "operational_preferences": "preferences",
    "presentation_state": "presentation",
    "workspace_bookkeeping": "bookkeeping",
    "restricted_literature_entry": "restricted_literature",
    "user_note_file": "user_notes",
    "main_agent_file": "main_agent",
    "restricted_literature_file": "restricted_literature",
}


@runtime_checkable
class UnitFamily(Protocol):
    """A family serialized as one canonical-JSON object per portable identity.

    `references` is the family's own Reference Classification rows, keyed by
    published field name. `serialize` reads the live state; `deserialize`
    validates a payload into the shape the install helpers consume, and `APPLY`
    names the store method that takes it.
    """

    name: str
    category: FamilyCategory
    shape: FamilyShape
    references: Mapping[str, ReferenceKind]
    APPLY: str | None

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]: ...

    def serialize(
        self, context: CaptureContext, unit_id: str
    ) -> Mapping[str, Any]: ...

    def deserialize(self, payload: Mapping[str, Any]) -> Mapping[str, Any]: ...


@runtime_checkable
class FileFamily(Protocol):
    """A family carrying one entry per file path under an anchor.

    A file's object is its raw bytes, so the family's whole job is to say which
    paths belong to it and where each one is read from, and its `APPLY` is
    `None`. `anchor` is the anchor the family's contribution unit is taken
    under; `anchors` is every anchor kind its plans carry, which for
    `research_file` is three, and `anchor` is one of them. A caller resolving
    or grouping plans reads each `FilePlan`'s own anchor.

    `carries` answers, from its two arguments alone and without reading the
    disk, whether a file at ``path`` under ``anchor`` is one the family's plans
    can claim: the anchor's kind is one of `anchors`, and the path lies in the
    family's path class there, read from the constants the plans read. A
    checkpoint's file row is held to it (`database.file_row`), so what a
    family carries is part of the format (sharing.md § Format versioning).
    """

    name: str
    category: FamilyCategory
    shape: FamilyShape
    anchor: AnchorKind
    anchors: tuple[AnchorKind, ...]
    APPLY: str | None

    def plans(self, context: CaptureContext) -> tuple[FilePlan, ...]: ...

    def carries(self, anchor: FileAnchor, path: str) -> bool: ...


@runtime_checkable
class DirectoryFamily(Protocol):
    """A family carrying one entry per directory, taken whole.

    The directory's object holds its member listing together with the family's
    own fields, which `plans` supplies per directory. A family whose own fields
    have a live row behind them carries an `APPLY` and supplies `deserialize`
    over that object, as a unit family does, which the registry checks when it
    assembles; one whose object is only its members carries `APPLY = None`.

    A root may be one file rather than a directory, and the family is what says
    so: `root_is_file` answers it for a plan's fields or a published object, and
    `file_root_object` names the one object a published file root is, or `None`
    for a directory root. Both raise `ValidationError` on a root kind the family
    does not admit. Capture copies a root in the shape its plan was given and
    writes its root row from the second, and install places a published root
    through the second.

    `published` reads a checkpoint side: every directory unit its database
    holds, by unit id, as the published object the sender's capture produced,
    from the family's own rows, each unit's root row object and member rows in
    ``roots``, and, through ``read``, the bytes of a member a field is read from.
    `root_field` names the published object's field holding the root's path.
    """

    name: str
    category: FamilyCategory
    shape: FamilyShape
    references: Mapping[str, ReferenceKind]
    APPLY: str | None
    root_field: str

    def plans(self, context: CaptureContext) -> tuple[DirectoryPlan, ...]: ...

    def root_is_file(self, unit: Mapping[str, Any]) -> bool: ...

    def file_root_object(self, listing: Mapping[str, Any]) -> str | None: ...

    def published(
        self,
        context: CaptureContext,
        roots: Mapping[str, tuple[str | None, list[list[str]]]],
        read: Callable[[str], bytes],
    ) -> Mapping[str, Mapping[str, Any]]: ...


#: One family serializer, whichever shape it is.
Family = UnitFamily | FileFamily | DirectoryFamily

#: Sentinel for a family that declares no `APPLY` at all, which a `None` cannot
#: stand in for.
_MISSING = object()

#: What a directory family and a file family each supply beside their plans.
_HOOKS_BY_SHAPE: Mapping[str, tuple[str, ...]] = {
    "directory": ("root_is_file", "file_root_object", "published"),
    "file": ("carries",),
}


class _FamilyRegistry(Mapping[str, Any]):
    """The registry of serializer modules, assembled on first use.

    Assembly imports every module in this package, so it is deferred until a
    caller actually needs a serializer: the family name constants above are read
    by the manifest codec and by contract tests, which have no business pulling
    the whole store in behind them.
    """

    def __init__(self) -> None:
        self._families: dict[str, Any] | None = None

    def __getitem__(self, name: str) -> Any:
        return self._assembled()[name]

    def __iter__(self) -> Iterator[str]:
        return iter(self._assembled())

    def __len__(self) -> int:
        return len(self._assembled())

    def __repr__(self) -> str:
        if self._families is None:
            return "<FAMILY_REGISTRY (not yet assembled)>"
        return f"<FAMILY_REGISTRY {sorted(self._families)}>"

    def _assembled(self) -> dict[str, Any]:
        if self._families is None:
            self._families = _discover_families()
        return self._families


def _discover_families() -> dict[str, Any]:
    """Import this package's modules and take the `FAMILY` each one declares."""
    found: dict[str, Any] = {}
    for module_info in pkgutil.iter_modules(__path__):
        if module_info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{__name__}.{module_info.name}")
        family = getattr(module, "FAMILY", None)
        if family is None:
            continue
        _validate_family(module.__name__, family)
        if family.name in found:
            raise ValidationError(
                f"two serializer modules declare the {family.name} family"
            )
        found[family.name] = family
    return {name: found[name] for name in FAMILY_NAMES if name in found}


def _validate_family(module_name: str, family: Any) -> None:
    """Refuse a serializer whose declarations disagree with the family tables."""
    name = getattr(family, "name", None)
    if name not in FAMILY_NAMES:
        raise ValidationError(
            f"{module_name} declares a family named {name!r}, which is not a "
            "published unit family"
        )
    expected_shape = SHAPE_BY_FAMILY[name]
    if getattr(family, "shape", None) != expected_shape:
        raise ValidationError(
            f"the {name} family's shape is {expected_shape!r}, not "
            f"{getattr(family, 'shape', None)!r}"
        )
    expected_category = (
        "research_state" if name in RESEARCH_STATE_FAMILIES else "optional"
    )
    if getattr(family, "category", None) != expected_category:
        raise ValidationError(
            f"the {name} family's category is {expected_category!r}, not "
            f"{getattr(family, 'category', None)!r}"
        )
    apply = getattr(family, "APPLY", _MISSING)
    if apply is _MISSING:
        raise ValidationError(f"the {name} family declares no APPLY")
    if apply is not None and not (isinstance(apply, str) and apply):
        raise ValidationError(
            f"the {name} family's APPLY names a store method or is None: {apply!r}"
        )
    if apply is not None and name in SETTINGS_FAMILIES:
        raise ValidationError(
            f"the {name} family's unit is a settings leaf, so it carries no APPLY"
        )
    if expected_shape == "directory" and apply is not None:
        if not callable(getattr(family, "deserialize", None)):
            raise ValidationError(
                f"the {name} family carries an APPLY, so it supplies deserialize"
            )
    if expected_shape == "directory":
        root_field = getattr(family, "root_field", None)
        if not isinstance(root_field, str) or not root_field:
            raise ValidationError(
                f"the {name} family is a directory family, so it names its root_field"
            )
    if expected_shape == "file":
        anchors = getattr(family, "anchors", ())
        if not isinstance(anchors, tuple) or not anchors:
            raise ValidationError(
                f"the {name} family declares the anchor kinds it plans under"
            )
        unknown = [kind for kind in anchors if kind not in _ANCHOR_KINDS]
        if unknown:
            raise ValidationError(
                f"the {name} family plans under no "
                f"{', '.join(repr(kind) for kind in unknown)}"
            )
        if getattr(family, "anchor", None) not in anchors:
            raise ValidationError(
                f"the {name} family's contribution anchor is one it plans under"
            )
    for hook in _HOOKS_BY_SHAPE.get(expected_shape, ()):
        if not callable(getattr(family, hook, None)):
            raise ValidationError(
                f"the {name} family is a {expected_shape} family, so it supplies {hook}"
            )


#: Every family a serializer module declares, in `FAMILY_NAMES` order.
FAMILY_REGISTRY: Mapping[str, Family] = _FamilyRegistry()


def family_for(name: str) -> Family:
    """The serializer for ``name``."""
    if name not in FAMILY_NAMES:
        raise NotFoundError(f"unknown published unit family: {name!r}")
    try:
        return FAMILY_REGISTRY[name]
    except KeyError:
        raise NotFoundError(
            f"no serializer module declares the {name} family"
        ) from None


__all__ = [
    "APPLY_ORDER",
    "SETTINGS_FAMILIES",
    "CONTRIBUTION_UNIT_FAMILIES",
    "DirectoryFamily",
    "FAMILY_NAMES",
    "FAMILY_REGISTRY",
    "Family",
    "FileFamily",
    "NameRead",
    "OPTIONAL_FAMILIES",
    "RESEARCH_STATE_FAMILIES",
    "SCOPE_KEY_BY_FAMILY",
    "SHAPE_BY_FAMILY",
    "SINGLETON_UNIT_ID",
    "ShapeError",
    "UnitFamily",
    "display_name",
    "label_name",
    "LABELLED_FAMILIES",
    "unit_references",
    "family_for",
]
