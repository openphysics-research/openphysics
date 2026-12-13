"""Provider-independent skill bundle composition (v2).

Consumes a v2 :class:`SourceLibrary` plus a :class:`FragmentRegistry` and emits
one :class:`InstructionBundle` per active role plus zero-or-more standalone
capability bundles for capabilities flagged ``render_as_separate_skill_file``.
"""

from __future__ import annotations

from pathlib import Path

import importlib
import inspect
import json
import re

import yaml
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Literal, Mapping

from openphysics.common import stable_hash, standalone_skill_stem
from openphysics.config_cascade import deep_diff
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.base import ProviderCapabilities
from openphysics.skills.composer import (
    ComposeState,
    evaluate,
    evaluate_with_diagnostics,
)
from openphysics.skills.fragments import (
    Fragment,
    FragmentRegistry,
    load_builtin_fragment_registry,
    validate_fragments,
)
from openphysics.skills.library import (
    CapabilityMetadata,
    GuideMetadata,
    RoleMetadata,
    SkillDiagnostic,
    SourceLibrary,
    validate_source_library,
)
from openphysics.skills.sections import (
    Section,
    SectionRegistry,
    get_builtin_section_registry,
)
from openphysics.skills.state_subscriptions import known_state_subscription_ids


Slot = Literal["main", "subagent"]
BundleKind = Literal["staff", "capability_standalone", "guide_standalone"]

# The role-checklist sections whose predicate-passed bodies are captured onto the
# composed bundle (and manifest) so a brief's seeded/enforced report checklist
# reads the bundle's own output. Must match the `sections.yaml` ids.
#
# These sections do not render into the bundle body: the agent receives them
# through the seeded brief checklist (`comm.get_brief` resolves brief ∪ this
# baseline, and `comm.write_report` enforces coverage), so rendering them here
# too would show the same criteria a second time. The capture below is taken
# from the same merged ids, overrides, and state the render would have used, so
# the delivered checklist is unchanged by the omission.
_REPORT_CHECKLIST_SECTIONS = ("success_criteria", "failure_modes")

# Diagnostic codes excluded from the manifest's stale-check hash. Staleness
# compares durable compose inputs; these are derived from the running MCP
# server's registration handshake, which varies per process, so hashing them
# would leave a stamped manifest unreproducible by any later check.
_VOLATILE_DIAGNOSTIC_CODES = frozenset({"mcp_tool_unavailable_until_restart"})

DEFAULT_ROLE_BUNDLE_WORD_WARNING = 1500
DEFAULT_CAPABILITY_BUNDLE_WORD_WARNING = 1200


def role_set_key(roles: Iterable[str]) -> str:
    """Canonical role-set string — the staff-member identity key.

    Joins the roles (which the caller has already display_order-sorted on
    `StaffMember.roles` / `bundle.roles`) with `--`. This is the agent-facing
    token briefs, reports, subscriptions, and `critic_role_set` key on, and the form
    matched against `bundle_subscriptions` `key`. It is the `bundle_id` minus the
    `staff.` prefix. The `--` separator is a double hyphen; role ids are kebab-case
    with no `--` substring and no leading/trailing `-`, so a composed key
    (`calculator-critic--coder-critic`) is unambiguously splittable back into its
    roles. The separator is hyphen-only, so the key stays valid as a Claude Code
    subagent name (which admits only lowercase letters and hyphens). Staffing
    resolves keys by exact match against the manifest. The review-round guard
    can read the roles from a report key absent from the local manifests.
    """
    return "--".join(roles)


# ------------------------------------------------------------------ public types


@dataclass(frozen=True, slots=True)
class StaffMember:
    """One agent slot: a set of roles plus model/effort for a single staff member.

    Identified internally by ``uid``; the user-visible name is auto-derived
    from the role set sorted by ``display_order``.
    """

    uid: str
    slot: Slot
    enabled: bool
    roles: tuple[str, ...]  # in display_order order
    model: str | None = None
    effort: str | None = None

    @property
    def name(self) -> str:
        """Filesystem-safe display name for adapter outputs.

        Prefixes ``openphysics-`` onto the role-set key, yielding e.g.
        ``openphysics-calculator-critic`` (single role) or
        ``openphysics-calculator--coder`` (composed). Hyphen-only, so it is a
        valid Claude Code subagent name (which admits only lowercase letters and
        hyphens) as well as filesystem-safe.
        """
        return "openphysics-" + role_set_key(self.roles)

    @property
    def primary_role(self) -> str | None:
        """The lowest-display_order role of this member; drives color and bundle naming."""
        return self.roles[0] if self.roles else None

    @property
    def role_set_key(self) -> str:
        """Canonical role-set string — the staff-member identity key (no prefix)."""
        return role_set_key(self.roles)

    @property
    def bundle_id(self) -> str:
        if not self.roles:
            return f"staff.{self.uid[:8]}"
        return "staff." + self.role_set_key

    def to_snapshot(self) -> dict[str, Any]:
        return {
            "uid": self.uid,
            "slot": self.slot,
            "enabled": self.enabled,
            "roles": list(self.roles),
            "model": self.model,
            "effort": self.effort,
        }


@dataclass(frozen=True, slots=True)
class StaffPlan:
    """Validated, frontmatter-annotated staff list."""

    members: tuple[StaffMember, ...]

    @property
    def main(self) -> StaffMember | None:
        """The first main member (staffing allows more than one — see ``mains``)."""
        for m in self.members:
            if m.slot == "main":
                return m
        return None

    @property
    def mains(self) -> tuple[StaffMember, ...]:
        """All main members. Two (Assistant + Orchestrator, one role each) is
        split-AO; one member wearing both roles is joint-AO."""
        return tuple(m for m in self.members if m.slot == "main")

    @property
    def active_members(self) -> tuple[StaffMember, ...]:
        """Enabled members; main is always enabled, subagents conditionally."""
        return tuple(m for m in self.members if m.enabled)

    @property
    def subagents(self) -> tuple[StaffMember, ...]:
        return tuple(m for m in self.members if m.slot == "subagent")

    def to_snapshot(self) -> list[dict[str, Any]]:
        return [m.to_snapshot() for m in self.members]


@dataclass(frozen=True, slots=True)
class VisibilityRequest:
    bundle_id: str
    full_text_roles: tuple[str, ...]
    summary_roles: tuple[str, ...] = ()
    tool_groups: tuple[str, ...] = ()
    visibility_status: str | None = None
    notes: tuple[str, ...] = ()
    member_slot: Slot | None = None


@dataclass(frozen=True, slots=True)
class InstructionBundle:
    bundle_id: str
    bundle_kind: BundleKind
    roles: tuple[str, ...]
    title: str
    body: str
    source_block_ids: tuple[str, ...]
    visibility_request: VisibilityRequest
    word_count: int
    content_hash: str
    role_id: str | None = None  # primary (lowest-display_order) role for staff bundles
    capability_id: str | None = None
    pointer_targets: tuple[str, ...] = ()
    # Subset of pointer_targets whose attachments carry the `^` preload sigil.
    # The Claude Code adapter emits these in the subagent file's `skills:`
    # frontmatter so the body is injected at startup; other harnesses ignore
    # this field (they rely on the in-body pointer + Read tool).
    preload_capability_ids: tuple[str, ...] = ()
    member_uid: str | None = None
    member_name: str | None = None
    member_slot: Slot | None = None
    member_model: str | None = None
    member_effort: str | None = None
    composed_tool_ids: tuple[str, ...] = ()
    # Union of every composing role's ``startup_state_subscription``, in role
    # display_order, with the full form alone where the union holds both forms
    # of one datum. The slot-level operational-state subscription set:
    # ``workflow.get_status`` resolves a caller's subscriptions from this
    # (persisted onto the manifest), so a joint-AO main slot receives the union
    # of its roles' subscriptions rather than one role's set.
    state_subscriptions: tuple[str, ...] = ()
    # The member's receivable ``status_instruction.*`` set (declaration-site
    # compose-time overrides already applied). Persisted onto the manifest;
    # ``workflow.get_status`` resolves and serve-time-gates against it.
    status_instructions: tuple[str, ...] = ()
    # Predicate-passed bodies of the report-checklist sections (`success_criteria`,
    # `failure_modes`) this bundle renders — the exact merged, capability-inclusive,
    # override-resolved set the agent sees. Captured here so a brief's seeded/enforced
    # report checklist reads the bundle's own output rather than a reimplementation.
    report_checklist: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # Standalone-capability bundles only:
    skill_summary: str | None = None
    provides_tools: tuple[str, ...] = ()
    # Standalone-guide bundles only: the guide id drives the `openphysics-<id>`
    # standalone skill-file stem; `readers` is the guide's declared role set
    # (adapters with role-scoped catalogs subtract the guide from non-reader
    # agent configs — curation's harness-consistency half).
    guide_id: str | None = None
    readers: tuple[str, ...] = ()
    # Main-slot staff bundles only: the ``(stem, description)`` pairs this
    # persona renders as, one standalone skill file per pair at the harness's
    # skill location. Split-AO gives one stem per main member; joint-AO gives
    # the merged bundle both role stems and the bare `openphysics` entry point.
    main_skill_stems: tuple[tuple[str, str], ...] = ()
    # Standalone bundles only: a main-slot persona renders under this bundle's
    # stem, so the persona is what that stem carries and this bundle is not
    # written. The bare ``openphysics`` stem is the live case — the authored
    # ask-the-user guide under split-AO, the merged persona under joint-AO.
    # Decided here because it is one fact about the composed set; an adapter
    # reads it rather than recomputing the stem membership for itself.
    superseded_by_main: bool = False


@dataclass(frozen=True, slots=True)
class RoleSummarySet:
    summaries: dict[str, str]
    delegation_summaries: dict[str, str]


@dataclass(frozen=True, slots=True)
class BundleManifest:
    manifest_version: int
    source_inputs_hash: str
    staffing_snapshot: list[dict[str, Any]]
    # Per-emitted-staff-bundle ``{roles, state_subscriptions}`` — the source the
    # role-driven ``workflow.get_status`` matches a caller's role set against.
    bundle_subscriptions: list[dict[str, Any]]
    capability_snapshot: dict[str, Any]
    provider_snapshot: dict[str, Any]
    source_blocks: tuple[dict[str, str], ...]
    bundle_hashes: dict[str, str]
    diagnostics: tuple[SkillDiagnostic, ...]
    stale_check_hash: str


@dataclass(frozen=True, slots=True)
class CompositionResult:
    staff_plan: StaffPlan | None
    bundles: tuple[InstructionBundle, ...]
    canon_body: str
    role_summaries: RoleSummarySet
    manifest: BundleManifest | None
    diagnostics: tuple[SkillDiagnostic, ...]

    @property
    def ok(self) -> bool:
        return not any(d.severity == "error" for d in self.diagnostics)


@dataclass(frozen=True, slots=True)
class _SubstitutionCacheValue:
    value: str | None = None
    error: str | None = None


_SubstitutionCache = dict[str, _SubstitutionCacheValue]
_SubstitutionDeclarations = Mapping[str, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class ComposeContext:
    """Project context threaded to context-aware substitution callables.

    A capability/guide ``provides_substitutions`` callable may declare an
    optional one-argument signature to receive this; zero-arg callables keep
    working unchanged. ``capabilities`` is the project's ``capabilities``
    settings block — where interpreter overrides live — so a token value can
    reflect ``capabilities.python.interpreter`` and friends. ``project_key``
    scopes the substitution cache per project, so a context-aware value computed
    for one scoped project is never served to another.
    """

    capabilities: Mapping[str, Any] = field(default_factory=dict)
    paths: Any = None
    project_key: str = ""
    # The tool ids the running MCP server registered at its last startup
    # handshake, or ``None`` when no handshake was ever received.
    # ``None`` means "no evidence" — never treated as staleness.
    running_server_tool_ids: frozenset[str] | None = None


def _accepts_compose_context(func: Any) -> bool:
    """True when ``func`` declares a positional parameter (the compose context).

    Detected via :func:`inspect.signature` at resolve time: a zero-arg callable
    is invoked with no args; a callable that accepts one positional argument (or
    ``*args``) is invoked with the :class:`ComposeContext`.
    """
    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):
        return False
    for param in signature.parameters.values():
        if param.kind in (
            param.POSITIONAL_ONLY,
            param.POSITIONAL_OR_KEYWORD,
            param.VAR_POSITIONAL,
        ):
            return True
    return False


# --------------------------------------------------------------------- entry pt


def _compose_canon_body(
    library: SourceLibrary,
    compose_state: ComposeState,
) -> tuple[str, list[SkillDiagnostic]]:
    """Expand the provider root-guidance body against compose-time state.

    Canon is delivered outside the per-member bundle set, but it is still a
    composed instruction surface. Keeping its conditional expansion here makes
    predicate behavior and diagnostics identical to bundle bodies instead of
    asking provider adapters to interpret authored syntax.
    """
    blocks = library.canon_blocks()
    if not blocks:
        return "", []
    block = blocks[0]
    return _expand_conditional_blocks(
        block.body,
        compose_state=compose_state,
        source_path=block.path,
        bundle_id=block.block_id,
    )


class SkillCompositor:
    def __init__(
        self,
        library: SourceLibrary,
        *,
        fragment_registry: FragmentRegistry | None = None,
        known_tool_ids: set[str] | None = None,
        section_registry: SectionRegistry | None = None,
    ) -> None:
        self.library = library
        if fragment_registry is None:
            registry, _ = load_builtin_fragment_registry()
            fragment_registry = registry
        self.fragment_registry = fragment_registry
        self.known_tool_ids = known_tool_ids
        self.section_registry = section_registry or get_builtin_section_registry()

    def compose(
        self,
        staff: list[dict[str, Any]] | tuple[dict[str, Any], ...],
        capabilities: dict[str, Any],
        *,
        provider_capabilities: ProviderCapabilities | None = None,
        compose_state: ComposeState | None = None,
        project_paths: Any = None,
        running_server_tool_ids: frozenset[str] | None = None,
        substitution_overrides: Mapping[str, str] | None = None,
    ) -> CompositionResult:
        """Compose the library into bundles.

        ``substitution_overrides`` supplies a token's value directly instead of
        resolving its declared source. An overridden token's ``source_callable``
        is never imported or invoked, so a compose whose overrides cover every
        declared token runs no host probes at all.
        """
        source_diagnostics = tuple(
            validate_source_library(
                self.library,
                fragment_registry=self.fragment_registry,
                known_tool_ids=self.known_tool_ids,
                section_registry=self.section_registry,
            )
        )
        # Load diagnostics first: a fragment that failed to load is absent from
        # the registry, so on their own the later passes report the downstream
        # ``unresolved_fragment_id`` and never the root cause. Several are
        # errors, and the error gate below is what they have to reach.
        fragment_diagnostics = tuple(self.fragment_registry.load_diagnostics) + tuple(
            validate_fragments(
                self.fragment_registry,
                known_tool_ids=self.known_tool_ids,
            )
        )
        source_diagnostics = source_diagnostics + fragment_diagnostics
        roles_by_id = {
            r.role_id: r
            for r in self.library.list_role_metadata(
                section_registry=self.section_registry
            )
        }
        capabilities_by_id = {
            c.capability_id: c
            for c in self.library.list_capability_metadata(
                section_registry=self.section_registry
            )
        }
        guides = self.library.list_guide_metadata()
        role_summaries = _build_role_summary_set(roles_by_id)
        resolved_compose_state = compose_state or ComposeState()
        canon_body, canon_diagnostics = _compose_canon_body(
            self.library,
            resolved_compose_state,
        )
        source_diagnostics = source_diagnostics + tuple(canon_diagnostics)

        if any(d.severity == "error" for d in source_diagnostics):
            return _failed(source_diagnostics, role_summaries, canon_body=canon_body)

        staff_plan, staff_diagnostics = build_staff_plan(list(staff), roles_by_id)
        diagnostics: list[SkillDiagnostic] = list(source_diagnostics)
        diagnostics.extend(staff_diagnostics)
        if staff_plan is None or any(d.severity == "error" for d in diagnostics):
            return _failed(tuple(diagnostics), role_summaries, canon_body=canon_body)

        diagnostics.extend(_provider_visibility_diagnostics(provider_capabilities))

        # Two axes: `enabled` (config-on) drives the config-mistake warning; `active`
        # (enabled ∧ host-available) drives what actually composes into role files.
        enabled_capabilities = _enabled_capabilities(capabilities_by_id, capabilities)
        active_capabilities = _active_capabilities(
            enabled_capabilities, resolved_compose_state
        )
        diagnostics.extend(
            _missing_capability_warnings(staff_plan, roles_by_id, enabled_capabilities)
        )

        compose_context = ComposeContext(
            capabilities=capabilities or {},
            paths=project_paths,
            project_key=(
                str(getattr(project_paths, "root", ""))
                if project_paths is not None
                else ""
            ),
            running_server_tool_ids=running_server_tool_ids,
        )

        bundles, bundle_diagnostics = _compose_bundles(
            staff_plan=staff_plan,
            roles_by_id=roles_by_id,
            capabilities_by_id=capabilities_by_id,
            active_capabilities=active_capabilities,
            guides=guides,
            fragment_registry=self.fragment_registry,
            provider_capabilities=provider_capabilities,
            compose_state=resolved_compose_state,
            section_registry=self.section_registry,
            compose_context=compose_context,
            substitution_overrides=substitution_overrides,
        )
        diagnostics.extend(bundle_diagnostics)
        diagnostics.extend(_bundle_size_diagnostics(bundles))

        if any(d.severity == "error" for d in diagnostics):
            return _failed(tuple(diagnostics), role_summaries, canon_body=canon_body)

        manifest = _build_manifest(
            library=self.library,
            staff_plan=staff_plan,
            capabilities=capabilities,
            provider_capabilities=provider_capabilities,
            bundles=bundles,
            diagnostics=tuple(diagnostics),
        )
        return CompositionResult(
            staff_plan=staff_plan,
            bundles=bundles,
            canon_body=canon_body,
            role_summaries=role_summaries,
            manifest=manifest,
            diagnostics=tuple(diagnostics),
        )


def compose_instruction_bundles(
    library: SourceLibrary,
    staff: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    capabilities: dict[str, Any],
    *,
    fragment_registry: FragmentRegistry | None = None,
    provider_capabilities: ProviderCapabilities | None = None,
    known_tool_ids: set[str] | None = None,
    compose_state: ComposeState | None = None,
    section_registry: SectionRegistry | None = None,
    project_paths: Any = None,
    running_server_tool_ids: frozenset[str] | None = None,
) -> CompositionResult:
    return SkillCompositor(
        library,
        fragment_registry=fragment_registry,
        known_tool_ids=known_tool_ids,
        section_registry=section_registry,
    ).compose(
        staff,
        capabilities,
        provider_capabilities=provider_capabilities,
        compose_state=compose_state,
        project_paths=project_paths,
        running_server_tool_ids=running_server_tool_ids,
    )


@dataclass(frozen=True, slots=True)
class ComposeInputs:
    """The one snapshot a composition and its stale-check hash are taken from.

    The compose that stamps a provider manifest and the readiness recompute
    that checks it both build this once and compose from it, so an input
    cannot reach one ``stale_check_hash`` and miss the other. ``staff`` is the
    *effective* roster (the one the stamping compose renders), and
    ``project_paths`` / ``running_server_tool_ids`` are carried because a
    composition over inputs the stamping compose never saw hashes bundles that
    were never rendered.
    """

    library: SourceLibrary
    staff: list[dict[str, Any]] | tuple[dict[str, Any], ...]
    capabilities: dict[str, Any]
    provider_capabilities: ProviderCapabilities | None = None
    compose_state: ComposeState | None = None
    project_paths: Any = None
    running_server_tool_ids: frozenset[str] | None = None

    def compose(
        self, *, fragment_registry: FragmentRegistry | None = None
    ) -> CompositionResult:
        return compose_instruction_bundles(
            self.library,
            self.staff,
            self.capabilities,
            fragment_registry=fragment_registry,
            provider_capabilities=self.provider_capabilities,
            compose_state=self.compose_state,
            project_paths=self.project_paths,
            running_server_tool_ids=self.running_server_tool_ids,
        )


# ---------------------------------------------------------------------- staffing


def _build_role_summary_set(
    roles_by_id: dict[str, RoleMetadata],
) -> RoleSummarySet:
    summaries = {role_id: role.role_summary for role_id, role in roles_by_id.items()}
    delegation = {
        role_id: role.delegation_summary for role_id, role in roles_by_id.items()
    }
    return RoleSummarySet(summaries=summaries, delegation_summaries=delegation)


def _failed(
    diagnostics: tuple[SkillDiagnostic, ...],
    role_summaries: RoleSummarySet,
    *,
    canon_body: str = "",
) -> CompositionResult:
    return CompositionResult(
        staff_plan=None,
        bundles=(),
        canon_body=canon_body,
        role_summaries=role_summaries,
        manifest=None,
        diagnostics=diagnostics,
    )


def build_staff_plan(
    config_staff: list[dict[str, Any]],
    known_roles: dict[str, RoleMetadata],
) -> tuple[StaffPlan | None, tuple[SkillDiagnostic, ...]]:
    """Validate ``config["staff"]`` and produce a :class:`StaffPlan`.

    Hard errors block plan creation (returns ``None``); soft warnings flow
    through but do not block.
    """
    diagnostics: list[SkillDiagnostic] = []

    raw_entries = list(config_staff or [])
    members: list[StaffMember] = []
    main_count = 0
    seen_role_sets: dict[frozenset, str] = {}  # role-set → uid of first occurrence
    seen_uids: set[str] = set()

    for index, raw in enumerate(raw_entries):
        if not isinstance(raw, dict):
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="invalid_staff_entry",
                    message=f"Staff entry at index {index} is not a mapping.",
                )
            )
            continue
        uid = str(raw.get("uid") or "").strip()
        if not uid:
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="missing_staff_uid",
                    message=f"Staff entry at index {index} is missing required 'uid'.",
                )
            )
            continue
        if uid in seen_uids:
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="duplicate_staff_uid",
                    message=f"Staff entry uid '{uid}' is used more than once; uids must be unique.",
                )
            )
            continue
        seen_uids.add(uid)
        slot_raw = raw.get("slot")
        if not isinstance(slot_raw, str) or slot_raw not in {"main", "subagent"}:
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="invalid_staff_slot",
                    message=(
                        f"Staff entry '{uid}' has invalid slot {slot_raw!r}; "
                        "expected 'main' or 'subagent'."
                    ),
                )
            )
            continue
        slot: Slot = slot_raw  # type: ignore[assignment]
        enabled = bool(raw.get("enabled", True))

        roles_raw = raw.get("roles") or []
        if not isinstance(roles_raw, list) or not roles_raw:
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="empty_staff_roles",
                    message=f"Staff entry '{uid}' must have a non-empty 'roles' list.",
                )
            )
            continue
        role_ids: list[str] = [str(r) for r in roles_raw]

        # Rule 5: role IDs resolve.
        unknown = [r for r in role_ids if r not in known_roles]
        if unknown:
            for r in unknown:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="unknown_staffed_role",
                        message=f"Staff entry '{uid}' references unknown role '{r}'.",
                        role_id=r,
                    )
                )
            continue

        # Sort roles by display_order; ties broken alphabetically for determinism.
        role_ids_sorted = tuple(
            sorted(
                role_ids,
                key=lambda rid: (known_roles[rid].display_order, rid),
            )
        )

        if slot == "main":
            main_count += 1
            # Rule 6: main is always enabled.
            if not enabled:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="main_must_be_enabled",
                        message=f"Main staff entry '{uid}' has enabled=false; main must be enabled.",
                    )
                )
                continue

        # Rule 4: must_be_main placement.
        if slot == "subagent":
            for rid in role_ids_sorted:
                if known_roles[rid].must_be_main:
                    diagnostics.append(
                        SkillDiagnostic(
                            severity="error",
                            code="role_must_be_main",
                            message=(
                                f"Role '{rid}' declares must_be_main=true and may "
                                f"only appear on the main staff slot (offending "
                                f"entry '{uid}')."
                            ),
                            role_id=rid,
                        )
                    )

        # Rule 7: critic roles are not user-staffed on any slot; the composer
        # induces a critic staff member per author staff member (see
        # _induce_critic_staff).
        for rid in role_ids_sorted:
            if known_roles[rid].reviews:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="user_authored_critic_staff",
                        message=(
                            f"Role '{rid}' is a Critic and may not be staffed "
                            f"directly (offending entry '{uid}'). Staff its author "
                            f"'{known_roles[rid].reviews}'; the composer induces the "
                            "matching critic staff member."
                        ),
                        role_id=rid,
                    )
                )

        # Rule 3: no duplicate role sets among enabled entries.
        if enabled:
            key = frozenset(role_ids_sorted)
            if key in seen_role_sets:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="duplicate_staff_role_set",
                        message=(
                            f"Staff entries '{seen_role_sets[key]}' and '{uid}' "
                            f"have the same role set {sorted(role_ids_sorted)}; "
                            "the orchestrator cannot disambiguate functionally identical members."
                        ),
                    )
                )
            else:
                seen_role_sets[key] = uid

        members.append(
            StaffMember(
                uid=uid,
                slot=slot,
                enabled=enabled,
                roles=role_ids_sorted,
                model=_nullable_string(raw.get("model")),
                effort=_nullable_string(raw.get("effort")),
            )
        )

    # Rule 1: at least one main slot. Multiple main members are legal — the
    # Assistant and Orchestrator each on their own main member is split-AO; both
    # on one member is joint-AO. The shape is the staffing, not a stored mode.
    if main_count == 0:
        diagnostics.append(
            SkillDiagnostic(
                severity="error",
                code="missing_main_staff",
                message="Staff configuration must contain at least one entry with slot='main'.",
            )
        )

    if any(d.severity == "error" for d in diagnostics):
        return None, tuple(diagnostics)

    members.extend(_induce_critic_staff(members, known_roles, seen_uids))

    plan = StaffPlan(members=tuple(members))

    # Soft warning 1: a dispatch-capable main with no enabled subagents to
    # dispatch. Fires for any can_orchestrate role across the main members (the
    # Assistant is can_orchestrate too — its Analyst-dispatch exception — so an
    # Assistant-only main with no subagents trips this; the wording stays
    # dispatch-capable rather than orchestrator-specific).
    main_can_orchestrate = any(
        known_roles[rid].can_orchestrate
        for main in plan.mains
        for rid in main.roles
    )
    has_enabled_subagent = any(
        m.slot == "subagent" and m.enabled for m in plan.members
    )
    if main_can_orchestrate and not has_enabled_subagent:
        diagnostics.append(
            SkillDiagnostic(
                severity="warning",
                code="dispatch_capable_main_without_subagents",
                message=(
                    "Main staff includes a dispatch-capable role but no subagents "
                    "are enabled. It will run without delegation targets."
                ),
            )
        )

    return plan, tuple(diagnostics)


def _induce_critic_staff(
    members: list[StaffMember],
    known_roles: dict[str, RoleMetadata],
    taken_uids: set[str],
) -> list[StaffMember]:
    """Derive one composed Critic staff member per author staff member.

    Each author role with an adversary (declared by the critic's ``reviews``
    field) projects to that critic; non-adversary roles drop out. A subagent
    author whose projection is non-empty induces one composed critic staff
    member — a single reviewer wearing the merged critic role-set.

    Distinct author role-sets that project to the *same* critic role-set share
    one induced critic (deduped) so Rule 3 is not violated. The shared critic is
    ``enabled`` iff *any* projecting author is enabled (so a disabled author does
    not suppress the reviewer an enabled sibling needs), and inherits its uid /
    model / effort from a deterministic **representative author** — the first
    enabled author in ``members`` order, else the first author. The uid is
    ``<representative_uid>:critic``.

    Review-on/off is not gated here: at ``max_rounds=0`` the Critic is still
    induced, and the workflow reads Critic review as off
    (``common.review_is_off``). Critic role-sets are pure-critic by
    construction, so the downstream author/critic partition stays
    well-defined.
    """
    adversary = {  # author role id -> its critic role id
        meta.reviews: rid for rid, meta in known_roles.items() if meta.reviews
    }
    # Group projecting authors by their critic role-set, preserving members order.
    groups: dict[tuple[str, ...], list[StaffMember]] = {}
    for member in members:
        if member.slot != "subagent":
            continue
        critic_roles = tuple(
            sorted(
                {adversary[rid] for rid in member.roles if rid in adversary},
                key=lambda cid: (known_roles[cid].display_order, cid),
            )
        )
        if not critic_roles:
            continue
        groups.setdefault(critic_roles, []).append(member)

    induced: list[StaffMember] = []
    used = set(taken_uids)
    for critic_roles, authors in groups.items():
        representative = next((m for m in authors if m.enabled), authors[0])
        uid = f"{representative.uid}:critic"
        while uid in used:  # never collide with a user uid or another induced uid
            uid += ":critic"
        used.add(uid)
        induced.append(
            StaffMember(
                uid=uid,
                slot="subagent",
                enabled=any(m.enabled for m in authors),
                roles=critic_roles,
                model=representative.model,
                effort=representative.effort,
            )
        )
    return induced


def _missing_capability_warnings(
    plan: StaffPlan,
    roles_by_id: dict[str, RoleMetadata],
    enabled_capabilities: dict[str, Any],
) -> tuple[SkillDiagnostic, ...]:
    """Soft warning 2: required capability missing on an enabled member."""
    diagnostics: list[SkillDiagnostic] = []
    for member in plan.active_members:
        for rid in member.roles:
            role = roles_by_id.get(rid)
            if role is None:
                continue
            for attachment in role.capability_skills:
                if attachment.id not in enabled_capabilities:
                    diagnostics.append(
                        SkillDiagnostic(
                            severity="warning",
                            code="required_capability_disabled",
                            message=(
                                f"Role '{rid}' on staff member '{member.uid}' "
                                f"declares capability '{attachment.id}' but it is not "
                                "enabled at the project level."
                            ),
                            role_id=rid,
                        )
                    )
    return tuple(diagnostics)


def _nullable_string(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text or None


def _enabled_capabilities(
    capabilities_by_id: dict[str, CapabilityMetadata],
    capabilities_config: dict[str, Any],
) -> dict[str, CapabilityMetadata]:
    """Capabilities the user has turned on — ``capabilities.<id>.enabled``.

    The **absent⇒False** default is deliberate: only a capability the
    effective config explicitly enables composes. Every capability's flag —
    cartography included — lives under ``capabilities.<id>``, and
    ``DEFAULT_CONFIG`` seeds the default-enabled set, so the effective config
    always carries the key for a known capability.

    This is the *config-mistake* set: it drives the ``required_capability_disabled``
    warning (a role attached a cap the user disabled). Host-availability is a
    separate axis — see :func:`_active_capabilities`.
    """
    enabled: dict[str, CapabilityMetadata] = {}
    for capability_id, capability in capabilities_by_id.items():
        config = capabilities_config.get(capability_id, {})
        if isinstance(config, dict):
            is_enabled = bool(config.get("enabled", False))
        else:
            is_enabled = bool(config)
        if is_enabled:
            enabled[capability_id] = capability
    return enabled


def _compose_state_mapping(compose_state: ComposeState) -> Mapping[str, Any]:
    """The ``state.*`` namespace of ``compose_state`` as a read-only mapping.

    ``ComposeState.state`` is annotated ``Mapping[str, Any]``, so any mapping
    type is admissible — ``MappingProxyType`` and ``ChainMap`` included. Honor
    the annotation rather than the narrower ``dict``: silently substituting an
    empty mapping for a non-``dict`` ``Mapping`` would make the host-availability
    gate pass every capability. A value that is not a ``Mapping`` at all
    violates the annotation and raises.
    """
    state = getattr(compose_state, "state", None)
    if state is None:
        return {}
    if not isinstance(state, Mapping):
        raise TypeError(
            "ComposeState.state must be a Mapping[str, Any]; got "
            f"{type(state).__name__}."
        )
    return state


def _active_capabilities(
    enabled_capabilities: dict[str, CapabilityMetadata],
    compose_state: ComposeState,
) -> dict[str, CapabilityMetadata]:
    """Enabled capabilities that also pass host availability — the compose gate.

    ``active = enabled && available`` (``venv_available`` joins the OR for
    child capabilities). Availability is read from the derived ``state.<id>_active`` key
    (``service._derive_capability_active``, = ``enabled && available``) overlaid on the
    compose state. A cap is dropped only when that key is **explicitly False** (a
    confident host-absent); an **absent** key leaves the enabled cap in (no behavior
    change if the derivation was skipped — e.g. a bare ``compose_instruction_bundles``
    call with no compose state), and a probe error fails open (the key is True, never
    False), so a hiccup never strips a capability.

    Only enabled caps are candidates, so the absent⇒False enabled default already
    holds before availability is consulted.
    """
    state = _compose_state_mapping(compose_state)
    active: dict[str, CapabilityMetadata] = {}
    for capability_id, capability in enabled_capabilities.items():
        if state.get(f"state.{capability_id}_active") is False:
            continue
        active[capability_id] = capability
    return active


# --------------------------------------------------------------------- compose


def _compose_bundles(
    *,
    staff_plan: StaffPlan,
    roles_by_id: dict[str, RoleMetadata],
    capabilities_by_id: dict[str, CapabilityMetadata],
    active_capabilities: dict[str, CapabilityMetadata],
    guides: tuple[GuideMetadata, ...],
    fragment_registry: FragmentRegistry,
    provider_capabilities: ProviderCapabilities | None,
    compose_state: ComposeState,
    section_registry: SectionRegistry,
    compose_context: ComposeContext,
    substitution_overrides: Mapping[str, str] | None = None,
) -> tuple[tuple[InstructionBundle, ...], list[SkillDiagnostic]]:
    diagnostics: list[SkillDiagnostic] = []
    bundles: list[InstructionBundle] = []
    substitution_cache: _SubstitutionCache = {}
    substitution_declarations = _substitution_declarations(
        capabilities_by_id.values()
    )
    # One read of the main staffing for the whole compose; every bundle's token
    # map carries the same `system:` values plus the `skill:` reference tokens.
    context_tokens = {
        **_compose_context_tokens(compose_state, staff_plan.mains),
        **_skill_reference_tokens(
            guides,
            capabilities_by_id,
            compose_state,
            main_role_ids=[
                role_id for role_id, role in roles_by_id.items() if role.must_be_main
            ],
        ),
    }

    attached_caps_per_member: dict[str, list[CapabilityMetadata]] = {}

    for member in staff_plan.active_members:
        attached: list[CapabilityMetadata] = []
        seen_cap_ids: set[str] = set()
        for rid in member.roles:
            role = roles_by_id[rid]
            for attachment in role.capability_skills:
                if attachment.id in seen_cap_ids:
                    continue
                if attachment.id not in active_capabilities:
                    continue
                attached.append(active_capabilities[attachment.id])
                seen_cap_ids.add(attachment.id)
        attached_caps_per_member[member.uid] = attached

        member_bundles, member_diagnostics = _build_member_bundles(
            member=member,
            roles=tuple(roles_by_id[rid] for rid in member.roles),
            attached=attached,
            capabilities_by_id=capabilities_by_id,
            guides=guides,
            fragment_registry=fragment_registry,
            provider_capabilities=provider_capabilities,
            substitution_cache=substitution_cache,
            substitution_declarations=substitution_declarations,
            context_tokens=context_tokens,
            compose_state=compose_state,
            section_registry=section_registry,
            compose_context=compose_context,
            substitution_overrides=substitution_overrides,
        )
        diagnostics.extend(member_diagnostics)
        bundles.extend(member_bundles)

    # Standalone capability bundles: dedup across members. Also include any
    # *active* capability flagged ``render_when_unattached`` so a free-floating
    # capability still appears in the rendered skill surface — active-gated too
    # so a confidently host-absent capability stops rendering its standalone
    # file (the omission is uniform across attached and unattached paths).
    standalone_caps: dict[str, CapabilityMetadata] = {}
    for attached in attached_caps_per_member.values():
        for cap in attached:
            if cap.render_as_separate_skill_file and cap.capability_id not in standalone_caps:
                standalone_caps[cap.capability_id] = cap
    for cap_id, cap in active_capabilities.items():
        if (
            cap.render_as_separate_skill_file
            and cap.render_when_unattached
            and cap_id not in standalone_caps
        ):
            standalone_caps[cap_id] = cap

    for capability_id in sorted(standalone_caps):
        cap = standalone_caps[capability_id]
        bundle, cap_diagnostics = _build_capability_standalone_bundle(
            capability=cap,
            capabilities_by_id=capabilities_by_id,
            provider_capabilities=provider_capabilities,
            substitution_cache=substitution_cache,
            substitution_declarations=substitution_declarations,
            context_tokens=context_tokens,
            compose_state=compose_state,
            compose_context=compose_context,
            substitution_overrides=substitution_overrides,
        )
        diagnostics.extend(cap_diagnostics)
        bundles.append(bundle)

    # Standalone guide bundles: a guide always renders (no enable flag), one
    # standalone bundle per guide.
    for guide in sorted(guides, key=lambda g: g.guide_id):
        guide_bundle, guide_diagnostics = _build_guide_standalone_bundle(
            guide=guide,
            provider_capabilities=provider_capabilities,
            substitution_cache=substitution_cache,
            substitution_declarations=substitution_declarations,
            context_tokens=context_tokens,
            compose_state=compose_state,
            compose_context=compose_context,
            substitution_overrides=substitution_overrides,
        )
        diagnostics.extend(guide_diagnostics)
        bundles.append(guide_bundle)

    return tuple(_mark_superseded_standalones(bundles)), diagnostics


def _mark_superseded_standalones(
    bundles: list[InstructionBundle],
) -> list[InstructionBundle]:
    """Flag each standalone bundle a main-slot persona renders over.

    A main-slot staff bundle renders as the skills named by its
    ``main_skill_stems``, and those stems live in the same namespace the guide
    and capability standalones do. Where both claim one, the persona is what the
    harness discovers under it.
    """
    claimed = {
        stem
        for bundle in bundles
        for stem, _description in bundle.main_skill_stems
    }
    if not claimed:
        return bundles
    marked: list[InstructionBundle] = []
    for bundle in bundles:
        standalone_id = (
            bundle.capability_id
            if bundle.bundle_kind == "capability_standalone"
            else bundle.guide_id
            if bundle.bundle_kind == "guide_standalone"
            else None
        )
        if standalone_id and standalone_skill_stem(standalone_id) in claimed:
            bundle = replace(bundle, superseded_by_main=True)
        marked.append(bundle)
    return marked


def _build_member_bundles(
    *,
    member: StaffMember,
    roles: tuple[RoleMetadata, ...],
    attached: list[CapabilityMetadata],
    capabilities_by_id: dict[str, CapabilityMetadata],
    guides: tuple[GuideMetadata, ...] = (),
    fragment_registry: FragmentRegistry,
    provider_capabilities: ProviderCapabilities | None,
    substitution_cache: _SubstitutionCache,
    substitution_declarations: _SubstitutionDeclarations,
    context_tokens: Mapping[str, str],
    compose_state: ComposeState,
    section_registry: SectionRegistry,
    compose_context: ComposeContext,
    substitution_overrides: Mapping[str, str] | None = None,
) -> tuple[list[InstructionBundle], list[SkillDiagnostic]]:
    """Render one bundle per staff member.

    split-AO vs joint-AO is the staffing: split-AO staffs the Assistant and
    Orchestrator as two separate main members (each renders its own bundle here);
    joint-AO staffs both roles on one member (one merged bundle, like any composed
    role-set). Either way a member renders exactly one bundle.
    """
    diagnostics: list[SkillDiagnostic] = []
    bundles: list[InstructionBundle] = []
    if not roles:
        return bundles, diagnostics

    bundle, member_diagnostics = _build_member_bundle(
        member=member,
        roles=roles,
        attached=attached,
        capabilities_by_id=capabilities_by_id,
        guides=guides,
        fragment_registry=fragment_registry,
        provider_capabilities=provider_capabilities,
        substitution_cache=substitution_cache,
        substitution_declarations=substitution_declarations,
        context_tokens=context_tokens,
        compose_state=compose_state,
        section_registry=section_registry,
        compose_context=compose_context,
        substitution_overrides=substitution_overrides,
    )
    diagnostics.extend(member_diagnostics)
    if bundle is not None:
        bundles.append(bundle)
    return bundles, diagnostics


def _merged_main(compose_state: ComposeState) -> bool:
    """Return True when the main roles are merged onto one member (joint-AO).

    Reads the derived ``state.merged_main`` key (computed from the staff plan by
    ``BackendService._derive_merged_main`` and overlaid onto the compose state).
    Keys in :attr:`ComposeState.state` are fully namespaced; see
    ``predicate_evaluator._lookup``. Absent → False (treat as split-AO) — the
    compose-time fallback when the derived key is missing, not the project's seed
    default (which is joint-AO).
    """
    return bool(_compose_state_mapping(compose_state).get("state.merged_main"))


def _build_member_bundle(
    *,
    member: StaffMember,
    roles: tuple[RoleMetadata, ...],
    attached: list[CapabilityMetadata],
    capabilities_by_id: dict[str, CapabilityMetadata],
    guides: tuple[GuideMetadata, ...] = (),
    fragment_registry: FragmentRegistry,
    provider_capabilities: ProviderCapabilities | None,
    substitution_cache: _SubstitutionCache,
    substitution_declarations: _SubstitutionDeclarations,
    context_tokens: Mapping[str, str],
    compose_state: ComposeState,
    section_registry: SectionRegistry,
    compose_context: ComposeContext,
    substitution_overrides: Mapping[str, str] | None = None,
) -> tuple[InstructionBundle | None, list[SkillDiagnostic]]:
    diagnostics: list[SkillDiagnostic] = []

    if not roles:
        return None, diagnostics

    multi = len(roles) > 1
    primary_role = roles[0]
    primary_role_id = primary_role.role_id

    # Bundle-shape keys are session-constant and vary per member, so they are
    # derived here and joined to the compose state for the WHOLE member render
    # — every fragment predicate, reference-site override, and pointer
    # override in this bundle sees them, matching the registry's claim that
    # `state.bundle_has_assistant` is an ordinary compose-time key.
    compose_state = ComposeState(
        state={
            **dict(compose_state.state),
            "state.bundle_has_assistant": any(
                role.role_id == "assistant" for role in roles
            ),
        },
        staffing=compose_state.staffing,
        brief=compose_state.brief,
        startup_brief_has=compose_state.startup_brief_has,
    )

    # Merge per-section buckets: union across roles in display_order, then
    # capability contributions. Identical contributions from several attached
    # capabilities dedupe via `_extend_unique` — contributing a shared fragment
    # is idempotent, and contributions carry no reference-site overrides, so no
    # conflicting form is representable.
    #
    # Reference-site `applies_when` overrides merge OR-across-roles: a fragment
    # two roles both reference composes when EITHER role's reference-site
    # predicate passes. Each referencing role contributes one alternative, and
    # the alternatives are collected per fragment id; `_fragment_passes_predicate`
    # ANDs the fragment's own predicate with the disjunction of them.
    #
    # A role that references the fragment BARE (no reference-site predicate)
    # asserts it unconditionally for its own role, and that is an alternative
    # nothing can restrict — so a bare reference from any role clears the
    # alternatives for that fragment, leaving only the fragment's own predicate.
    # `None` marks that cleared state, distinct from "no role referenced it".
    merged_sections: dict[str, list[str]] = {
        section.id: [] for section in section_registry.sections
    }
    merged_overrides: dict[str, list[dict[str, Any]] | None] = {}
    for role in roles:
        for section_id, values in role.section_lists.items():
            bucket = merged_sections.get(section_id)
            if bucket is None:
                continue
            _extend_unique(bucket, values)
            override_map = role.section_overrides.get(section_id, {})
            for frag_id in values:
                key = (section_id, frag_id)
                predicate = override_map.get(frag_id)
                if predicate is None:
                    # Bare reference: unconditional for this role, so the
                    # fragment composes regardless of any sibling's predicate.
                    merged_overrides[key] = None
                    continue
                if key in merged_overrides and merged_overrides[key] is None:
                    continue
                merged_overrides.setdefault(key, []).append(dict(predicate))
    for cap in attached:
        for section_id, values in cap.contributions.items():
            bucket = merged_sections.get(section_id)
            if bucket is None:
                continue
            _extend_unique(bucket, values)
            # A capability contribution carries no reference-site predicate, so
            # it is a bare reference like any other: it composes on the
            # fragment's own predicate alone and clears role alternatives.
            for frag_id in values:
                merged_overrides[(section_id, frag_id)] = None

    # ``provides_tools`` may carry ``tool_group.*`` refs alongside flat tool
    # aliases: a group ref is a shared tool subset handed to attachers — it
    # joins the role's Tools section like a role-referenced group
    # (predicate-gated by the fragment's own ``applies_when``); flat aliases
    # inject as the capability's own tools via ``_resolve_capability_tools``.
    tools_section = _tools_section_id(section_registry)
    tools_bucket = merged_sections.get(tools_section) if tools_section else None
    if tools_bucket is not None:
        for cap in attached:
            _extend_unique(
                tools_bucket,
                tuple(t for t in cap.provides_tools if t.startswith("tool_group.")),
            )

    merged_primary_tools: list[str] = []
    for role in roles:
        _extend_unique(merged_primary_tools, role.primary_tools)
    merged_state_subscriptions: list[str] = []
    for role in roles:
        _extend_unique(merged_state_subscriptions, role.startup_state_subscription)
    merged_state_subscriptions = _full_form_where_both(merged_state_subscriptions)

    merged_status_instructions = _merge_status_instructions(
        roles=roles,
        member_subscriptions=merged_state_subscriptions,
        fragment_registry=fragment_registry,
        compose_state=compose_state,
        diagnostics=diagnostics,
    )

    title = (
        f"OpenPhysics Skill: {primary_role.display_name}"
        if not multi
        else "OpenPhysics Skill: " + " + ".join(r.display_name for r in roles)
    )

    sections: list[str] = []
    sections.append(f"# {title}")
    # The role summary stays a catalog and agent-description field; the bundle
    # opens on the role body's own identity paragraph instead of restating it.

    # Bundles whose startup contract calls workflow.get_status need this staff
    # member's role-set key for its `role_set` argument (it resolves the slot's
    # operational-state subscriptions by matching the key). Surface the canonical
    # key so the agent passes it verbatim. Gated on the get_status startup steps
    # so a subagent that only reads its brief gets no such line.
    startup_steps = set(merged_sections.get("startup_contract", ()))
    if "startup_step.call_workflow_get_status" in startup_steps:
        key = role_set_key([r.role_id for r in roles])
        sections.append(f"Your staff-member key (workflow.get_status `role_set`): {key}")

    # Role-specific framing prose, with per-role headers when N > 1.
    for role in roles:
        prose = role.body.strip()
        if not prose:
            continue
        if multi:
            sections.append(f"## Role: {role.display_name}")
        sections.append(prose)

    # Canon is delivered via the root include only; it must NOT be duplicated
    # into per-staff-member bundles.
    composed_tool_ids: list[str] = []
    for tool_id in merged_primary_tools:
        if tool_id not in composed_tool_ids:
            composed_tool_ids.append(tool_id)

    # Attached capabilities inject their `provides_tools` into the composed
    # tool list — `attached` holds only *active* capabilities, so the
    # injection is active-gated by construction. Aliases resolve through the
    # MCP registry to canonical ids.
    capability_tools, capability_tool_diagnostics = _resolve_capability_tools(
        attached, primary_role_id
    )
    diagnostics.extend(capability_tool_diagnostics)
    for _cap, cap_tool_ids in capability_tools:
        for tool_id in cap_tool_ids:
            if tool_id not in composed_tool_ids:
                composed_tool_ids.append(tool_id)

    def _section_overrides(section_id: str) -> dict[str, list[dict[str, Any]]]:
        """The OR-alternatives per fragment for one section.

        Fragments whose alternatives were cleared (a bare reference from any
        role or capability) are omitted, so they gate on their own predicate
        alone.
        """
        return {
            frag_id: alternatives
            for (sid, frag_id), alternatives in merged_overrides.items()
            if sid == section_id and alternatives
        }

    # Render each section per its declared mode, in z-order.
    report_checklist: dict[str, tuple[str, ...]] = {}
    for section in section_registry.in_z_order():
        section_overrides = _section_overrides(section.id)
        section_diagnostics, lines, extra_tool_ids = _render_section(
            section=section,
            fragment_ids=tuple(merged_sections.get(section.id, ())),
            fragment_registry=fragment_registry,
            role_id=primary_role_id,
            compose_state=compose_state,
            primary_tools=merged_primary_tools,
            capability_tools=capability_tools,
            overrides=section_overrides,
            list_tool_ids=any(getattr(r, "must_be_main", False) for r in roles),
        )
        diagnostics.extend(section_diagnostics)
        for tool_id in extra_tool_ids:
            if tool_id not in composed_tool_ids:
                composed_tool_ids.append(tool_id)
        # Capture the report-checklist sections' predicate-passed bodies from the
        # same merged ids + overrides + state the render above used, so the
        # brief's seeded/enforced checklist carries exactly what this bundle
        # resolved. The rendered lines are dropped: these sections reach the
        # agent through the seeded checklist alone (see
        # ``_REPORT_CHECKLIST_SECTIONS``). The render still runs, so its
        # diagnostics (unresolved refs, malformed predicates) are collected
        # whether or not the section renders.
        if section.id in _REPORT_CHECKLIST_SECTIONS:
            report_checklist[section.id] = tuple(
                _predicate_passed_bodies(
                    merged_sections.get(section.id, ()),
                    fragment_registry,
                    primary_role_id,
                    [],  # diagnostics already collected by the render above
                    compose_state,
                    section_overrides,
                )
            )
            continue
        sections.extend(lines)

    pointer_targets: list[str] = []
    preloaded_ids: set[str] = set()
    for role in roles:
        for attachment in role.capability_skills:
            if attachment.preload:
                preloaded_ids.add(attachment.id)
    for cap in attached:
        sections.append(f"## Capability: {cap.display_name}")
        if cap.render_as_separate_skill_file:
            pointer_body = _select_pointer(cap, compose_state)
            if pointer_body:
                sections.append(pointer_body)
            sections.append(f"<!-- pointer-target:{cap.capability_id} -->")
            pointer_targets.append(cap.capability_id)
            # Per-child pointers: each active child composed into this parent's
            # standalone file gets its own pointer line, gated on state.<child>_active.
            for child in _active_composed_children(
                cap, capabilities_by_id, compose_state
            ):
                child_pointer = _select_pointer(child, compose_state)
                if child_pointer:
                    sections.append(f"### {child.display_name}")
                    sections.append(child_pointer)
        else:
            sections.append(cap.body.strip())

    # The member's skills block: the curated catalog a subagent acts from —
    # one line per guide that declares a member role in `readers`, built
    # from the guide's own skill_summary plus the provider-correct
    # `{{skill:…}}` reference (expanded below with the rest of the body).
    # Mains carry no block: the spine names guides at their situations, and
    # every harness serves mains the full native catalog anyway.
    if member.slot == "subagent":
        member_role_ids = {role.role_id for role in roles}
        reader_guides = [
            guide
            for guide in guides
            if member_role_ids.intersection(guide.readers)
        ]
        if reader_guides:
            sections.append("## Skills")
            for guide in sorted(reader_guides, key=lambda g: g.guide_id):
                sections.append(
                    f"- {{{{skill:{guide.guide_id}}}}} — {guide.skill_summary}"
                )

    body = _join_sections(sections)
    bundle_id = member.bundle_id
    capability_tokens, capability_diagnostics = _resolve_substitution_sources(
        attached,
        source_path=None,
        bundle_id=bundle_id,
        cache=substitution_cache,
        compose_context=compose_context,
        overrides=substitution_overrides,
    )
    diagnostics.extend(capability_diagnostics)
    tokens: dict[str, str] = {
        "capabilities": ", ".join(cap.display_name for cap in attached),
    }
    tokens.update(context_tokens)
    tokens.update(capability_tokens)
    substitution_context = SubstitutionContext(
        tokens=tokens,
        declarations=substitution_declarations,
        attached_capability_ids=tuple(cap.capability_id for cap in attached),
        compose_state=compose_state,
        bundle_roles=tuple(r.role_id for r in roles),
    )
    body, sub_diagnostics = _expand_substitutions(
        body,
        context=substitution_context,
        source_path=None,
        bundle_id=bundle_id,
    )
    diagnostics.extend(sub_diagnostics)
    # The report checklist was captured from raw fragment bodies; a token in a
    # failure mode or success criterion (a `{{skill:…}}` reference, an inline
    # predicate) must reach the brief expanded, exactly as the rendered body
    # would show it.
    for section_id, bodies in list(report_checklist.items()):
        expanded: list[str] = []
        for item in bodies:
            text, item_diagnostics = _expand_substitutions(
                item,
                context=substitution_context,
                source_path=None,
                bundle_id=bundle_id,
            )
            diagnostics.extend(item_diagnostics)
            expanded.append(text)
        report_checklist[section_id] = tuple(expanded)
    if any(d.severity == "error" for d in diagnostics):
        return None, diagnostics

    source_block_ids = tuple(r.block_id for r in roles) + tuple(
        cap.block_id for cap in attached
    )

    tools_section_id = _tools_section_id(section_registry)
    tool_groups: tuple[str, ...] = ()
    if tools_section_id is not None:
        tool_groups = tuple(merged_sections.get(tools_section_id, ()))

    visibility = VisibilityRequest(
        bundle_id=bundle_id,
        full_text_roles=member.roles,
        summary_roles=(),
        tool_groups=tool_groups,
        visibility_status=(
            provider_capabilities.skills if provider_capabilities else None
        ),
        notes=tuple(provider_capabilities.notes) if provider_capabilities else (),
        member_slot=member.slot,
    )

    # Restrict preload set to capabilities that actually made it through
    # enablement (i.e. appear in pointer_targets). A role declaring `^foo`
    # on a disabled capability shouldn't propagate the preload flag.
    preload_capability_ids = tuple(
        cap_id for cap_id in pointer_targets if cap_id in preloaded_ids
    )

    # If a running MCP server announced its registered tool set, warn
    # when this role bundle lists a tool the live server has not registered — a
    # capability was toggled since the server started, so the tool is unavailable
    # until the session restarts. `tool_group.*` refs are pseudo-tools, not
    # registered MCP tools, so they are skipped. No handshake → no check.
    running_tools = compose_context.running_server_tool_ids
    if running_tools is not None:
        for tool_id in composed_tool_ids:
            if tool_id.startswith("tool_group."):
                continue
            if tool_id not in running_tools:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="warning",
                        code="mcp_tool_unavailable_until_restart",
                        message=(
                            f"Role bundle '{bundle_id}' lists tool '{tool_id}', which "
                            "the running MCP server has not registered. Restart your "
                            "session to refresh the OpenPhysics tool list."
                        ),
                        path=None,
                        block_id=bundle_id,
                    )
                )

    bundle = _make_bundle(
        bundle_id=bundle_id,
        bundle_kind="staff",
        roles=member.roles,
        readers=tuple(member.roles) if member.slot == "main" else (),
        main_skill_stems=(
            _main_skill_stems(roles, guides) if member.slot == "main" else ()
        ),
        title=title,
        body=body,
        source_block_ids=source_block_ids,
        visibility_request=visibility,
        role_id=primary_role_id,
        capability_id=None,
        pointer_targets=tuple(pointer_targets),
        preload_capability_ids=preload_capability_ids,
        member_uid=member.uid,
        member_name=member.name,
        member_slot=member.slot,
        member_model=member.model,
        member_effort=member.effort,
        composed_tool_ids=tuple(composed_tool_ids),
        state_subscriptions=tuple(merged_state_subscriptions),
        status_instructions=merged_status_instructions,
        report_checklist=report_checklist,
    )
    return bundle, diagnostics


# The bare `openphysics` skill: the joint-AO main persona, and under split-AO
# the authored guide that asks the user which of the two roles the thread takes.
MAIN_ENTRY_SKILL_ID = "openphysics"


def _main_skill_stems(
    roles: tuple[RoleMetadata, ...], guides: tuple[GuideMetadata, ...]
) -> tuple[tuple[str, str], ...]:
    """``(stem, description)`` for every skill a main-slot bundle renders as.

    One stem per main role the member carries, described by that role's
    ``skill_summary``. A member carrying more than one main role is the merged
    joint-AO persona, so it also takes the bare ``openphysics`` stem — the
    thread a user starts without having chosen a role — described by the
    ``openphysics`` guide's summary, which is what that stem carries under
    split-AO.
    """
    main_roles = [role for role in roles if role.must_be_main]
    stems = [
        (standalone_skill_stem(role.role_id), role.skill_summary)
        for role in main_roles
        if role.skill_summary
    ]
    if len(main_roles) > 1:
        summary = next(
            (
                guide.skill_summary
                for guide in guides
                if guide.guide_id == MAIN_ENTRY_SKILL_ID
            ),
            None,
        )
        if summary:
            stems.append((standalone_skill_stem(MAIN_ENTRY_SKILL_ID), summary))
    return tuple(stems)


_SUMMARY_SUFFIX = "_summary"


def _full_form_where_both(subscriptions: list[str]) -> list[str]:
    """The member's subscription set with the full form alone where it holds
    both forms of one datum.

    A catalog id ``state_subscription.<x>_summary`` and the catalog id
    ``state_subscription.<x>`` are the summary and the full form of one datum
    (the render-form contract); where both are in the set, the summary id is
    dropped, so the serve runs the producer once and the manifest records what
    the member is served. Order is otherwise kept.
    """
    catalog = set(known_state_subscription_ids())
    present = set(subscriptions)
    return [
        subscription
        for subscription in subscriptions
        if not (
            subscription.endswith(_SUMMARY_SUFFIX)
            and subscription in catalog
            and subscription[: -len(_SUMMARY_SUFFIX)] in catalog
            and subscription[: -len(_SUMMARY_SUFFIX)] in present
        )
    ]


def _merge_status_instructions(
    *,
    roles: tuple[RoleMetadata, ...],
    member_subscriptions: list[str],
    fragment_registry: FragmentRegistry,
    compose_state: ComposeState,
    diagnostics: list[SkillDiagnostic],
) -> tuple[str, ...]:
    """The member's receivable ``status_instruction`` set, in role order.

    Two-layer gating, one layer per delivery time: a declaration-site
    ``applies_when`` override is a compose-time predicate (session-constant
    facts — provider, AO mode) and is evaluated **here**, shaping the
    receivable set the manifest records; the fragment's own ``applies_when``
    is a serve-time predicate and is deliberately *not* evaluated at compose —
    ``workflow.get_status`` evaluates it per serve against the derived serve
    keys.

    An instruction whose ``attaches_to`` blocks are all absent from the
    member's subscription union warns: its signal line can never render on
    this member's serve, so the datum contract strips it there (the serve
    filters the same way — the warning surfaces the authoring gap).
    """
    member_bare_subscriptions = {
        sub.split(".", 1)[1] if sub.startswith("state_subscription.") else sub
        for sub in member_subscriptions
    }
    merged: list[str] = []
    for role in roles:
        for instruction_id in role.status_instructions:
            fragment = fragment_registry.get(instruction_id)
            if fragment is None:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="unresolved_fragment_id",
                        message=(
                            f"Role '{role.role_id}' status_instructions references "
                            f"unknown fragment '{instruction_id}'."
                        ),
                        path=None,
                        block_id=role.block_id,
                        role_id=role.role_id,
                    )
                )
                continue
            override = role.status_instruction_overrides.get(instruction_id)
            if override is not None:
                passed, override_diagnostics = evaluate_with_diagnostics(
                    override,
                    compose_state,
                    source_path=fragment.path,
                    fragment_id=instruction_id,
                )
                diagnostics.extend(override_diagnostics)
                if not passed:
                    continue
            attaches_to = fragment.metadata.get("attaches_to")
            attachment_ids = (
                [str(item) for item in attaches_to]
                if isinstance(attaches_to, list)
                else []
            )
            if attachment_ids and not (
                set(attachment_ids) & member_bare_subscriptions
            ):
                diagnostics.append(
                    SkillDiagnostic(
                        severity="warning",
                        code="status_instruction_unreachable_attachment",
                        message=(
                            f"Role '{role.role_id}' declares "
                            f"'{instruction_id}', but none of its attaches_to "
                            f"blocks ({', '.join(attachment_ids)}) are in the "
                            "member's subscription set — the instruction can "
                            "never render there."
                        ),
                        path=fragment.path,
                        block_id=role.block_id,
                        role_id=role.role_id,
                    )
                )
            if instruction_id not in merged:
                merged.append(instruction_id)
    return tuple(merged)


def _tools_section_id(section_registry: SectionRegistry) -> str | None:
    for section in section_registry.sections:
        if section.render == "tools":
            return section.id
    return None


def _render_section(
    *,
    section: Section,
    fragment_ids: tuple[str, ...],
    fragment_registry: FragmentRegistry,
    role_id: str,
    compose_state: ComposeState,
    primary_tools: list[str],
    capability_tools: list[tuple[CapabilityMetadata, tuple[str, ...]]],
    overrides: dict[str, list[dict[str, Any]]],
    list_tool_ids: bool = True,
) -> tuple[list[SkillDiagnostic], list[str], list[str]]:
    """Render one section, dispatching on its declared render mode.

    Returns ``(diagnostics, output_lines, extra_tool_ids)``. ``extra_tool_ids``
    is populated only by the ``tools`` render mode (the tool-group ids the
    bundle now references). ``capability_tools`` is consumed only by the
    ``tools`` render mode (the per-capability injected tool lines).
    ``overrides`` maps fragment id to the reference-site ``applies_when``
    alternatives contributed by the role-set's roles: their disjunction ANDs
    with the fragment's own predicate (see :func:`_fragment_passes_predicate`).
    """
    diagnostics: list[SkillDiagnostic] = []
    output: list[str] = []
    extra_tool_ids: list[str] = []
    if section.render == "bullet_list":
        output.extend(
            _render_fragment_section(
                section.display,
                list(fragment_ids),
                fragment_registry,
                role_id,
                diagnostics,
                compose_state,
                overrides,
            )
        )
    elif section.render == "named_bullet_list":
        items = _render_named_bullet_list(
            fragment_ids,
            fragment_registry,
            role_id,
            diagnostics,
            compose_state,
            overrides,
        )
        if items:
            output.append(f"## {section.display}")
            output.append("\n".join(items))
    elif section.render == "tools":
        lines, extra_tool_ids = _render_tools_section(
            fragment_ids,
            primary_tools,
            capability_tools,
            fragment_registry,
            role_id,
            diagnostics,
            compose_state,
            overrides,
            list_tool_ids=list_tool_ids,
        )
        if lines:
            output.append(f"## {section.display}")
            output.append("\n".join(lines))
    elif section.render == "prose":
        # Fragment bodies render verbatim under the heading — the mode for
        # multi-paragraph content a bullet line would mangle.
        bodies = _predicate_passed_bodies(
            fragment_ids,
            fragment_registry,
            role_id,
            diagnostics,
            compose_state,
            overrides,
        )
        if bodies:
            output.append(f"## {section.display}")
            output.append("\n\n".join(bodies))
    return diagnostics, output, extra_tool_ids


def _render_named_bullet_list(
    fragment_ids: tuple[str, ...],
    registry: FragmentRegistry,
    role_id: str,
    diagnostics: list[SkillDiagnostic],
    compose_state: ComposeState,
    overrides: dict[str, list[dict[str, Any]]],
) -> list[str]:
    items: list[str] = []
    for frag_id in fragment_ids:
        fragment = registry.get(frag_id)
        if fragment is None:
            diagnostics.append(_unresolved(frag_id, role_id))
            continue
        if not _fragment_passes_predicate(
            fragment, compose_state, diagnostics, overrides.get(frag_id)
        ):
            continue
        kind_prefix = frag_id.split(".", 1)[0] if "." in frag_id else ""
        bare = _strip_kind_prefix(frag_id, kind_prefix) if kind_prefix else frag_id
        items.append(f"- `{bare}` — {fragment.body.strip()}")
    return items


def _render_tools_section(
    fragment_ids: tuple[str, ...],
    primary_tools: list[str],
    capability_tools: list[tuple[CapabilityMetadata, tuple[str, ...]]],
    registry: FragmentRegistry,
    role_id: str,
    diagnostics: list[SkillDiagnostic],
    compose_state: ComposeState,
    overrides: dict[str, list[dict[str, Any]]],
    *,
    list_tool_ids: bool = True,
) -> tuple[list[str], list[str]]:
    """Render the ``tools`` section: primary tools, injected capability tools,
    then tool groups.

    ``list_tool_ids`` prints the tool ids themselves — the primary list, the
    capability-injected lists, and each group's ``Tools:`` clause. Main
    bundles print them: no harness scopes the main thread's tools, so the
    listing is its only advisory scope. Subagent bundles omit them: every
    harness allowlists a subagent's tools from the composed grant, and the
    group prose carries the guidance. The composed grant (the returned extra
    ids) is the same either way.
    """
    lines: list[str] = []
    extra_tool_ids: list[str] = []
    if primary_tools and list_tool_ids:
        primary = ", ".join(f"`{t}`" for t in primary_tools)
        lines.append(f"Primary tools: {primary}.")
    if capability_tools and list_tool_ids:
        if lines:
            lines.append("")
        for cap, cap_tool_ids in capability_tools:
            tool_id_text = ", ".join(f"`{t}`" for t in cap_tool_ids)
            lines.append(f"- From {cap.display_name}: {tool_id_text}.")
    group_lines: list[str] = []
    for frag_id in fragment_ids:
        fragment = registry.get(frag_id)
        if fragment is None:
            diagnostics.append(_unresolved(frag_id, role_id))
            continue
        if not _fragment_passes_predicate(
            fragment, compose_state, diagnostics, overrides.get(frag_id)
        ):
            continue
        tool_ids = fragment.metadata.get("tool_ids") or []
        group_line = f"- **{fragment.display_name}** — {fragment.body.strip()}"
        if list_tool_ids:
            tool_id_text = ", ".join(f"`{t}`" for t in tool_ids)
            group_line += f" Tools: {tool_id_text}."
        group_lines.append(group_line)
        for tool_id in tool_ids:
            if tool_id not in extra_tool_ids:
                extra_tool_ids.append(str(tool_id))
    if group_lines:
        if lines:
            lines.append("")
        lines.append("Optional tool groups:")
        lines.append("")
        lines.extend(group_lines)
    return lines, extra_tool_ids


def _registry_tool_alias_map() -> dict[str, str]:
    """Alias → canonical tool id, from the MCP registry.

    Lazy import: the registry is the single authority for
    ``capability_tool_name`` aliases, shared with the provider adapters'
    SKILL.md ``allowed-tools`` rendering.
    """
    from ..mcp.server import capability_tool_alias_map  # lazy: avoids an import cycle.

    return capability_tool_alias_map()


def _resolve_capability_tools(
    attached: list[CapabilityMetadata],
    role_id: str,
) -> tuple[list[tuple[CapabilityMetadata, tuple[str, ...]]], list[SkillDiagnostic]]:
    """Resolve each attached capability's ``provides_tools`` to canonical ids.

    ``provides_tools`` is the single channel by which a capability's own tools
    reach attaching roles: the resolved ids join the bundle's composed tool
    list (the subagent allowlist on restrictive harnesses) and render as a
    per-capability line in the Tools section. ``attached`` holds only active
    capabilities, so the injection is active-gated by construction. An alias
    with no registered MCP tool is skipped with a warning.
    """
    resolved: list[tuple[CapabilityMetadata, tuple[str, ...]]] = []
    diagnostics: list[SkillDiagnostic] = []
    alias_map: dict[str, str] | None = None
    for cap in attached:
        aliases = [t for t in cap.provides_tools if not t.startswith("tool_group.")]
        if not aliases:
            continue
        if alias_map is None:
            alias_map = _registry_tool_alias_map()
        ids: list[str] = []
        for alias in aliases:
            tool_id = alias_map.get(alias)
            if tool_id is None:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="warning",
                        code="unresolved_capability_tool",
                        message=(
                            f"Capability '{cap.capability_id}' provides tool alias "
                            f"'{alias}' but no registered MCP tool carries that "
                            "capability_tool_name; omitted from the composed tool list."
                        ),
                        role_id=role_id,
                    )
                )
                continue
            if tool_id not in ids:
                ids.append(tool_id)
        if ids:
            resolved.append((cap, tuple(ids)))
    return resolved, diagnostics


def _select_pointer(cap: CapabilityMetadata, compose_state: ComposeState) -> str:
    """The pointer sentence a bundle renders for ``cap``: the first
    ``pointer_overrides`` entry whose predicate passes against the member's
    compose state (bundle-shape keys included), else the base ``pointer``.
    One selector serves parents and composed children alike."""
    for override in cap.pointer_overrides:
        if evaluate(override.applies_when, compose_state):
            return override.pointer
    return (cap.pointer or "").strip()


def _active_composed_children(
    capability: CapabilityMetadata,
    capabilities_by_id: dict[str, CapabilityMetadata],
    compose_state: ComposeState,
) -> list[CapabilityMetadata]:
    """Resolve a parent's ``composes_capabilities`` to the **active** child metadata.

    A child is included only when it resolves in the library and its
    ``state.<child>_active`` key is not explicitly ``False`` (a confident host-absent).
    An absent key leaves the child in (backward-compatible / no availability derived);
    a probe error fails open (the key is True/absent, never False). Order follows
    the parent's declared ``composes_capabilities``.
    """
    state = _compose_state_mapping(compose_state)
    children: list[CapabilityMetadata] = []
    for child_id in capability.composes_capabilities:
        child = capabilities_by_id.get(child_id)
        if child is None:
            continue  # unresolved — the loader already emitted an error diagnostic.
        if state.get(f"state.{child_id}_active") is False:
            continue  # confident host-absent — omit.
        children.append(child)
    return children


def _build_capability_standalone_bundle(
    *,
    capability: CapabilityMetadata,
    capabilities_by_id: dict[str, CapabilityMetadata],
    provider_capabilities: ProviderCapabilities | None,
    substitution_cache: _SubstitutionCache,
    substitution_declarations: _SubstitutionDeclarations,
    context_tokens: Mapping[str, str],
    compose_state: ComposeState,
    compose_context: ComposeContext,
    substitution_overrides: Mapping[str, str] | None = None,
) -> tuple[InstructionBundle, list[SkillDiagnostic]]:
    children = _active_composed_children(
        capability, capabilities_by_id, compose_state
    )
    sections = [
        f"# Capability: {capability.display_name}",
        capability.body.strip(),
    ]
    # Inject each active child's body as a `## <child>` section into the parent's
    # single rendered skill file. A confidently host-absent child is omitted.
    for child in children:
        sections.append(f"## {child.display_name}")
        sections.append(child.body.strip())
    body = _join_sections(sections)
    bundle_id = f"capability.{capability.capability_id}"
    # Substitution owners = parent ∪ active children, so a child's `{{child:token}}`
    # resolves via that child's own declared callable (a cross-owner duplicate token
    # surfaces as duplicate_substitution_token).
    substitution_owners = [capability, *children]
    capability_tokens, sub_source_diagnostics = _resolve_substitution_sources(
        substitution_owners,
        source_path=None,
        bundle_id=bundle_id,
        cache=substitution_cache,
        compose_context=compose_context,
        overrides=substitution_overrides,
    )
    tokens: dict[str, str] = {"capabilities": capability.display_name}
    tokens.update(context_tokens)
    tokens.update(capability_tokens)
    context = SubstitutionContext(
        tokens=tokens,
        declarations=substitution_declarations,
        attached_capability_ids=tuple(
            owner.capability_id for owner in substitution_owners
        ),
        compose_state=compose_state,
    )
    body, sub_diagnostics = _expand_substitutions(
        body,
        context=context,
        source_path=None,
        bundle_id=bundle_id,
    )
    # Substitutions also expand in skill_summary (scoped frontmatter exception).
    expanded_summary: str | None = None
    summary_diagnostics: list[SkillDiagnostic] = []
    if capability.skill_summary:
        expanded_summary, summary_diagnostics = _expand_substitutions(
            capability.skill_summary,
            context=context,
            source_path=None,
            bundle_id=bundle_id,
        )
    sub_diagnostics = (
        list(sub_source_diagnostics) + list(sub_diagnostics) + list(summary_diagnostics)
    )
    visibility = VisibilityRequest(
        bundle_id=f"capability.{capability.capability_id}",
        full_text_roles=(),
        summary_roles=(),
        tool_groups=(),
        visibility_status=(
            provider_capabilities.skills if provider_capabilities else None
        ),
        notes=tuple(provider_capabilities.notes) if provider_capabilities else (),
    )
    bundle = _make_bundle(
        bundle_id=f"capability.{capability.capability_id}",
        bundle_kind="capability_standalone",
        roles=(),
        title=f"Capability: {capability.display_name}",
        body=body,
        source_block_ids=(capability.block_id,),
        visibility_request=visibility,
        role_id=None,
        capability_id=capability.capability_id,
        pointer_targets=(),
        skill_summary=expanded_summary,
        provides_tools=tuple(
            t for t in capability.provides_tools if not t.startswith("tool_group.")
        ),
    )
    return bundle, sub_diagnostics


def _main_role_set_key(
    role: str, mains: Sequence[StaffMember], *, split_ao: bool
) -> str:
    """The role-set key of the composed main member carrying ``role``.

    ``workflow.get_status`` matches the token by string compare against the
    ``bundle_subscriptions`` keys of the running composition, so the answer has
    to be the key the member's own bundle was emitted under — a main slot
    staffed with roles beyond the AO pair keys on all of them. Reading the
    member is also what keeps the token right when the staffing changes shape.

    With no main carrying the role the token still has to render something, and
    the AO shape names it: the elementary role under split-AO, the merged
    `orchestrator--assistant` under joint-AO (orchestrator leads by
    display_order).
    """
    for member in mains:
        if role in member.roles:
            return member.role_set_key
    return role if split_ao else role_set_key(["orchestrator", "assistant"])


def _skill_prefix(compose_state: ComposeState) -> str:
    """The harness's skill-invocation character (`/` on Claude Code and
    OpenCode 1, `@` on OpenCode 2, `$` on Codex).

    The service overlays ``state.skill_prefix`` from the active adapter's
    ``skill_command_prefix``, which is the one source of truth; a compose that
    carries no prefix reads it off the registered adapter for
    ``state.harness``, and off the default provider's when the harness is unset
    too. Guide and fragment bodies compose once for every harness, so authored
    text that names a skill to invoke takes the character from here rather than
    spelling one.
    """
    state = _compose_state_mapping(compose_state)
    explicit = state.get("state.skill_prefix")
    if isinstance(explicit, str) and explicit:
        return explicit
    from ..providers.registry import provider_adapter_classes
    from ..vocab import PROVIDER

    adapters = provider_adapter_classes()
    harness = str(state.get("state.harness") or "")
    adapter = adapters.get(harness) or adapters.get(PROVIDER.default)
    return str(getattr(adapter, "skill_command_prefix", "") or "")


def _compose_context_tokens(
    compose_state: ComposeState, mains: Sequence[StaffMember]
) -> dict[str, str]:
    """Built-in substitution tokens resolved from compose context.

    Unlike capability/guide ``provides_substitutions`` (zero-arg callables),
    these depend on the project's compose state (e.g. the main staffing). The
    compositor injects them into every bundle's token map under the ``system:``
    namespace, so authored bodies can reference them without declaring a source.

    ``mains`` is the composed staff plan's main members — the role-set-key
    tokens read them (see :func:`_main_role_set_key`) rather than reconstruct a
    key from the AO shape.
    """
    merged_main = _merged_main(compose_state)
    split_ao = not merged_main
    skill_prefix = _skill_prefix(compose_state)
    # The agent a user cold-invokes does not yet know which main it is: the
    # line assigns the role and names the persona skill that carries it. Under
    # joint-AO both roles share one thread and one skill.
    def cold_open(role: str, role_id: str) -> str:
        if merged_main:
            identity = "you are the Assistant-Orchestrator; you occupy both roles in this thread"
            skill = standalone_skill_stem(MAIN_ENTRY_SKILL_ID)
        else:
            identity = f"you are the {role}"
            skill = standalone_skill_stem(role_id)
        return (
            f"If not already in context: {identity}. Invoke "
            f"`{skill_prefix}{skill}` first, then call "
            "`workflow.get_status` before proceeding."
        )

    return {
        "system:cold_open_assistant": cold_open("Assistant", "assistant"),
        "system:cold_open_orchestrator": cold_open("Orchestrator", "orchestrator"),
        "system:skill_prefix": skill_prefix,
        "system:assistant_main_role_set_key": _main_role_set_key(
            "assistant", mains, split_ao=split_ao
        ),
        "system:orchestrator_main_role_set_key": _main_role_set_key(
            "orchestrator", mains, split_ao=split_ao
        ),
        # The installed backend package: where a message or a behaviour an
        # agent is troubleshooting has its source.
        "system:backend_install_dir": backend_install_dir(),
        "system:model_candidates": _model_candidates_token(compose_state),
        "system:staffing_presets": _staffing_presets_token(compose_state),
    }


def _model_candidates_token(compose_state: ComposeState) -> str:
    """The active harness's staffing model candidates, as the config guide
    lists them: backticked ids, comma-separated, each carrying the effort
    levels it takes. Where the harness's levels vary by model the levels
    follow each id — `` `gpt-5.5` (effort: low, medium, high, xhigh) `` —
    otherwise one ``effort levels:`` clause follows the ids. Reads the one
    hand-maintained catalog (`providers/model_catalog.py`); empty when the
    harness is unset or its catalog is (OpenCode keeps none: any
    `provider/model` string is accepted verbatim)."""
    from ..providers.model_catalog import CATALOGS

    harness = str(compose_state.state.get("state.harness") or "")
    catalog = CATALOGS.get(harness) or {}
    candidates = catalog.get("candidates") or ()
    by_model = catalog.get("efforts_by_model") or {}
    efforts = catalog.get("efforts") or ()
    if by_model:
        return ", ".join(
            f"`{model}` (effort: {', '.join(by_model[model])})"
            if by_model.get(model)
            else f"`{model}`"
            for model in candidates
        )
    listed = ", ".join(f"`{model}`" for model in candidates)
    if listed and efforts:
        return f"{listed}; effort levels: {', '.join(efforts)}"
    return listed


def _staffing_presets_token(compose_state: ComposeState) -> str:
    """The active harness's staffing presets as the config guide lists them:
    one line per preset, cheapest first — ``- Economy (`economy`): calculator,
    coder, reviewer on `gpt-6.2-sol` at high; …`` — grouping the roles that
    share an assignment. Reads the catalog (`providers/model_catalog.py`);
    empty when the harness is unset or offers no presets."""
    from ..providers.model_catalog import CATALOGS

    harness = str(compose_state.state.get("state.harness") or "")
    presets = (CATALOGS.get(harness) or {}).get("presets") or ()
    lines: list[str] = []
    for preset in presets:
        groups: dict[tuple[str, str], list[str]] = {}
        for role, fields in dict(preset.get("assignments") or {}).items():
            groups.setdefault((str(fields["model"]), str(fields["effort"])), []).append(role)
        clauses = "; ".join(
            f"{', '.join(roles)} on `{model}` at {effort}"
            for (model, effort), roles in groups.items()
        )
        lines.append(f"- {preset['label']} (`{preset['id']}`): {clauses}")
    return "\n".join(lines)


def backend_install_dir() -> str:
    """The installed ``openphysics`` package directory, as the guides cite it."""
    return str(Path(__file__).resolve().parents[1])


def _skill_reference_tokens(
    guides: Iterable[GuideMetadata],
    capabilities_by_id: Mapping[str, CapabilityMetadata],
    compose_state: ComposeState,
    main_role_ids: Iterable[str] = (),
) -> dict[str, str]:
    """``skill:<id>`` tokens: a provider-correct reference to a standalone skill.

    One token per guide, per separate-file capability and per main role (they
    share the ``openphysics-<id>`` skill-file namespace — a main-slot bundle
    renders as the persona skill named for its role). The rendered form is the
    skill name everywhere a native catalog serves it, plus the on-disk path on
    every harness that has one: Claude Code and Codex, where a subagent reaches
    a skill body through ``Read``, so the address is the working reference
    rather than decoration; and OpenCode, where an agent whose
    ``permission.skill`` rows exclude a skill can still ``read`` the file it is
    pointed at.
    """
    harness = str(compose_state.state.get("state.harness") or "")
    tokens: dict[str, str] = {}
    ids = [guide.guide_id for guide in guides]
    ids.extend(
        cap.capability_id
        for cap in capabilities_by_id.values()
        if cap.render_as_separate_skill_file
    )
    ids.extend(main_role_ids)
    for skill_id in ids:
        stem = standalone_skill_stem(skill_id)
        reference = f"the `{stem}` skill"
        if harness == "claude_code":
            reference += f" (`.claude/skills/{stem}/SKILL.md`)"
        elif harness == "codex":
            reference += f" (`.codex/skills/{stem}/SKILL.md`)"
        elif harness == "opencode":
            reference += f" (`.opencode/skill/{stem}/SKILL.md`)"
        tokens[f"skill:{skill_id}"] = reference
    return tokens


def serve_skill_reference_tokens(library: SourceLibrary, harness: str) -> dict[str, str]:
    """The ``skill:<id>`` token map for the serve path.

    ``status_instruction`` bodies ship through ``workflow.get_status`` rather
    than a composed bundle, so they never pass the compositor's substitution
    pass; this hands the serve the same provider-correct skill references a
    bundle gets, so an instruction names a skill the way its bundle does.
    """
    section_registry = get_builtin_section_registry()
    capabilities_by_id = {
        c.capability_id: c
        for c in library.list_capability_metadata(section_registry=section_registry)
    }
    return _skill_reference_tokens(
        library.list_guide_metadata(),
        capabilities_by_id,
        ComposeState(state={"state.harness": harness}),
        main_role_ids=[
            role.role_id for role in library.list_role_metadata() if role.must_be_main
        ],
    )


def _build_guide_standalone_bundle(
    *,
    guide: GuideMetadata,
    provider_capabilities: ProviderCapabilities | None,
    substitution_cache: _SubstitutionCache,
    substitution_declarations: _SubstitutionDeclarations,
    context_tokens: Mapping[str, str],
    compose_state: ComposeState,
    compose_context: ComposeContext,
    substitution_overrides: Mapping[str, str] | None = None,
) -> tuple[InstructionBundle, list[SkillDiagnostic]]:
    body = guide.body.strip()
    bundle_id = f"guide.{guide.guide_id}"
    guide_tokens, sub_source_diagnostics = _resolve_substitution_sources(
        [guide],
        source_path=None,
        bundle_id=bundle_id,
        cache=substitution_cache,
        compose_context=compose_context,
        overrides=substitution_overrides,
    )
    tokens: dict[str, str] = dict(context_tokens)
    tokens.update(guide_tokens)
    context = SubstitutionContext(
        tokens=tokens,
        declarations=substitution_declarations,
        attached_capability_ids=(),
        compose_state=compose_state,
    )
    body, sub_diagnostics = _expand_substitutions(
        body,
        context=context,
        source_path=None,
        bundle_id=bundle_id,
    )
    expanded_summary, summary_diagnostics = _expand_substitutions(
        guide.skill_summary,
        context=context,
        source_path=None,
        bundle_id=bundle_id,
    )
    sub_diagnostics = (
        list(sub_source_diagnostics) + list(sub_diagnostics) + list(summary_diagnostics)
    )
    visibility = VisibilityRequest(
        bundle_id=bundle_id,
        full_text_roles=(),
        summary_roles=(),
        tool_groups=(),
        visibility_status=(
            provider_capabilities.skills if provider_capabilities else None
        ),
        notes=tuple(provider_capabilities.notes) if provider_capabilities else (),
    )
    bundle = _make_bundle(
        bundle_id=bundle_id,
        bundle_kind="guide_standalone",
        roles=(),
        title=f"Guide: {guide.display_name}",
        body=body,
        source_block_ids=(guide.block_id,),
        visibility_request=visibility,
        role_id=None,
        capability_id=None,
        pointer_targets=(),
        skill_summary=expanded_summary,
        provides_tools=guide.provides_tools,
        guide_id=guide.guide_id,
        readers=guide.readers,
    )
    return bundle, sub_diagnostics


def _fragment_passes_predicate(
    fragment: Fragment,
    compose_state: ComposeState,
    diagnostics: list[SkillDiagnostic],
    override_predicates: Sequence[Mapping[str, Any]] | Mapping[str, Any] | None = None,
) -> bool:
    """Evaluate ``fragment.applies_when`` AND the reference-site alternatives.

    The reference-site override ANDs with the fragment's own ``applies_when``;
    either side rejecting the fragment excludes it from the bundle.

    A key both sides declare is a conjunction over that one key, not an
    override of it: the fragment is included only if the runtime value
    satisfies *both* declared conditions. Merging the two mappings would let a
    reference site widen — even invert — a condition the fragment declared for
    itself, so a colliding key is evaluated as its own conjunct instead.

    ``override_predicates`` may carry SEVERAL alternatives — one per role of a
    composed role-set that references this fragment with its own reference-site
    predicate. They combine as a disjunction: the fragment composes when ANY
    referencing role's predicate passes, because each role independently
    asserted the fragment applies under its own condition. A role referencing
    the fragment bare contributes no alternative and clears the list upstream,
    leaving the fragment's own predicate as the only gate. A single mapping is
    accepted as the one-alternative form.
    """
    own_predicate = fragment.metadata.get("applies_when")
    if own_predicate is not None and not isinstance(own_predicate, Mapping):
        # Malformed own predicate: hand the raw value to the evaluator so it
        # surfaces the ``applies_when_not_mapping`` diagnostic.
        included, pred_diagnostics = evaluate_with_diagnostics(
            own_predicate,
            compose_state,
            source_path=fragment.path,
            fragment_id=fragment.fragment_id,
        )
        diagnostics.extend(pred_diagnostics)
        return included

    if override_predicates is None:
        alternatives: list[Mapping[str, Any]] = []
    elif isinstance(override_predicates, Mapping):
        alternatives = [override_predicates]
    else:
        alternatives = list(override_predicates)

    def _evaluate(predicate: Mapping[str, Any]) -> bool:
        passed, pred_diagnostics = evaluate_with_diagnostics(
            predicate,
            compose_state,
            source_path=fragment.path,
            fragment_id=fragment.fragment_id,
        )
        diagnostics.extend(pred_diagnostics)
        return passed

    if own_predicate is not None and not _evaluate(own_predicate):
        return False
    if not alternatives:
        return True
    # Every alternative is evaluated (not short-circuited) so a malformed or
    # unknown-key predicate still surfaces its diagnostic even when an earlier
    # alternative already passed.
    return any([_evaluate(alternative) for alternative in alternatives])


def _predicate_passed_bodies(
    fragment_ids: Iterable[str],
    registry: FragmentRegistry,
    role_id: str,
    diagnostics: list[SkillDiagnostic],
    compose_state: ComposeState,
    overrides: dict[str, list[dict[str, Any]]] | None = None,
) -> list[str]:
    """The predicate-passed fragment bodies for a section, in order.

    The single source of truth for "which fragments this section renders and
    with what body" — both :func:`_render_fragment_section` (the bundle text)
    and the report-checklist capture on the composed bundle read it, so the
    seeded/enforced checklist cannot diverge from what the bundle shows.
    """
    overrides = overrides or {}
    bodies: list[str] = []
    for frag_id in fragment_ids:
        fragment = registry.get(frag_id)
        if fragment is None:
            diagnostics.append(_unresolved(frag_id, role_id))
            continue
        if not _fragment_passes_predicate(
            fragment, compose_state, diagnostics, overrides.get(frag_id)
        ):
            continue
        bodies.append(fragment.body.strip())
    return bodies


def _render_fragment_section(
    heading: str,
    fragment_ids: list[str],
    registry: FragmentRegistry,
    role_id: str,
    diagnostics: list[SkillDiagnostic],
    compose_state: ComposeState,
    overrides: dict[str, list[dict[str, Any]]] | None = None,
) -> list[str]:
    bodies = _predicate_passed_bodies(
        fragment_ids, registry, role_id, diagnostics, compose_state, overrides
    )
    if not bodies:
        return []
    return [f"## {heading}", "\n".join(f"- {body}" for body in bodies)]


def _strip_kind_prefix(fragment_id: str, kind: str) -> str:
    prefix = f"{kind}."
    if fragment_id.startswith(prefix):
        return fragment_id[len(prefix) :]
    return fragment_id


def _unresolved(fragment_id: str, role_id: str) -> SkillDiagnostic:
    return SkillDiagnostic(
        severity="error",
        code="unresolved_fragment_id",
        message=f"Bundle for role '{role_id}' references unknown fragment '{fragment_id}'.",
        role_id=role_id,
    )


def _extend_unique(target: list[str], additions: tuple[str, ...]) -> None:
    for item in additions:
        if item not in target:
            target.append(item)


# --------------------------------------------------------------- substitutions

# `{{name}}` style placeholder. The escape `{{ {{ }}` is interpreted by the
# substitution machinery as: an unrecognized token that is then re-emitted
# literally as `{{`. We special-case the escape rather than implementing a
# general one to keep error semantics simple — every other `{{...}}` is either
# a known token (expanded) or a hard error.
_ESCAPE_TOKEN = "{{ {{ }}"
_ESCAPE_PLACEHOLDER = "\x00OPENPHYSICS_LITERAL_OPEN_BRACES\x00"


# `{{token}}` regex with optional `:` namespacing (e.g. `mathematica:libraries`).
_SUBSTITUTION_TOKEN_RE = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_:]*)\s*\}\}")


# Opens a body-level conditional block: `{{applies_when: { <predicate> },
# <content>}}`. The predicate is a YAML flow mapping in the same language as
# frontmatter `applies_when`; a passing predicate emits the content verbatim,
# a failing one emits "". Blocks do not nest.
_CONDITIONAL_OPEN_RE = re.compile(r"\{\{\s*applies_when\s*:\s*")
# A run of blank lines a dropped block leaves behind when it stood as its own
# paragraph; collapsed back to one paragraph break.
_BLANK_RUN_RE = re.compile(r"\n{3,}")


def _expand_conditional_blocks(
    body: str,
    *,
    compose_state: ComposeState | None,
    source_path: str | None,
    bundle_id: str,
    bundle_roles: tuple[str, ...] = (),
) -> tuple[str, list[SkillDiagnostic]]:
    """Expand `{{applies_when: {...}, content}}` blocks against compose state.

    Runs before token substitution so a block's content may itself carry
    `{{token}}` placeholders. Predicate semantics, validation, and
    diagnostics are exactly frontmatter ``applies_when``'s (same evaluator);
    a failing or unknown-key predicate replaces the block with the empty
    string. A structurally malformed block is a hard error.

    One key is body-level-only: ``role`` evaluates against the expanding
    bundle's roles (scalar or list; passes when any bundle role matches), so
    a fragment shared across roles can vary a clause by attacher. It is
    handled here — the frontmatter evaluator is compose-global and never
    sees it; remaining keys evaluate only when the role part passed.
    """
    diagnostics: list[SkillDiagnostic] = []
    state = compose_state if compose_state is not None else ComposeState()
    out: list[str] = []
    pos = 0
    while True:
        match = _CONDITIONAL_OPEN_RE.search(body, pos)
        if match is None:
            out.append(body[pos:])
            break
        out.append(body[pos : match.start()])
        cursor = match.end()
        end = len(body)
        error: str | None = None
        predicate: Any = None
        content = ""
        if cursor >= len(body) or body[cursor] != "{":
            error = "expected a '{...}' predicate mapping after 'applies_when:'"
        else:
            depth = 0
            map_end = -1
            for index in range(cursor, len(body)):
                char = body[index]
                if char == "{":
                    depth += 1
                elif char == "}":
                    depth -= 1
                    if depth == 0:
                        map_end = index
                        break
            if map_end < 0:
                error = "unterminated predicate mapping"
            else:
                after = map_end + 1
                while after < len(body) and body[after] in " \t":
                    after += 1
                if after >= len(body) or body[after] != ",":
                    error = "expected ',' between the predicate mapping and the content"
                else:
                    # Find the block's own `}}`, skipping the balanced `{{...}}`
                    # of any tokens the content carries.
                    close = -1
                    inner_depth = 0
                    index = after + 1
                    while index < len(body) - 1:
                        pair = body[index : index + 2]
                        if pair == "{{":
                            inner_depth += 1
                            index += 2
                        elif pair == "}}":
                            if inner_depth == 0:
                                close = index
                                break
                            inner_depth -= 1
                            index += 2
                        else:
                            index += 1
                    if close < 0:
                        error = "unterminated conditional block (missing '}}')"
                    else:
                        content = body[after + 1 : close]
                        end = close + 2
                        try:
                            predicate = yaml.safe_load(body[cursor : map_end + 1])
                        except yaml.YAMLError as exc:
                            error = f"unparseable predicate mapping ({exc})"
        if error is not None:
            diagnostics.append(
                SkillDiagnostic(
                    severity="error",
                    code="conditional_block_malformed",
                    message=f"Conditional block in '{bundle_id}': {error}.",
                    path=source_path,
                    block_id=bundle_id,
                )
            )
            out.append(body[match.start() : end])
            pos = end
            continue
        if isinstance(predicate, dict) and "role" in predicate:
            wanted = predicate["role"]
            wanted_ids = list(wanted) if isinstance(wanted, (list, tuple)) else [wanted]
            if not any(role in bundle_roles for role in wanted_ids):
                pos = end
                continue
            predicate = {key: value for key, value in predicate.items() if key != "role"}
            if not predicate:
                out.append(content)
                pos = end
                continue
        passed, predicate_diagnostics = evaluate_with_diagnostics(
            predicate,
            state,
            source_path=source_path,
            fragment_id=bundle_id,
        )
        diagnostics.extend(predicate_diagnostics)
        if passed:
            out.append(content)
        pos = end
    return _BLANK_RUN_RE.sub("\n\n", "".join(out)), diagnostics


@dataclass(frozen=True, slots=True)
class SubstitutionContext:
    """Per-bundle substitution context.

    Built-in tokens (e.g. ``capabilities``) are folded into the same mapping
    as capability-supplied tokens so the substitution pass has a single
    lookup path.
    """

    tokens: Mapping[str, str] = field(default_factory=dict)
    declarations: _SubstitutionDeclarations = field(default_factory=dict)
    attached_capability_ids: tuple[str, ...] = ()
    compose_state: ComposeState | None = None
    # The expanding bundle's role ids — the `role` conditional-block predicate
    # evaluates against these (per-bundle, unlike the compose-global state).
    # Capability and guide bundles carry none, so role-gated blocks drop there.
    bundle_roles: tuple[str, ...] = ()


def _substitution_declarations(
    capabilities: Any,
) -> dict[str, tuple[str, ...]]:
    owners: dict[str, list[str]] = {}
    for capability in capabilities:
        for source in capability.provides_substitutions:
            owners.setdefault(source.token, []).append(capability.capability_id)
    return {
        token: tuple(sorted(set(token_owners)))
        for token, token_owners in owners.items()
    }


def default_format_substitution(value: Any) -> str:
    """Default formatter for capability-supplied substitution sources.

    Capabilities normally provide an explicit ``formatter`` dotted path;
    this is the safety-net path when one is not declared.
    """
    if isinstance(value, str):
        return value
    return repr(value)


def _resolve_dotted(dotted: str) -> Any:
    module_path, _, attr = dotted.rpartition(".")
    if not module_path or not attr:
        raise ValueError(f"Malformed dotted import path: {dotted!r}")
    module = importlib.import_module(module_path)
    target = module
    for part in attr.split("."):
        target = getattr(target, part)
    return target


def _resolve_substitution_sources(
    owners: list[Any] | tuple[Any, ...],
    *,
    source_path: str | None,
    bundle_id: str,
    cache: _SubstitutionCache | None = None,
    compose_context: ComposeContext | None = None,
    overrides: Mapping[str, str] | None = None,
) -> tuple[dict[str, str], list[SkillDiagnostic]]:
    """Compute the token → formatted-string mapping for a bundle.

    Walks the substitution-providing owners (capabilities or guides), dedupes
    (cross-owner collisions are hard errors), invokes each ``source_callable``
    once, and runs the result through the declared formatter (or
    ``default_format_substitution``). A callable that declares a one-argument
    signature receives the :class:`ComposeContext` (project paths/settings), so
    its token can read project config; zero-arg callables are called with no
    args. A context-aware value keys per project so two scoped projects never
    share a stale value. Runtime errors are recorded as diagnostics and the
    offending token is omitted, so any reference site downstream surfaces as
    ``unknown_substitution_token`` and the failure becomes visible.

    A token listed in ``overrides`` takes the supplied value directly: its
    ``source_callable`` is never imported and never invoked, and no cache entry
    is written for it. That is what lets a caller compose the library with zero
    host probes.
    """
    diagnostics: list[SkillDiagnostic] = []
    resolved: dict[str, str] = {}
    seen_owner: dict[str, str] = {}
    cache = cache if cache is not None else {}
    context = compose_context if compose_context is not None else ComposeContext()

    for owner in owners:
        owner_id = getattr(owner, "capability_id", None) or getattr(
            owner, "guide_id", ""
        )
        for source in owner.provides_substitutions:
            token = source.token
            if token in seen_owner and seen_owner[token] != owner_id:
                diagnostics.append(
                    SkillDiagnostic(
                        severity="error",
                        code="duplicate_substitution_token",
                        message=(
                            f"Owners '{seen_owner[token]}' and "
                            f"'{owner_id}' both register substitution "
                            f"token '{token}'."
                        ),
                        path=source_path,
                        block_id=bundle_id,
                    )
                )
                continue
            seen_owner[token] = owner_id
            if overrides is not None and token in overrides:
                resolved[token] = overrides[token]
                continue
            base_key = f"{source.source_callable}|{source.formatter or ''}"
            try:
                callable_obj = _resolve_dotted(source.source_callable)
            except Exception as exc:  # dotted-import failure
                error = repr(exc)
                cache[base_key] = _SubstitutionCacheValue(error=error)
                diagnostics.append(
                    _substitution_source_error(
                        token=token,
                        capability_id=owner_id,
                        error=error,
                        source_path=source_path,
                        bundle_id=bundle_id,
                    )
                )
                continue
            # A context-aware value depends on the project, so its cache key
            # carries the project discriminator; a zero-arg value is
            # project-independent and keeps the plain key.
            context_aware = _accepts_compose_context(callable_obj)
            cache_key = (
                f"{base_key}|{context.project_key}" if context_aware else base_key
            )
            if cache_key in cache:
                cached = cache[cache_key]
                if cached.error is not None:
                    diagnostics.append(
                        _substitution_source_error(
                            token=token,
                            capability_id=owner_id,
                            error=cached.error,
                            source_path=source_path,
                            bundle_id=bundle_id,
                        )
                    )
                else:
                    resolved[token] = cached.value or ""
                continue
            try:
                value = callable_obj(context) if context_aware else callable_obj()
                if source.formatter is not None:
                    formatter_obj = _resolve_dotted(source.formatter)
                    formatted = formatter_obj(value)
                else:
                    formatted = default_format_substitution(value)
                if not isinstance(formatted, str):
                    formatted = str(formatted)
            except Exception as exc:  # source / formatter failure
                error = repr(exc)
                cache[cache_key] = _SubstitutionCacheValue(error=error)
                diagnostics.append(
                    _substitution_source_error(
                        token=token,
                        capability_id=owner_id,
                        error=error,
                        source_path=source_path,
                        bundle_id=bundle_id,
                    )
                )
                continue
            cache[cache_key] = _SubstitutionCacheValue(value=formatted)
            resolved[token] = formatted

    return resolved, diagnostics


def _substitution_source_error(
    *,
    token: str,
    capability_id: str,
    error: str,
    source_path: str | None,
    bundle_id: str,
) -> SkillDiagnostic:
    return SkillDiagnostic(
        severity="error",
        code="substitution_source_error",
        message=(
            f"Substitution source for token '{token}' (capability "
            f"'{capability_id}') raised: {error}"
        ),
        path=source_path,
        block_id=bundle_id,
    )


def _expand_substitutions(
    body: str,
    *,
    context: SubstitutionContext,
    source_path: str | None,
    bundle_id: str,
) -> tuple[str, list[SkillDiagnostic]]:
    """Expand `{{...}}` placeholders in ``body`` against ``context``.

    Unknown tokens produce a hard error (composition fails). The literal
    sequence ``{{ {{ }}`` escapes to ``{{`` so authors can write a literal
    open-brace pair when needed.
    """
    diagnostics: list[SkillDiagnostic] = []
    if _ESCAPE_TOKEN in body:
        body = body.replace(_ESCAPE_TOKEN, _ESCAPE_PLACEHOLDER)

    body, conditional_diagnostics = _expand_conditional_blocks(
        body,
        compose_state=context.compose_state,
        source_path=source_path,
        bundle_id=bundle_id,
        bundle_roles=context.bundle_roles,
    )
    diagnostics.extend(conditional_diagnostics)

    def _replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in context.tokens:
            return context.tokens[name]
        diagnostics.append(
            SkillDiagnostic(
                severity="error",
                code="unknown_substitution_token",
                message=_unknown_substitution_message(bundle_id, name, context),
                path=source_path,
                block_id=bundle_id,
            )
        )
        return match.group(0)

    expanded = _SUBSTITUTION_TOKEN_RE.sub(_replace, body)
    expanded = expanded.replace(_ESCAPE_PLACEHOLDER, "{{")
    return expanded, diagnostics


def _unknown_substitution_message(
    bundle_id: str,
    name: str,
    context: SubstitutionContext,
) -> str:
    token_text = f"{{{{{name}}}}}"
    owners = context.declarations.get(name)
    if owners:
        attached = set(context.attached_capability_ids)
        owner_text = _format_quoted_list(owners)
        owner_noun = "capability" if len(owners) == 1 else "capabilities"
        attach_action = (
            f"Add {owner_text} to the role's capability_skills and ensure it is enabled"
            if len(owners) == 1
            else "Add one of those capabilities to the role's capability_skills "
            "and ensure it is enabled"
        )
        if not any(owner in attached for owner in owners):
            return (
                f"Bundle '{bundle_id}' references substitution token "
                f"'{token_text}', which is provided by {owner_noun} "
                f"{owner_text}, but {owner_noun} {'is' if len(owners) == 1 else 'are'} "
                f"not attached to this bundle. {attach_action}, or move/gate "
                "the fragment so it is only "
                "composed into bundles with that capability."
            )
        return (
            f"Bundle '{bundle_id}' references substitution token '{token_text}', "
            f"which is declared by attached {owner_noun} {owner_text} but was "
            "not available after resolving substitution sources. Check earlier "
            "substitution_source_error diagnostics for this token."
        )

    available = ", ".join(f"'{{{{{token}}}}}'" for token in sorted(context.tokens))
    if available:
        return (
            f"Bundle '{bundle_id}' references unknown substitution token "
            f"'{token_text}'. Available tokens in this bundle: {available}."
        )
    return (
        f"Bundle '{bundle_id}' references unknown substitution token "
        f"'{token_text}'."
    )


def _format_quoted_list(values: tuple[str, ...]) -> str:
    quoted = [f"'{value}'" for value in values]
    if len(quoted) == 1:
        return quoted[0]
    if len(quoted) == 2:
        return f"{quoted[0]} and {quoted[1]}"
    return f"{', '.join(quoted[:-1])}, and {quoted[-1]}"


def _join_sections(sections: list[str]) -> str:
    parts = [section.strip() for section in sections if section is not None]
    parts = [p for p in parts if p != ""]
    return "\n\n".join(parts) + "\n"


def _make_bundle(
    *,
    bundle_id: str,
    bundle_kind: BundleKind,
    roles: tuple[str, ...],
    title: str,
    body: str,
    source_block_ids: tuple[str, ...],
    visibility_request: VisibilityRequest,
    role_id: str | None,
    capability_id: str | None,
    pointer_targets: tuple[str, ...],
    member_uid: str | None = None,
    member_name: str | None = None,
    member_slot: Slot | None = None,
    member_model: str | None = None,
    member_effort: str | None = None,
    composed_tool_ids: tuple[str, ...] = (),
    state_subscriptions: tuple[str, ...] = (),
    status_instructions: tuple[str, ...] = (),
    preload_capability_ids: tuple[str, ...] = (),
    report_checklist: dict[str, tuple[str, ...]] | None = None,
    skill_summary: str | None = None,
    provides_tools: tuple[str, ...] = (),
    guide_id: str | None = None,
    readers: tuple[str, ...] = (),
    main_skill_stems: tuple[tuple[str, str], ...] = (),
) -> InstructionBundle:
    word_count = len(body.split())
    content_hash = stable_hash({"bundle_id": bundle_id, "body": body})
    return InstructionBundle(
        bundle_id=bundle_id,
        bundle_kind=bundle_kind,
        roles=roles,
        title=title,
        body=body,
        source_block_ids=source_block_ids,
        visibility_request=visibility_request,
        word_count=word_count,
        content_hash=content_hash,
        role_id=role_id,
        capability_id=capability_id,
        pointer_targets=pointer_targets,
        preload_capability_ids=preload_capability_ids,
        member_uid=member_uid,
        member_name=member_name,
        member_slot=member_slot,
        member_model=member_model,
        member_effort=member_effort,
        composed_tool_ids=composed_tool_ids,
        state_subscriptions=state_subscriptions,
        status_instructions=status_instructions,
        report_checklist=dict(report_checklist or {}),
        skill_summary=skill_summary,
        provides_tools=provides_tools,
        guide_id=guide_id,
        readers=readers,
        main_skill_stems=main_skill_stems,
    )


def _provider_visibility_diagnostics(
    provider_capabilities: ProviderCapabilities | None,
) -> tuple[SkillDiagnostic, ...]:
    if provider_capabilities is None or provider_capabilities.skills not in {
        "advisory_only",
        "unsupported",
    }:
        return ()
    return (
        SkillDiagnostic(
            severity="warning",
            code="provider_skill_visibility_degraded",
            message=(
                "Provider skills visibility is "
                f"{provider_capabilities.skills}; role-scoped instruction "
                "boundaries may be advisory."
            ),
        ),
    )


def _bundle_size_diagnostics(
    bundles: tuple[InstructionBundle, ...],
) -> tuple[SkillDiagnostic, ...]:
    diagnostics: list[SkillDiagnostic] = []
    for bundle in bundles:
        limit = (
            DEFAULT_ROLE_BUNDLE_WORD_WARNING
            if bundle.bundle_kind == "staff"
            else DEFAULT_CAPABILITY_BUNDLE_WORD_WARNING
        )
        if bundle.word_count > limit:
            diagnostics.append(
                SkillDiagnostic(
                    severity="warning",
                    code="bundle_size_warning",
                    message=(
                        f"Bundle '{bundle.bundle_id}' has {bundle.word_count} words, "
                        f"exceeding warning budget {limit}."
                    ),
                    block_id=bundle.bundle_id,
                )
            )
    return tuple(diagnostics)


# ---------------------------------------------------------------------- manifest


def _build_manifest(
    *,
    library: SourceLibrary,
    staff_plan: StaffPlan,
    capabilities: dict[str, Any],
    provider_capabilities: ProviderCapabilities | None,
    bundles: tuple[InstructionBundle, ...],
    diagnostics: tuple[SkillDiagnostic, ...],
) -> BundleManifest:
    source_blocks = tuple(
        {
            "block_id": block.block_id,
            "kind": block.kind,
            "raw_hash": block.raw_hash,
        }
        for block in library.blocks
    )
    source_inputs_hash = stable_hash(source_blocks)
    staffing_snapshot = staff_plan.to_snapshot()
    # Per-emitted-bundle operational-state subscription union, keyed by the
    # bundle's role set. This is the source of truth ``workflow.get_status``
    # reads to resolve a caller's subscriptions. It is per *bundle*, not per
    # config slot: in split-AO one main slot emits one bundle per role (each
    # with its own subscription set), so a caller passing its running role(s)
    # matches the bundle it actually runs as. In joint-AO the merged bundle's
    # set is the union of its roles' subscriptions, with the full form alone
    # where the union holds both forms of one datum.
    bundle_subscriptions = [
        {
            "key": role_set_key(bundle.roles),
            "roles": list(bundle.roles),
            "state_subscriptions": list(bundle.state_subscriptions),
            # The receivable serve-delivered instruction set: the serve
            # path resolves the caller's key to this list, then evaluates each
            # fragment's own predicate against the derived serve keys.
            "status_instructions": list(bundle.status_instructions),
            # The role-set's fully-resolved tool grant (primary + capability +
            # tool_group, deduped, compose order). Carried so the staff roster can
            # advertise each dispatch target's tools to the dispatcher.
            "composed_tool_ids": list(bundle.composed_tool_ids),
            # The bundle's own rendered report-checklist bodies (per section),
            # so a brief's seeded/enforced checklist reads exactly what the agent
            # sees rather than a reimplementation of the section merge.
            "report_checklist": {
                section_id: list(bodies)
                for section_id, bodies in bundle.report_checklist.items()
            },
        }
        for bundle in bundles
        if bundle.bundle_kind == "staff"
    ]
    capability_snapshot = normalize_capability_config(capabilities)
    provider_snapshot = _provider_snapshot(provider_capabilities)
    bundle_hashes = {bundle.bundle_id: bundle.content_hash for bundle in bundles}
    stale_check_hash = stable_hash(
        stale_check_inputs(
            {
                "source_inputs_hash": source_inputs_hash,
                "staffing_snapshot": staffing_snapshot,
                "bundle_subscriptions": bundle_subscriptions,
                "capability_snapshot": capability_snapshot,
                "provider_snapshot": provider_snapshot,
                "bundle_hashes": bundle_hashes,
                "diagnostics": diagnostics,
            }
        )
    )
    return BundleManifest(
        manifest_version=2,
        source_inputs_hash=source_inputs_hash,
        staffing_snapshot=staffing_snapshot,
        bundle_subscriptions=bundle_subscriptions,
        capability_snapshot=capability_snapshot,
        provider_snapshot=provider_snapshot,
        source_blocks=source_blocks,
        bundle_hashes=bundle_hashes,
        diagnostics=diagnostics,
        stale_check_hash=stale_check_hash,
    )


def normalize_capability_config(capabilities: Mapping[str, Any] | None) -> dict[str, Any]:
    """The capability config reduced to its deviation from the install defaults.

    A leaf that is absent and a leaf written at its default value select the
    same composition. Config reads materialize defaults on some paths and not
    others, so a leaf that flips between the two forms would otherwise split the
    compose-time and the readiness-time ``stale_check_hash`` over inputs that
    never changed. Reducing to the deviation makes the two forms one input.
    """
    return deep_diff(dict(capabilities or {}), DEFAULT_CONFIG.get("capabilities") or {})


def stale_check_inputs(composition: Any) -> dict[str, Any]:
    """The input mapping whose digest is ``stale_check_hash``.

    Accepts a live :class:`BundleManifest`, a persisted ``composition`` block,
    or the raw parts, so a stamped manifest and a fresh composition can be
    compared input by input rather than digest against digest.
    """
    if isinstance(composition, Mapping):
        def read(key: str) -> Any:
            return composition.get(key)
    else:
        def read(key: str) -> Any:
            return getattr(composition, key, None)

    return {
        "source_inputs_hash": read("source_inputs_hash"),
        "staffing_snapshot": read("staffing_snapshot"),
        "bundle_subscriptions": read("bundle_subscriptions"),
        "capability_snapshot": read("capability_snapshot"),
        "provider_snapshot": read("provider_snapshot"),
        "bundle_hashes": read("bundle_hashes"),
        "diagnostics": tuple(
            _diagnostic_snapshot(diagnostic)
            for diagnostic in (read("diagnostics") or ())
            if _diagnostic_field(diagnostic, "code") not in _VOLATILE_DIAGNOSTIC_CODES
        ),
    }


def first_differing_input(
    manifest_inputs: Mapping[str, Any],
    current_inputs: Mapping[str, Any],
    *,
    max_value_chars: int = 200,
) -> dict[str, str] | None:
    """The first stale-check input the two sides disagree on, or ``None``.

    Walks in sorted key order and descends into mappings and sequences, so the
    result names a leaf (``capability_snapshot.git.use_global_identity``) rather
    than the branch containing it. Values render as compact JSON, truncated to
    ``max_value_chars``.
    """
    found = _first_difference(manifest_inputs, current_inputs, "")
    if found is None:
        return None
    key, manifest_value, current_value = found
    return {
        "key": key,
        "manifest_value": _render_input_value(manifest_value, max_value_chars),
        "current_value": _render_input_value(current_value, max_value_chars),
    }


_ABSENT = object()


def _first_difference(
    left: Any, right: Any, path: str
) -> tuple[str, Any, Any] | None:
    # A container absent on one side is still descended, so a whole capability
    # block that only one side carries reports the leaf inside it rather than
    # the block.
    if _pair_of(Mapping, left, right):
        for key in sorted(_keys(left) | _keys(right), key=str):
            found = _first_difference(
                _child(left, key),
                _child(right, key),
                f"{path}.{key}" if path else str(key),
            )
            if found is not None:
                return found
    elif _pair_of(Sequence, left, right):
        for index in range(max(_length(left), _length(right))):
            found = _first_difference(
                _child(left, index), _child(right, index), f"{path}[{index}]"
            )
            if found is not None:
                return found
    if left == right:
        return None
    return (path or "<root>", left, right)


def _pair_of(kind: type, left: Any, right: Any) -> bool:
    def matches(value: Any) -> bool:
        return isinstance(value, kind) and not isinstance(value, (str, bytes))

    return (matches(left) or matches(right)) and all(
        matches(value) or value is _ABSENT for value in (left, right)
    )


def _keys(value: Any) -> set[Any]:
    return set(value) if isinstance(value, Mapping) else set()


def _length(value: Any) -> int:
    return len(value) if isinstance(value, Sequence) else 0


def _child(container: Any, key: Any) -> Any:
    if isinstance(container, Mapping):
        return container.get(key, _ABSENT)
    if isinstance(container, Sequence) and isinstance(key, int):
        return container[key] if key < len(container) else _ABSENT
    return _ABSENT


def _render_input_value(value: Any, max_value_chars: int) -> str:
    if value is _ABSENT:
        return "<absent>"
    rendered = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    if len(rendered) > max_value_chars:
        return rendered[:max_value_chars] + "…"
    return rendered


#: Capability fields that stay out of the stale-check hash. The probed version
#: and whether a banner backs it say which patch level is installed, and
#: nothing composed depends on it: the hash carries ``harness_major`` instead,
#: so an OpenCode major change recomposes and a patch upgrade does not rewrite
#: every agent and skill file under a running session.
_UNHASHED_PROVIDER_FIELDS = ("harness_version", "harness_version_verified")


def _provider_snapshot(provider_capabilities: ProviderCapabilities | None) -> dict[str, Any]:
    if provider_capabilities is None:
        return {}
    snapshot = asdict(provider_capabilities)
    for name in _UNHASHED_PROVIDER_FIELDS:
        snapshot.pop(name, None)
    return snapshot


#: The stale-check snapshot of a provider's capabilities, for callers outside
#: the compositor that hash the same view (the stored provider-level hash).
provider_snapshot = _provider_snapshot


def _diagnostic_snapshot(diagnostic: Any) -> dict[str, Any]:
    return {
        name: _diagnostic_field(diagnostic, name)
        for name in ("severity", "code", "message", "path", "block_id", "role_id")
    }


def _diagnostic_field(diagnostic: Any, name: str) -> Any:
    """One diagnostic field from either a :class:`SkillDiagnostic` or the
    persisted dict form of one."""
    if isinstance(diagnostic, Mapping):
        return diagnostic.get(name)
    return getattr(diagnostic, name, None)
