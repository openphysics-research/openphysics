"""The retire pass: the first step of every adapter's configure action.

At a provider switch and at project creation, the incoming harness's configure
action removes the marker-verified OpenPhysics artifacts the other harnesses'
adapters left inside the project before it writes anything of its own, so
leaving any harness retires what it left behind. The pass is parametrized by
the incoming harness — ``claude_code``, ``codex``, ``opencode1`` or
``opencode2`` — and takes, of every *other* harness:

- the ``openphysics-`` skill directories, and the bare ``openphysics`` one the
  main persona composes to, under ``.claude/skills``, ``.codex/skills``,
  ``.opencode/skill`` and ``.opencode/skills``, each holding exactly a
  ``SKILL.md`` whose frontmatter ``name`` is the directory;
- the agent files, by their ``openphysics-`` stem: the Codex agent TOMLs under
  ``.codex/agents``, ``.opencode/agent/openphysics-*.md``, and
  ``.claude/agents/openphysics-*.md`` whose frontmatter ``name`` also equals
  the stem;
- the managed blocks in the root guidance files, except the block the incoming
  harness's own adapter maintains (:func:`_guidance_rule`);
- the OpenPhysics configuration entries — an entry under an OpenPhysics key
  whose command line or specifier carries an OpenPhysics module marker, taken
  through the key-scoped read-modify-write that wrote it, so a moved install's
  entries go too and the file stays. The ``instructions`` entries of
  ``.opencode/opencode.json`` under ``.openphysics/generated/opencode/`` are
  ours by that path, and go when Claude Code or Codex comes in. The two
  ``.claude/settings.local.json`` strings carry no marker and go only in a pass
  that found a marker-verified ``.mcp.json`` entry to take, ahead of it, and
  the entry stays while they do, so a locked file on either side leaves
  nothing a later run cannot take. An ``openphysics``-named entry without
  the marker is the user's: it is left, and named in the result's message and
  its ``user_entries``.

A link is the file or directory it leads to: an artifact inside a linked
directory, and a block or an entry in a linked file, is taken as it would be in
place, and the link stays. A skill directory or agent file that is itself a
link is taken by removing the link, which leaves what it leads to. One file or
directory reached under two names is one: what the incoming harness keeps
under one name is not taken under the other (:func:`_own_entries`,
:func:`_block_files`), and two names of one artifact are one artifact.

What it never takes: a registration outside the project, such as the Codex
hooks in ``~/.codex/config.toml``; and anything under ``.openphysics/``.
That includes ``.openphysics/generated/opencode/transcripts/``: an existing
project can hold session exports there, and a switch leaves them in place.
"""

from __future__ import annotations

import json
import re
import shutil
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Literal, Sequence

from . import _harness_files
from ._harness_files import DIRECTORY as _DIRECTORY
from ._harness_files import FILE as _FILE
from ._regeneration_surface import AGENT_LOCATIONS, SKILL_LOCATIONS
from .base import SetupActionResult
from .root_guidance import (
    as_read,
    managed_block_bodies,
    managed_block_spans,
    rewrite_exact,
    without_spans,
)


#: The incoming harnesses the pass is parametrized by. OpenCode's two majors
#: differ in the root guidance file they read, so each is its own value.
CLAUDE_CODE = "claude_code"
CODEX = "codex"
OPENCODE_1 = "opencode1"
OPENCODE_2 = "opencode2"
Incoming = Literal["claude_code", "codex", "opencode1", "opencode2"]

#: The label the retire pass reports under inside a configure result.
RETIRE_STEP_ID = "retire_previous_harness"

_SKILL_PREFIX = "openphysics-"

#: The skill directory the main persona composes to: ours by its exact name,
#: never by a wider prefix, which would reach a user skill whose name merely
#: starts with the product's.
_MAIN_SKILL_STEM = "openphysics"

_FRONTMATTER_NAME_RE = re.compile(r"^name:\s*(?P<value>.+?)\s*$", re.MULTILINE)
_TOML_NAME_RE = re.compile(r"^name\s*=\s*\"(?P<value>[^\"]+)\"\s*$", re.MULTILINE)

#: The module the OpenPhysics MCP server runs: the marker an MCP entry's
#: command line carries.
_MCP_SERVER_MODULE = "openphysics.mcp.server"

#: Why the ``.mcp.json`` entry stays while the two strings that enable it in
#: ``.claude/settings.local.json`` could not be read or removed, as the result
#: names it under "Could not be removed".
_KEPT_BACK_REASON = (
    "kept until its enablement in .claude/settings.local.json can be read and removed"
)

#: Each harness's skill trees, in scan order: where its adapter writes them,
#: and ``.opencode/skills``, which OpenCode 2 also discovers and no adapter
#: writes.
_SKILL_TREES: tuple[tuple[str, tuple[str, str]], ...] = (
    *SKILL_LOCATIONS,
    ("opencode", (".opencode", "skills")),
)

#: Each harness's agent directory and file suffix, in scan order.
_AGENT_DIRS: tuple[tuple[str, tuple[str, str], str], ...] = AGENT_LOCATIONS


def _harness(incoming: Incoming) -> str:
    """The harness an incoming value belongs to: both OpenCode majors are one."""
    if incoming in (OPENCODE_1, OPENCODE_2):
        return "opencode"
    if incoming in (CLAUDE_CODE, CODEX):
        return incoming
    raise ValueError(f"Unknown incoming harness: {incoming!r}")


# --- the artifacts ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _GuidanceRule:
    """Which managed blocks the incoming harness keeps.

    ``target`` is the root guidance file whose guidance block the incoming
    adapter maintains (``None`` for Claude Code, which inlines no guidance and
    keeps its managed import block instead). A file is named by the first of
    its names (:func:`_block_files`), which is ``target`` wherever ``target``
    is one file with another name. In ``target`` the block carrying
    ``staged`` — the body the incoming adapter last staged — is kept; with no
    staging copy every guidance block there is, for the next compose to replace
    in place. A guidance block in any other file is taken, except the one in
    ``superseded`` carrying ``superseded_body``: the block an OpenCode 1 compose
    left in ``CLAUDE.md``, which the OpenCode 2 compose takes once ``AGENTS.md``
    carries the guidance, so a write that fails never leaves it in neither file.
    """

    target: Path | None
    staged: str | None
    keeps_import: bool = False
    superseded: Path | None = None
    superseded_body: str | None = None

    def keeps(self, path: Path, header: str, body: str) -> bool:
        from .root_guidance import MANAGED_GUIDANCE_HEADER

        if header != MANAGED_GUIDANCE_HEADER:
            return self.keeps_import
        if path == self.target:
            return self.staged is None or body.strip() == self.staged.strip()
        return (
            path == self.superseded
            and self.superseded_body is not None
            and body.strip() == self.superseded_body.strip()
        )


@dataclass(frozen=True, slots=True)
class RetirableArtifact:
    """One artifact the retire pass found.

    ``link`` is set on a skill directory or an agent file that was itself a
    link when the scan found it: it is taken by removing the link, which
    leaves what it leads to, and is described as one.

    ``guidance`` is set on a managed-block artifact: the rule the rewrite keeps
    blocks by. ``config`` is set on a configuration-entry artifact: which
    writer's file it is (``opencode``, ``mcp_json``, ``claude_hooks``,
    ``claude_local``, ``codex``).

    ``kept_back`` is set on the ``.mcp.json`` entry when the
    ``settings.local.json`` that may hold its two strings could not be read:
    the pass does not attempt it and names it as one it could not remove, and
    :func:`retirable_artifacts` leaves it out.
    """

    path: Path
    kind: str
    marker: str
    guidance: _GuidanceRule | None = None
    config: str | None = None
    kept_back: bool = False
    link: bool = False

    def describe(self, project_root: Path) -> str:
        name = _relative_name(self.path, project_root)
        if self.link:
            return f"{name} (a symlink; its target is left)"
        return f"{name} ({self.marker})"


def retirable_artifacts(
    project_root: Path,
    *,
    incoming: Incoming,
    unreadable: set[Path] | None = None,
) -> list[RetirableArtifact]:
    """Every marker-verified OpenPhysics artifact of a harness other than
    ``incoming`` in this workspace.

    Marker-verified means the artifact is both namespaced and self-identifying:
    an ``openphysics-`` skill directory, or the bare ``openphysics`` one, whose
    ``SKILL.md`` names itself and holds nothing else, an ``openphysics-`` agent
    file where its harness's adapter writes it, a managed block sitting between
    OpenPhysics's own markers inside a root guidance file the user also owns, or
    a configuration entry under an OpenPhysics key carrying an OpenPhysics
    module marker. Anything else in
    those locations is somebody else's and is left alone.

    A candidate is found through a link as in place. One that is, under any
    name, an entry the incoming harness keeps is none, and two names of one
    artifact are one artifact, under the first name the scan meets.

    A ``.mcp.json`` entry kept back while the ``settings.local.json`` beside it
    cannot be read is not returned: no pass takes it until that file can be
    read.
    """
    artifacts = _scan(Path(project_root), incoming, unreadable)[0]
    return [artifact for artifact in artifacts if not artifact.kept_back]


def _scan(
    root: Path, incoming: Incoming, unreadable: set[Path] | None
) -> tuple[list[RetirableArtifact], list[str]]:
    """The retirable artifacts, and the ``openphysics``-named configuration
    entries without the marker, which are the user's.

    The artifacts come in the order the result lists them: configuration
    entries first, then managed blocks, then agent files and skill
    directories. A message names only the first few, and a composition's
    dozens of skills would otherwise push the rewrites of the user's own
    files out of it.
    """
    own = _harness(incoming)
    kept = _own_entries(root, own)
    # Each entry the scan has listed: its directory, by what that leads to,
    # and its name. A directory reached under two names lists each entry
    # twice, and the entry is one artifact.
    listed: set[tuple[tuple[int, int], str]] = set()

    def first_listing(directory: Path, entry: Path) -> bool:
        parent = _harness_files.identity(directory)
        if parent is None:
            return True
        key = (parent, entry.name)
        if key in listed:
            return False
        listed.add(key)
        return True

    def kept_by_incoming(entry: Path) -> bool:
        leads_to = _harness_files.identity(entry)
        return leads_to is not None and leads_to in kept

    skills: list[RetirableArtifact] = []
    for harness, parts in _SKILL_TREES:
        if harness == own:
            continue
        directory = root.joinpath(*parts)
        for entry in _dir_entries(directory, unreadable=unreadable):
            if not _is_openphysics_skill_name(entry.name):
                continue
            if kept_by_incoming(entry):
                continue
            if not _is_openphysics_skill_dir(entry, unreadable=unreadable):
                continue
            if not first_listing(directory, entry):
                continue
            skills.append(
                RetirableArtifact(
                    path=entry,
                    kind="skill",
                    marker=f"SKILL.md frontmatter name: {entry.name}",
                    link=_harness_files.is_link(entry),
                )
            )
    agents: list[RetirableArtifact] = []
    for harness, parts, suffix in _AGENT_DIRS:
        if harness == own:
            continue
        directory = root.joinpath(*parts)
        for entry in _dir_entries(directory, unreadable=unreadable):
            if kept_by_incoming(entry):
                continue
            marker = _agent_marker(harness, entry, suffix, unreadable=unreadable)
            if marker is None:
                continue
            if not first_listing(directory, entry):
                continue
            agents.append(
                RetirableArtifact(
                    path=entry,
                    kind="agent",
                    marker=marker,
                    link=_harness_files.is_link(entry),
                )
            )
    rule = _guidance_rule(root, incoming)
    blocks: list[RetirableArtifact] = []
    for path, labels in _retirable_blocks(root, rule, unreadable=unreadable):
        blocks.append(
            RetirableArtifact(
                path=path,
                kind="managed_block",
                # One artifact per file, however many of our blocks it carries:
                # they come out in one rewrite, so reporting them one by one
                # would claim removals the pass did not make separately.
                marker=_block_tally(labels),
                guidance=rule,
            )
        )
    config_found, user_entries = _config_artifacts(root, own, unreadable)
    return [*config_found, *blocks, *agents, *skills], user_entries


def _own_entries(root: Path, own: str) -> set[tuple[int, int]]:
    """What every entry of the incoming harness's own skill and agent
    directories leads to, the person's own entries among them.

    A candidate that leads to one of them is that entry under another name,
    and is not taken: through a link in either direction, a linked directory
    or a hard link, it is what the incoming harness keeps. A directory that
    cannot be read contributes nothing, and is not recorded as unexamined.
    """
    directories = [parts for harness, parts in _SKILL_TREES if harness == own]
    directories += [parts for harness, parts, _suffix in _AGENT_DIRS if harness == own]
    kept: set[tuple[int, int]] = set()
    for parts in directories:
        for entry in _dir_entries(root.joinpath(*parts)):
            leads_to = _harness_files.identity(entry)
            if leads_to is not None:
                kept.add(leads_to)
    return kept


def _agent_marker(
    harness: str, entry: Path, suffix: str, *, unreadable: set[Path] | None
) -> str | None:
    """What verifies an agent file as ours, or ``None`` when it is not.

    Agent files are verified by their namespace — the ``openphysics-`` stem in
    the directory the harness's adapter writes them to, which is how each
    adapter's own stale sweep recognizes them — and a Claude Code agent also by
    a frontmatter ``name`` equal to its stem.
    """
    if not (entry.name.startswith(_SKILL_PREFIX) and entry.name.endswith(suffix)):
        return None
    if not _is_file(entry, unreadable=unreadable):
        return None
    stem = entry.name[: -len(suffix)]
    if harness == "claude_code":
        if _frontmatter_name(entry) != stem:
            return None
        return f"frontmatter name: {stem}"
    if harness == "codex" and _toml_name(entry) == stem:
        return f'TOML name = "{stem}"'
    return f"file stem: {stem}"


# --- managed blocks ---------------------------------------------------------


def _guidance_rule(root: Path, incoming: Incoming) -> _GuidanceRule:
    """The managed blocks the incoming harness keeps, per its root guidance
    file and staging copy.

    Claude Code reads ``CLAUDE.md`` through its managed import block, which it
    keeps; it maintains no guidance block, so every one is a previous
    harness's. Codex maintains the guidance block in ``AGENTS.md``; OpenCode 1
    the one in its placement target (``AGENTS.md``, else ``CLAUDE.md``);
    OpenCode 2 the one in ``AGENTS.md``, and it leaves the block an OpenCode 1
    compose staged in ``CLAUDE.md`` for its own compose to take.
    """
    if incoming == CLAUDE_CODE:
        return _GuidanceRule(target=None, staged=None, keeps_import=True)
    staged = _staged_root_guidance_body(root, incoming=incoming)
    if incoming == CODEX:
        return _GuidanceRule(target=root / "AGENTS.md", staged=staged)
    if incoming == OPENCODE_1:
        from .opencode.render import root_guidance_target

        return _GuidanceRule(target=root_guidance_target(root), staged=staged)
    from .opencode.v2.render import SUPERSEDED_GUIDANCE_NAME
    from .opencode.v2.render import root_guidance_target as v2_root_guidance_target

    return _GuidanceRule(
        target=v2_root_guidance_target(root),
        staged=staged,
        superseded=root / SUPERSEDED_GUIDANCE_NAME,
        superseded_body=staged,
    )


def _staging_path(project_root: Path, *, incoming: Incoming) -> Path | None:
    """Where the incoming adapter stages the guidance block's body; ``None``
    for Claude Code, which stages no block body."""
    from openphysics.project import ProjectPaths

    generated = ProjectPaths(project_root).generated_dir
    if incoming == CODEX:
        return generated / "codex" / "AGENTS.md"
    if incoming in (OPENCODE_1, OPENCODE_2):
        from .opencode.render import ROOT_GUIDANCE_FILE_NAME

        return generated / "opencode" / ROOT_GUIDANCE_FILE_NAME
    return None


def _staged_root_guidance_body(project_root: Path, *, incoming: Incoming) -> str | None:
    """The block body the incoming adapter's last compose staged, or ``None``.

    It is the only thing that tells a live managed block from a stale one: both
    sit between the same markers, and either could be first in its file.
    """
    staging = _staging_path(project_root, incoming=incoming)
    if staging is None:
        return None
    body = _harness_files.read_text(staging)
    return None if isinstance(body, _harness_files.Cannot) else body


def _retirable_blocks(
    project_root: Path,
    rule: _GuidanceRule,
    *,
    unreadable: set[Path] | None = None,
) -> list[tuple[Path, list[str]]]:
    """Per root guidance file: the label of every block the retire pass may take.

    A block is judged by its content, not its position. In the incoming
    harness's own file every well-formed block is a candidate except one
    carrying the body that harness last staged — that one is the guidance it
    reads, wherever in the file it sits, and taking it would delete what the
    running session is using. A stale copy ahead of it is a candidate like any
    other, which is the whole point of keying on content: file order says
    nothing about which block is live.
    """
    per_file: dict[Path, list[str]] = {}
    for path, pairs in _block_files(project_root):
        if not _is_file(path, unreadable=unreadable):
            continue
        text = _read_file_text(path, unreadable)
        if text is None:
            continue
        for (header, footer), label in pairs:
            for body in managed_block_bodies(text, header, footer):
                if rule.keeps(path, header, body):
                    continue
                per_file.setdefault(path, []).append(label)
    return list(per_file.items())


def _block_tally(labels: Sequence[str]) -> str:
    """``["a", "a", "b"]`` as ``"2 as, b"`` — what a file's blocks amount to.

    The retire result and its preview both phrase a file this way, so the count
    a person is asked to consent to is the count that is taken.
    """
    tally: dict[str, int] = {}
    for label in labels:
        tally[label] = tally.get(label, 0) + 1
    return ", ".join(
        label if count == 1 else f"{count} {label}s" for label, count in tally.items()
    )


def _managed_block_files(
    project_root: Path,
) -> list[tuple[Path, tuple[str, str], str]]:
    """The root guidance files that can carry an OpenPhysics managed block, with
    the marker pair each uses.

    The markers are imported from where they are written, so the retire pass
    and the writers cannot drift apart. ``CLAUDE.md`` appears twice: Claude Code
    writes its managed *import* block there, and the OpenCode adapter writes the
    managed *guidance* block there whenever that is the file OpenCode reads. Both
    can sit in one file, and each is taken on its own markers.
    """
    from .claude_code.setup_actions import (
        _OPENPHYSICS_IMPORT_BLOCK_FOOTER,
        _OPENPHYSICS_IMPORT_BLOCK_HEADER,
    )
    from .root_guidance import MANAGED_GUIDANCE_FOOTER, MANAGED_GUIDANCE_HEADER

    guidance = (MANAGED_GUIDANCE_HEADER, MANAGED_GUIDANCE_FOOTER)
    return [
        (
            project_root / "AGENTS.md",
            guidance,
            "OpenPhysics managed guidance block",
        ),
        (
            project_root / "CLAUDE.md",
            guidance,
            "OpenPhysics managed guidance block",
        ),
        (
            project_root / "CLAUDE.md",
            (_OPENPHYSICS_IMPORT_BLOCK_HEADER, _OPENPHYSICS_IMPORT_BLOCK_FOOTER),
            "OpenPhysics managed import block",
        ),
    ]


def _block_files(
    project_root: Path,
) -> list[tuple[Path, list[tuple[tuple[str, str], str]]]]:
    """The root guidance files of :func:`_managed_block_files`, one per file
    or directory they lead to, each under the first of its names with every
    marker pair its names carry, once.

    Where ``AGENTS.md`` and ``CLAUDE.md`` are one file — a link either way, a
    chain, a hard link — it is one file here, so every block in it is judged
    once and taken in one rewrite.
    """
    files: list[tuple[Path, list[tuple[tuple[str, str], str]]]] = []
    for path, markers, label in _managed_block_files(project_root):
        for named, pairs in files:
            if path == named or _harness_files.same_file(path, named):
                if all(pair != markers for pair, _label in pairs):
                    pairs.append((markers, label))
                break
        else:
            files.append((path, [(markers, label)]))
    return files


def _remove_managed_block(path: Path, rule: _GuidanceRule) -> list[str]:
    """Cut OpenPhysics's managed blocks out of a root guidance file, keeping
    every other byte. Returns the label of each block removed, marker pair by
    marker pair in the order :func:`_retirable_blocks` lists them, so the
    result names a file's blocks as its preview does; ``[]`` for a file it
    cannot read. Raises the ``OSError`` of a write it
    cannot make.

    Every well-formed occurrence of every marker pair goes, whatever its
    position, except the blocks ``rule`` keeps, which are left exactly where
    they sit; ``rule`` is given each body as ``read_text`` reads it, so a
    block whose line endings an editor changed is judged as the block it is.
    An orphaned header, one whose footer never arrives, is prose here as it is
    everywhere else and is left alone. The marker pairs are those of every
    name of the file (:func:`_block_files`).

    The file is read with its line endings as it has them and replaced only
    while it still holds what was read, once more from a fresh read where it
    changed meanwhile (:func:`.root_guidance.rewrite_exact`).
    """
    pairs = next((pairs for named, pairs in _block_files(path.parent) if path == named), [])
    labels: list[str] = []
    asked: list[bool] = []

    def edit(text: str | None) -> str | None:
        asked.append(True)
        labels.clear()
        if text is None:
            return None
        spans: list[tuple[int, int, str]] = []
        for (header, footer), label in pairs:
            for start, end in managed_block_spans(text, header, footer):
                body = as_read(text[start + len(header) : end - len(footer)]).strip("\n")
                if rule.keeps(path, header, body):
                    continue
                spans.append((start, end, label))
        if not spans:
            return None
        labels.extend(label for _start, _end, label in spans)
        # The block's own span goes, and with it the one line ending that
        # terminates it; every other byte stays where it was. Whitespace around
        # the block is not renormalized here for the same reason the writer
        # does not renormalize it — what surrounds the block is the user's — so
        # the paragraphs on either side of a removed block stay two paragraphs.
        return without_spans(text, [(start, end) for start, end, _label in spans])

    cannot = rewrite_exact(path, edit)
    if cannot is not None:
        if not asked:
            # A file it cannot read: nothing it can see to take.
            return []
        raise cannot.as_oserror()
    return list(labels)


# --- configuration entries --------------------------------------------------


def _carries_server_module(entry: Any) -> bool:
    """Whether an MCP entry's command line runs the OpenPhysics server module.

    The marker is read from the command line as a whole: ``.mcp.json`` and the
    Codex TOML carry the interpreter in ``command`` and the module in
    ``args``.
    """
    if not isinstance(entry, dict):
        return False
    tokens: list[Any] = []
    command = entry.get("command")
    if isinstance(command, str):
        tokens.extend(command.split())
    elif isinstance(command, list):
        tokens.extend(command)
    args = entry.get("args")
    if isinstance(args, list):
        tokens.extend(args)
    return _MCP_SERVER_MODULE in tokens


def _read_text(path: Path, unreadable: set[Path] | None) -> str | None:
    """A config file's text; ``None`` when it is absent or cannot be read,
    recording one that is there and unreadable."""
    if not _is_file(path, unreadable=unreadable):
        return None
    return _read_file_text(path, unreadable)


def _read_file_text(path: Path, unreadable: set[Path] | None) -> str | None:
    """The text of a file the pass reads; ``None`` when it cannot be read.

    Only a read the operating system refused is recorded in ``unreadable``,
    to be named as a path the pass had no permission to read: a file that is
    not UTF-8, is not a regular file or is larger than 16 MiB verifies
    nothing, and is not named.
    """
    text = _harness_files.read_text(path)
    if not isinstance(text, _harness_files.Cannot):
        return text
    if text.kind == _harness_files.REFUSED and unreadable is not None:
        unreadable.add(path)
    return None


def _read_json(path: Path, unreadable: set[Path] | None) -> Any:
    """A JSON config file's parsed value; ``None`` when there is none to read.

    A file that does not parse verifies nothing, so it contributes no artifact;
    the writers refuse it the same way. That includes input the parser gives up
    on: an integer past the conversion limit, or nesting past the recursion
    limit.
    """
    text = _read_text(path, unreadable)
    if text is None:
        return None
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def _config_artifacts(
    root: Path, own: str, unreadable: set[Path] | None
) -> tuple[list[RetirableArtifact], list[str]]:
    """The OpenPhysics configuration entries of the harnesses other than
    ``own``, one artifact per file, and the user's ``openphysics``-named
    entries without the marker."""
    found: list[RetirableArtifact] = []
    user: list[str] = []

    def add(
        path: Path, marker: str, config: str, *, kept_back: bool = False
    ) -> RetirableArtifact:
        artifact = RetirableArtifact(
            path=path,
            kind="config_entry",
            marker=marker,
            config=config,
            kept_back=kept_back,
        )
        found.append(artifact)
        return artifact

    if own != "opencode":
        from .opencode import config as opencode_config
        from .opencode_paths import project_opencode_config_path

        path = project_opencode_config_path(root)
        text = _read_text(path, unreadable)
        if text is not None:
            try:
                source = opencode_config.read_opencode_config_source(path)
            except (opencode_config.OpenCodeConfigError, ValueError, RecursionError):
                source = None
            if source is not None:
                data = source.data
                # Both majors' entries, and the ``instructions`` entries neither
                # major's writer keeps: what the rewrite below takes, named the
                # way it is taken.
                names = [
                    *opencode_config.openphysics_entry_names(data, major=1),
                    *opencode_config.openphysics_entry_names(
                        data, major=2, instructions=True
                    ),
                ]
                if names:
                    add(path, ", ".join(names), "opencode")
                key = opencode_config.MCP_SERVER_KEY
                mcp = data.get("mcp")
                if isinstance(mcp, dict):
                    if key in mcp and not _carries_server_module(mcp[key]):
                        user.append(f"{_relative_name(path, root)} (mcp.{key})")
                    servers = mcp.get("servers")
                    if (
                        isinstance(servers, dict)
                        and key in servers
                        and not _carries_server_module(servers[key])
                    ):
                        user.append(f"{_relative_name(path, root)} (mcp.servers.{key})")

    if own != "claude_code":
        from .claude_code import hooks_settings as claude_hooks
        from .claude_code import setup_actions as claude_setup

        mcp_json_path = claude_setup.mcp_json_path(root)
        key = claude_setup.MCP_JSON_SERVER_KEY
        config = _read_json(mcp_json_path, unreadable)
        servers = config.get("mcpServers") if isinstance(config, dict) else None
        ours = False
        if isinstance(servers, dict) and key in servers:
            if _carries_server_module(servers[key]):
                ours = True
            else:
                user.append(f"{_relative_name(mcp_json_path, root)} (mcpServers.{key})")

        # Neither string carries a marker: they are the enablement and the
        # tool approval of a server, so they go only in a pass that found the
        # marker-verified server entry they enable to take, and ahead of it —
        # the entry is what lists them again in a run after a failed removal.
        # A strings file that could not be read keeps the entry back too: the
        # strings it may hold are listed only beside the entry, in a later run
        # that can read it. The entry is still listed, kept back, so the result
        # names it as one it could not remove.
        local_unread = False
        if ours:
            path = claude_setup.settings_local_path(root)
            local_unreadable: set[Path] = set()
            names = claude_setup.settings_local_entries(_read_json(path, local_unreadable))
            if unreadable is not None:
                unreadable.update(local_unreadable)
            local_unread = bool(local_unreadable)
            if names:
                add(path, ", ".join(names), "claude_local")
        if ours:
            add(mcp_json_path, f"mcpServers.{key}", "mcp_json", kept_back=local_unread)

        path = claude_hooks.hooks_settings_path(root)
        events = claude_hooks.openphysics_hook_events(_read_json(path, unreadable))
        if events:
            add(path, ", ".join(f"hooks.{event}" for event in events), "claude_hooks")

    if own != "codex":
        from .codex_paths import project_codex_config_path

        path = project_codex_config_path(root)
        table = _codex_mcp_table(_parse_toml(path, unreadable))
        if table is not None:
            if _carries_server_module(table):
                add(path, "[mcp_servers.openphysics]", "codex")
            else:
                user.append(f"{_relative_name(path, root)} ([mcp_servers.openphysics])")

    return found, user


def _parse_toml(path: Path, unreadable: set[Path] | None) -> dict[str, Any] | None:
    """A Codex config parsed through the Codex TOML editor's guarded read;
    ``None`` when it is absent, or the read refuses it (it does not parse, is
    not UTF-8, or passes the editor's size or key bounds), recording one that
    is there and cannot be read."""
    from . import codex_toml

    if not _is_file(path, unreadable=unreadable):
        return None
    try:
        return codex_toml.read_toml_file(path)
    except codex_toml.CodexTomlRefused as refusal:
        if refusal.reason == "unreadable" and unreadable is not None:
            unreadable.add(path)
        return None


def _codex_mcp_table(parsed: dict[str, Any] | None) -> Any:
    """The ``mcp_servers.openphysics`` value of a parsed Codex config, or
    ``None`` when there is none to read."""
    servers = parsed.get("mcp_servers") if parsed is not None else None
    if not isinstance(servers, dict) or "openphysics" not in servers:
        return None
    return servers["openphysics"]


def _remove_config_entries(artifact: RetirableArtifact, root: Path) -> bool:
    """Take the OpenPhysics entries out of one config file through its writer's
    key-scoped rewrite; return whether anything was taken.

    A file the writer refuses — one that no longer parses, or an
    ``opencode.json`` that uses JSONC and that OpenPhysics could not take its
    own entries out of, the editor refusing the change or the write the file —
    is refused here too and nothing is taken, and a rewrite that leaves the
    file's bytes as they were took nothing. Raises ``OSError`` from the read or
    the write.
    """
    from openphysics.errors import OpenPhysicsError

    from .opencode.config import OpenCodeConfigError

    before = _read_file_bytes(artifact.path)
    try:
        taken = _rewrite_config(artifact, root)
    except (OpenPhysicsError, OpenCodeConfigError, ValueError, RecursionError):
        return False
    return taken and _read_file_bytes(artifact.path) != before


def _read_file_bytes(path: Path) -> bytes:
    """A config file's bytes; raises the ``OSError`` of a file it cannot read."""
    data = _harness_files.read_bytes(path)
    if isinstance(data, _harness_files.Cannot):
        raise data.as_oserror()
    return data


def _rewrite_config(artifact: RetirableArtifact, root: Path) -> bool:
    path = artifact.path
    if artifact.config == "opencode":
        from .opencode import config as opencode_config

        def strip(data: dict[str, Any]) -> dict[str, Any]:
            stripped = opencode_config.strip_openphysics_entries(data, major=1)
            return opencode_config.strip_openphysics_entries(
                stripped, major=2, instructions=True
            )

        for attempt in range(2):
            # The file's text as it is on disk, so that the bytes the rewrite
            # is planned from are the ones the safe write compares the file
            # with.
            text = opencode_config.read_opencode_config_text(path)
            source = opencode_config.parse_opencode_config_text(path, text)
            if source.is_jsonc:
                # Edited in place, comments and layout kept, through the
                # editor and the atomic write the writers use; a refusal
                # raises.
                return opencode_config.rewrite_in_place(path, strip)
            stripped = strip(source.data)
            if stripped == source.data:
                return False
            # Bytes, as the writer writes them: no newline translation;
            # through the safe write, only while the file holds what was
            # read, and once more from a fresh read where it changed.
            cannot = _harness_files.replace_bytes(
                path,
                opencode_config.render_opencode_config(stripped).encode("utf-8"),
                expected=text.encode("utf-8"),
            )
            if cannot is None:
                return True
            if cannot.kind != _harness_files.CHANGED or attempt:
                raise cannot.as_oserror()
        raise AssertionError("unreachable")
    if artifact.config == "mcp_json":
        from .claude_code import setup_actions as claude_setup

        return claude_setup.remove_mcp_json_server(root, is_ours=_carries_server_module)
    if artifact.config == "claude_hooks":
        from .claude_code import hooks_settings as claude_hooks

        return bool(claude_hooks.remove_openphysics_hook_entries(root))
    if artifact.config == "claude_local":
        from .claude_code import setup_actions as claude_setup

        return bool(claude_setup.remove_settings_local_entries(root))
    if artifact.config == "codex":
        from . import codex_toml

        # The entry is verified by its parse, then removed through the Codex
        # TOML editor, which changes only the entry's own statements and the
        # blank lines beside them and writes only text that reads back as the
        # file without it; a refusal raises.
        if not _carries_server_module(_codex_mcp_table(_parse_toml(path, None))):
            return False
        wrote, _text = codex_toml.apply(path, codex_toml.bind(codex_toml.remove_mcp_entry))
        return wrote
    return False


# --- the pass ---------------------------------------------------------------


def retire_previous_harness(project_root: Path, *, incoming: Incoming) -> SetupActionResult:
    """Remove the marker-verified OpenPhysics artifacts the harnesses other than
    ``incoming`` left in this project.

    The first step of every configure action, never offered on its own. Never
    raises: an unreadable directory is named as one this pass could not
    examine, and a removal that fails is named as one it could not take. What
    the message reports as taken is exactly what was taken. A skill directory
    or agent file that is itself a link is taken by removing the link, and
    what it leads to is left as it stands.
    """
    root = Path(project_root)
    unreadable: set[Path] = set()
    artifacts, user_entries = _scan(root, incoming, unreadable)
    unexamined = sorted(_relative_name(path, root) for path in unreadable)

    def _tail() -> str:
        clauses = []
        if unexamined:
            clauses.append(
                f"Could not be examined: {_join(unexamined)} — no read permission."
            )
        if user_entries:
            clauses.append(
                "Left in place as yours, since they carry no OpenPhysics module "
                f"marker: {_join(user_entries)}."
            )
        return (" " + " ".join(clauses)) if clauses else ""

    if not artifacts:
        return SetupActionResult(
            action_id=RETIRE_STEP_ID,
            message=(
                "No marker-verified OpenPhysics artifacts of an earlier compose or "
                "configure are available to retire in this workspace." + _tail()
            ),
            metadata={
                "artifacts": [],
                "failed": [],
                "unexamined": unexamined,
                "user_entries": user_entries,
            },
        )

    changed: list[Path] = []
    removed: list[str] = []
    failed: list[str] = []
    local_strings_left = False
    for artifact in artifacts:
        name = _relative_name(artifact.path, root)
        if artifact.kind == "managed_block":
            # Reported from what the rewrite took, not from what the scan saw:
            # the count a person is told is the count that happened.
            assert artifact.guidance is not None
            try:
                taken = _remove_managed_block(artifact.path, artifact.guidance)
            except OSError as exc:
                failed.append(f"{name} ({exc.strerror or exc})")
                continue
            if taken:
                changed.append(artifact.path)
                removed.append(f"{name} ({_block_tally(taken)})")
            else:
                failed.append(f"{name} (the managed block could not be rewritten)")
            continue
        if artifact.kind == "config_entry":
            if artifact.config == "mcp_json" and (local_strings_left or artifact.kept_back):
                # The strings it enables are still there, or could not be read:
                # the entry stays, so the next run lists both again.
                failed.append(f"{name} ({artifact.marker}; {_KEPT_BACK_REASON})")
                continue
            try:
                taken_entry = _remove_config_entries(artifact, root)
            except OSError as exc:
                failed.append(f"{name} ({exc.strerror or exc})")
                local_strings_left |= artifact.config == "claude_local"
                continue
            if not taken_entry:
                failed.append(f"{name} (the entry could not be rewritten)")
                local_strings_left |= artifact.config == "claude_local"
                continue
            changed.append(artifact.path)
            removed.append(f"{name} ({artifact.marker})")
            continue
        # A skill directory or an agent file. Whether it is a link is asked
        # first, so that a link whose target the pass has already taken is
        # removed as the link it is.
        try:
            if _harness_files.is_link(artifact.path):
                error = _harness_files.remove_link(artifact.path)
                if error is not None:
                    raise error
            else:
                found = _harness_files.kind(artifact.path)
                if found.error is not None:
                    raise found.error
                if found.is_dir:
                    shutil.rmtree(artifact.path)
                else:
                    artifact.path.unlink()
        except OSError as exc:
            failed.append(f"{name} ({exc.strerror or exc})")
            continue
        changed.append(artifact.path)
        removed.append(artifact.describe(root))

    if removed:
        message = (
            f"Retired {len(removed)} OpenPhysics artifact(s) an earlier compose or "
            f"configure left: {_join(removed)}. User content around a managed block is "
            "untouched, and an unmarked file in those locations was left in place."
        )
    else:
        message = (
            "Nothing was retired: none of the marker-verified artifacts could be "
            "removed."
        )
    if failed:
        message += f" Could not be removed: {_join(failed)}."
    return SetupActionResult(
        action_id=RETIRE_STEP_ID,
        message=message + _tail(),
        changed_files=changed,
        metadata={
            "artifacts": removed,
            "failed": failed,
            "unexamined": unexamined,
            "user_entries": user_entries,
        },
    )


def retire_report(retired: SetupActionResult) -> tuple[str, dict[str, Any]]:
    """The clause a configure result appends for the retire pass, and the
    metadata it carries, the same for every adapter.

    The clause is empty when the pass found nothing to report: no artifact
    taken, failed or unexamined, and no entry of the user's left in place.
    """
    metadata = {
        "retired": retired.metadata.get("artifacts", []),
        "retire_failed": retired.metadata.get("failed", []),
        "unexamined": retired.metadata.get("unexamined", []),
        "retire_user_entries": retired.metadata.get("user_entries", []),
    }
    clause = (
        f" {retired.message}" if retired.metadata.get("artifacts") or
        retired.metadata.get("failed") or
        retired.metadata.get("unexamined") or
        retired.metadata.get("user_entries") else ""
    )
    return clause, metadata


@contextmanager
def carrying_retire_clause(clause: str) -> Iterator[None]:
    """Run a configure action's own writes after the retire pass, so a failure
    they raise says what the pass already took.

    The failure keeps its exception type, and its message gains ``clause`` —
    :func:`retire_report`'s — so the refusal a person reads names what left
    the workspace before it. With an empty clause the failure passes through
    as it was.
    """
    try:
        yield
    except Exception as exc:
        if not clause:
            raise
        carried = _with_clause(exc, clause)
        if carried is exc:
            raise
        raise carried from exc


def _with_clause(exc: Exception, clause: str) -> Exception:
    """``exc`` with ``clause`` appended to its message, as the same type."""
    if isinstance(exc, (UnicodeDecodeError, UnicodeEncodeError, UnicodeTranslateError)):
        # Their message is built from their fields and ends with the reason.
        exc.reason = f"{exc.reason}{clause}"
        return exc
    message = f"{exc}{clause}"
    try:
        carried = type(exc)(message)
    except Exception:
        carried = None
    if carried is None or str(carried) != message:
        exc.args = (message,)
        return exc
    if isinstance(exc, OSError) and isinstance(carried, OSError):
        carried.errno = exc.errno
    return carried


def _relative_name(path: Path, project_root: Path) -> str:
    try:
        return str(path.relative_to(project_root))
    except ValueError:
        return str(path)


# --- reading the workspace --------------------------------------------------


def _dir_entries(directory: Path, *, unreadable: set[Path] | None = None) -> list[Path]:
    """The children of ``directory``, sorted; ``[]`` when there are none to read.

    A directory that is absent, is a broken symlink, or is not a directory at
    all contributes nothing and is not a fault. One that exists and cannot be
    listed — no read or execute permission — is recorded in ``unreadable`` so a
    row can name it: reporting "nothing is rendered there" would be a false
    statement, and raising would cost every other row in the envelope.
    """
    try:
        return sorted(directory.iterdir())
    except FileNotFoundError:
        return []
    except NotADirectoryError:
        return []
    except (OSError, ValueError):
        if unreadable is not None:
            unreadable.add(directory)
        return []


def _is_file(path: Path, *, unreadable: set[Path] | None = None) -> bool:
    """Whether ``path`` is a regular file, by the harness-file module's answer
    to what a path is (:func:`._harness_files.kind`), which tells "nothing
    here" from "cannot tell".

    What cannot be inspected is not a file here; passing ``unreadable`` is how
    a caller gets it named rather than silently missed.
    """
    return _harness_files.kind(path, unreadable=unreadable).kind == _FILE


def _is_dir(path: Path, *, unreadable: set[Path] | None = None) -> bool:
    """Whether ``path`` is a directory. See :func:`_is_file`."""
    return _harness_files.kind(path, unreadable=unreadable).kind == _DIRECTORY


def _is_openphysics_skill_name(name: str) -> bool:
    """Whether a skill directory's name is one of ours: ``openphysics-``
    namespaced, or exactly the main persona's ``openphysics``."""
    return name == _MAIN_SKILL_STEM or name.startswith(_SKILL_PREFIX)


def _is_openphysics_skill_dir(entry: Path, *, unreadable: set[Path] | None = None) -> bool:
    """Whether a skill directory is one OpenPhysics wrote: named ``openphysics-``
    or exactly ``openphysics``, holding exactly a ``SKILL.md``, whose
    frontmatter ``name`` is the directory.

    A directory that cannot be listed is not verified, so it is not ours to
    remove.
    """
    if not _is_openphysics_skill_name(entry.name):
        return False
    if not _is_dir(entry, unreadable=unreadable):
        # Includes what could not be read: unverifiable is not ours to remove,
        # and the probe records it so a row still names it.
        return False
    contents = [child.name for child in _dir_entries(entry, unreadable=unreadable)]
    if contents != ["SKILL.md"]:
        return False
    if not _is_file(entry / "SKILL.md", unreadable=unreadable):
        return False
    return _frontmatter_name(entry / "SKILL.md") == entry.name


def _frontmatter_name(path: Path) -> str | None:
    text = _harness_files.read_text(path)
    if isinstance(text, _harness_files.Cannot):
        return None
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    if end == -1:
        return None
    match = _FRONTMATTER_NAME_RE.search(text[3:end])
    if match is None:
        return None
    return match.group("value").strip().strip("\"'")


def _toml_name(path: Path) -> str | None:
    text = _harness_files.read_text(path)
    if isinstance(text, _harness_files.Cannot):
        return None
    match = _TOML_NAME_RE.search(text)
    return match.group("value") if match is not None else None


#: How many names a readiness message enumerates before it counts the rest. A
#: composition renders dozens of skills, and a row that lists all of them is a
#: wall of text rather than a finding.
_LISTING_LIMIT = 5


def _join(items: Iterable[str], *, limit: int | None = _LISTING_LIMIT) -> str:
    values = list(items)
    if not values:
        return ""
    if limit is not None and len(values) > limit:
        return ", ".join(values[:limit]) + f" and {len(values) - limit} more"
    if len(values) == 1:
        return values[0]
    return ", ".join(values[:-1]) + " and " + values[-1]


__all__ = [
    "CLAUDE_CODE",
    "CODEX",
    "Incoming",
    "OPENCODE_1",
    "OPENCODE_2",
    "RETIRE_STEP_ID",
    "RetirableArtifact",
    "carrying_retire_clause",
    "retirable_artifacts",
    "retire_previous_harness",
    "retire_report",
]
