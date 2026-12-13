"""The OpenCode 2 adapter: the registered OpenCode provider's 2.x implementation."""

from __future__ import annotations

from pathlib import Path

from ...base import ObservedSession, RenderTarget, TranscriptSource
from ..adapter import OpenCodeAdapter
from . import config, hooks_settings, readiness, render, transcripts


class OpenCode2Adapter(OpenCodeAdapter):
    """OpenCode 2 in companion mode.

    What :class:`OpenCodeAdapter` constructs when the installed OpenCode is 2.x;
    constructing this class directly builds it whatever the memo says. It sets
    the class-level seams to this package's modules — ``mcp.servers`` and the
    ``plugins`` entry, the plugin directory, ``AGENTS.md`` always, the OpenCode
    2 readiness rows, the ``session_v2`` session reader — and to the OpenCode 2 notes and skill prefix (an ``@``
    mention, since OpenCode 2 registers no slash command for a skill). It
    overrides two bodies: the root-guidance write, which takes the block an
    OpenCode 1 compose left in ``CLAUDE.md`` out once ``AGENTS.md`` carries it,
    and the incremental session read, which hands the reader the source's
    project root so a child row is classified against it.
    """

    skill_command_prefix = "@"
    harness_major = 2
    dispatch_tool_name = "subagent"

    _config = config
    _hooks_settings = hooks_settings
    _render = render
    _readiness = readiness
    _transcripts = transcripts
    _skill_visibility_clause = (
        "a user who types @<stem> loads the skill as a mention, which "
        "permission.skill does not gate, so a user who names a guide gets it."
    )
    _agent_dispatch_note = (
        "Selectable by name through the subagent tool; OpenCode 2 reloads agent "
        "files when they change, so a recompose applies to the next turn."
    )
    _skill_invocation_note = (
        "A user loads it as the mention @{stem} as well; the mention inlines "
        "this body instead of calling the skill tool, so permission.skill does "
        "not gate it."
    )
    _persona_skill_note = (
        "OpenCode skill at .opencode/skill/{stem}/SKILL.md, and the mention "
        "@{stem}; the main session invokes it to take its role."
    )
    _primary_mode_note = (
        "mode: primary is what makes the persona selectable; OpenCode 2 "
        "migrates the frontmatter and keeps it."
    )
    _root_guidance_notes: tuple[str, ...] = (
        "OpenCode 2 reads AGENTS.md only, so the block goes there and an "
        "AGENTS.md is created when none exists.",
        "Root guidance is re-read before each model request on OpenCode 2, so "
        "regenerated guidance reaches a running session. User prose outside "
        "the managed block is preserved.",
    )
    _config_mcp_note = (
        "mcp.servers.openphysics launches this project's own server with an "
        "explicit --project-root, Code Mode off, and an explicit execution "
        "timeout ({timeout_ms} ms); without it each call falls to OpenCode 2's "
        "own 12-hour default."
    )
    _config_plugin_note = (
        "The plugins entry points at the plugin directory inside the installed "
        "OpenPhysics package, so the project carries no OpenPhysics JavaScript "
        "and OpenCode applies no approval gate to it."
    )

    def _write_root_guidance(
        self, project_root: Path, *, body: str, previous_body: str | None = None
    ) -> RenderTarget:
        """Write the block into ``AGENTS.md``, then take the OpenCode 1
        composes' guidance blocks out of ``CLAUDE.md``.

        The removal runs only after the ``AGENTS.md`` write succeeded, and takes
        every OpenPhysics guidance block, whatever canon it carries, since no
        other harness's adapter writes one into ``CLAUDE.md``
        (:func:`.render.remove_superseded_guidance_block`); a write that fails
        takes nothing, so the guidance is never in neither file and never in
        two.
        """
        target = super()._write_root_guidance(
            project_root, body=body, previous_body=previous_body
        )
        if target.write_policy == "merge":
            self._render.remove_superseded_guidance_block(project_root)
        return target

    def parse_transcript_incrementally(
        self,
        path_or_source_id: str | Path,
        *,
        previous_session: ObservedSession | None = None,
        offset: int = 0,
        pending_text: str = "",
        source: TranscriptSource | None = None,
        upto: int | None = None,
    ) -> tuple[ObservedSession, int, str]:
        """Read one session source, its child rows classified against the
        source's project root: a session in the OpenCode 1 tables is read
        whole; a 2.x session resumes after the cached parse's cut once the rows
        that parse kept are checked, and is read whole when they changed; see
        :func:`.transcripts.parse_transcript_incrementally`."""
        database = (
            source.database
            if source is not None and source.database is not None
            else self.opencode_paths.database
        )
        return self._transcripts.parse_transcript_incrementally(
            path_or_source_id,
            provider_name=self.provider_name,
            database=database,
            previous_session=previous_session,
            offset=offset,
            upto=upto,
            continuations=self._transcript_continuations,
            dispatch_tool_name=self.dispatch_tool_name,
            project_root=source.project_root if source is not None else None,
        )


__all__ = ["OpenCode2Adapter"]
