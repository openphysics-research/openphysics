"""OpenCode provider adapter."""

from __future__ import annotations

import sys
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Callable

from openphysics.common import ReadyCheck, SetupAction, stable_hash, staff_member_roles
from openphysics.logging import NullProjectLogger, ProjectLogger
from openphysics.providers.base import (
    ChangeAttribution,
    HookFiringSurface,
    ObservedSession,
    ProviderAdapter,
    ProviderCapabilities,
    RenderTarget,
    SetupActionResult,
    TranscriptDiscovery,
    TranscriptSource,
    TranscriptStat,
)
from openphysics.providers.opencode_paths import (
    OpenCodePaths,
    project_opencode_config_path,
    project_opencode_dir,
)
from openphysics.providers.root_guidance import (
    read_previous_staged_body,
    write_managed_guidance,
)

from . import config, hooks_settings, probe, readiness, render, transcripts
from .. import _harness_files
from .._pointers import non_reader_guide_stems, pointer_skill_paths
from .render import MAIN_AGENT_NAME, safe_target_name


#: The five role-scoped visibility dimensions of the portability contract. They are
#: not fields on :class:`ProviderCapabilities`; every adapter reports them
#: through :meth:`resolve_instruction_visibility` and through the render
#: targets' ``visibility_status`` / ``compatibility_notes``.
#:
#: On OpenCode they do not separate: an agent definition carries the role's
#: prompt, its tool permissions, its skill denies, and (in ``mode: primary``)
#: the main thread's own scoping, all in one file — so a bundle whose delivery
#: is known scores the same on all five, and one whose namespace is not
#: recognized scores no better on any of them.
_VISIBILITY_DIMENSIONS = (
    "role_scoped_instruction_visibility",
    "role_scoped_skill_preload",
    "role_scoped_tool_visibility",
    "role_scoped_agent_definition",
    "main_thread_role_scoping",
)


#: The opening of the skill-visibility note, the same on both majors; what a
#: user can type past the filter is the class's own clause.
_SKILL_VISIBILITY_NOTE_LEAD = (
    "Role-scoped skill visibility: each agent denies the OpenPhysics "
    "guides and persona skills outside its roles' reader sets through "
    "permission.skill, "
    "which filters both the agent's skill listing and the skill load. "
    "Reduce-only; user-authored skills are never named. The rows scope "
    "what an agent reaches on its own: "
)

#: The third config note, which names neither owned key and stands on both
#: majors.
_CONFIG_SCOPE_NOTE = (
    "Only these two keys are written; every other key in the file is "
    "preserved, and the sibling opencode.jsonc is never touched. An "
    "instructions entry naming .openphysics/generated/opencode/ is "
    "OpenPhysics's own and is dropped: root guidance is delivered as a "
    "managed block in the root guidance file."
)


#: The render report's note after a hand-edit refusal, which lists the edits
#: (owner-approved text).
_MANUAL_EDIT_NOTE = "Make the edits above, or move the file aside, and recompose."

#: The note after any other refusal: a file that does not parse, an owned key
#: of a shape the merge refuses, a write the filesystem refuses.
_REPAIR_NOTE = "Repair the file (or move it aside) and recompose."


def main_agent_name(role_id: str | None) -> str:
    """Agent name for a main-slot bundle.

    One main member keeps the plain ``openphysics-main``; split mains, which
    compose one bundle per main role, take a role suffix so the second bundle
    does not overwrite the first.
    """
    if not role_id:
        return MAIN_AGENT_NAME
    return f"{MAIN_AGENT_NAME}-{safe_target_name(role_id)}"


class OpenCodeAdapter(ProviderAdapter):
    """OpenCode in companion mode: the OpenCode 1 implementation, and the
    registered class that selects the implementation of the installed major.

    Everything the harness discovers natively is written into its own
    locations: agents and skills under ``<root>/.opencode/``, root guidance as a
    managed block in the root file OpenCode reads, and the MCP server plus the
    hook plugin as keys in ``<root>/.opencode/opencode.json``. The
    provider-independent subagent files under ``.openphysics/agents/opencode/``
    stay the canonical artifacts alongside.

    Concerns live in sibling modules — :mod:`.render`, :mod:`.config`,
    :mod:`.hooks_settings`, :mod:`.transcripts`, :mod:`.readiness` — and this
    class delegates to them, so the harness's several surfaces can be worked on
    independently without contending for one file.

    Constructing the class reads the version memo (:mod:`.probe`, no spawn) and
    returns an :class:`~openphysics.providers.opencode.v2.adapter.OpenCode2Adapter`
    when the installed major is 2. That subclass differs only by the class-level
    seams below — the modules the bodies read through ``self``, the notes and
    the prefix — and by its root-guidance write, so a seam is the one place a
    major's value lives.
    """

    provider_name = "opencode"
    provider_display_name = "OpenCode"
    # OpenCode 1 registers every discovered skill as a slash command of the same
    # name, so a human types `/openphysics-<stem>`. Nothing is rendered for it:
    # the registration is OpenCode's own, and a command file of ours carrying
    # that name would shadow it.
    skill_command_prefix = "/"
    # ``reloads_mid_thread`` keeps the base default. An agent definition is
    # re-read per request, so a recomposed persona *and* its permission ruleset
    # reach a running session at its next turn — but ``tool_set`` also covers
    # the MCP tool list and the instruction files, which are bound at session
    # start, so the conservative default is the accurate answer for the pair.
    harness_major = 1
    #: The tool a parent session dispatches a subagent through.
    dispatch_tool_name = "task"

    # --- class-level seams: the OpenCode 1 values ---------------------------
    # The modules the bodies below render, configure and check through.
    _config = config
    _hooks_settings = hooks_settings
    _render = render
    _readiness = readiness
    # The session reader: discovery, the source stats, the parse.
    _transcripts = transcripts
    # The capability note's clause on what a user types past the skill filter.
    _skill_visibility_clause = (
        "OpenCode also registers every "
        "skill as the slash command /<stem> (not listed by the TUI's `/` "
        "menu; `/skills` lists it), which inlines the body and is "
        "not filtered, so a user who types a guide's name gets it."
    )
    # The render-target notes that differ between the majors; ``{stem}`` is
    # the skill's directory stem.
    _agent_dispatch_note = (
        "Selectable by name through the task tool's "
        "subagent_type; agent files are re-read per request, "
        "so a recompose applies to the next turn."
    )
    _skill_invocation_note = (
        "OpenCode registers it as the slash command /{stem} "
        "as well; that template inlines this body instead of "
        "calling the skill tool, so permission.skill does not "
        "gate it. OpenPhysics writes no command file: a "
        "same-named one would shadow the registration."
    )
    _persona_skill_note = (
        "OpenCode skill at .opencode/skill/{stem}/SKILL.md, "
        "and the slash command /{stem}; the main session "
        "invokes it to take its role."
    )
    _primary_mode_note = (
        "mode: primary is what makes the persona selectable: "
        "`opencode run --agent` on a subagent-mode agent "
        "prints a notice to stderr, runs the default agent, "
        "and exits 0."
    )
    _root_guidance_notes: tuple[str, ...] = (
        "OpenCode reads the first of AGENTS.md, CLAUDE.md it finds and "
        "stops, so the block goes in whichever of the two already "
        "exists — AGENTS.md first — and an AGENTS.md is created only "
        "when neither does.",
        "Root guidance is read at session start, so regenerated guidance "
        "applies to new sessions. User prose outside the managed block "
        "is preserved.",
    )
    # The config notes that name the owned keys; ``{timeout_ms}`` is the
    # per-call budget written.
    _config_mcp_note = (
        "mcp.openphysics launches this project's own server with an "
        "explicit --project-root and an explicit timeout ({timeout_ms} ms); "
        "without the timeout key each call falls to the MCP SDK default."
    )
    _config_plugin_note = (
        "The plugin entry points at the shim inside the installed "
        "OpenPhysics package, so the project carries no OpenPhysics "
        "JavaScript and OpenCode applies no approval gate to it."
    )

    def __new__(cls, *args: Any, **kwargs: Any) -> "OpenCodeAdapter":
        """Select the implementation of the installed major.

        Only the registered class selects: a subclass, and this class built
        when the memo says OpenCode 1, construct as themselves. The OpenCode 2
        package is imported here, on demand, so listing the providers never
        imports it and an error in it cannot take another provider down.
        """
        if cls is OpenCodeAdapter and probe.installed_major() == 2:
            from .v2.adapter import OpenCode2Adapter

            return super().__new__(OpenCode2Adapter)
        return super().__new__(cls)

    def __init__(
        self,
        opencode_paths: OpenCodePaths | None = None,
        logger: ProjectLogger | None = None,
        *,
        probe_database: bool = True,
        probe_runner: probe.ProbeRunner | None = None,
    ) -> None:
        self._opencode_paths = opencode_paths
        self._probe_database = probe_database
        self._probe_runner = probe_runner
        # Readiness refreshes on its own thread while transcript observation
        # polls on another, and both resolve through here: without the lock a
        # cold adapter reached from both at once spawns two probes.
        self._paths_lock = threading.Lock()
        self.logger = logger
        # A resolution that fails is logged once per adapter, not per call.
        self._resolution_failure_logged = False
        # Where each database source's last parse stopped, keyed by its
        # logical path; process-local, so a parse after a restart reads whole.
        self._transcript_continuations: dict[str, transcripts.ReadContinuation] = {}

    @property
    def opencode_paths(self) -> OpenCodePaths:
        """OpenCode's roots and the session database, resolved once."""
        return self._resolve_paths()

    def _resolve_paths(self, project_root: Path | None = None) -> OpenCodePaths:
        """Resolve OpenCode's roots, asking the binary which database it opens.

        The channel decides the database filename and cannot be inferred from
        outside the install, so the binary is asked instead — once per adapter,
        never per transcript call, and never at import or construction: a bare
        adapter is built to render, to compare drift, and to answer capability
        questions, none of which reads the database. The subcommand is the
        class's major's (``db path`` on OpenCode 1, ``debug paths db`` on
        OpenCode 2); the version is resolved first, and where nothing decided
        it — no banner, no database verdict — both are asked, OpenCode 2's
        first.

        The probe is skipped where the answer cannot matter or the subprocess
        would be unwelcome: an ``opencode_paths`` handed in by a caller is the
        answer already, ``probe_database=False`` says not to ask, and a
        ``project_root`` in authoring mode is the OpenPhysics source checkout,
        which OpenCode is not running against. Every skip leaves OpenCode's own
        rule to name the file, which is where this adapter stood before the
        probe existed.
        """
        if self._opencode_paths is not None:
            return self._opencode_paths
        should_probe = self._should_probe(project_root)
        arm: probe.DatabaseArm = self.harness_major
        if should_probe:
            entry = self._resolve_version_entry(project_root)
            if entry.evidence == probe.EVIDENCE_DEFAULT:
                arm = "auto"
        with self._paths_lock:
            if self._opencode_paths is None:
                self._opencode_paths = probe.resolve_paths(
                    probe_database=should_probe,
                    runner=self._probe_runner,
                    major=arm,
                )
            return self._opencode_paths

    def resolve_harness_version(self, project_root: Path | None = None) -> int:
        """Resolve the installed OpenCode version into the memo; return the
        implementation major it selects.

        One ``--version`` spawn under the database probe's 5 s bound when the
        memo holds nothing current for the installed executable, nothing
        otherwise; a failed probe keeps a known version and otherwise leaves
        the evidence ladder's verdict (:func:`probe.resolve_version`). In
        authoring mode and with ``probe_database=False`` nothing is probed and
        the memo's answer stands.

        Total: a resolution that raises — whatever the binary, the override or
        the filesystem did — is logged once through this adapter's logger and
        the memo's current answer is returned, so no compose, provider read or
        setup action fails on it.
        """
        return probe.implementation_major(
            self._resolve_version_entry(project_root).major
        )

    def _resolve_version_entry(self, project_root: Path | None) -> probe.VersionEntry:
        """:meth:`resolve_harness_version`'s entry, never raising."""
        try:
            if self._should_probe(project_root):
                return probe.resolve_version(runner=self._probe_runner)
        except Exception as exc:
            if not self._resolution_failure_logged:
                self._resolution_failure_logged = True
                try:
                    self._logger().warning(
                        "provider.opencode",
                        "harness_version_unresolved",
                        "The installed OpenCode version could not be resolved "
                        f"({type(exc).__name__}: {exc}); the remembered answer "
                        "stands.",
                    )
                except Exception:
                    pass
        return probe.installed_entry()

    def _should_probe(self, project_root: Path | None) -> bool:
        if not self._probe_database:
            return False
        if project_root is None:
            return True
        from openphysics.authoring_mode import detect_authoring_mode

        return not detect_authoring_mode(project_root)

    # --- capability reporting -------------------------------------------

    def capabilities(self) -> ProviderCapabilities:
        # Spawn-free: the version fields read the memo, the major and the
        # prefix are the class's own.
        installed = probe.installed_entry()
        return ProviderCapabilities(
            skill_command_prefix=self.skill_command_prefix,
            harness_version=installed.version_text,
            harness_major=self.harness_major,
            harness_version_verified=installed.verified,
            skills="exact",
            native_delegation="exact",
            transcript_observation=self._transcripts.OBSERVATION_STATUS,
            # Dispatch calls issued in one assistant step run concurrently: on
            # OpenCode 1 `task` calls do with no experimental flag, which gates
            # only the tool's detached `background` parameter; on OpenCode 2
            # the same is inferred for `subagent`. The firing diagnostic reads
            # this to decide whether an all-id-less brief window means the
            # attribution hook stopped firing.
            parallel_dispatch=True,
            context_policies={
                # A subagent starts in its own child session with no inherited
                # transcript.
                "fresh": "exact",
                # Carried as bootstrap text in the dispatch prompt.
                "inherit_minimal": "approximate",
                # No fork primitive; degrades through the ladder.
                "inherit_full": "unsupported",
                "resume_existing": "advisory_only",
            },
            notes=[
                "Subagent and main personas are rendered as native OpenCode agent "
                "definitions under .opencode/agent/, each carrying its own prompt, "
                "tool permissions, and skill visibility.",
                _SKILL_VISIBILITY_NOTE_LEAD + self._skill_visibility_clause,
                "Model values reach the agent frontmatter verbatim: OpenCode "
                "accepts any provider/model string and reports an invalid one "
                "itself, so OpenPhysics keeps no OpenCode model catalog.",
                self._transcripts.OBSERVATION_NOTE,
            ],
            # No OpenCode model catalog (see the note above), and effort is not
            # rendered: OpenCode expresses it as a per-model `variant`, whose
            # mapping is not settled.
            model_candidates=[],
            effort_candidates=[],
        )

    def resolve_instruction_visibility(self, visibility_request: Any) -> dict[str, Any]:
        """Per-bundle visibility, keyed on the delivery mechanism.

        Every OpenPhysics bundle reaches OpenCode through a surface the harness
        scopes per agent: a subagent's instructions are its agent file's prompt,
        which replaces the default system prompt outright; the main persona is
        the same thing in a `mode: primary` agent, so the main slot is
        role-scoped too rather than riding a workspace-wide instruction stream;
        and a capability or guide is a natively discovered skill whose listing
        and load are filtered per agent.
        """
        bundle_id = str(getattr(visibility_request, "bundle_id", None) or "")
        slot = getattr(visibility_request, "member_slot", None)
        if bundle_id.startswith("staff.") and slot == "subagent":
            status = "exact"
            notes = [
                "Subagent definitions at .opencode/agent/<name>.md carry the "
                "role's own prompt, its permission allowlist over the OpenPhysics "
                "MCP tools, and its guide denies — genuine per-role isolation.",
            ]
        elif bundle_id.startswith("staff.") and slot == "main":
            status = "exact"
            notes = [
                "The main persona is a mode: primary agent definition, so the "
                "main thread carries role-scoped instructions, tools, and skill "
                "visibility rather than a workspace-wide instruction stream. It "
                "must be selected (--agent openphysics-main, or the agent "
                "switch); a session left on the default agent has the root "
                "guidance and reaches the persona by invoking its skill.",
            ]
        elif bundle_id.startswith("capability.") or bundle_id.startswith("guide."):
            status = "exact"
            notes = [
                "Standalone bundles render to .opencode/skill/<stem>/SKILL.md as "
                "natively discovered skills; each agent's listing is filtered by "
                "its own permission.skill rules.",
            ]
        else:
            status = "approximate"
            notes = ["Bundle id namespace is unknown; visibility cannot be guaranteed."]
        return {
            "status": status,
            "bundle_id": bundle_id,
            "notes": notes,
            "dimensions": {name: status for name in _VISIBILITY_DIMENSIONS},
        }

    def resolve_model_effort(self, staff: Any) -> dict[str, Any]:
        """Resolve per-staff-member model/effort settings.

        Model is ``exact`` for every slot: subagents and the main persona are
        both agent definitions, and a staffing model value is written into the
        frontmatter verbatim — OpenCode accepts any ``provider/model`` string
        and reports an invalid one itself.

        A value carrying no ``/`` is ``invalid``: OpenCode splits the string on
        it, so a bare id names a provider with an empty model and the agent
        fails when it is dispatched. That is the shape another harness's model
        value arrives in.

        Effort is ``unsupported``: OpenCode expresses it as a per-model
        ``variant`` rather than as a free scale, and OpenPhysics renders no
        variant, so an effort preference reaches nothing.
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
            requested = entry.get("model")
            bare = bool(requested) and "/" not in str(requested)
            result[uid] = {
                "slot": entry.get("slot", "main"),
                "roles": staff_member_roles(entry),
                "model": {
                    "requested": requested,
                    "status": "invalid" if bare else "exact",
                    "note": (
                        "OpenCode resolves a model as provider/model; a bare id "
                        "names a provider with no model and the agent fails when "
                        "it is dispatched."
                        if bare
                        else "Model is written verbatim into the OpenCode agent "
                        "definition's frontmatter."
                    ),
                },
                "effort": {
                    "requested": entry.get("effort"),
                    "status": "unsupported",
                    "note": (
                        "OpenCode expresses effort as a per-model variant, which "
                        "OpenPhysics does not render; the request reaches nothing."
                    ),
                },
            }
        return result

    # --- render ----------------------------------------------------------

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
        return self._render.render_standalone_skill(
            bundle, pointer_paths=pointer_paths
        ).content

    def render_skill_artifacts(
        self,
        bundle_set: Any,
        paths: Any,
        *,
        staffing: Any = None,  # accepted for API compatibility; member info is on each bundle
        role_summaries: dict[str, Any] | None = None,
        canon_body: str = "",
    ) -> list[RenderTarget]:
        """Write every OpenCode artifact for one composition.

        Layout:

        - subagent staff → ``<agents_dir>/opencode/<name>.md`` (the canonical
          contract artifact) and ``<native>/.opencode/agent/<name>.md`` (what
          OpenCode discovers);
        - main staff → one ``<native>/.opencode/skill/<stem>/SKILL.md`` per
          stem the compositor assigned it (the persona as a skill, which
          OpenCode also registers as a slash command) and a ``mode: primary``
          agent definition beside the subagents;
        - capability/guide standalones →
          ``<native>/.opencode/skill/<stem>/SKILL.md``, mirrored into
          ``<generated_dir>/opencode/skills/`` for diffs and manifests;
        - root guidance → a managed block in ``<root>/AGENTS.md`` or
          ``<root>/CLAUDE.md`` (whichever OpenCode reads), with the block body
          staged at ``<generated_dir>/opencode/root_guidance.md``;
        - MCP routing and the hook plugin → ``<native>/.opencode/opencode.json``.

        In authoring mode ``provider_native_root`` redirects every native path
        under ``<install>/.tmp/native/``, so the install checkout is never
        registered with OpenCode.

        The installed version is resolved first, so the version fields of the
        capabilities snapshot below are the memo's current answer on every
        render path.
        """
        self.resolve_harness_version(Path(paths.root))
        render = self._render
        agents_dir = paths.agents_dir / "opencode"
        agents_dir.mkdir(parents=True, exist_ok=True)
        generated_opencode_dir = paths.generated_dir / "opencode"
        skills_staging_dir = generated_opencode_dir / "skills"
        skills_staging_dir.mkdir(parents=True, exist_ok=True)
        native_root = paths.provider_native_root
        native_dir = project_opencode_dir(native_root)
        agents_native_dir = native_dir / "agent"
        skills_native_dir = native_dir / "skill"

        capabilities = self.capabilities()
        targets: list[RenderTarget] = []
        current_agent_files: set[str] = set()
        current_native_agent_files: set[str] = set()
        current_skill_stems: set[str] = set()
        current_staging_files: set[str] = set()
        current_guidance_files: set[str] = set()

        main_bundle_count = sum(1 for b in bundle_set if render.is_main_staff_bundle(b))

        # First pass: the skill each pointer target renders to, so bodies can
        # substitute a reference against the path the agent will read.
        pointer_paths = pointer_skill_paths(
            bundle_set, lambda stem: skills_native_dir / stem / "SKILL.md"
        )

        for bundle in bundle_set:
            kind = getattr(bundle, "bundle_kind", None)
            content = render.substitute_opencode_pointers(bundle, pointer_paths)

            if render.is_subagent_staff_bundle(bundle):
                name = render.agent_name(bundle)
                destination = agents_dir / f"{name}.md"
                current_agent_files.add(destination.name)
                _harness_files.write_text_or_raise(destination, content)
                targets.append(
                    RenderTarget(
                        target_id=f"opencode.skill.{bundle.bundle_id}",
                        artifact_kind="skill_file",
                        bundle_id=bundle.bundle_id,
                        role_target=",".join(bundle.roles)
                        if getattr(bundle, "roles", None)
                        else None,
                        destination=str(destination),
                        format="opencode_skill_markdown",
                        write_policy="overwrite",
                        content_hash=stable_hash({"content": content}),
                        visibility_status=capabilities.skills,
                        setup_required=False,
                        readiness_impact="skills",
                        compatibility_notes=list(capabilities.notes),
                    )
                )
                targets.append(
                    self._write_agent_definition(
                        bundle,
                        name=name,
                        mode="subagent",
                        body=content,
                        agents_native_dir=agents_native_dir,
                        bundle_set=bundle_set,
                        role_summaries=role_summaries,
                        current_native_agent_files=current_native_agent_files,
                        extra_notes=[self._agent_dispatch_note],
                    )
                )
                continue

            if kind in ("capability_standalone", "guide_standalone"):
                # A main-slot persona renders under this stem, so the persona
                # is what the harness discovers there (the compositor decided
                # it; see `InstructionBundle.superseded_by_main`).
                if getattr(bundle, "superseded_by_main", False):
                    continue
                rendered = render.render_standalone_skill(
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
                    "the guide is loaded on demand by name"
                    if kind == "guide_standalone"
                    else "agents load this skill on demand by name"
                )
                targets.append(
                    RenderTarget(
                        target_id=f"opencode.skill.{bundle.bundle_id}",
                        artifact_kind="skill_file",
                        bundle_id=bundle.bundle_id,
                        role_target=",".join(bundle.roles)
                        if getattr(bundle, "roles", None)
                        else None,
                        destination=str(native_dest),
                        format="opencode_skill_markdown",
                        write_policy="overwrite",
                        content_hash=stable_hash({"content": skill_md}),
                        visibility_status=capabilities.skills,
                        setup_required=False,
                        readiness_impact="skills",
                        compatibility_notes=[
                            f"OpenCode skill at .opencode/skill/{stem}/SKILL.md; "
                            f"{invoker} through the skill tool, subject to the "
                            "calling agent's permission.skill rules.",
                            self._skill_invocation_note.format(stem=stem),
                            *capabilities.notes,
                        ],
                    )
                )
                continue

            if render.is_main_staff_bundle(bundle):
                role_id = getattr(bundle, "role_id", None) or (
                    bundle.roles[0] if getattr(bundle, "roles", None) else None
                )
                split = main_bundle_count > 1
                # The persona as skills: one .opencode/skill/<stem>/SKILL.md
                # per stem the compositor assigned this bundle, which the user
                # invokes by name.
                for stem, description in getattr(bundle, "main_skill_stems", ()):
                    current_skill_stems.add(stem)
                    skill_md = render.format_skill_md(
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
                            target_id=f"opencode.main_skill.{stem}",
                            artifact_kind="main_agent_persona",
                            bundle_id=bundle.bundle_id,
                            role_target=role_id,
                            destination=str(native_dest),
                            format="opencode_skill_markdown",
                            write_policy="overwrite",
                            content_hash=stable_hash({"content": skill_md}),
                            visibility_status=capabilities.skills,
                            setup_required=False,
                            readiness_impact="skills",
                            compatibility_notes=[
                                self._persona_skill_note.format(stem=stem),
                                "Beside the native primary agent below, which is "
                                "what carries the main thread's role-scoped tools "
                                "and skills.",
                            ],
                        )
                    )
                # The selectable primary agent: the same persona as an agent
                # definition, which is what gives the main thread role-scoped
                # tools and skills.
                targets.append(
                    self._write_agent_definition(
                        bundle,
                        name=main_agent_name(role_id if split else None),
                        mode="primary",
                        body=content,
                        agents_native_dir=agents_native_dir,
                        bundle_set=bundle_set,
                        role_summaries=role_summaries,
                        current_native_agent_files=current_native_agent_files,
                        extra_notes=[
                            self._primary_mode_note,
                            "An agent prompt replaces OpenCode's model-default "
                            "behavioral prompt only; the root guidance file, the "
                            "MCP server instructions, and the skill listing are "
                            "still appended to every request.",
                        ],
                    )
                )

        # Root guidance: the staging copy, then the managed block in the root
        # guidance file OpenCode reads.
        generated_opencode_dir.mkdir(parents=True, exist_ok=True)
        guidance_body = render.render_root_guidance(canon_body)
        staging_path = generated_opencode_dir / render.ROOT_GUIDANCE_FILE_NAME
        # Read before the overwrite below: this is what identifies the block
        # this adapter installed, among any others carrying the same markers.
        previous_guidance_body = read_previous_staged_body(staging_path)
        current_guidance_files.add(staging_path.name)
        _harness_files.write_text_or_raise(staging_path, guidance_body)
        targets.append(
            RenderTarget(
                target_id="opencode.root_guidance.staging",
                artifact_kind="root_guidance_staging",
                bundle_id=None,
                role_target=None,
                destination=str(staging_path),
                format="opencode_root_markdown",
                write_policy="overwrite",
                content_hash=stable_hash({"content": guidance_body}),
                visibility_status="advisory_only",
                setup_required=False,
                readiness_impact="skills",
                compatibility_notes=[
                    "Inspectable staging copy of the managed guidance block, and "
                    "what readiness compares the installed block against; not an "
                    "OpenCode load path (the root guidance file is)."
                ],
            )
        )
        # The install repo is not an OpenCode research workspace; skip the root
        # write in authoring mode, exactly as the Codex adapter does. The
        # staging copy above still lands for inspection.
        if not paths.authoring_mode:
            targets.append(
                self._write_root_guidance(
                    Path(paths.root),
                    body=guidance_body,
                    previous_body=previous_guidance_body,
                )
            )

        self._sweep_stale(
            agents_dir,
            "*.md",
            current_agent_files,
            prefix=None,
        )
        self._sweep_stale(
            agents_native_dir,
            "openphysics-*.md",
            current_native_agent_files,
            prefix="openphysics-",
        )
        self._sweep_stale(
            skills_staging_dir, "*.md", current_staging_files, prefix=None
        )
        self._sweep_stale(
            generated_opencode_dir, "*.md", current_guidance_files, prefix=None
        )
        self._sweep_stale_skill_dirs(skills_native_dir, current_skill_stems)
        # Drop the retired persona artifacts: the main persona is a skill, so
        # nothing writes `.openphysics/generated/main_agent*.md` any more.
        for stale in paths.generated_dir.glob("main_agent*.md"):
            try:
                stale.unlink()
            except OSError:
                pass

        # Per-harness adapter-dir target, emitted on the live path so it does
        # not depend on the thin adapters/ wrapper.
        targets.append(
            RenderTarget(
                target_id="opencode.adapter_dir",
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
                    "Per-harness adapter dir for opencode: subagent definitions "
                    "render to the location this harness discovers natively."
                ],
            )
        )
        targets.append(self._write_config(paths, native_root=native_root))
        return targets

    def _write_agent_definition(
        self,
        bundle: Any,
        *,
        name: str,
        mode: str,
        body: str,
        agents_native_dir: Path,
        bundle_set: Any,
        role_summaries: dict[str, Any] | None,
        current_native_agent_files: set[str],
        extra_notes: list[str],
    ) -> RenderTarget:
        """Write one ``.opencode/agent/<name>.md`` and describe it."""
        render = self._render
        permission = render.agent_permission(
            tuple(getattr(bundle, "composed_tool_ids", ()) or ()),
            non_reader_guide_stems(bundle_set, getattr(bundle, "roles", ()) or ()),
        )
        agent_md = render.render_agent_markdown(
            description=render.agent_description(bundle, role_summaries),
            mode=mode,
            body=body,
            permission=permission,
            model=getattr(bundle, "member_model", None),
        )
        agents_native_dir.mkdir(parents=True, exist_ok=True)
        file_name = f"{name}.md"
        current_native_agent_files.add(file_name)
        _harness_files.write_text_or_raise(agents_native_dir / file_name, agent_md)
        return RenderTarget(
            target_id=f"opencode.agent.{bundle.bundle_id}",
            artifact_kind="custom_agent_definition",
            bundle_id=bundle.bundle_id,
            role_target=",".join(bundle.roles) if getattr(bundle, "roles", None) else None,
            destination=str(agents_native_dir / file_name),
            format="opencode_agent_markdown",
            write_policy="overwrite",
            content_hash=stable_hash({"content": agent_md}),
            visibility_status=self.capabilities().native_delegation,
            setup_required=False,
            readiness_impact="adapters",
            compatibility_notes=[
                "OpenCode agent definition at .opencode/agent/<name>.md; the "
                "permission map denies the OpenPhysics MCP namespace and allows "
                "exactly this role's composed tools, and denies the guides "
                "outside its reader sets.",
                *extra_notes,
            ],
        )

    def _write_root_guidance(
        self, project_root: Path, *, body: str, previous_body: str | None = None
    ) -> RenderTarget:
        """Merge the managed guidance block into the root file OpenCode reads,
        through a link as in place (:func:`write_managed_guidance`).

        A file the daemon cannot read as UTF-8 or write is reported as a
        ``manual`` target rather than raised: a condition to report, not one
        that costs the rest of the render.
        """
        path = self._render.root_guidance_target(project_root)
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
            self._logger().warning("provider.opencode", "root_guidance_not_written", note)
            return RenderTarget(
                target_id="opencode.root_guidance",
                artifact_kind="root_project_instructions",
                bundle_id=None,
                role_target=None,
                destination=str(path),
                format="opencode_root_markdown",
                write_policy="manual",
                content_hash=None,
                visibility_status="unsupported",
                setup_required=True,
                readiness_impact="skills",
                compatibility_notes=[
                    note,
                    "The staged block body under .openphysics/generated/opencode/ "
                    "is the content to install by hand, between the OpenPhysics "
                    "guidance markers.",
                ],
            )
        return RenderTarget(
            target_id="opencode.root_guidance",
            artifact_kind="root_project_instructions",
            bundle_id=None,
            role_target=None,
            destination=str(path),
            format="opencode_root_markdown",
            write_policy="merge",
            content_hash=stable_hash({"content": merged}),
            visibility_status="exact",
            setup_required=False,
            readiness_impact="skills",
            compatibility_notes=list(self._root_guidance_notes),
        )

    def _write_config(self, paths: Any, *, native_root: Path) -> RenderTarget:
        """Write the two owned keys of ``.opencode/opencode.json``.

        A file that cannot be parsed is left alone and reported as a manual
        target: overwriting it would discard the user's own keys. A file the
        filesystem refuses the write of is reported the same way, and so is a
        file the writer could not update its own entries in — a JSONC file it
        could not edit or replace, a configuration whose text does not encode
        — whose note carries the edits to make by hand.
        """
        config_module = self._config
        command = self._mcp_server_command(Path(paths.root).resolve())
        plugin_target = self._hooks_settings.plugin_spec()
        notes = [
            self._config_mcp_note.format(
                timeout_ms=config_module.DEFAULT_MCP_TIMEOUT_MS
            ),
            self._config_plugin_note,
            _CONFIG_SCOPE_NOTE,
        ]
        try:
            config_path, config_hash = config_module.write_opencode_config(
                Path(paths.root),
                config_root=native_root,
                mcp_entry=config_module.openphysics_mcp_entry(command=command),
                plugin_target=plugin_target,
            )
        except (config_module.OpenCodeConfigError, OSError) as exc:
            # A file the daemon may not write is left alone as an unparseable
            # one is.
            self._logger().warning(
                "provider.opencode",
                getattr(exc, "event", readiness.CONFIG_UNWRITABLE_EVENT),
                str(exc),
            )
            return RenderTarget(
                target_id="opencode.project_config",
                artifact_kind="harness_mcp_routing",
                bundle_id=None,
                role_target=None,
                destination=str(project_opencode_config_path(native_root)),
                format="json",
                write_policy="manual",
                content_hash=None,
                visibility_status="unsupported",
                setup_required=True,
                readiness_impact="adapters",
                compatibility_notes=[
                    f"{exc} "
                    + (
                        _MANUAL_EDIT_NOTE
                        if isinstance(exc, config_module.OpenCodeConfigNeedsManualEditError)
                        else _REPAIR_NOTE
                    ),
                    *notes,
                ],
            )
        return RenderTarget(
            target_id="opencode.project_config",
            artifact_kind="harness_mcp_routing",
            bundle_id=None,
            role_target=None,
            destination=str(config_path),
            format="json",
            write_policy="merge",
            content_hash=config_hash,
            visibility_status="exact",
            setup_required=False,
            readiness_impact="adapters",
            compatibility_notes=notes,
        )

    @staticmethod
    def _mcp_server_command(project_root: Path) -> list[str]:
        """The OpenPhysics MCP entry's command array, on both majors.

        OpenCode's local-MCP schema takes one array, interpreter first. The
        daemon writing this config is by construction already running under the
        interpreter that has ``openphysics`` installed, so ``sys.executable`` is
        the right command to write.
        """
        return [
            sys.executable,
            "-P",
            "-m",
            "openphysics.mcp.server",
            "--project-root",
            str(project_root),
        ]

    @staticmethod
    def _sweep_stale(
        directory: Path,
        pattern: str,
        current: set[str],
        *,
        prefix: str | None,
    ) -> None:
        """Drop files this compose no longer produces.

        ``prefix`` scopes the sweep to OpenPhysics-authored names where the
        directory is shared with the user (``.opencode/agent/`` holds their own
        agents too); ``None`` is for directories OpenPhysics owns outright. A
        stale entry that is itself a link, dangling or not, is removed as the
        link it is, and what it leads to is left. A stale name that a current
        entry, itself a link, leads to is that entry and stays; a stale name
        hard-linked to a current file is another entry, removed.
        """
        if not _harness_files.kind(directory).is_dir:
            return
        current_entries = _harness_files.identities(
            path for path in (directory / name for name in current) if _harness_files.is_link(path)
        )
        for stale in directory.glob(pattern):
            if stale.name in current:
                continue
            if prefix is not None and not stale.name.startswith(prefix):
                continue
            if _harness_files.is_link(stale):
                _harness_files.remove_link(stale)
                continue
            if _harness_files.identity(stale) in current_entries:
                continue
            if not _harness_files.kind(stale).is_file:
                continue
            try:
                stale.unlink()
            except OSError:
                pass

    @staticmethod
    def _sweep_stale_skill_dirs(skills_dir: Path, current_stems: set[str]) -> None:
        """Drop OpenPhysics skill directories no current bundle backs.

        The bare ``openphysics`` stem is ours too, and is named explicitly
        rather than by a wider glob, which would reach a user skill whose name
        merely starts with the product's.

        A rendered skill directory holds one ``SKILL.md``, so anything else in
        one is a user's. Only a regular file is unlinked; a child that is a
        directory, or that cannot be read at all, is left where it is and the
        directory with it. Removing ``SKILL.md`` is what stops OpenCode
        discovering the retired skill; readiness names the residue
        (``readiness._skills_check``). A stale entry that is itself a link,
        dangling or not, is removed as the link it is, and nothing in what it
        leads to is listed or removed. A stale name that a current entry,
        itself a link, leads to is that entry and stays.
        """
        if not readiness._is_dir(skills_dir):
            return
        current_entries = _harness_files.identities(
            path
            for path in (skills_dir / stem for stem in current_stems)
            if _harness_files.is_link(path)
        )
        for entry in (*skills_dir.glob("openphysics-*"), skills_dir / "openphysics"):
            if entry.name in current_stems:
                continue
            if _harness_files.is_link(entry):
                _harness_files.remove_link(entry)
                continue
            if _harness_files.identity(entry) in current_entries:
                continue
            if not readiness._is_dir(entry):
                continue
            emptied = True
            for child in readiness._dir_entries(entry):
                if not readiness._is_file(child):
                    emptied = False
                    continue
                try:
                    child.unlink()
                except OSError:
                    emptied = False
            if not emptied:
                continue
            try:
                entry.rmdir()
            except OSError:
                pass

    # --- transcripts (see .transcripts) ----------------------------------

    def discover_transcripts(
        self, project_root: Path | None = None
    ) -> TranscriptDiscovery:
        return self._transcripts.discover_transcripts(
            provider_name=self.provider_name,
            database=self._resolve_paths(project_root).database,
            project_root=project_root,
        )

    def parse_transcript(self, path_or_source_id: str | Path) -> ObservedSession:
        return self._transcripts.parse_transcript(
            path_or_source_id,
            provider_name=self.provider_name,
            database=self.opencode_paths.database,
            dispatch_tool_name=self.dispatch_tool_name,
        )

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
        """Read one session source whose stat moved: an OpenCode 1 session is
        read whole; see :func:`.transcripts.parse_transcript_incrementally`."""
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
        )

    def transcript_source_stat(self, source: TranscriptSource) -> TranscriptStat:
        return self._transcripts.transcript_source_stat(source)

    def transcript_source_stats(
        self, sources: list[TranscriptSource]
    ) -> dict[str, TranscriptStat | OSError]:
        return self._transcripts.transcript_source_stats(sources)

    def match_change_attribution(
        self,
        change_rows: list[dict[str, Any]],
        observed_sessions: list[ObservedSession],
        *,
        should_stop: Callable[[], bool] | None = None,
    ) -> list[ChangeAttribution]:
        return self._transcripts.match_change_attribution(
            change_rows, observed_sessions, should_stop=should_stop
        )

    # --- hooks (see .hooks_settings) -------------------------------------

    def hook_firing_surface(self, project_root: Path) -> HookFiringSurface:
        return self._hooks_settings.hook_firing_surface(project_root)

    def attention_config_paths(self, project_root: Path) -> tuple[Path, ...]:
        """``<project>/.opencode/opencode.json`` — the plugin registration the
        inbox's firing verdict reads, and the file OpenCode's own tooling
        rewrites."""

        return (project_opencode_config_path(project_root),)

    # --- readiness and setup (see .readiness) ----------------------------

    def readiness_checks(self, project_root: Path) -> list[ReadyCheck]:
        # The rows report on the paths this adapter observes, not on a second
        # resolution of its own: the database row's whole subject is whether
        # the file being read is the file OpenCode writes.
        # The entries the writer would write, so a JSONC file the writer
        # cannot rewrite is judged, and its hand edits listed, against them.
        return self._readiness.readiness_checks(
            project_root,
            provider_name=self.provider_name,
            paths=self._resolve_paths(project_root),
            mcp_entry=self._config.openphysics_mcp_entry(
                command=self._mcp_server_command(Path(project_root).resolve())
            ),
            plugin_target=self._hooks_settings.plugin_spec(),
        )

    def setup_actions(self) -> list[SetupAction]:
        return self._readiness.setup_actions(provider_name=self.provider_name)

    def initial_setup_action_ids(self) -> tuple[str, ...]:
        return self._readiness.initial_setup_action_ids(
            provider_name=self.provider_name
        )

    def run_setup_action(self, action_id: str, project_root: Path) -> SetupActionResult:
        # The dismiss action classifies the workspace, so it acts on the paths
        # this adapter observes rather than on a second resolution of its own —
        # the invariant `readiness_checks` states above. It is also the only
        # action that reads them, and resolving asks the binary `db path`, which
        # opens (and on a never-run install creates) OpenCode's database.
        # Configure would pay that for a value it discards, and it is what
        # project initialization and a provider switch run unattended.
        bare = action_id
        prefix = f"{self.provider_name}."
        if bare.startswith(prefix):
            bare = bare[len(prefix) :]
        paths = (
            self._resolve_paths(project_root)
            if bare == self._readiness.DISMISS_ACTION_ID
            else None
        )
        return self._readiness.run_setup_action(
            action_id,
            project_root,
            provider_name=self.provider_name,
            paths=paths,
        )

    def _logger(self) -> ProjectLogger:
        if self.logger is None:
            return NullProjectLogger()  # type: ignore[return-value]
        return self.logger
