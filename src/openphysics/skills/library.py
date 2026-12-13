"""Authored skill source loading and validation (v2)."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Literal, Mapping

from openphysics.skills.sections import (
    SectionRegistry,
    get_builtin_section_registry,
)

from ._source_cache import cached_by_source_signature


DiagnosticSeverity = Literal["error", "warning"]

ROLE_KIND = "role"
CAPABILITY_KIND = "capability"
GUIDE_KIND = "guide"
CANON_KIND = "canon"

# Folders under skill-source/ that may contain skill blocks.
_BLOCK_FOLDER_BY_KIND: dict[str, str] = {
    ROLE_KIND: "roles",
    CAPABILITY_KIND: "capabilities",
    GUIDE_KIND: "guides",
    CANON_KIND: "canon",
}
_KIND_BY_BLOCK_FOLDER: dict[str, str] = {v: k for k, v in _BLOCK_FOLDER_BY_KIND.items()}
# Folders we walk to find skill-block sources (excludes fragments/ which is
# handled by openphysics.skills.fragments).
_KNOWN_BLOCK_FOLDERS: frozenset[str] = frozenset(_KIND_BY_BLOCK_FOLDER)

DEFAULT_ROLE_MAX_WORDS = 500
DEFAULT_CAPABILITY_MAX_WORDS = 500
DEFAULT_GUIDE_MAX_WORDS = 500
DEFAULT_CANON_MAX_WORDS = 500
DEFAULT_ROLE_DISPLAY_ORDER = 100
# The Orchestrator dispatch hub has no graph-read tools, so its subscriptions are
# its entire state view; with the former unconditional get_status blocks now
# subscriptions — plus the serve-cursor blocks (relay handoff, workflow knobs,
# settings delta, composition state), which collapse when unchanged, so list
# size no longer maps to per-turn payload size — it legitimately carries 17.
# This is a per-source-block authoring-hygiene warning (advisory, never blocks
# compose); the joint-AO merged orchestrator--assistant bundle unions larger
# and is deliberately not re-checked — its size is the sum of two
# individually-vetted roles, not an authoring slip.
OVERLARGE_STARTUP_SUBSCRIPTION_LIMIT = 17

_POINTER_HEADING_RE = re.compile(r"^\s*##\s+Pointer\s*$", re.MULTILINE)
_SUBSTITUTION_TOKEN_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_:]*$")
_DOTTED_PATH_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*(\.[a-zA-Z_][a-zA-Z0-9_]*)+$")


# ------------------------------------------------------------------- diagnostics


@dataclass(frozen=True, slots=True)
class SkillDiagnostic:
    """Validation or parsing diagnostic for authored skill source."""

    severity: DiagnosticSeverity
    code: str
    message: str
    path: str | None = None
    block_id: str | None = None
    role_id: str | None = None


# --------------------------------------------------------------------- entities


@dataclass(frozen=True, slots=True)
class SourceBlock:
    """One markdown source block with YAML metadata (skill block, not fragment)."""

    block_id: str
    kind: str
    metadata: dict[str, Any]
    body: str
    path: str
    relative_path: str
    raw_hash: str

    def word_count(self) -> int:
        return len(re.findall(r"\b[\w'-]+\b", self.body))


@dataclass(frozen=True, slots=True)
class CapabilityAttachment:
    """One entry in a role's ``capability_skills:`` list.

    The ``^`` prefix in the YAML signals preload: the capability's skill
    file is injected into the agent's context at startup (Claude Code:
    written into the agent file's ``skills:`` frontmatter). Bare entries
    are lazy — loaded on demand when the agent invokes the skill.

    Other harnesses (Codex, etc.) ignore ``preload``; their adapters
    render the capability pointer in the role bundle body, and the agent
    reads the skill file via the standard Read tool when needed.
    """

    id: str
    preload: bool = False


@dataclass(frozen=True, slots=True)
class RoleMetadata:
    """v2 role manifest: fragment references plus minimal role-specific prose.

    Per-section fragment-id lists live in :attr:`section_lists`, keyed by the
    section id declared in ``sections.yaml``. Reference-site predicates (the
    inline mapping form ``{id: ..., applies_when: {...}}``) live alongside in
    :attr:`section_overrides` — a ``{section_id: {fragment_id:
    override_predicate}}`` mapping. State-subscription ids (the parameter to
    ``get_startup_brief``) live in :attr:`startup_state_subscription`; they
    are not a section and do not render into the bundle body.
    """

    block_id: str
    role_id: str
    display_name: str
    role_summary: str
    delegation_summary: str
    # One sentence, the description of the persona skill a main-slot bundle
    # carrying this role renders as. Required for ``must_be_main`` roles.
    skill_summary: str | None = None
    capability_skills: tuple[CapabilityAttachment, ...] = ()
    startup_state_subscription: tuple[str, ...] = ()
    # Serve-delivered instruction declarations (``status_instruction.*`` ids).
    # Not a section: the fragments never render into the bundle — the list
    # shapes the role-set's receivable set on the composition manifest. A
    # declaration-site override predicate (compose-time keys) lives in
    # :attr:`status_instruction_overrides`.
    status_instructions: tuple[str, ...] = ()
    status_instruction_overrides: dict[str, dict[str, Any]] = field(
        default_factory=dict
    )
    primary_tools: tuple[str, ...] = ()
    section_lists: dict[str, tuple[str, ...]] = field(default_factory=dict)
    section_overrides: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    max_words: int = DEFAULT_ROLE_MAX_WORDS
    display_order: int = DEFAULT_ROLE_DISPLAY_ORDER
    must_be_main: bool = False
    can_orchestrate: bool = False
    reviews: str | None = None
    body: str = ""

    @classmethod
    def from_block(
        cls,
        block: SourceBlock,
        *,
        section_registry: SectionRegistry | None = None,
    ) -> "RoleMetadata":
        registry = section_registry or get_builtin_section_registry()
        meta = block.metadata
        section_lists: dict[str, tuple[str, ...]] = {}
        section_overrides: dict[str, dict[str, dict[str, Any]]] = {}
        for section in registry.sections:
            ids, overrides = _parse_section_entries(meta.get(section.id))
            section_lists[section.id] = ids
            if overrides:
                section_overrides[section.id] = overrides
        instruction_ids, instruction_overrides = _parse_section_entries(
            meta.get("status_instructions")
        )
        return cls(
            block_id=block.block_id,
            role_id=str(meta["role_id"]),
            display_name=str(meta["display_name"]),
            role_summary=str(meta["role_summary"]),
            delegation_summary=str(meta["delegation_summary"]),
            skill_summary=_optional_string(meta.get("skill_summary")),
            capability_skills=_parse_capability_skills(meta.get("capability_skills")),
            startup_state_subscription=_string_tuple(meta.get("startup_state_subscription")),
            status_instructions=instruction_ids,
            status_instruction_overrides=instruction_overrides,
            primary_tools=_string_tuple(meta.get("primary_tools")),
            section_lists=section_lists,
            section_overrides=section_overrides,
            max_words=int(meta.get("max_words", DEFAULT_ROLE_MAX_WORDS)),
            display_order=_int_with_default(meta.get("display_order"), DEFAULT_ROLE_DISPLAY_ORDER),
            must_be_main=bool(meta.get("must_be_main", False)),
            can_orchestrate=bool(meta.get("can_orchestrate", False)),
            reviews=_optional_string(meta.get("reviews")),
            body=block.body,
        )

    def section(self, section_id: str) -> tuple[str, ...]:
        """Return the fragment-id list for ``section_id`` (empty if absent)."""
        return self.section_lists.get(section_id, ())

    def override_predicate(
        self, section_id: str, fragment_id: str
    ) -> dict[str, Any] | None:
        """Return the reference-site ``applies_when`` for ``fragment_id`` in
        ``section_id`` if one was declared, else ``None``.
        """
        return self.section_overrides.get(section_id, {}).get(fragment_id)


def _parse_section_entries(
    value: Any,
) -> tuple[tuple[str, ...], dict[str, dict[str, Any]]]:
    """Parse a role-frontmatter section list into ``(ids, override_map)``.

    Accepts either a list of bare strings or a mix of strings and
    ``{id: ..., applies_when: {...}}`` mappings.
    """
    if value is None:
        return (), {}
    if isinstance(value, str):
        return (value,), {}
    if not isinstance(value, (list, tuple)):
        return (str(value),), {}
    ids: list[str] = []
    overrides: dict[str, dict[str, Any]] = {}
    for item in value:
        if isinstance(item, dict):
            raw_id = item.get("id")
            if not isinstance(raw_id, str):
                continue
            ids.append(raw_id)
            applies_when = item.get("applies_when")
            if isinstance(applies_when, dict) and applies_when:
                overrides[raw_id] = dict(applies_when)
        else:
            ids.append(str(item))
    return tuple(ids), overrides


@dataclass(frozen=True, slots=True)
class SubstitutionSource:
    """A capability-supplied substitution token.

    The compositor invokes ``source_callable`` (a no-arg dotted import path)
    once per compose, passes the result through ``formatter`` (or a default
    formatter when ``None``), and registers the resulting string under
    ``token`` in the substitution context for that bundle.
    """

    token: str
    source_callable: str
    formatter: str | None = None


@dataclass(frozen=True, slots=True)
class PointerOverride:
    """One audience-conditioned variant of a capability's pointer sentence.

    Evaluated at compose against the member's compose state (bundle-shape keys
    included); the first passing override replaces ``pointer`` in that bundle.
    """

    pointer: str
    applies_when: Mapping[str, Any]


def _pointer_overrides(value: Any) -> tuple[PointerOverride, ...]:
    """Parse the ``pointer_overrides`` frontmatter list; malformed entries are
    dropped here and reported by the loader validation."""
    if not isinstance(value, (list, tuple)):
        return ()
    overrides: list[PointerOverride] = []
    for entry in value:
        if not isinstance(entry, Mapping):
            continue
        pointer = entry.get("pointer")
        applies_when = entry.get("applies_when")
        if not isinstance(pointer, str) or not pointer.strip():
            continue
        if not isinstance(applies_when, Mapping) or not applies_when:
            continue
        overrides.append(
            PointerOverride(pointer=pointer.strip(), applies_when=dict(applies_when))
        )
    return tuple(overrides)


@dataclass(frozen=True, slots=True)
class CapabilityMetadata:
    """v2 capability skill block.

    ``contributions`` carries the per-section contribution lists (bare section-id fields)
    from frontmatter, keyed by the bare section id (the same key used in
    :class:`RoleMetadata.section_lists`).
    """

    block_id: str
    capability_id: str
    display_name: str
    render_as_separate_skill_file: bool = False
    render_when_unattached: bool = False
    composes_capabilities: tuple[str, ...] = ()
    package_name: str | None = None
    skill_summary: str | None = None
    pointer: str | None = None
    pointer_overrides: tuple[PointerOverride, ...] = ()
    provides_tools: tuple[str, ...] = ()
    contributions: dict[str, tuple[str, ...]] = field(default_factory=dict)
    provides_substitutions: tuple[SubstitutionSource, ...] = ()
    max_words: int = DEFAULT_CAPABILITY_MAX_WORDS
    body: str = ""

    @classmethod
    def from_block(
        cls,
        block: SourceBlock,
        *,
        section_registry: SectionRegistry | None = None,
    ) -> "CapabilityMetadata":
        registry = section_registry or get_builtin_section_registry()
        meta = block.metadata
        contributions: dict[str, tuple[str, ...]] = {}
        for section in registry.sections:
            if section.render == "tools":
                # Tool routing is provides_tools' job (flat aliases +
                # tool_group.* refs); capabilities carry no `tools` field.
                continue
            values = _string_tuple(meta.get(section.id))
            if values:
                contributions[section.id] = values
        return cls(
            block_id=block.block_id,
            capability_id=str(meta["capability_id"]),
            display_name=str(meta["display_name"]),
            render_as_separate_skill_file=bool(meta.get("render_as_separate_skill_file", False)),
            render_when_unattached=bool(meta.get("render_when_unattached", False)),
            composes_capabilities=_string_tuple(meta.get("composes_capabilities")),
            package_name=_optional_string(meta.get("package_name")),
            skill_summary=_optional_string(meta.get("skill_summary")),
            pointer=_optional_string(meta.get("pointer")),
            pointer_overrides=_pointer_overrides(meta.get("pointer_overrides")),
            provides_tools=_string_tuple(meta.get("provides_tools")),
            contributions=contributions,
            provides_substitutions=_substitution_sources(meta.get("provides_substitutions")),
            max_words=int(meta.get("max_words", DEFAULT_CAPABILITY_MAX_WORDS)),
            body=block.body,
        )

    def contribution(self, section_id: str) -> tuple[str, ...]:
        """Return the contributed fragment-id list for ``section_id``."""
        return self.contributions.get(section_id, ())

    @property
    def resolved_package_name(self) -> str:
        """The importable/installable package name — ``package_name`` when set, else the
        ``capability_id`` (they coincide for Python's sympy/mpmath; Julia's symbolics /
        diffeq set an explicit ``Symbolics`` / ``DifferentialEquations``)."""
        return self.package_name or self.capability_id


@dataclass(frozen=True, slots=True)
class CanonMetadata:
    """v2 canon block: the flat authored root-guidance body (exactly one per
    library). It is not part of the per-member bundle set; the compositor
    expands its body-level conditionals before provider adapters render it as
    the root file."""

    block_id: str
    max_words: int
    body: str

    @classmethod
    def from_block(cls, block: SourceBlock) -> "CanonMetadata":
        meta = block.metadata
        return cls(
            block_id=block.block_id,
            max_words=int(meta.get("max_words", DEFAULT_CANON_MAX_WORDS)),
            body=block.body,
        )


@dataclass(frozen=True, slots=True)
class GuideMetadata:
    """v2 guide block: an authored, user-invokable standalone skill.

    A guide always renders as a standalone skill file (one per provider via the
    adapter render contract). It is not a host capability and carries no
    enable/toggle flag; it is reached by invocation.
    """

    block_id: str
    guide_id: str
    display_name: str
    skill_summary: str
    readers: tuple[str, ...] = ()
    provides_tools: tuple[str, ...] = ()
    provides_substitutions: tuple[SubstitutionSource, ...] = ()
    max_words: int = DEFAULT_GUIDE_MAX_WORDS
    body: str = ""

    @classmethod
    def from_block(cls, block: SourceBlock) -> "GuideMetadata":
        meta = block.metadata
        return cls(
            block_id=block.block_id,
            guide_id=str(meta["guide_id"]),
            display_name=str(meta["display_name"]),
            skill_summary=str(meta["skill_summary"]),
            readers=_string_tuple(meta.get("readers")),
            provides_tools=_string_tuple(meta.get("provides_tools")),
            provides_substitutions=_substitution_sources(meta.get("provides_substitutions")),
            max_words=int(meta.get("max_words", DEFAULT_GUIDE_MAX_WORDS)),
            body=block.body,
        )


@dataclass(frozen=True, slots=True)
class SourceLibrary:
    """Loaded authored skill blocks plus load-time diagnostics."""

    root: str
    blocks: tuple[SourceBlock, ...]
    diagnostics: tuple[SkillDiagnostic, ...] = ()

    def get_block(self, block_id: str) -> SourceBlock | None:
        for block in self.blocks:
            if block.block_id == block_id:
                return block
        return None

    def role_blocks(self) -> tuple[SourceBlock, ...]:
        return tuple(block for block in self.blocks if block.kind == ROLE_KIND)

    def capability_blocks(self) -> tuple[SourceBlock, ...]:
        return tuple(block for block in self.blocks if block.kind == CAPABILITY_KIND)

    def canon_blocks(self) -> tuple[SourceBlock, ...]:
        return tuple(block for block in self.blocks if block.kind == CANON_KIND)

    def guide_blocks(self) -> tuple[SourceBlock, ...]:
        return tuple(block for block in self.blocks if block.kind == GUIDE_KIND)

    def list_role_metadata(
        self,
        *,
        section_registry: SectionRegistry | None = None,
    ) -> tuple[RoleMetadata, ...]:
        registry = section_registry or get_builtin_section_registry()
        out: list[RoleMetadata] = []
        for block in self.role_blocks():
            try:
                out.append(RoleMetadata.from_block(block, section_registry=registry))
            except (TypeError, ValueError, KeyError):
                continue
        out.sort(key=lambda r: (r.display_order, r.role_id))
        return tuple(out)

    def get_role_metadata(
        self,
        role_id: str,
        *,
        section_registry: SectionRegistry | None = None,
    ) -> RoleMetadata | None:
        for role in self.list_role_metadata(section_registry=section_registry):
            if role.role_id == role_id:
                return role
        return None

    def list_capability_metadata(
        self,
        *,
        section_registry: SectionRegistry | None = None,
    ) -> tuple[CapabilityMetadata, ...]:
        registry = section_registry or get_builtin_section_registry()
        out: list[CapabilityMetadata] = []
        for block in self.capability_blocks():
            try:
                out.append(
                    CapabilityMetadata.from_block(block, section_registry=registry)
                )
            except (TypeError, ValueError, KeyError):
                continue
        return tuple(out)

    def list_canon_metadata(self) -> tuple[CanonMetadata, ...]:
        out: list[CanonMetadata] = []
        for block in self.canon_blocks():
            try:
                out.append(CanonMetadata.from_block(block))
            except (TypeError, ValueError, KeyError):
                continue
        return tuple(out)

    def canon_body(self) -> str:
        """The unexpanded root-file template body; ``""`` if absent."""
        blocks = self.list_canon_metadata()
        return blocks[0].body if blocks else ""

    def list_guide_metadata(self) -> tuple[GuideMetadata, ...]:
        out: list[GuideMetadata] = []
        for block in self.guide_blocks():
            try:
                out.append(GuideMetadata.from_block(block))
            except (TypeError, ValueError, KeyError):
                continue
        return tuple(out)

# ----------------------------------------------------------------------- loader


def _load_builtin_source_library_uncached() -> SourceLibrary:
    from .roots import skill_source_root

    return _load_traversable_source_library(
        skill_source_root(), root_label="builtin:skill-source"
    )


def load_builtin_source_library() -> SourceLibrary:
    """Load OpenPhysics's bundled authored skill-block library (roles + capabilities + guides).

    Skips the ``fragments/`` subtree — those are loaded via
    :func:`openphysics.skills.fragments.load_builtin_fragment_registry`. Cached
    against the ``skill-source`` signature: the disk walk re-runs only when the
    tree changes.
    """
    return cached_by_source_signature(
        "source_library", _load_builtin_source_library_uncached
    )


def load_source_library(path: str | Path) -> SourceLibrary:
    """Load a skill-block library from a filesystem path (skips ``fragments/``)."""
    root = Path(path)
    if not root.exists():
        return SourceLibrary(
            root=str(root),
            blocks=(),
            diagnostics=(
                SkillDiagnostic(
                    severity="error",
                    code="source_root_missing",
                    message=f"Source library root does not exist: {root}",
                    path=str(root),
                ),
            ),
        )
    return _load_traversable_source_library(root, root_label=str(root))


def validate_source_library(
    library: SourceLibrary,
    *,
    fragment_registry: Any | None = None,
    known_tool_ids: Iterable[str] | None = None,
    known_capability_ids: Iterable[str] | None = None,
    section_registry: SectionRegistry | None = None,
    known_state_subscription_ids: Iterable[str] | None = None,
) -> list[SkillDiagnostic]:
    """Validate a v2 skill-block library against the strict-for-authors rules.

    ``fragment_registry`` (optional) enables fragment-id resolution checks for
    every list field that names fragment ids. When omitted, those checks are
    skipped — useful for partial validation or test-only contexts.
    """
    registry = section_registry or get_builtin_section_registry()
    diagnostics = list(library.diagnostics)
    diagnostics.extend(_validate_block_identity(library.blocks))
    capability_ids = (
        set(known_capability_ids)
        if known_capability_ids is not None
        else {
            cap.capability_id
            for cap in library.list_capability_metadata(section_registry=registry)
        }
    )
    state_subscription_ids = (
        set(known_state_subscription_ids)
        if known_state_subscription_ids is not None
        else _known_state_subscription_ids_default()
    )
    main_role_ids = {
        str(block.metadata.get("role_id"))
        for block in library.role_blocks()
        if block.metadata.get("role_id") and block.metadata.get("must_be_main")
    }
    diagnostics.extend(
        _validate_capabilities(
            library.capability_blocks(),
            fragment_registry,
            section_registry=registry,
            known_main_role_ids=main_role_ids,
        )
    )
    composed_child_ids = {
        str(child_id)
        for block in library.capability_blocks()
        for child_id in _string_tuple(block.metadata.get("composes_capabilities"))
    }
    diagnostics.extend(
        _validate_roles(
            library.role_blocks(),
            fragment_registry=fragment_registry,
            known_tool_ids=known_tool_ids,
            known_capability_ids=capability_ids,
            composed_child_ids=composed_child_ids,
            section_registry=registry,
            known_state_subscription_ids=state_subscription_ids,
        )
    )
    diagnostics.extend(_validate_canon(library.canon_blocks()))
    role_ids = {
        str(block.metadata.get("role_id"))
        for block in library.role_blocks()
        if block.metadata.get("role_id")
    }
    diagnostics.extend(
        _validate_guides(
            library.guide_blocks(),
            known_capability_ids=capability_ids,
            known_role_ids=role_ids,
            known_main_role_ids=main_role_ids,
        )
    )
    diagnostics.sort(key=lambda d: (d.path or "", d.code, d.message))
    return diagnostics


def _known_state_subscription_ids_default() -> set[str]:
    """Resolve the default set of state-subscription ids from the catalog.

    Late-imported to avoid an import cycle (``state_subscriptions`` depends
    on ``library`` indirectly through ``fragments``).
    """
    try:
        from openphysics.skills.state_subscriptions import (
            known_state_subscription_ids,
        )
    except ImportError:
        return set()
    return set(known_state_subscription_ids())


# ------------------------------------------------------------------- internals


def _load_traversable_source_library(root: Any, *, root_label: str) -> SourceLibrary:
    blocks: list[SourceBlock] = []
    diagnostics: list[SkillDiagnostic] = []
    for source, expected_kind in _iter_skill_block_sources(root):
        raw = source.read_text(encoding="utf-8")
        relative_path = _relative_traversable_path(root, source)
        block, block_diagnostics = _parse_source_block(
            raw,
            path=str(source),
            relative_path=relative_path,
        )
        if block is not None:
            if block.kind and block.kind != expected_kind:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="warning",
                        code="block_in_wrong_folder",
                        message=(
                            f"Block declares kind '{block.kind}' but is located under "
                            f"folder '{_BLOCK_FOLDER_BY_KIND.get(expected_kind, expected_kind)}/' "
                            f"(expected kind '{expected_kind}')."
                        ),
                        path=str(source),
                        block_id=block.block_id or None,
                    )
                )
            blocks.append(block)
        diagnostics.extend(block_diagnostics)
    blocks.sort(key=lambda block: block.relative_path)
    diagnostics.sort(key=lambda d: (d.path or "", d.code, d.message))
    return SourceLibrary(root=root_label, blocks=tuple(blocks), diagnostics=tuple(diagnostics))


def _iter_skill_block_sources(root: Any) -> list[tuple[Any, str]]:
    """Yield ``(source_path, expected_kind)`` for each known block-folder file.

    Only walks the recognized block folders (``roles/``, ``capabilities/``,
    ``guides/``, ``canon/``). The ``fragments/`` subtree is handled by
    :mod:`openphysics.skills.fragments`; anything else under ``skill-source/``
    is ignored.
    """
    if not root.exists():
        return []
    sources: list[tuple[Any, str]] = []
    for child in sorted(root.iterdir(), key=lambda entry: entry.name):
        if not child.is_dir():
            continue
        if child.name not in _KNOWN_BLOCK_FOLDERS:
            continue
        expected_kind = _KIND_BY_BLOCK_FOLDER[child.name]
        for source in _walk_markdown_sources(child):
            sources.append((source, expected_kind))
    return sorted(sources, key=lambda entry: str(entry[0]))


def _walk_markdown_sources(root: Any) -> list[Any]:
    sources: list[Any] = []
    for child in sorted(root.iterdir(), key=lambda entry: entry.name):
        if child.is_dir():
            sources.extend(_walk_markdown_sources(child))
        elif child.is_file() and child.name.endswith(".md"):
            sources.append(child)
    return sources


def _relative_traversable_path(root: Any, source: Any) -> str:
    try:
        return str(Path(source).relative_to(Path(root)))
    except (TypeError, ValueError):
        root_parts = tuple(getattr(root, "parts", ()))
        source_parts = tuple(getattr(source, "parts", ()))
        if root_parts and source_parts[: len(root_parts)] == root_parts:
            return "/".join(source_parts[len(root_parts) :])
        return str(source)


def _parse_source_block(
    raw: str,
    *,
    path: str,
    relative_path: str,
) -> tuple[SourceBlock | None, list[SkillDiagnostic]]:
    import yaml

    lines = raw.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return None, [
            SkillDiagnostic(
                severity="error",
                code="missing_front_matter",
                message="Source block must start with YAML front matter delimited by '---'.",
                path=path,
            )
        ]
    closing_index: int | None = None
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            closing_index = index
            break
    if closing_index is None:
        return None, [
            SkillDiagnostic(
                severity="error",
                code="malformed_front_matter",
                message="Source block YAML front matter is missing a closing '---' delimiter.",
                path=path,
            )
        ]

    metadata_text = "".join(lines[1:closing_index])
    body = "".join(lines[closing_index + 1 :]).lstrip("\n")
    try:
        loaded_metadata = yaml.safe_load(metadata_text) or {}
    except yaml.YAMLError as exc:
        return None, [
            SkillDiagnostic(
                severity="error",
                code="malformed_yaml",
                message=f"Source block YAML front matter could not be parsed: {exc}",
                path=path,
            )
        ]
    if not isinstance(loaded_metadata, dict):
        return None, [
            SkillDiagnostic(
                severity="error",
                code="metadata_not_mapping",
                message="Source block YAML front matter must be a mapping.",
                path=path,
            )
        ]

    metadata = dict(loaded_metadata)
    block_id = str(metadata.get("block_id", "")).strip()
    kind = str(metadata.get("kind", "")).strip()
    block = SourceBlock(
        block_id=block_id,
        kind=kind,
        metadata=metadata,
        body=body,
        path=path,
        relative_path=relative_path,
        raw_hash=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
    )
    return block, []


# ------------------------------------------------------------------ validation


def _validate_block_identity(blocks: tuple[SourceBlock, ...]) -> list[SkillDiagnostic]:
    diagnostics: list[SkillDiagnostic] = []
    seen: dict[str, SourceBlock] = {}
    for block in blocks:
        if not block.block_id:
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="missing_block_id",
                    message="Source block metadata is missing required field 'block_id'.",
                    path=block.path,
                )
            )
        elif block.block_id in seen:
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="duplicate_block_id",
                    message=f"Duplicate source block id '{block.block_id}'.",
                    path=block.path,
                    block_id=block.block_id,
                )
            )
        else:
            seen[block.block_id] = block
        if not block.kind:
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="missing_kind",
                    message="Source block metadata is missing required field 'kind'.",
                    path=block.path,
                    block_id=block.block_id or None,
                )
            )
        elif block.kind not in {ROLE_KIND, CAPABILITY_KIND, GUIDE_KIND, CANON_KIND}:
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="unknown_kind",
                    message=f"Source block has unknown kind '{block.kind}'.",
                    path=block.path,
                    block_id=block.block_id or None,
                )
            )
    return diagnostics


def _validate_roles(
    blocks: tuple[SourceBlock, ...],
    *,
    fragment_registry: Any | None,
    known_tool_ids: Iterable[str] | None,
    known_capability_ids: Iterable[str],
    section_registry: SectionRegistry,
    known_state_subscription_ids: set[str],
    composed_child_ids: Iterable[str] = (),
) -> list[SkillDiagnostic]:
    base_required = (
        "role_id",
        "display_name",
        "role_summary",
        "delegation_summary",
        "startup_state_subscription",
    )
    # Sections marked as "required" in the role schema land here too — for v0.1
    # we treat startup_contract and role_returns as required. caller_passes is
    # optional: the brief shape is documented in comm.get_brief's description
    # and the agent reads it directly at startup, so role-file pre-listing of
    # brief fields is second-hand reference.
    #
    # role_returns is exempt for must_be_main roles (see the per-block check
    # below): main-agent roles are not dispatched-and-reported through
    # comm.write_report, so they may legitimately return nothing structured.
    # startup_contract stays required for every role.
    required_section_ids = ("startup_contract", "role_returns")
    required_fields = base_required + tuple(
        section_id for section_id in required_section_ids
        if section_registry.by_id(section_id) is not None
    )
    diagnostics: list[SkillDiagnostic] = []
    seen_role_ids: dict[str, SourceBlock] = {}
    capability_ids = set(known_capability_ids)
    tool_set = set(known_tool_ids) if known_tool_ids is not None else None

    for block in blocks:
        is_main = bool(block.metadata.get("must_be_main"))
        # A main-slot bundle renders as the harness's persona skill, whose
        # description is this field; without it the skill has no summary to
        # carry.
        if is_main and not block.metadata.get("skill_summary"):
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="main_role_missing_skill_summary",
                    message=(
                        "Role block sets must_be_main and is missing required "
                        "field 'skill_summary'."
                    ),
                    path=block.path,
                    block_id=block.block_id or None,
                    role_id=str(block.metadata.get("role_id") or "") or None,
                )
            )
        for name in required_fields:
            # Main-agent roles need not return anything structured (they are not
            # dispatched-and-reported), so role_returns is not required for them.
            if name == "role_returns" and is_main:
                continue
            if name not in block.metadata or block.metadata[name] in (None, "", []):
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="missing_role_metadata",
                        message=f"Role block is missing required field '{name}'.",
                        path=block.path,
                        block_id=block.block_id or None,
                        role_id=str(block.metadata.get("role_id") or "") or None,
                    )
                )

        role_id = block.metadata.get("role_id")
        role_id_str = str(role_id) if isinstance(role_id, str) and role_id else None
        if role_id_str:
            if role_id_str in seen_role_ids:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="duplicate_role_id",
                        message=f"Duplicate role id '{role_id_str}'.",
                        path=block.path,
                        block_id=block.block_id or None,
                        role_id=role_id_str,
                    )
                )
            else:
                seen_role_ids[role_id_str] = block

        diagnostics.extend(
            _validate_role_section_refs(
                block,
                fragment_registry,
                role_id_str,
                section_registry,
            )
        )
        diagnostics.extend(
            _validate_role_state_subscriptions(
                block, role_id_str, known_state_subscription_ids
            )
        )
        diagnostics.extend(
            _validate_role_status_instructions(block, fragment_registry, role_id_str)
        )
        diagnostics.extend(
            _validate_role_capability_refs(
                block, capability_ids, role_id_str, set(composed_child_ids)
            )
        )
        diagnostics.extend(
            _validate_role_primary_tools(block, role_id_str)
        )
        diagnostics.extend(
            _validate_role_tool_refs(block, tool_set, role_id_str)
        )
        diagnostics.extend(
            _validate_role_subscription_size(block, role_id_str)
        )
        diagnostics.extend(_validate_role_word_budget(block, role_id_str))

    diagnostics.extend(_validate_role_reviews(seen_role_ids))

    return diagnostics


def _validate_role_reviews(
    seen_role_ids: dict[str, SourceBlock],
) -> list[SkillDiagnostic]:
    """Integrity of the `reviews` adversary map (Critic-staff induction).

    `reviews` is the source of truth for the author↔Critic pairing
    (`compositor._induce_critic_staff`). Each declared `reviews` must target an
    existing role, and no two Critics may review the same author (the map is
    keyed by author, so a collision would make the projection ambiguous).
    """
    diagnostics: list[SkillDiagnostic] = []
    reviews_by_author: dict[str, str] = {}
    for role_id, block in seen_role_ids.items():
        target = block.metadata.get("reviews")
        if not target:
            continue
        target = str(target)
        if target not in seen_role_ids:
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="unresolved_reviews_target",
                    message=f"Role '{role_id}' declares reviews='{target}', which is not a known role.",
                    path=block.path,
                    block_id=block.block_id or None,
                    role_id=role_id,
                )
            )
            continue
        if target in reviews_by_author:
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="duplicate_reviews_target",
                    message=(
                        f"Roles '{reviews_by_author[target]}' and '{role_id}' both review "
                        f"'{target}'; an author maps to exactly one Critic."
                    ),
                    path=block.path,
                    block_id=block.block_id or None,
                    role_id=role_id,
                )
            )
        else:
            reviews_by_author[target] = role_id
    return diagnostics


def _validate_role_section_refs(
    block: SourceBlock,
    fragment_registry: Any | None,
    role_id: str | None,
    section_registry: SectionRegistry,
) -> list[SkillDiagnostic]:
    """Validate every section list against ``section_registry``.

    Each entry may be either a bare fragment id (string) or a mapping of the
    form ``{id: <fragment_id>, applies_when: {<predicate>}}`` carrying a
    reference-site predicate override. The section's ``accepts_kinds`` is
    enforced as a kind-prefix whitelist (``fragment_ref_kind_mismatch``) and
    references are resolved against ``fragment_registry`` when supplied
    (``unresolved_fragment_id``).
    """
    diagnostics: list[SkillDiagnostic] = []
    for section in section_registry.sections:
        values = block.metadata.get(section.id)
        if values is None:
            continue
        if not isinstance(values, list):
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="invalid_field_shape",
                    message=f"Role field '{section.id}' must be a list of fragment ids.",
                    path=block.path,
                    block_id=block.block_id or None,
                    role_id=role_id,
                )
            )
            continue
        accepts = section.accepts_kinds
        accept_label = (
            f"'{accepts[0]}.'" if len(accepts) == 1
            else "one of " + ", ".join(f"'{k}.'" for k in accepts)
        )
        for value in values:
            fragment_id, entry_diagnostics = _extract_entry_id(
                value, block, role_id, section.id
            )
            diagnostics.extend(entry_diagnostics)
            if fragment_id is None:
                continue
            kind_prefix = fragment_id.split(".", 1)[0] if "." in fragment_id else ""
            if kind_prefix not in accepts:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="fragment_ref_kind_mismatch",
                        message=(
                            f"Role field '{section.id}' references '{fragment_id}', which "
                            f"does not have the expected prefix {accept_label}."
                        ),
                        path=block.path,
                        block_id=block.block_id or None,
                        role_id=role_id,
                    )
                )
                continue
            if fragment_registry is not None and not fragment_registry.has(fragment_id):
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="unresolved_fragment_id",
                        message=(
                            f"Role field '{section.id}' references unknown fragment "
                            f"'{fragment_id}'."
                        ),
                        path=block.path,
                        block_id=block.block_id or None,
                        role_id=role_id,
                    )
                )
    return diagnostics


def _extract_entry_id(
    entry: Any,
    block: SourceBlock,
    role_id: str | None,
    section_id: str,
) -> tuple[str | None, list[SkillDiagnostic]]:
    """Pull the fragment id from a section list entry; flag bad mapping shapes."""
    if isinstance(entry, dict):
        raw_id = entry.get("id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            return None, [
                SkillDiagnostic(
                    severity="error",
                    code="invalid_section_entry",
                    message=(
                        f"Role field '{section_id}' has a mapping entry missing "
                        "required 'id' (string)."
                    ),
                    path=block.path,
                    block_id=block.block_id or None,
                    role_id=role_id,
                )
            ]
        applies_when = entry.get("applies_when")
        diagnostics: list[SkillDiagnostic] = []
        if applies_when is not None and not isinstance(applies_when, dict):
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="applies_when_not_mapping",
                    message=(
                        f"Role field '{section_id}' entry '{raw_id}' has an "
                        "'applies_when' override that is not a mapping."
                    ),
                    path=block.path,
                    block_id=block.block_id or None,
                    role_id=role_id,
                )
            )
        elif isinstance(applies_when, dict):
            from .fragments import validate_applies_when_keys

            diagnostics.extend(
                validate_applies_when_keys(
                    applies_when,
                    path=block.path,
                    block_id=block.block_id or None,
                    site=f"Role field '{section_id}' entry '{raw_id}'",
                    role_id=role_id,
                )
            )
        unknown_keys = set(entry) - {"id", "applies_when"}
        if unknown_keys:
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="invalid_section_entry",
                    message=(
                        f"Role field '{section_id}' entry '{raw_id}' has unknown "
                        f"keys: {sorted(unknown_keys)}."
                    ),
                    path=block.path,
                    block_id=block.block_id or None,
                    role_id=role_id,
                )
            )
        return raw_id.strip(), diagnostics
    return str(entry), []


def _validate_role_state_subscriptions(
    block: SourceBlock,
    role_id: str | None,
    known_ids: set[str],
) -> list[SkillDiagnostic]:
    values = block.metadata.get("startup_state_subscription")
    if values is None:
        return []
    if not isinstance(values, list):
        return [
            SkillDiagnostic(
                severity="error",
                code="invalid_field_shape",
                message=(
                    "Role field 'startup_state_subscription' must be a list of "
                    "state_subscription.<name> ids."
                ),
                path=block.path,
                block_id=block.block_id or None,
                role_id=role_id,
            )
        ]
    diagnostics: list[SkillDiagnostic] = []
    for value in values:
        subscription_id = str(value)
        if not subscription_id.startswith("state_subscription."):
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="fragment_ref_kind_mismatch",
                    message=(
                        f"Role field 'startup_state_subscription' references "
                        f"'{subscription_id}', which does not have the expected "
                        "'state_subscription.' prefix."
                    ),
                    path=block.path,
                    block_id=block.block_id or None,
                    role_id=role_id,
                )
            )
            continue
        if known_ids and subscription_id not in known_ids:
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="unresolved_state_subscription",
                    message=(
                        f"Role 'startup_state_subscription' references unknown "
                        f"subscription '{subscription_id}' (not declared in the "
                        "operational-state subscription catalog)."
                    ),
                    path=block.path,
                    block_id=block.block_id or None,
                    role_id=role_id,
                )
            )
    return diagnostics


def _validate_role_status_instructions(
    block: SourceBlock,
    fragment_registry: Any | None,
    role_id: str | None,
) -> list[SkillDiagnostic]:
    """The role's serve-delivered instruction declarations.

    ``status_instructions`` entries follow the section-entry grammar (bare id
    or ``{id, applies_when}``), but the field is not a section: the fragments
    never render into the bundle — the declaration only shapes the role-set's
    *receivable* set, recorded on the composition manifest and resolved per
    ``workflow.get_status`` serve. A declaration-site ``applies_when`` is a
    compose-time predicate (it shapes the receivable set while composing), so
    it validates against the compose-time key registry — unlike the
    fragment's own predicate, which is serve-time.
    """
    values = block.metadata.get("status_instructions")
    if values is None:
        return []
    if not isinstance(values, list):
        return [
            SkillDiagnostic(
                severity="error",
                code="invalid_field_shape",
                message=(
                    "Role field 'status_instructions' must be a list of "
                    "status_instruction.<name> ids (bare or "
                    "{id, applies_when} entries)."
                ),
                path=block.path,
                block_id=block.block_id or None,
                role_id=role_id,
            )
        ]
    from .fragments import validate_applies_when_keys

    ids, overrides = _parse_section_entries(values)
    diagnostics: list[SkillDiagnostic] = []
    for instruction_id in ids:
        if not instruction_id.startswith("status_instruction."):
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="fragment_ref_kind_mismatch",
                    message=(
                        f"Role field 'status_instructions' references "
                        f"'{instruction_id}', which does not have the expected "
                        "'status_instruction.' prefix."
                    ),
                    path=block.path,
                    block_id=block.block_id or None,
                    role_id=role_id,
                )
            )
            continue
        if fragment_registry is not None and not fragment_registry.has(instruction_id):
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="unresolved_fragment_id",
                    message=(
                        f"Role 'status_instructions' references unknown fragment "
                        f"'{instruction_id}'."
                    ),
                    path=block.path,
                    block_id=block.block_id or None,
                    role_id=role_id,
                )
            )
    for instruction_id, predicate in overrides.items():
        diagnostics.extend(
            validate_applies_when_keys(
                predicate,
                path=block.path,
                block_id=block.block_id or None,
                site=(
                    f"Role 'status_instructions' entry '{instruction_id}'"
                ),
                role_id=role_id,
                delivery="compose",
            )
        )
    return diagnostics


def _validate_role_capability_refs(
    block: SourceBlock,
    known_capability_ids: set[str],
    role_id: str | None,
    composed_child_ids: set[str] = frozenset(),  # type: ignore[assignment]
) -> list[SkillDiagnostic]:
    diagnostics: list[SkillDiagnostic] = []
    capability_skills = block.metadata.get("capability_skills")
    if capability_skills is None:
        return diagnostics
    if not isinstance(capability_skills, list):
        diagnostics.append(
            SkillDiagnostic(
                severity="error",
                code="invalid_field_shape",
                message="Role field 'capability_skills' must be a list of capability ids.",
                path=block.path,
                block_id=block.block_id or None,
                role_id=role_id,
            )
        )
        return diagnostics
    for value in capability_skills:
        raw = str(value).strip()
        # Strip the optional preload sigil so the lookup runs against the
        # bare capability id.
        capability_id = raw[1:] if raw.startswith("^") else raw
        if capability_id not in known_capability_ids:
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="unresolved_capability_ref",
                    message=(
                        f"Role attaches unknown capability '{capability_id}' "
                        "(no capability skill block defines it)."
                    ),
                    path=block.path,
                    block_id=block.block_id or None,
                    role_id=role_id,
                )
            )
        elif capability_id in composed_child_ids:
            # Child-through-parent is intent, not a hard gate — so this
            # is a warning, not an error. A direct attachment inlines the child's
            # full body into the role bundle, duplicating the content already
            # composed into the parent's standalone file.
            diagnostics.append(
                SkillDiagnostic(
                    severity="warning",
                    code="capability_child_attached_directly",
                    message=(
                        f"Role attaches composed child capability '{capability_id}' "
                        "directly. A child reaches a role through its parent "
                        "(attach the parent, enable the child); direct attachment "
                        "duplicates the parent-composed content."
                    ),
                    path=block.path,
                    block_id=block.block_id or None,
                    role_id=role_id,
                )
            )
    return diagnostics


def _validate_role_primary_tools(
    block: SourceBlock,
    role_id: str | None,
) -> list[SkillDiagnostic]:
    """Require ``primary_tools`` to be declared.

    The field is required to be present (so authors think about it
    explicitly). An empty list is valid and unremarkable — the file-authoring
    roles (Calculator, Coder, Writer, Editor, Digester, Cartographer) get their
    tools from attached capability skills and shared tool groups, not from
    ``primary_tools`` — so an empty list draws no diagnostic.
    """
    if "primary_tools" not in block.metadata or block.metadata["primary_tools"] is None:
        return [
            SkillDiagnostic(
                severity="error",
                code="missing_role_metadata",
                message="Role block is missing required field 'primary_tools'.",
                path=block.path,
                block_id=block.block_id or None,
                role_id=role_id,
            )
        ]
    return []


def _validate_role_tool_refs(
    block: SourceBlock,
    known_tool_ids: set[str] | None,
    role_id: str | None,
) -> list[SkillDiagnostic]:
    if known_tool_ids is None:
        return []
    diagnostics: list[SkillDiagnostic] = []
    primary_tools = block.metadata.get("primary_tools") or []
    if not isinstance(primary_tools, list):
        return []
    for value in primary_tools:
        tool_id = str(value)
        if tool_id not in known_tool_ids:
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="unknown_primary_tool",
                    message=f"Role 'primary_tools' references unknown tool '{tool_id}'.",
                    path=block.path,
                    block_id=block.block_id or None,
                    role_id=role_id,
                )
            )
    return diagnostics


def _validate_role_subscription_size(
    block: SourceBlock,
    role_id: str | None,
) -> list[SkillDiagnostic]:
    subscription = block.metadata.get("startup_state_subscription") or []
    if not isinstance(subscription, list):
        return []
    if len(subscription) > OVERLARGE_STARTUP_SUBSCRIPTION_LIMIT:
        return [
            SkillDiagnostic(
                severity="warning",
                code="startup_subscription_overlarge",
                message=(
                    "Role startup_state_subscription requests more than "
                    f"{OVERLARGE_STARTUP_SUBSCRIPTION_LIMIT} fragments."
                ),
                path=block.path,
                block_id=block.block_id or None,
                role_id=role_id,
            )
        ]
    return []


def _validate_role_word_budget(
    block: SourceBlock,
    role_id: str | None,
) -> list[SkillDiagnostic]:
    try:
        budget = int(block.metadata.get("max_words", DEFAULT_ROLE_MAX_WORDS))
    except (TypeError, ValueError):
        budget = DEFAULT_ROLE_MAX_WORDS
    if block.word_count() <= budget:
        return []
    return [
        SkillDiagnostic(
            severity="warning",
            code="max_words_exceeded",
            message=f"Role block body has {block.word_count()} words, exceeding budget {budget}.",
            path=block.path,
            block_id=block.block_id or None,
            role_id=role_id,
        )
    ]


def _validate_capabilities(
    blocks: tuple[SourceBlock, ...],
    fragment_registry: Any | None,
    *,
    section_registry: SectionRegistry,
    known_main_role_ids: set[str] | None = None,
) -> list[SkillDiagnostic]:
    required_fields = ("capability_id", "display_name")
    diagnostics: list[SkillDiagnostic] = []
    seen_caps: dict[str, SourceBlock] = {}
    for block in blocks:
        for name in required_fields:
            if name not in block.metadata or not block.metadata[name]:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="missing_capability_metadata",
                        message=f"Capability block is missing required field '{name}'.",
                        path=block.path,
                        block_id=block.block_id or None,
                    )
                )
        capability_id = block.metadata.get("capability_id")
        if isinstance(capability_id, str) and capability_id:
            if capability_id in seen_caps:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="duplicate_capability_id",
                        message=f"Duplicate capability id '{capability_id}'.",
                        path=block.path,
                        block_id=block.block_id or None,
                    )
                )
            else:
                seen_caps[capability_id] = block
            # A main role's persona skill wins the `openphysics-<id>` stem in
            # every adapter, so a capability rendering to its own skill file
            # under that id would be dropped without a word. The id is refused
            # whether or not `render_as_separate_skill_file` is set today,
            # because setting it later is an ordinary edit. Reported here
            # rather than on the role, as the guide-side pair is: the two main
            # roles are fixed, and the capability id is the one being edited.
            if known_main_role_ids is not None and capability_id in known_main_role_ids:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="main_role_id_collision",
                        message=(
                            f"Capability id '{capability_id}' collides with main role "
                            f"'{capability_id}'; the role's persona skill claims the "
                            "standalone skill file that id names."
                        ),
                        path=block.path,
                        block_id=block.block_id or None,
                    )
                )

        if bool(block.metadata.get("render_as_separate_skill_file", False)):
            summary = block.metadata.get("skill_summary")
            pointer = block.metadata.get("pointer")
            if not isinstance(summary, str) or not summary.strip():
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="missing_skill_summary",
                        message=(
                            "Capability has 'render_as_separate_skill_file: true' but no "
                            "'skill_summary' frontmatter field."
                        ),
                        path=block.path,
                        block_id=block.block_id or None,
                    )
                )
            if not isinstance(pointer, str) or not pointer.strip():
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="missing_pointer",
                        message=(
                            "Capability has 'render_as_separate_skill_file: true' but no "
                            "'pointer' frontmatter field."
                        ),
                        path=block.path,
                        block_id=block.block_id or None,
                    )
                )

        overrides = block.metadata.get("pointer_overrides")
        if overrides is not None:
            diagnostics.extend(
                _validate_pointer_overrides(overrides, block)
            )

        if _POINTER_HEADING_RE.search(block.body):
            diagnostics.append(
                SkillDiagnostic(
                    severity="warning",
                    code="pointer_section_in_body",
                    message=(
                        "Capability body contains a '## Pointer' heading. Move the "
                        "pointer prose into the 'pointer:' frontmatter field instead."
                    ),
                    path=block.path,
                    block_id=block.block_id or None,
                )
            )

        diagnostics.extend(
            _validate_capability_contributes(
                block, fragment_registry, section_registry=section_registry
            )
        )
        diagnostics.extend(_validate_capability_substitutions(block))
        diagnostics.extend(_validate_capability_word_budget(block))

    diagnostics.extend(_validate_composes_capabilities(seen_caps))
    return diagnostics


def _validate_pointer_overrides(
    value: Any, block: SourceBlock
) -> list[SkillDiagnostic]:
    """Loader rules for ``pointer_overrides`` (the ``missing_pointer`` regime).

    Each entry must carry a non-empty ``pointer`` string and a non-empty
    ``applies_when`` mapping. Predicate keys validate against the compose-time
    registry: a serve-only key is an error (the override could never fire), an
    unknown key warns (the evaluator skips it, so the base pointer stands).
    """
    from .composer.state_namespaces import delivery_time_error, validate_predicate_key

    def _diag(severity: str, code: str, message: str) -> SkillDiagnostic:
        return SkillDiagnostic(
            severity=severity,
            code=code,
            message=message,
            path=block.path,
            block_id=block.block_id or None,
        )

    diagnostics: list[SkillDiagnostic] = []
    if not isinstance(value, (list, tuple)):
        return [
            _diag(
                "error",
                "invalid_pointer_overrides",
                "'pointer_overrides' must be a list of "
                "{pointer, applies_when} entries.",
            )
        ]
    for index, entry in enumerate(value):
        where = f"pointer_overrides[{index}]"
        if not isinstance(entry, Mapping):
            diagnostics.append(
                _diag(
                    "error",
                    "invalid_pointer_overrides",
                    f"{where} must be a mapping with 'pointer' and 'applies_when'.",
                )
            )
            continue
        pointer = entry.get("pointer")
        if not isinstance(pointer, str) or not pointer.strip():
            diagnostics.append(
                _diag(
                    "error",
                    "invalid_pointer_overrides",
                    f"{where} needs a non-empty 'pointer' string.",
                )
            )
        applies_when = entry.get("applies_when")
        if not isinstance(applies_when, Mapping) or not applies_when:
            diagnostics.append(
                _diag(
                    "error",
                    "invalid_pointer_overrides",
                    f"{where} needs a non-empty 'applies_when' mapping — an "
                    "unconditional pointer is the 'pointer' field.",
                )
            )
            continue
        for key in applies_when:
            key_text = str(key)
            if not validate_predicate_key(key_text):
                diagnostics.append(
                    _diag(
                        "warning",
                        "applies_when_unknown_key",
                        f"{where} gates on unknown predicate key '{key_text}'; "
                        "the override will never apply.",
                    )
                )
                continue
            error = delivery_time_error(key_text, "compose")
            if error:
                diagnostics.append(
                    _diag("error", "applies_when_wrong_delivery_time", f"{where}: {error}")
                )
    return diagnostics


def _validate_composes_capabilities(
    seen_caps: dict[str, SourceBlock],
) -> list[SkillDiagnostic]:
    """Cross-block validation of the ``composes_capabilities`` parent→child links.

    Ad-hoc daemon-side loader rules (the ``missing_pointer`` regime — hard errors on
    validated maintainer source, no ``schemas/diagnostic-classes.json`` entry, no
    ``skill_diagnostics/`` fixture; direct loader unit tests). Rules:

    - **child ids resolve** — every id in a parent's ``composes_capabilities`` names a
      known capability (``composes_capabilities_unresolved``);
    - **no self-composition** — a capability may not list itself
      (``composes_capabilities_self``);
    - **one level only** — a child may not itself declare ``composes_capabilities``
      (``composes_capabilities_nested``, a hard error): the availability join and the
      runtime children map are built depth-1, and the error severity is what makes
      the "no cycles" guarantee real — a warning would let an A→B→A cycle load and
      then clobber parent availability records at runtime;
    - **child is inlined, not standalone** — a composed child must not set
      ``render_as_separate_skill_file`` (``capability_child_renders_standalone``): the
      flag means "own standalone file", but a child is injected into its parent's file —
      a structural authoring contradiction;
    - **one parent per child** — a child composed by two parents
      (``composes_capabilities_duplicate``) is a hard error: availability is probed
      under a single parent environment and ``state.<child>_active`` is one bool, so
      multi-parent composition has no defined semantics (per-edge support is a
      deferred design).
    """
    diagnostics: list[SkillDiagnostic] = []
    # First declaring parent per child id — for the one-parent-per-child rule.
    child_parents: dict[str, str] = {}
    for parent_id, parent_block in seen_caps.items():
        child_ids = _string_tuple(parent_block.metadata.get("composes_capabilities"))
        for child_id in child_ids:
            first_parent = child_parents.setdefault(child_id, parent_id)
            if first_parent != parent_id:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="composes_capabilities_duplicate",
                        message=(
                            f"Capability '{child_id}' is composed by both "
                            f"'{first_parent}' and '{parent_id}'. A child has one "
                            "parent: its availability is probed under a single "
                            "parent environment and its state key is one bool, so "
                            "multi-parent composition has no defined semantics."
                        ),
                        path=parent_block.path,
                        block_id=parent_block.block_id or None,
                    )
                )
                continue
            if child_id == parent_id:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="composes_capabilities_self",
                        message=(
                            f"Capability '{parent_id}' lists itself in "
                            "'composes_capabilities'."
                        ),
                        path=parent_block.path,
                        block_id=parent_block.block_id or None,
                    )
                )
                continue
            child_block = seen_caps.get(child_id)
            if child_block is None:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="composes_capabilities_unresolved",
                        message=(
                            f"Capability '{parent_id}' composes unknown capability "
                            f"'{child_id}'."
                        ),
                        path=parent_block.path,
                        block_id=parent_block.block_id or None,
                    )
                )
                continue
            if bool(child_block.metadata.get("render_as_separate_skill_file", False)):
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="capability_child_renders_standalone",
                        message=(
                            f"Capability '{child_id}' is composed by '{parent_id}' but "
                            "sets 'render_as_separate_skill_file: true'. A composed child "
                            "is inlined into its parent's file; it must not render standalone."
                        ),
                        path=child_block.path,
                        block_id=child_block.block_id or None,
                    )
                )
            if _string_tuple(child_block.metadata.get("composes_capabilities")):
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="composes_capabilities_nested",
                        message=(
                            f"Capability '{child_id}' is composed by '{parent_id}' and "
                            "itself declares 'composes_capabilities'. Composition is one "
                            "level only — grandchildren are never injected, and a nested "
                            "declaration can close a cycle."
                        ),
                        path=child_block.path,
                        block_id=child_block.block_id or None,
                    )
                )
    return diagnostics


def _validate_capability_substitutions(block: SourceBlock) -> list[SkillDiagnostic]:
    raw = block.metadata.get("provides_substitutions")
    if raw is None:
        return []
    diagnostics: list[SkillDiagnostic] = []
    if not isinstance(raw, list):
        return [
            SkillDiagnostic(
                severity="error",
                code="invalid_field_shape",
                message="Capability field 'provides_substitutions' must be a list.",
                path=block.path,
                block_id=block.block_id or None,
            )
        ]
    seen_tokens: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="invalid_substitution_source",
                    message=(
                        f"Capability 'provides_substitutions[{index}]' must be a "
                        "mapping with 'token' and 'source_callable'."
                    ),
                    path=block.path,
                    block_id=block.block_id or None,
                )
            )
            continue
        token = item.get("token")
        source_callable = item.get("source_callable")
        formatter = item.get("formatter")
        if not isinstance(token, str) or not _SUBSTITUTION_TOKEN_RE.match(token):
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="invalid_substitution_source",
                    message=(
                        f"Capability 'provides_substitutions[{index}].token' must "
                        "match ^[a-zA-Z_][a-zA-Z0-9_:]*$."
                    ),
                    path=block.path,
                    block_id=block.block_id or None,
                )
            )
            continue
        if token in seen_tokens:
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="duplicate_substitution_token",
                    message=(
                        f"Capability declares duplicate substitution token "
                        f"'{token}' within its own 'provides_substitutions'."
                    ),
                    path=block.path,
                    block_id=block.block_id or None,
                )
            )
            continue
        seen_tokens.add(token)
        if not isinstance(source_callable, str) or not _DOTTED_PATH_RE.match(source_callable):
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="invalid_substitution_source",
                    message=(
                        f"Capability 'provides_substitutions[{index}].source_callable' "
                        "must be a dotted import path like 'pkg.module.func'."
                    ),
                    path=block.path,
                    block_id=block.block_id or None,
                )
            )
            continue
        diagnostics.extend(
            _check_dotted_callable(
                source_callable,
                block=block,
                token=token,
                role="source_callable",
            )
        )
        if formatter is not None:
            if not isinstance(formatter, str) or not _DOTTED_PATH_RE.match(formatter):
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="invalid_substitution_source",
                        message=(
                            f"Capability 'provides_substitutions[{index}].formatter' "
                            "must be a dotted import path like 'pkg.module.func'."
                        ),
                        path=block.path,
                        block_id=block.block_id or None,
                    )
                )
            else:
                diagnostics.extend(
                    _check_dotted_callable(
                        formatter,
                        block=block,
                        token=token,
                        role="formatter",
                    )
                )
    return diagnostics


def _check_dotted_callable(
    dotted: str,
    *,
    block: SourceBlock,
    token: str,
    role: str,
) -> list[SkillDiagnostic]:
    """Resolve ``dotted`` and confirm it points at a callable."""
    import importlib

    module_path, _, attr_name = dotted.rpartition(".")
    if not module_path or not attr_name:
        return [
            SkillDiagnostic(
                severity="error",
                code="unresolved_substitution_callable",
                message=(
                    f"Capability substitution token '{token}' has malformed "
                    f"{role} '{dotted}'."
                ),
                path=block.path,
                block_id=block.block_id or None,
            )
        ]
    try:
        module = importlib.import_module(module_path)
    except ImportError as exc:
        return [
            SkillDiagnostic(
                severity="error",
                code="unresolved_substitution_callable",
                message=(
                    f"Capability substitution token '{token}' {role} "
                    f"'{dotted}' could not import module '{module_path}': {exc}"
                ),
                path=block.path,
                block_id=block.block_id or None,
            )
        ]
    target = module
    for part in attr_name.split("."):
        try:
            target = getattr(target, part)
        except AttributeError:
            return [
                SkillDiagnostic(
                    severity="error",
                    code="unresolved_substitution_callable",
                    message=(
                        f"Capability substitution token '{token}' {role} "
                        f"'{dotted}' resolves but attribute '{part}' is missing."
                    ),
                    path=block.path,
                    block_id=block.block_id or None,
                )
            ]
    if not callable(target):
        return [
            SkillDiagnostic(
                severity="error",
                code="unresolved_substitution_callable",
                message=(
                    f"Capability substitution token '{token}' {role} "
                    f"'{dotted}' resolved but is not callable."
                ),
                path=block.path,
                block_id=block.block_id or None,
            )
        ]
    return []


def _validate_capability_contributes(
    block: SourceBlock,
    fragment_registry: Any | None,
    *,
    section_registry: SectionRegistry,
) -> list[SkillDiagnostic]:
    """Validate capability section-contribution fields against ``section_registry``.

    Contribution fields are named by the bare section id (same vocabulary as
    role section fields). A capability may only contribute to a section whose
    ``accepts_kinds`` includes the contributed fragment's kind prefix; unknown
    sections produce no diagnostic here because they're caught by JSON Schema
    (via ``regenerate_schemas``).
    """
    diagnostics: list[SkillDiagnostic] = []
    for section in section_registry.sections:
        if section.render == "tools":
            continue
        field_name = section.id
        values = block.metadata.get(field_name)
        if values is None:
            continue
        if not isinstance(values, list):
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="invalid_field_shape",
                    message=f"Capability field '{field_name}' must be a list of fragment ids.",
                    path=block.path,
                    block_id=block.block_id or None,
                )
            )
            continue
        accepts = section.accepts_kinds
        accept_label = (
            f"'{accepts[0]}.'" if len(accepts) == 1
            else "one of " + ", ".join(f"'{k}.'" for k in accepts)
        )
        for value in values:
            fragment_id = str(value)
            kind_prefix = fragment_id.split(".", 1)[0] if "." in fragment_id else ""
            if kind_prefix not in accepts:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="fragment_ref_kind_mismatch",
                        message=(
                            f"Capability field '{field_name}' references '{fragment_id}', "
                            f"which does not have the expected prefix {accept_label}."
                        ),
                        path=block.path,
                        block_id=block.block_id or None,
                    )
                )
                continue
            if fragment_registry is not None and not fragment_registry.has(fragment_id):
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="unresolved_fragment_id",
                        message=(
                            f"Capability field '{field_name}' references unknown fragment "
                            f"'{fragment_id}'."
                        ),
                        path=block.path,
                        block_id=block.block_id or None,
                    )
                )
    return diagnostics


def _validate_capability_word_budget(block: SourceBlock) -> list[SkillDiagnostic]:
    try:
        budget = int(block.metadata.get("max_words", DEFAULT_CAPABILITY_MAX_WORDS))
    except (TypeError, ValueError):
        budget = DEFAULT_CAPABILITY_MAX_WORDS
    if block.word_count() <= budget:
        return []
    return [
        SkillDiagnostic(
            severity="warning",
            code="max_words_exceeded",
            message=(
                f"Capability block body has {block.word_count()} words, exceeding "
                f"budget {budget}."
            ),
            path=block.path,
            block_id=block.block_id or None,
        )
    ]


def _validate_canon(blocks: tuple[SourceBlock, ...]) -> list[SkillDiagnostic]:
    # At most one canon block defines the root-file template. Zero is allowed
    # (fixture libraries omit it; adapters then render a thin/empty root file);
    # more than one is ambiguous. The builtin library ships exactly one — asserted
    # by a dedicated test, not here, so this validator stays fixture-tolerant.
    diagnostics: list[SkillDiagnostic] = []
    if len(blocks) > 1:
        diagnostics.append(
            SkillDiagnostic(
                severity="error",
                code="canon_block_count",
                message=(
                    "Expected at most one canon block (the root-file template); "
                    f"found {len(blocks)}."
                ),
                path=blocks[0].path,
                block_id=blocks[0].block_id,
            )
        )
    for block in blocks:
        try:
            budget = int(block.metadata.get("max_words", DEFAULT_CANON_MAX_WORDS))
        except (TypeError, ValueError):
            budget = DEFAULT_CANON_MAX_WORDS
        if block.word_count() > budget:
            diagnostics.append(
                SkillDiagnostic(
                    severity="warning",
                    code="max_words_exceeded",
                    message=(
                        f"Canon block body has {block.word_count()} words, exceeding "
                        f"budget {budget}."
                    ),
                    path=block.path,
                    block_id=block.block_id or None,
                )
            )
    return diagnostics


def _validate_guides(
    blocks: tuple[SourceBlock, ...],
    *,
    known_capability_ids: set[str],
    known_role_ids: set[str] | None = None,
    known_main_role_ids: set[str] | None = None,
) -> list[SkillDiagnostic]:
    required_fields = ("guide_id", "display_name", "skill_summary", "readers")
    diagnostics: list[SkillDiagnostic] = []
    seen_guides: dict[str, SourceBlock] = {}
    for block in blocks:
        for name in required_fields:
            if name not in block.metadata or not block.metadata[name]:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="missing_guide_metadata",
                        message=f"Guide block is missing required field '{name}'.",
                        path=block.path,
                        block_id=block.block_id or None,
                    )
                )
        if known_role_ids is not None:
            for reader in _string_tuple(block.metadata.get("readers")):
                if reader not in known_role_ids:
                    diagnostics.append(
                        SkillDiagnostic(
                            severity="error",
                            code="unknown_guide_reader",
                            message=(
                                f"Guide 'readers' names '{reader}', which is not a "
                                "role id in this library."
                            ),
                            path=block.path,
                            block_id=block.block_id or None,
                        )
                    )
        guide_id = block.metadata.get("guide_id")
        if isinstance(guide_id, str) and guide_id:
            if guide_id in seen_guides:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="duplicate_guide_id",
                        message=f"Duplicate guide id '{guide_id}'.",
                        path=block.path,
                        block_id=block.block_id or None,
                    )
                )
            else:
                seen_guides[guide_id] = block
            # Guides, separate-file capabilities and the main personas share
            # the `openphysics-<id>` standalone skill-file namespace, so their
            # ids must not collide.
            if guide_id in known_capability_ids:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="guide_capability_id_collision",
                        message=(
                            f"Guide id '{guide_id}' collides with a capability of the "
                            "same id; they would render to the same standalone skill file."
                        ),
                        path=block.path,
                        block_id=block.block_id or None,
                    )
                )
            # A main role's persona skill wins its stem in every adapter, so a
            # guide that claims it is dropped without a word at render time.
            if known_main_role_ids is not None and guide_id in known_main_role_ids:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="main_role_id_collision",
                        message=(
                            f"Guide id '{guide_id}' collides with main role "
                            f"'{guide_id}'; the role's persona skill claims that "
                            "standalone skill file, so the guide would never render."
                        ),
                        path=block.path,
                        block_id=block.block_id or None,
                    )
                )

        diagnostics.extend(_validate_capability_substitutions(block))

        try:
            budget = int(block.metadata.get("max_words", DEFAULT_GUIDE_MAX_WORDS))
        except (TypeError, ValueError):
            budget = DEFAULT_GUIDE_MAX_WORDS
        if block.word_count() > budget:
            diagnostics.append(
                SkillDiagnostic(
                    severity="warning",
                    code="max_words_exceeded",
                    message=(
                        f"Guide block body has {block.word_count()} words, exceeding "
                        f"budget {budget}."
                    ),
                    path=block.path,
                    block_id=block.block_id or None,
                )
            )
    return diagnostics


# ----------------------------------------------------------------------- utils


def _substitution_sources(value: Any) -> tuple[SubstitutionSource, ...]:
    """Parse a ``provides_substitutions`` frontmatter list.

    Items that don't have the required keys are silently skipped here;
    validation surfaces them as diagnostics in :func:`_validate_capabilities`.
    """
    if value is None:
        return ()
    if not isinstance(value, list):
        return ()
    out: list[SubstitutionSource] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        token = item.get("token")
        source_callable = item.get("source_callable")
        if not isinstance(token, str) or not isinstance(source_callable, str):
            continue
        formatter = item.get("formatter")
        if formatter is not None and not isinstance(formatter, str):
            formatter = None
        out.append(
            SubstitutionSource(
                token=token,
                source_callable=source_callable,
                formatter=formatter,
            )
        )
    return tuple(out)


def _optional_string(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return str(value)


def _int_with_default(value: Any, default: int) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _string_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, (list, tuple)):
        return tuple(str(item) for item in value)
    return (str(value),)


def _parse_capability_skills(value: Any) -> tuple[CapabilityAttachment, ...]:
    """Parse a role's ``capability_skills:`` list.

    Each list entry is a bare string. A leading ``^`` marks the
    attachment as preload (the skill file is injected into the agent's
    context at startup on harnesses that support it).
    """
    if value is None:
        return ()
    if isinstance(value, str):
        entries: tuple[Any, ...] = (value,)
    elif isinstance(value, (list, tuple)):
        entries = tuple(value)
    else:
        entries = (value,)
    out: list[CapabilityAttachment] = []
    for entry in entries:
        text = str(entry).strip()
        if text.startswith("^"):
            out.append(CapabilityAttachment(id=text[1:], preload=True))
        else:
            out.append(CapabilityAttachment(id=text, preload=False))
    return tuple(out)
