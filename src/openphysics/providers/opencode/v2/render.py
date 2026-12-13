"""Rendering for the OpenCode 2 implementation.

The bytes of every agent, skill and guidance block are the same on both majors
and come from :mod:`..render`. What differs is where root guidance goes:
OpenCode 2 reads ``AGENTS.md`` only and never falls back to ``CLAUDE.md``
(``instructions.mdx``), so the managed block always goes into ``AGENTS.md``,
created when absent, and the block an OpenCode 1 compose left in an existing
``CLAUDE.md`` is taken out once ``AGENTS.md`` carries the guidance, so the
canon is never in two files.
"""

from __future__ import annotations

from pathlib import Path

from ... import _harness_files
from ...root_guidance import (
    MANAGED_GUIDANCE_FOOTER,
    MANAGED_GUIDANCE_HEADER,
    managed_block_spans,
    rewrite_exact,
    without_spans,
)
from ..render import (
    MAIN_AGENT_NAME,
    MCP_SERVER_NAME,
    ROOT_GUIDANCE_FILE_NAME,
    StandaloneSkillRender,
    agent_description,
    agent_name,
    agent_permission,
    format_skill_md,
    is_main_staff_bundle,
    is_subagent_staff_bundle,
    opencode_skill_stem,
    render_agent_markdown,
    render_root_guidance,
    render_standalone_skill,
    safe_target_name,
    substitute_opencode_pointers,
)


#: The one root guidance file OpenCode 2 reads.
ROOT_GUIDANCE_TARGET_NAME = "AGENTS.md"

#: The file an OpenCode 1 compose may have put the guidance block in.
SUPERSEDED_GUIDANCE_NAME = "CLAUDE.md"


def root_guidance_target(project_root: Path) -> Path:
    """``<root>/AGENTS.md``, whether or not it exists yet."""
    return Path(project_root) / ROOT_GUIDANCE_TARGET_NAME


def remove_superseded_guidance_block(project_root: Path) -> bool:
    """Take every OpenPhysics guidance block out of ``CLAUDE.md``; return
    whether a block was removed.

    Called once the ``AGENTS.md`` write has succeeded. No other harness's
    adapter writes a guidance block into ``CLAUDE.md`` — Claude Code keeps only
    its import block there, Codex writes into ``AGENTS.md`` — so every
    well-formed guidance block there is an OpenCode 1 compose's, whatever canon
    it carries — after an ``AGENTS.md`` write that failed the staging copy has
    moved on while the block still carries the earlier canon. Each block's span and
    the one line ending that terminates it go; every other byte, the import
    block and every line ending among them, stays. A ``CLAUDE.md`` that is a
    link is edited where it leads. Where ``CLAUDE.md`` is the file
    ``AGENTS.md`` is, under two names, nothing is removed: the block there is
    the one just written. One that does not decode as UTF-8 is left alone. The
    file is replaced only while it still holds what was read, once more from a
    fresh read where it changed meanwhile
    (:func:`...root_guidance.rewrite_exact`).
    """
    root = Path(project_root)
    path = root / SUPERSEDED_GUIDANCE_NAME
    if _harness_files.same_file(path, root_guidance_target(root)):
        return False
    removed: list[bool] = []

    def edit(text: str | None) -> str | None:
        removed.clear()
        if text is None:
            return None
        spans = managed_block_spans(
            text, MANAGED_GUIDANCE_HEADER, MANAGED_GUIDANCE_FOOTER
        )
        if not spans:
            return None
        removed.append(True)
        return without_spans(text, spans)

    return rewrite_exact(path, edit) is None and bool(removed)


__all__ = [
    "MAIN_AGENT_NAME",
    "MCP_SERVER_NAME",
    "ROOT_GUIDANCE_FILE_NAME",
    "ROOT_GUIDANCE_TARGET_NAME",
    "SUPERSEDED_GUIDANCE_NAME",
    "StandaloneSkillRender",
    "agent_description",
    "agent_name",
    "agent_permission",
    "format_skill_md",
    "is_main_staff_bundle",
    "is_subagent_staff_bundle",
    "opencode_skill_stem",
    "remove_superseded_guidance_block",
    "render_agent_markdown",
    "render_root_guidance",
    "render_standalone_skill",
    "root_guidance_target",
    "safe_target_name",
    "substitute_opencode_pointers",
]
