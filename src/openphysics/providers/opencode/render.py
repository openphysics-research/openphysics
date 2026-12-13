"""Rendering for the OpenCode adapter: agents, skills, and root guidance.

Every OpenCode-native artifact's bytes are produced here, so the write path in
:mod:`~openphysics.providers.opencode.adapter` and any caller that needs a
render without a write (the upgrade drift guard) share one implementation.

Three surfaces, three OpenCode mechanisms:

- **Agents** — ``<root>/.opencode/agent/<name>.md``. Frontmatter carries
  ``description`` / ``mode`` / optional ``model`` / ``permission``; the body is
  the composed instructions and *replaces* OpenCode's default system prompt.
  The file name is the agent name (OpenCode derives it from the path), so no
  ``name`` key is written and the two cannot disagree.
- **Skills** — ``<root>/.opencode/skill/<stem>/SKILL.md``. Frontmatter ``name``
  is required (a skill without it is silently dropped at load) and equals the
  directory stem; ``description`` is what the per-agent listing shows.
- **Root guidance** — a managed block inside the root guidance file OpenCode
  reads, with the same bytes kept under ``.openphysics/generated/opencode/`` as
  an inspectable staging copy. :func:`root_guidance_target` says which file.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from openphysics.common import standalone_skill_stem

from .. import _harness_files
from .._attribution import opencode_tool_name, rewrite_wire_names_for_opencode
from .._frontmatter import yaml_scalar
from .._pointers import pointer_reference, substitute_pointers


#: The MCP server name OpenPhysics registers under, and therefore the prefix of
#: every surfaced tool name.
MCP_SERVER_NAME = "openphysics"

#: Agent name of the composed main persona. ``mode: primary`` makes it
#: selectable: ``opencode run --agent`` on a subagent-mode agent prints a notice
#: to stderr, runs the default agent, and exits 0.
MAIN_AGENT_NAME = "openphysics-main"

#: The staging copy of the root-guidance block body, under
#: ``.openphysics/generated/opencode/``. Inspectable, and what the readiness row
#: compares the installed block against; not a load path.
ROOT_GUIDANCE_FILE_NAME = "root_guidance.md"

#: The project-root guidance files OpenCode reads, in the order it reads them.
#: ``session/instruction.ts:64-68`` lists ``AGENTS.md``, then ``CLAUDE.md``, then
#: the deprecated ``CONTEXT.md``; ``:122-134`` takes the first name with a match
#: and stops, so only the first of these that exists is ever read.
ROOT_GUIDANCE_CANDIDATES = ("AGENTS.md", "CLAUDE.md")

#: The roots an OpenCode pointer reference is cut back to: the skill's
#: discovery path under `<project>/.opencode/skill/<stem>/SKILL.md`, falling
#: back to the `.openphysics/` staging marker for anything outside that tree.
_POINTER_MARKERS = (".opencode/", ".openphysics/")


def safe_target_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("_") or "bundle"


def is_subagent_staff_bundle(bundle: Any) -> bool:
    """A staff bundle whose member sits in the subagent slot."""
    return (
        getattr(bundle, "bundle_kind", None) == "staff"
        and getattr(bundle, "member_slot", None) == "subagent"
    )


def is_main_staff_bundle(bundle: Any) -> bool:
    return (
        getattr(bundle, "bundle_kind", None) == "staff"
        and getattr(bundle, "member_slot", None) == "main"
    )


def agent_name(bundle: Any) -> str:
    """Agent name (and therefore file stem) for a subagent staff bundle."""
    member_name = getattr(bundle, "member_name", None)
    if member_name:
        return safe_target_name(member_name)
    role_id = getattr(bundle, "role_id", None)
    if role_id:
        return f"openphysics-{safe_target_name(role_id)}"
    return safe_target_name(str(bundle.bundle_id))


def opencode_skill_stem(bundle: Any) -> str:
    """Discovery directory name for a capability/guide skill: ``openphysics-<id>``.

    The same stem the other adapters use, so one skill keeps one id across
    harnesses — which is also why a stale copy under another harness's tree
    collides by name (the coexistence sweep grades that as blocking)."""
    if getattr(bundle, "bundle_kind", None) == "guide_standalone":
        standalone_id = getattr(bundle, "guide_id", None)
    else:
        standalone_id = getattr(bundle, "capability_id", None)
    standalone_id = standalone_id or safe_target_name(str(bundle.bundle_id))
    return standalone_skill_stem(standalone_id)


def agent_permission(
    composed_tool_ids: tuple[str, ...] | list[str],
    disabled_skills: list[str] | None = None,
) -> dict[str, Any]:
    """The agent's ``permission`` map.

    OpenCode evaluates permission rules **last match wins** over a base ruleset
    of ``"*": "allow"``, so the map opens with a wildcard deny over the
    OpenPhysics MCP namespace and then allows exactly the tools this role
    composed. A denied tool is dropped from the model's request entirely rather
    than refused at call time.

    ``skill`` rows are the reader-set subtraction: a denied name is absent from
    the agent's skill listing *and* refused by the ``skill`` tool.
    """
    permission: dict[str, Any] = {f"{MCP_SERVER_NAME}_*": "deny"}
    for tool_id in composed_tool_ids:
        tool_id = str(tool_id).strip()
        if not tool_id:
            continue
        permission[opencode_tool_name(tool_id)] = "allow"
    if disabled_skills:
        permission["skill"] = {stem: "deny" for stem in disabled_skills}
    return permission


def agent_description(bundle: Any, role_summaries: dict[str, Any] | None) -> str:
    """Concise description for the ``task`` tool's ``subagent_type`` listing.

    Prefers the composed delegation summaries (which the live compose passes);
    falls back to the bundle title so the regen path stays self-contained."""
    role_ids = tuple(getattr(bundle, "roles", ()) or ())
    summaries: list[str] = []
    if role_summaries:
        for role_id in role_ids:
            meta = role_summaries.get(role_id, {})
            if isinstance(meta, dict):
                summary = meta.get("delegation_summary")
                if isinstance(summary, str) and summary:
                    summaries.append(summary)
    if summaries:
        return "; ".join(summaries)
    return str(
        getattr(bundle, "title", None)
        or (role_ids[0] if role_ids else "OpenPhysics agent")
    )


def render_agent_markdown(
    *,
    description: str,
    mode: str,
    body: str,
    permission: dict[str, Any] | None = None,
    model: str | None = None,
) -> str:
    """Render one ``.opencode/agent/<name>.md``.

    ``model`` is written verbatim when the staffing carries one: OpenCode
    accepts any ``provider/model`` string and reports an invalid one itself, so
    OpenPhysics keeps no OpenCode model catalog and does not pre-validate.
    """
    front: dict[str, Any] = {"description": description, "mode": mode}
    if model:
        front["model"] = model
    if permission:
        front["permission"] = permission
    body = rewrite_wire_names_for_opencode(body)
    return "---\n" + _yaml_block(front) + "---\n\n" + body.strip() + "\n"


def format_skill_md(*, name: str, description: str, body: str) -> str:
    """Render a ``SKILL.md``: YAML frontmatter then the body.

    ``name`` is required — OpenCode drops a skill whose frontmatter has none —
    and equals the directory stem so the listing, the ``skill`` tool's argument,
    and the ``permission.skill`` rows all name the same thing.
    """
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
    """The exact bytes the adapter writes for a standalone bundle.

    The write loop calls this rather than formatting inline, so the drift guard
    can format a sentinel-composed bundle and get a template of the very bytes
    the writer produces.
    """
    stem = opencode_skill_stem(bundle)
    body = substitute_opencode_pointers(bundle, pointer_paths or {})
    description = getattr(bundle, "skill_summary", None) or str(bundle.title)
    return StandaloneSkillRender(
        stem=stem,
        content=format_skill_md(name=stem, description=description, body=body),
    )


def substitute_opencode_pointers(
    bundle: Any,
    pointer_paths: Mapping[str, Path],
) -> str:
    """Replace ``<!-- pointer-target:<id> -->`` markers with OpenCode references.

    The pointer names the skill's own discovery path, so an agent that needs the
    full reference can read it directly. The wire-name rewrite runs over the
    whole body afterwards, which is why this wraps the shared substitution
    rather than calling it at the write site.
    """
    return rewrite_wire_names_for_opencode(
        substitute_pointers(
            str(bundle.body),
            lambda pointer_id: pointer_reference(
                pointer_paths, pointer_id, _POINTER_MARKERS
            ),
        )
    )


def root_guidance_target(project_root: Path) -> Path:
    """The root guidance file the managed block goes into.

    ``AGENTS.md`` when it exists, else ``CLAUDE.md`` when it exists, else a
    created ``AGENTS.md``. That is the file OpenCode will actually read: it takes
    the first of the two that exists and stops. Falling back to an existing
    ``CLAUDE.md`` rather than creating an ``AGENTS.md`` beside it keeps a Claude
    Code user's own prose in the file OpenCode reads, instead of shadowing it
    with a file OpenPhysics created.

    A candidate that cannot be inspected is answered as a file that cannot be
    read: it is there, so it is the target, and its writer and its row say
    what they say of a file they cannot read.
    """
    root = Path(project_root)
    for name in ROOT_GUIDANCE_CANDIDATES:
        candidate = root / name
        if _harness_files.kind(candidate).kind in (
            _harness_files.FILE,
            _harness_files.UNREADABLE,
        ):
            return candidate
    return root / ROOT_GUIDANCE_CANDIDATES[0]


def render_root_guidance(canon_body: str) -> str:
    """The managed block's body — and the staging copy's whole content.

    The body is the flat, predicate-expanded canon body every agent inherits.
    Role-specific bodies live in each agent's own definition. The same bytes go
    inside the managed block and into the staging copy, which is what lets
    readiness compare the installed block against the current composition.
    """
    body = rewrite_wire_names_for_opencode(canon_body.strip())
    return (body + "\n") if body else ""


def _yaml_block(mapping: dict[str, Any], indent: int = 0) -> str:
    """Emit a mapping of scalars and one-level-nested mappings as YAML.

    Enough for an agent's frontmatter: string scalars and the nested
    ``permission`` map. Insertion order is preserved, which is load-bearing —
    OpenCode's permission evaluation is last-match-wins.
    """
    pad = "  " * indent
    lines: list[str] = []
    for key, value in mapping.items():
        rendered_key = yaml_scalar(str(key))
        if isinstance(value, dict):
            lines.append(f"{pad}{rendered_key}:\n")
            lines.append(_yaml_block(value, indent + 1))
        else:
            lines.append(f"{pad}{rendered_key}: {yaml_scalar(str(value))}\n")
    return "".join(lines)


