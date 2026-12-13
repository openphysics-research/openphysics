"""Claude Code provider adapter.

The transcript-related module constants live in ``transcripts.py`` and
the CLAUDE.md ``@``-import helpers in ``setup_actions.py``; this file
carries the :class:`ClaudeCodeAdapter` class plus the rendering helpers
that coordinate the bundle-emit pipeline.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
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
from openphysics.providers._attribution import (
    CHANGE_ATTRIBUTION_WINDOW_SECONDS,
    CHANGE_WRITE_TOOL_IDS,
    CandidateIndex,
)
from openphysics.providers import _harness_files, _retire
from openphysics.providers._frontmatter import yaml_scalar
from openphysics.providers._pointers import (
    pointer_reference,
    pointer_skill_paths,
    substitute_pointers,
)
from openphysics.providers.base import (
    AttributionAmbiguity,
    ChangeAttribution,
    HookFiringSurface,
    ObservedDelegationEvent,
    ObservedSession,
    ObservedTurn,
    ParseContinuation,
    ProviderAdapter,
    ProviderCapabilities,
    RenderTarget,
    SetupActionResult,
    ToolCallObservation,
    TranscriptDiscovery,
    TranscriptMessage,
    TranscriptSource,
    json_loads_maybe,
    parse_timestamp,
    read_transcript_lines,
)
from openphysics.providers.claude_code_paths import (
    project_transcript_dir,
    resolve_claude_code_paths,
)
from openphysics.providers.model_catalog import (
    CLAUDE_CODE_EFFORT_CANDIDATES,
    CLAUDE_CODE_MODEL_ALIASES,
    CLAUDE_CODE_MODEL_CANDIDATES,
    CLAUDE_CODE_STAFFING_PRESETS,
)

from openphysics.providers.root_guidance import guidance_write_refusal
from openphysics.providers._module_launch import legacy_mcp_args, managed_mcp_args

from .hooks_settings import (
    FIX_THE_FILE as _FIX_THE_FILE,
    json_file_absent as _json_file_absent,
    load_json_object_or_refuse as _load_json_object_or_refuse,
    _not_an_object,
    hooks_settings_path as _hooks_settings_path,
    merge_claude_hooks_settings as _merge_claude_hooks_settings,
    pre_call_hook_registered as _pre_call_hook_registered,
    update_json_object as _update_json_object,
    write_claude_hooks_settings as _write_claude_hooks_settings,
)
from .setup_actions import (
    MCP_JSON_SERVER_KEY as _MCP_JSON_SERVER_KEY,
    OPENPHYSICS_CLAUDE_MD_IMPORT,
    SETTINGS_LOCAL_ALLOW_RULE as _SETTINGS_LOCAL_ALLOW_RULE,
    SETTINGS_LOCAL_SERVER as _SETTINGS_LOCAL_SERVER,
    ensure_claude_md_import as _ensure_claude_md_import,
    has_openphysics_import as _has_openphysics_import,
)
from .transcripts import (
    _LABEL_KEYS,
    _PRIMARY_LABEL_KEYS,
    _TRANSCRIPT_ENCODING,
    _UPPER_LABEL_RE,
    _ScoredCandidate,
)

# Documented role-colour palette for Claude Code agent files.
# Order is stable; deterministic hash-based fallbacks use it for unknown
# role ids. v0.1 ships Claude Code's eight supported colour names.
_COLOR_PALETTE: tuple[str, ...] = (
    "red",
    "blue",
    "green",
    "yellow",
    "purple",
    "orange",
    "pink",
    "cyan",
)


# Default per-role colour assignment. The 14-subagent roster exceeds
# the palette size, so a few roles deliberately share a default colour.
# Concrete staffing configurations get an advisory describing the
# collisions (surfaced via the canon bundle's compatibility_notes);
# collisions are advisory rather than generation failures.
_ROLE_COLORS: dict[str, str] = {
    "orchestrator": "blue",
    "assistant": "purple",
    "assistant-orchestrator": "purple",
    "calculator": "cyan",
    "calculator-critic": "orange",
    "coder": "blue",
    "coder-critic": "orange",
    "digester": "green",
    "digester-critic": "yellow",
    "writer": "pink",
    "writer-critic": "red",
    "editor": "blue",
    "reviewer": "yellow",
    "curator": "green",
    "scout": "cyan",
    "cartographer": "pink",
    "analyst": "purple",
}


# The dropdown candidates, the alias map, and the effort levels live in the
# shared catalog module (`openphysics.providers.model_catalog`), the
# authoritative location for every hand-maintained model and effort list.

# Claude Code built-in tools every OpenPhysics subagent needs to function:
# - Read / Grep / Glob: inspection of the project tree and search across files.
# - Bash: shell calls (running tests, scripts, Wolframscript wrappers, etc.).
# - Edit / Write: durable on-disk output (calculation directories, notes,
#   code files). The `Agent` tool is deliberately omitted from subagents so
#   they cannot recursively spawn further subagents.
# - Skill: the native catalog stays visible so users can author skills for
#   subagent roles; the bundle's own skills block is the curated set the
#   role acts from, and reader-set scoping is curation, not access control.
_SUBAGENT_BUILTIN_TOOLS: tuple[str, ...] = (
    "Bash",
    "Edit",
    "Glob",
    "Grep",
    "Read",
    "Skill",
    "Write",
)

# Claude Code exposes MCP tools as `mcp__<server>__<safe_name>` where the
# server name comes from the MCP registration (`openphysics`) and
# ``safe_name`` is the registered tool id with dots replaced by
# underscores (see ``openphysics.mcp.server._wrap_for_fastmcp``).
_MCP_SERVER_NAME = "openphysics"

#: The note of a ``CLAUDE.md`` the import line could not be written into;
#: ``{reason}`` is the operating system's, the codec's, or the words for a file
#: that is not a regular file or is larger than 16 MiB.
_CLAUDE_MD_NOT_WRITTEN = (
    "{path} could not be written ({reason}), so the OpenPhysics import line is "
    "not installed."
)

#: The root guidance row for a ``CLAUDE.md`` that is not UTF-8; ``{target}`` is
#: the file's name.
_ROOT_GUIDANCE_UNDECODABLE = (
    "{target} cannot be read as UTF-8, so whether it holds the OpenPhysics "
    "import line cannot be told; the next compose leaves it untouched."
)


_ROOT_GUIDANCE_IMPORT_NOT_WRITABLE = (
    "OpenPhysics root guidance is not imported by {path}, and the file cannot "
    "be written ({reason})."
)
_ROOT_GUIDANCE_IMPORT_BY_HAND = (
    "Make {path} a file OpenPhysics can write and recompose, or add the line "
    "`{import_line}` to it by hand."
)


def _claude_md_not_written(path: Path, exc: OSError) -> str:
    """The note for a ``CLAUDE.md`` the import write raised ``exc`` over."""
    return _CLAUDE_MD_NOT_WRITTEN.format(path=path, reason=exc.strerror or exc)


def _claude_mcp_tool_name(tool_id: str) -> str:
    """Render a canonical OpenPhysics tool id as its Claude Code MCP form."""
    safe = tool_id.replace(".", "_")
    return f"mcp__{_MCP_SERVER_NAME}__{safe}"


def _render_subagent_tools(composed_tool_ids: Iterable[str]) -> list[str]:
    """Compose the per-subagent ``tools:`` allowlist for Claude Code.

    Combines the documented built-in tools every subagent needs with the
    composer's per-role MCP tool list, translated to Claude Code's
    ``mcp__<server>__<safe_name>`` shape.
    """
    tools: list[str] = list(_SUBAGENT_BUILTIN_TOOLS)
    seen: set[str] = set(tools)
    for tool_id in composed_tool_ids:
        tool_id = str(tool_id).strip()
        if not tool_id:
            continue
        rendered = _claude_mcp_tool_name(tool_id)
        if rendered in seen:
            continue
        tools.append(rendered)
        seen.add(rendered)
    return tools


def _capability_tool_alias_map() -> dict[str, str]:
    """Map each capability tool alias to its canonical namespaced ``tool_id``.

    Claude Code's ``allowed-tools:`` needs the namespaced id in MCP wire form;
    the shared registry helper owns the alias resolution (the same map the
    compositor uses to inject ``provides_tools`` into role tool lists).
    """
    from ...mcp.server import capability_tool_alias_map  # lazy: avoids an import cycle.

    return dict(capability_tool_alias_map())


def _render_capability_allowed_tools(
    provides_tools: Iterable[str],
    alias_map: dict[str, str],
) -> tuple[list[str], list[str]]:
    """Translate capability tool aliases into Claude Code ``allowed-tools`` entries.

    Returns ``(rendered, unknown)``: ``rendered`` is the deduplicated,
    order-preserving list of ``mcp__openphysics__*`` names; ``unknown`` names any
    alias with no registry match. Routing the aliases through the same
    :func:`_claude_mcp_tool_name` rendering the role ``tools:`` list uses keeps
    the two allow-list surfaces consistent. An unresolved alias is surfaced by
    the caller as a diagnostic rather than silently dropped.
    """
    rendered: list[str] = []
    unknown: list[str] = []
    seen: set[str] = set()
    for alias in provides_tools:
        alias = str(alias).strip()
        if not alias:
            continue
        tool_id = alias_map.get(alias)
        if tool_id is None:
            unknown.append(alias)
            continue
        name = _claude_mcp_tool_name(tool_id)
        if name in seen:
            continue
        rendered.append(name)
        seen.add(name)
    return rendered, unknown


def _safe_role_id(bundle_id: str) -> str:
    """Extract role_id from a legacy bundle_id (e.g. 'role.curator'); fallback for missing fields."""
    for prefix in ("staff.", "role.", "subagent."):
        if bundle_id.startswith(prefix):
            return bundle_id[len(prefix):]
    return bundle_id


def _agent_name(role_id: str) -> str:
    """Convert a role_id to a Claude Code agent name (kebab-case, openphysics-prefixed)."""
    return f"openphysics-{role_id.lower().replace('_', '-')}"


def _write_if_changed(path: Path, content: str) -> bool:
    """Write ``content`` to ``path`` only if the on-disk bytes differ.

    Skipping the rewrite when nothing changed avoids spurious mtime bumps that
    cascade into SSE state-changed signals and downstream UI refreshes. The
    write itself is an ordinary in-place one, like every other adapter write.
    """
    encoded = content.encode("utf-8")
    if _harness_files.read_bytes(path) == encoded:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    cannot = _harness_files.write_bytes(path, encoded)
    if cannot is not None:
        raise cannot.as_oserror()
    return True


def _capability_skill_name(standalone_id: str) -> str:
    """File stem for a capability / guide / persona skill under .claude/skills/."""
    return standalone_skill_stem(standalone_id)


#: The roots a Claude Code pointer reference is cut back to. `.claude/` is
#: where the harness discovers a skill; `.openphysics/` catches anything that
#: renders outside that tree.
_CLAUDE_POINTER_MARKERS = (".claude/", ".openphysics/")


def _substitute_claude_pointers(
    bundle: Any,
    pointer_paths: Mapping[str, Path],
) -> str:
    """Replace ``<!-- pointer-target:<id> -->`` markers with Claude Code references."""
    return substitute_pointers(
        str(bundle.body),
        lambda pointer_id: pointer_reference(
            pointer_paths, pointer_id, _CLAUDE_POINTER_MARKERS
        ),
    )


def _format_capability_skill_md(
    *,
    name: str,
    description: str,
    body: str,
    allowed_tools: tuple[str, ...] = (),
) -> str:
    """Emit a Claude Code SKILL.md with name + description (+allowed-tools) frontmatter."""
    parts = [
        "---\n",
        f"name: {yaml_scalar(name)}\n",
        f"description: {yaml_scalar(description)}\n",
    ]
    if allowed_tools:
        parts.append("allowed-tools:\n")
        for tool_id in allowed_tools:
            parts.append(f"  - {yaml_scalar(tool_id)}\n")
    parts.append("---\n\n")
    parts.append(f"{body.strip()}\n")
    return "".join(parts)


@dataclass(frozen=True, slots=True)
class StandaloneSkillRender:
    """One capability/guide standalone rendered to its final SKILL.md bytes."""

    stem: str
    content: str
    unknown_aliases: tuple[str, ...] = ()


def render_standalone_skill(
    bundle: Any,
    *,
    capability_alias_map: Mapping[str, str] | None = None,
) -> StandaloneSkillRender:
    """Turn a ``capability_standalone`` / ``guide_standalone`` bundle into the
    exact bytes :meth:`ClaudeCodeAdapter.render_skill_artifacts` writes for it.

    The write loop calls this rather than formatting inline, so there is one
    render path: the drift guard can format a bundle composed with substitution
    sentinels and get a template of the very bytes the writer produces.
    ``capability_alias_map`` is the write loop's cached alias map; omitting it
    builds one.
    """
    is_guide = getattr(bundle, "bundle_kind", None) == "guide_standalone"
    standalone_id = (
        getattr(bundle, "guide_id", None) if is_guide
        else getattr(bundle, "capability_id", None)
    ) or _safe_role_id(str(bundle.bundle_id))
    stem = _capability_skill_name(standalone_id)
    description = getattr(bundle, "skill_summary", None) or str(bundle.title)
    bundle_provides = tuple(getattr(bundle, "provides_tools", ()) or ())
    alias_map = capability_alias_map
    if bundle_provides and alias_map is None:
        alias_map = _capability_tool_alias_map()
    allowed_tools, unknown_aliases = _render_capability_allowed_tools(
        bundle_provides,
        dict(alias_map or {}),
    )
    content = _format_capability_skill_md(
        name=stem,
        description=description,
        body=str(bundle.body),
        allowed_tools=tuple(allowed_tools),
    )
    return StandaloneSkillRender(
        stem=stem,
        content=content,
        unknown_aliases=tuple(unknown_aliases),
    )


def _render_canon_claude_md(canon_body: str) -> str:
    """Render CLAUDE.md from the composed ``canon.root`` body.

    CLAUDE.md is inherited by every Claude Code subagent, so it carries only the
    globally-shared root guidance: the flat, predicate-expanded canon body.
    Role-specific bodies live in each subagent's own
    ``.claude/agents/<name>.md``; the main agent's persona is delivered as its
    own skill, not here.
    """
    body = canon_body.strip()
    return (body + "\n") if body else ""


def _agent_color(role_id: str) -> str:
    """Resolve a role to its documented colour, with a deterministic fallback.

    Known role ids use the curated v0.1 mapping. Unknown role ids (user-authored)
    get a deterministic palette slot derived from the role id hash so two
    runs of the same project produce the same colour.
    """
    if role_id in _ROLE_COLORS:
        return _ROLE_COLORS[role_id]
    digest = hashlib.sha1(role_id.encode("utf-8")).digest()
    index = int.from_bytes(digest[:4], "big") % len(_COLOR_PALETTE)
    return _COLOR_PALETTE[index]


def _check_role_color_collisions(role_ids: Iterable[str]) -> list[str]:
    """Return advisory strings describing role-colour reuse, if any.

    Colour is a UI-only attribute (Claude Code uses it to tint subagent
    output in its UI); Claude Code itself does not require uniqueness.
    Collisions return an advisory the caller surfaces through
    ``compatibility_notes``; nothing raises.
    """
    seen: dict[str, str] = {}
    collisions: list[tuple[str, str, str]] = []
    for role_id in role_ids:
        if not role_id:
            continue
        colour = _agent_color(role_id)
        prior = seen.get(colour)
        if prior is not None and prior != role_id:
            collisions.append((colour, prior, role_id))
        else:
            seen[colour] = role_id
    if not collisions:
        return []
    details = "; ".join(
        f"'{prior}' and '{conflicting}' both → {colour}"
        for colour, prior, conflicting in collisions
    )
    return [f"Role-colour reuse in current staffing: {details}."]


def _resolve_model(model: str | None) -> str:
    """Render an OpenPhysics staffing model value as a Claude Code model string.

    Empty is the panel's default choice: inherit the dispatching session's
    model. A recognized coarse alias normalizes through the catalog map;
    anything else passes through verbatim — Claude Code accepts aliases and
    full ids alike in the subagent `model:` field and validates them itself,
    so the staffing panel's free-text promise (any string the harness accepts
    works) holds without this adapter keeping a complete model list.
    """
    if not model:
        return "inherit"
    return CLAUDE_CODE_MODEL_ALIASES.get(model.lower(), model)


def _build_agent_description(bundle: Any, delegation_summaries: list[str]) -> str:
    """Concise description for the Agent tool's subagent listing.

    The composed delegation summaries joined, falling back to the bundle title
    — the same text the Codex and OpenCode adapters advertise for the member.
    """
    if delegation_summaries:
        return "; ".join(delegation_summaries)
    role_ids: tuple[str, ...] = tuple(getattr(bundle, "roles", ()) or ())
    return str(
        getattr(bundle, "title", None)
        or (role_ids[0] if role_ids else "OpenPhysics agent")
    )


def _build_agent_frontmatter(
    bundle: Any,
    role_summaries: dict[str, Any] | None = None,
) -> str:
    """Build YAML frontmatter for a subagent's ``.claude/agents/<name>.md``.

    Reads model, color, and role list from the bundle's member_* fields
    (populated by the compositor when ``bundle_kind == 'staff'``).
    """
    role_ids: tuple[str, ...] = tuple(getattr(bundle, "roles", ()) or ())
    name = (
        getattr(bundle, "member_name", None)
        or _agent_name(getattr(bundle, "role_id", None) or _safe_role_id(str(bundle.bundle_id)))
    )
    primary_role = role_ids[0] if role_ids else (getattr(bundle, "role_id", None) or "")
    color = _agent_color(primary_role)
    model = _resolve_model(getattr(bundle, "member_model", None))
    effort = getattr(bundle, "member_effort", None)

    delegation_summaries: list[str] = []
    if role_summaries:
        for rid in role_ids:
            meta = role_summaries.get(rid, {})
            if isinstance(meta, dict):
                ds = meta.get("delegation_summary")
                if isinstance(ds, str) and ds:
                    delegation_summaries.append(ds)

    description = _build_agent_description(bundle, delegation_summaries)

    composed_tool_ids = tuple(getattr(bundle, "composed_tool_ids", ()) or ())
    tools = _render_subagent_tools(composed_tool_ids)
    preload_capability_ids = tuple(
        getattr(bundle, "preload_capability_ids", ()) or ()
    )

    lines = ["---", f"name: {name}", "description: |"]
    for desc_line in description.splitlines():
        lines.append(f"  {desc_line}")
    lines.append(f"tools: {', '.join(tools)}")
    if preload_capability_ids:
        skill_names = [_capability_skill_name(cap_id) for cap_id in preload_capability_ids]
        lines.append(f"skills: [{', '.join(skill_names)}]")
    lines.append(f"model: {yaml_scalar(model)}")
    if effort:
        # Claude Code overrides the session effort for this subagent; omitting
        # the field inherits it (sub-agents.md `effort` default).
        lines.append(f"effort: {yaml_scalar(str(effort))}")
    lines.append(f"color: {color}")
    lines.append("---")
    return "\n".join(lines)


def _safe_target_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("_") or "bundle"


class ClaudeCodeAdapter(ProviderAdapter):
    provider_name = "claude_code"
    provider_display_name = "Claude Code"
    skill_command_prefix = "/"
    create_mcp_config_action_id = "create_mcp_config"

    def __init__(
        self,
        claude_home: Path | None = None,
        logger: ProjectLogger | None = None,
    ) -> None:
        self.claude_paths = resolve_claude_code_paths(claude_home=claude_home)
        self.logger = logger
        #: Per transcript, the state the last incremental parse ended in.
        self._continuations: dict[Path, ParseContinuation] = {}

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            skill_command_prefix=self.skill_command_prefix,
            skills="exact",
            native_delegation="exact",
            transcript_observation="exact",
            parallel_dispatch=True,
            context_policies={
                "fresh": "exact",
                "inherit_minimal": "approximate",
                "inherit_full": "approximate",
                "resume_existing": "advisory_only",
            },
            notes=[
                "Subagent instruction bundles are rendered as native Claude Code agent definitions "
                "at .claude/agents/ with genuine role-scoped instruction isolation.",
                "Main bundle instructions are rendered to .openphysics/generated/claude_code/CLAUDE.md "
                "(workspace-wide; not role-scoped).",
                "Per-project MCP configuration via .mcp.json eliminates global routing conflicts.",
            ],
            model_candidates=list(CLAUDE_CODE_MODEL_CANDIDATES),
            effort_candidates=list(CLAUDE_CODE_EFFORT_CANDIDATES),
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
                for preset in CLAUDE_CODE_STAFFING_PRESETS
            ],
        )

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
        return render_standalone_skill(bundle).content

    def render_skill_artifacts(
        self,
        bundle_set: Any,
        paths: Any,
        *,
        staffing: Any = None,  # accepted for API compatibility; unused now (member info is on each bundle)
        role_summaries: dict[str, Any] | None = None,
        canon_body: str = "",
    ) -> list[RenderTarget]:
        """Render v2 composition bundles as Claude Code provider artifacts.

        - Each enabled subagent staff bundle (``bundle_kind == "staff"`` and
          ``member_slot == "subagent"``) → ``<native_root>/.claude/agents/<member_name>.md``
          (Claude Code spawns these via the Agent tool).
        - Each main staff bundle → one
          ``<native_root>/.claude/skills/<stem>/SKILL.md`` per stem the
          compositor assigned it (``openphysics-assistant``,
          ``openphysics-orchestrator``, and ``openphysics`` for a merged
          joint-AO persona). Never written under ``.claude/agents/`` because
          Claude Code would treat any file there as spawnable, allowing the
          orchestrator to spawn a copy of itself.
        - Each capability standalone bundle (``bundle_kind == "capability_standalone"``) →
          ``<native_root>/.claude/skills/<cap_name>/SKILL.md``.
        - The canon ``CLAUDE.md`` (the flat authored root guidance; no role
          bodies) is synthesized at ``<generated_dir>/claude_code/CLAUDE.md``
          and is inherited by every subagent.

        ``paths.provider_native_root`` is the workspace root in project mode
        and a sandbox under ``.tmp/native/`` in authoring mode so the
        install repo never accrues stray ``.claude/`` content.
        """
        native_root = paths.provider_native_root
        agents_canonical_dir = paths.agents_dir / "claude_code"
        agents_native_dir = native_root / ".claude" / "agents"
        skills_native_dir = native_root / ".claude" / "skills"
        main_agent_dir = paths.generated_dir
        canon_dir = paths.generated_dir / "claude_code"
        targets: list[RenderTarget] = []
        current_agent_names: set[str] = set()
        current_skill_stems: set[str] = set()
        # Built on first capability render; resolves provides_tools aliases to
        # canonical tool_ids for the Claude Code allow-list.
        capability_alias_map: dict[str, str] | None = None

        # Deterministic role-colour collision check against the actual
        # set of subagent bundles being rendered. A single staff member may
        # carry multiple roles; only the primary role drives the colour, so
        # we compare primary roles across distinct subagent bundles.
        subagent_primary_roles: list[str] = []
        for bundle in bundle_set:
            if getattr(bundle, "bundle_kind", None) != "staff":
                continue
            if getattr(bundle, "member_slot", None) != "subagent":
                continue
            roles_seq: tuple[str, ...] = tuple(getattr(bundle, "roles", ()) or ())
            primary = roles_seq[0] if roles_seq else (
                getattr(bundle, "role_id", None) or _safe_role_id(str(bundle.bundle_id))
            )
            if primary:
                subagent_primary_roles.append(primary)
        color_collision_advisories = _check_role_color_collisions(
            subagent_primary_roles
        )

        # Index the skill each pointer target renders to, so a body can
        # substitute a reference against the path the agent will read.
        pointer_paths = pointer_skill_paths(
            bundle_set, lambda stem: skills_native_dir / stem / "SKILL.md"
        )

        for bundle in bundle_set:
            kind = getattr(bundle, "bundle_kind", None)
            if kind == "staff":
                slot = getattr(bundle, "member_slot", None)
                if slot == "subagent":
                    name = getattr(bundle, "member_name", None) or _agent_name(
                        bundle.role_id or _safe_role_id(bundle.bundle_id)
                    )
                    current_agent_names.add(name)

                    frontmatter = _build_agent_frontmatter(
                        bundle, role_summaries=role_summaries
                    )
                    body = _substitute_claude_pointers(bundle, pointer_paths)
                    content = f"{frontmatter}\n\n{body.strip()}\n"

                    # Canonical OpenPhysics adapter output location.
                    # The same bytes are
                    # mirrored to the Claude-Code-native location so the
                    # subagent mechanism finds them at runtime.
                    agents_canonical_dir.mkdir(parents=True, exist_ok=True)
                    canonical_destination = agents_canonical_dir / f"{name}.md"
                    _harness_files.write_text_or_raise(canonical_destination, content)

                    agents_native_dir.mkdir(parents=True, exist_ok=True)
                    native_destination = agents_native_dir / f"{name}.md"
                    _harness_files.write_text_or_raise(native_destination, content)

                    targets.append(
                        RenderTarget(
                            target_id=f"claude_code.agent.{bundle.bundle_id}",
                            artifact_kind="custom_agent_definition",
                            bundle_id=bundle.bundle_id,
                            role_target=bundle.role_id,
                            destination=str(canonical_destination),
                            format="claude_agent_markdown",
                            write_policy="overwrite",
                            content_hash=stable_hash({"content": content}),
                            visibility_status="exact",
                            setup_required=False,
                            readiness_impact="skills",
                            compatibility_notes=[
                                "Claude Code agent definition provides genuine role-scoped instruction isolation.",
                                f"Mirrored to {native_destination} for Claude Code's native subagent reader.",
                            ],
                        )
                    )
                elif slot == "main":
                    # The composed main persona is a skill: one standalone
                    # SKILL.md per stem the compositor assigned this bundle —
                    # `openphysics-<main role>`, plus the bare `openphysics`
                    # entry point when one member carries both main roles.
                    # Never under `.claude/agents/`, where Claude Code would
                    # treat it as spawnable and let the orchestrator spawn a
                    # copy of itself.
                    body = _substitute_claude_pointers(bundle, pointer_paths)
                    for stem, description in getattr(bundle, "main_skill_stems", ()):
                        current_skill_stems.add(stem)
                        content = _format_capability_skill_md(
                            name=stem,
                            description=description,
                            body=body,
                            allowed_tools=(),
                        )
                        skill_dir = skills_native_dir / stem
                        skill_dir.mkdir(parents=True, exist_ok=True)
                        destination = skill_dir / "SKILL.md"
                        _write_if_changed(destination, content)
                        targets.append(
                            RenderTarget(
                                target_id=f"claude_code.main_skill.{stem}",
                                artifact_kind="main_agent_persona",
                                bundle_id=bundle.bundle_id,
                                role_target=bundle.role_id,
                                destination=str(destination),
                                format="claude_skill_markdown",
                                write_policy="overwrite",
                                content_hash=stable_hash({"content": content}),
                                visibility_status="advisory_only",
                                setup_required=False,
                                readiness_impact="skills",
                                compatibility_notes=[
                                    "Claude Code skill at .claude/skills/"
                                    f"{stem}/SKILL.md; the main session invokes "
                                    "it to take its role.",
                                    "Claude Code exposes no per-agent skill "
                                    "catalog, so the persona skills are "
                                    "discoverable to subagents as well; the "
                                    "narrow summary is the mitigation.",
                                ],
                            )
                        )

            elif kind in ("capability_standalone", "guide_standalone"):
                # A guide and a capability both render as a standalone
                # .claude/skills/openphysics-<id>/SKILL.md; their id spaces are
                # kept disjoint by load-time validation.
                is_guide = kind == "guide_standalone"
                # A main-slot persona renders under this stem, so the persona
                # is what the harness discovers there (the compositor decided
                # it; see `InstructionBundle.superseded_by_main`).
                if getattr(bundle, "superseded_by_main", False):
                    continue
                if (
                    tuple(getattr(bundle, "provides_tools", ()) or ())
                    and capability_alias_map is None
                ):
                    capability_alias_map = _capability_tool_alias_map()
                rendered = render_standalone_skill(
                    bundle, capability_alias_map=capability_alias_map
                )
                stem = rendered.stem
                content = rendered.content
                unknown_aliases = rendered.unknown_aliases
                current_skill_stems.add(stem)
                skill_dir = skills_native_dir / stem
                skill_dir.mkdir(parents=True, exist_ok=True)
                destination = skill_dir / "SKILL.md"
                _harness_files.write_text_or_raise(destination, content)
                standalone_visibility = "exact"
                invoker = (
                    "the user invokes this guide" if is_guide else "agents invoke this skill"
                )
                standalone_notes = [
                    "Claude Code skill at .claude/skills/<name>/SKILL.md; "
                    f"{invoker} on demand by name.",
                ]
                if unknown_aliases:
                    standalone_visibility = "advisory_only"
                    owner = "guide" if is_guide else "capability"
                    standalone_notes.append(
                        "Unresolved tool alias(es) "
                        f"{', '.join(sorted(unknown_aliases))}: no MCP tool carries "
                        "that `capability_tool_name`, so it was omitted from "
                        f"`allowed-tools`. Fix the {owner}'s `provides_tools` list."
                    )
                targets.append(
                    RenderTarget(
                        target_id=f"claude_code.skill.{bundle.bundle_id}",
                        artifact_kind="skill_file" if is_guide else "capability_reference",
                        bundle_id=bundle.bundle_id,
                        role_target=None,
                        destination=str(destination),
                        format="claude_skill_markdown",
                        write_policy="overwrite",
                        content_hash=stable_hash({"content": content}),
                        visibility_status=standalone_visibility,
                        setup_required=False,
                        readiness_impact="skills",
                        compatibility_notes=standalone_notes,
                    )
                )

        # Synthesize the thin canon CLAUDE.md.
        canon_dir.mkdir(parents=True, exist_ok=True)
        canon_destination = canon_dir / "CLAUDE.md"
        canon_content = _render_canon_claude_md(canon_body)
        _harness_files.write_text_or_raise(canon_destination, canon_content)
        # Install the managed `@`-import line into the project root CLAUDE.md
        # so the generated bundle is visible to Claude Code without the user
        # needing to run a separate setup action (see the "adapter
        # generator … installs managed `@` include lines into the adapter-
        # selected root entry file"). In authoring mode the install repo is
        # not a Claude Code research workspace, so we skip the import — the
        # canon bundle still lands under ``.tmp/`` for inspection.
        if not paths.authoring_mode:
            refusal_note: str | None = None
            try:
                root_guidance_path, _root_guidance_changed = _ensure_claude_md_import(
                    native_root
                )
            except OSError as exc:
                # A CLAUDE.md the import write cannot read or write is a manual
                # target, its note naming the reason.
                root_guidance_path = native_root / "CLAUDE.md"
                refusal_note = _claude_md_not_written(root_guidance_path, exc)
            if refusal_note is not None:
                self._logger().warning(
                    "provider.claude_code", "root_guidance_not_written", refusal_note
                )
                targets.append(
                    RenderTarget(
                        target_id="claude_code.root_guidance",
                        artifact_kind="root_project_instructions",
                        bundle_id=None,
                        role_target=None,
                        destination=str(root_guidance_path),
                        format="claude_project_markdown",
                        write_policy="manual",
                        content_hash=None,
                        visibility_status="unsupported",
                        setup_required=True,
                        readiness_impact="skills",
                        compatibility_notes=[
                            refusal_note,
                            "Add the line "
                            f"`{OPENPHYSICS_CLAUDE_MD_IMPORT}` to the CLAUDE.md "
                            "Claude Code reads for this workspace by hand.",
                        ],
                    )
                )
        canon_visibility = "advisory_only" if paths.authoring_mode else "exact"
        canon_setup_required = False
        if paths.authoring_mode:
            canon_notes = [
                "Authoring preview only: the generated CLAUDE.md remains below "
                ".tmp and the source checkout's CLAUDE.md is not changed."
            ]
        else:
            canon_notes = [
                "Project CLAUDE.md imports the generated bundle via "
                f"`{OPENPHYSICS_CLAUDE_MD_IMPORT}`; Claude Code merges it with any "
                "user-authored content automatically."
            ]
        canon_notes.extend(color_collision_advisories)
        targets.append(
            RenderTarget(
                target_id="claude_code.skill.canon",
                artifact_kind="canon_project_instructions",
                bundle_id="canon",
                role_target=None,
                destination=str(canon_destination),
                format="claude_project_markdown",
                write_policy="overwrite",
                content_hash=stable_hash({"content": canon_content}),
                visibility_status=canon_visibility,
                setup_required=canon_setup_required,
                readiness_impact="skills",
                compatibility_notes=canon_notes,
            )
        )

        # Stale-cleanup: remove agent and skill files that are no longer current.
        # Both the canonical OpenPhysics location and the Claude-Code-native
        # mirror are swept so a removed staff entry disappears from both
        # places in one regen.
        for agents_dir in (agents_canonical_dir, agents_native_dir):
            if not _harness_files.kind(agents_dir).is_dir:
                continue
            current_agents = _harness_files.identities(
                path
                for path in (agents_dir / f"{name}.md" for name in current_agent_names)
                if _harness_files.is_link(path)
            )
            for stale in agents_dir.glob("openphysics-*.md"):
                if stale.stem in current_agent_names:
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
        skills_dir = skills_native_dir
        if _harness_files.kind(skills_dir).is_dir:
            # Sweep flat .md files left over from the previous schema; the
            # current layout always uses subdirectories.
            for stale in skills_dir.glob("openphysics-*.md"):
                if _harness_files.kind(stale).is_file:
                    try:
                        stale.unlink()
                    except OSError:
                        pass
            # Drop subdirectories that no longer correspond to a current
            # standalone bundle. The bare `openphysics` stem is ours too, and
            # is named explicitly rather than by a wider glob, which would
            # reach a user skill whose name merely starts with the product's.
            current_skills = _harness_files.identities(
                path
                for path in (skills_dir / stem for stem in current_skill_stems)
                if _harness_files.is_link(path)
            )
            for entry in (*skills_dir.glob("openphysics-*"), skills_dir / "openphysics"):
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
        if _harness_files.kind(main_agent_dir).is_dir:
            for stale in main_agent_dir.glob("main_agent*.md"):
                try:
                    stale.unlink()
                except OSError:
                    pass

        # Per-harness adapter-dir target — emitted on the
        # live path so it does not depend on the thin adapters/ wrapper.
        agents_canonical_dir.mkdir(parents=True, exist_ok=True)
        targets.append(
            RenderTarget(
                target_id="claude_code.adapter_dir",
                artifact_kind="per_harness_adapter_dir",
                bundle_id=None,
                role_target=None,
                destination=str(agents_canonical_dir),
                format="directory",
                write_policy="overwrite",
                content_hash=None,
                visibility_status="exact",
                setup_required=False,
                readiness_impact="adapters",
                compatibility_notes=[
                    "Per-harness adapter dir for claude_code: subagent definitions "
                    "render to the location this harness discovers natively."
                ],
            )
        )

        # Register OpenPhysics hooks in .claude/settings.json. This is the live
        # compose path, so every recompose re-asserts the hooks (idempotent
        # merge); a project initialized before hooks were wired self-heals on
        # its next compose. The pre_call PreToolUse hook is load-bearing:
        # without it, parallel subagents' comm.* calls collide on the legacy
        # active-brief slot (reports/judgments cross-route).
        settings_path, settings_hash = _write_claude_hooks_settings(native_root)
        targets.append(
            RenderTarget(
                target_id="claude_code.hooks_settings",
                artifact_kind="harness_hooks_settings",
                bundle_id=None,
                role_target=None,
                destination=str(settings_path),
                format="json",
                write_policy="merge",
                content_hash=settings_hash,
                visibility_status="exact",
                setup_required=False,
                readiness_impact="skills",
                compatibility_notes=[
                    "PreToolUse hooks (Layer-1 input injection on OpenPhysics MCP "
                    "write tools; observe-only main-thread identity capture on "
                    "workflow.get_status), PostToolUse hook on Write/Edit/NotebookEdit, "
                    "UserPromptSubmit/Stop hooks (main-thread turn liveness), and "
                    "SubagentStop hook (advisory daemon notification)."
                ],
            )
        )

        if not paths.authoring_mode:
            routing = self._upgrade_mcp_launch(Path(paths.root))
            if routing is not None:
                targets.append(routing)
        return targets

    def _upgrade_mcp_launch(self, project_root: Path) -> RenderTarget | None:
        path = project_root / ".mcp.json"

        def upgrade(config: dict[str, Any]) -> bool:
            servers = config.get("mcpServers")
            entry = servers.get(_MCP_JSON_SERVER_KEY) if isinstance(servers, dict) else None
            args = entry.get("args") if isinstance(entry, dict) else None
            if legacy_mcp_args(args):
                entry["args"] = ["-P", *args]
                return True
            return managed_mcp_args(args)

        try:
            managed, _ = _update_json_object(path, ".mcp.json", upgrade)
        except (OpenPhysicsError, OSError) as exc:
            self._logger().warning("provider.claude_code", "mcp_launch_not_upgraded", str(exc))
            return None
        if not managed:
            return None
        digest = _harness_files.file_hash(path)
        return RenderTarget(
            target_id="claude_code.mcp_config",
            artifact_kind="harness_mcp_routing",
            bundle_id=None,
            role_target=None,
            destination=str(path),
            format="json",
            write_policy="merge",
            content_hash=digest if isinstance(digest, str) else None,
            visibility_status="exact",
            setup_required=False,
            readiness_impact="adapters",
        )

    def resolve_instruction_visibility(self, visibility_request: Any) -> dict[str, Any]:
        bundle_id = str(getattr(visibility_request, "bundle_id", None) or "")
        slot = getattr(visibility_request, "member_slot", None)
        if bundle_id.startswith("staff.") and slot == "subagent":
            status = "exact"
            notes = [
                "Claude Code agent definitions at .claude/agents/<name>.md provide "
                "genuine role-scoped instruction isolation.",
            ]
        elif bundle_id.startswith("staff.") and slot == "main":
            status = "advisory_only"
            notes = [
                "Main staff bundle is delivered as the persona skills under "
                ".claude/skills/ (openphysics-assistant, openphysics-orchestrator, "
                "and openphysics for a merged joint-AO persona); the main session "
                "invokes one at the start of a session.",
                "Claude Code exposes no per-agent skill catalog, so those skills "
                "are discoverable to subagents too.",
            ]
        elif bundle_id.startswith("capability."):
            status = "exact"
            notes = ["Capability standalone bundles render to .claude/skills/ as native Claude Code skills."]
        else:
            status = "approximate"
            notes = ["Bundle id namespace is unknown; visibility cannot be guaranteed."]
        return {
            "status": status,
            "bundle_id": bundle_id,
            "notes": notes,
        }

    def resolve_model_effort(self, staff: Any) -> dict[str, Any]:
        """Resolve per-staff-member model/effort settings.

        For subagent staff, model and effort are ``exact``: both are written
        into the agent definition's frontmatter (``model`` / ``effort``), which
        Claude Code applies when it spawns the subagent. For the main staff
        member both are ``advisory_only`` — the user picks them when starting
        the Claude Code session.

        Tolerates the legacy role-keyed shape for forward compatibility with
        any caller that hasn't migrated yet.
        """
        result: dict[str, Any] = {}
        if isinstance(staff, list):
            entries = staff
        elif isinstance(staff, dict):
            entries = [
                {
                    "uid": role_id,
                    "slot": "subagent" if (config or {}).get("assignment") == "subagent" else "main",
                    "model": (config or {}).get("model"),
                    "effort": (config or {}).get("effort"),
                    "roles": [role_id],
                }
                for role_id, config in sorted(staff.items())
            ]
        else:
            entries = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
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
                        "Model is set directly in the Claude Code agent definition frontmatter."
                        if exact
                        else "Model selection is advisory for the main provider session."
                    ),
                },
                "effort": {
                    "requested": entry.get("effort"),
                    "status": "exact" if exact else "advisory_only",
                    "note": (
                        "Effort is set directly in the Claude Code agent definition frontmatter."
                        if exact
                        else "Effort selection is advisory for the main provider session."
                    ),
                },
            }
        return result

    def discover_transcripts(
        self, project_root: Path | None = None
    ) -> TranscriptDiscovery:
        """Discover Claude Code transcript files for the given project root.

        Looks in ~/.claude/projects/{encoded-path}/ for:
        - *.jsonl  (parent session transcripts)
        - **/subagents/agent-*.jsonl  (subagent transcripts)
        """
        if project_root is None:
            return TranscriptDiscovery(complete=False)

        canonical_project = project_root.resolve()

        transcript_dir = project_transcript_dir(self.claude_paths, canonical_project)
        if not transcript_dir.exists():
            return TranscriptDiscovery()

        sources: list[TranscriptSource] = []

        # Parent session transcripts: *.jsonl directly in the project dir.
        for path in sorted(transcript_dir.glob("*.jsonl")):
            sources.append(
                TranscriptSource(
                    provider=self.provider_name,
                    source_id=path.stem,
                    path=path,
                    project_root=canonical_project,
                    membership_status="member",
                    membership_reason="provider_project_directory",
                )
            )

        # Subagent transcripts: {sessionId}/subagents/agent-*.jsonl
        for path in sorted(transcript_dir.glob("*/subagents/agent-*.jsonl")):
            parent_session_id = path.parent.parent.name
            agent_id = path.stem  # e.g. "agent-a10c7d41d9f6dee6f"
            source_id = f"{parent_session_id}/{agent_id}"
            sources.append(
                TranscriptSource(
                    provider=self.provider_name,
                    source_id=source_id,
                    path=path,
                    # The bare agent id is the sidechain's own identity — the id
                    # the PreToolUse hook injects and `agent_sessions` is keyed
                    # by — so the watcher's acceptance check compares the parse
                    # against the same key the MCP side already wrote under.
                    session_id=agent_id.removeprefix("agent-"),
                    parent_session_id=parent_session_id,
                    project_root=canonical_project,
                    membership_status="member",
                    membership_reason="provider_project_directory",
                )
            )

        return TranscriptDiscovery(sources=sources)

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

        if previous_session is None or offset <= 0 or path.stat().st_size < offset:
            # Nothing to extend, or the file shrank under the cursor: read it whole.
            lines, consumed = read_transcript_lines(path, 0, encoding=_TRANSCRIPT_ENCODING)
            session, continuation = self._parse_transcript_lines(path, lines)
        else:
            lines, consumed = read_transcript_lines(path, offset, encoding=_TRANSCRIPT_ENCODING)
            if not lines:
                return previous_session, offset, ""
            carried = self._continuations.get(path)
            if carried is not None and carried.offset != offset:
                carried = None
            session, continuation = self._parse_transcript_lines(
                path, lines, previous_session=previous_session, continuation=carried
            )
        continuation.offset = consumed
        self._continuations[path] = continuation
        return session, consumed, ""

    def _parse_transcript_path(self, path: Path) -> ObservedSession:
        lines = path.read_text(encoding=_TRANSCRIPT_ENCODING).splitlines()
        session, _ = self._parse_transcript_lines(path, lines)
        return session

    def _parse_transcript_lines(
        self,
        path: Path,
        lines: list[str],
        previous_session: ObservedSession | None = None,
        continuation: ParseContinuation | None = None,
    ) -> tuple[ObservedSession, ParseContinuation]:
        """The session ``lines`` describe — extending ``previous_session`` where
        one is given — and the state the parse ended in. With ``continuation``,
        the parse resumes exactly where the one that produced it stopped;
        without one it resumes on the last turn still open."""
        turns: OrderedDict[str, ObservedTurn] = OrderedDict()
        call_index: dict[str, ToolCallObservation] = {}
        current_turn_id: str | None = None
        session_id = path.stem
        started_at = None
        updated_at = None
        cwd: str | None = None
        model: str | None = None
        session_kind = "unknown"
        delegation_events: list[ObservedDelegationEvent] = []
        role_attribution: str | None = None
        subagent_id: str | None = None
        parent_session_id: str | None = None

        # Detect if this is a subagent transcript from its path structure.
        # Pattern: .../projects/{project}/{sessionId}/subagents/agent-{id}.jsonl
        # Read from the path rather than ``session_kind``, which an ``Agent``
        # tool_use rewrites mid-parse.
        is_sidechain = path.parent.name == "subagents"
        if is_sidechain:
            session_kind = "subagent"
            # Seed the per-subagent identity from the filename. Every envelope
            # line also carries it as ``agentId`` (read below), which is
            # authoritative; the stem is the fallback for a transcript whose
            # lines predate that field.
            subagent_id = path.stem.removeprefix("agent-") or None
            session_id = subagent_id or session_id
            # Likewise for the parent link, which the enclosing directory names
            # and every envelope ``sessionId`` repeats.
            parent_session_id = path.parent.parent.name or None
            # Try to read the .meta.json alongside the transcript.
            meta_path = path.with_suffix("").with_suffix(".meta.json")
            if meta_path.exists():
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    agent_type = meta.get("agentType", "")
                    if agent_type:
                        role_attribution = agent_type.lower()
                except Exception:
                    pass
        else:
            # Top-level Claude Code transcripts live directly under the project
            # directory. The only alternative location is the `subagents/`
            # subfolder handled above, so anything else is a user-launched main
            # session even if it never delegates.
            session_kind = "main"

        # Seed state from previous_session for incremental parsing.
        if previous_session is not None:
            session_id = previous_session.session_id
            started_at = previous_session.started_at
            updated_at = previous_session.updated_at
            cwd = previous_session.cwd
            model = previous_session.model
            session_kind = previous_session.session_kind
            role_attribution = previous_session.role_attribution
            subagent_id = previous_session.subagent_id or subagent_id
            parent_session_id = previous_session.parent_session_id or parent_session_id
            delegation_events = list(previous_session.delegation_events)
            for turn in previous_session.turns:
                cloned = ObservedTurn(
                    turn_id=turn.turn_id,
                    started_at=turn.started_at,
                    completed_at=turn.completed_at,
                    status=turn.status,
                    messages=list(turn.messages),
                    tool_calls=list(turn.tool_calls),
                )
                turns[cloned.turn_id] = cloned
                for call in cloned.tool_calls:
                    call_index[call.call_id] = call
            if continuation is None:
                current_turn_id = self._current_open_turn_id(previous_session)
            else:
                current_turn_id = continuation.current_turn_id

        for raw_line in lines:
            if not raw_line.strip():
                continue
            try:
                entry = json.loads(raw_line)
            except json.JSONDecodeError:
                continue

            entry_type = entry.get("type")

            # Extract common envelope metadata.
            timestamp = parse_timestamp(entry.get("timestamp"))
            if timestamp and (updated_at is None or timestamp > updated_at):
                updated_at = timestamp

            # Update session_id and cwd from the envelope of every message.
            # On a subagent transcript ``sessionId`` names the parent thread,
            # so the subagent's own identity comes from ``agentId`` — the same
            # value the PreToolUse hook injects as ``subagent_session_id``.
            envelope_session_id = entry.get("sessionId")
            if is_sidechain:
                if envelope_session_id:
                    parent_session_id = envelope_session_id
            elif envelope_session_id and envelope_session_id != path.stem:
                session_id = envelope_session_id
            envelope_agent_id = entry.get("agentId")
            if isinstance(envelope_agent_id, str) and envelope_agent_id:
                subagent_id = envelope_agent_id
                if is_sidechain:
                    session_id = envelope_agent_id
            envelope_cwd = entry.get("cwd")
            if envelope_cwd:
                cwd = envelope_cwd

            if entry_type == "permission-mode":
                # Older transcripts include this configuration record.
                continue

            if entry_type in {"file-history-snapshot", "attachment"}:
                continue

            if entry_type == "system":
                # system/bridge_status: session start signal.
                if entry.get("subtype") == "bridge_status" and timestamp and started_at is None:
                    started_at = timestamp
                continue

            if entry_type == "user":
                message = entry.get("message", {})

                # Tool results use the user role and can repeat the initiating
                # promptId. They continue that turn; only an actual new prompt
                # establishes the next boundary.
                content = message.get("content", [])
                has_tool_result = isinstance(content, list) and any(
                    isinstance(block, dict) and block.get("type") == "tool_result"
                    for block in content
                )
                prompt_id = entry.get("promptId")
                if prompt_id and prompt_id != current_turn_id and not has_tool_result:
                    # Finalize any open turn before creating a new one.
                    if current_turn_id and current_turn_id in turns:
                        open_turn = turns[current_turn_id]
                        if open_turn.status == "in_progress":
                            open_turn.status = "completed"
                            open_turn.completed_at = timestamp

                    current_turn_id = prompt_id
                    if current_turn_id not in turns:
                        turn = ObservedTurn(
                            turn_id=current_turn_id,
                            started_at=timestamp,
                            status="in_progress",
                        )
                        turns[current_turn_id] = turn
                    if started_at is None:
                        started_at = timestamp

                # Process content for tool_result blocks (tool call outputs).
                if isinstance(content, list):
                    for block in content:
                        if not isinstance(block, dict):
                            continue
                        if block.get("type") == "tool_result":
                            call = call_index.get(block.get("tool_use_id", ""))
                            if call is not None:
                                # Extract text from tool result content.
                                result_content = block.get("content", "")
                                if isinstance(result_content, str):
                                    call.output = result_content
                                elif isinstance(result_content, list):
                                    parts = [
                                        item.get("text", "")
                                        for item in result_content
                                        if isinstance(item, dict) and item.get("type") == "text"
                                    ]
                                    call.output = "\n".join(parts)
                                if block.get("is_error"):
                                    call.is_error = True
                continue

            if entry_type == "assistant":
                message = entry.get("message", {})

                # Extract model from first assistant message.
                if model is None:
                    model = message.get("model") or None

                # Ensure a turn exists for this assistant message.
                turn = self._ensure_turn(turns, current_turn_id, timestamp)

                content = message.get("content", [])
                if not isinstance(content, list):
                    continue

                for block in content:
                    if not isinstance(block, dict):
                        continue
                    block_type = block.get("type")

                    if block_type == "text":
                        text = block.get("text", "").strip()
                        if text:
                            turn.messages.append(
                                TranscriptMessage(
                                    role="assistant",
                                    text=text,
                                    timestamp=timestamp,
                                )
                            )

                    elif block_type == "thinking":
                        # Internal reasoning; skip for session reconstruction.
                        continue

                    elif block_type == "tool_use":
                        tool_name = block.get("name", "")
                        tool_input = block.get("input", {})
                        tool_id = block.get("id", "")
                        call = ToolCallObservation(
                            call_id=tool_id,
                            name=tool_name,
                            arguments=json.dumps(tool_input) if isinstance(tool_input, dict) else str(tool_input),
                            parsed_arguments=tool_input if isinstance(tool_input, dict) else json_loads_maybe(str(tool_input)),
                            timestamp=timestamp,
                            turn_id=turn.turn_id,
                        )
                        turn.tool_calls.append(call)
                        if tool_id:
                            call_index[tool_id] = call

                        # Detect delegation events from the Agent tool.
                        if tool_name == "Agent":
                            # A subagent may delegate too, and its transcript is
                            # still a subagent's: the path already settled the
                            # kind, so only a top-level thread reads the tool_use
                            # as evidence of being main.
                            if not is_sidechain:
                                session_kind = "main"
                            agent_input = tool_input if isinstance(tool_input, dict) else {}
                            prompt_text = (
                                agent_input.get("prompt")
                                or agent_input.get("task")
                                or agent_input.get("description")
                            )
                            agent_type = (
                                agent_input.get("agent_type")
                                or agent_input.get("agentType")
                                or agent_input.get("subagent_type")
                            )
                            delegation_events.append(
                                ObservedDelegationEvent(
                                    delegation_event_id=self._delegation_event_id(
                                        session_id, tool_id, timestamp, len(delegation_events)
                                    ),
                                    provider=self.provider_name,
                                    parent_session_id=session_id,
                                    child_session_id=None,  # Not known at spawn time
                                    spawn_at=timestamp,
                                    observed_at=timestamp,
                                    provider_action="Agent",
                                    prompt_hash=stable_hash({"prompt": prompt_text}) if prompt_text else None,
                                    requested_model=agent_input.get("model") or agent_input.get("requested_model"),
                                    requested_effort=None,
                                    requested_context_policy=None,
                                    inferred_roles=self._as_string_list(agent_type),
                                    inferred_targets=self._extract_labels(agent_input),
                                    inferred_deliverables=self._as_string_list(
                                        agent_input.get("deliverables")
                                    ),
                                    confidence="probable",
                                    evidence_note="Observed Claude Code Agent tool_use in transcript.",
                                )
                            )

                # Check stop_reason to update turn status.
                stop_reason = message.get("stop_reason")
                if stop_reason == "end_turn":
                    turn.status = "completed"
                    turn.completed_at = timestamp

                continue

        # EOF is only the current polling boundary, not evidence of completion.
        # A prompt awaiting a response (including during API retries) stays open
        # until an end_turn response or a subsequent prompt closes it.

        session = ObservedSession(
            session_id=session_id,
            provider=self.provider_name,
            transcript_path=path,
            transcript_source_id=path.stem,
            started_at=started_at,
            updated_at=updated_at or started_at,
            model=model,
            cwd=cwd,
            session_kind=session_kind,
            role_attribution=role_attribution,
            subagent_id=subagent_id,
            parent_session_id=parent_session_id,
            turns=list(turns.values()),
            delegation_events=delegation_events,
        )
        return session, ParseContinuation(offset=0, current_turn_id=current_turn_id)

    def readiness_checks(self, project_root: Path) -> list[ReadyCheck]:
        """Provider readiness: .mcp.json routing + OpenPhysics hook registration."""
        from openphysics.authoring_mode import detect_authoring_mode

        if detect_authoring_mode(project_root):
            hooks_check = self._hooks_registration_check(project_root)
            hooks_check.setup_action_id = None
            if hooks_check.status != "ready":
                hooks_check.message = (
                    "The Claude Code hook preview has not been rendered under "
                    ".tmp/native yet; compose the authoring fixture to refresh it."
                )
            return [
                ReadyCheck(
                    id="authoring_preview",
                    label="Authoring preview",
                    status="ready",
                    message=(
                        "Claude Code artifacts are preview-only under .tmp/native; "
                        "the OpenPhysics source checkout is not registered as a "
                        "research project. Existing user-authored .claude files are "
                        "untouched."
                    ),
                ),
                hooks_check,
            ]
        return [
            self._mcp_config_check(project_root),
            self._hooks_registration_check(project_root),
            self._root_guidance_check(project_root),
        ]

    def _root_guidance_check(self, project_root: Path) -> ReadyCheck:
        """Verify the managed ``@``-import is installed in ``<root>/CLAUDE.md``.

        Claude Code resolves the import, so that one line is how the composed
        bundle reaches a session. The file is read through a link as in place;
        the row reports whether it carries the import line, and a file that is
        not UTF-8 as one whose line cannot be told. Where the line is missing,
        the row asks what the compose's write would meet
        (:func:`guidance_write_refusal`) and names a file it cannot write with
        the reason.
        """
        claude_md_path = project_root / "CLAUDE.md"
        read: _harness_files.Cannot | None = None
        text = _harness_files.read_text(claude_md_path)
        if isinstance(text, _harness_files.Cannot):
            if text.kind == _harness_files.NOT_UTF8:
                return ReadyCheck(
                    id="root_guidance",
                    label="Root guidance",
                    status="unknown",
                    message=_ROOT_GUIDANCE_UNDECODABLE.format(target=claude_md_path.name),
                )
            # Absent, or a file it cannot read (a path it cannot inspect
            # among them): no import line it can see.
            existing = ""
            read = text
        else:
            existing = text
        if not _has_openphysics_import(existing):
            # What the compose's write would meet: a file it cannot read, or
            # the dry run of the replacement.
            refusal = guidance_write_refusal(claude_md_path, read)
            if refusal is not None:
                return ReadyCheck(
                    id="root_guidance",
                    label="Root guidance",
                    status="warning",
                    message=_ROOT_GUIDANCE_IMPORT_NOT_WRITABLE.format(
                        path=claude_md_path, reason=refusal.reason
                    ),
                    remedy=_ROOT_GUIDANCE_IMPORT_BY_HAND.format(
                        path=claude_md_path, import_line=OPENPHYSICS_CLAUDE_MD_IMPORT
                    ),
                )
            return ReadyCheck(
                id="root_guidance",
                label="Root guidance",
                status="warning",
                message=(
                    "OpenPhysics root guidance is not imported by "
                    f"{claude_md_path}. The import line is written on compose."
                ),
            )
        return ReadyCheck(
            id="root_guidance",
            label="Root guidance",
            status="ready",
            message=(
                "CLAUDE.md imports the generated OpenPhysics bundle via "
                f"`{OPENPHYSICS_CLAUDE_MD_IMPORT}`."
            ),
        )

    def _hooks_registration_check(self, project_root: Path) -> ReadyCheck:
        """Verify the ``pre_call`` PreToolUse attribution hook is registered in
        ``.claude/settings.json``.

        Without it, the per-subagent ``subagent_session_id`` is never injected,
        so parallel subagents' ``comm.*`` calls collide on the shared active-brief
        slot (their reports/judgments cross-route). ``Configure MCP`` re-writes the
        hook settings, so it is the repair action.

        Reads under ``provider_native_root`` — the same root ``render_skill_artifacts``
        writes the settings to. In project mode it is the workspace root; in authoring
        mode it is ``.tmp/native/``, so the check looks where compose actually wrote
        rather than at the bare repo root."""
        from openphysics.project import ProjectPaths

        native_root = ProjectPaths(project_root).provider_native_root
        if _pre_call_hook_registered(native_root):
            return ReadyCheck(
                id="hooks_registration",
                label="Attribution hooks",
                status="ready",
                message=".claude/settings.json registers the OpenPhysics PreToolUse attribution hook.",
            )
        return ReadyCheck(
            id="hooks_registration",
            label="Attribution hooks",
            status="blocking",
            severity="error",
            message=(
                ".claude/settings.json is missing the OpenPhysics PreToolUse "
                "attribution hook (openphysics.hooks.pre_call). Parallel subagents "
                "would collide on the shared active-brief slot. Run 'Configure MCP' "
                "to register the hooks."
            ),
            setup_action_id=f"{self.provider_name}.{self.create_mcp_config_action_id}",
        )

    def attention_config_paths(self, project_root: Path) -> tuple[Path, ...]:
        """``.claude/settings.json`` under the compose root — the registration
        read behind the inbox's firing verdict parses it, and Claude Code's own
        settings UI writes it."""

        from openphysics.project import ProjectPaths

        try:
            native_root = ProjectPaths(project_root).provider_native_root
        except Exception:
            return ()
        return (_hooks_settings_path(native_root),)

    def hook_firing_surface(self, project_root: Path) -> HookFiringSurface:
        """Claude Code's half of the firing diagnostic: registration, plus the
        copy for a registered hook that leaves no injected id behind.

        Claude Code has no approval gate — a hook in ``.claude/settings.json``
        runs — so ``trust`` is ``"trusted"`` and the untrusted arm never applies
        here. A registered Claude Code hook whose briefs are all id-less is
        therefore a delivery fault: the hook process is not running the
        injection to completion (a crashed interpreter, a stale command line, an
        environment the hook cannot resolve). That is exactly the class a
        registration read cannot see.

        Reads under ``provider_native_root`` — the root compose writes the
        settings to — matching :meth:`_hooks_registration_check`."""
        from openphysics.project import ProjectPaths

        try:
            native_root = ProjectPaths(project_root).provider_native_root
            registered = bool(_pre_call_hook_registered(native_root))
        except Exception:
            registered = False
        return HookFiringSurface(
            registered=registered,
            trust="trusted",
            not_firing_message=(
                "The pre_call attribution hook is registered in "
                ".claude/settings.json but is not firing — recent subagent "
                "briefs carried no injected per-subagent id, so the hook is "
                "failing before it rewrites the tool input. The shared "
                "active-brief slot admits one id-less subagent at a time, so a "
                "second parallel subagent's get_brief is refused. Until the "
                "hook fires, dispatch subagents sequentially "
                "(integration.serial_dispatch)."
            ),
            not_firing_remedy=(
                "Run 'Configure MCP' to re-register the hooks, check the daemon "
                "log for the hook's own failures, then restart the affected "
                "subagent."
            ),
            not_firing_title="The OpenPhysics attribution hook is not firing",
            not_firing_body=(
                "Recent subagent briefs carried no injected per-subagent id "
                "even though .claude/settings.json registers the pre_call hook, "
                "so the hook is failing rather than missing. Until it fires, "
                "the shared active-brief slot admits one id-less subagent at a "
                "time, so a second parallel subagent's get_brief is refused. "
                "Either tell the orchestrating agent to dispatch subagents "
                "sequentially, or: run 'Configure MCP' to re-register the "
                "hooks, check the daemon log for the hook's own failures, and "
                "tell the orchestrating agent to restart the subagent."
            ),
        )

    def _mcp_config_check(self, project_root: Path) -> ReadyCheck:
        """Check that .mcp.json exists at the project root and configures OpenPhysics correctly."""
        mcp_config_path = project_root / ".mcp.json"
        text = _harness_files.read_text(mcp_config_path)

        if isinstance(text, _harness_files.Cannot) and _json_file_absent(text):
            return ReadyCheck(
                id="mcp_config",
                label="MCP config",
                status="blocking",
                message=f".mcp.json not found at {project_root}. Run 'Configure MCP' to create it.",
                setup_action_id=f"{self.provider_name}.{self.create_mcp_config_action_id}",
            )

        reason: str | None = None
        if isinstance(text, _harness_files.Cannot):
            # A file it cannot read, a path it cannot inspect and a loop of
            # links among them.
            reason = text.detail
        else:
            try:
                config = json.loads(text)
            except Exception as exc:
                reason = str(exc)
        if reason is not None:
            # The configure action's loader refuses a file it cannot read or
            # parse, so the row carries no action, and the loader's remedy.
            return ReadyCheck(
                id="mcp_config",
                label="MCP config",
                status="blocking",
                message=f".mcp.json could not be parsed: {reason}",
                remedy=_FIX_THE_FILE,
            )

        if not isinstance(config, dict):
            # The configure action's loader refuses the file, so the row
            # carries its sentence and no action.
            return ReadyCheck(
                id="mcp_config",
                label="MCP config",
                status="blocking",
                message=str(_not_an_object(".mcp.json")),
            )

        # An ``mcpServers`` or an entry that is no object is one the
        # configure's writer puts its entry in the place of.
        servers = config.get("mcpServers")
        openphysics_entry = servers.get("openphysics") if isinstance(servers, dict) else None
        if not isinstance(openphysics_entry, dict) or not openphysics_entry:
            return ReadyCheck(
                id="mcp_config",
                label="MCP config",
                status="blocking",
                message=".mcp.json has no 'mcpServers.openphysics' entry. Run 'Configure MCP' to add it.",
                setup_action_id=f"{self.provider_name}.{self.create_mcp_config_action_id}",
            )

        current_target = self._project_root_arg(openphysics_entry.get("args"))
        normalized = project_root.resolve()

        if current_target == normalized:
            if legacy_mcp_args(openphysics_entry.get("args")):
                return ReadyCheck(
                    id="mcp_config",
                    label="MCP config",
                    status="warning",
                    message=".mcp.json launches the OpenPhysics MCP server without Python's -P flag.",
                    remedy="Run 'Configure MCP' to update the launch command.",
                    setup_action_id=f"{self.provider_name}.{self.create_mcp_config_action_id}",
                )
            return ReadyCheck(
                id="mcp_config",
                label="MCP config",
                status="ready",
                message=f".mcp.json OpenPhysics MCP server points at {normalized}.",
            )

        if current_target is None:
            message = ".mcp.json openphysics entry has no --project-root argument."
        else:
            message = f".mcp.json openphysics entry points at {current_target}, not {normalized}."

        return ReadyCheck(
            id="mcp_config",
            label="MCP config",
            status="blocking",
            message=message,
            setup_action_id=f"{self.provider_name}.{self.create_mcp_config_action_id}",
        )

    def setup_actions(self) -> list[SetupAction]:
        return [
            SetupAction(
                id=f"{self.provider_name}.{self.create_mcp_config_action_id}",
                label="Configure MCP",
                provider=self.provider_name,
                requires_confirmation=True,
                description=(
                    "Removes the OpenPhysics files, entries and guidance blocks of "
                    "other harnesses from this project. Then registers the OpenPhysics "
                    "server in .mcp.json and its hooks in .claude/settings.json. In "
                    ".claude/settings.local.json it enables the server, removes "
                    "enableAllProjectMcpServers and, while Auto-approve OpenPhysics "
                    "tools is on, allows every OpenPhysics tool without asking. It "
                    "adds the OpenPhysics import line to CLAUDE.md, creating the file "
                    "where there is none."
                ),
            )
        ]

    def initial_setup_action_ids(self) -> tuple[str, ...]:
        return (f"{self.provider_name}.{self.create_mcp_config_action_id}",)

    def run_setup_action(self, action_id: str, project_root: Path) -> SetupActionResult:
        if action_id != self.create_mcp_config_action_id:
            raise ValueError(f"Unsupported Claude Code setup action: {action_id}")

        from openphysics.authoring_mode import detect_authoring_mode

        if detect_authoring_mode(project_root):
            raise ValueError(
                "Claude Code provider setup is unavailable in the OpenPhysics "
                "authoring checkout; setup applies only to initialized research "
                "projects."
            )

        # A file the writers below would refuse is refused before the retire
        # pass takes anything.
        for path, label in (
            (project_root / ".mcp.json", ".mcp.json"),
            (project_root / ".claude" / "settings.local.json", ".claude/settings.local.json"),
            (_hooks_settings_path(project_root), ".claude/settings.json"),
        ):
            _load_json_object_or_refuse(path, label)

        # Retire first: the other harnesses' OpenPhysics artifacts and config
        # entries go before Claude Code is wired, and the result rides in the
        # message and the metadata — and in the message of a failure raised
        # after it.
        retired = _retire.retire_previous_harness(
            project_root, incoming=_retire.CLAUDE_CODE
        )
        retire_clause, retire_metadata = _retire.retire_report(retired)
        with _retire.carrying_retire_clause(retire_clause):
            return self._write_mcp_config(
                project_root, retired=retired, retire_clause=retire_clause,
                retire_metadata=retire_metadata,
            )

    def _write_mcp_config(
        self,
        project_root: Path,
        *,
        retired: SetupActionResult,
        retire_clause: str,
        retire_metadata: dict[str, Any],
    ) -> SetupActionResult:
        """The configure action's own writes, after the retire pass."""
        action_id = self.create_mcp_config_action_id
        mcp_config_path = project_root / ".mcp.json"
        command, args = self._mcp_server_command(project_root.resolve())

        def with_server(config: dict[str, Any]) -> None:
            if not isinstance(config.get("mcpServers"), dict):
                config["mcpServers"] = {}
            existing = config["mcpServers"].get(_MCP_JSON_SERVER_KEY)
            preserved = existing if isinstance(existing, dict) and managed_mcp_args(existing.get("args")) else {}
            config["mcpServers"][_MCP_JSON_SERVER_KEY] = {
                **preserved,
                "command": command,
                "args": args,
                # Load all OpenPhysics tools into context at session start
                # instead of deferring them behind Claude Code's MCP tool search
                # (the default). The surface is small (<10 tools) and needed from
                # turn 1, so the agent must not have to ToolSearch before its
                # first call. Per-server, so other MCP servers stay deferred.
                # Claude Code >= 2.1.121; older versions ignore the key and fall
                # back to deferred loading.
                "alwaysLoad": True,
            }

        _none, mcp_config_written = _update_json_object(
            mcp_config_path, ".mcp.json", with_server
        )

        from openphysics.project import ProjectPaths

        integration = ProjectPaths(project_root).load_config().get("integration") or {}
        auto_whitelist = bool(integration.get("auto_whitelist_tools", True))
        settings_path, settings_written = self._write_claude_settings(
            project_root, auto_whitelist=auto_whitelist
        )
        hooks_settings_path, _hooks_hash, hooks_written = _merge_claude_hooks_settings(
            project_root
        )
        claude_md_note: str | None = None
        try:
            claude_md_path, claude_md_changed = _ensure_claude_md_import(project_root)
        except OSError as exc:
            # The other files are written; the import line is reported as not
            # installed, without the note's full stop, which the message adds.
            claude_md_path, claude_md_changed = project_root / "CLAUDE.md", False
            claude_md_note = _claude_md_not_written(claude_md_path, exc).removesuffix(".")

        # The files this action wrote: a JSON file that already held the
        # entries is left as it was and is not named.
        changed_files = [
            *retired.changed_files,
            *(
                path
                for path, written in (
                    (mcp_config_path, mcp_config_written),
                    (settings_path, settings_written),
                    (hooks_settings_path, hooks_written),
                )
                if written
            ),
        ]
        if claude_md_changed:
            changed_files.append(claude_md_path)
        # The pass may have taken a block from CLAUDE.md that the import
        # writer then changed again, also under its other name where AGENTS.md
        # and CLAUDE.md are one file: each file is named once, by its first
        # name.
        named: dict[object, Path] = {}
        for path in changed_files:
            named.setdefault(_harness_files.identity(path) or path, path)
        changed_files = list(named.values())

        # Each JSON file's clause says what was done to it: its entries
        # written, or, for a file the writer left as it was, that it already
        # holds what the writer tests for.
        if settings_written:
            whitelist_part = (
                "granted blanket permission for OpenPhysics MCP tools in "
                ".claude/settings.local.json"
                if auto_whitelist
                else "enabled the OpenPhysics MCP server in .claude/settings.local.json "
                "without pre-approving its tools (auto-whitelist declined)"
            )
        else:
            whitelist_part = (
                ".claude/settings.local.json already grants blanket permission for "
                "OpenPhysics MCP tools"
                if auto_whitelist
                else ".claude/settings.local.json already enables the OpenPhysics MCP "
                "server (auto-whitelist declined)"
            )
        message_parts = [
            "Updated .mcp.json with the OpenPhysics MCP server configuration"
            if mcp_config_written
            else ".mcp.json already holds the OpenPhysics MCP server configuration",
            whitelist_part,
            "registered OpenPhysics hooks in .claude/settings.json"
            if hooks_written
            else ".claude/settings.json already registers the OpenPhysics hooks",
        ]
        if claude_md_note is not None:
            message_parts.append(claude_md_note)
        elif claude_md_changed:
            message_parts.append(
                f"added the OpenPhysics import line to {claude_md_path.name}"
            )
        else:
            message_parts.append(
                f"{claude_md_path.name} already imports the generated OpenPhysics bundle"
            )
        message = "; ".join(message_parts) + "." + retire_clause

        return SetupActionResult(
            action_id=action_id,
            message=message,
            changed_files=changed_files,
            metadata={
                "project_root": str(project_root.resolve()),
                "command": command,
                "args": args,
                "settings_path": str(settings_path),
                "claude_md_path": str(claude_md_path),
                "claude_md_import_added": claude_md_changed,
                **retire_metadata,
            },
        )

    @staticmethod
    def _write_claude_settings(
        project_root: Path, auto_whitelist: bool = True
    ) -> tuple[Path, bool]:
        """Enable the OpenPhysics MCP server in .claude/settings.local.json, and —
        when ``auto_whitelist`` is set — add the `mcp__openphysics` allow rule that
        pre-approves its tool calls so the agent is not prompted on every graph
        interaction.

        Merges with any existing settings: the OpenPhysics server is always
        enabled; the allow rule is gated on ``auto_whitelist``. With it off the
        server still loads but Claude Code prompts on each tool call. Returns
        the file's path and whether it was written."""
        settings_dir = project_root / ".claude"
        settings_dir.mkdir(exist_ok=True)
        settings_path = settings_dir / "settings.local.json"

        def with_server_enabled(settings: dict[str, Any]) -> None:
            enabled = settings.get("enabledMcpjsonServers")
            if not isinstance(enabled, list):
                enabled = []
            if _SETTINGS_LOCAL_SERVER not in enabled:
                enabled.append(_SETTINGS_LOCAL_SERVER)
            settings["enabledMcpjsonServers"] = enabled
            # ``enableAllProjectMcpServers`` pre-approves every current and future
            # server in .mcp.json, not just openphysics. The explicit
            # ``enabledMcpjsonServers`` list is the whole consent; earlier setup runs
            # wrote the blanket key, so drop it on rewrite.
            settings.pop("enableAllProjectMcpServers", None)

            if auto_whitelist:
                permissions = settings.get("permissions")
                if not isinstance(permissions, dict):
                    permissions = {}
                allow = permissions.get("allow")
                if not isinstance(allow, list):
                    allow = []
                # `mcp__openphysics` allows every tool exposed by the openphysics MCP
                # server without needing to enumerate them; tool-specific entries (e.g.
                # `mcp__openphysics__store_node`) remain valid alongside it.
                if _SETTINGS_LOCAL_ALLOW_RULE not in allow:
                    allow.append(_SETTINGS_LOCAL_ALLOW_RULE)
                permissions["allow"] = allow
                settings["permissions"] = permissions

        _none, written = _update_json_object(
            settings_path, ".claude/settings.local.json", with_server_enabled
        )
        return settings_path, written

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
            change_label_set = set(change_labels)
            for session, call, primary_labels, secondary_labels in candidate_index.in_window(
                change_time
            ):
                score = 0.0
                primary_overlap = sorted(change_label_set & set(primary_labels))
                secondary_overlap = sorted(change_label_set & set(secondary_labels))
                if primary_overlap:
                    score += 4.0
                    matched = primary_overlap
                elif secondary_overlap:
                    # The label appeared only in a referencing field (e.g.
                    # `dependencies`); this call did not write the label, so
                    # contribute only a weak signal.
                    score += 1.0
                    matched = secondary_overlap
                elif change_labels and (primary_labels or secondary_labels):
                    score -= 1.0
                    matched = primary_labels or secondary_labels
                else:
                    matched = primary_labels or secondary_labels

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
                            labels=matched,
                            time_delta_seconds=time_delta_seconds,
                        )
                    )

            scored.sort(key=lambda item: item.score, reverse=True)

            if not scored:
                results.append(
                    ChangeAttribution(
                        change_id=change_id,
                        status="unattributed",
                        explanation="No visible Claude Code transcript tool call matched this change row.",
                    )
                )
                continue

            best = scored[0]
            runner_up = scored[1] if len(scored) > 1 else None
            margin = best.score - runner_up.score if runner_up else best.score

            # The score budget is 4.0 for an overlap on the call's own write
            # target, 1.0 for an overlap on a label it merely references, and up
            # to 2.0 for time proximity (full within the same second, spent at
            # two minutes). `certain` therefore asks for the write target's own
            # label, a call within ~30s of the row, and a clear field.
            if best.score >= 5.5 and margin >= 2.5:
                status = "certain"
            elif best.score >= 4.0 and margin >= 1.0:
                status = "probable"
            else:
                status = "ambiguous"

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
            explanation = f"Matched Claude Code call {tool_name}{labels_note}{delta_note}."
            if ambiguity == "runner_up":
                explanation += " Another transcript call scored similarly."

            results.append(
                ChangeAttribution(
                    change_id=change_id,
                    status=status,
                    explanation=explanation,
                    # ``change_log.session_id`` joins to ``agent_sessions.session_id``,
                    # which the watcher keys by ``attribution_identity()`` and the
                    # PreToolUse hook binds under the same per-subagent id. A
                    # sidechain's raw ``session_id`` is its PARENT thread, so
                    # blaming it names the wrong row and joins to a row that never
                    # made the write.
                    session_id=(
                        best.session.attribution_identity()
                        if status != "unattributed"
                        else None
                    ),
                    turn_id=best.call.turn_id if status in {"certain", "probable"} else None,
                    tool_call_id=best.call.call_id if status in {"certain", "probable"} else None,
                    matched_labels=best.labels,
                    time_delta_seconds=best.time_delta_seconds,
                    ambiguity=ambiguity,
                )
            )

        return results

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _resolve_source_id(self, source_id: str) -> Path:
        """Resolve a source_id to a transcript path by scanning known sources."""
        # source_id may be a plain session UUID stem or "{parentId}/agent-{agentId}"
        for source in self.transcript_sources():
            if source.source_id == source_id:
                return source.path
        raise FileNotFoundError(source_id)

    def _ensure_turn(
        self,
        turns: OrderedDict[str, ObservedTurn],
        turn_id: str | None,
        timestamp: Any,
    ) -> ObservedTurn:
        effective_turn_id = turn_id or f"synthetic-{len(turns) + 1}"
        turn = turns.setdefault(effective_turn_id, ObservedTurn(turn_id=effective_turn_id))
        turn.started_at = turn.started_at or timestamp
        if turn.status == "unknown":
            turn.status = "in_progress"
        return turn

    def _current_open_turn_id(self, session: ObservedSession) -> str | None:
        for turn in reversed(session.turns):
            if turn.status == "in_progress":
                return turn.turn_id
        return None

    def _delegation_event_id(
        self,
        session_id: str,
        tool_call_id: str,
        timestamp: Any,
        index: int,
    ) -> str:
        stamp = timestamp.isoformat() if timestamp is not None else f"synthetic-{index + 1}"
        call_fragment = (tool_call_id or "unknown")[:16]
        return f"{session_id}:{call_fragment}:{stamp}"

    def _mcp_server_command(self, project_root: Path) -> tuple[str, list[str]]:
        # The daemon writes .mcp.json, and the daemon is by construction
        # already running under the interpreter that has openphysics
        # installed. sys.executable is therefore the correct command to
        # write into the harness config; Claude Code will spawn the MCP
        # server under the same interpreter that runs the daemon.
        return sys.executable, ["-P", "-m", "openphysics.mcp.server", "--project-root", str(project_root)]

    def _project_root_arg(self, args: Any) -> Path | None:
        from openphysics.project import resolve_project_root_path

        if not isinstance(args, list):
            return None
        for index, item in enumerate(args):
            if not isinstance(item, str):
                continue
            if item == "--project-root" and index + 1 < len(args) and isinstance(args[index + 1], str):
                value = args[index + 1]
            elif item.startswith("--project-root=") and item != "--project-root=":
                value = item.split("=", 1)[1]
            else:
                continue
            try:
                return resolve_project_root_path(value)
            except (OSError, ValueError, RuntimeError):
                return None
        return None

    def _collect_candidates(
        self,
        observed_sessions: list[ObservedSession],
    ) -> list[tuple[ObservedSession, ToolCallObservation, list[str], list[str]]]:
        candidates: list[
            tuple[ObservedSession, ToolCallObservation, list[str], list[str]]
        ] = []
        for session in observed_sessions:
            for call in session.all_tool_calls():
                if call.is_error:
                    # Failed tool calls cannot have produced a write; excluding them
                    # avoids ambiguous attribution in retry-after-error patterns.
                    continue
                if not any(
                    call.matches_tool_id(tool_id) for tool_id in CHANGE_WRITE_TOOL_IDS
                ):
                    # A read cannot have produced a `change_log` row, so a read
                    # naming the row's label is a coincidence, not evidence.
                    continue
                primary, secondary = self._split_labels(call.parsed_arguments)
                candidates.append((session, call, primary, secondary))
        return candidates

    def _split_labels(self, payload: Any) -> tuple[list[str], list[str]]:
        """Return (primary_labels, secondary_labels) for a tool call's parsed
        arguments. Primary labels are those identifying the call's write target
        (`label`, `label_stem`, `draft_handle`, a paper's `identifiers` /
        `paper_key`); everything else label-shaped is secondary (e.g. labels
        referenced via `dependencies`)."""
        primary: set[str] = set()
        if isinstance(payload, dict):
            self._collect_primary_labels(payload, primary)
            # A batch call names its write targets one level in — `nodes[].label`,
            # `papers[].identifiers` — while the envelope names none of them.
            for value in payload.values():
                if not isinstance(value, list):
                    continue
                for element in value:
                    if isinstance(element, dict):
                        self._collect_primary_labels(element, primary)
        all_labels = set(self._extract_labels(payload))
        secondary = all_labels - primary
        return sorted(primary), sorted(secondary)

    @staticmethod
    def _collect_primary_labels(payload: dict[str, Any], primary: set[str]) -> None:
        for key in _PRIMARY_LABEL_KEYS:
            value = payload.get(key)
            if isinstance(value, str) and value:
                primary.add(value)
            elif isinstance(value, list):
                primary.update(item for item in value if isinstance(item, str) and item)

    def _extract_change_time(self, change_row: dict[str, Any]) -> Any:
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
            if _UPPER_LABEL_RE.match(value):
                labels.add(value)
                return
            # Scan the string for embedded draft handles and UPPER_SNAKE labels.
            for word in re.split(r"\s+|,", value):
                word = word.strip(".,;:!?()")
                if word.startswith("draft:") or _UPPER_LABEL_RE.match(word):
                    labels.add(word)

        visit(payload)
        return sorted(labels)

    def _as_string_list(self, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            return [value] if value else []
        if isinstance(value, list):
            return [item for item in value if isinstance(item, str) and item]
        return []

    def _logger(self) -> ProjectLogger:
        if self.logger is None:
            return NullProjectLogger()  # type: ignore[return-value]
        return self.logger
