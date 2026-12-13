"""Codex provider adapter."""

from __future__ import annotations

import json
import os
import re
import sys
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

from openphysics.common import (
    ReadyCheck,
    SetupAction,
    stable_hash,
    staff_member_roles,
    standalone_skill_stem,
)
from openphysics.errors import OpenPhysicsError
from openphysics.logging import NullProjectLogger, ProjectLogger
from openphysics.providers.base import (
    AttributionAmbiguity,
    ChangeAttribution,
    HookFiringSurface,
    ObservedDelegationEvent,
    ObservedSession,
    ObservedTurn,
    ProviderAdapter,
    ProviderCapabilities,
    RenderTarget,
    SetupActionResult,
    ToolCallObservation,
    TranscriptMessage,
    TranscriptDiscovery,
    TranscriptSource,
    json_loads_maybe,
    parse_timestamp,
    ParseContinuation,
    read_transcript_lines,
)
from openphysics.providers.model_catalog import (
    CODEX_EFFORT_CANDIDATES,
    CODEX_MODEL_CANDIDATES,
    CODEX_MODEL_EFFORTS,
    CODEX_STAFFING_PRESETS,
)
from openphysics.providers.codex_paths import (
    project_codex_config_path,
    project_codex_dir,
    resolve_codex_paths,
)
from openphysics.providers.codex_events import MessageMirrors, normalize_record
from openphysics.providers.codex_rollouts import (
    RolloutHistoryError,
    RolloutSegment,
    logical_lines,
    open_rollout,
    plain_name,
    read_header,
    read_segment,
    resolve_history,
    rollout_identity,
    rollout_paths,
    session_thread_id,
)
from openphysics.providers import codex_toml
from openphysics.providers.codex_global_config import (
    ensure_project_root_markers,
    load_project_root_markers,
    project_root_markers_edit,
)
from openphysics.providers._attribution import (
    CHANGE_ATTRIBUTION_WINDOW_SECONDS,
    CHANGE_WRITE_TOOL_IDS,
    CandidateIndex,
)
from openphysics.providers import _harness_files, _retire
from openphysics.providers._frontmatter import yaml_scalar
from openphysics.providers._pointers import (
    non_reader_guide_stems,
    pointer_reference,
    pointer_skill_paths,
    substitute_pointers,
)
from openphysics.providers.root_guidance import (
    ROOT_GUIDANCE_DIFFERS_NOT_WRITABLE,
    ROOT_GUIDANCE_INSTALL_BY_HAND,
    ROOT_GUIDANCE_NOT_WRITABLE,
    extract_managed_guidance,
    guidance_write_refusal,
    read_previous_staged_body,
    write_managed_guidance,
)
from openphysics.providers.codex_hooks_settings import (
    advisory_hooks_registered as _advisory_hooks_registered,
    ensure_codex_hooks_settings as _ensure_codex_hooks_settings,
    hooks_edit as _hooks_edit,
    hooks_trust_breakdown as _hooks_trust_breakdown,
    hooks_trust_state as _hooks_trust_state,
    legacy_hook_launches as _legacy_hook_launches,
    pre_call_hook_registered as _pre_call_hook_registered,
    register_codex_hooks as _register_codex_hooks,
)
from openphysics.providers._module_launch import legacy_mcp_args


_USER_ORIGINATORS = {"codex_vscode", "codex_cli", "codex_chatgpt"}

# Keys whose VALUE names a target, on either side of the match the attribution
# matcher scores: a transcript call's arguments (``label``, a paper's
# ``identifiers``, …) and a ``change_log`` row's own columns
# (``node_label_snapshot``, ``target_label_snapshot`` — the latter carrying the
# paper key on every ``target_kind='paper'`` row).
_LABEL_KEYS = {
    "label",
    "labels",
    "node_label",
    "node_labels",
    "node_label_snapshot",
    "target_label",
    "target_labels",
    "target_label_snapshot",
    "draft_handle",
    "draft_handles",
    "depends_on",
    "targets",
    "identifier",
    "identifiers",
    "paper_key",
}

_UPPER_LABEL_RE = re.compile(r"^[A-Z][A-Z0-9_:.-]*$")
_TRANSCRIPT_ENCODING = "utf-8"
_TRANSCRIPT_HEADER_MAX_BYTES = 1024 * 1024
_TRANSCRIPT_HEADER_MAX_LINES = 100

#: The remedy for a refused edit of a Codex config that carries a hand edit;
#: ``{edits}`` is the edit.
_HAND_EDIT_REMEDY = (
    "OpenPhysics could not update its own entries in {path}. {edits} Then start "
    "a new Codex session."
)

#: The remedy for a refused edit that only a repair of the file lifts, by the
#: file it concerns (``project`` or ``global``) and by whether the 'Fix MCP
#: Routing' action is offered (it is not in the authoring checkout).
_REPAIR_REMEDIES: dict[tuple[str, bool], str] = {
    ("project", False): "Repair {path} (or move it aside), then run 'Fix MCP Routing'.",
    ("global", False): "Repair {path}, then run 'Fix MCP Routing'.",
    ("global", True): "Repair {path}; the next skill compose registers the hooks.",
    ("project", True): (
        "Repair {path} (or move it aside); the next skill compose writes it again."
    ),
}


#: The root guidance row for an ``AGENTS.md`` that is not UTF-8; ``{target}``
#: is the file's name.
_ROOT_GUIDANCE_UNDECODABLE = (
    "{target} cannot be read as UTF-8, so whether it holds the OpenPhysics "
    "guidance block cannot be told; the next compose leaves it untouched."
)


#: A row over a path it cannot inspect, where the row has no state of its own
#: for one; ``{reason}`` is the operating system's.
_NOT_INSPECTED = "{path} could not be inspected ({reason})."


def _not_inspected_row(row_id: str, label: str, path: Path, error: OSError) -> ReadyCheck:
    """The row over ``path``, which could not be inspected for ``error``."""
    return ReadyCheck(
        id=row_id,
        label=label,
        status="unknown",
        message=_NOT_INSPECTED.format(path=path, reason=error.strerror or error),
    )


def _hand_edit_remedy(path: Path, edits: str) -> str:
    """The hand-edit remedy for ``path``. A hand edit of several lines stands
    on lines of its own, between the remedy's two sentences."""
    if "\n" not in edits:
        return _HAND_EDIT_REMEDY.format(path=path, edits=edits)
    opening, closing = _HAND_EDIT_REMEDY.split(" {edits} ")
    return f"{opening.format(path=path)}\n{edits}\n{closing}"


#: The refusals no edit of a person's lifts and no repair of the file either:
#: the edit OpenPhysics meant does not read back, or a value of its own would
#: put a line of more dots into the file than its reader takes. A row shows
#: neither an action nor a remedy for them.
_UNREMEDIED_REASONS = frozenset({"readback", "edit_too_long"})

#: The refusals whose message begins with a word rather than the path it
#: names, and so takes a capital at the start of a sentence.
_WORD_FIRST_REASONS = frozenset({"readback", "edit_too_large", "edit_too_long"})


def _offers_action(refusal: codex_toml.CodexTomlRefused) -> bool:
    """Whether a row whose edit met ``refusal`` keeps its action: only where
    the remedy is the repair of the file, which the action then completes. A
    hand edit is made in the action's place, and a ``readback`` or an
    ``edit_too_long`` meets the same end on every run."""
    return refusal.hand_edit is None and refusal.reason not in _UNREMEDIED_REASONS


def _resolved_root(value: str) -> Path | None:
    """A project root an entry names, expanded and resolved; ``None`` for one
    that cannot be resolved (a NUL in it or a symlink loop)."""
    from openphysics.project import resolve_project_root_path

    try:
        return resolve_project_root_path(value)
    except (OSError, ValueError, RuntimeError):
        return None


def _sentence(refusal: codex_toml.CodexTomlRefused) -> str:
    """A refusal's message as the start of a sentence. Every message begins
    with the path it names, written as it is given, but a ``readback``'s and
    the two that begin "the edit would" (``edit_too_large``,
    ``edit_too_long``), which begin with a word and take a capital."""
    text = str(refusal)
    if refusal.reason not in _WORD_FIRST_REASONS:
        return text
    return text[:1].upper() + text[1:]


@dataclass
class _CodexParseContinuation(ParseContinuation):
    message_mirrors: MessageMirrors = field(default_factory=MessageMirrors)


def _safe_target_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("_") or "bundle"


def _is_main_staff_bundle(bundle: Any) -> bool:
    """A staff bundle whose member sits in the main slot — the composed
    persona, rendered as the skills the main thread invokes."""
    return (
        getattr(bundle, "bundle_kind", None) == "staff"
        and getattr(bundle, "member_slot", None) == "main"
    )


def _is_subagent_staff_bundle(bundle: Any) -> bool:
    """A staff bundle whose member sits in the subagent slot.

    Subagent role bundles are the contract-bound adapter outputs that live
    under ``.openphysics/agents/<harness>/<name>.md``; main and capability
    bundles use different homes.
    """
    return (
        getattr(bundle, "bundle_kind", None) == "staff"
        and getattr(bundle, "member_slot", None) == "subagent"
    )


def _codex_file_name(bundle: Any) -> str:
    """File name for a bundle under codex's skills/ directory.

    Staff bundles → ``<member_name>.md`` (e.g. ``openphysics-calculator--curator.md``)
    when the bundle carries a member name (v2 staffing); falls back to
    ``<role_id>.md`` for legacy bundles. Standalone capability bundles →
    ``<capability_id>.md``.
    """
    member_name = getattr(bundle, "member_name", None)
    if member_name:
        return f"{_safe_target_name(member_name)}.md"
    role_id = getattr(bundle, "role_id", None)
    capability_id = getattr(bundle, "capability_id", None)
    if role_id:
        return f"{_safe_target_name(role_id)}.md"
    if capability_id:
        return f"{_safe_target_name(capability_id)}.md"
    return f"{_safe_target_name(str(bundle.bundle_id))}.md"


def _codex_skill_stem(bundle: Any) -> str:
    """Discovery directory name for a capability/guide skill: ``openphysics-<id>``.

    Mirrors the Claude Code stem (``_capability_skill_name``) so a skill keeps the
    same id across providers."""
    if getattr(bundle, "bundle_kind", None) == "guide_standalone":
        standalone_id = getattr(bundle, "guide_id", None)
    else:
        standalone_id = getattr(bundle, "capability_id", None)
    standalone_id = standalone_id or _safe_target_name(str(bundle.bundle_id))
    return standalone_skill_stem(standalone_id)


def _format_codex_skill_md(*, name: str, description: str, body: str) -> str:
    """Render a Codex ``SKILL.md``: YAML frontmatter (required ``description``,
    optional ``name``) followed by the body. No ``allowed-tools``
    key — Codex scopes tool visibility at the agent layer (``enabled_tools``),
    not per skill."""
    return (
        "---\n"
        f"name: {yaml_scalar(name)}\n"
        f"description: {yaml_scalar(description)}\n"
        "---\n\n"
        f"{body.strip()}\n"
    )


@dataclass(frozen=True, slots=True)
class StandaloneSkillRender:
    """One capability/guide standalone rendered to its final SKILL.md bytes."""

    stem: str
    content: str


def render_standalone_skill(
    bundle: Any,
    *,
    pointer_paths: Mapping[str, Path] | None = None,
) -> StandaloneSkillRender:
    """Turn a ``capability_standalone`` / ``guide_standalone`` bundle into the
    exact bytes :meth:`CodexAdapter.render_skill_artifacts` writes for it.

    The write loop calls this rather than formatting inline, so there is one
    render path: the drift guard can format a bundle composed with substitution
    sentinels and get a template of the very bytes the writer produces.
    """
    stem = _codex_skill_stem(bundle)
    body = _substitute_codex_pointers(bundle, pointer_paths or {})
    description = getattr(bundle, "skill_summary", None) or str(bundle.title)
    return StandaloneSkillRender(
        stem=stem,
        content=_format_codex_skill_md(name=stem, description=description, body=body),
    )


def _toml_basic_multiline(value: str) -> str:
    """Encode arbitrary text as a TOML multi-line basic string. Every backslash
    and quote is escaped, so no run of three quotes can prematurely close the
    delimiter; Codex decodes it back to the original text."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"""\n{escaped}\n"""'


def _codex_agent_description(bundle: Any, role_summaries: dict[str, Any] | None) -> str:
    """Concise description for the spawn_agent ``agent_type`` enumeration.

    Prefers the composed delegation summaries (when the live compose passes them);
    falls back to the bundle title so the regen path stays self-contained."""
    role_ids = tuple(getattr(bundle, "roles", ()) or ())
    summaries: list[str] = []
    if role_summaries:
        for rid in role_ids:
            meta = role_summaries.get(rid, {})
            if isinstance(meta, dict):
                ds = meta.get("delegation_summary")
                if isinstance(ds, str) and ds:
                    summaries.append(ds)
    if summaries:
        return "; ".join(summaries)
    return str(getattr(bundle, "title", None) or (role_ids[0] if role_ids else "OpenPhysics agent"))


#: The keys OpenPhysics owns in the ``[mcp_servers.openphysics]`` entry: every
#: key :func:`_openphysics_mcp_entry_values` can write. A compose sets or
#: removes these and leaves every other key a person put in the project entry
#: as it stands.
_OPENPHYSICS_MCP_ENTRY_KEYS = ("command", "args", "default_tools_approval_mode")


def _openphysics_mcp_entry_values(
    *, command: str, args: list[str], auto_whitelist: bool
) -> dict[str, Any]:
    """The ``[mcp_servers.openphysics]`` entry's values, in their order — the
    single source shared by the project config entry and the per-role agent
    files, so the two cannot drift. ``default_tools_approval_mode = "approve"``
    short-circuits Codex's per-call MCP approval for every tool from this
    server (codex-mcp ``mcp_permission_prompt_is_auto_approved``), independent
    of the global ``approval_policy``; omitted (Codex default ``auto``) when the
    user declines the consent, so calls then follow the session policy. Each
    key is one of :data:`_OPENPHYSICS_MCP_ENTRY_KEYS`, so a key left out is one
    a compose takes out of the project entry."""
    entry: dict[str, Any] = {"command": command, "args": list(args)}
    if auto_whitelist:
        entry["default_tools_approval_mode"] = "approve"
    return entry


def _openphysics_mcp_entry_fields(
    *, command: str, args: list[str], auto_whitelist: bool
) -> list[str]:
    """Field lines of an ``[mcp_servers.openphysics]`` entry: the lines the
    Codex TOML editor renders for :func:`_openphysics_mcp_entry_values`, after
    the table's header."""
    entry = _openphysics_mcp_entry_values(
        command=command, args=args, auto_whitelist=auto_whitelist
    )
    return codex_toml.render_entry(entry).splitlines()[1:]


# The staffing dropdown candidates — model slugs and the reasoning levels
# each takes — live in the shared catalog module
# (`openphysics.providers.model_catalog`).


def _resolve_model(model: str | None) -> str | None:
    """Render an OpenPhysics staffing model value as the Codex agent-file
    ``model`` value.

    Empty is the panel's default choice: the key is omitted and the role
    inherits the dispatching session's model. Anything else passes through
    verbatim — a Codex model id is its slug (``gpt-6-astra``), there is no
    alias vocabulary to normalize, and Codex resolves the slug itself when the
    agent is spawned, so the staffing panel's free-text promise holds without
    this adapter keeping a complete model list.
    """
    return model or None


def _render_codex_agent_toml(
    *,
    name: str,
    description: str,
    developer_instructions: str,
    model: str | None,
    effort: str | None,
    enabled_tools: list[str],
    mcp_command: str,
    mcp_args: list[str],
    auto_whitelist: bool,
    disabled_skills: list[str] | None = None,
) -> str:
    """Render a standalone Codex custom-agent file (``RawAgentRoleFileToml``:
    ``name`` / ``description`` plus a flattened ``ConfigToml`` —
    ``core/src/config/agent_roles.rs``, pinned codex-cli 0.144.6 /
    0.145.0-alpha.27; the flatten is what makes ``developer_instructions``,
    ``model``, ``model_reasoning_effort``, and ``mcp_servers`` legal in an
    agent file; codex-cli 0.144.6 deserializes a role file carrying ``model``
    under ``deny_unknown_fields``). ``model`` and ``model_reasoning_effort``
    are written only when set; an unset one is omitted and the role inherits
    that dimension from the Codex session.

    The ``[mcp_servers.openphysics]`` entry is transport-complete: Codex
    deserializes each role-file ``mcp_servers`` entry as a full
    ``McpServerConfig`` and validates its transport at role-file parse time, so
    an entry without ``command``/``url`` fails as ``invalid transport`` and the
    whole role file is dropped at session start. The transport fields mirror
    the project's own ``[mcp_servers.openphysics]`` entry
    (``_openphysics_mcp_entry_fields``); ``enabled_tools`` is the per-role
    visibility gate: only these openphysics MCP tools are
    registered for the spawned subagent.

    Every quoted string is written through the Codex TOML editor's string
    writer (:func:`~openphysics.providers.codex_toml.toml_string`), so a
    character above U+FFFF in authored text reads back as itself."""
    lines = [
        f"name = {codex_toml.toml_string(name)}",
        f"description = {codex_toml.toml_string(description)}",
    ]
    if model:
        # Verbatim: the value is a Codex model slug, resolved by Codex when the
        # agent is spawned (``_resolve_model``).
        lines.append(f"model = {codex_toml.toml_string(model)}")
    if effort:
        # ReasoningEffort accepts the known levels and falls back to Custom(str)
        # for anything else, so a lowercased value never breaks deserialization.
        lines.append(
            f"model_reasoning_effort = {codex_toml.toml_string(str(effort).lower())}"
        )
    lines.append(f"developer_instructions = {_toml_basic_multiline(developer_instructions)}")
    # Reader-set curation, harness-consistency half: subtract our guides this
    # role does not read from its native catalog. Role-file skills.config is
    # reduce-only upstream (agent/role.rs retains enabled=false entries), so
    # these rows can only hide; user-authored skills are never named here. On
    # a Codex predating role-file skills.config the rows are ignored — the
    # role sees more skills, nothing breaks.
    for stem in disabled_skills or []:
        lines.append("")
        lines.append("[[skills.config]]")
        lines.append(f"name = {codex_toml.toml_string(stem)}")
        lines.append("enabled = false")
    lines.append("")
    lines.append("[mcp_servers.openphysics]")
    lines.extend(
        _openphysics_mcp_entry_fields(
            command=mcp_command, args=mcp_args, auto_whitelist=auto_whitelist
        )
    )
    enabled = ", ".join(codex_toml.toml_string(tool) for tool in enabled_tools)
    lines.append(f"enabled_tools = [{enabled}]")
    return "\n".join(lines) + "\n"


#: The roots a Codex pointer reference is cut back to: the skill's discovery
#: path under `<project>/.codex/skills/<stem>/SKILL.md`, falling back to the
#: `.openphysics/` staging marker for anything rendered outside that tree.
_CODEX_POINTER_MARKERS = (".codex/", ".openphysics/")


def _substitute_codex_pointers(
    bundle: Any,
    pointer_paths: Mapping[str, Path],
) -> str:
    """Replace ``<!-- pointer-target:<id> -->`` markers with codex reference text."""
    return substitute_pointers(
        str(bundle.body),
        lambda pointer_id: pointer_reference(
            pointer_paths, pointer_id, _CODEX_POINTER_MARKERS
        ),
    )


def _render_codex_agents_md(canon_body: str) -> str:
    """Render AGENTS.md from the composed ``canon.root`` body.

    Codex loads AGENTS.md raw at session start and resolves no ``@``-include, so
    this body is what goes inside the managed block in ``<root>/AGENTS.md``.
    The body is the flat, predicate-expanded canon body (inherited by every agent).
    Role-specific bodies live in each subagent's own definition; the main
    agent's persona is delivered as its own skill, not here. Kept
    compact, well under Codex's 32 KiB ``project_doc_max_bytes`` budget.
    """
    body = canon_body.strip()
    return (body + "\n") if body else ""


@dataclass(slots=True)
class _ScoredCandidate:
    score: float
    call: ToolCallObservation
    session: ObservedSession
    labels: list[str]
    time_delta_seconds: float | None


@dataclass(slots=True)
class _TranscriptHeaderCacheEntry:
    identity: tuple[int | None, int | None, int, int]
    source: TranscriptSource


class CodexAdapter(ProviderAdapter):
    provider_name = "codex"
    provider_display_name = "Codex"
    skill_command_prefix = "$"
    fix_mcp_routing_action_id = "fix_mcp_routing"
    # Readiness rows surface the MCP transport choice so the
    # capability-matrix backstop is observable. Stdio gives per-subagent process
    # isolation as a redundant guarantee on top of Layer 1; HTTP leaves
    # Layer 1 carrying the full load with no isolation backstop.
    mcp_transport_check_id = "mcp_transport"

    def __init__(self, codex_home: Path | None = None, logger: ProjectLogger | None = None) -> None:
        self.codex_paths = resolve_codex_paths(codex_home=codex_home)
        self.codex_home = self.codex_paths.home
        self.logger = logger
        self._transcript_header_cache: dict[Path, _TranscriptHeaderCacheEntry] = {}
        #: Per transcript, the state the last incremental parse ended in.
        self._continuations: dict[Path, _CodexParseContinuation] = {}
        self._rollout_parse_identity: dict[Path, tuple[int, int]] = {}
        self._subagent_history_boundaries: dict[Path, int | None] = {}

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            skill_command_prefix=self.skill_command_prefix,
            skills="exact",
            native_delegation="approximate",
            transcript_observation="exact",
            parallel_dispatch=True,
            context_policies={
                "fresh": "advisory_only",
                "inherit_minimal": "approximate",
                "inherit_full": "approximate",
                "resume_existing": "advisory_only",
            },
            notes=[
                "Codex is treated as single-workspace-at-a-time for MCP routing.",
                "Role-scoped guide visibility: each custom-agent TOML carries reduce-only "
                "[[skills.config]] disables for our guides outside the role's reader "
                "set (honored by codex-rs agent/role.rs since 2026-03; ignored — "
                "harmlessly — by older builds). User-authored skills are never named.",
            ],
            model_candidates=list(CODEX_MODEL_CANDIDATES),
            effort_candidates=list(CODEX_EFFORT_CANDIDATES),
            effort_candidates_by_model={
                model: list(levels) for model, levels in CODEX_MODEL_EFFORTS.items()
            },
            staffing_presets=[
                {
                    "id": preset["id"],
                    "label": preset["label"],
                    "description": preset["description"],
                    "assignments": {
                        role: dict(fields)
                        for role, fields in dict(preset["assignments"]).items()  # type: ignore[call-overload]
                    },
                }
                for preset in CODEX_STAFFING_PRESETS
            ],
        )

    def resolve_model_effort(self, staff: Any) -> dict[str, Any]:
        """Resolve per-staff-member model/effort settings.

        For subagent staff, model and effort are ``exact``: both are written
        into the role's custom-agent file (``model`` /
        ``model_reasoning_effort``), which Codex reads when it spawns the
        agent. For the main staff member both are ``advisory_only`` — the user
        picks them when starting the Codex session.

        Tolerates the legacy role-keyed shape for forward compatibility with
        any caller that hasn't migrated yet.
        """
        result: dict[str, Any] = {}
        if isinstance(staff, list):
            entries = [entry for entry in staff if isinstance(entry, dict)]
        elif isinstance(staff, dict):
            entries = [
                {
                    "uid": role_id,
                    "slot": "subagent"
                    if (config or {}).get("assignment") == "subagent"
                    else "main",
                    "model": (config or {}).get("model"),
                    "effort": (config or {}).get("effort"),
                    "roles": [role_id],
                }
                for role_id, config in sorted(staff.items())
            ]
        else:
            entries = []
        for entry in entries:
            uid = str(entry.get("uid") or "")
            if not uid:
                continue
            slot = entry.get("slot", "main")
            exact = slot == "subagent"
            result[uid] = {
                "slot": slot,
                "roles": staff_member_roles(entry),
                "model": {
                    "requested": entry.get("model"),
                    "status": "exact" if exact else "advisory_only",
                    "note": (
                        "Model is written verbatim into the Codex custom-agent file's "
                        "model key; Codex resolves the slug when the agent is spawned."
                        if exact
                        else "Model selection is advisory for the main provider session."
                    ),
                },
                "effort": {
                    "requested": entry.get("effort"),
                    "status": "exact" if exact else "advisory_only",
                    "note": (
                        "Effort is written into the Codex custom-agent file's "
                        "model_reasoning_effort key."
                        if exact
                        else "Effort selection is advisory for the main provider session."
                    ),
                },
            }
        return result

    def format_standalone_skill_content(
        self,
        bundle: Any,
        *,
        pointer_paths: Mapping[str, Path] | None = None,
    ) -> str | None:
        if getattr(bundle, "bundle_kind", None) not in (
            "capability_standalone",
            "guide_standalone",
        ):
            return None
        return render_standalone_skill(bundle, pointer_paths=pointer_paths).content

    def render_skill_artifacts(
        self,
        bundle_set: Any,
        paths: Any,
        *,
        staffing: Any = None,
        role_summaries: dict[str, Any] | None = None,
        canon_body: str = "",
    ) -> list[RenderTarget]:
        # Codex bundle layout:
        #   - subagent staff role files → <agents_dir>/codex/<name>.md
        #     (canonical adapter contract).
        #   - capability standalone bundles → <generated_dir>/codex/skills/
        #     (provider-native skills location; not part of the
        #     subagent-definition contract).
        #   - each main staff bundle → the persona skills it renders as, one
        #     per stem the compositor assigned it, beside the capability and
        #     guide standalones.
        agents_dir = paths.agents_dir / "codex"
        agents_dir.mkdir(parents=True, exist_ok=True)
        # Staging/manifest mirror under the generated tree. In a research project
        # the native copy lives at <project>/.codex; in the OpenPhysics authoring
        # checkout it is an inert exact-format preview under .tmp/native/.codex.
        # The latter must never register the implementation repo as a research
        # workspace merely because its bundle renderer was exercised.
        skills_staging_dir = paths.generated_dir / "codex" / "skills"
        skills_staging_dir.mkdir(parents=True, exist_ok=True)
        native_root = paths.provider_native_root
        skills_native_dir = project_codex_dir(native_root) / "skills"
        # Codex-native custom-agent definitions live where the agent loader finds
        # them in a trusted workspace: <project>/.codex/agents/<name>.toml. The
        # provider-independent <agents_dir>/codex/<name>.md
        # stays the contract artifact alongside it.
        agents_native_dir = project_codex_dir(native_root) / "agents"
        # Ingredients for each role file's transport-complete
        # [mcp_servers.openphysics] entry (mirrors the project config entry
        # written below; Codex validates role-file transports at parse time).
        mcp_command, mcp_args, mcp_auto_whitelist = self._openphysics_mcp_entry(paths.root)
        capabilities = self.capabilities()
        targets: list[RenderTarget] = []
        current_agent_files: set[str] = set()
        current_agent_toml_files: set[str] = set()
        current_skill_stems: set[str] = set()
        current_staging_files: set[str] = set()
        # Stems the main personas render under; the bare `openphysics` stem is
        # the merged joint-AO persona under joint-AO and the authored
        # ask-the-user guide under split-AO, so the guide yields it whenever a
        # main bundle claims it.
        # First pass: the skill each pointer target renders to, so bodies can
        # substitute a reference against the path the agent will read.
        pointer_paths = pointer_skill_paths(
            bundle_set, lambda stem: skills_native_dir / stem / "SKILL.md"
        )

        for bundle in bundle_set:
            kind = getattr(bundle, "bundle_kind", None)
            content = _substitute_codex_pointers(bundle, pointer_paths)

            if _is_subagent_staff_bundle(bundle):
                # Provider-independent subagent role file (the canonical adapter
                # contract artifact); the Codex-native custom-agent TOML is
                # rendered alongside it below.
                destination = agents_dir / _codex_file_name(bundle)
                current_agent_files.add(destination.name)
                _harness_files.write_text_or_raise(destination, content)
                targets.append(
                    RenderTarget(
                        target_id=f"codex.skill.{bundle.bundle_id}",
                        artifact_kind="skill_file",
                        bundle_id=bundle.bundle_id,
                        role_target=",".join(bundle.roles) if getattr(bundle, "roles", None) else None,
                        destination=str(destination),
                        format="codex_skill_markdown",
                        write_policy="overwrite",
                        content_hash=stable_hash({"content": content}),
                        visibility_status=capabilities.skills,
                        setup_required=False,
                        readiness_impact="skills",
                        compatibility_notes=list(capabilities.notes),
                    )
                )

                # Codex-native custom agent: <project>/.codex/agents/<name>.toml.
                # ``enabled_tools`` is the per-role visibility gate over the
                # openphysics MCP tools; the values are the
                # MCP-advertised dotted tool ids (``mcp/server.py:174``
                # registers ``name=metadata.tool_id``), used directly — Codex's
                # ToolFilter matches the bare advertised name, no flattening.
                member_name = getattr(bundle, "member_name", None) or _safe_target_name(
                    str(bundle.bundle_id)
                )
                toml_name = f"{_safe_target_name(member_name)}.toml"
                # The per-role [[skills.config]] subtraction on the custom-agent
                # TOML: our guides and persona skills this role is not a reader
                # of. Reduce-only, and it names our own stems alone.
                disabled_skills = non_reader_guide_stems(
                    bundle_set, getattr(bundle, "roles", ()) or ()
                )
                agent_toml = _render_codex_agent_toml(
                    name=member_name,
                    description=_codex_agent_description(bundle, role_summaries),
                    developer_instructions=content,
                    model=_resolve_model(getattr(bundle, "member_model", None)),
                    effort=getattr(bundle, "member_effort", None),
                    enabled_tools=list(getattr(bundle, "composed_tool_ids", ()) or ()),
                    mcp_command=mcp_command,
                    mcp_args=mcp_args,
                    auto_whitelist=mcp_auto_whitelist,
                    disabled_skills=disabled_skills,
                )
                agents_native_dir.mkdir(parents=True, exist_ok=True)
                agent_toml_path = agents_native_dir / toml_name
                current_agent_toml_files.add(toml_name)
                _harness_files.write_text_or_raise(agent_toml_path, agent_toml)
                targets.append(
                    RenderTarget(
                        target_id=f"codex.agent.{bundle.bundle_id}",
                        artifact_kind="codex_custom_agent",
                        bundle_id=bundle.bundle_id,
                        role_target=",".join(bundle.roles) if getattr(bundle, "roles", None) else None,
                        destination=str(agent_toml_path),
                        format="codex_agent_toml",
                        write_policy="overwrite",
                        content_hash=stable_hash({"content": agent_toml}),
                        visibility_status=capabilities.native_delegation,
                        setup_required=False,
                        readiness_impact="adapters",
                        compatibility_notes=[
                            "Codex custom agent at .codex/agents/<name>.toml; appears in "
                            "spawn_agent's agent_type list in a thread started after the "
                            "file exists (trusted workspace; the role list is built at "
                            "thread start).",
                            "model and model_reasoning_effort are written verbatim when "
                            "set (a Codex model slug, e.g. gpt-6-astra; Codex resolves it "
                            "at spawn); unset, the role inherits the Codex session's.",
                            "Codex has no role-level allowlist over the built-in "
                            "plan/shell/apply_patch/view_image tools; enabled_tools scopes "
                            "only the openphysics MCP tools.",
                        ],
                    )
                )
                continue

            if kind in ("capability_standalone", "guide_standalone"):
                # Codex-native skill: <project>/.codex/skills/<stem>/SKILL.md with
                # YAML frontmatter, plus a mirrored staging copy for diffs/manifests.
                # A main-slot persona renders under this stem, so the persona
                # is what the harness discovers there (the compositor decided
                # it; see `InstructionBundle.superseded_by_main`).
                if getattr(bundle, "superseded_by_main", False):
                    continue
                rendered = render_standalone_skill(
                    bundle, pointer_paths=pointer_paths
                )
                stem = rendered.stem
                skill_md = rendered.content
                current_skill_stems.add(stem)
                native_dest = skills_native_dir / stem / "SKILL.md"
                native_dest.parent.mkdir(parents=True, exist_ok=True)
                _harness_files.write_text_or_raise(native_dest, skill_md)
                staging_name = f"{stem}.md"
                current_staging_files.add(staging_name)
                _harness_files.write_text_or_raise(skills_staging_dir / staging_name, skill_md)
                invoker = (
                    "the user invokes this guide"
                    if kind == "guide_standalone"
                    else "agents invoke this skill"
                )
                targets.append(
                    RenderTarget(
                        target_id=f"codex.skill.{bundle.bundle_id}",
                        artifact_kind="skill_file",
                        bundle_id=bundle.bundle_id,
                        role_target=",".join(bundle.roles) if getattr(bundle, "roles", None) else None,
                        destination=str(native_dest),
                        format="codex_skill_markdown",
                        write_policy="overwrite",
                        content_hash=stable_hash({"content": skill_md}),
                        visibility_status=capabilities.skills,
                        setup_required=False,
                        readiness_impact="skills",
                        compatibility_notes=[
                            f"Codex skill at .codex/skills/{stem}/SKILL.md; {invoker} "
                            "on demand by name (discovered when the workspace is trusted).",
                            *capabilities.notes,
                        ],
                    )
                )
                continue

            # Main staff bundle → the persona skills the main thread invokes:
            # one .codex/skills/<stem>/SKILL.md per stem the compositor
            # assigned it (`openphysics-<main role>`, plus the bare
            # `openphysics` entry point for a merged joint-AO persona).
            if _is_main_staff_bundle(bundle):
                for stem, description in getattr(bundle, "main_skill_stems", ()):
                    current_skill_stems.add(stem)
                    skill_md = _format_codex_skill_md(
                        name=stem, description=description, body=content
                    )
                    native_dest = skills_native_dir / stem / "SKILL.md"
                    native_dest.parent.mkdir(parents=True, exist_ok=True)
                    _harness_files.write_text_or_raise(native_dest, skill_md)
                    staging_name = f"{stem}.md"
                    current_staging_files.add(staging_name)
                    _harness_files.write_text_or_raise(
                        skills_staging_dir / staging_name, skill_md
                    )
                    targets.append(
                        RenderTarget(
                            target_id=f"codex.main_skill.{stem}",
                            artifact_kind="main_agent_persona",
                            bundle_id=bundle.bundle_id,
                            role_target=getattr(bundle, "role_id", None),
                            destination=str(native_dest),
                            format="codex_skill_markdown",
                            write_policy="overwrite",
                            content_hash=stable_hash({"content": skill_md}),
                            visibility_status="advisory_only",
                            setup_required=False,
                            readiness_impact="skills",
                            compatibility_notes=[
                                f"Codex skill at .codex/skills/{stem}/SKILL.md; "
                                "the main session invokes it to take its role "
                                "(discovered when the workspace is trusted).",
                            ],
                        )
                    )

        for stale in agents_dir.glob("*.md"):
            if stale.name not in current_agent_files:
                try:
                    stale.unlink()
                except OSError:
                    pass
        # Drop Codex-native agent TOMLs no longer backed by a current subagent.
        # Scoped to the openphysics-* prefix so user-authored .codex/agents files
        # are never touched.
        if _harness_files.kind(agents_native_dir).is_dir:
            current_agents = _harness_files.identities(
                path
                for path in (agents_native_dir / name for name in current_agent_toml_files)
                if _harness_files.is_link(path)
            )
            for stale in agents_native_dir.glob("openphysics-*.toml"):
                if stale.name in current_agent_toml_files:
                    continue
                # A stale name that a current agent file, itself a link, leads
                # to is that file: it stays. A stale link is removed as the
                # link it is, and a stale name hard-linked to a current file
                # is another entry, removed.
                if (
                    not _harness_files.is_link(stale)
                    and _harness_files.identity(stale) in current_agents
                ):
                    continue
                try:
                    stale.unlink()
                except OSError:
                    pass
        for stale in skills_staging_dir.glob("*.md"):
            if stale.name not in current_staging_files:
                try:
                    stale.unlink()
                except OSError:
                    pass
        # Discovery-tree stale cleanup: drop legacy flat files and any
        # openphysics-* skill subdirectory no longer backed by a current bundle.
        if _harness_files.kind(skills_native_dir).is_dir:
            for stale in skills_native_dir.glob("openphysics-*.md"):
                if _harness_files.kind(stale).is_file:
                    try:
                        stale.unlink()
                    except OSError:
                        pass
            # The bare `openphysics` stem is ours too, and is named explicitly
            # rather than by a wider glob, which would reach a user skill whose
            # name merely starts with the product's.
            current_skills = _harness_files.identities(
                path
                for path in (skills_native_dir / stem for stem in current_skill_stems)
                if _harness_files.is_link(path)
            )
            for entry in (
                *skills_native_dir.glob("openphysics-*"),
                skills_native_dir / "openphysics",
            ):
                if entry.name in current_skill_stems:
                    continue
                if _harness_files.is_link(entry):
                    # A stale entry that is itself a link: the link goes, and
                    # nothing in what it leads to is listed or removed.
                    _harness_files.remove_link(entry)
                    continue
                if _harness_files.identity(entry) in current_skills:
                    # A stale name a current entry, itself a link, leads to
                    # is that entry.
                    continue
                if not _harness_files.kind(entry).is_dir:
                    continue
                for child in entry.iterdir():
                    try:
                        child.unlink()
                    except OSError:
                        pass
                try:
                    entry.rmdir()
                except OSError:
                    pass
        # Drop the retired persona artifacts: the main persona is a skill, so
        # nothing writes `.openphysics/generated/main_agent*.md` any more.
        for stale in paths.generated_dir.glob("main_agent*.md"):
            try:
                stale.unlink()
            except OSError:
                pass

        # Per-harness adapter-dir target — emitted on the
        # live path so it does not depend on the thin adapters/ wrapper.
        targets.append(
            RenderTarget(
                target_id="codex.adapter_dir",
                artifact_kind="per_harness_adapter_dir",
                bundle_id=None,
                role_target=None,
                destination=str(agents_dir),
                format="directory",
                write_policy="overwrite",
                content_hash=None,
                visibility_status="approximate",
                setup_required=False,
                readiness_impact="adapters",
                compatibility_notes=[
                    "Per-harness adapter dir for codex: subagent definitions "
                    "render to the location this harness discovers natively."
                ],
            )
        )

        # Per-project MCP routing: write <project>/.codex/config.toml
        # [mcp_servers.openphysics] so each trusted workspace launches its own
        # correctly-routed server, overriding any
        # same-named global entry. This is the project's OWN config file, so —
        # unlike the global ~/.codex/config.toml — the render path asserts the
        # entry on every compose; the edit is idempotent and self-heals.
        # In authoring mode this is an inert preview under .tmp/native rather
        # than a project config discovered when Codex opens the source checkout.
        # An edit the Codex TOML editor refuses leaves the file as it stands and
        # degrades this one target; the render goes on.
        project_mcp_notes = [
            "Per-project [mcp_servers.openphysics] entry; overrides the "
            "same-named global entry once the workspace is trusted, routing "
            "each workspace to its own --project-root without hook injection."
        ]
        project_mcp_path = project_codex_config_path(native_root)
        try:
            project_mcp_path, project_mcp_hash = self._write_project_mcp_entry(
                paths.root, config_root=native_root
            )
        except codex_toml.CodexTomlRefused as refusal:
            targets.append(
                self._refused_config_target(
                    refusal,
                    target_id="codex.project_mcp_routing",
                    artifact_kind="harness_mcp_routing",
                    path=project_mcp_path,
                    file="project",
                    authoring=bool(paths.authoring_mode),
                    readiness_impact="adapters",
                    notes=project_mcp_notes,
                )
            )
        else:
            targets.append(
                RenderTarget(
                    target_id="codex.project_mcp_routing",
                    artifact_kind="harness_mcp_routing",
                    bundle_id=None,
                    role_target=None,
                    destination=str(project_mcp_path),
                    format="toml",
                    write_policy="merge",
                    content_hash=project_mcp_hash,
                    visibility_status="exact",
                    setup_required=False,
                    readiness_impact="adapters",
                    compatibility_notes=project_mcp_notes,
                )
            )

        # Ensure the user-global ~/.codex/config.toml recognizes .openphysics as a
        # project-root marker (once-per-machine; read-checked, so the global file
        # is not rewritten on every compose). Needed only when a subdirectory is
        # opened as the workspace because project config cannot set markers; the
        # root-opened case already works because cwd is always searched. The
        # write has no render target of its own: a refused edit is logged, and
        # the project-root markers row reports it.
        if not paths.authoring_mode:
            try:
                ensure_project_root_markers(codex_home=self.codex_home)
            except codex_toml.CodexTomlRefused as refusal:
                self._log_refusal("project_root_markers_not_written", refusal)

        # Register OpenPhysics hooks in ~/.codex/config.toml — but only when not
        # already present (``ensure_*``). Unlike Claude Code's project-local
        # .claude/settings.json, Codex config is a GLOBAL cross-project user file,
        # so the compose path (startup + every phase advance, and the read-only
        # ``adapters --check`` double pass) must not rewrite it unconditionally.
        # A project missing the hook still self-heals on its next compose; an
        # already-registered project is a no-op. ``run_setup_action`` writes
        # unconditionally — setup is where a global file may always be (re)written.
        # Without the pre_call PreToolUse hook the per-subagent subagent_session_id
        # is never injected and parallel Codex subagents collide on the shared
        # active-brief slot (cross-routed reports/judgments). A refused edit
        # degrades this one target, as the project entry's does.
        hooks_notes = [
            "PreToolUse hook (Layer 1 input injection) on OpenPhysics MCP "
            "write tools; PostToolUse hook on Write/Edit/NotebookEdit. "
            "Stdio transport is the readiness-recommended default; HTTP "
            "transport leaves Layer 1 carrying the full load with no "
            "per-subagent process-isolation backstop."
        ]
        try:
            config_path, config_hash = _ensure_codex_hooks_settings(
                codex_home=self.codex_home
            )
        except codex_toml.CodexTomlRefused as refusal:
            targets.append(
                self._refused_config_target(
                    refusal,
                    target_id="codex.hooks_settings",
                    artifact_kind="harness_hooks_settings",
                    path=self.codex_paths.config_path,
                    file="global",
                    authoring=bool(paths.authoring_mode),
                    readiness_impact="skills",
                    notes=hooks_notes,
                )
            )
        else:
            targets.append(
                RenderTarget(
                    target_id="codex.hooks_settings",
                    artifact_kind="harness_hooks_settings",
                    bundle_id=None,
                    role_target=None,
                    destination=str(config_path),
                    format="toml",
                    write_policy="merge",
                    content_hash=config_hash,
                    visibility_status="exact",
                    setup_required=False,
                    readiness_impact="skills",
                    compatibility_notes=hooks_notes,
                )
            )

        # Codex-native root guidance: inline the composed guidance into
        # <root>/AGENTS.md as a managed block. Codex ingests AGENTS.md raw at
        # session start with no @-include support, so the guidance is
        # inlined, not pointed at. The full body is also written to the
        # .openphysics/generated/codex/ staging copy for diffs/manifests; that
        # copy is never a Codex load path.
        agents_md_body = _render_codex_agents_md(canon_body)
        staging_path = paths.generated_dir / "codex" / "AGENTS.md"
        staging_path.parent.mkdir(parents=True, exist_ok=True)
        # Read before the overwrite: this is what identifies the block this
        # adapter installed, among any others carrying the same markers.
        previous_agents_md_body = read_previous_staged_body(staging_path)
        _harness_files.write_text_or_raise(staging_path, agents_md_body)
        targets.append(
            RenderTarget(
                target_id="codex.root_guidance.staging",
                artifact_kind="root_guidance_staging",
                bundle_id=None,
                role_target=None,
                destination=str(staging_path),
                format="codex_agents_markdown",
                write_policy="overwrite",
                content_hash=stable_hash({"content": agents_md_body}),
                visibility_status="advisory_only",
                setup_required=False,
                readiness_impact="skills",
                compatibility_notes=[
                    "Inspectable staging copy of the AGENTS.md managed block; not a "
                    "Codex load path (the installed <root>/AGENTS.md is)."
                ],
            )
        )
        # The install repo is not a Codex research workspace; skip the root write
        # in authoring mode (the staging copy still lands under .tmp for
        # inspection) — mirrors the Claude Code @-import skip.
        if not paths.authoring_mode:
            targets.append(
                self._write_root_guidance(
                    Path(paths.root),
                    body=agents_md_body,
                    previous_body=previous_agents_md_body,
                )
            )
        return targets

    def _write_root_guidance(
        self, project_root: Path, *, body: str, previous_body: str | None = None
    ) -> RenderTarget:
        """Merge the managed guidance block into ``<root>/AGENTS.md``, through
        a link as in place (:func:`write_managed_guidance`).

        A file the daemon cannot read as UTF-8 or write is reported as a
        ``manual`` target rather than raised: a condition to report, not one
        that costs the rest of the render.
        """
        path = project_root / "AGENTS.md"
        note: str | None = None
        merged = write_managed_guidance(path, body, previous_body=previous_body)
        if isinstance(merged, _harness_files.Cannot):
            # A file that does not decode as UTF-8 is left as it is, like
            # one that cannot be read; the reason is the operating
            # system's, the codec's, or the words for a file that is not a
            # regular file, is larger than 16 MiB or changed meanwhile.
            note = (
                f"{path} could not be written ({merged.reason}), so the "
                "managed guidance block is not installed."
            )
        if note is not None:
            self._logger().warning("provider.codex", "root_guidance_not_written", note)
            return RenderTarget(
                target_id="codex.root_guidance",
                artifact_kind="root_project_instructions",
                bundle_id=None,
                role_target=None,
                destination=str(path),
                format="codex_agents_markdown",
                write_policy="manual",
                content_hash=None,
                visibility_status="unsupported",
                setup_required=True,
                readiness_impact="skills",
                compatibility_notes=[
                    note,
                    "The staging copy under .openphysics/generated/codex/AGENTS.md "
                    "is the content to install by hand, between the OpenPhysics "
                    "guidance markers.",
                ],
            )
        return RenderTarget(
            target_id="codex.root_guidance",
            artifact_kind="root_project_instructions",
            bundle_id=None,
            role_target=None,
            destination=str(path),
            format="codex_agents_markdown",
            write_policy="merge",
            content_hash=stable_hash({"content": merged}),
            visibility_status="exact",
            setup_required=False,
            readiness_impact="skills",
            compatibility_notes=[
                "AGENTS.md is loaded once per session and frozen;"
                " regenerated guidance applies to NEW Codex sessions, "
                "not a running one. User prose outside the managed block is "
                "preserved."
            ],
        )

    def resolve_instruction_visibility(self, visibility_request: Any) -> dict[str, Any]:
        # Per-bundle, keyed on the delivery mechanism (not coupled to the single
        # `skills` capability): a capability/guide skill renders to
        # <project>/.codex/skills as a natively discovered SKILL.md (exact); a
        # subagent role renders to <project>/.codex/agents/<name>.toml, whose
        # (required, validated) role-scoped developer_instructions Codex delivers
        # to the spawned agent — genuine per-role instruction isolation, the same
        # footing as Claude Code's .claude/agents/<name>.md, so exact. The main
        # bundle is inlined into the workspace-wide AGENTS.md block (advisory_only
        # — not role-scoped, frozen per session); that workspace-wide delivery,
        # not skill discovery, is what keeps the main bundle below exact.
        bundle_id = str(getattr(visibility_request, "bundle_id", None) or "")
        slot = getattr(visibility_request, "member_slot", None)
        if bundle_id.startswith("staff.") and slot == "subagent":
            status = "exact"
            notes = [
                "Codex subagent role definitions at .codex/agents/<name>.toml carry "
                "role-scoped developer_instructions delivered to the spawned agent "
                "(genuine per-role instruction isolation; applies to threads "
                "started after the file exists in a trusted workspace).",
            ]
        elif bundle_id.startswith("staff.") and slot == "main":
            status = "advisory_only"
            notes = [
                "Main staff bundle is inlined into the workspace-wide AGENTS.md "
                "managed block (loaded once per session and frozen; not role-scoped).",
            ]
        elif bundle_id.startswith("capability."):
            status = "exact"
            notes = [
                "Capability standalone bundles render to .codex/skills/ as natively "
                "discovered Codex skills.",
            ]
        else:
            status = "approximate"
            notes = ["Bundle id namespace is unknown; visibility cannot be guaranteed."]
        return {
            "status": status,
            "bundle_id": bundle_id,
            "notes": notes,
        }

    def discover_transcripts(
        self, project_root: Path | None = None
    ) -> TranscriptDiscovery:
        """Classify global Codex rollouts by immutable creation-project evidence."""

        candidates: dict[Path, TranscriptSource] = {}
        complete = True
        for root in self.codex_paths.transcript_roots:
            if not root.exists():
                continue
            try:
                paths = rollout_paths((root,))
            except OSError:
                complete = False
                continue
            for path in paths:
                try:
                    canonical_path = path.resolve(strict=True)
                except OSError:
                    complete = False
                    continue
                source = self._immutable_source_header(canonical_path)
                if source.membership_reason == "source_unreadable":
                    complete = False
                candidates[canonical_path] = source

        all_sources = list(candidates.values())
        if project_root is None:
            for source in all_sources:
                if source.membership_status not in {"malformed", "conflicting"}:
                    source.membership_status = "deferred"
                    source.membership_reason = "project_root_unavailable"
            return TranscriptDiscovery(
                classifications=all_sources,
                complete=False,
            )

        try:
            canonical_project = project_root.resolve(strict=True)
            markers = load_project_root_markers(codex_home=self.codex_home)
        except (OSError, ValueError, codex_toml.CodexTomlRefused):
            for source in all_sources:
                if source.membership_status not in {"malformed", "conflicting"}:
                    source.membership_status = "deferred"
                    source.membership_reason = "marker_config_unreadable"
            return TranscriptDiscovery(
                classifications=all_sources,
                complete=False,
            )

        by_session_id: dict[str, list[TranscriptSource]] = {}
        for source in all_sources:
            if source.session_id:
                by_session_id.setdefault(source.session_id, []).append(source)
        for duplicates in by_session_id.values():
            if len(duplicates) <= 1:
                continue
            evidence = {
                (source.parent_session_id, source.initial_cwd)
                for source in duplicates
            }
            if len(evidence) > 1:
                for source in duplicates:
                    source.membership_status = "conflicting"
                    source.membership_reason = "duplicate_session_id"
                continue
            # Revert creates a new immutable rollout for the same thread.
            # Match Codex's filesystem selection: live storage first, then
            # filename creation time and UUIDv7 rollout ID (never file mtime).
            def selection_key(source: TranscriptSource) -> tuple:
                identity = rollout_identity(source.path)
                live = source.path.is_relative_to(self.codex_paths.transcript_roots[0].resolve())
                return live, identity[0] if identity else "", identity[2] if identity else ""

            duplicates.sort(key=selection_key, reverse=True)
            # An archive transition can briefly expose the same immutable
            # rollout in both roots. Choose one deterministic source and defer
            # the equivalent copies; they are redundant, not contradictory.
            # ``all_sources`` preserves ``transcript_roots`` priority, where
            # the live sessions tree precedes the archive. Keep that source as
            # primary so a briefly overlapping archive copy cannot hide newer
            # live turns merely because its pathname sorts first.
            for source in duplicates[1:]:
                source.membership_status = "deferred"
                source.membership_reason = (
                    "superseded_rollout"
                    if plain_name(source.path) != plain_name(duplicates[0].path)
                    else "duplicate_equivalent_source"
                )

        indexed = {
            session_id: sources[0]
            for session_id, sources in by_session_id.items()
        }
        resolving: list[str] = []
        resolved: set[str] = set()

        def resolve_source(session_id: str) -> TranscriptSource:
            source = indexed[session_id]
            if session_id in resolved or source.membership_status in {
                "malformed",
                "conflicting",
            }:
                resolved.add(session_id)
                return source
            if session_id in resolving:
                cycle_start = resolving.index(session_id)
                for cycle_id in resolving[cycle_start:]:
                    cycle_source = indexed[cycle_id]
                    cycle_source.membership_status = "conflicting"
                    cycle_source.membership_reason = "parent_cycle"
                    resolved.add(cycle_id)
                return source

            resolving.append(session_id)
            parent_id = source.parent_session_id
            if parent_id is not None:
                parent = indexed.get(parent_id)
                if parent is None:
                    source.membership_status = "deferred"
                    source.membership_reason = "parent_missing"
                else:
                    parent = resolve_source(parent_id)
                    if source.membership_status == "conflicting":
                        pass
                    elif parent.membership_status == "member":
                        source.membership_status = "member"
                        source.membership_reason = "accepted_parent"
                        source.project_root = parent.project_root
                    elif parent.membership_status == "foreign":
                        source.membership_status = "foreign"
                        source.membership_reason = "foreign_parent"
                        source.project_root = parent.project_root
                    elif parent.membership_status == "conflicting":
                        source.membership_status = "conflicting"
                        source.membership_reason = "parent_conflicting"
                    else:
                        source.membership_status = "deferred"
                        source.membership_reason = "parent_unresolved"
            else:
                try:
                    source.project_root = self._resolve_codex_project_root(
                        source.initial_cwd,
                        markers,
                    )
                except (OSError, ValueError):
                    source.membership_status = "deferred"
                    source.membership_reason = "origin_cwd_unavailable"
                else:
                    if self._same_path(source.project_root, canonical_project):
                        source.membership_status = "member"
                        source.membership_reason = "origin_project_root"
                    else:
                        source.membership_status = "foreign"
                        source.membership_reason = "origin_project_root_mismatch"
            if resolving and resolving[-1] == session_id:
                resolving.pop()
            elif session_id in resolving:
                resolving.remove(session_id)
            resolved.add(session_id)
            return source

        for session_id in sorted(indexed):
            resolve_source(session_id)

        history_index: dict[str, Path] = {}
        for path in candidates:
            identity = rollout_identity(path)
            if identity is not None:
                history_index.setdefault(identity[2], path)
        for source in indexed.values():
            if source.membership_status != "member":
                continue
            try:
                for segment in resolve_history(source.path, self.codex_paths.transcript_roots, rollout_index=history_index)[:-1]:
                    dependency = self._immutable_source_header(segment.path)
                    parent = indexed.get(dependency.parent_session_id or "")
                    dependency_project = (
                        parent.project_root if parent is not None
                        else self._resolve_codex_project_root(dependency.initial_cwd, markers)
                    )
                    if dependency_project is None or not self._same_path(dependency_project, canonical_project):
                        raise RolloutHistoryError("history_project_mismatch")
            except (OSError, ValueError) as exc:
                source.membership_status = "deferred"
                source.membership_reason = "history_dependency_invalid"
                complete = False
                self._logger().degraded(
                    "warning", "provider.codex", "transcript_history_invalid",
                    "Codex logical history could not be resolved for this project.",
                    context={"path": source.path, "detail": str(exc)},
                    dedupe_key={"path": str(source.path), "event": "transcript_history_invalid"},
                )

        members = [source for source in all_sources if source.membership_status == "member"]
        nonmembers = [
            source for source in all_sources if source.membership_status != "member"
        ]
        return TranscriptDiscovery(
            sources=members,
            classifications=nonmembers,
            complete=complete,
        )

    def _read_immutable_source_header(self, path: Path) -> TranscriptSource:
        source = TranscriptSource(
            provider=self.provider_name,
            source_id=path.stem,
            path=path,
        )
        try:
            with open_rollout(path) as handle:
                bytes_read = 0
                lines_read = 0
                while True:
                    raw_line = handle.readline(_TRANSCRIPT_HEADER_MAX_BYTES + 1)
                    if not raw_line:
                        source.membership_reason = "session_meta_missing"
                        return source
                    bytes_read += len(raw_line)
                    lines_read += 1
                    if (
                        bytes_read > _TRANSCRIPT_HEADER_MAX_BYTES
                        or lines_read > _TRANSCRIPT_HEADER_MAX_LINES
                    ):
                        source.membership_reason = "session_meta_scan_limit"
                        return source
                    if not raw_line.strip():
                        continue
                    complete_line = raw_line.endswith((b"\n", b"\r"))
                    try:
                        entry = json.loads(raw_line.decode(_TRANSCRIPT_ENCODING))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        source.membership_status = (
                            "malformed" if complete_line else "deferred"
                        )
                        source.membership_reason = (
                            "json_before_session_meta_malformed"
                            if complete_line
                            else "session_meta_partial"
                        )
                        return source
                    if not isinstance(entry, dict) or entry.get("type") != "session_meta":
                        continue
                    payload = entry.get("payload")
                    if not isinstance(payload, dict):
                        source.membership_status = "malformed"
                        source.membership_reason = "session_meta_payload_invalid"
                        return source
                    session_id = session_thread_id(payload)
                    initial_cwd = payload.get("cwd")
                    parent_id = payload.get("parent_thread_id")
                    if not isinstance(session_id, str) or not session_id:
                        source.membership_status = "malformed"
                        source.membership_reason = "session_id_invalid"
                        return source
                    source.session_id = session_id
                    source.source_id = session_id
                    if not isinstance(initial_cwd, str) or not initial_cwd:
                        source.membership_status = "malformed"
                        source.membership_reason = "origin_cwd_invalid"
                        return source
                    source.initial_cwd = initial_cwd
                    if parent_id is not None:
                        if not isinstance(parent_id, str) or not parent_id:
                            source.membership_status = "malformed"
                            source.membership_reason = "parent_session_id_invalid"
                            return source
                        source.parent_session_id = parent_id
                    source.membership_reason = "awaiting_project_classification"
                    return source
        except (OSError, ValueError):
            source.membership_reason = "source_unreadable"
            return source

    def _immutable_source_header(self, path: Path) -> TranscriptSource:
        try:
            stat = path.stat()
        except OSError:
            return self._read_immutable_source_header(path)
        identity = (
            getattr(stat, "st_dev", None),
            getattr(stat, "st_ino", None),
            stat.st_size,
            stat.st_mtime_ns,
        )
        cached = self._transcript_header_cache.get(path)
        if cached is not None and cached.identity == identity:
            return self._copy_transcript_source(cached.source)
        source = self._read_immutable_source_header(path)
        self._transcript_header_cache[path] = _TranscriptHeaderCacheEntry(
            identity=identity,
            source=self._copy_transcript_source(source),
        )
        return source

    @staticmethod
    def _copy_transcript_source(source: TranscriptSource) -> TranscriptSource:
        return TranscriptSource(
            provider=source.provider,
            source_id=source.source_id,
            path=source.path,
            kind=source.kind,
            session_id=source.session_id,
            parent_session_id=source.parent_session_id,
            initial_cwd=source.initial_cwd,
            project_root=source.project_root,
            membership_status=source.membership_status,
            membership_reason=source.membership_reason,
        )

    @staticmethod
    def _resolve_codex_project_root(
        cwd: str | None,
        markers: tuple[str, ...],
    ) -> Path:
        if not isinstance(cwd, str) or not cwd:
            raise ValueError("missing origin cwd")
        cwd_path = Path(cwd)
        if not cwd_path.is_absolute():
            raise ValueError("origin cwd must be absolute")
        canonical_cwd = cwd_path.resolve(strict=True)
        if not canonical_cwd.is_dir():
            raise ValueError("origin cwd is not a directory")
        for candidate in (canonical_cwd, *canonical_cwd.parents):
            for marker in markers:
                marker_path = candidate / marker
                if marker_path.exists() or marker_path.is_symlink():
                    return candidate.resolve(strict=True)
        return canonical_cwd

    @staticmethod
    def _same_path(left: Path, right: Path) -> bool:
        try:
            return left.samefile(right)
        except OSError:
            return os.path.normcase(str(left)) == os.path.normcase(str(right))

    def parse_transcript(self, path_or_source_id: str | Path) -> ObservedSession:
        path = Path(path_or_source_id)
        if not path.exists():
            path = self._resolve_source_id(str(path_or_source_id))

        return self._parse_transcript_path(path)

    def parse_transcript_incrementally(
        self,
        path_or_source_id: str | Path,
        *,
        previous_session: ObservedSession | None = None,
        offset: int = 0,
        pending_text: str = "",
    ) -> tuple[ObservedSession, int, str]:
        path = Path(path_or_source_id)
        if not path.exists():
            path = self._resolve_source_id(str(path_or_source_id))

        stat = path.stat()
        identity = (stat.st_dev, stat.st_ino)
        carried = self._continuations.get(path)
        if (
            previous_session is None or offset <= 0 or stat.st_size < offset
            or self._rollout_parse_identity.get(path) != identity
            or path.suffix == ".zst"
            or carried is None or carried.offset != offset
        ):
            # Nothing to extend, or the file shrank under the cursor: read it whole.
            lines, consumed = self._full_transcript_lines(path)
            session, continuation = self._parse_transcript_lines(path, lines)
        else:
            lines, consumed = read_transcript_lines(path, offset, encoding=_TRANSCRIPT_ENCODING)
            if not lines:
                return previous_session, offset, ""
            boundary = self._subagent_history_boundaries.get(path)
            if boundary is not None:
                lines = self._project_local_tail(path, lines, boundary)
            session, continuation = self._parse_transcript_lines(
                path, lines, previous_session=previous_session, continuation=carried
            )
        continuation.offset = consumed
        self._continuations[path] = continuation
        self._rollout_parse_identity[path] = identity
        return session, consumed, ""

    def _parse_transcript_path(self, path: Path) -> ObservedSession:
        lines, _ = self._full_transcript_lines(path)
        session, _ = self._parse_transcript_lines(path, lines)
        return session

    def _full_transcript_lines(self, path: Path) -> tuple[list[str], int]:
        physical_size = path.stat().st_size
        if self._immutable_source_header(path).session_id is None:
            # Preserve diagnostics for incomplete/malformed legacy files.
            return read_segment(RolloutSegment(path))
        lines, consumed, _ = logical_lines(path, roots=self.codex_paths.transcript_roots)
        self._subagent_history_boundaries[path] = read_header(path)["payload"].get("subagent_history_start_ordinal")
        # The watcher cursor measures the selected physical file. Ancestor
        # positions and compressed stream positions never escape storage.
        return lines, physical_size if path.suffix == ".zst" else consumed

    @staticmethod
    def _project_local_tail(path: Path, lines: list[str], boundary: int) -> list[str]:
        projected = []
        for line in lines:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                projected.append(line)
                continue
            ordinal = record.get("ordinal") if isinstance(record, dict) else None
            if type(ordinal) is not int:
                raise RolloutHistoryError(f"missing ordinal in projected subagent history: {path}")
            if ordinal >= boundary:
                projected.append(line)
        return projected

    def _parse_transcript_lines(
        self,
        path: Path,
        lines: list[str],
        previous_session: ObservedSession | None = None,
        continuation: _CodexParseContinuation | None = None,
    ) -> tuple[ObservedSession, _CodexParseContinuation]:
        """The session ``lines`` describe — extending ``previous_session`` where
        one is given — and the state the parse ended in. With ``continuation``,
        the parse resumes exactly where the one that produced it stopped;
        without one it resumes on the last turn still open."""
        turns: "OrderedDict[str, ObservedTurn]" = OrderedDict()
        call_index: dict[str, ToolCallObservation] = {}
        current_turn_id: str | None = None
        session_id = path.stem
        started_at = None
        updated_at = None
        cwd: str | None = None
        initial_cwd: str | None = None
        parent_session_id: str | None = None
        observed_cwds: list[str] = []
        initial_metadata_seen = False
        model: str | None = None
        session_kind = "unknown"
        role_attribution: str | None = None
        role_attribution_confidence: str | None = None
        display_name: str | None = None
        delegation_events: list[ObservedDelegationEvent] = []
        saw_session_meta = False
        message_mirrors = continuation.message_mirrors.copy() if continuation is not None else MessageMirrors()
        if previous_session is not None:
            session_id = previous_session.session_id
            started_at = previous_session.started_at
            updated_at = previous_session.updated_at
            cwd = previous_session.cwd
            initial_cwd = previous_session.initial_cwd
            parent_session_id = previous_session.parent_session_id
            observed_cwds = list(previous_session.observed_cwds)
            initial_metadata_seen = previous_session.initial_metadata_seen
            model = previous_session.model
            session_kind = previous_session.session_kind
            role_attribution = previous_session.role_attribution
            role_attribution_confidence = previous_session.role_attribution_confidence
            display_name = previous_session.display_name
            delegation_events = list(previous_session.delegation_events)
            for turn in previous_session.turns:
                cloned_turn = ObservedTurn(
                    turn_id=turn.turn_id,
                    started_at=turn.started_at,
                    completed_at=turn.completed_at,
                    status=turn.status,
                    messages=list(turn.messages),
                    tool_calls=[replace(call) for call in turn.tool_calls],
                )
                turns[cloned_turn.turn_id] = cloned_turn
                for call in cloned_turn.tool_calls:
                    call_index[call.call_id] = call
            if continuation is None:
                current_turn_id = self._current_open_turn_id(previous_session)
            else:
                current_turn_id = continuation.current_turn_id
            saw_session_meta = previous_session.initial_metadata_seen

        skipped_lines = 0
        for raw_line in lines:
            if not raw_line.strip():
                continue
            try:
                entry = json.loads(raw_line)
            except json.JSONDecodeError:
                # Skip the bad line rather than aborting the parse: the
                # watcher only advances its per-file cursor on a returned
                # session, so raising here would re-read the same offset on
                # every later poll and retire the source permanently.
                skipped_lines += 1
                continue
            if not isinstance(entry, dict):
                skipped_lines += 1
                continue
            entry = normalize_record(entry)
            timestamp = parse_timestamp(entry.get("timestamp"))
            if timestamp and (updated_at is None or timestamp > updated_at):
                updated_at = timestamp

            payload = entry.get("payload", {})
            if not isinstance(payload, dict):
                skipped_lines += 1
                continue
            entry_type = entry.get("type")

            if entry_type == "session_meta":
                saw_session_meta = True
                if not initial_metadata_seen:
                    initial_metadata_seen = True
                    session_id = session_thread_id(payload) or session_id
                    started_at = parse_timestamp(payload.get("timestamp")) or timestamp or started_at
                    if isinstance(payload.get("cwd"), str) and payload.get("cwd"):
                        initial_cwd = payload["cwd"]
                    if isinstance(payload.get("parent_thread_id"), str) and payload.get("parent_thread_id"):
                        parent_session_id = payload["parent_thread_id"]
                metadata_cwd = payload.get("cwd")
                if isinstance(metadata_cwd, str) and metadata_cwd:
                    cwd = metadata_cwd
                    if metadata_cwd not in observed_cwds:
                        observed_cwds.append(metadata_cwd)
                model = payload.get("model") or payload.get("model_name") or model
                spawn = self._subagent_spawn_metadata(payload)
                if spawn is not None:
                    session_kind = "subagent"
                    parent_session_id = spawn["parent_session_id"] or parent_session_id
                    role_attribution = spawn["role"] or role_attribution
                    if spawn["role"]:
                        role_attribution_confidence = "certain"
                    display_name = spawn["nickname"] or display_name
                    if parent_session_id:
                        spawn_at = parse_timestamp(payload.get("timestamp")) or timestamp
                        nickname = spawn["nickname"]
                        delegation_events.append(
                            ObservedDelegationEvent(
                                delegation_event_id=self._delegation_event_id(
                                    parent_session_id,
                                    {"child_session_id": session_id},
                                    spawn_at,
                                    len(delegation_events),
                                ),
                                provider=self.provider_name,
                                parent_session_id=parent_session_id,
                                child_session_id=session_id,
                                spawn_at=spawn_at,
                                observed_at=timestamp,
                                provider_action="thread_spawn",
                                inferred_roles=self._as_string_list(spawn["role"]),
                                confidence="certain",
                                evidence_note=(
                                    f"Observed Codex thread_spawn metadata naming subagent {nickname}."
                                    if nickname
                                    else "Observed Codex thread_spawn metadata in the subagent rollout header."
                                ),
                            )
                        )
                elif payload.get("originator") in _USER_ORIGINATORS and session_kind == "unknown":
                    session_kind = "main"
                continue

            if entry_type == "turn_context":
                model = payload.get("model") or model
                context_cwd = payload.get("cwd")
                if isinstance(context_cwd, str) and context_cwd:
                    cwd = context_cwd
                    if context_cwd not in observed_cwds:
                        observed_cwds.append(context_cwd)
                continue

            if entry_type == "event_msg":
                event_type = payload.get("type")
                if event_type == "task_started":
                    current_turn_id = payload.get("turn_id")
                    if current_turn_id:
                        turn = turns.setdefault(current_turn_id, ObservedTurn(turn_id=current_turn_id))
                        turn.started_at = timestamp or turn.started_at
                        if turn.status == "unknown":
                            turn.status = "in_progress"
                elif event_type == "task_complete":
                    turn_id = payload.get("turn_id") or current_turn_id
                    if turn_id:
                        turn = turns.setdefault(turn_id, ObservedTurn(turn_id=turn_id))
                        turn.completed_at = timestamp or turn.completed_at
                        turn.status = "completed"
                    current_turn_id = None
                elif event_type == "turn_aborted":
                    turn_id = payload.get("turn_id") or current_turn_id
                    if turn_id:
                        turn = turns.setdefault(turn_id, ObservedTurn(turn_id=turn_id))
                        turn.completed_at = timestamp or turn.completed_at
                        turn.status = "aborted"
                    current_turn_id = None
                elif event_type == "mcp_tool_call_end":
                    invocation = payload.get("invocation")
                    invocation = invocation if isinstance(invocation, dict) else {}
                    call_id = payload.get("call_id")
                    server = invocation.get("server")
                    tool = invocation.get("tool")
                    if not (isinstance(call_id, str) and isinstance(server, str) and isinstance(tool, str)):
                        # Same reasoning as function_call below: an event without
                        # an id and a tool name carries no attribution value.
                        skipped_lines += 1
                        continue
                    turn = self._ensure_turn(turns, payload.get("turn_id") or current_turn_id, timestamp)
                    arguments = invocation.get("arguments")
                    output, is_error = self._mcp_call_result(payload.get("result"))
                    is_error = is_error or bool(payload.get("failed"))
                    existing = call_index.get(call_id)
                    call = ToolCallObservation(
                        call_id=call_id,
                        # Code mode reports the server and tool separately; the
                        # matcher keys on the ``mcp__<server>__<tool>`` wire form.
                        name=f"mcp__{server}__{tool}",
                        arguments=json.dumps(arguments) if arguments is not None else None,
                        parsed_arguments=arguments,
                        timestamp=timestamp,
                        turn_id=turn.turn_id,
                        output=output,
                        is_error=is_error,
                        result_metadata={"result": payload.get("result"), "duration": payload.get("duration")},
                    )
                    if existing is not None:
                        for existing_turn in turns.values():
                            if existing in existing_turn.tool_calls:
                                existing_turn.tool_calls.remove(existing)
                                break
                    turn.tool_calls.append(call)
                    call_index[call.call_id] = call
                continue

            if entry_type != "response_item":
                continue

            item_type = payload.get("type")
            if item_type == "message":
                role = payload.get("role")
                if role != "assistant":
                    continue
                turn = self._ensure_turn(turns, payload.get("turn_id") or current_turn_id, timestamp)
                text = self._message_text(payload)
                if text:
                    message_id = payload.get("id")
                    phase = payload.get("phase")
                    if not message_mirrors.include(turn.turn_id, role, text, phase, message_id,
                                                   entry.get("_codex_representation", "raw")):
                        continue
                    turn.messages.append(
                        TranscriptMessage(
                            role=role,
                            text=text,
                            timestamp=timestamp,
                            phase=phase,
                            message_id=message_id,
                        )
                    )
            elif item_type == "function_call":
                call_id = payload.get("call_id")
                tool_name = payload.get("name")
                if not isinstance(call_id, str) or not isinstance(tool_name, str):
                    # An item without both an id and a name cannot be
                    # correlated to its output or matched against a tool id,
                    # so it carries no attribution value. Skip it instead of
                    # raising, which would poison the watcher cursor.
                    skipped_lines += 1
                    continue
                if call_id in call_index:
                    # A typed/legacy MCP completion may precede its raw mirror.
                    continue
                turn = self._ensure_turn(turns, current_turn_id, timestamp)
                namespace = payload.get("namespace") or ""
                call = ToolCallObservation(
                    call_id=call_id,
                    name=f"{namespace}{tool_name}",
                    arguments=payload.get("arguments"),
                    parsed_arguments=json_loads_maybe(payload.get("arguments")),
                    timestamp=timestamp,
                    turn_id=turn.turn_id,
                )
                turn.tool_calls.append(call)
                call_index[call.call_id] = call
            elif item_type == "function_call_output":
                call = call_index.get(payload.get("call_id"))
                if call and call.result_metadata is None:
                    call.output = payload.get("output")

        session = ObservedSession(
            session_id=session_id,
            provider=self.provider_name,
            transcript_path=path,
            transcript_source_id=path.stem,
            started_at=started_at,
            updated_at=updated_at or started_at,
            model=model,
            cwd=cwd,
            initial_cwd=initial_cwd,
            parent_session_id=parent_session_id,
            observed_cwds=observed_cwds,
            initial_metadata_seen=initial_metadata_seen,
            session_kind=session_kind,
            role_attribution=role_attribution,
            role_attribution_confidence=role_attribution_confidence,
            display_name=display_name,
            turns=list(turns.values()),
            delegation_events=delegation_events,
        )
        if skipped_lines:
            self._logger().degraded(
                "warning",
                "provider.codex",
                "transcript_parse_failed",
                "Skipped unparseable lines in a Codex transcript.",
                context={
                    "path": path,
                    "session_id": session.session_id,
                    "count": skipped_lines,
                },
                dedupe_key={"path": str(path), "event": "transcript_parse_failed"},
            )
        else:
            self._logger().recovered(
                "provider.codex",
                "transcript_source_recovered",
                "Codex transcript parsed with no skipped lines.",
                context={"path": path, "session_id": session.session_id},
                dedupe_key={"path": str(path), "event": "transcript_parse_failed"},
            )
        if not saw_session_meta or model is None:
            self._logger().degraded(
                "warning",
                "provider.codex",
                "session_metadata_incomplete",
                "Codex transcript session metadata was incomplete.",
                context={
                    "path": path,
                    "session_id": session.session_id,
                    "saw_session_meta": saw_session_meta,
                    "model": model,
                },
                dedupe_key={"path": str(path), "event": "session_metadata_incomplete"},
            )
        else:
            self._logger().recovered(
                "provider.codex",
                "transcript_source_recovered",
                "Codex transcript session metadata is complete again.",
                context={"path": path, "session_id": session.session_id},
                dedupe_key={"path": str(path), "event": "session_metadata_incomplete"},
            )
        if any(turn.status == "in_progress" for turn in session.turns):
            self._logger().degraded(
                "warning",
                "provider.codex",
                "turn_reconstruction_partial",
                "Codex transcript left one or more turns without a terminal event.",
                context={
                    "path": path,
                    "session_id": session.session_id,
                },
                dedupe_key={"path": str(path), "event": "turn_reconstruction_partial"},
            )
        else:
            self._logger().recovered(
                "provider.codex",
                "transcript_source_recovered",
                "Codex turn reconstruction is complete again.",
                context={"path": path, "session_id": session.session_id},
                dedupe_key={"path": str(path), "event": "turn_reconstruction_partial"},
            )
        return session, _CodexParseContinuation(offset=0, current_turn_id=current_turn_id, message_mirrors=message_mirrors)

    def readiness_checks(self, project_root: Path) -> list[ReadyCheck]:
        """Provider readiness: MCP routing/transport, root guidance, and the
        OpenPhysics hook registration."""
        from openphysics.authoring_mode import detect_authoring_mode

        # The two hook rows depend on one edit; it is asked of the editor once
        # in this pass, where a row needs it, and kept for this pass alone.
        dry_runs: dict[str, codex_toml.CodexTomlRefused | None] = {}
        if detect_authoring_mode(project_root):
            # Setup actions are hidden and refused in authoring mode, so the
            # not-ready messages must not point at them; the remedy is the next
            # skill compose, whose global ensure-write stays active (Codex has
            # no project-local hook registry).
            return [
                ReadyCheck(
                    id="authoring_preview",
                    label="Authoring preview",
                    status="ready",
                    message=(
                        "Codex artifacts are preview-only under .tmp/native; the "
                        "OpenPhysics source checkout is not registered as a research "
                        "project. Existing user-authored .codex files are untouched."
                    ),
                ),
                self._hooks_registration_check(authoring=True, dry_runs=dry_runs),
                self._advisory_hooks_check(authoring=True, dry_runs=dry_runs),
            ]
        return [
            *self._routing_checks(project_root),
            self._project_root_markers_check(),
            self._root_guidance_check(project_root),
            self._skill_discovery_check(project_root),
            self._custom_agents_check(project_root),
            self._hooks_registration_check(dry_runs=dry_runs),
            self._advisory_hooks_check(dry_runs=dry_runs),
        ]

    def _project_root_markers_check(self) -> ReadyCheck:
        global_config = self.codex_paths.config_path
        unreadable_message = (
            "Codex's global config cannot be read as a valid "
            "project_root_markers list. Transcript ownership fails closed "
            "until ~/.codex/config.toml is repaired."
        )
        try:
            markers = load_project_root_markers(codex_home=self.codex_home)
        except codex_toml.CodexTomlRefused as refusal:
            # The guarded read refused the file: the row shows why, with the
            # repair of the file as its remedy.
            return ReadyCheck(
                id="project_root_markers",
                label="Project-root markers",
                status="warning",
                message=f"{unreadable_message} {_sentence(refusal)}.",
                remedy=_REPAIR_REMEDIES[("global", False)].format(path=global_config),
            )
        except (OSError, ValueError):
            return ReadyCheck(
                id="project_root_markers",
                label="Project-root markers",
                status="warning",
                message=unreadable_message,
            )
        missing = [marker for marker in (".git", ".openphysics") if marker not in markers]
        if missing:
            row = ReadyCheck(
                id="project_root_markers",
                label="Project-root markers",
                status="warning",
                message=(
                    "Codex's global project_root_markers is missing "
                    f"{', '.join(missing)}; run the Codex setup action or recompose."
                ),
            )
            operation = project_root_markers_edit(codex_home=self.codex_home)
            refusal = (
                None if operation is None else codex_toml.can_apply(global_config, operation)
            )
            if refusal is None:
                return row
            return self._refused_row(
                row,
                condition=(
                    "Codex's global project_root_markers is missing "
                    f"{', '.join(missing)}."
                ),
                refusal=refusal,
                path=global_config,
                file="global",
            )
        return ReadyCheck(
            id="project_root_markers",
            label="Project-root markers",
            status="ready",
            message="Codex project-root markers include .git and .openphysics.",
        )

    def _skill_discovery_check(self, project_root: Path) -> ReadyCheck:
        """Report whether skills are rendered into ``<project>/.codex/skills``.

        Discovery is workspace-trust-gated and takes effect for new sessions
        (the same trust gate ``.claude/skills`` sits behind), so readiness
        reports the rendered state rather than a live discovery probe."""
        skills_dir = project_codex_dir(project_root) / "skills"
        found = _harness_files.kind(skills_dir)
        if found.error is not None:
            return _not_inspected_row("skill_discovery", "Skills", skills_dir, found.error)
        count = 0
        if found.exists:
            count = sum(
                1
                for entry in skills_dir.glob("openphysics-*")
                if _harness_files.kind(entry / "SKILL.md").is_file
            )
        if count:
            return ReadyCheck(
                id="skill_discovery",
                label="Skills",
                status="ready",
                message=(
                    f"{count} OpenPhysics skill(s) rendered to .codex/skills/ for Codex "
                    "discovery (active in a trusted workspace; applies to new sessions)."
                ),
            )
        return ReadyCheck(
            id="skill_discovery",
            label="Skills",
            status="warning",
            message=(
                "No OpenPhysics skills are rendered to .codex/skills/ yet; they are "
                "written on compose."
            ),
        )

    def _custom_agents_check(self, project_root: Path) -> ReadyCheck:
        """Report whether subagents are rendered in ``<project>/.codex/agents``.

        The role list is built at thread start in a trusted workspace, so a
        rendered TOML appears in ``spawn_agent``'s ``agent_type`` enumeration for
        threads opened afterward; readiness reports the rendered state, not a live
        spawn probe (``native_delegation`` stays ``approximate`` until that gate)."""
        agents_dir = project_codex_dir(project_root) / "agents"
        found = _harness_files.kind(agents_dir)
        if found.error is not None:
            return _not_inspected_row("custom_agents", "Subagents", agents_dir, found.error)
        count = 0
        if found.exists:
            count = sum(1 for _ in agents_dir.glob("openphysics-*.toml"))
        if count:
            return ReadyCheck(
                id="custom_agents",
                label="Subagents",
                status="ready",
                message=(
                    f"{count} OpenPhysics subagent(s) rendered to .codex/agents/ as "
                    "custom-agent TOML with per-role enabled_tools (selectable via "
                    "spawn_agent in a trusted workspace; applies to new threads)."
                ),
            )
        return ReadyCheck(
            id="custom_agents",
            label="Subagents",
            status="warning",
            message=(
                "No OpenPhysics subagents are rendered to .codex/agents/ yet; they "
                "are written on compose when subagent staff are configured."
            ),
        )

    def _root_guidance_check(self, project_root: Path) -> ReadyCheck:
        """Verify the OpenPhysics guidance block is installed in ``<root>/AGENTS.md``.

        AGENTS.md is Codex's root-guidance surface, loaded once per session and
        frozen. Reports installed/missing, flags an installed
        block that has drifted from the generated bundle (an edit or a partial
        write that left the root behind the staging copy), and warns when an
        ``AGENTS.override.md`` that is another file shadows it (Codex prefers
        the override per its candidate precedence). Always frames the edit as
        "applies next session". Where the block is missing or has drifted, the
        row asks what the compose's write would meet
        (:func:`guidance_write_refusal`) and names a file it cannot write with
        the reason."""
        from openphysics.project import ProjectPaths

        root_agents = project_root / "AGENTS.md"
        staging_path = ProjectPaths(project_root).generated_dir / "codex" / "AGENTS.md"
        installed_block: str | None = None
        read: _harness_files.Cannot | None = None
        text = _harness_files.read_text(root_agents)
        if isinstance(text, _harness_files.Cannot):
            if text.kind == _harness_files.NOT_UTF8:
                return ReadyCheck(
                    id="root_guidance",
                    label="Root guidance",
                    status="unknown",
                    message=_ROOT_GUIDANCE_UNDECODABLE.format(target=root_agents.name),
                )
            # Absent, or a file it cannot read (a path it cannot inspect
            # among them): no block it can see is installed.
            read = text
        else:
            installed_block = extract_managed_guidance(text)
        if installed_block is None:
            # What the compose's write would meet: a file it cannot read, or
            # the dry run of the replacement.
            refusal = guidance_write_refusal(root_agents, read)
            if refusal is not None:
                return ReadyCheck(
                    id="root_guidance",
                    label="Root guidance",
                    status="warning",
                    message=ROOT_GUIDANCE_NOT_WRITABLE.format(
                        path=root_agents, reason=refusal.reason
                    ),
                    remedy=ROOT_GUIDANCE_INSTALL_BY_HAND.format(
                        path=root_agents, staging=staging_path
                    ),
                )
            return ReadyCheck(
                id="root_guidance",
                label="Root guidance",
                status="warning",
                message=(
                    "OpenPhysics root guidance is not installed in "
                    f"{root_agents}. It is written on compose and applies to new "
                    "Codex sessions."
                ),
            )
        override = project_root / "AGENTS.override.md"
        found = _harness_files.kind(override)
        if found.error is not None:
            return _not_inspected_row("root_guidance", "Root guidance", override, found.error)
        # An override that is AGENTS.md under another name shadows nothing.
        if found.exists and not _harness_files.same_file(override, root_agents):
            return ReadyCheck(
                id="root_guidance",
                label="Root guidance",
                status="warning",
                message=(
                    "AGENTS.override.md shadows AGENTS.md (Codex prefers the override "
                    "per its candidate precedence); the OpenPhysics guidance block "
                    "may not be loaded."
                ),
            )
        # Staleness: the installed block vs the generated staging bundle (both
        # written on compose; AGENTS.md has no @-include, so the body is inlined and
        # cannot live-reload). A mismatch means the on-disk block was edited or a
        # compose refreshed the staging copy without the root write — recompose to
        # realign. The staging copy is the block body without the markers, so the
        # comparison is on the marker-stripped text. A missing staging copy, or
        # one that does not decode, yields no staleness signal (nothing to
        # compare against); the next compose writes it again.
        staged = _harness_files.read_text(staging_path)
        staging_body = None if isinstance(staged, _harness_files.Cannot) else staged
        if staging_body is not None and installed_block.strip() != staging_body.strip():
            refusal = _harness_files.replace_refusal(root_agents)
            if refusal is not None:
                return ReadyCheck(
                    id="root_guidance",
                    label="Root guidance",
                    status="warning",
                    message=ROOT_GUIDANCE_DIFFERS_NOT_WRITABLE.format(
                        path=root_agents, reason=refusal.reason
                    ),
                    remedy=ROOT_GUIDANCE_INSTALL_BY_HAND.format(
                        path=root_agents, staging=staging_path
                    ),
                )
            return ReadyCheck(
                id="root_guidance",
                label="Root guidance",
                status="warning",
                message=(
                    "The OpenPhysics guidance block in AGENTS.md differs from the "
                    "generated bundle; recompose to realign it. The update applies to "
                    "new Codex sessions (a running session keeps the version loaded at "
                    "its start)."
                ),
            )
        return ReadyCheck(
            id="root_guidance",
            label="Root guidance",
            status="ready",
            message=(
                "OpenPhysics root guidance is installed in AGENTS.md; it applies to "
                "new Codex sessions (a running session keeps the version loaded at "
                "its start)."
            ),
        )

    def pre_call_hook_registered(self) -> bool:
        """Whether the global Codex config currently registers the ``pre_call``
        attribution hook. The service pairs this config-read with a behavioral
        firing signal: a registered hook can still be silently skipped until the
        workspace trusts it."""
        return _pre_call_hook_registered(codex_home=self.codex_home)

    def hooks_trust_state(self) -> str:
        """Whether Codex has been given approval to run the registered
        OpenPhysics hooks — ``"trusted"`` / ``"untrusted"`` / ``"unknown"``.

        The approval half of the pair: registration puts the hooks in the config,
        approval lets Codex dispatch them. Read from Codex's own ``[hooks.state]``
        record, so the service can tell "never approved" from "approved but not
        firing"."""
        return _hooks_trust_state(codex_home=self.codex_home)

    def hook_firing_surface(self, project_root: Path) -> HookFiringSurface:
        """Codex's half of the firing diagnostic: registration plus the approval
        record, and the copy naming approval as the fix.

        Codex is the harness with a trust gate — it silently skips a registered
        hook until the workspace approves it — so it is the one adapter that
        reports ``untrusted`` from a record rather than inferring it from brief
        evidence."""
        try:
            registered = bool(self.pre_call_hook_registered())
        except Exception:
            registered = False
        try:
            trust = str(self.hooks_trust_state())
        except Exception:
            trust = "unknown"
        return HookFiringSurface(
            registered=registered,
            trust=trust,
            not_firing_message=(
                "The pre_call attribution hook is registered but not firing "
                "— subagent briefs carry no per-subagent id, and the shared "
                "active-brief slot admits one id-less subagent at a time, "
                "so a second parallel subagent's get_brief is refused. "
                "Until the user approves the hook, dispatch subagents "
                "sequentially (integration.serial_dispatch)."
            ),
            not_firing_remedy=(
                "Approve the OpenPhysics hooks in Codex's hooks settings, "
                "then restart the affected subagent — newer Codex builds "
                "no longer prompt at startup."
            ),
            untrusted_message=(
                "The OpenPhysics hooks are registered in "
                "~/.codex/config.toml, but Codex has not been given "
                "approval to run them, so it skips them. Without the "
                "pre_call hook, subagent briefs carry no per-subagent id; "
                "the shared active-brief slot admits one id-less subagent "
                "at a time, so a second parallel subagent's get_brief is "
                "refused."
            ),
            untrusted_remedy=(
                "Approve the OpenPhysics hooks in Codex's hooks settings. "
                "Only Codex can record approval. Until approval, use sequential subagent dispatch "
                "(integration.serial_dispatch)."
            ),
            not_firing_title="Approve the OpenPhysics hooks in Codex",
            not_firing_body=(
                "Recent subagent briefs carried no injected per-subagent id: the "
                "pre_call hook is registered but Codex is not running it — Codex "
                "silently skips a hook until it is approved, and newer Codex builds "
                "no longer prompt at startup. Until the hook fires, the shared "
                "active-brief slot admits one id-less subagent at a time, so a "
                "second parallel subagent's get_brief is refused. "
                "Either tell the orchestrating agent to dispatch subagents "
                "sequentially, or: stop the subagent, approve the OpenPhysics "
                "hooks in Codex's hooks settings, and tell the orchestrating "
                "agent to restart the subagent."
            ),
            untrusted_title="Approve the OpenPhysics hooks in Codex",
            untrusted_body=(
                "Codex has no approval on record for the OpenPhysics hooks: "
                "they are registered, and Codex skips them until they are "
                "approved — only Codex itself can record approval. "
                "Until the pre_call hook fires, "
                "subagent briefs carry no injected per-subagent id, and the "
                "shared active-brief slot admits one id-less subagent at a "
                "time — a second parallel subagent's get_brief is refused. "
                "Either tell the orchestrating agent to dispatch subagents "
                "sequentially, or: approve the OpenPhysics hooks in Codex's "
                "hooks settings, and tell the orchestrating agent to restart "
                "the subagent."
            ),
        )

    def hooks_trust_breakdown(self) -> dict[str, Any]:
        """The approval read with its per-handler tally —
        ``{registered, approved, total, verdict}``.

        Same walk as :meth:`hooks_trust_state`, carrying the counts a surface
        needs to report progress rather than only the verdict."""
        return _hooks_trust_breakdown(codex_home=self.codex_home)

    def attention_config_paths(self, project_root: Path) -> tuple[Path, ...]:
        """``~/.codex/config.toml`` — it carries both hook registration and the
        ``[hooks.state]`` approval record the inbox's firing verdict reads, and
        Codex writes it itself (approving a hook is a write to it), which is
        exactly the change no revision reports."""

        return (self.codex_paths.config_path,)

    def _hooks_registration_check(
        self,
        *,
        authoring: bool = False,
        dry_runs: dict[str, codex_toml.CodexTomlRefused | None] | None = None,
    ) -> ReadyCheck:
        """Verify the ``pre_call`` PreToolUse attribution hook is registered in
        ``~/.codex/config.toml``.

        Without it, the per-subagent ``subagent_session_id`` is never injected, so
        Codex subagents fall back to the shared active-brief slot, which admits
        one id-less subagent at a time: a second parallel subagent's
        ``comm.get_brief`` is refused. ``Fix MCP Routing`` re-writes the hook
        registration, so it is the repair action; in the authoring checkout,
        which offers no action, the next skill compose writes it."""
        if _legacy_hook_launches(codex_home=self.codex_home):
            condition = (
                "The global Codex configuration launches OpenPhysics hooks without Python's -P flag. "
                "Codex requires approval again after the commands change."
            )
            remedy = "Run 'Fix MCP Routing' and approve the updated hooks in Codex."
            return self._hooks_row(
                ReadyCheck(
                    id="hooks_registration",
                    label="Attribution hooks",
                    status="warning",
                    message=condition,
                    remedy=remedy,
                    setup_action_id=f"{self.provider_name}.{self.fix_mcp_routing_action_id}",
                ),
                condition=condition,
                authoring=authoring,
                authoring_message=f"{condition} Run 'Fix MCP Routing' in a research project to update the hooks.",
                dry_runs=dry_runs,
            )
        if _pre_call_hook_registered(codex_home=self.codex_home):
            return ReadyCheck(
                id="hooks_registration",
                label="Attribution hooks",
                status="ready",
                message="~/.codex/config.toml registers the OpenPhysics PreToolUse attribution hook.",
            )
        condition = (
            "~/.codex/config.toml is missing the OpenPhysics PreToolUse "
            "attribution hook (openphysics.hooks.pre_call). The shared "
            "active-brief slot admits one id-less subagent at a time, so a "
            "second parallel subagent's get_brief is refused."
        )
        row = ReadyCheck(
            id="hooks_registration",
            label="Attribution hooks",
            status="blocking",
            severity="error",
            message=f"{condition} Run 'Fix MCP Routing' to register the hooks.",
            setup_action_id=f"{self.provider_name}.{self.fix_mcp_routing_action_id}",
        )
        return self._hooks_row(
            row,
            condition=condition,
            authoring=authoring,
            dry_runs=dry_runs,
            authoring_message=(
                "~/.codex/config.toml does not yet register the OpenPhysics "
                "PreToolUse attribution hook; the next skill compose registers "
                "it (Codex hooks are machine-global and self-gate to "
                "OpenPhysics research projects)."
            ),
        )

    def _advisory_hooks_check(
        self,
        *,
        authoring: bool = False,
        dry_runs: dict[str, codex_toml.CodexTomlRefused | None] | None = None,
    ) -> ReadyCheck:
        """Report registration of the advisory/liveness hooks (``main_identity``,
        ``turn_start``, ``turn_end``, ``subagent_stop``) in ``~/.codex/config.toml``.

        Distinct from the attribution row: these are non-load-bearing. Identity and
        completion degrade to a backstop (identity backfill, the durable
        ``agent_sessions.brief_id`` completion path); turn-liveness has no backstop
        but is purely cosmetic (a stale presence dot, no state or gate). So a missing
        registration warns rather than blocks, and ``Fix MCP Routing`` re-registers
        them. ``subagent_stop`` is the one that drives a Codex subagent's target from
        ``inflight`` to its terminal verdict."""
        if _advisory_hooks_registered(codex_home=self.codex_home):
            return ReadyCheck(
                id="advisory_hooks",
                label="Liveness/advisory hooks",
                status="ready",
                message=(
                    "~/.codex/config.toml registers the OpenPhysics liveness/advisory "
                    "hooks (identity, turn liveness, subagent completion)."
                ),
            )
        condition = (
            "~/.codex/config.toml is missing one or more OpenPhysics "
            "liveness/advisory hooks (main_identity / turn_start / turn_end / "
            "subagent_stop). Agent presence and subagent-completion notices "
            "degrade to their backstops until registered"
        )
        row = ReadyCheck(
            id="advisory_hooks",
            label="Liveness/advisory hooks",
            status="warning",
            message=f"{condition}; run 'Fix MCP Routing'.",
            setup_action_id=f"{self.provider_name}.{self.fix_mcp_routing_action_id}",
        )
        return self._hooks_row(
            row,
            condition=f"{condition}.",
            authoring=authoring,
            dry_runs=dry_runs,
            authoring_message=(
                "~/.codex/config.toml does not yet register the OpenPhysics "
                "liveness/advisory hooks; the next skill compose registers "
                "them (Codex hooks are machine-global and self-gate to "
                "OpenPhysics research projects)."
            ),
        )

    def _hooks_row(
        self,
        row: ReadyCheck,
        *,
        condition: str,
        authoring: bool,
        authoring_message: str,
        dry_runs: dict[str, codex_toml.CodexTomlRefused | None] | None = None,
    ) -> ReadyCheck:
        """A hook row that is not ready, against the hooks write it depends on:
        as it stands where the write can be made (in the authoring checkout
        with no action, saying the next compose registers the hooks), and in
        its refused state where the editor refuses it. ``dry_runs`` holds the
        dry run of one readiness pass, so the two hook rows ask it once."""
        global_config = self.codex_paths.config_path
        if dry_runs is None:
            dry_runs = {}
        if "hooks" not in dry_runs:
            dry_runs["hooks"] = codex_toml.can_apply(global_config, _hooks_edit())
        refusal = dry_runs["hooks"]
        if refusal is None:
            if authoring:
                row.setup_action_id = None
                row.message = authoring_message
            return row
        return self._refused_row(
            row,
            condition=condition,
            refusal=refusal,
            path=global_config,
            file="global",
            authoring=authoring,
        )

    def _routing_checks(self, project_root: Path) -> list[ReadyCheck]:
        """MCP routing readiness over the effective openphysics entry.

        Routing now lives in ``<project>/.codex/config.toml`` (project layer);
        a project entry overrides a same-named global entry once the workspace
        is trusted. Readiness reads the project entry first and
        falls back to the global entry (legacy / pre-migration), reporting which
        layer serves the routing so the per-project model is observable.
        """
        normalized_project_root = project_root.resolve()
        project_config = project_codex_config_path(project_root)
        global_config = self.codex_paths.config_path
        action_id = f"{self.provider_name}.{self.fix_mcp_routing_action_id}"
        try:
            entry, mode = self._effective_openphysics_entry(project_root)
        except codex_toml.CodexTomlRefused as refusal:
            # The guarded read refused one of the two files: the row names it,
            # and its remedy is the repair of that file.
            if refusal.path == Path(global_config):
                failed, which = global_config, "global"
            else:
                failed, which = project_config, "project"
            self._logger().error(
                "provider.codex",
                "provider_readiness_check_failed",
                "Failed to evaluate Codex MCP routing readiness.",
                context={
                    "provider": self.provider_name,
                    "id": "mcp_routing",
                    "project_config": project_config,
                    "global_config": global_config,
                    "exception_type": type(refusal).__name__,
                    "exception": str(refusal),
                },
            )
            return [
                ReadyCheck(
                    id="mcp_routing",
                    label="MCP routing",
                    status="blocking",
                    message=f"Codex MCP routing could not be read: {refusal}.",
                    setup_action_id=action_id,
                    remedy=_REPAIR_REMEDIES[(which, False)].format(path=failed),
                )
            ]
        except Exception as exc:
            self._logger().error(
                "provider.codex",
                "provider_readiness_check_failed",
                "Failed to evaluate Codex MCP routing readiness.",
                context={
                    "provider": self.provider_name,
                    "id": "mcp_routing",
                    "project_config": project_config,
                    "global_config": global_config,
                    "exception_type": type(exc).__name__,
                    "exception": str(exc),
                },
            )
            return [
                ReadyCheck(
                    id="mcp_routing",
                    label="MCP routing",
                    status="blocking",
                    message=f"Codex MCP routing could not be read: {exc}",
                    setup_action_id=action_id,
                )
            ]

        transport_check = self._mcp_transport_readiness_check(entry)

        # No openphysics entry in either layer — routing is not configured.
        if entry is None:
            condition = (
                f"No openphysics MCP server entry in {project_config} or the "
                "global Codex config."
            )
            return [
                self._routing_row(
                    ReadyCheck(
                        id="mcp_routing",
                        label="MCP routing",
                        status="blocking",
                        message=f"{condition} Run 'Fix MCP Routing' to write per-project routing.",
                        setup_action_id=action_id,
                    ),
                    condition=condition,
                    project_root=project_root,
                ),
                transport_check,
            ]

        # HTTP transport: the project-root routing check does not apply — HTTP MCP
        # is a shared remote endpoint whose project routing is the server's
        # responsibility, not the client's TOML. HTTP is ``approximate``
        # /non-blocking; let ``mcp_transport`` carry the warning.
        if self._entry_is_http(entry):
            return [
                ReadyCheck(
                    id="mcp_routing",
                    label="MCP routing",
                    status="warning",
                    message=(
                        "Codex MCP routing not applicable to HTTP transport; "
                        "the shared remote endpoint handles project routing. "
                        "See mcp_transport for the documented HTTP degradation."
                    ),
                ),
                transport_check,
            ]

        current_target, target_source = self._routing_target_from_entry(entry)

        if current_target == normalized_project_root:
            # An env-only entry pointing at a non-existent project must
            # report blocking (legacy
            # "invalid") rather than silently allowing the server to create the
            # project on startup. The same existence guard applies to
            # args-explicit routing — a missing project root is broken either way.
            if not current_target.exists():
                if target_source == "env":
                    message = (
                        f"Codex MCP routing points at {current_target} via "
                        f"OPENPHYSICS_PROJECT_ROOT, but the directory does "
                        f"not exist; resolve the env-only routing before proceeding."
                    )
                else:
                    message = (
                        f"Codex MCP routing points at {current_target}, but "
                        f"the directory does not exist."
                    )
                return [
                    ReadyCheck(
                        id="mcp_routing",
                        label="MCP routing",
                        status="blocking",
                        message=message,
                        setup_action_id=action_id,
                    ),
                    transport_check,
                ]
            if legacy_mcp_args(entry.get("args")):
                condition = "The effective Codex MCP entry launches OpenPhysics without Python's -P flag."
                return [
                    self._routing_row(
                        ReadyCheck(
                            id="mcp_routing",
                            label="MCP routing",
                            status="warning",
                            message=condition,
                            remedy="Run 'Fix MCP Routing' to update the launch command.",
                            setup_action_id=action_id,
                        ),
                        condition=condition,
                        project_root=project_root,
                    ),
                    transport_check,
                ]
            if mode == "project":
                return [
                    ReadyCheck(
                        id="mcp_routing",
                        label="MCP routing",
                        status="ready",
                        message=(
                            f"Per-project Codex MCP routing points at "
                            f"{normalized_project_root}."
                        ),
                    ),
                    transport_check,
                ]
            # Correctly routed, but via the legacy global entry — works once the
            # workspace is trusted, yet a stale global entry mis-routes any other
            # workspace. Nudge migration to a per-project entry without blocking.
            condition = (
                f"Codex MCP routing for {normalized_project_root} is served "
                "by the global entry."
            )
            return [
                self._routing_row(
                    ReadyCheck(
                        id="mcp_routing",
                        label="MCP routing",
                        status="warning",
                        message=(
                            f"{condition} Run 'Fix MCP Routing' to write a "
                            "per-project entry in <project>/.codex/config.toml."
                        ),
                        setup_action_id=action_id,
                    ),
                    condition=condition,
                    project_root=project_root,
                ),
                transport_check,
            ]

        if current_target is None:
            message = (
                f"The {mode} openphysics MCP entry has no complete project-root target."
            )
        else:
            message = (
                f"Codex MCP routing points at {current_target}, "
                f"not {normalized_project_root}."
            )

        return [
            self._routing_row(
                ReadyCheck(
                    id="mcp_routing",
                    label="MCP routing",
                    status="blocking",
                    message=message,
                    setup_action_id=action_id,
                ),
                condition=message,
                project_root=project_root,
            ),
            transport_check,
        ]

    def _routing_row(
        self, row: ReadyCheck, *, condition: str, project_root: Path
    ) -> ReadyCheck:
        """A routing row that offers 'Fix MCP Routing', against the edit the
        routing depends on: the project entry. As it stands where that edit
        can be made; in its refused state where the editor refuses the entry.
        The global entry's removal is cleanup the action reports, and no row
        asks it."""
        project_config = project_codex_config_path(project_root)
        refusal = codex_toml.can_apply(
            project_config, self._project_entry_edit(project_root)
        )
        if refusal is None:
            return row
        return self._refused_row(
            row, condition=condition, refusal=refusal, path=project_config, file="project"
        )

    def _read_openphysics_entry(self, config_path: Path) -> dict[str, Any] | None:
        """Return the ``[mcp_servers.openphysics]`` table from ``config_path``, or
        ``None`` when the file is absent or has no such entry (an
        ``mcp_servers`` that is not a table holds none). The file is read
        through the Codex TOML editor's guarded read, which raises
        :class:`~openphysics.providers.codex_toml.CodexTomlRefused` for a file
        it refuses, so the caller can report "could not be read"."""
        config = codex_toml.read_toml_file(config_path)
        if config is None:
            return None
        servers = config.get("mcp_servers")
        entry = servers.get("openphysics") if isinstance(servers, dict) else None
        return entry if isinstance(entry, dict) else None

    def _effective_openphysics_entry(
        self, project_root: Path
    ) -> tuple[dict[str, Any] | None, str]:
        """Resolve the openphysics MCP entry Codex would actually use, project
        layer first (it overrides the same-named global entry once trusted).

        Returns ``(entry, mode)`` with ``mode`` in ``{"project", "global", "none"}``.
        """
        project_entry = self._read_openphysics_entry(project_codex_config_path(project_root))
        if project_entry is not None:
            return project_entry, "project"
        global_entry = self._read_openphysics_entry(self.codex_paths.config_path)
        if global_entry is not None:
            return global_entry, "global"
        return None, "none"

    def _routing_target_from_entry(
        self, entry: dict[str, Any]
    ) -> tuple[Path | None, str | None]:
        """Extract ``(project_root, source)`` from a stdio openphysics entry.

        ``source`` is ``"args"`` for an explicit ``--project-root`` argument or
        ``"env"`` when only ``OPENPHYSICS_PROJECT_ROOT`` carries it; ``None`` when
        no target resolves. A stdio entry without a ``command`` yields no target.
        """
        command = entry.get("command")
        if not isinstance(command, str) or not command:
            return None, None
        named, project_root = self._project_root_arg(entry.get("args"))
        if named:
            # The server takes an explicit argument before the environment, so
            # one that cannot be resolved leaves the entry with no target.
            return (project_root, "args") if project_root is not None else (None, None)
        env = entry.get("env")
        if isinstance(env, dict):
            env_project_root = env.get("OPENPHYSICS_PROJECT_ROOT")
            if isinstance(env_project_root, str) and env_project_root:
                resolved = _resolved_root(env_project_root)
                if resolved is not None:
                    return resolved, "env"
        return None, None

    def _entry_is_http(self, entry: dict[str, Any]) -> bool:
        """True iff the openphysics MCP entry is HTTP transport (``url`` set)."""
        url = entry.get("url")
        return isinstance(url, str) and bool(url)

    def _mcp_transport_readiness_check(self, entry: dict[str, Any] | None) -> ReadyCheck:
        """Report whether the effective Codex MCP server uses stdio
        (recommended) or HTTP transport.

        Stdio reports ``ready`` (capability matrix row: ``exact``); HTTP reports
        ``warning`` with the Layer-1-only-no-process-isolation rationale
        (``approximate``). A missing/incomplete entry reports ``unknown`` so the
        readiness surface stays informative without blocking.
        """
        if entry is None:
            return ReadyCheck(
                id=self.mcp_transport_check_id,
                label="MCP transport",
                status="unknown",
                message="Codex MCP transport unknown (no openphysics server entry).",
            )
        # Codex distinguishes stdio (``command``) from HTTP (``url``)
        # MCP servers in ``config.toml`` per `developers.openai.com/codex/mcp`.
        url = entry.get("url")
        command = entry.get("command")
        if isinstance(url, str) and url:
            return ReadyCheck(
                id=self.mcp_transport_check_id,
                label="MCP transport",
                status="warning",
                message=(
                    "Codex MCP transport is HTTP (approximate). Layer-1 "
                    "subagent attribution is the only correctness backstop; "
                    "the per-subagent process-isolation guarantee is absent. "
                    "Stdio transport is the recommended default."
                ),
            )
        if isinstance(command, str) and command:
            return ReadyCheck(
                id=self.mcp_transport_check_id,
                label="MCP transport",
                status="ready",
                message=(
                    "Codex MCP transport is stdio (exact). Per-subagent "
                    "MCP server processes provide a redundant guarantee on "
                    "top of Layer-1 subagent attribution."
                ),
            )
        return ReadyCheck(
            id=self.mcp_transport_check_id,
            label="MCP transport",
            status="unknown",
            message="Codex MCP transport unknown (openphysics entry has neither command nor url).",
        )

    def setup_actions(self) -> list[SetupAction]:
        return [
            SetupAction(
                id=f"{self.provider_name}.{self.fix_mcp_routing_action_id}",
                label="Fix MCP Routing",
                provider=self.provider_name,
                requires_confirmation=True,
                description=(
                    "Removes the OpenPhysics files, entries and guidance blocks of "
                    "other harnesses from this project. Then writes the OpenPhysics "
                    "server entry into this project's .codex/config.toml, its tools "
                    "approved without asking while Auto-approve OpenPhysics tools is "
                    "on. In the config.toml of your Codex home, which every Codex "
                    "project on this machine reads, it removes an older OpenPhysics "
                    "server entry, adds .git and .openphysics to project_root_markers "
                    "and registers the OpenPhysics hooks."
                ),
            )
        ]

    def initial_setup_action_ids(self) -> tuple[str, ...]:
        return (f"{self.provider_name}.{self.fix_mcp_routing_action_id}",)

    def run_setup_action(self, action_id: str, project_root: Path) -> SetupActionResult:
        if action_id != self.fix_mcp_routing_action_id:
            raise ValueError(f"Unsupported Codex setup action: {action_id}")

        from openphysics.authoring_mode import detect_authoring_mode

        if detect_authoring_mode(project_root):
            raise ValueError(
                "Codex provider setup is unavailable in the OpenPhysics authoring "
                "checkout; setup applies only to initialized research projects."
            )

        # The project entry is asked of the editor before the retire pass takes
        # anything: a project file it refuses stops the pass and both steps on
        # the entry, so nothing is retired and neither entry is touched.
        normalized_root = project_root.resolve()
        entry_edit = self._project_entry_edit(normalized_root)
        project_config = project_codex_config_path(normalized_root)
        entry_refusal = codex_toml.can_apply(project_config, entry_edit)

        # 0. Retire first: the other harnesses' OpenPhysics artifacts and
        #    config entries go before Codex is wired, and the result rides in
        #    the message and the metadata — and in the message of a failure
        #    raised after it. The machine-global registrations below are not a
        #    project's to retire.
        if entry_refusal is None:
            retired = _retire.retire_previous_harness(project_root, incoming=_retire.CODEX)
        else:
            retired = SetupActionResult(action_id=_retire.RETIRE_STEP_ID, message="")
        retire_clause, retire_metadata = _retire.retire_report(retired)
        with _retire.carrying_retire_clause(retire_clause):
            return self._write_mcp_routing(
                project_root,
                action_id=action_id,
                retired=retired,
                retire_clause=retire_clause,
                retire_metadata=retire_metadata,
                entry_edit=entry_edit,
                entry_refusal=entry_refusal,
            )

    def _write_mcp_routing(
        self,
        project_root: Path,
        *,
        action_id: str,
        retired: SetupActionResult,
        retire_clause: str,
        retire_metadata: dict[str, Any],
        entry_edit: codex_toml.BoundOperation,
        entry_refusal: codex_toml.CodexTomlRefused | None,
    ) -> SetupActionResult:
        """The routing action's own writes, after the retire pass.

        A refused edit is kept and the action goes on to the next step; once
        the hooks are written, the refusals are raised together as one
        :class:`~openphysics.errors.OpenPhysicsError`. Any other exception ends
        the action where it is raised. ``changed_files`` names each file once,
        when the action wrote it.
        """
        normalized_root = project_root.resolve()
        changed_files: list[Path] = [*retired.changed_files]
        refusals: list[tuple[codex_toml.CodexTomlRefused, Path, str]] = []

        def wrote(path: Path) -> None:
            # One file under two spellings (a Codex home linked to the
            # project's .codex) is named once.
            if not any(_harness_files.same_file(path, named) for named in changed_files):
                changed_files.append(path)

        project_config_path = project_codex_config_path(normalized_root)
        global_config_path = self.codex_paths.config_path
        legacy_hooks = _legacy_hook_launches(codex_home=self.codex_home)
        command, args = self._mcp_server_command(normalized_root)
        # Whether the project's entry was written and the hooks registered:
        # each chooses its half of the message. Whether the global file was
        # written at all (the hooks, the markers, a stale entry's removal)
        # decides the sentence on restarting Codex.
        entry_written = False
        hooks_registered = False
        global_written = False

        # 1. Per-project routing is the source of truth: write
        #    <project>/.codex/config.toml [mcp_servers.openphysics].
        # 2. Migrate: retire any stale global [mcp_servers.openphysics] so the two
        #    layers cannot disagree (project entry overrides global, but a leftover
        #    global entry mis-routes during the untrusted-first-session window).
        #    The global entry is removable only because the project entry
        #    overrides it, so it is removed only once that entry stands, only
        #    when its command line carries the OpenPhysics server module (an
        #    entry of that name without it is the user's), and never where the
        #    project's file is the global one.
        if entry_refusal is not None:
            refusals.append((entry_refusal, project_config_path, "project"))
        else:
            try:
                entry_written, _text = codex_toml.apply(project_config_path, entry_edit)
            except codex_toml.CodexTomlRefused as refusal:
                refusals.append((refusal, project_config_path, "project"))
            else:
                if entry_written:
                    wrote(project_config_path)
                if not _harness_files.same_file(project_config_path, global_config_path) and (
                    self._global_entry_is_ours(global_config_path)
                ):
                    try:
                        removed, _text = codex_toml.apply(
                            global_config_path, codex_toml.bind(codex_toml.remove_mcp_entry)
                        )
                    except codex_toml.CodexTomlRefused as refusal:
                        refusals.append((refusal, global_config_path, "global"))
                    else:
                        if removed:
                            global_written = True
                            wrote(global_config_path)

        # 3. Recognize .openphysics as a project-root marker (global, once-per-machine).
        # 4. Register OpenPhysics attribution hooks in the global config. Hooks
        #    are global by design: pre_call's matcher names only the
        #    OpenPhysics MCP write tools and
        #    log_write self-gates on .openphysics presence, so neither fires
        #    outside an OpenPhysics workspace, and one machine-wide approval
        #    covers every project.
        # Both depend on neither entry, and their readiness rows offer this
        # action, so they are written whatever became of the entry.
        for write_global in (ensure_project_root_markers, _register_codex_hooks):
            try:
                _path, written, *_text = write_global(codex_home=self.codex_home)
            except codex_toml.CodexTomlRefused as refusal:
                refusals.append((refusal, global_config_path, "global"))
                continue
            if written:
                global_written = True
                hooks_registered = hooks_registered or write_global is _register_codex_hooks
                wrote(global_config_path)

        if refusals:
            raise OpenPhysicsError(self._action_error(refusals))

        from openphysics.project import ProjectPaths

        auto_whitelist = bool(
            (ProjectPaths(normalized_root).load_config().get("integration") or {}).get(
                "auto_whitelist_tools", True
            )
        )
        whitelist_note = (
            'tools pre-approved (default_tools_approval_mode = "approve")'
            if auto_whitelist
            else "tools left to per-call approval (auto-whitelist declined)"
        )
        written_entry = (
            f"Wrote per-project Codex MCP routing to {project_config_path} ({whitelist_note})"
        )
        held_entry = (
            f"{project_config_path} already holds the per-project Codex MCP routing "
            f"({whitelist_note})"
        )
        if entry_written and hooks_registered:
            message = (
                f"{written_entry} and registered OpenPhysics attribution hooks in the "
                "global config."
            )
        elif hooks_registered:
            message = (
                f"{held_entry}; OpenPhysics attribution hooks were registered in the "
                "global config."
            )
        else:
            message = (
                f"{written_entry if entry_written else held_entry}; the global config "
                "already holds the OpenPhysics attribution hooks."
            )
        if entry_written or global_written:
            message += (
                " Restart or reload Codex if it does not pick up the change immediately."
            )
        if legacy_hooks and hooks_registered:
            message += " Approve the updated OpenPhysics hooks in Codex."
        return SetupActionResult(
            action_id=action_id,
            message=message + retire_clause,
            changed_files=changed_files,
            metadata={
                "project_root": str(normalized_root),
                "command": command,
                "args": args,
                "project_config": str(project_config_path),
                **retire_metadata,
            },
        )

    def _global_entry_is_ours(self, global_config: Path) -> bool:
        """Whether the global file holds an ``mcp_servers.openphysics`` entry
        whose command line carries the OpenPhysics server module, read as the
        retire pass reads a project entry. A file the guarded read refuses holds
        none that can be told to be ours."""
        try:
            parsed = codex_toml.read_toml_file(global_config)
        except codex_toml.CodexTomlRefused:
            return False
        return _retire._carries_server_module(_retire._codex_mcp_table(parsed))

    def _action_error(
        self, refusals: list[tuple[codex_toml.CodexTomlRefused, Path, str]]
    ) -> str:
        """The routing action's error for the refusals it met, in the order it
        met them: each refusal's message, a full stop, then its remedy; a
        refusal whose message and hand edit equal an earlier one's is left out,
        and several are joined by a space. The retire clause is the caller's to
        add."""
        parts: list[str] = []
        seen: set[tuple[str, str | None]] = set()
        for refusal, path, file in refusals:
            key = (str(refusal), refusal.hand_edit)
            if key in seen:
                continue
            seen.add(key)
            remedy = self._refusal_remedy(refusal, path=path, file=file, log_cause=True)
            sentence = _sentence(refusal)
            parts.append(f"{sentence}." if remedy is None else f"{sentence}. {remedy}")
        return " ".join(parts)

    def match_change_attribution(
        self,
        change_rows: list[dict[str, Any]],
        observed_sessions: list[ObservedSession],
        *,
        should_stop: Callable[[], bool] | None = None,
    ) -> list[ChangeAttribution]:
        results: list[ChangeAttribution] = []
        candidate_index = CandidateIndex(
            self._collect_candidates(observed_sessions),
            timestamp=lambda candidate: candidate[1].timestamp,
        )

        for change_row in change_rows:
            if should_stop is not None and should_stop():
                # A daemon told to stop returns what it has scored so far; the
                # caller does not apply a partial pass.
                return results
            change_id = str(change_row.get("change_id") or change_row.get("id") or "")
            change_labels = self._extract_labels(change_row)
            change_time = self._extract_change_time(change_row)

            scored: list[_ScoredCandidate] = []
            for session, call, call_labels in candidate_index.in_window(change_time):
                score = 0.0
                overlap = sorted(set(change_labels) & set(call_labels))
                if overlap:
                    score += 4.0
                elif change_labels and call_labels:
                    score -= 1.0

                time_delta_seconds = None
                if change_time and call.timestamp:
                    time_delta_seconds = abs((change_time - call.timestamp).total_seconds())
                    if time_delta_seconds > CHANGE_ATTRIBUTION_WINDOW_SECONDS:
                        # Out of the window is out of the field: a write an hour
                        # from the row did not produce it, and a row left with no
                        # candidate stays `unattributed`.
                        continue
                    score += max(0.0, 2.0 - min(time_delta_seconds, 120.0) / 60.0)
                elif change_time is None:
                    score += 0.25

                if score > 0.0:
                    scored.append(
                        _ScoredCandidate(
                            score=score,
                            call=call,
                            session=session,
                            labels=overlap or call_labels,
                            time_delta_seconds=time_delta_seconds,
                        )
                    )

            scored.sort(key=lambda item: item.score, reverse=True)
            if not scored:
                results.append(
                    ChangeAttribution(
                        change_id=change_id,
                        status="unattributed",
                        explanation="No visible Codex transcript tool call matched this change row.",
                    )
                )
                continue

            best = scored[0]
            runner_up = scored[1] if len(scored) > 1 else None
            margin = best.score - runner_up.score if runner_up else best.score

            # The score budget is 4.0 for a label overlap and up to 2.0 for time
            # proximity (full within the same second, spent at two minutes).
            # `certain` therefore asks for a shared label, a call within ~30s of
            # the row, and a clear field.
            if best.score >= 5.5 and margin >= 2.5:
                status = "certain"
            elif best.score >= 4.0 and margin >= 1.0:
                status = "probable"
            else:
                status = "ambiguous"
                # When multiple retries of the same tool share the same session and
                # turn (e.g. two failed batch-writes before a successful one), all
                # candidates score identically on labels, leaving a low margin.  If
                # every close-scoring candidate unanimously points to the same turn
                # we can still attribute with probable confidence.
                if best.score >= 4.0:
                    close = [c for c in scored if c.score >= best.score - 1.0]
                    if (
                        len({c.session.session_id for c in close}) == 1
                        and len({c.call.turn_id for c in close if c.call.turn_id}) == 1
                    ):
                        status = "probable"

            ambiguity: AttributionAmbiguity | None = None
            if status == "ambiguous":
                ambiguity = "runner_up" if runner_up is not None else "low_score"

            tool_name = best.call.tool_id()
            labels_note = f" labels={best.labels}" if best.labels else ""
            delta_note = (
                f" delta={best.time_delta_seconds:.1f}s"
                if best.time_delta_seconds is not None
                else ""
            )
            explanation = f"Matched Codex call {tool_name}{labels_note}{delta_note}."
            if ambiguity == "runner_up":
                explanation += " Another transcript call scored similarly."

            results.append(
                ChangeAttribution(
                    change_id=change_id,
                    status=status,
                    explanation=explanation,
                    session_id=best.session.session_id if status != "unattributed" else None,
                    turn_id=best.call.turn_id if status in {"certain", "probable"} else None,
                    tool_call_id=best.call.call_id if status in {"certain", "probable"} else None,
                    matched_labels=best.labels,
                    time_delta_seconds=best.time_delta_seconds,
                    ambiguity=ambiguity,
                )
            )

        return results

    def _resolve_source_id(self, source_id: str) -> Path:
        candidates: list[Path] = []
        for root in self.codex_paths.transcript_roots:
            if not root.exists():
                continue
            for path in rollout_paths((root,)):
                if path.stem == source_id or plain_name(path).removesuffix(".jsonl") == source_id:
                    return path
                header = self._immutable_source_header(path.resolve())
                if header.session_id == source_id:
                    candidates.append(path)
            if candidates:
                return max(candidates, key=lambda candidate: rollout_identity(candidate) or ("", "", ""))
        raise FileNotFoundError(source_id)

    def _ensure_turn(
        self,
        turns: "OrderedDict[str, ObservedTurn]",
        turn_id: str | None,
        timestamp,
    ) -> ObservedTurn:
        effective_turn_id = turn_id or f"synthetic-{len(turns) + 1}"
        turn = turns.setdefault(effective_turn_id, ObservedTurn(turn_id=effective_turn_id))
        turn.started_at = turn.started_at or timestamp
        if turn.status == "unknown":
            turn.status = "in_progress"
        return turn

    def _message_text(self, payload: dict[str, Any]) -> str:
        content = payload.get("content", [])
        parts: list[str] = []
        for item in content:
            if not isinstance(item, dict):
                continue
            text = item.get("text")
            if isinstance(text, str):
                parts.append(text)
        return "\n".join(parts).strip()

    def _subagent_spawn_metadata(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        """The spawn facts a subagent rollout header records about itself.

        A subagent header marks itself twice: ``thread_source`` and a
        ``source.subagent.thread_spawn`` map, which repeats the parent thread
        and carries the role and nickname the parent staffed. A main-thread
        header instead carries ``source`` as a plain string, and its
        ``originator`` is the same value a subagent's is, so neither
        distinguishes the two. Returns ``None`` for a header that is not a
        subagent's.
        """
        source = payload.get("source")
        subagent = source.get("subagent") if isinstance(source, dict) else None
        thread_spawn = subagent.get("thread_spawn") if isinstance(subagent, dict) else None
        if not isinstance(thread_spawn, dict):
            if not isinstance(subagent, dict) and payload.get("thread_source") != "subagent":
                return None
            thread_spawn = {}
        parent = payload.get("parent_thread_id") or thread_spawn.get("parent_thread_id")
        role = payload.get("agent_role") or thread_spawn.get("agent_role")
        # Codex records the staffed MEMBER name ("openphysics-" + role_set_key)
        # while every session-row writer speaks bare role-set keys; an
        # unprefixed name is not our vocabulary and claims no role at all.
        if isinstance(role, str) and role.startswith("openphysics-"):
            role = role[len("openphysics-"):]
        else:
            role = None
        nickname = payload.get("agent_nickname") or thread_spawn.get("agent_nickname")
        return {
            "parent_session_id": parent if isinstance(parent, str) and parent else None,
            "role": role if isinstance(role, str) and role else None,
            "nickname": nickname if isinstance(nickname, str) and nickname else None,
        }

    def _mcp_call_result(self, result: Any) -> tuple[str | None, bool]:
        """The text output and error flag of one ``mcp_tool_call_end`` result.

        Codex reports the MCP response as a Rust ``Result``: ``Ok`` carries the
        content blocks and its own ``isError``, ``Err`` a transport-level
        failure. A result in neither form is a call whose outcome the
        transcript cannot vouch for, which is reported as an error.
        """
        if isinstance(result, dict):
            ok = result.get("Ok")
            if isinstance(ok, dict):
                content = ok.get("content")
                texts = []
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and isinstance(block.get("text"), str):
                            texts.append(block["text"])
                return "\n".join(texts) if texts else None, bool(ok.get("isError"))
            error = result.get("Err")
            if error is not None:
                if isinstance(error, dict) and isinstance(error.get("message"), str):
                    return error["message"], True
                return error if isinstance(error, str) else json.dumps(error), True
        return None, True

    def _delegation_event_id(
        self,
        session_id: str,
        payload: dict[str, Any],
        timestamp,
        index: int,
    ) -> str:
        child = payload.get("child_session_id") or payload.get("session_id") or payload.get("agent_id") or "unknown"
        stamp = timestamp.isoformat() if timestamp is not None else f"synthetic-{index + 1}"
        return f"{session_id}:{child}:{stamp}"

    def _as_string_list(self, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            return [value] if value else []
        if isinstance(value, list):
            return [item for item in value if isinstance(item, str) and item]
        return []

    def _mcp_server_command(self, project_root: Path) -> tuple[str, list[str]]:
        # The daemon writes the Codex MCP config, and the daemon is by
        # construction already running under the interpreter that has
        # openphysics installed. sys.executable is therefore the correct
        # command to write into the harness config; Codex will spawn the
        # MCP server under the same interpreter that runs the daemon.
        return sys.executable, ["-P", "-m", "openphysics.mcp.server", "--project-root", str(project_root)]

    def _project_root_arg(self, args: Any) -> tuple[bool, Path | None]:
        """Whether ``args`` names a ``--project-root`` (either form), and the
        root it names, resolved; ``None`` for one that cannot be resolved."""
        if not isinstance(args, list):
            return False, None
        for index, item in enumerate(args):
            if not isinstance(item, str):
                continue
            if item == "--project-root" and index + 1 < len(args) and isinstance(args[index + 1], str):
                return True, _resolved_root(args[index + 1])
            if item.startswith("--project-root="):
                value = item.split("=", 1)[1]
                if value:
                    return True, _resolved_root(value)
        return False, None

    def _openphysics_mcp_entry(self, project_root: Path) -> tuple[str, list[str], bool]:
        """Resolved ``[mcp_servers.openphysics]`` ingredients for ``project_root``:
        launch command/args plus the consent-gated auto-whitelist flag. Mirrors
        the Claude Code split: the transport entry is always written; the
        per-tool auto-approval (the whitelist) is gated on the consent flag
        (``integration.auto_whitelist_tools``). Single source for the project
        config entry and the per-role agent files."""
        command, args = self._mcp_server_command(project_root.resolve())
        from openphysics.project import ProjectPaths

        integration = ProjectPaths(project_root).load_config().get("integration") or {}
        return command, args, bool(integration.get("auto_whitelist_tools", True))

    def _project_entry_edit(self, project_root: Path) -> codex_toml.BoundOperation:
        """The project's ``[mcp_servers.openphysics]`` entry for ``project_root``,
        bound for the Codex TOML editor with the keys OpenPhysics owns in it
        (:data:`_OPENPHYSICS_MCP_ENTRY_KEYS`): the editor sets or removes those
        and keeps every other key a person put in the entry."""
        command, args, auto_whitelist = self._openphysics_mcp_entry(project_root)
        return codex_toml.bind(
            codex_toml.set_mcp_entry,
            _openphysics_mcp_entry_values(
                command=command, args=args, auto_whitelist=auto_whitelist
            ),
            _OPENPHYSICS_MCP_ENTRY_KEYS,
        )

    def _write_project_mcp_entry(
        self, project_root: Path, *, config_root: Path | None = None
    ) -> tuple[Path, str]:
        """Write the per-project ``[mcp_servers.openphysics]`` entry into
        ``<project>/.codex/config.toml`` through the Codex TOML editor
        (idempotent; everything else in the file is kept as it stands).

        Each trusted workspace runs its own correctly-routed MCP server, so the
        entry's ``--project-root`` always points at the project itself. A project
        entry overrides a same-named global entry once the workspace is trusted
        (``config/src/merge.rs``); every field the entry needs is written so a
        stale global-only field cannot leak in via table merge. The keys
        OpenPhysics owns in the entry are set or removed and every other key a
        person put there stays. Returns the
        file's path and the hash of the text it then holds; raises
        :class:`~openphysics.providers.codex_toml.CodexTomlRefused` for an edit
        the editor will not make, with the file as it stood. A file that is a
        link, or sits under one, is edited where the link leads.
        """
        config_path = project_codex_config_path(config_root or project_root)
        _wrote, text = codex_toml.apply(config_path, self._project_entry_edit(project_root))
        return config_path, stable_hash({"content": text})

    def _refusal_remedy(
        self,
        refusal: codex_toml.CodexTomlRefused,
        *,
        path: Path,
        file: str,
        authoring: bool = False,
        log_cause: bool = False,
    ) -> str | None:
        """What a person does about a refused edit of the Codex config at
        ``path`` (``file`` is ``project`` or ``global``), read from the refusal:
        the hand-edit remedy where it carries a hand edit; none for a
        ``readback`` or an ``edit_too_long``, whose cause is logged under the
        event ``codex_config_<reason>`` where ``log_cause`` says the edit was
        attempted; otherwise the repair remedy
        for that file, worded for the authoring checkout there (an
        ``edit_too_large`` among them)."""
        if refusal.hand_edit:
            return _hand_edit_remedy(path, refusal.hand_edit)
        if refusal.reason in _UNREMEDIED_REASONS:
            if log_cause:
                self._log_refusal(f"codex_config_{refusal.reason}", refusal)
            return None
        return _REPAIR_REMEDIES[(file, authoring)].format(path=path)

    def _log_refusal(self, event: str, refusal: codex_toml.CodexTomlRefused) -> None:
        """Log a refused edit as a warning, with the exception it was made
        from where there is one."""
        context: dict[str, Any] = {"reason": refusal.reason, "path": str(refusal.path)}
        cause = refusal.__cause__
        if cause is not None:
            context["exception_type"] = type(cause).__name__
            context["exception"] = str(cause)
        self._logger().warning("provider.codex", event, str(refusal), context=context)

    def _refused_config_target(
        self,
        refusal: codex_toml.CodexTomlRefused,
        *,
        target_id: str,
        artifact_kind: str,
        path: Path,
        file: str,
        authoring: bool,
        readiness_impact: str,
        notes: list[str],
    ) -> RenderTarget:
        """The render target of a Codex config edit the editor refused: the
        file is left as it stands and the target is ``manual``, its notes
        leading with the refusal and its remedy."""
        self._log_refusal(f"{target_id.split('.', 1)[1]}_not_written", refusal)
        remedy = self._refusal_remedy(refusal, path=path, file=file, authoring=authoring)
        lead = f"{_sentence(refusal)}." if remedy is None else f"{_sentence(refusal)}. {remedy}"
        return RenderTarget(
            target_id=target_id,
            artifact_kind=artifact_kind,
            bundle_id=None,
            role_target=None,
            destination=str(path),
            format="toml",
            write_policy="manual",
            content_hash=None,
            visibility_status="unsupported",
            setup_required=True,
            readiness_impact=readiness_impact,
            compatibility_notes=[lead, *notes],
        )

    def _refused_row(
        self,
        row: ReadyCheck,
        *,
        condition: str,
        refusal: codex_toml.CodexTomlRefused,
        path: Path,
        file: str,
        authoring: bool = False,
    ) -> ReadyCheck:
        """``row`` in the state its edit was refused: the row's condition and
        the refusal's message, the refusal's remedy, and its action kept only
        where that remedy is the repair of the file."""
        row.message = f"{condition} {_sentence(refusal)}."
        row.remedy = self._refusal_remedy(refusal, path=path, file=file, authoring=authoring)
        if authoring or not _offers_action(refusal):
            row.setup_action_id = None
        return row

    def _collect_candidates(
        self,
        observed_sessions: list[ObservedSession],
    ) -> list[tuple[ObservedSession, ToolCallObservation, list[str]]]:
        candidates: list[tuple[ObservedSession, ToolCallObservation, list[str]]] = []
        for session in observed_sessions:
            if session.membership_status != "member" or session.project_root is None:
                continue
            for call in session.all_tool_calls():
                if call.is_error:
                    # A failed call wrote nothing, so it cannot have produced a
                    # row; admitting it only muddies retry-after-error patterns.
                    continue
                if not any(
                    call.matches_tool_id(tool_id) for tool_id in CHANGE_WRITE_TOOL_IDS
                ):
                    # A read cannot have produced a `change_log` row, so a read
                    # naming the row's label is a coincidence, not evidence.
                    continue
                candidates.append((session, call, self._extract_labels(call.parsed_arguments)))
        return candidates

    def _extract_change_time(self, change_row: dict[str, Any]):
        for key in ("changed_at", "created_at", "timestamp", "ts", "updated_at"):
            value = change_row.get(key)
            if isinstance(value, str):
                parsed = parse_timestamp(value)
                if parsed is not None:
                    return parsed
        return None

    def _extract_labels(self, payload: Any) -> list[str]:
        labels: set[str] = set()

        def visit(value: Any, *, key: str | None = None) -> None:
            if isinstance(value, dict):
                for child_key, child_value in value.items():
                    visit(child_value, key=child_key)
                return
            if isinstance(value, list):
                for child in value:
                    visit(child, key=key)
                return
            if not isinstance(value, str):
                return
            if key in _LABEL_KEYS and value:
                labels.add(value)
                return
            if value.startswith("draft:") or _UPPER_LABEL_RE.match(value):
                labels.add(value)

        visit(payload)
        return sorted(labels)

    def _current_open_turn_id(self, session: ObservedSession) -> str | None:
        for turn in reversed(session.turns):
            if turn.status == "in_progress":
                return turn.turn_id
        return None

    def _logger(self) -> ProjectLogger:
        if self.logger is None:
            return NullProjectLogger()  # type: ignore[return-value]
        return self.logger
