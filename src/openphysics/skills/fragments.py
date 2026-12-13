"""Fragment registry for skill composition v2.

A fragment is the atomic unit of skill composition: a markdown file with YAML
frontmatter, identified by a kind-prefixed `fragment_id` like
`startup_step.call_comm_get_brief`. Skill blocks (roles, capabilities) reference
fragments by id; the compositor resolves those references and emits fragment
bodies into the rendered bundle.

Layout:

    skill-source/fragments/<kind>/<name>.md

The directory under `fragments/` derives the kind. State subscriptions are
NOT fragments: they have no source file, never reach the composed bundle,
and live in their own catalog (`openphysics.skills.state_subscriptions`).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import yaml

from openphysics.skills.library import SkillDiagnostic

from ._source_cache import cached_by_source_signature


_KIND_DIRECTORY_RE = re.compile(r"^[a-z][a-z0-9_]*$")

# ``state_subscription.`` is the id prefix of the code-owned operational-state
# catalog (:mod:`openphysics.skills.state_subscriptions`). Subscriptions are not
# fragments — no source file, never rendered into a bundle — so a folder of that
# name would mint fragment ids that collide with catalog ids in every role field
# that resolves one of the two. The name stays reserved against the open kind set.
_RESERVED_KIND_DIRECTORIES: frozenset[str] = frozenset({"state_subscription"})


class FragmentKind(str):
    """A fragment kind: the name of a folder under ``skill-source/fragments/``.

    The set is **open**. Authors add a kind by creating the folder, so a
    directory name that matches the id shape becomes a kind, and
    ``regenerate-schemas`` picks it up from the disk walk.

    The seven kinds the shipped library uses are named constants because code
    reasons about them by name (``TOOL_GROUP`` carries the ``tool_ids``
    requirement); they carry no privilege beyond that. Instances are plain
    ``str``, so a kind compares and hashes as its folder name and
    ``kind.value`` remains available for call sites that spell it that way.
    """

    __slots__ = ()

    STARTUP_STEP: "FragmentKind"
    BEHAVIOR_RULE: "FragmentKind"
    DELIVERABLE_KIND: "FragmentKind"
    SUCCESS_CRITERION: "FragmentKind"
    HANDOFF_SLOT: "FragmentKind"
    FAILURE_MODE: "FragmentKind"
    TOOL_GROUP: "FragmentKind"
    STATUS_INSTRUCTION: "FragmentKind"

    @property
    def value(self) -> str:
        """The folder name. Mirrors the enum accessor call sites already use."""
        return str(self)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"FragmentKind({str(self)!r})"

    @classmethod
    def from_directory(cls, name: str) -> "FragmentKind | None":
        """The kind for a ``fragments/<name>/`` folder, or ``None`` when the
        name cannot be one: a shape that would make un-referenceable fragment
        ids (the kind is the required prefix of every ``fragment_id``), or a
        reserved id prefix."""
        if not _KIND_DIRECTORY_RE.fullmatch(name):
            return None
        if name in _RESERVED_KIND_DIRECTORIES:
            return None
        return cls(name)


FragmentKind.STARTUP_STEP = FragmentKind("startup_step")
FragmentKind.BEHAVIOR_RULE = FragmentKind("behavior_rule")
FragmentKind.DELIVERABLE_KIND = FragmentKind("deliverable_kind")
FragmentKind.SUCCESS_CRITERION = FragmentKind("success_criterion")
FragmentKind.HANDOFF_SLOT = FragmentKind("handoff_slot")
FragmentKind.FAILURE_MODE = FragmentKind("failure_mode")
FragmentKind.TOOL_GROUP = FragmentKind("tool_group")
FragmentKind.STATUS_INSTRUCTION = FragmentKind("status_instruction")


# Kinds delivered through the ``workflow.get_status`` serve path rather than
# rendered into a bundle by a ``sections.yaml`` entry. Exempt from the
# no-section-accepts-this-kind warning: serve delivery is their render path.
SERVE_DELIVERED_KINDS: frozenset[str] = frozenset(
    {FragmentKind.STATUS_INSTRUCTION.value}
)

# ``status_instruction`` render semantics. Both modes ship the full body
# whenever the serve carries a block they attach to; they differ in what a
# serve that carries none of those blocks does. ``on_entry`` leaves it
# collapsed and costs a one-line standing reminder; ``while_active`` forces it
# open so the body ships regardless (hard stops).
STATUS_INSTRUCTION_RENDER_MODES: tuple[str, ...] = ("on_entry", "while_active")


@dataclass(frozen=True, slots=True)
class Fragment:
    """One named, schema'd, reusable fragment."""

    fragment_id: str
    kind: FragmentKind
    display_name: str
    body: str
    path: str
    relative_path: str
    raw_hash: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def word_count(self) -> int:
        return len(re.findall(r"\b[\w'-]+\b", self.body))


@dataclass(frozen=True, slots=True)
class FragmentRegistry:
    """Indexed collection of all fragments known to the composer.

    :attr:`load_diagnostics` carries the diagnostics raised while walking the
    fragment tree — an unrecognized kind directory, a file with no front
    matter, unparseable YAML, a missing ``fragment_id`` / ``display_name``.
    They ride on the registry rather than only on the loader's return tuple
    so a consumer that receives an already-built registry still sees them.
    Errors must reach the gate that blocks composition.
    """

    fragments: tuple[Fragment, ...]
    load_diagnostics: tuple[SkillDiagnostic, ...] = ()

    def get(self, fragment_id: str) -> Fragment | None:
        for fragment in self.fragments:
            if fragment.fragment_id == fragment_id:
                return fragment
        return None

    def has(self, fragment_id: str) -> bool:
        return self.get(fragment_id) is not None

    def iter_kind(self, kind: FragmentKind) -> tuple[Fragment, ...]:
        return tuple(fragment for fragment in self.fragments if fragment.kind == kind)

    def all_ids(self) -> tuple[str, ...]:
        return tuple(fragment.fragment_id for fragment in self.fragments)

    def ids_for_kind(self, kind: FragmentKind) -> tuple[str, ...]:
        return tuple(fragment.fragment_id for fragment in self.iter_kind(kind))

    def kinds(self) -> tuple[FragmentKind, ...]:
        """Every kind observed on disk, sorted. The kind set is open (a folder
        under ``fragments/`` declares one), so this — not a fixed enum — is what
        schema regeneration enumerates."""
        return tuple(sorted({fragment.kind for fragment in self.fragments}))


def _load_builtin_fragment_registry_uncached() -> tuple[FragmentRegistry, list[SkillDiagnostic]]:
    from .roots import skill_source_root
    root = skill_source_root() / "fragments"
    fragments, diagnostics = _load_disk_fragments(root)
    fragments.sort(key=lambda fragment: (fragment.kind.value, fragment.fragment_id))
    registry = FragmentRegistry(
        fragments=tuple(fragments), load_diagnostics=tuple(diagnostics)
    )
    return registry, diagnostics


def load_builtin_fragment_registry() -> tuple[FragmentRegistry, list[SkillDiagnostic]]:
    """Load the bundled fragment registry from ``skill-source/fragments/``.

    Cached against the ``skill-source`` signature; the disk walk re-runs only
    when the tree changes. The diagnostics list is copied per call so callers
    cannot mutate the cached one.
    """
    registry, diagnostics = cached_by_source_signature(
        "fragment_registry", _load_builtin_fragment_registry_uncached
    )
    return registry, list(diagnostics)


def load_fragments(source_root: str | Path) -> tuple[FragmentRegistry, list[SkillDiagnostic]]:
    """Load fragments from a filesystem root pointing at `skill-source/fragments`."""
    root = Path(source_root)
    diagnostics: list[SkillDiagnostic] = []
    fragments: list[Fragment] = []
    if root.exists():
        disk_fragments, load_diagnostics = _load_disk_fragments(root)
        fragments.extend(disk_fragments)
        diagnostics.extend(load_diagnostics)
    else:
        diagnostics.append(
            SkillDiagnostic(
                severity="error",
                code="fragments_root_missing",
                message=f"Fragments root does not exist: {root}",
                path=str(root),
            )
        )
    fragments.sort(key=lambda fragment: (fragment.kind.value, fragment.fragment_id))
    registry = FragmentRegistry(
        fragments=tuple(fragments), load_diagnostics=tuple(diagnostics)
    )
    return registry, diagnostics


def validate_fragments(
    registry: FragmentRegistry,
    *,
    known_tool_ids: Iterable[str] | None = None,
    known_subscription_ids: Iterable[str] | None = None,
    section_registry: Any | None = None,
) -> list[SkillDiagnostic]:
    """Validate the fragment registry: duplicate ids, kind-specific rules, tool refs.

    Load-time diagnostics are not repeated here — they ride on
    :attr:`FragmentRegistry.load_diagnostics` and each surface folds them in
    once (the compositor via :meth:`SkillCompositor.compose`, the daemon's
    validate handler from the loader's return tuple).

    ``section_registry`` supplies the ``accepts_kinds`` sets used to flag a kind
    no section can render; it defaults to the builtin registry.
    ``known_subscription_ids`` (bare catalog ids) backs the
    ``status_instruction`` ``attaches_to`` check; it defaults to the live
    operational-state catalog.
    """
    if known_subscription_ids is None:
        from .state_subscriptions import get_operational_state_subscription_catalog

        known_subscription_ids = tuple(get_operational_state_subscription_catalog())
    diagnostics: list[SkillDiagnostic] = []
    seen_ids: dict[str, Fragment] = {}
    for fragment in registry.fragments:
        if fragment.fragment_id in seen_ids:
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="duplicate_fragment_id",
                    message=f"Duplicate fragment id '{fragment.fragment_id}'.",
                    path=fragment.path,
                )
            )
            continue
        seen_ids[fragment.fragment_id] = fragment

        diagnostics.extend(_validate_fragment_id_shape(fragment))
        diagnostics.extend(
            _validate_kind_specific(fragment, known_tool_ids, known_subscription_ids)
        )
    diagnostics.extend(_validate_kinds_are_renderable(registry, section_registry))
    return diagnostics


def _validate_kinds_are_renderable(
    registry: FragmentRegistry, section_registry: Any | None
) -> list[SkillDiagnostic]:
    """Flag a fragment kind on disk that no ``sections.yaml`` entry accepts.

    Such a fragment loads clean and validates clean yet can never render, because
    section placement is what puts a fragment into a bundle. Catches a typo'd
    kind folder (whose ``fragment_id``s are self-consistent with the typo) and a
    kind added before its section entry. Warning, not error: a kind may
    legitimately land before the entry that accepts it.
    """
    if section_registry is None:
        from .sections import get_builtin_section_registry

        section_registry = get_builtin_section_registry()
    accepted: set[str] = set()
    for section in section_registry.sections:
        accepted.update(section.accepts_kinds)
    if not accepted:
        return []

    diagnostics: list[SkillDiagnostic] = []
    for kind in sorted({fragment.kind.value for fragment in registry.fragments}):
        if kind in accepted or kind in SERVE_DELIVERED_KINDS:
            continue
        example = next(f for f in registry.fragments if f.kind.value == kind)
        diagnostics.append(
            SkillDiagnostic(
                severity="warning",
                code="unaccepted_fragment_kind",
                message=(
                    f"Fragment kind '{kind}' is accepted by no sections.yaml "
                    "entry, so no section can render it. Check the folder name "
                    "for a typo, or add the kind to a section's accepts_kinds."
                ),
                path=example.path,
            )
        )
    return diagnostics


# --- internals ---


def _load_disk_fragments(root: Any) -> tuple[list[Fragment], list[SkillDiagnostic]]:
    fragments: list[Fragment] = []
    diagnostics: list[SkillDiagnostic] = []
    if not root.exists():
        return fragments, diagnostics

    for kind_entry in sorted(root.iterdir(), key=lambda entry: entry.name):
        if not kind_entry.is_dir():
            continue
        kind = FragmentKind.from_directory(kind_entry.name)
        if kind is None:
            if kind_entry.name in _RESERVED_KIND_DIRECTORIES:
                reason = (
                    f"'{kind_entry.name}' is a reserved id prefix owned by a "
                    "code-side catalog, not a fragment kind."
                )
            else:
                reason = (
                    "Use lowercase letters, digits, and underscores; must start "
                    "with a letter. The kind is the required prefix of every "
                    "fragment id in the folder."
                )
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="unknown_fragment_kind_directory",
                    message=(
                        f"Fragment directory '{kind_entry.name}' cannot name a "
                        f"fragment kind. {reason}"
                    ),
                    path=str(kind_entry),
                )
            )
            continue

        for source in _iter_markdown_sources(kind_entry):
            fragment, parse_diagnostics = _parse_fragment(source, kind, root)
            diagnostics.extend(parse_diagnostics)
            if fragment is not None:
                fragments.append(fragment)

    return fragments, diagnostics


def _iter_markdown_sources(root: Any) -> list[Any]:
    if not root.exists():
        return []
    sources: list[Any] = []
    for child in root.iterdir():
        if child.is_dir():
            sources.extend(_iter_markdown_sources(child))
        elif child.is_file() and child.name.endswith(".md"):
            sources.append(child)
    return sorted(sources, key=lambda source: str(source))


def _parse_fragment(
    source: Any,
    kind: FragmentKind,
    root: Any,
) -> tuple[Fragment | None, list[SkillDiagnostic]]:
    raw = source.read_text(encoding="utf-8")
    path = str(source)
    relative_path = _relative_path(root, source)

    lines = raw.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return None, [
            SkillDiagnostic(
                severity="error",
                code="missing_front_matter",
                message="Fragment must start with YAML front matter delimited by '---'.",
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
                message="Fragment YAML front matter is missing a closing '---' delimiter.",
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
                message=f"Fragment YAML front matter could not be parsed: {exc}",
                path=path,
            )
        ]
    if not isinstance(loaded_metadata, dict):
        return None, [
            SkillDiagnostic(
                severity="error",
                code="metadata_not_mapping",
                message="Fragment YAML front matter must be a mapping.",
                path=path,
            )
        ]

    metadata = dict(loaded_metadata)
    fragment_id = str(metadata.get("fragment_id", "")).strip()
    if not fragment_id:
        return None, [
            SkillDiagnostic(
                severity="error",
                code="missing_fragment_id",
                message="Fragment is missing required field 'fragment_id'.",
                path=path,
            )
        ]
    display_name = str(metadata.get("display_name", "")).strip()
    if not display_name:
        return None, [
            SkillDiagnostic(
                severity="error",
                code="missing_display_name",
                message=f"Fragment '{fragment_id}' is missing required field 'display_name'.",
                path=path,
            )
        ]

    fragment = Fragment(
        fragment_id=fragment_id,
        kind=kind,
        display_name=display_name,
        body=body,
        path=path,
        relative_path=relative_path,
        raw_hash=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        metadata={key: value for key, value in metadata.items() if key not in {"fragment_id", "display_name"}},
    )
    return fragment, []


def _relative_path(root: Any, source: Any) -> str:
    try:
        return str(Path(source).relative_to(Path(root)))
    except (TypeError, ValueError):
        root_parts = tuple(getattr(root, "parts", ()))
        source_parts = tuple(getattr(source, "parts", ()))
        if root_parts and source_parts[: len(root_parts)] == root_parts:
            return "/".join(source_parts[len(root_parts) :])
        return str(source)


def _validate_fragment_id_shape(fragment: Fragment) -> list[SkillDiagnostic]:
    expected_prefix = f"{fragment.kind.value}."
    if not fragment.fragment_id.startswith(expected_prefix):
        return [
            SkillDiagnostic(
                severity="error",
                code="fragment_id_kind_mismatch",
                message=(
                    f"Fragment id '{fragment.fragment_id}' does not start with required "
                    f"prefix '{expected_prefix}' for kind '{fragment.kind.value}'."
                ),
                path=fragment.path,
            )
        ]
    bare = fragment.fragment_id[len(expected_prefix) :]
    if not re.fullmatch(r"[a-z][a-z0-9_]*", bare):
        return [
            SkillDiagnostic(
                severity="error",
                code="fragment_id_invalid",
                message=(
                    f"Fragment id '{fragment.fragment_id}' has an invalid bare name. "
                    "Use lowercase letters, digits, and underscores; must start with a letter."
                ),
                path=fragment.path,
            )
        ]
    return []


def _validate_kind_specific(
    fragment: Fragment,
    known_tool_ids: Iterable[str] | None,
    known_subscription_ids: Iterable[str] | None = None,
) -> list[SkillDiagnostic]:
    diagnostics: list[SkillDiagnostic] = []
    if fragment.kind == FragmentKind.STATUS_INSTRUCTION:
        diagnostics.extend(
            _validate_status_instruction(fragment, known_subscription_ids)
        )
    if fragment.kind == FragmentKind.TOOL_GROUP:
        tool_ids = fragment.metadata.get("tool_ids")
        if not isinstance(tool_ids, list) or not tool_ids:
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="tool_group_missing_tool_ids",
                    message=(
                        f"Tool-group fragment '{fragment.fragment_id}' must declare a "
                        "non-empty 'tool_ids' list."
                    ),
                    path=fragment.path,
                )
            )
        elif known_tool_ids is not None:
            known = set(known_tool_ids)
            for tool_id in tool_ids:
                if str(tool_id) not in known:
                    diagnostics.append(
                        SkillDiagnostic(
                            severity="error",
                            code="tool_group_unknown_tool",
                            message=(
                                f"Tool-group fragment '{fragment.fragment_id}' references "
                                f"unknown tool id '{tool_id}'."
                            ),
                            path=fragment.path,
                        )
                    )

    # ``applies_when`` is universal frontmatter, so a
    # newly-added kind is validated the same as the shipped kinds. The
    # delivery time picks the key registry: a ``status_instruction``'s own
    # predicate evaluates per serve; every other kind's evaluates at compose.
    applies_when = fragment.metadata.get("applies_when")
    if applies_when is not None:
        if not isinstance(applies_when, dict):
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="applies_when_not_mapping",
                    message=(
                        f"Fragment '{fragment.fragment_id}' has an "
                        "'applies_when' field that is not a mapping."
                    ),
                    path=fragment.path,
                )
            )
        else:
            diagnostics.extend(
                validate_applies_when_keys(
                    applies_when,
                    path=fragment.path,
                    block_id=fragment.fragment_id,
                    site=f"Fragment '{fragment.fragment_id}'",
                    delivery=(
                        "serve"
                        if fragment.kind == FragmentKind.STATUS_INSTRUCTION
                        else "compose"
                    ),
                )
            )
    return diagnostics


def _validate_status_instruction(
    fragment: Fragment,
    known_subscription_ids: Iterable[str] | None,
) -> list[SkillDiagnostic]:
    """Kind-specific rules for ``status_instruction`` fragments.

    Required beyond the universal fields: a non-empty ``applies_when`` (the
    kind exists to gate on live state — an ungated instruction is bundle
    content wearing the wrong kind), a ``render`` mode, and a non-empty
    ``attaches_to`` list naming the subscription block(s) whose signal line
    the instruction renders under; an imperative never ships without its datum.
    """
    diagnostics: list[SkillDiagnostic] = []

    applies_when = fragment.metadata.get("applies_when")
    if not isinstance(applies_when, dict) or not applies_when:
        diagnostics.append(
            SkillDiagnostic(
                severity="error",
                code="status_instruction_missing_predicate",
                message=(
                    f"Status-instruction fragment '{fragment.fragment_id}' must "
                    "declare a non-empty 'applies_when' — serve-time predicate "
                    "gating is the kind's delivery condition. Always-on "
                    "instruction belongs in a bundle-rendered kind."
                ),
                path=fragment.path,
            )
        )

    render = fragment.metadata.get("render")
    if render not in STATUS_INSTRUCTION_RENDER_MODES:
        diagnostics.append(
            SkillDiagnostic(
                severity="error",
                code="status_instruction_invalid_render",
                message=(
                    f"Status-instruction fragment '{fragment.fragment_id}' must "
                    f"declare 'render' as one of "
                    f"{list(STATUS_INSTRUCTION_RENDER_MODES)}; got {render!r}."
                ),
                path=fragment.path,
            )
        )

    attaches_to = fragment.metadata.get("attaches_to")
    if (
        not isinstance(attaches_to, list)
        or not attaches_to
        or not all(isinstance(item, str) and item for item in attaches_to)
    ):
        diagnostics.append(
            SkillDiagnostic(
                severity="error",
                code="status_instruction_missing_attachment",
                message=(
                    f"Status-instruction fragment '{fragment.fragment_id}' must "
                    "declare a non-empty 'attaches_to' list of subscription ids "
                    "— the instruction renders under its signal block, never "
                    "bare."
                ),
                path=fragment.path,
            )
        )
    elif known_subscription_ids is not None:
        known = set(known_subscription_ids)
        for sub_id in attaches_to:
            if str(sub_id) not in known:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="status_instruction_unknown_attachment",
                        message=(
                            f"Status-instruction fragment "
                            f"'{fragment.fragment_id}' attaches to unknown "
                            f"subscription id '{sub_id}'."
                        ),
                        path=fragment.path,
                    )
                )

    standing_label = fragment.metadata.get("standing_label")
    if standing_label is not None and (
        not isinstance(standing_label, str) or not standing_label.strip()
    ):
        diagnostics.append(
            SkillDiagnostic(
                severity="error",
                code="status_instruction_invalid_standing_label",
                message=(
                    f"Status-instruction fragment '{fragment.fragment_id}' has "
                    "a 'standing_label' that is not a non-empty string."
                ),
                path=fragment.path,
            )
        )
    return diagnostics


def validate_applies_when_keys(
    applies_when: dict[str, Any],
    *,
    path: str | None,
    block_id: str | None,
    site: str,
    role_id: str | None = None,
    delivery: str = "compose",
) -> list[SkillDiagnostic]:
    """Validate predicate keys against the registry for their delivery time.

    The same check the evaluator runs, hoisted onto the authoring validation
    path so a mistyped key is caught where the author looks for it. At
    evaluation an unknown key evaluates false and the fragment silently
    vanishes from every surface, which is why the typo has to surface before
    that. A key that exists but belongs to the *other* delivery time is the
    same silent-dead-gate failure with certainty instead of suspicion, so it
    is an **error** (``applies_when_wrong_delivery_time``), not a warning.
    """
    # Imported from the submodule, not the ``composer`` package: the package
    # __init__ pulls in the predicate evaluator, which imports this module.
    from .composer.state_namespaces import delivery_time_error, validate_predicate_key

    diagnostics: list[SkillDiagnostic] = []
    for key in applies_when:
        delivery_error = delivery_time_error(str(key), delivery)
        if delivery_error is not None:
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="applies_when_wrong_delivery_time",
                    message=f"{site} applies_when: {delivery_error}",
                    path=path,
                    block_id=block_id,
                    role_id=role_id,
                )
            )
            continue
        if validate_predicate_key(str(key)):
            continue
        diagnostics.append(
            SkillDiagnostic(
                severity="warning",
                code="applies_when_unknown_key",
                message=(
                    f"{site} applies_when references unknown state-namespace "
                    f"key '{key}'. The predicate evaluates false for unknown "
                    "keys, so the fragment is omitted wherever it applies."
                ),
                path=path,
                block_id=block_id,
                role_id=role_id,
            )
        )
    return diagnostics

