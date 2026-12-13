"""Readiness rows and setup actions for the OpenCode 2 implementation.

The row set is the OpenCode 1 module's assembly (:func:`..readiness.
readiness_checks`) with the OpenCode 2 builders passed in for the rows whose
subject differs between the majors: the version row (no floor; the forms
written; the mismatch state for a file in the OpenCode 1 form), the
configuration row over ``mcp.servers.openphysics`` and the ``plugins`` entry,
the JSONC sibling row (``mcp`` owned, and the ``plugins`` removal rule), the
MCP call budget over ``timeout.execution``, the plugin row over the
``plugins`` entry and the plugin directory, the root guidance row over
``AGENTS.md``, the session database row over ``debug paths db``, and the
coexistence sweep. Every other row is the OpenCode 1 builder's, and every
shell-out goes through the OpenCode 1 module's ``_run_opencode``.

The setup actions are the OpenCode 1 module's, dispatched here so configure
writes the OpenCode 2 form (retire first, then the write) through this
package's modules, and dismissal records this module's sweep findings.
"""

from __future__ import annotations

from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping

from openphysics.common import ReadyCheck

from ... import _harness_files, _retire
from ...base import SetupActionResult
from ...opencode_paths import (
    OpenCodePaths,
    project_opencode_config_jsonc_path,
    project_opencode_config_path,
    project_skills_dir,
    resolve_opencode_paths,
)
from ...root_guidance import managed_block_bodies
from .. import readiness as _v1
from ..probe import DATABASE_PATH_ARGS_V2
from ..readiness import (
    CONFIGURE_ACTION_ID,
    DISMISS_ACTION_ID,
    MINIMUM_OPENCODE_VERSION,
    SweepFinding,
    initial_setup_action_ids,
    setup_actions,
)
from ..render import ROOT_GUIDANCE_FILE_NAME
from . import config as v2_config
from . import hooks_settings as v2_hooks
from . import render as v2_render


#: The forms this implementation writes, named by the rows.
HARNESS_MAJOR = 2

#: The skill-name collision rows' id families: a project copy, and a copy under
#: the home directory. Each row's id is the family suffixed with
#: ``:<stem>``, one row per shadowed stem.
COLLISION_ID = "opencode_coexistence_skill_collision"
COLLISION_HOME_ID = "opencode_coexistence_skill_collision_home"

#: How the session database row names the probe it re-asks.
DATABASE_COMMAND = "opencode debug paths db"

#: The version row's mismatch message for a file in the OpenCode 1 form, a
#: template over the prefix the shared builder chooses.
_MISMATCH = (
    "{prefix} this project is configured in the OpenCode 1 form: OpenCode will "
    "not load the OpenPhysics plugin, so subagent work is not attributed, and "
    "it runs the tool connection under Code Mode rather than as native tools."
)

#: The caveat the OpenCode 2 database row carries on every answer that agrees
#: or disagrees with the probe: the probe is the command line's, and a database
#: the background service was given is not what it reports.
_SERVICE_DATABASE_CAVEAT = (
    "A database set on the background service with "
    "'opencode service set env OPENCODE_DB' is not visible here."
)
_DATABASE_READY_FILE = (
    "OpenCode's command line names {reported} as its session database, which "
    "transcript observation reads — {source}. " + _SERVICE_DATABASE_CAVEAT
)
_DATABASE_READY_MEMORY = (
    "OpenCode's command line names an in-memory database, which it and "
    "transcript observation agree on: no session reaches disk, so "
    "observation reports an empty pass naming the reason rather than an "
    "error. " + _SERVICE_DATABASE_CAVEAT
)
_DATABASE_MISMATCH = (
    "OpenCode's command line names {reported} as its session database, and "
    "transcript observation reads {resolved}, {clause}. Sessions run in this "
    "workspace are reported as absent rather than as a misconfiguration, so "
    "change attribution finds nothing to match. " + _SERVICE_DATABASE_CAVEAT
)


# --- readiness --------------------------------------------------------------


def readiness_checks(
    project_root: Path,
    *,
    provider_name: str,
    paths: OpenCodePaths | None = None,
    env: Mapping[str, str] | None = None,
    mcp_entry: dict[str, Any] | None = None,
    plugin_target: Any = None,
) -> list[ReadyCheck]:
    """The OpenCode 2 readiness rows for this workspace; see the module doc.

    ``mcp_entry`` and ``plugin_target`` are the entries the OpenCode 2 writer
    would write; without them they are built here as the configure action
    builds them."""
    if mcp_entry is None:
        from ..adapter import OpenCodeAdapter

        mcp_entry = v2_config.openphysics_mcp_entry(
            command=OpenCodeAdapter._mcp_server_command(Path(project_root).resolve())
        )
    if plugin_target is None:
        plugin_target = v2_hooks.plugin_spec()
    return _v1.readiness_checks(
        project_root,
        provider_name=provider_name,
        paths=paths,
        env=env,
        binary_check=_binary_check,
        config_check=_config_check,
        jsonc_sibling_check=_jsonc_sibling_check,
        mcp_timeout_check=_mcp_timeout_check,
        plugin_check=_plugin_check,
        root_guidance_check=_root_guidance_check,
        database_check=_database_check,
        coexistence_rows=_coexistence_rows,
        harness_major=HARNESS_MAJOR,
        mismatch=_MISMATCH,
        merge=v2_config.apply_openphysics_keys,
        hand_edits=v2_config.hand_edits,
        mcp_entry=mcp_entry,
        plugin_target=plugin_target,
    )


def _binary_check(
    executable: str | None, *, env: Mapping[str, str] | None = None
) -> ReadyCheck:
    """The binary and its version, naming the forms written. No floor beyond
    the major: the class's major is what the row reports. ``env`` is read for
    ``OPENPHYSICS_OPENCODE_PATH``, as the shared builder reads it."""
    return _v1._binary_check(executable, env=env, floor=None, major=HARNESS_MAJOR)


def _database_check(
    paths: OpenCodePaths,
    executable: str | None,
    *,
    env: Mapping[str, str] | None = None,
) -> ReadyCheck:
    """The session database row, over ``debug paths db``."""
    return _v1._database_check(
        paths,
        executable,
        env=env,
        arm=DATABASE_PATH_ARGS_V2,
        command=DATABASE_COMMAND,
        ready_file=_DATABASE_READY_FILE,
        ready_memory=_DATABASE_READY_MEMORY,
        mismatch=_DATABASE_MISMATCH,
    )


def _jsonc_sibling_check(
    project_root: Path, config: Mapping[str, Any]
) -> list[ReadyCheck]:
    """The sibling ``.jsonc`` row: a redefinition of ``mcp``, and the
    ``plugins`` removal rule. A sibling that lists plugins redefines nothing,
    since the array concatenates across layers; its entries, read through
    :func:`v2_config.layered_plugins_entries`, apply after the entry
    Configure writes into ``opencode.json``, in the order
    :func:`v2_config.plugins_verdict` reads."""
    spec = v2_hooks.plugin_spec()
    package = v2_config.plugins_entry_package(spec)

    def removal_of(document: Mapping[str, Any]) -> str | None:
        layered = v2_config.layered_plugins_entries({v2_config.PLUGINS_KEY: [spec]}, document)
        removal = v2_config.plugins_verdict(layered, package).removal
        return removal.entry if removal is not None else None

    return _v1._jsonc_sibling_check(
        project_root,
        config,
        owned_keys=("mcp",),
        plugins_removal_of=removal_of,
    )


def _missing_owned_keys(config: Mapping[str, Any]) -> list[str]:
    missing: list[str] = []
    if v2_config.openphysics_entry_of(config) is None:
        missing.append(f"mcp.servers.{v2_config.MCP_SERVER_KEY}")
    if not any(
        v2_config.plugins_entry_package(entry) is not None
        for entry in v2_config.plugins_values(config)
    ):
        missing.append("a plugins entry")
    return missing


def _config_check(
    project_root: Path,
    config: Mapping[str, Any],
    config_error: str | None,
    *,
    hand_edit: bool = False,
    edits: str | None = None,
    shape: v2_config.OpenCodeOwnedKeyShapeError | None = None,
    standing: Any = None,
    provider_name: str,
    mixed: bool | None = None,
) -> ReadyCheck:
    """The config layer that serves this workspace, over the OpenCode 2 keys;
    the shared builder with the OpenCode 2 owned keys."""
    return _v1._config_check(
        project_root,
        config,
        config_error,
        hand_edit=hand_edit,
        edits=edits,
        shape=shape,
        standing=standing,
        provider_name=provider_name,
        missing_owned_keys=_missing_owned_keys,
        mixed=mixed,
    )


def _execution_budget(entry: Mapping[str, Any]) -> Any:
    timeout = entry.get("timeout")
    return timeout.get("execution") if isinstance(timeout, dict) else None


def _mcp_timeout_check(
    config: Mapping[str, Any], *, provider_name: str
) -> list[ReadyCheck]:
    """The explicit ``timeout.execution`` on ``mcp.servers.openphysics``.

    Without it each tool call falls to OpenCode 2's own 12-hour default, so the
    key is the only per-call budget OpenPhysics sets.
    """
    return _v1._mcp_timeout_check(
        config,
        provider_name=provider_name,
        entry_of=v2_config.openphysics_entry_of,
        budget_of=_execution_budget,
        entry_key=f"mcp.servers.{v2_config.MCP_SERVER_KEY}",
        budget_key="timeout.execution",
        unbudgeted_default="OpenCode 2's own 12-hour default",
    )


_PLUGIN_STALE = (
    "The plugins entry registers {stale}, which is not this installation's "
    "plugin directory: OpenPhysics moved and the entry did not follow."
)
_PLUGIN_MISSING_FILE = (
    "The plugins entry names {target}, which the installed OpenPhysics "
    "package does not carry. OpenCode loads no plugin, so nothing stamps the "
    "per-subagent session id onto a brief and parallel subagents collide on "
    "the shared active-brief slot."
)
_PLUGIN_MISSING_FILE_REMEDY = (
    "Reinstall or upgrade OpenPhysics — the plugin directory ships inside the "
    "package, so the install directory is where it is repaired."
)
_PLUGIN_NO_INTERPRETER = (
    "carries no interpreter in its options, so the plugin loads and registers "
    "no hook"
)
_PLUGIN_BAD_INTERPRETER = (
    "names the interpreter {interpreter}, which does not exist, so every hook "
    "the plugin spawns fails"
)
_PLUGIN_READY = (
    f"The OpenPhysics plugin is registered for OpenCode {HARNESS_MAJOR} and "
    "resolves to {target}. The interpreter resolves correctly. No further "
    "approval required."
)
_PLUGIN_NO_ENTRY = (
    ".opencode/opencode.json has no OpenPhysics plugin entry that "
    f"OpenCode {HARNESS_MAJOR} would load."
)
_PLUGIN_NO_ENTRY_UNVERIFIED = (
    ".opencode/opencode.json has no OpenPhysics plugin entry that OpenCode "
    "would load."
)
#: A removal after our entry disables the plugin; ``{removal}`` is the entry
#: as the file writes it.
_PLUGIN_REMOVED = (
    "A later plugins entry in .opencode/opencode.json ({removal}) disables the "
    "OpenPhysics plugin, so OpenCode 2 does not run it."
)
_PLUGIN_REMOVED_REMEDY = (
    "Remove {removal} from the plugins array of .opencode/opencode.json, or add "
    '"openphysics" after it, then start a new OpenCode session.'
)


def _plugin_check(
    project_root: Path,
    config: Mapping[str, Any],
    *,
    provider_name: str,
    env: Mapping[str, str] | None = None,
    version_verified: bool | None = None,
) -> ReadyCheck:
    """The attribution plugin: the ``plugins`` entry, the plugin directory it
    names inside the installed package, and the interpreter its options name;
    the shared builder with the OpenCode 2 entry and words.

    ``version_verified`` passes through to the shared builder, which defaults
    it to the version memo's answer; without a verified version the no-entry
    cause names no major.

    The ``plugins`` entries are read over both layers, ``opencode.json``'s
    and then the sibling ``opencode.jsonc``'s, in the order OpenCode applies
    them (:func:`v2_config.layered_plugins_entries`), the sibling read once
    for the row. A later removal that disables our entry is this row's cause,
    with a hand-edit remedy since Configure keeps the removal, when it sits in
    ``opencode.json``; one that sits in the sibling is the sibling row's, and
    this row goes on to its other tests, the entry's interpreter among them.
    """
    plugin_dir = v2_hooks.packaged_plugin_dir()
    spec = v2_hooks.plugin_spec()
    package = v2_config.plugins_entry_package(spec)
    sibling = v2_config.read_jsonc_sibling(project_opencode_config_jsonc_path(project_root))

    def removed_here(data: Mapping[str, Any]) -> str | None:
        """The removal in ``opencode.json`` that disables our entry, or ``None``."""
        layered = v2_config.layered_plugins_entries(data, sibling.data)
        removal = v2_config.plugins_verdict(layered, package).removal
        if removal is None or removal.layer != v2_config.CONFIG_LAYER:
            return None
        return removal.entry

    def entry_present(data: Mapping[str, Any]) -> bool:
        layered = v2_config.layered_plugins_entries(data, sibling.data)
        found = v2_config.plugins_verdict(layered, package).entry
        return found is not None and removed_here(data) is None

    hooks = SimpleNamespace(
        plugin_registered=partial(v2_hooks.plugin_registered, sibling=sibling),
        plugin_registration=partial(v2_hooks.plugin_registration, sibling=sibling),
        interpreter_resolves=v2_hooks.interpreter_resolves,
    )
    return _v1._plugin_check(
        project_root,
        config,
        provider_name=provider_name,
        env=env,
        hooks=hooks,
        target=plugin_dir,
        entrypoint=plugin_dir / v2_hooks.PLUGIN_ENTRYPOINT,
        entry_present=entry_present,
        stale_entry=lambda data: v2_config.stale_plugin_entry(data, spec),
        version_verified=version_verified,
        no_entry=_PLUGIN_NO_ENTRY,
        no_entry_unverified=_PLUGIN_NO_ENTRY_UNVERIFIED,
        stale=_PLUGIN_STALE,
        missing_file=_PLUGIN_MISSING_FILE,
        missing_file_remedy=_PLUGIN_MISSING_FILE_REMEDY,
        no_interpreter=_PLUGIN_NO_INTERPRETER,
        bad_interpreter=_PLUGIN_BAD_INTERPRETER,
        ready=_PLUGIN_READY,
        removal_of=removed_here,
        removed=_PLUGIN_REMOVED,
        removed_remedy=_PLUGIN_REMOVED_REMEDY,
    )


# --- root guidance ----------------------------------------------------------


def _root_guidance_check(
    project_root: Path,
    *,
    env: Mapping[str, str] | None = None,
    unreadable: set[Path] | None = None,
) -> ReadyCheck:
    """The managed guidance block in ``AGENTS.md``, the one root guidance file
    OpenCode 2 reads, and whether it still matches the composition.

    OpenCode 2 re-reads a loaded ``AGENTS.md`` before the next model request,
    so a realigned block reaches a running session. The staging copy under
    ``.openphysics/generated/opencode/`` is what the block is compared with, as
    on OpenCode 1, and an ``AGENTS.md`` that does not decode as UTF-8 is the
    shared builder's row of its own, as is one the compose cannot write.
    """
    from openphysics.project import ProjectPaths

    from ...root_guidance import MANAGED_GUIDANCE_FOOTER, MANAGED_GUIDANCE_HEADER

    from ...root_guidance import guidance_write_refusal

    root = Path(project_root)
    target = v2_render.root_guidance_target(root)
    staging_path = (
        ProjectPaths(root).generated_dir / "opencode" / ROOT_GUIDANCE_FILE_NAME
    )
    installed: list[str] = []
    read: _harness_files.Cannot | None = None
    if _v1._is_file(target, unreadable=unreadable):
        text = _harness_files.read_text(target)
        if isinstance(text, _harness_files.Cannot):
            if text.kind == _harness_files.NOT_UTF8:
                return _v1._undecodable_guidance_check(target)
            read = text
        else:
            installed = managed_block_bodies(
                text, MANAGED_GUIDANCE_HEADER, MANAGED_GUIDANCE_FOOTER
            )
    if not installed:
        refused = _v1._guidance_not_writable_check(
            target, staging_path, guidance_write_refusal(target, read)
        )
        if refused is not None:
            return refused
        return ReadyCheck(
            id="opencode_root_guidance",
            label="Root guidance",
            status="warning",
            message=(
                "OpenPhysics root guidance is not installed in AGENTS.md, the "
                "root guidance file OpenCode 2 reads for this workspace. It is "
                "written on compose and picked up before the next model request."
            ),
        )
    staging_body = _v1._staged_body(staging_path, unreadable=unreadable)
    if staging_body is None:
        return ReadyCheck(
            id="opencode_root_guidance",
            label="Root guidance",
            status="unknown",
            message=(
                f"A guidance block is installed in {target.name}, but "
                f"{staging_path} is not there, so nothing here can say whether "
                "the block matches this composition."
            ),
            remedy="Recompose to write the staging copy and refresh the block.",
        )
    if not any(body.strip() == staging_body.strip() for body in installed):
        refused = _v1._guidance_not_writable_check(
            target,
            staging_path,
            _harness_files.replace_refusal(target),
            differs=True,
        )
        if refused is not None:
            return refused
        return ReadyCheck(
            id="opencode_root_guidance",
            label="Root guidance",
            status="warning",
            message=(
                "The OpenPhysics guidance block in AGENTS.md differs from the "
                "generated bundle; recompose to realign it. OpenCode 2 picks the "
                "update up before the next model request."
            ),
        )
    return ReadyCheck(
        id="opencode_root_guidance",
        label="Root guidance",
        status="ready",
        message=(
            "The OpenPhysics guidance block is installed in AGENTS.md, the root "
            "guidance file OpenCode 2 reads for this workspace; a change is "
            "picked up before the next model request."
        ),
    )


# --- the coexistence sweep --------------------------------------------------


def sweep_findings(
    project_root: Path,
    paths: OpenCodePaths,
    *,
    env: Mapping[str, str] | None = None,
    unreadable: set[Path] | None = None,
) -> list[SweepFinding]:
    """Classify the known harness surfaces for a workspace OpenCode 2 is
    active in; silent when the workspace is clean.

    OpenCode 2 reads ``.claude/skills`` as an ordinary low-precedence skill
    source and no ``CLAUDE.md`` at any level, so there is no global guidance
    finding, and a same-named copy of one of ours is shadowed by the
    ``.opencode`` copy rather than raced against it: the collision is one
    dismissible warning per shadowed stem. The flags that stop OpenCode 2 reading
    ``.claude/skills`` live in its background service's environment, which is
    not the daemon's, so they are not read here and only a dismissal clears
    the Claude Code skills finding. ``env`` is accepted for the signature the
    OpenCode 1 sweep has.
    """
    del env
    root = Path(project_root)
    findings: list[SweepFinding] = []

    native = _v1._scan_skills(project_skills_dir(root), unreadable=unreadable)
    project_claude = _v1._scan_skills(root / ".claude" / "skills", unreadable=unreadable)
    home_claude_skills = paths.home / ".claude" / "skills"
    global_claude = _v1._scan_skills(home_claude_skills, unreadable=unreadable)

    native_present = native.present
    project_claude_present = project_claude.present
    global_claude_present = global_claude.present

    # A copy that is the project's own copy under another name — a linked
    # tree or entry — is one directory and shadows nothing.
    project_colliding = _v1._distinct_copies(
        native_present & project_claude_present,
        project_skills_dir(root),
        root / ".claude" / "skills",
    )
    global_colliding = _v1._distinct_copies(
        native_present & global_claude_present,
        project_skills_dir(root),
        home_claude_skills,
    )
    # One row per shadowed stem, its id suffixed with the stem, so each is
    # dismissed on its own and the message names one copy.
    for stem in sorted(project_colliding):
        findings.append(
            SweepFinding(
                id=f"{COLLISION_ID}:{stem}",
                label="Duplicate skill names",
                status="warning",
                message=_collision_message(stem),
                remedy=(
                    "Run 'Configure OpenCode for this project' to retire the "
                    "Claude Code copy, or dismiss this if you keep it on purpose."
                ),
                facts=(stem,),
                dismissible=True,
                setup_action_id=CONFIGURE_ACTION_ID,
            )
        )
    for stem in sorted(global_colliding):
        findings.append(
            SweepFinding(
                id=f"{COLLISION_HOME_ID}:{stem}",
                label="Duplicate skill names",
                status="warning",
                message=_collision_message(stem),
                remedy=(
                    "Dismiss this if you keep the copy under your home directory; "
                    "OpenPhysics never removes it."
                ),
                facts=(stem,),
                dismissible=True,
            )
        )

    stale_openphysics = _v1._stale_copies(
        project_claude_present - native_present,
        root / ".claude" / "skills",
        project_skills_dir(root),
    )
    if stale_openphysics:
        findings.append(
            SweepFinding(
                id="opencode_coexistence_claude_openphysics_skills",
                label="Skills from a previous compose",
                status="warning",
                message=(
                    f".claude/skills carries {_v1._join(stale_openphysics)} from an "
                    "earlier Claude Code compose, and OpenCode ingests that tree. "
                    "Agents are offered skill bodies this composition no longer "
                    "produces."
                ),
                remedy=(
                    "Run 'Configure OpenCode for this project', which retires the "
                    "previous harness's OpenPhysics artifacts first, or dismiss this "
                    "if you keep the Claude Code copies on purpose."
                ),
                facts=tuple(stale_openphysics),
                dismissible=True,
                setup_action_id=CONFIGURE_ACTION_ID,
            )
        )

    foreign_project = sorted(
        stem
        for stem in project_claude_present
        if not _v1._is_openphysics_stem(stem)
    )
    foreign_global = sorted(
        stem
        for stem in global_claude_present
        if not _v1._is_openphysics_stem(stem)
    )
    if foreign_project or foreign_global:
        where = []
        if foreign_project:
            where.append(f".claude/skills ({_v1._join(foreign_project)})")
        if foreign_global:
            where.append(f"{home_claude_skills} ({len(foreign_global)} skills)")
        findings.append(
            SweepFinding(
                id="opencode_coexistence_claude_user_skills",
                label="Claude Code skills in the listing",
                status="warning",
                message=(
                    f"OpenCode 2 also loads skills from {_v1._join(where)}, at a "
                    "lower precedence than .opencode/skills: a Claude Code skill "
                    "with the same name as a composed one is shadowed, and the "
                    "others are offered to OpenPhysics agents beside the composed "
                    "ones and count against the same per-agent listing."
                ),
                remedy=(
                    "Dismiss this if you want them read here. To stop OpenCode 2 "
                    "reading .claude/skills, set the flag on its background "
                    "service — opencode service set env "
                    "OPENCODE_DISABLE_CLAUDE_CODE_SKILLS 1, which stops the "
                    "running service, then opencode service start. OpenPhysics "
                    "does not read the service's managed variables, so dismissing "
                    "is what clears this row."
                ),
                facts=tuple(
                    foreign_project + [f"global:{name}" for name in foreign_global]
                ),
                dismissible=True,
            )
        )

    claude_md = root / "CLAUDE.md"
    if (
        not _harness_files.same_file(claude_md, v2_render.root_guidance_target(root))
        and _v1._has_unmanaged_content(claude_md)
        and not _instructions_name_claude_md(root)
    ):
        findings.append(
            SweepFinding(
                id="opencode_coexistence_shadowed_claude_md",
                label="Unread CLAUDE.md",
                status="warning",
                message=(
                    "CLAUDE.md holds guidance of its own, and OpenCode 2 reads "
                    "AGENTS.md only: nothing in CLAUDE.md reaches an OpenCode "
                    "session."
                ),
                remedy=(
                    "Move the guidance you want OpenCode to see into AGENTS.md. "
                    "OpenPhysics never copies your prose."
                ),
                facts=(_v1._content_fingerprint(claude_md),),
                dismissible=True,
            )
        )

    previous = _v1._previous_harness_artifacts(
        root, unreadable=unreadable, incoming=_retire.OPENCODE_2
    )
    if previous:
        target_name = v2_render.root_guidance_target(root).name
        leading = (
            f"{target_name} is the root guidance file OpenCode reads, and one of "
            "these blocks sits in it, so its text reaches every session until it "
            "is retired. "
            if target_name in previous
            else ""
        )
        findings.append(
            SweepFinding(
                id="opencode_coexistence_previous_harness",
                label="Artifacts from an earlier compose or configure",
                status="warning",
                message=(
                    f"{leading}This workspace still carries OpenPhysics artifacts an "
                    f"earlier compose or configure wrote: {_v1._join(previous)}."
                ),
                remedy=(
                    "Run 'Configure OpenCode for this project', which retires the "
                    "previous harness's OpenPhysics artifacts first, or dismiss this "
                    "if you switch back and forth."
                ),
                facts=tuple(previous),
                dismissible=True,
                setup_action_id=CONFIGURE_ACTION_ID,
            )
        )

    return findings


def _instructions_name_claude_md(project_root: Path) -> bool:
    """Whether the project's ``.opencode/opencode.json`` names ``CLAUDE.md`` in
    its ``instructions`` array, as ``CLAUDE.md``, ``./CLAUDE.md`` or the
    file's absolute path; OpenCode 2 then loads it beside ``AGENTS.md``
    (``instructions.mdx`` § Configuration).

    Only the project file is read: a global config's ``instructions`` cannot
    be seen from here, so a ``CLAUDE.md`` named only there still draws the
    unread row. A glob (``*.md``, ``CLAUDE*``) or a path through ``..``, which
    OpenCode 2 also accepts, is not recognised either; the row stays
    dismissible for those. A file that cannot be read or parsed names nothing.
    """
    root = Path(project_root)
    try:
        config = v2_config.read_opencode_config(project_opencode_config_path(root))
    except (v2_config.OpenCodeConfigError, OSError, ValueError):
        return False
    value = config.get("instructions")
    entries = [value] if isinstance(value, str) else value
    if not isinstance(entries, list):
        return False
    target = root / "CLAUDE.md"
    for entry in entries:
        if not isinstance(entry, str):
            continue
        name = entry[2:] if entry.startswith("./") else entry
        if name == "CLAUDE.md" or Path(entry) == target:
            return True
    return False


def _collision_message(stem: str) -> str:
    return (
        f"{stem} exists under .claude/skills and .opencode/skill. "
        "OpenCode 2 loads the .opencode copy and ignores the other."
    )


def _coexistence_rows(
    project_root: Path,
    paths: OpenCodePaths,
    *,
    provider_name: str,
    env: Mapping[str, str] | None = None,
    unreadable: set[Path] | None = None,
) -> list[ReadyCheck]:
    """The OpenCode 2 sweep's findings as readiness rows, dismissed ones
    dropped; the shared builder over :func:`sweep_findings`."""
    return _v1._coexistence_rows(
        project_root,
        paths,
        provider_name=provider_name,
        env=env,
        unreadable=unreadable,
        sweep=sweep_findings,
    )


# --- setup actions ----------------------------------------------------------


def run_setup_action(
    action_id: str,
    project_root: Path,
    *,
    provider_name: str,
    paths: OpenCodePaths | None = None,
    env: Mapping[str, str] | None = None,
) -> SetupActionResult:
    """Execute one setup action, writing the OpenCode 2 form; see
    :func:`..readiness.run_setup_action`."""
    from openphysics.authoring_mode import detect_authoring_mode

    root = Path(project_root)
    bare = action_id
    prefix = f"{provider_name}."
    if bare.startswith(prefix):
        bare = bare[len(prefix) :]

    if detect_authoring_mode(root):
        raise ValueError(
            "OpenCode provider setup is unavailable in the OpenPhysics authoring "
            "checkout; setup applies only to initialized research projects."
        )

    if bare == CONFIGURE_ACTION_ID:
        return _v1._run_configure(
            root,
            action_id=bare,
            config=v2_config,
            hooks=v2_hooks,
            incoming=_retire.OPENCODE_2,
        )
    if bare == DISMISS_ACTION_ID:
        return _v1._run_dismiss(
            root,
            action_id=bare,
            provider_name=provider_name,
            paths=paths or resolve_opencode_paths(env=env),
            env=env,
            sweep=sweep_findings,
        )
    raise ValueError(f"Unsupported OpenCode setup action: {action_id}")


__all__ = [
    "CONFIGURE_ACTION_ID",
    "DATABASE_COMMAND",
    "DISMISS_ACTION_ID",
    "HARNESS_MAJOR",
    "MINIMUM_OPENCODE_VERSION",
    "initial_setup_action_ids",
    "readiness_checks",
    "run_setup_action",
    "setup_actions",
    "sweep_findings",
]
