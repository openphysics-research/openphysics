"""Readiness rows, setup actions, and the harness-coexistence sweep for OpenCode.

Three surfaces share this module because they answer one question between them:
what does this workspace still need before OpenCode runs it the way the
composition intends. Readiness reports the binary and its version, the config
layer that actually serves the workspace, the plugin registration, the rendered
agent/skill surfaces, the root guidance block, the session database transcript
observation
will read, and the coexistence sweep. The setup actions are the human-triggered
repairs those rows point at.

Every shell-out to ``opencode`` goes through the guarded runner in
:mod:`.probe` — a missing binary, a non-zero exit, and a timeout all degrade to
an ``unknown`` row — which the adapter shares, so the path it observes and the
path this reports on are answered by one mechanism. Two subcommands are used,
both free of model calls: ``--version``, and the database path probe — ``db
path`` on OpenCode 1, ``debug paths db`` on OpenCode 2.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from openphysics._vocab_literals import ReadinessStatus
from openphysics.common import ReadyCheck, SetupAction, stable_hash
from openphysics.oscompat import expand_user

from .. import _harness_files, _retire
from .._harness_files import DIRECTORY as _DIRECTORY
from .._harness_files import FILE as _FILE
from .._harness_files import UNREADABLE as _UNREADABLE

# The workspace probes moved with the retire pass; the rows here and the
# adapter's skill sweep (``readiness._is_dir``) read them through this module.
from .._retire import (
    _SKILL_PREFIX,
    _dir_entries,
    _is_dir,
    _is_file,
    _join,
    _managed_block_files,
)
from ..base import SetupActionResult
from ..opencode_paths import (
    DATABASE_FROM_BINARY,
    DATABASE_FROM_RULE,
    DATABASE_FROM_RULE_NO_BINARY,
    DATABASE_FROM_RULE_SILENT,
    DATABASE_FROM_RULE_UNUSABLE,
    OpenCodePaths,
    project_agents_dir,
    project_opencode_config_jsonc_path,
    project_opencode_config_path,
    project_skills_dir,
    resolve_opencode_paths,
)
from ..root_guidance import (
    ROOT_GUIDANCE_DIFFERS_NOT_WRITABLE,
    ROOT_GUIDANCE_INSTALL_BY_HAND,
    ROOT_GUIDANCE_NOT_WRITABLE,
    guidance_write_refusal,
    managed_block_bodies,
)
from . import config as opencode_config
from . import hooks_settings
from .render import ROOT_GUIDANCE_FILE_NAME, root_guidance_target
from .probe import (
    DATABASE_PATH_ARGS,
    EVIDENCE_DATABASE,
    PROBE_TIMEOUT_SECONDS,
    _find_executable,
    database_answer,
    executable_override,
    installed_entry,
    parse_opencode_version,
    record_version,
    run_opencode,
    usable_database_answer,
)


#: The version recorded on the reference install. Readiness warns below
#: it; nothing pins above it, and the assumption-drift watch covers the rest.
MINIMUM_OPENCODE_VERSION: tuple[int, int, int] = (1, 18, 26)

#: Bare setup-action keys. The surfaces see them provider-qualified
#: (``opencode.configure``); the adapter is handed the bare key back. The
#: retire pass is not an action of its own: ``configure`` runs it first, and
#: configure is what project initialization and a provider switch run.
CONFIGURE_ACTION_ID = "configure"
DISMISS_ACTION_ID = "dismiss_coexistence_findings"

#: The log event a config write the filesystem refused is recorded under (the
#: writer's own refusals carry theirs, ``OpenCodeConfigError.event``).
CONFIG_UNWRITABLE_EVENT = "config_unwritable"

#: Per-provider record of sweep findings the user dismissed as intended.
DISMISSALS_FILE_NAME = "coexistence_dismissals.json"

def _is_openphysics_stem(name: str) -> bool:
    """Whether a skill directory name is one of ours.

    The bare ``openphysics`` stem is ours too, and is matched exactly rather
    than by prefix, which would reach a user skill whose name merely starts with
    the product's.
    """
    return name == "openphysics" or name.startswith(_SKILL_PREFIX)

#: Exactly the values OpenCode's own flag reader takes as true. Its flags are
#: ``Config.boolean``, which decodes through Effect's ``Boolean`` schema — a
#: literal match against ``["true", "yes", "on", "1", "y"]``, case-sensitive and
#: untrimmed (``effect/src/Config.ts:939,962-968`` at ``effect@4.0.0-beta.83``,
#: the version OpenCode's ``package.json:66`` pins). ``TRUE`` and ``" 1 "`` are
#: not among them: OpenCode fails to parse either, falls back to the flag's
#: ``false`` default, and goes on reading the tree the flag would have silenced.
_TRUTHY = frozenset({"true", "yes", "on", "1", "y"})

#: The environment variables that stop OpenCode reading another harness's
#: content, and what each silences. ``OPENCODE_DISABLE_CLAUDE_CODE`` is the
#: broad form of both (``effect/runtime-flags.ts:21-30`` at the pin).
_CLAUDE_SKILL_FLAGS = (
    "OPENCODE_DISABLE_EXTERNAL_SKILLS",
    "OPENCODE_DISABLE_CLAUDE_CODE_SKILLS",
    "OPENCODE_DISABLE_CLAUDE_CODE",
)
_CLAUDE_PROMPT_FLAGS = (
    "OPENCODE_DISABLE_CLAUDE_CODE_PROMPT",
    "OPENCODE_DISABLE_CLAUDE_CODE",
)

#: Every row's copy that names one of those flags also has to say whose
#: environment is read, because the daemon's is not always the user's shell.
_DAEMON_ENV_NOTE = "as seen by the OpenPhysics daemon"

#: How an in-memory database ($OPENCODE_DB=:memory:) is named in readiness copy.
_MEMORY_DATABASE_LABEL = "an in-memory database (nothing to observe)"

#: The subcommand the OpenCode 1 rows name when they say which probe answered.
#: The strings below that name the probe are templates over ``{command}``.
DATABASE_COMMAND = "opencode db path"

_RESTART_REMEDY = (
    "Restart the daemon: the adapter reads `{command}` when it resolves its "
    "paths, and the answer it is holding is older than this one."
)

#: Where the path in use came from, as a clause naming the path's provenance.
_BINARY_PROVENANCE = "the path `{command}` reported when the adapter resolved its paths"
_RULE_PROVENANCE = "named by OpenCode's own $OPENCODE_DB/channel rule"

#: For a disagreement: why the path in use is what it is, and what repairs it.
#: Keyed on ``OpenCodePaths.database_source``, so the clause states what the
#: resolution recorded rather than inferring a cause from "it was not the
#: binary" — nothing asking the binary and the binary failing to answer are
#: different things to be told, and they have different repairs.
_MISMATCH_REPAIR: dict[str, tuple[str, str]] = {
    DATABASE_FROM_BINARY: (
        "which is what `{command}` answered when the adapter resolved its paths",
        _RESTART_REMEDY,
    ),
    DATABASE_FROM_RULE: (
        "which OpenCode's own $OPENCODE_DB/channel rule named, nothing having asked "
        "the binary",
        "Point OPENCODE_DB at the database OpenCode reports, so both sides name one "
        "file.",
    ),
    DATABASE_FROM_RULE_NO_BINARY: (
        "which OpenCode's own $OPENCODE_DB/channel rule named because no opencode "
        "binary was found when the adapter resolved its paths",
        _RESTART_REMEDY,
    ),
    DATABASE_FROM_RULE_SILENT: (
        "which OpenCode's own $OPENCODE_DB/channel rule named because `{command}` "
        "did not answer when the adapter resolved its paths",
        _RESTART_REMEDY,
    ),
    DATABASE_FROM_RULE_UNUSABLE: (
        "which OpenCode's own $OPENCODE_DB/channel rule named because `{command}` "
        "answered something that is not a database path when the adapter "
        "resolved its paths",
        _RESTART_REMEDY,
    ),
}

#: The database row's three answers that agree or disagree with the probe, as
#: templates: ``{reported}`` is what the probe named, ``{source}`` the
#: provenance clause of the path in use, ``{resolved}`` that path, and
#: ``{clause}`` the disagreement's cause.
_DATABASE_READY_FILE = (
    "OpenCode writes its sessions to {reported}, which is the database "
    "transcript observation reads — {source}."
)
_DATABASE_READY_MEMORY = (
    "OpenCode is running against an in-memory database, which it and "
    "transcript observation agree on: no session reaches disk, so "
    "observation reports an empty pass naming the reason rather than an "
    "error."
)
_DATABASE_MISMATCH = (
    "OpenCode writes its sessions to {reported}, and transcript observation "
    "reads {resolved}, {clause}. Sessions run in this workspace are "
    "reported as absent rather than as a misconfiguration, so change "
    "attribution finds nothing to match."
)

#: The forms this implementation writes, named by the rows.
HARNESS_MAJOR = 1

#: The binary row's three answers, as templates over ``{version}``,
#: ``{executable}``, ``{floor}``, ``{major}`` and ``{effective_major}``; one
#: string per row on both majors, the major filled in.
_BINARY_READY = (
    "OpenCode {version} at {executable}; OpenPhysics writes the configuration, "
    "plugin and skill forms for OpenCode {major}."
)
_BINARY_UNKNOWN = (
    "{executable} did not report a version, so it cannot be verified whether "
    "it meets the {floor} requirement; the OpenCode {effective_major} forms "
    "are written."
)
_BINARY_MISSING = (
    "The opencode binary is not on PATH, so its version, the session "
    "database it opens, and the plugin it loads cannot be confirmed. "
    "Composed artifacts are still written, in the OpenCode {effective_major} "
    "forms."
)
_BINARY_MISSING_REMEDY = (
    "Install OpenCode, or set OPENPHYSICS_OPENCODE_PATH to the binary you run."
)
#: The binary row while ``OPENPHYSICS_OPENCODE_PATH`` is set and names no
#: executable (owner-approved text); ``{value}`` is the variable's value. The
#: remedy is also the session database row's and the mismatch row's in that
#: state.
_BINARY_OVERRIDE_MISSING = (
    "OPENPHYSICS_OPENCODE_PATH is set to {value}, which is not an OpenCode "
    "binary OpenPhysics can run, so its version, the session database it "
    "opens, and the plugin it loads cannot be confirmed. Composed artifacts "
    "are still written, in the OpenCode {effective_major} forms."
)
_BINARY_OVERRIDE_REMEDY = (
    "Point OPENPHYSICS_OPENCODE_PATH at the binary you run, or unset it to use "
    "the one on PATH."
)

#: The version row's mismatch state: the project's config carries the other
#: major's OpenPhysics entries. ``{prefix}`` says what the installed major
#: rests on (one of the ``_MISMATCH_PREFIX_*`` below); this is the OpenCode 1
#: implementation's message, for a file in the OpenCode 2 form.
_MISMATCH = (
    "{prefix} this project is configured in the OpenCode 2 form: OpenCode 1 "
    "loads no OpenPhysics plugin, so subagent work is not attributed, and it "
    "reads the tool connection without the OpenPhysics timeout, so a tool call "
    "that runs longer than 60 seconds is cut off."
)
#: A parsed banner backs the major and a binary was found.
_MISMATCH_PREFIX_BANNER = "OpenCode {version} is installed, but"
#: No binary was found now, and the version memo remembers a banner.
_MISMATCH_PREFIX_NO_BINARY_BANNER = (
    "No opencode binary was found now; the one last seen was OpenCode "
    "{version}, and"
)
#: A binary was found and gave no version; the session database decided, or
#: nothing did.
_MISMATCH_PREFIX_DATABASE = (
    "{executable} did not report a version; its session database is "
    "OpenCode {major}'s, and"
)
_MISMATCH_PREFIX_DEFAULT = (
    "{executable} did not report a version and its session database says "
    "nothing; OpenPhysics assumes OpenCode 2, and"
)
#: No binary was found; the session database decided, or nothing did.
_MISMATCH_PREFIX_NO_BINARY_DATABASE = (
    "No opencode binary was found; the session database is OpenCode "
    "{major}'s, and"
)
_MISMATCH_PREFIX_NO_BINARY_DEFAULT = (
    "No opencode binary was found and the session database says nothing; "
    "OpenPhysics assumes OpenCode 2, and"
)
_MISMATCH_REMEDY = (
    "Run 'Configure OpenCode for this project' (an OpenCode upgrade recomposes "
    "by itself), then start a new OpenCode session."
)
#: The remedy for a file in which OpenPhysics could not update its own
#: entries, on the version row and the configuration row (owner-approved
#: text); ``{edits}`` is the hand-edit list (``config.hand_edits``).
_CANNOT_REWRITE_REMEDY = (
    "OpenPhysics could not update its own entries in this file. {edits} Then "
    "start a new OpenCode session."
)
#: The configuration row's message for a file that carries both owned
#: keys, whose OpenPhysics entries are not the ones this install writes, and
#: that OpenPhysics cannot rewrite (owner-approved text); ``{config_path}`` is
#: the file.
_CANNOT_REWRITE_MESSAGE = (
    "{config_path} carries the two keys OpenPhysics owns, but its OpenPhysics "
    "entries are out of date. Nothing refreshes those keys — the MCP command "
    "and the attribution plugin — so an upgrade that moves the install leaves "
    "them pointing at where it used to be."
)
#: The configuration row's remedy for a file that does not read, and for one
#: whose owned key has a shape the writer refuses; ``{config_path}`` is the
#: file.
_REPAIR_REMEDY = (
    "Repair {config_path} (or move it aside), then run 'Configure OpenCode "
    "for this project'."
)
#: The configuration row's message for an owned key of a shape the writer
#: refuses (owner-approved text): ``{key}`` the key as a dotted path,
#: ``{found}`` and ``{expected}`` in JSON's words.
_OWNED_KEY_SHAPE_MESSAGE = (
    "{config_path} holds {key} as {found}, not {expected}, so OpenPhysics "
    "cannot update its own entries there."
)



# --- readiness --------------------------------------------------------------


def readiness_checks(
    project_root: Path,
    *,
    provider_name: str,
    paths: OpenCodePaths | None = None,
    env: Mapping[str, str] | None = None,
    binary_check: Any = None,
    config_check: Any = None,
    jsonc_sibling_check: Any = None,
    mcp_timeout_check: Any = None,
    plugin_check: Any = None,
    root_guidance_check: Any = None,
    database_check: Any = None,
    coexistence_rows: Any = None,
    harness_major: int = HARNESS_MAJOR,
    mismatch: str = _MISMATCH,
    merge: Any = None,
    hand_edits: Any = None,
    mcp_entry: dict[str, Any] | None = None,
    plugin_target: Any = None,
) -> list[ReadyCheck]:
    """Provider readiness rows for this workspace.

    ``paths`` is the resolution the caller is working against — the adapter
    passes its own, so the database row reports on the file transcript
    observation actually reads rather than on a second resolution. Without it
    the roots are resolved here from ``env`` (itself a test injection point,
    defaulting to the live environment) and the database from OpenCode's own
    rule, with no probe.

    The row builders default to this module's, which are OpenCode 1's; the
    OpenCode 2 module passes its own for the rows whose subject differs between
    the majors, each with the signature of the builder it replaces.

    ``harness_major`` is the major the calling implementation writes,
    ``mismatch`` its version-row message for a file in the other major's form
    (a template over ``{prefix}``), ``merge`` its writer's merge (with
    :func:`config.apply_openphysics_keys`'s signature; by default that one) and
    ``hand_edits`` its hand-edit list (:func:`config.hand_edits`'s signature).
    ``mcp_entry`` and ``plugin_target`` are the entries the writer would write
    — the adapter passes them; without them they are built here as the
    configure action builds them. The dry run of the writer over them
    (:func:`config.rewrite_refusal`), read once, decides whether the file is
    one the writer can rewrite, and why not.

    The file's form is read once (:func:`_config_form`). While it carries the
    other major's complete form — both of that major's OpenPhysics entries and
    none of this one's — the version row is in the mismatch state, and when
    the writer can also rewrite the file, the configuration and plugin rows
    are left out: the next compose rewrites it, and the version row is the one
    signal until it does. A file the writer cannot rewrite keeps both rows,
    since Configure cannot clear it. One whose owned key has a shape the merge
    refuses gives the configuration row a state of its own, whose remedy is
    the repair, and so does a path that stands in the way of the file or of
    the directories beside it, also when it kept the file from being read;
    one in which OpenPhysics could not update its own entries — a
    change the editor refuses, a text that does not encode, a file or
    directory the write may not land on — and whose entries are not already
    the intended ones lists the edits to make by hand. The mismatch row
    carries the configuration row's remedy for such a file. A partial other
    form (one of its entries) is no mismatch: the ordinary rows name what is
    missing.
    """
    from openphysics.authoring_mode import detect_authoring_mode

    binary_check = binary_check or _binary_check
    config_check = config_check or _config_check
    jsonc_sibling_check = jsonc_sibling_check or _jsonc_sibling_check
    mcp_timeout_check = mcp_timeout_check or _mcp_timeout_check
    plugin_check = plugin_check or _plugin_check
    root_guidance_check = root_guidance_check or _root_guidance_check
    database_check = database_check or _database_check
    coexistence_rows = coexistence_rows or _coexistence_rows

    root = Path(project_root)
    resolved = paths or resolve_opencode_paths(env=env)
    merge = merge or opencode_config.apply_openphysics_keys
    hand_edits = hand_edits or opencode_config.hand_edits
    # The guarded lookup: an override that names no file, or whose lookup
    # raises, is no binary here, as it is to the version memo.
    executable = _find_executable(env)

    if detect_authoring_mode(root):
        # The source checkout is not a research project: the native artifacts are
        # previews under `.tmp/native`, setup is refused, and the checkout's own
        # `.claude`, `AGENTS.md` and `CLAUDE.md` belong to whoever works on
        # OpenPhysics — sweeping them would report the author's tools as drift.
        return [
            ReadyCheck(
                id="authoring_preview",
                label="Authoring preview",
                status="ready",
                message=(
                    "OpenCode artifacts are preview-only under .tmp/native; the "
                    "OpenPhysics source checkout is not registered as a research "
                    "project. Existing user-authored .opencode files are untouched."
                ),
            ),
            binary_check(executable, env=env),
        ]

    if mcp_entry is None:
        from .adapter import OpenCodeAdapter

        mcp_entry = opencode_config.openphysics_mcp_entry(
            command=OpenCodeAdapter._mcp_server_command(root.resolve())
        )
    if plugin_target is None:
        plugin_target = hooks_settings.plugin_spec()

    def intended(data: dict[str, Any]) -> dict[str, Any]:
        return merge(data, mcp_entry=mcp_entry, plugin_target=plugin_target)

    config_path = project_opencode_config_path(root)
    # Whether the read failed for the file system around the file, not for
    # its content.
    unreached = False
    try:
        config = opencode_config.read_opencode_config(config_path)
        config_error: str | None = None
    except opencode_config.OpenCodeConfigError as exc:
        config = {}
        config_error = str(exc)
    except OSError as exc:
        # A locked `.opencode` makes even the existence check raise.
        config = {}
        config_error = f"{config_path} could not be read ({exc.strerror or exc})."
        unreached = True

    # Directories this pass could not list. A row names them at the end, and
    # the rows whose own tree is among them report `unknown` rather than
    # reporting it as empty.
    unreadable: set[Path] = set()

    form = _config_form(
        config,
        path=config_path,
        transform=intended,
        directories=(project_agents_dir(root), project_skills_dir(root)),
    )
    # An owned key of a shape the writer refuses is a state of its own, and so
    # is a path that stands in the way, also when it kept the file from being
    # read; any other refusal of a file whose entries are not already the
    # intended ones lists the hand edits.
    shape: opencode_config.OpenCodeOwnedKeyShapeError | None = None
    standing: opencode_config.OpenCodePathRefusedError | None = None
    hand_edit = False
    edits: str | None = None
    if config_error is None and form.refusal is not None:
        if isinstance(form.refusal, opencode_config.OpenCodeOwnedKeyShapeError):
            shape = form.refusal
        elif isinstance(form.refusal, opencode_config.OpenCodePathRefusedError):
            standing = form.refusal
        elif not _is_current(config, intended):
            hand_edit = True
            edits = hand_edits(config, mcp_entry=mcp_entry, plugin_target=plugin_target)
    elif unreached and isinstance(form.refusal, opencode_config.OpenCodePathRefusedError):
        standing = form.refusal
    # The configuration row's remedy for a file the dry run refuses, which the
    # mismatch row carries too.
    refused_remedy: str | None = None
    if shape is not None:
        refused_remedy = _REPAIR_REMEDY.format(config_path=config_path)
    elif standing is not None:
        refused_remedy = _REPAIR_REMEDY.format(config_path=standing.path)
    elif hand_edit:
        refused_remedy = _CANNOT_REWRITE_REMEDY.format(edits=edits)
    other_form = form.complete and form.form != harness_major
    version_row = binary_check(executable, env=env)
    if other_form:
        # Called after the binary row so the banner it read is in the memo the
        # prefix is chosen from.
        version_row = _mismatch_check(
            executable,
            message=mismatch,
            provider_name=provider_name,
            refused_remedy=refused_remedy,
            env=env,
        )
    omit = other_form and form.writable
    rows = [version_row]
    if not omit:
        rows.append(
            config_check(
                root,
                config,
                config_error,
                hand_edit=hand_edit,
                edits=edits,
                shape=shape,
                standing=standing,
                provider_name=provider_name,
                mixed=form.form == "mixed",
            )
        )
    if config_error is None:
        # Every row below reads the same file. When it does not parse, none of
        # them knows anything: the config row above says so once, and three rows
        # guessing "not registered" would each be an unearned claim.
        rows.extend(
            [
                *jsonc_sibling_check(root, config),
                *mcp_timeout_check(config, provider_name=provider_name),
            ]
        )
        if not omit:
            rows.append(plugin_check(root, config, provider_name=provider_name, env=env))
    rows.extend(
        [
            root_guidance_check(root, env=env, unreadable=unreadable),
            _agents_check(root, unreadable=unreadable),
            _skills_check(root, unreadable=unreadable),
            database_check(resolved, executable, env=env),
            *coexistence_rows(
                root,
                resolved,
                provider_name=provider_name,
                env=env,
                unreadable=unreadable,
            ),
        ]
    )
    rows.extend(_unreadable_check(unreadable))
    return rows


@dataclass(frozen=True)
class _ConfigForm:
    """The OpenPhysics form of a parsed config, read once per pass.

    ``form`` is :func:`config.rendered_major`'s answer; ``complete`` says that
    form is OpenCode 1's or OpenCode 2's with both of that major's entries —
    the MCP entry naming the server module and a plugin entry with the
    plugin's tail; ``refusal`` is what refuses the calling implementation's
    writer putting its entries into the file (:func:`config.rewrite_refusal`),
    or ``None``.
    """

    form: Any
    complete: bool
    refusal: Any

    @property
    def writable(self) -> bool:
        """Whether the writer can put its entries into the file."""
        return self.refusal is None


def _config_form(
    config: Mapping[str, Any],
    *,
    path: Path,
    transform: Any,
    directories: Sequence[Path] = (),
) -> _ConfigForm:
    """The form state the mismatch row, the omission and the mixed row read.

    ``transform`` is the calling implementation's merge over the intended
    entries; the writer's dry run over it (:func:`config.rewrite_refusal`)
    says whether the file at ``path`` is one it can rewrite, and what refuses
    it otherwise: it reads, the merge takes it, a JSONC file's edit is
    confined to the owned entries and reads back, the text encodes, and the
    file is one the daemon's account may write, or create.
    """
    form = opencode_config.rendered_major(config)
    if form == 1:
        complete = opencode_config._names_openphysics_server(
            opencode_config._v1_mcp_entry(config)
        ) and bool(opencode_config._v1_plugin_entries(config))
    elif form == 2:
        complete = opencode_config._names_openphysics_server(
            opencode_config._v2_mcp_entry(config)
        ) and bool(opencode_config._v2_plugin_entries(config))
    else:
        complete = False
    refusal = opencode_config.rewrite_refusal(
        path, transform=transform, directories=directories
    )
    return _ConfigForm(form=form, complete=complete, refusal=refusal)


def _is_current(config: Mapping[str, Any], transform: Any) -> bool:
    """Whether ``config`` already holds the intended entries: the writer would
    change nothing in it. A shape the merge refuses is not current."""
    try:
        return opencode_config._same(transform(dict(config)), dict(config))
    except (opencode_config.OpenCodeConfigError, RecursionError):
        return False


def _unreadable_check(unreadable: Iterable[Path]) -> list[ReadyCheck]:
    """One row for every directory this pass could not list.

    A locked directory is reported, never raised: readiness is a set of
    independent surfaces, and one unlistable tree must not cost the other
    rows. Reported only when there is one.
    """
    paths = sorted(str(path) for path in unreadable)
    if not paths:
        return []
    return [
        ReadyCheck(
            id="opencode_unreadable_paths",
            label="Unreadable paths",
            status="warning",
            message=(
                f"{_join(paths)} could not be read, so the rows that read "
                "them — the rendered agents and skills, the generated root "
                "guidance, and the coexistence sweep — report only what was "
                "reachable."
            ),
            remedy=(
                "Restore read and execute permission on those directories for the "
                "account the OpenPhysics daemon runs as."
            ),
        )
    ]


def _no_binary_remedy(env: Mapping[str, str] | None) -> str:
    """The remedy the rows give when no executable was found: the override's
    while ``OPENPHYSICS_OPENCODE_PATH`` is set, which then names none."""
    if executable_override(env) is not None:
        return _BINARY_OVERRIDE_REMEDY
    return _BINARY_MISSING_REMEDY


def _binary_check(
    executable: str | None,
    *,
    env: Mapping[str, str] | None = None,
    floor: tuple[int, int, int] | None = MINIMUM_OPENCODE_VERSION,
    major: int = HARNESS_MAJOR,
    ready: str = _BINARY_READY,
    unknown: str = _BINARY_UNKNOWN,
    missing: str = _BINARY_MISSING,
) -> ReadyCheck:
    """The OpenCode binary and its version against the floor.

    ``floor`` is the version below which the row warns; ``None`` checks no
    floor. ``ready``, ``unknown`` and ``missing`` are the row's three messages,
    formatted with ``version``, ``executable``, ``floor``, and ``major`` and
    ``effective_major`` (both ``major``: the forms the caller's implementation
    writes). With no executable found while ``OPENPHYSICS_OPENCODE_PATH`` is
    set in ``env`` (the live environment by default), the row names the
    variable and its value in place of ``missing``. The banner read here is
    handed to the version memo (:func:`probe.record_version`), so a
    version-manager shim that keeps its mtime across a version switch is
    corrected by the next readiness pass.
    """
    floor_text = _format_version(floor if floor is not None else MINIMUM_OPENCODE_VERSION)
    fields = {"floor": floor_text, "major": major, "effective_major": major}
    if not executable:
        override = executable_override(env)
        if override is not None:
            return ReadyCheck(
                id="opencode_binary",
                label="OpenCode CLI",
                status="warning",
                message=_BINARY_OVERRIDE_MISSING.format(value=override, **fields),
                remedy=_BINARY_OVERRIDE_REMEDY,
            )
        return ReadyCheck(
            id="opencode_binary",
            label="OpenCode CLI",
            status="warning",
            message=missing.format(executable="", version="", **fields),
            remedy=_BINARY_MISSING_REMEDY,
        )
    banner = _probe_version(executable)
    version = parse_opencode_version(banner) if banner else None
    if version is not None:
        record_version(executable, banner)
    if version is None:
        return ReadyCheck(
            id="opencode_binary",
            label="OpenCode CLI",
            status="unknown",
            message=unknown.format(executable=executable, version="", **fields),
            remedy="Run `opencode --version` yourself to see what it answers.",
        )
    if floor is not None and version < floor:
        return ReadyCheck(
            id="opencode_binary",
            label="OpenCode CLI",
            status="warning",
            message=(
                f"OpenCode {_format_version(version)} is below the "
                f"{_format_version(floor)} the adapter was built "
                "against; the agent definitions, skill layout, and plugin API it "
                "writes may not be the ones this build reads."
            ),
            remedy=f"Upgrade OpenCode to {_format_version(floor)} or newer.",
        )
    return ReadyCheck(
        id="opencode_binary",
        label="OpenCode CLI",
        status="ready",
        message=ready.format(
            executable=executable, version=_format_version(version), **fields
        ),
    )


def _mismatch_check(
    executable: str | None,
    *,
    message: str,
    provider_name: str,
    refused_remedy: str | None = None,
    env: Mapping[str, str] | None = None,
) -> ReadyCheck:
    """The version row when the project's config is in the other major's form.

    The prefix says what the installed major rests on, read from the version
    memo (:func:`probe.installed_entry`) and from whether a binary was found:
    a parsed banner names the version (a remembered one when no binary is
    found now); otherwise the session database's verdict, or nothing.
    ``refused_remedy`` is the configuration row's remedy for a file the
    writer's dry run refuses, which the row carries in place of running
    Configure.

    With no binary found the remedy is the binary row's — the override's
    while ``OPENPHYSICS_OPENCODE_PATH`` is set — and the row carries no
    action: the remedy names none, and the major the configure action would
    write rests on the memo rather than on a binary.
    """
    entry = installed_entry(env=env)
    if entry.verified and entry.version is not None:
        prefix = (
            _MISMATCH_PREFIX_BANNER if executable else _MISMATCH_PREFIX_NO_BINARY_BANNER
        ).format(version=entry.version_text)
    elif entry.evidence == EVIDENCE_DATABASE:
        prefix = (
            _MISMATCH_PREFIX_DATABASE if executable else _MISMATCH_PREFIX_NO_BINARY_DATABASE
        ).format(executable=executable or "", major=entry.major)
    else:
        prefix = (
            _MISMATCH_PREFIX_DEFAULT if executable else _MISMATCH_PREFIX_NO_BINARY_DEFAULT
        ).format(executable=executable or "")
    if not executable:
        return ReadyCheck(
            id="opencode_binary",
            label="OpenCode CLI",
            status="warning",
            message=message.format(prefix=prefix),
            remedy=_no_binary_remedy(env),
        )
    return ReadyCheck(
        id="opencode_binary",
        label="OpenCode CLI",
        status="warning",
        message=message.format(prefix=prefix),
        remedy=refused_remedy or _MISMATCH_REMEDY,
        setup_action_id=f"{provider_name}.{CONFIGURE_ACTION_ID}",
    )


def _config_check(
    project_root: Path,
    config: Mapping[str, Any],
    config_error: str | None,
    *,
    hand_edit: bool = False,
    edits: str | None = None,
    shape: opencode_config.OpenCodeOwnedKeyShapeError | None = None,
    standing: opencode_config.OpenCodePathRefusedError | None = None,
    provider_name: str,
    missing_owned_keys: Any = None,
    mixed: bool | None = None,
) -> ReadyCheck:
    """The config layer that serves this workspace: the file the adapter owns
    keys in, whether those keys are in it, and whether it is a file the writer
    can put them back into.

    ``hand_edit`` says the file is one in which OpenPhysics could not update
    its own entries and whose entries are not the intended ones — the state
    in which the reader still works and the writer leaves the file as it
    stands — and ``edits`` the hand edits the remedy lists in its place.
    ``shape`` is the writer's refusal of an owned key of a shape it cannot
    merge into, a blocking state of its own whose remedy is the repair.
    ``standing`` is the dry run's refusal of a path that stands in the way of
    the file or of the directories Configure creates beside it, a blocking
    state of its own whose remedy is that path's repair, with no hand edits;
    it is the row's state also where that path kept the file from being read
    (``config_error``).

    ``missing_owned_keys`` names the owned keys ``config`` lacks, with
    :func:`_missing_owned_keys`'s signature; it defaults to that one, over the
    OpenCode 1 keys. ``mixed`` says the file carries both majors' OpenPhysics
    entries, as the assembly's form state read it; ``None`` reads it here."""
    missing_of = missing_owned_keys or _missing_owned_keys
    config_path = project_opencode_config_path(project_root)
    action = f"{provider_name}.{CONFIGURE_ACTION_ID}"
    if standing is not None:
        return ReadyCheck(
            id="opencode_config",
            label="OpenCode configuration",
            status="blocking",
            message=opencode_config.PATH_REFUSED_MESSAGE.format(
                path=standing.path, problem=standing.problem
            ),
            remedy=_REPAIR_REMEDY.format(config_path=standing.path),
            setup_action_id=action,
        )
    if config_error is not None:
        return ReadyCheck(
            id="opencode_config",
            label="OpenCode configuration",
            status="blocking",
            message=(
                f"{config_error} Nothing refreshes the two keys OpenPhysics owns "
                "there — the MCP command and the attribution plugin — so an upgrade "
                "that moves the install leaves them pointing at where it used to "
                "be. OpenCode parses this file "
                "with a JSONC reader, which accepts comments and trailing commas, "
                "so it may be loading the file that OpenPhysics cannot maintain."
            ),
            remedy=_REPAIR_REMEDY.format(config_path=config_path),
            setup_action_id=action,
        )
    if shape is not None:
        return ReadyCheck(
            id="opencode_config",
            label="OpenCode configuration",
            status="blocking",
            message=_OWNED_KEY_SHAPE_MESSAGE.format(
                config_path=config_path,
                key=shape.key,
                found=shape.found,
                expected=shape.expected,
            ),
            remedy=_REPAIR_REMEDY.format(config_path=config_path),
            setup_action_id=action,
        )
    missing = missing_of(config)
    if mixed is None:
        mixed = opencode_config.rendered_major(config) == "mixed"
    if mixed:
        # Both majors' OpenPhysics entries: the configure action keeps the
        # installed major's form and strips the other. Blocking only while this
        # major's own keys are incomplete, as the missing-keys answer below is.
        if hand_edit:
            remedy = _CANNOT_REWRITE_REMEDY.format(edits=edits)
        else:
            remedy = (
                "Run 'Configure OpenCode for this project', which keeps the "
                "installed OpenCode's form and removes the other."
            )
        return ReadyCheck(
            id="opencode_config",
            label="OpenCode configuration",
            status="blocking" if missing else "warning",
            message=(
                f"{config_path} carries the OpenPhysics entries in both the "
                "OpenCode 1 and the OpenCode 2 form; OpenCode 2 prefers its own "
                "form and warns about the other, and OpenCode 1 reads the "
                "OpenCode 2 keys through its compatibility layer, warning about "
                "the ones it cannot represent."
            ),
            remedy=remedy,
            setup_action_id=action,
        )
    if missing:
        return ReadyCheck(
            id="opencode_config",
            label="OpenCode configuration",
            status="blocking",
            message=(
                f"{config_path} does not carry {_join(missing)}. Without it OpenCode "
                "does not reach the OpenPhysics MCP server or the attribution "
                "plugin."
            ),
            remedy=(
                _CANNOT_REWRITE_REMEDY.format(edits=edits)
                if hand_edit
                else (
                    "Run 'Configure OpenCode for this project', or recompose — both "
                    "write the owned keys."
                )
            ),
            setup_action_id=action,
        )
    if any(opencode_config.legacy_mcp_command(entry) for entry in (
        opencode_config._v1_mcp_entry(config), opencode_config._v2_mcp_entry(config),
    )):
        return ReadyCheck(
            id="opencode_config",
            label="OpenCode configuration",
            status="warning",
            message=f"{config_path} launches the OpenPhysics MCP server without Python's -P flag.",
            remedy=(
                _CANNOT_REWRITE_REMEDY.format(edits=edits)
                if hand_edit
                else "Run 'Configure OpenCode for this project' to update the launch command."
            ),
            setup_action_id=action,
        )
    if hand_edit:
        return ReadyCheck(
            id="opencode_config",
            label="OpenCode configuration",
            status="warning",
            message=_CANNOT_REWRITE_MESSAGE.format(config_path=config_path),
            remedy=_CANNOT_REWRITE_REMEDY.format(edits=edits),
            setup_action_id=action,
        )
    return ReadyCheck(
        id="opencode_config",
        label="OpenCode configuration",
        status="ready",
        message=(
            f"{config_path} carries the OpenPhysics MCP server and the plugin "
            "entry; every other key in it is the user's."
        ),
    )


def _jsonc_sibling_check(
    project_root: Path,
    config: Mapping[str, Any],
    *,
    owned_keys: Sequence[str] = opencode_config.OWNED_TOP_LEVEL_KEYS,
    plugins_removal_of: Any = None,
) -> list[ReadyCheck]:
    """A sibling ``opencode.jsonc`` merges after the ``.json`` and can override
    the scalars written there. Reported only when one exists.

    ``owned_keys`` are the top-level keys a mention of which is a
    redefinition. ``plugins_removal_of`` adds OpenCode 2's ``plugins`` rule,
    which is the whole check for that key: the array concatenates across
    layers, so a sibling that lists plugins redefines nothing, while a
    ``-<id>`` removal that selects the OpenPhysics plugin disables it after
    ``opencode.json`` is read unless a later entry enables it again.
    ``plugins_removal_of(document)`` names the removal among the parsed
    sibling's entries that leaves the plugin disabled, or ``None``.

    The sibling is read and parsed once (:func:`config.read_jsonc_sibling`),
    and the read never raises: a file that cannot be read or decoded, or
    whose parse raises for an integer too long or a nesting too deep, is the
    row that says it could not be read."""
    jsonc_path = project_opencode_config_jsonc_path(project_root)
    sibling = opencode_config.read_jsonc_sibling(jsonc_path)
    if not sibling.present:
        return []
    if sibling.problem is not None:
        return [
            ReadyCheck(
                id="opencode_config_jsonc",
                label="OpenCode configuration (jsonc)",
                status="unknown",
                message=(
                    f"{jsonc_path} exists but could not be read ({sibling.problem}), "
                    "so whether it redefines a key the adapter wrote is unverified. "
                    "It merges after opencode.json, so its scalars win."
                ),
            )
        ]
    redefined = sorted(key for key in owned_keys if _defines_key(sibling, key))
    removals = (
        _plugin_removals(sibling.data, jsonc_path, plugins_removal_of)
        if plugins_removal_of is not None
        else []
    )
    if not redefined:
        return [
            ReadyCheck(
                id="opencode_config_jsonc",
                label="OpenCode configuration (jsonc)",
                status="ready",
                message=(
                    f"{jsonc_path} merges after opencode.json and redefines none of "
                    "the keys the adapter owns."
                ),
            ),
            *removals,
        ]
    if isinstance(sibling.data, dict) and any(
        opencode_config.legacy_mcp_command(entry)
        for entry in (
            opencode_config._v1_mcp_entry(sibling.data),
            opencode_config._v2_mcp_entry(sibling.data),
        )
    ):
        return [
            ReadyCheck(
                id="opencode_config_jsonc",
                label="OpenCode configuration (jsonc)",
                status="warning",
                message=f"{jsonc_path} overrides the OpenPhysics MCP launch with a command missing Python's -P flag.",
                remedy="Update the command in the JSONC file to pass -P before -m.",
            ),
            *removals,
        ]
    return [
        ReadyCheck(
            id="opencode_config_jsonc",
            label="OpenCode configuration (jsonc)",
            status="warning",
            message=(
                f"{jsonc_path} merges after opencode.json and names "
                f"{_join(redefined)}, so its values win for the scalars the adapter "
                "wrote. The adapter never writes .jsonc, so a recompose cannot "
                "correct it."
            ),
            remedy=(
                f"Move the OpenPhysics-owned keys out of {jsonc_path.name}, or keep "
                "them and treat the .jsonc as the source of truth for them."
            ),
        ),
        *removals,
    ]


def _plugin_removals(
    document: Any, jsonc_path: Path, removal_of: Any
) -> list[ReadyCheck]:
    """The OpenCode 2 ``plugins`` rule over a parsed sibling: one row when its
    ``plugins`` entries leave the OpenPhysics plugin disabled — the entries
    read in order after ``opencode.json``'s, the last one that selects the
    plugin deciding (``removal_of``). The row blocks, as the plugin row does
    for a removal in ``opencode.json``: OpenCode loads no plugin. A sibling
    that does not parse to an object has no entries."""
    if not isinstance(document, dict):
        return []
    entry = removal_of(document)
    if entry is None:
        return []
    return [
        ReadyCheck(
            id="opencode_config_jsonc_plugins",
            label="OpenCode configuration (jsonc)",
            status="blocking",
            message=(
                f"{jsonc_path} removes the OpenPhysics plugin ({entry}) "
                "after opencode.json is read, so OpenCode loads no plugin."
            ),
            remedy=f"Remove that entry from {jsonc_path}.",
        )
    ]


#: The MCP call budget row's OpenCode 1 words: the entry, its budget key, and
#: what a call runs on without it.
_MCP_ENTRY_KEY = "mcp.openphysics"
_MCP_BUDGET_KEY = "timeout"
_MCP_UNBUDGETED_DEFAULT = "the MCP SDK's own default"


def _mcp_timeout_check(
    config: Mapping[str, Any],
    *,
    provider_name: str,
    entry_of: Any = None,
    budget_of: Any = None,
    entry_key: str = _MCP_ENTRY_KEY,
    budget_key: str = _MCP_BUDGET_KEY,
    unbudgeted_default: str = _MCP_UNBUDGETED_DEFAULT,
) -> list[ReadyCheck]:
    """The explicit per-call ``timeout`` on ``mcp.openphysics``.

    OpenCode's own 30 s default covers connect and tool listing; with no
    ``timeout`` key each tool call falls to the MCP SDK's default, so this key is
    the only budget OpenPhysics sets.

    ``entry_of`` reads the OpenPhysics MCP entry out of ``config`` and
    ``budget_of`` the budget out of the entry; ``entry_key``, ``budget_key`` and
    ``unbudgeted_default`` are how the row names them. The defaults are
    OpenCode 1's.
    """
    read_entry = entry_of or (lambda data: opencode_config.openphysics_entry_of(dict(data)))
    read_budget = budget_of or (lambda found: found.get("timeout"))
    entry = read_entry(config)
    if entry is None:
        return []
    timeout = read_budget(entry)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        return [
            ReadyCheck(
                id="opencode_mcp_timeout",
                label="MCP call budget",
                status="warning",
                message=(
                    f"{entry_key} carries no positive {budget_key}, so each "
                    f"OpenPhysics tool call runs on {unbudgeted_default} rather "
                    "than a budget OpenPhysics set. OpenCode's 30 s default "
                    "covers connection and tool listing only."
                ),
                remedy=(
                    "Run 'Configure OpenCode for this project', or recompose, to "
                    "rewrite the entry with its explicit timeout."
                ),
                setup_action_id=f"{provider_name}.{CONFIGURE_ACTION_ID}",
            )
        ]
    return [
        ReadyCheck(
            id="opencode_mcp_timeout",
            label="MCP call budget",
            status="ready",
            message=f"{entry_key} sets an explicit {timeout} ms per-call timeout.",
        )
    ]


#: The attribution plugin row's OpenCode 1 words, each a template where it
#: names something: ``{stale}`` the stale entry, ``{target}`` the packaged
#: plugin, ``{interpreter}`` the entry's interpreter.
_PLUGIN_NO_ENTRY = (
    ".opencode/opencode.json has no OpenPhysics plugin entry that "
    f"OpenCode {HARNESS_MAJOR} would load."
)
_PLUGIN_NO_ENTRY_UNVERIFIED = (
    ".opencode/opencode.json has no OpenPhysics plugin entry that OpenCode "
    "would load."
)
_PLUGIN_STALE = (
    "The plugin entry registers {stale}, which is not this "
    "installation's shim: OpenPhysics moved and the entry did not follow."
)
_PLUGIN_MISSING_FILE = (
    "The plugin entry names {target}, which the installed OpenPhysics "
    "package does not carry. OpenCode loads no plugin, so nothing stamps "
    "the per-subagent session id onto a brief and parallel subagents "
    "collide on the shared active-brief slot."
)
_PLUGIN_MISSING_FILE_REMEDY = (
    "Reinstall or upgrade OpenPhysics — the shim ships inside the "
    "package, so the install directory is where it is repaired."
)
_PLUGIN_NO_INTERPRETER = (
    "carries no interpreter in its options, so the shim loads and "
    "registers no hook"
)
_PLUGIN_BAD_INTERPRETER = (
    "names the interpreter {interpreter}, which does not "
    "exist, so every hook the shim spawns fails"
)
_PLUGIN_READY = (
    f"The OpenPhysics plugin is registered for OpenCode {HARNESS_MAJOR} and "
    "resolves to {target}. The interpreter resolves correctly. No further "
    "approval required."
)


def _plugin_check(
    project_root: Path,
    config: Mapping[str, Any],
    *,
    provider_name: str,
    env: Mapping[str, str] | None = None,
    hooks: Any = None,
    target: Path | None = None,
    entrypoint: Path | None = None,
    entry_present: Any = None,
    stale_entry: Any = None,
    version_verified: bool | None = None,
    no_entry: str = _PLUGIN_NO_ENTRY,
    no_entry_unverified: str | None = _PLUGIN_NO_ENTRY_UNVERIFIED,
    stale: str = _PLUGIN_STALE,
    missing_file: str = _PLUGIN_MISSING_FILE,
    missing_file_remedy: str = _PLUGIN_MISSING_FILE_REMEDY,
    no_interpreter: str = _PLUGIN_NO_INTERPRETER,
    bad_interpreter: str = _PLUGIN_BAD_INTERPRETER,
    ready: str = _PLUGIN_READY,
    removal_of: Any = None,
    removed: str | None = None,
    removed_remedy: str | None = None,
) -> ReadyCheck:
    """The attribution plugin: the entry in the project config, the shim it
    names inside the installed package, and the interpreter its options name.

    Registration is read from the file the adapter owns and confirmed against
    :func:`hooks_settings.plugin_registered`, which reads that same file through
    the config module's own parse; either saying yes is a registration.

    The keywords carry what differs between the majors, each defaulting to
    OpenCode 1's: ``hooks`` is the registration module (``plugin_registered``,
    ``plugin_registration``, ``interpreter_resolves``); ``target`` the packaged
    plugin the row names and ``entrypoint`` the file whose presence it checks
    (both the shim file by default); ``entry_present(config)`` and
    ``stale_entry(config)`` read the config's entry; the strings are the row's
    messages. ``version_verified`` says a parsed version banner backs the
    installed major (by default the version memo's answer); without one the
    no-entry cause is ``no_entry_unverified``, the sentence that names no
    major (``None`` keeps ``no_entry``).

    ``removal_of(config)`` names the entry that disables a loaded plugin
    after the entry that loads it, where the major has such entries (by
    default none is read); ``removed`` and ``removed_remedy`` are that
    state's cause and remedy, templates over ``{removal}``, the entry as
    the file writes it. Configure keeps a user's removal in place, so that
    row offers no action.
    """
    environment = os.environ if env is None else env
    hooks = hooks or hooks_settings
    if target is None:
        target = hooks_settings.packaged_shim_path()
    if entrypoint is None:
        entrypoint = target
    if entry_present is None:
        shim = target
        entry_present = lambda data: _plugin_entry_present(  # noqa: E731
            data, hooks_settings.plugin_spec(shim)
        )
    if stale_entry is None:
        shim = target
        stale_entry = lambda data: _stale_shim_entry(data, shim)  # noqa: E731
    registered = entry_present(config)
    if not registered:
        try:
            registered = bool(hooks.plugin_registered(project_root))
        except Exception:
            registered = False
    if not registered:
        # The consequence is the same either way; the cause is not, and a stale
        # entry is what an OpenPhysics that moved leaves behind.
        consequence = (
            "Nothing stamps the per-subagent session id onto a brief, and "
            "OpenCode dispatches subagents in parallel, so the shared "
            "active-brief slot admits one id-less subagent at a time and a "
            "second parallel subagent's get_brief is refused."
        )
        removal = removal_of(config) if removal_of is not None else None
        if removal is not None and removed is not None and removed_remedy is not None:
            written = json.dumps(removal, ensure_ascii=False)
            return ReadyCheck(
                id="opencode_plugin",
                label="Attribution plugin",
                status="blocking",
                message=f"{removed.format(removal=written)} {consequence}",
                remedy=removed_remedy.format(removal=written),
            )
        stale_value = stale_entry(config)
        if stale_value:
            cause = stale.format(stale=stale_value)
        else:
            if version_verified is None:
                version_verified = installed_entry(env=env).verified
            cause = (
                no_entry
                if version_verified or no_entry_unverified is None
                else no_entry_unverified
            )
        return ReadyCheck(
            id="opencode_plugin",
            label="Attribution plugin",
            status="blocking",
            message=f"{cause} {consequence}",
            remedy=(
                "Run 'Configure OpenCode for this project', or recompose, then start "
                "a new OpenCode session."
            ),
            setup_action_id=f"{provider_name}.{CONFIGURE_ACTION_ID}",
        )
    if not _is_file(entrypoint):
        return ReadyCheck(
            id="opencode_plugin",
            label="Attribution plugin",
            status="blocking",
            message=missing_file.format(target=target),
            remedy=missing_file_remedy,
        )
    # The entry's options name the interpreter the shim spawns the hook modules
    # with. An entry that loads with no interpreter, or with one that has since
    # gone, is the registered-yet-silent state: the shim returns no hooks (or
    # every spawn fails), and nothing else in the pass would say so.
    # `OPENPHYSICS_HOOK_PYTHON` overrides the option inside OpenCode's own
    # process; the daemon's copy of it is the best available proxy.
    registration = hooks.plugin_registration(project_root)
    override = environment.get("OPENPHYSICS_HOOK_PYTHON")
    if (
        registration.entry_present
        and not registration.usable
        and not hooks.interpreter_resolves(override)
    ):
        cause = (
            no_interpreter
            if registration.interpreter is None
            else bad_interpreter.format(interpreter=registration.interpreter)
        )
        return ReadyCheck(
            id="opencode_plugin",
            label="Attribution plugin",
            status="blocking",
            message=(
                f"The OpenPhysics plugin entry {cause}. Nothing stamps the "
                "per-subagent session id onto a brief, and OpenCode dispatches "
                "subagents in parallel, so a second parallel subagent's get_brief "
                "is refused."
            ),
            remedy=(
                "Run 'Configure OpenCode for this project', or recompose, to "
                "rewrite the entry with this install's interpreter, then start a "
                "new OpenCode session."
            ),
            setup_action_id=f"{provider_name}.{CONFIGURE_ACTION_ID}",
        )
    return ReadyCheck(
        id="opencode_plugin",
        label="Attribution plugin",
        status="ready",
        message=ready.format(target=target),
    )


def _agents_check(project_root: Path, *, unreadable: set[Path] | None = None) -> ReadyCheck:
    """Rendered agent definitions under ``.opencode/agent``.

    A recompose reaches a running session: OpenCode 1 re-reads an agent
    definition per request and OpenCode 2 reloads one when it changes, so a
    rewritten prompt and its permission rules take effect at the session's
    next turn.
    """
    agents_dir = project_agents_dir(project_root)
    entries = _dir_entries(agents_dir, unreadable=unreadable)
    if agents_dir in (unreadable or ()):
        return ReadyCheck(
            id="opencode_agents",
            label="Agents",
            status="unknown",
            message=(
                f"{agents_dir} could not be listed, so which OpenPhysics agent "
                "definitions OpenCode discovers there is unverified."
            ),
            remedy=(
                "Restore read and execute permission on that directory for the "
                "account the OpenPhysics daemon runs as."
            ),
        )
    names = sorted(
        path.stem
        for path in entries
        if path.name.startswith(_SKILL_PREFIX) and path.name.endswith(".md")
    )
    if not names:
        return ReadyCheck(
            id="opencode_agents",
            label="Agents",
            status="warning",
            message=(
                "No OpenPhysics agent definitions are rendered to .opencode/agent/ "
                "yet; they are written on compose."
            ),
        )
    has_main = any(name.startswith(f"{_SKILL_PREFIX}main") for name in names)
    if not has_main:
        return ReadyCheck(
            id="opencode_agents",
            label="Agents",
            status="warning",
            message=(
                f"{len(names)} OpenPhysics subagent(s) are rendered to "
                ".opencode/agent/, but no primary agent is. The composed main "
                "persona is only selectable as an agent when a mode: primary "
                "definition exists."
            ),
        )
    return ReadyCheck(
        id="opencode_agents",
        label="Agents",
        status="ready",
        message=(
            f"{len(names)} OpenPhysics agent definition(s) in .opencode/agent/, "
            "including the primary agent that carries the main persona. Select it "
            "with `opencode --agent openphysics-main`; a recompose reaches a running "
            "session at its next turn."
        ),
    )


def _skills_check(project_root: Path, *, unreadable: set[Path] | None = None) -> ReadyCheck:
    """Rendered skills under ``.opencode/skill``."""
    skills_dir = project_skills_dir(project_root)
    scan = _scan_skills(skills_dir, unreadable=unreadable)
    if skills_dir in (unreadable or ()):
        return ReadyCheck(
            id="opencode_skills",
            label="Skills",
            status="unknown",
            message=(
                f"{skills_dir} could not be listed, so which OpenPhysics skills "
                "OpenCode discovers there is unverified."
            ),
            remedy=(
                "Restore read and execute permission on that directory for the "
                "account the OpenPhysics daemon runs as."
            ),
        )
    if scan.unverified:
        return ReadyCheck(
            id="opencode_skills",
            label="Skills",
            status="unknown",
            message=(
                f"{len(scan.stems)} OpenPhysics skill(s) are rendered to "
                f".opencode/skill/, and {_join(sorted(scan.unverified))} could not "
                "be read, so what OpenCode discovers there is only partly known."
            ),
            remedy=(
                "Restore read and execute permission on those directories for the "
                "account the OpenPhysics daemon runs as."
            ),
        )
    if not scan.stems:
        return ReadyCheck(
            id="opencode_skills",
            label="Skills",
            status="warning",
            message=(
                "No OpenPhysics skills are rendered to .opencode/skill/ yet; they "
                "are written on compose."
            ),
        )
    if scan.residual:
        return ReadyCheck(
            id="opencode_skills",
            label="Skills",
            status="warning",
            message=(
                f"{len(scan.stems)} OpenPhysics skill(s) are rendered to "
                f".opencode/skill/, and {_join(sorted(scan.residual))} hold no "
                "SKILL.md. Those are retired skill directories the compose could "
                "not remove because something else is inside them; OpenCode loads "
                "nothing from them."
            ),
            remedy=(
                "Move whatever you keep in those directories elsewhere and delete "
                "them."
            ),
        )
    return ReadyCheck(
        id="opencode_skills",
        label="Skills",
        status="ready",
        message=(
            f"{len(scan.stems)} OpenPhysics skill(s) in .opencode/skill/, each listed "
            "for the agents whose roles may read it."
        ),
    )


#: The root guidance row for a guidance file that is not UTF-8, on both
#: majors; ``{target}`` is the file's name.
_ROOT_GUIDANCE_UNDECODABLE = (
    "{target} cannot be read as UTF-8, so whether it holds the OpenPhysics "
    "guidance block cannot be told; the next compose leaves it untouched."
)


def _undecodable_guidance_check(target: Path) -> ReadyCheck:
    """The root guidance row when ``target`` exists but does not decode."""
    return ReadyCheck(
        id="opencode_root_guidance",
        label="Root guidance",
        status="unknown",
        message=_ROOT_GUIDANCE_UNDECODABLE.format(target=target.name),
    )


def _guidance_not_writable_check(
    target: Path,
    staging_path: Path,
    refusal: _harness_files.Cannot | None,
    *,
    differs: bool = False,
) -> ReadyCheck | None:
    """The root guidance row for a file the compose cannot write, where
    ``refusal`` says why; ``None`` where nothing refuses the write. ``differs``
    is the state in which the installed block differs from the generated
    bundle; otherwise no block is installed. Shared by both majors."""
    if refusal is None:
        return None
    message = ROOT_GUIDANCE_DIFFERS_NOT_WRITABLE if differs else ROOT_GUIDANCE_NOT_WRITABLE
    return ReadyCheck(
        id="opencode_root_guidance",
        label="Root guidance",
        status="warning",
        message=message.format(path=target, reason=refusal.reason),
        remedy=ROOT_GUIDANCE_INSTALL_BY_HAND.format(path=target, staging=staging_path),
    )


def _staged_body(staging_path: Path, *, unreadable: set[Path] | None) -> str | None:
    """The staging copy's text; ``None`` where it is not a regular file or
    cannot be read as UTF-8 text."""
    if not _is_file(staging_path, unreadable=unreadable):
        return None
    text = _harness_files.read_text(staging_path)
    return None if isinstance(text, _harness_files.Cannot) else text


def _root_guidance_check(
    project_root: Path,
    *,
    env: Mapping[str, str] | None = None,
    unreadable: set[Path] | None = None,
) -> ReadyCheck:
    """The managed guidance block, in the root file OpenCode reads.

    OpenCode takes the first of ``AGENTS.md``, ``CLAUDE.md`` it finds and stops,
    so the row is about that one file: whether the block is installed in it, and
    whether the installed block still matches the composition. The staging copy
    under ``.openphysics/generated/opencode/`` carries the block body as the last
    compose rendered it, so a mismatch means the file was hand-edited or a
    compose refreshed the staging copy without the root write.

    A file that exists and does not decode as UTF-8 is a row of its own
    (``unknown``); one that cannot be read reads as no block installed. Where
    no block is installed, or the installed one differs, the row asks what the
    compose's write would meet (:func:`..root_guidance.guidance_write_refusal`)
    and names a file it cannot write with the reason.
    """
    from openphysics.project import ProjectPaths

    from ..root_guidance import MANAGED_GUIDANCE_FOOTER, MANAGED_GUIDANCE_HEADER

    root = Path(project_root)
    target = root_guidance_target(root)
    staging_path = (
        ProjectPaths(root).generated_dir / "opencode" / ROOT_GUIDANCE_FILE_NAME
    )
    installed: list[str] = []
    read: _harness_files.Cannot | None = None
    if _is_file(target, unreadable=unreadable):
        text = _harness_files.read_text(target)
        if isinstance(text, _harness_files.Cannot):
            if text.kind == _harness_files.NOT_UTF8:
                return _undecodable_guidance_check(target)
            read = text
        else:
            installed = managed_block_bodies(
                text, MANAGED_GUIDANCE_HEADER, MANAGED_GUIDANCE_FOOTER
            )
    if not installed:
        refused = _guidance_not_writable_check(
            target, staging_path, guidance_write_refusal(target, read)
        )
        if refused is not None:
            return refused
        return ReadyCheck(
            id="opencode_root_guidance",
            label="Root guidance",
            status="warning",
            message=(
                f"OpenPhysics root guidance is not installed in {target}, the "
                "root guidance file OpenCode reads for this workspace. It is "
                "written on compose and applies to new OpenCode sessions."
            ),
        )
    environment = os.environ if env is None else env
    if target.name == "CLAUDE.md" and _any_flag_set(environment, _CLAUDE_PROMPT_FLAGS):
        return ReadyCheck(
            id="opencode_root_guidance",
            label="Root guidance",
            status="warning",
            message=(
                f"The guidance block is installed in {target}, and "
                "OPENCODE_DISABLE_CLAUDE_CODE_PROMPT drops CLAUDE.md from the "
                "files OpenCode reads, so no OpenPhysics root guidance reaches a "
                "session."
            ),
            remedy=(
                f"Unset that flag, {_DAEMON_ENV_NOTE}, or move the file's content "
                "into an AGENTS.md — the next compose writes the block there "
                "instead."
            ),
        )
    staging_body = _staged_body(staging_path, unreadable=unreadable)
    if staging_body is None:
        # The installed block lives in a tracked file and the staging copy under
        # `.openphysics/` does not, so a fresh clone of a composed project
        # arrives with the block and without anything to check it against. The
        # row says that rather than calling an unchecked block ready.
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
    # Any block carrying the staged body is the live one, wherever in the file
    # it sits: a stale copy ahead of it does not make the guidance stale.
    if not any(body.strip() == staging_body.strip() for body in installed):
        refused = _guidance_not_writable_check(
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
                f"The OpenPhysics guidance block in {target.name} differs from the "
                "generated bundle; recompose to realign it. The update applies to "
                "new OpenCode sessions."
            ),
        )
    return ReadyCheck(
        id="opencode_root_guidance",
        label="Root guidance",
        status="ready",
        message=(
            f"The OpenPhysics guidance block is installed in {target.name}, the "
            "root guidance file OpenCode reads for this workspace; it is loaded "
            "at session start."
        ),
    )


#: The database row's sentence for a path the binary reported when no binary
#: is found now; the second names the override, when it is set and names none
#: (owner-approved text).
_DATABASE_NO_BINARY_NOW = (
    "No opencode binary is on PATH now, so that answer cannot be re-confirmed."
)
_DATABASE_NO_OVERRIDE_BINARY_NOW = (
    "OPENPHYSICS_OPENCODE_PATH names no OpenCode binary now, so that answer "
    "cannot be re-confirmed."
)


def _database_check(
    paths: OpenCodePaths,
    executable: str | None,
    *,
    env: Mapping[str, str] | None = None,
    arm: Sequence[str] = DATABASE_PATH_ARGS,
    command: str = DATABASE_COMMAND,
    ready_file: str = _DATABASE_READY_FILE,
    ready_memory: str = _DATABASE_READY_MEMORY,
    mismatch: str = _DATABASE_MISMATCH,
) -> ReadyCheck:
    """The session database transcript observation reads, against the one the
    installed binary actually opens.

    The adapter asks the database-path subcommand when it resolves its paths,
    so on a working install this row re-asks and confirms the binary's own
    answer. The row says how the file in use was decided, because a path the
    binary named is evidence and a path resolved from the channel rule is an
    assumption about the install: OpenCode names the file
    ``opencode-<channel>.db`` off the release channels, so a build from source
    opens ``opencode-local.db`` while the rule names ``opencode.db``. What it
    never does is infer *why* the rule was used — the resolution records that,
    and "nothing asked the binary" and "the binary was asked and did not
    answer" are different things to be told.

    ``arm`` is the subcommand asked and ``command`` how the row names it;
    ``ready_file``, ``ready_memory`` and ``mismatch`` are the three messages
    whose wording differs between the majors. The defaults are OpenCode 1's.
    With no binary found the remedy is the binary row's, read from ``env``
    (the live environment by default), and so is the sentence that says why
    a reported path cannot be re-confirmed.
    """
    resolved = paths.database
    resolved_text = str(resolved) if resolved is not None else _MEMORY_DATABASE_LABEL
    from_binary = paths.database_source == DATABASE_FROM_BINARY
    if not executable:
        if from_binary:
            gone = (
                _DATABASE_NO_OVERRIDE_BINARY_NOW
                if executable_override(env) is not None
                else _DATABASE_NO_BINARY_NOW
            )
            return ReadyCheck(
                id="opencode_database",
                label="Session database",
                status="unknown",
                message=(
                    f"Transcript observation reads {resolved_text}, which `{command}` "
                    f"reported when the adapter resolved its paths. {gone}"
                ),
                remedy=_no_binary_remedy(env),
            )
        return ReadyCheck(
            id="opencode_database",
            label="Session database",
            status="unknown",
            message=(
                f"Transcript observation would read {resolved_text}, named by "
                "OpenCode's own $OPENCODE_DB/channel rule, and without the opencode "
                "binary the path the installed OpenCode opens cannot be confirmed. An "
                "install off the release channels names the file opencode-<channel>.db."
            ),
            remedy=_no_binary_remedy(env),
        )
    reported = _probe_database_path(executable, arm)
    if reported is None:
        return ReadyCheck(
            id="opencode_database",
            label="Session database",
            status="unknown",
            message=(
                f"Transcript observation reads {resolved_text}, "
                f"{_source_clause(paths, command)}. `{command}` did not answer this "
                "time, so the path the installed OpenCode opens is unconfirmed."
            ),
            remedy=f"Run `{command}` yourself to see what it answers.",
        )
    if not usable_database_answer(reported):
        return ReadyCheck(
            id="opencode_database",
            label="Session database",
            status="unknown",
            message=(
                f"`{command}` answered something that is not a database path, "
                f"so the file {executable} opens is unconfirmed. Transcript "
                f"observation reads {resolved_text}, {_source_clause(paths, command)}."
            ),
            remedy=f"Run `{command}` yourself to see what it answers.",
        )
    if _same_database(reported, resolved) and resolved is None:
        return ReadyCheck(
            id="opencode_database",
            label="Session database",
            status="ready",
            message=ready_memory,
        )
    if _same_database(reported, resolved):
        source = _source_clause(paths, command) + (
            "" if from_binary else ", and confirmed here by the binary"
        )
        return ReadyCheck(
            id="opencode_database",
            label="Session database",
            status="ready",
            message=ready_file.format(reported=reported, source=source),
        )
    clause, remedy = _MISMATCH_REPAIR.get(
        paths.database_source, _MISMATCH_REPAIR[DATABASE_FROM_RULE]
    )
    return ReadyCheck(
        id="opencode_database",
        label="Session database",
        status="warning",
        message=mismatch.format(
            reported=reported,
            resolved=resolved_text,
            clause=clause.format(command=command),
        ),
        remedy=remedy.format(command=command),
    )


def _source_clause(paths: OpenCodePaths, command: str = DATABASE_COMMAND) -> str:
    """Where the path in use came from, as a clause following the path itself."""
    if paths.database_source == DATABASE_FROM_BINARY:
        return _BINARY_PROVENANCE.format(command=command)
    return _RULE_PROVENANCE


# --- the coexistence sweep --------------------------------------------------


@dataclass(frozen=True, slots=True)
class SweepFinding:
    """One classified coexistence problem, before dismissals are applied.

    ``facts`` are the material particulars the message rests on. They are
    fingerprinted into the dismissal record, so dismissing a finding covers the
    situation the user looked at: the same row returns once the facts change.
    """

    id: str
    label: str
    status: ReadinessStatus
    message: str
    remedy: str
    facts: tuple[str, ...]
    dismissible: bool
    setup_action_id: str | None = None

    def fingerprint(self) -> str:
        return stable_hash({"id": self.id, "facts": list(self.facts)})


def sweep_findings(
    project_root: Path,
    paths: OpenCodePaths,
    *,
    env: Mapping[str, str] | None = None,
    unreadable: set[Path] | None = None,
) -> list[SweepFinding]:
    """Classify the known harness surfaces for a workspace OpenCode is active in.

    Silent when the workspace is clean: every finding below is emitted only when
    its own condition holds. Silent, too, about content OpenCode has been told
    not to read — the ``OPENCODE_DISABLE_*`` flags each row offers as a remedy
    are read here, so setting one clears the row it clears in OpenCode.
    """
    root = Path(project_root)
    findings: list[SweepFinding] = []
    environment = os.environ if env is None else env
    claude_skills_read = not _any_flag_set(environment, _CLAUDE_SKILL_FLAGS)
    claude_prompt_read = not _any_flag_set(environment, _CLAUDE_PROMPT_FLAGS)

    native = _scan_skills(project_skills_dir(root), unreadable=unreadable)
    project_claude = _EMPTY_SKILL_SCAN
    global_claude = _EMPTY_SKILL_SCAN
    if claude_skills_read:
        project_claude = _scan_skills(
            root / ".claude" / "skills", unreadable=unreadable
        )
        global_claude = _scan_skills(
            paths.home / ".claude" / "skills", unreadable=unreadable
        )

    # Every name in each tree, verified or not: a name is all the race needs, so
    # a directory whose body could not be read still counts as a colliding copy
    # and is reported as one that could not be verified rather than dropped.
    # `.present`, never `.stems` — narrowing these back would delete exactly the
    # hazard the blocking row exists to report.
    native_present = native.present
    project_claude_present = project_claude.present
    global_claude_present = global_claude.present
    home_claude_skills = paths.home / ".claude" / "skills"
    # Which tree each unverified name came from, so the row can say where to look.
    unverified_in = {
        ".opencode/skill": native.unverified,
        ".claude/skills": project_claude.unverified,
        str(home_claude_skills): global_claude.unverified,
    }

    # Our own stems only. The portability contract's graded exception is about a
    # copy of one of ours, and the retire pass reaches nothing else: on a pair
    # of the user's own same-named skills it would report having nothing to
    # retire, under a row that cannot be dismissed. That pair is reported by
    # `opencode_coexistence_claude_user_skills` below, which is dismissible.
    # A copy that is the project's own copy under another name — a linked
    # tree or entry — is one directory, read once, and collides with nothing.
    project_colliding = _distinct_copies(
        native_present & project_claude_present,
        project_skills_dir(root),
        root / ".claude" / "skills",
    )
    global_colliding = _distinct_copies(
        native_present & global_claude_present,
        project_skills_dir(root),
        home_claude_skills,
    )
    colliding = project_colliding | global_colliding
    collisions = sorted(colliding)
    if collisions:
        project_collisions = sorted(project_colliding)
        global_collisions = sorted(global_colliding)
        where = []
        if project_collisions:
            where.append(f".claude/skills ({_join(project_collisions)})")
        if global_collisions:
            where.append(f"{home_claude_skills} ({_join(global_collisions)})")
        unverified_copies = sorted(
            f"{stem} in {location}"
            for location, names in unverified_in.items()
            for stem in set(collisions) & names
        )
        caveat = (
            f" The colliding {'copies' if len(unverified_copies) > 1 else 'copy'} "
            f"{_join(unverified_copies)} could not be read, so which body OpenCode "
            "would load from there is unknown; the shared name is enough for the "
            "race."
            if unverified_copies
            else ""
        )
        findings.append(
            SweepFinding(
                id="opencode_coexistence_skill_collision",
                label="Duplicate skill names",
                status="blocking",
                message=(
                    f"OpenCode ingests {_join(where)} alongside .opencode/skill, and "
                    "the copies share a name. It loads skills with unbounded "
                    "concurrency and keeps whichever parse finishes last, per "
                    "process, so the same project presents a different body for "
                    f"{_join(collisions)} on successive runs." + caveat
                ),
                remedy=_collision_remedy(project_collisions, global_collisions),
                facts=tuple(collisions),
                dismissible=False,
                # The retire pass inside configure reaches project artifacts
                # only; a copy under the user's home directory was never ours to
                # write or remove.
                setup_action_id=CONFIGURE_ACTION_ID if project_collisions else None,
            )
        )

    stale_openphysics = _stale_copies(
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
                    f".claude/skills carries {_join(stale_openphysics)} from an "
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
        stem for stem in project_claude_present if not _is_openphysics_stem(stem)
    )
    foreign_global = sorted(
        stem for stem in global_claude_present if not _is_openphysics_stem(stem)
    )
    if foreign_project or foreign_global:
        where = []
        if foreign_project:
            where.append(f".claude/skills ({_join(foreign_project)})")
        if foreign_global:
            where.append(f"{home_claude_skills} ({len(foreign_global)} skills)")
        findings.append(
            SweepFinding(
                id="opencode_coexistence_claude_user_skills",
                label="Claude Code skills in the listing",
                status="warning",
                message=(
                    f"OpenCode ingests {_join(where)}, so skills written for Claude "
                    "Code are offered to OpenPhysics agents beside the composed ones "
                    "and count against the same per-agent listing."
                ),
                remedy=(
                    "Dismiss this if you want them read here; "
                    "OPENCODE_DISABLE_CLAUDE_CODE_SKILLS=1 stops OpenCode reading "
                    ".claude/skills, and OPENCODE_DISABLE_EXTERNAL_SKILLS=1 stops it "
                    f"reading .claude and .agents both. Either flag, {_DAEMON_ENV_NOTE}, "
                    "also clears this row."
                ),
                facts=tuple(foreign_project + [f"global:{name}" for name in foreign_global]),
                dismissible=True,
            )
        )

    global_claude_md = paths.home / ".claude" / "CLAUDE.md"
    global_opencode_agents = paths.config / "AGENTS.md"
    if (
        claude_prompt_read
        and _is_file(global_claude_md, unreadable=unreadable)
        and not _is_file(global_opencode_agents, unreadable=unreadable)
    ):
        findings.append(
            SweepFinding(
                id="opencode_coexistence_global_claude_prompt",
                label="Global Claude Code guidance",
                status="warning",
                message=(
                    f"OpenCode loads {global_claude_md} as a global instruction file "
                    "for every session, so guidance written for Claude Code reaches "
                    "OpenPhysics agents in this project."
                ),
                remedy=(
                    "Dismiss this if you want it read here. "
                    f"A {global_opencode_agents} takes its place, and "
                    f"OPENCODE_DISABLE_CLAUDE_CODE_PROMPT=1, {_DAEMON_ENV_NOTE}, "
                    "drops it and clears this row — that flag also drops the "
                    "project's own CLAUDE.md."
                ),
                facts=(str(global_claude_md),),
                dismissible=True,
            )
        )

    agents_md = root / "AGENTS.md"
    claude_md = root / "CLAUDE.md"
    if (
        _is_file(agents_md, unreadable=unreadable)
        and not _harness_files.same_file(agents_md, claude_md)
        and _has_unmanaged_content(claude_md)
    ):
        findings.append(
            SweepFinding(
                id="opencode_coexistence_shadowed_claude_md",
                label="Unread CLAUDE.md",
                status="warning",
                message=(
                    "AGENTS.md exists, and OpenCode stops at the first root guidance "
                    "file it finds, so CLAUDE.md is never read. Your own rules in it "
                    "reach no agent in this workspace."
                ),
                remedy=(
                    "Move the rules you want read into AGENTS.md, or dismiss this if "
                    "CLAUDE.md is meant for Claude Code alone."
                ),
                facts=(_content_fingerprint(claude_md),),
                dismissible=True,
            )
        )

    previous = _previous_harness_artifacts(root, unreadable=unreadable)
    if previous:
        target_name = root_guidance_target(root).name
        # Which marker pair sits in that file is not established here — a
        # project switched from Claude Code carries its managed *import* block
        # there — so the sentence says where the block is and what that costs,
        # and the artifact list below names it.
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
                    f"earlier compose or configure wrote: {_join(previous)}."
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


def _stale_copies(stems: Iterable[str], claude: Path, native: Path) -> list[str]:
    """The OpenPhysics stems among ``stems``, sorted, whose skill directory
    under ``claude`` is no entry of ``native`` under any name: one that is
    belongs to the project's own skills, and no retire pass takes it."""
    native_entries = _harness_files.identities(_dir_entries(native))
    return sorted(
        stem
        for stem in stems
        if _is_openphysics_stem(stem)
        and _harness_files.identity(claude / stem) not in native_entries
    )


def _distinct_copies(stems: Iterable[str], native: Path, other: Path) -> set[str]:
    """The OpenPhysics stems among ``stems`` whose skill directory under
    ``native`` and under ``other`` are two directories, not one reached under
    two names."""
    return {
        stem
        for stem in stems
        if _is_openphysics_stem(stem)
        and not _harness_files.same_file(native / stem, other / stem)
    }


def _collision_remedy(
    project_collisions: Sequence[str], global_collisions: Sequence[str]
) -> str:
    """What actually clears a duplicate-name collision.

    The retire pass inside configure reaches project artifacts only, so it is
    named only when there are project copies to clear. A copy under the user's
    home directory was never ours to write, and the row offers no button for
    it: the advice has to be something the user can do.
    """
    home_clause = (
        "The copy under your home directory is yours to move or rename — "
        "OpenPhysics never wrote it and will not remove it. Alternatively "
        f"OPENCODE_DISABLE_CLAUDE_CODE_SKILLS=1, {_DAEMON_ENV_NOTE}, stops "
        "OpenCode reading .claude/skills at all and clears this row."
    )
    configure_clause = (
        "Run 'Configure OpenCode for this project', which retires the previous "
        "harness's OpenPhysics artifacts before it writes the config"
    )
    if project_collisions and global_collisions:
        return f"{configure_clause}, to clear the project copies. {home_clause}"
    if global_collisions:
        return home_clause
    return f"{configure_clause}."


def _any_flag_set(env: Mapping[str, str], names: Sequence[str]) -> bool:
    """Whether any of ``names`` is set to a value OpenCode reads as true.

    Compared exactly as OpenCode compares it — no case folding, no trimming.
    A spelling OpenCode rejects leaves the flag false there, so it has to leave
    the finding standing here.
    """
    return any(env.get(name) in _TRUTHY for name in names)


def _coexistence_rows(
    project_root: Path,
    paths: OpenCodePaths,
    *,
    provider_name: str,
    env: Mapping[str, str] | None = None,
    unreadable: set[Path] | None = None,
    sweep: Any = None,
) -> list[ReadyCheck]:
    """The sweep's findings as readiness rows, with dismissed ones dropped.

    ``sweep`` is the classifier, with :func:`sweep_findings`'s signature; it
    defaults to that one, OpenCode 1's."""
    classify = sweep or sweep_findings
    dismissals = load_dismissals(project_root, provider_name=provider_name)
    rows: list[ReadyCheck] = []
    for finding in classify(
        project_root, paths, env=env, unreadable=unreadable
    ):
        if (
            finding.dismissible
            and dismissals.get(finding.id) == finding.fingerprint()
        ):
            continue
        action = (
            f"{provider_name}.{finding.setup_action_id}"
            if finding.setup_action_id
            else (
                f"{provider_name}.{DISMISS_ACTION_ID}" if finding.dismissible else None
            )
        )
        rows.append(
            ReadyCheck(
                id=finding.id,
                label=finding.label,
                status=finding.status,
                message=finding.message,
                remedy=finding.remedy,
                setup_action_id=action,
            )
        )
    return rows


# --- dismissals -------------------------------------------------------------


def dismissals_path(project_root: Path) -> Path:
    """Where the per-provider dismissal record lives."""
    from openphysics.project import ProjectPaths

    return ProjectPaths(Path(project_root)).openphysics_dir / DISMISSALS_FILE_NAME


def load_dismissals(project_root: Path, *, provider_name: str) -> dict[str, str]:
    """This provider's dismissed findings as ``{row id: fingerprint}``.

    An unreadable or wrong-shaped record reads as no dismissals, so a damaged
    file surfaces the warnings again rather than silencing them.
    """
    path = dismissals_path(project_root)
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    entries = parsed.get(provider_name)
    if not isinstance(entries, dict):
        return {}
    return {
        str(key): str(value)
        for key, value in entries.items()
        if isinstance(value, str)
    }


def store_dismissals(
    project_root: Path, dismissals: Mapping[str, str], *, provider_name: str
) -> Path:
    """Replace this provider's dismissal record, leaving other providers' alone."""
    path = dismissals_path(project_root)
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        parsed = {}
    if not isinstance(parsed, dict):
        parsed = {}
    parsed[provider_name] = dict(sorted(dismissals.items()))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(parsed, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


# --- setup actions ----------------------------------------------------------


def setup_actions(*, provider_name: str) -> list[SetupAction]:
    """Human-triggered setup actions for OpenCode.

    Configure is the whole wiring step: it retires the previous harness's
    OpenPhysics artifacts, then writes the owned config keys and the discovery
    directories. The retire pass is not offered on its own.
    """
    return [
        SetupAction(
            id=f"{provider_name}.{CONFIGURE_ACTION_ID}",
            label="Configure OpenCode for this project",
            provider=provider_name,
            requires_confirmation=True,
            description=(
                "Removes the OpenPhysics files, entries and guidance blocks of other "
                "harnesses from this project, then writes the OpenPhysics server and "
                "plugin entries into .opencode/opencode.json and creates the agent "
                "and skill directories beside it."
            ),
        ),
        SetupAction(
            id=f"{provider_name}.{DISMISS_ACTION_ID}",
            label="Dismiss the OpenCode coexistence warnings",
            provider=provider_name,
            requires_confirmation=True,
            description=(
                "Dismisses every OpenCode coexistence warning now open for this "
                "project. A dismissed warning returns when what it reported changes."
            ),
        ),
    ]


def initial_setup_action_ids(*, provider_name: str) -> tuple[str, ...]:
    """Configure, which retires first.

    A project switching to OpenCode carries the previous harness's OpenPhysics
    artifacts, and OpenPhysics may remove what it wrote: configure runs the
    retire pass before it writes anything, so OpenCode is wired over a
    workspace holding none of them. The pass takes only marker-verified
    artifacts inside the project and never user content, so there is nothing
    for a person to consent to; what it cannot take — a locked file — the
    sweep reports, and running configure again takes it once the obstacle is
    gone.

    Dismissing the coexistence findings is not here: it hides rows the user has
    not read, which is an answer to a workspace a person has looked at.
    """
    return (f"{provider_name}.{CONFIGURE_ACTION_ID}",)


def run_setup_action(
    action_id: str,
    project_root: Path,
    *,
    provider_name: str,
    paths: OpenCodePaths | None = None,
    env: Mapping[str, str] | None = None,
) -> SetupActionResult:
    """Execute one setup action. ``action_id`` arrives bare (the service strips
    the provider prefix), and the qualified form is accepted too."""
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
        return _run_configure(root, action_id=bare)
    if bare == DISMISS_ACTION_ID:
        return _run_dismiss(
            root,
            action_id=bare,
            provider_name=provider_name,
            paths=paths or resolve_opencode_paths(env=env),
            env=env,
        )
    raise ValueError(f"Unsupported OpenCode setup action: {action_id}")


def _run_configure(
    project_root: Path,
    *,
    action_id: str,
    config: Any = None,
    hooks: Any = None,
    incoming: _retire.Incoming = _retire.OPENCODE_1,
) -> SetupActionResult:
    """Retire the previous harness's OpenPhysics artifacts, then write the two
    owned config keys and the directories OpenCode discovers agents and skills
    in.

    One action for the whole wiring step, in that order, so a workspace is
    configured for OpenCode over none of another harness's OpenPhysics
    artifacts — at project initialization, at a provider switch, and whenever a
    person runs it. The retire result rides in the message and the metadata.

    ``config`` and ``hooks`` are the modules the owned keys are written
    through — the writer, its merge and hand edits, the MCP entry builder, the
    error type and the plugin entry builder; they default to this package's,
    OpenCode 1's. ``incoming`` is the harness the retire pass retires into,
    OpenCode 1 by default.

    After the retire pass and before it creates anything, the action asks the
    writer's dry run (:func:`config.rewrite_refusal`), over the file and the
    agent and skill directories; a refusal ends it with nothing created,
    reported as the configuration row reports it. It then creates
    the agent and skill directories and writes the configuration, in that
    order and under one guard, so a directory it cannot create leaves the
    configuration untouched and is reported as such. Nothing here raises for
    a file system the action may not write.
    """
    from .adapter import OpenCodeAdapter

    config = config or opencode_config
    hooks = hooks or hooks_settings

    retired = _retire.retire_previous_harness(project_root, incoming=incoming)
    retire_clause, retire_metadata = _retire.retire_report(retired)

    command = OpenCodeAdapter._mcp_server_command(project_root.resolve())
    mcp_entry = config.openphysics_mcp_entry(command=command)
    plugin_target = hooks.plugin_spec()

    def untouched(exc: Exception) -> SetupActionResult:
        # The writer refuses a file it cannot merge into without losing the
        # user's own content, and a file system the daemon may not write cannot
        # take the keys; the action reports either instead of failing the
        # request, and the config readiness row carries the same cause. A
        # write in place that failed and could not put the file back has left
        # it changed, and says so.
        changed = list(retired.changed_files)
        if isinstance(exc, _harness_files.NotPutBackError):
            message = (
                "OpenCode configuration could not be written, and "
                f"{exc.filename} could not be put back as it was: {exc.write_reason}"
            )
            changed.append(Path(exc.filename))
        else:
            message = f"OpenCode configuration was left untouched: {exc}"
        return SetupActionResult(
            action_id=action_id,
            message=message + retire_clause,
            changed_files=changed,
            metadata={
                "project_root": str(project_root.resolve()),
                "event": getattr(exc, "event", CONFIG_UNWRITABLE_EVENT),
                "command": command,
                **retire_metadata,
            },
        )

    agents_dir = project_agents_dir(project_root)
    skills_dir = project_skills_dir(project_root)
    refusal = opencode_config.rewrite_refusal(
        project_opencode_config_path(project_root),
        transform=lambda data: config.apply_openphysics_keys(
            data, mcp_entry=mcp_entry, plugin_target=plugin_target
        ),
        directories=(agents_dir, skills_dir),
    )
    if refusal is not None:
        return untouched(
            _as_written_refusal(
                refusal,
                project_opencode_config_path(project_root),
                config=config,
                mcp_entry=mcp_entry,
                plugin_target=plugin_target,
            )
        )
    try:
        agents_dir.mkdir(parents=True, exist_ok=True)
        skills_dir.mkdir(parents=True, exist_ok=True)
        config_path, _, written = config.write_opencode_config_reporting(
            project_root, mcp_entry=mcp_entry, plugin_target=plugin_target
        )
    except (config.OpenCodeConfigError, OSError) as exc:
        return untouched(exc)
    # The first two sentences say what was done to the configuration: its
    # entries written, or already held by a file the writer left as it was.
    done = (
        f"Wrote the OpenPhysics MCP server and attribution plugin into "
        f"{config_path}, and prepared {agents_dir} and {skills_dir}. Compose to "
        "fill them."
        if written
        else f"{config_path} already holds the OpenPhysics MCP server and attribution "
        f"plugin, and {agents_dir} and {skills_dir} are in place. Compose to fill them."
    )
    return SetupActionResult(
        action_id=action_id,
        message=(
            f"{done} A running "
            "OpenCode session picks a recomposed agent up at its next turn, so "
            "recompose between turns rather than during one." + retire_clause
        ),
        changed_files=[*retired.changed_files, *([config_path] if written else [])],
        metadata={
            "project_root": str(project_root.resolve()),
            "config": str(config_path),
            "command": command,
            "agents_dir": str(agents_dir),
            "skills_dir": str(skills_dir),
            **retire_metadata,
        },
    )


def _as_written_refusal(
    refusal: Exception,
    path: Path,
    *,
    config: Any,
    mcp_entry: dict[str, Any],
    plugin_target: Any,
) -> Exception:
    """The error Configure reports for the dry run's ``refusal``, in the
    configuration row's words: for an owned key of the wrong shape, the row's
    sentence; for a change OpenPhysics could not make in the file, the
    writer's hand-edit refusal over the file as read, with ``config``'s hand
    edits; any other refusal as it is."""
    if isinstance(refusal, opencode_config.OpenCodeOwnedKeyShapeError):
        return opencode_config.OpenCodeOwnedKeyShapeError(
            _OWNED_KEY_SHAPE_MESSAGE.format(
                config_path=path,
                key=refusal.key,
                found=refusal.found,
                expected=refusal.expected,
            ),
            key=refusal.key,
            found=refusal.found,
            expected=refusal.expected,
        )
    source = getattr(refusal, "source", None)
    if not isinstance(refusal, opencode_config.JsoncEditRefusedError) or source is None:
        return refusal
    edits = config.hand_edits(source.data, mcp_entry=mcp_entry, plugin_target=plugin_target)
    return opencode_config.OpenCodeConfigNeedsManualEditError(
        opencode_config.manual_edit_message(path, edits)
    )


def _run_dismiss(
    project_root: Path,
    *,
    action_id: str,
    provider_name: str,
    paths: OpenCodePaths,
    env: Mapping[str, str] | None = None,
    sweep: Any = None,
) -> SetupActionResult:
    """Record every open dismissible sweep finding as intended.

    ``sweep`` is the classifier, as for :func:`_coexistence_rows`."""
    classify = sweep or sweep_findings
    findings = [
        finding
        for finding in classify(project_root, paths, env=env)
        if finding.dismissible
    ]
    dismissals = {finding.id: finding.fingerprint() for finding in findings}
    path = store_dismissals(project_root, dismissals, provider_name=provider_name)
    if not findings:
        return SetupActionResult(
            action_id=action_id,
            message=(
                "No dismissible coexistence warnings are open, so the record was "
                f"cleared in {path}."
            ),
            changed_files=[path],
            metadata={"dismissed": []},
        )
    return SetupActionResult(
        action_id=action_id,
        message=(
            f"Dismissed {len(findings)} coexistence warning(s): "
            f"{_join(sorted(dismissals))}. Each returns if what it reports changes."
        ),
        changed_files=[path],
        metadata={"dismissed": sorted(dismissals)},
    )


# --- shelling out to opencode ----------------------------------------------


def _run_opencode(
    executable: str, args: Sequence[str], *, timeout: float = PROBE_TIMEOUT_SECONDS
) -> str | None:
    """One guarded ``opencode`` subcommand; ``None`` on any failure.

    The guards — stdin on ``/dev/null``, the child's own process group, a
    bounded wait, and no exception out — are :mod:`.probe`'s, which the adapter
    reaches for the same reason. What readiness wants from a probe is the line
    it printed or nothing at all, so this narrows the result to that.
    """
    return run_opencode(args, executable=executable, timeout=timeout).output


def _probe_version(executable: str) -> str | None:
    return _run_opencode(executable, ["--version"])


def _probe_database_path(
    executable: str, arm: Sequence[str] = DATABASE_PATH_ARGS
) -> str | None:
    return database_answer(_run_opencode(executable, list(arm)))


def _format_version(version: tuple[int, int, int]) -> str:
    return ".".join(str(part) for part in version)


def _same_database(reported: str, resolved: Path | None) -> bool:
    if resolved is None:
        return reported.strip() == ":memory:"
    candidate = expand_user(reported.strip())
    if candidate == resolved:
        return True
    try:
        return candidate.resolve() == resolved.resolve()
    except OSError:
        return False


# --- reading the surfaces ---------------------------------------------------


def _missing_owned_keys(config: Mapping[str, Any]) -> list[str]:
    missing: list[str] = []
    if opencode_config.openphysics_entry_of(dict(config)) is None:
        missing.append(f"mcp.{opencode_config.MCP_SERVER_KEY}")
    if not _string_entries(config.get("plugin")):
        missing.append("a plugin entry")
    return missing


def _plugin_entry_present(config: Mapping[str, Any], spec: Any) -> bool:
    """Whether this project's ``plugin`` array already registers ``spec``.

    Both sides are reduced to the spec string before they are compared, so the
    bare-string form and the ``[spec, options]`` pair are the same registration
    however each side spells it. Only the spec identifies a plugin — OpenCode
    dedupes local plugins on that string — so the options half, which carries
    how the shim is run rather than which shim it is, takes no part in the
    comparison.
    """
    wanted = _entry_spec(spec)
    return wanted is not None and wanted in _string_entries(config.get("plugin"))


def _stale_shim_entry(config: Mapping[str, Any], shim: Path) -> str | None:
    """A registered plugin entry that names *a* copy of the OpenPhysics shim
    other than this installation's — what an entry written by a previous install
    looks like after OpenPhysics moves."""
    for entry in _string_entries(config.get("plugin")):
        if opencode_config._tail_matches(entry, opencode_config.SHIM_TAIL_V1):
            return entry
    return None


def _string_entries(value: Any) -> list[str]:
    """OpenCode accepts a bare string or a list for ``instructions``/``plugin``,
    and a list entry may itself be a ``[spec, options]`` pair."""
    if isinstance(value, str):
        return [value]
    if not isinstance(value, (list, tuple)):
        return []
    return [spec for spec in (_entry_spec(item) for item in value) if spec is not None]


def _entry_spec(entry: Any) -> str | None:
    """The spec half of one ``instructions``/``plugin`` entry, whatever shape it
    arrives in: the string itself, or the first element of a ``[spec, options]``
    pair. Anything else names nothing."""
    if isinstance(entry, str):
        return entry
    if isinstance(entry, (list, tuple)) and entry and isinstance(entry[0], str):
        return entry[0]
    return None


def _defines_key(sibling: opencode_config.JsoncSiblingRead, key: str) -> bool:
    """Whether a read sibling defines ``key`` at the top level.

    Read off the parse, as OpenCode reads it, so a key nested inside another
    object is not taken for a top-level one, and a whole object written on one
    line answers like any other. A document that does not parse to an object
    falls back to a scan for the quoted key anywhere in its text: this row
    warns that a sibling file may override an owned key, and naming one it
    does not override is the safe side of that.
    """
    if isinstance(sibling.data, dict):
        return key in sibling.data
    return bool(re.search(rf"\"{re.escape(key)}\"\s*:", sibling.text or ""))


def _scan_skills(skills_dir: Path, *, unreadable: set[Path] | None = None) -> "_SkillScan":
    """The skill directories under ``skills_dir``, split by what could be read.

    A directory whose ``SKILL.md`` could not be inspected — it sits in a
    directory that cannot be searched — is *unverified*, not absent: the name
    is there, another account may read the file, and a name is all a
    duplicate-name race needs. Treating it as absent would delete the
    collision from the picture, which is the one thing the blocking row exists
    to prevent. A path at which nothing can be reached, a dangling link or a
    link loop, is absent: no process reads a skill through it.
    """
    stems: set[str] = set()
    unverified: set[str] = set()
    residual: set[str] = set()
    for entry in _dir_entries(skills_dir, unreadable=unreadable):
        kind = _harness_files.kind(entry, unreadable=unreadable).kind
        if kind == _UNREADABLE:
            # The entry itself could not be inspected — a link into a
            # directory that cannot be searched. The name is on disk, and a
            # name is all the race needs.
            unverified.add(entry.name)
            continue
        if kind != _DIRECTORY:
            continue
        marker = _harness_files.kind(entry / "SKILL.md", unreadable=unreadable).kind
        if marker == _UNREADABLE:
            unverified.add(entry.name)
        elif marker == _FILE:
            stems.add(entry.name)
        elif _is_openphysics_stem(entry.name):
            residual.add(entry.name)
    return _SkillScan(
        stems=frozenset(stems),
        unverified=frozenset(unverified),
        residual=frozenset(residual),
    )


@dataclass(frozen=True, slots=True)
class _SkillScan:
    """One skills tree as readiness could see it."""

    #: Directories confirmed to carry a ``SKILL.md``.
    stems: frozenset[str]
    #: Directories whose contents could not be read at all.
    unverified: frozenset[str]
    #: OpenPhysics-named directories carrying no ``SKILL.md`` — what the stale
    #: sweep leaves behind when a directory holds something it will not remove.
    #: OpenCode loads nothing from them, so they are not in :attr:`present`.
    residual: frozenset[str] = frozenset()

    @property
    def present(self) -> frozenset[str]:
        """Every name in the tree that OpenCode could load a skill from."""
        return self.stems | self.unverified


#: A tree that was not looked at (the kill switch is set), as against one that
#: was looked at and held nothing.
_EMPTY_SKILL_SCAN = _SkillScan(stems=frozenset(), unverified=frozenset())


def _previous_harness_artifacts(
    project_root: Path,
    *,
    unreadable: set[Path] | None = None,
    incoming: _retire.Incoming = _retire.OPENCODE_1,
) -> list[str]:
    """Marker-verified artifacts an earlier compose or configure left, as
    workspace-relative names.

    Usually another harness's, but not always: a guidance block orphaned in
    ``CLAUDE.md`` when an ``AGENTS.md`` appeared and moved the placement target
    is OpenCode's own prior compose, and the row says "an earlier compose or
    configure" rather than sending a reader hunting for a harness that was
    never involved.

    The ``.claude/skills`` tree is left out: OpenCode ingests it, so its own two
    findings — the name collision and the stale OpenPhysics copies — say what is
    wrong with it in terms of what OpenCode does with it. This finding covers
    what remains of what the retire pass into ``incoming`` would take: the
    managed blocks in the root guidance files, the Codex trees and the Claude
    Code agents OpenCode never reads, and the other harnesses' configuration
    entries, each named by its file.
    """
    claude_skills = Path(project_root) / ".claude" / "skills"
    names: list[str] = []
    seen: set[Path] = set()
    for artifact in _retire.retirable_artifacts(
        project_root, incoming=incoming, unreadable=unreadable
    ):
        # A per-skill listing would name forty-odd directories; the parent is
        # what a human acts on.
        location = (
            artifact.path.parent
            if artifact.kind in {"skill", "agent"}
            else artifact.path
        )
        if location == claude_skills or location in seen:
            continue
        seen.add(location)
        names.append(str(location.relative_to(project_root)))
    return names


def _has_unmanaged_content(path: Path) -> bool:
    """Whether a root guidance file carries anything of the user's own.

    OpenPhysics's managed blocks and the seeded USER RULES header are stripped;
    what is left is the user's, and it is what goes unread when the file is
    shadowed.
    """
    from ..root_guidance import USER_RULES_MARKER

    if not _is_file(path):
        return False
    text = _harness_files.read_text(path)
    if isinstance(text, _harness_files.Cannot):
        return False
    for candidate, (header, footer), _label in _managed_block_files(path.parent):
        if candidate != path:
            continue
        start = text.find(header)
        if start != -1:
            end = text.find(footer, start)
            if end != -1:
                text = text[:start] + text[end + len(footer) :]
    lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip()
        and line.strip() != USER_RULES_MARKER
        and not line.strip().startswith("<!--")
    ]
    return bool(lines)


def _content_fingerprint(path: Path) -> str:
    text = _harness_files.read_text(path)
    if isinstance(text, _harness_files.Cannot):
        return "unreadable"
    return stable_hash({"content": text})
