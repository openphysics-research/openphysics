"""Where the adapters write, and the paths a regeneration can write or remove.

The tables name each harness's skill location, agent location, the config
file a compose edits and the root guidance files it writes, as the adapters
write them; the retire pass reads the tables of the skill and agent
locations (:mod:`._retire`). :func:`regeneration_surface` answers, for a
project and the harnesses a regeneration renders, every path that
regeneration can write or remove there, which is what ``openphysics upgrade``
snapshots, restores and copies under ``--backup``:

- under ``.openphysics/generated``, each harness's directory, walked whole
  (skipping its ``transcripts`` directory, where existing projects can hold session exports);
- under ``.openphysics/agents``, each harness's directory, walked the same
  way;
- in each harness's skill location, the ``openphysics`` and
  ``openphysics-*`` directories with their direct children and no deeper,
  and, in Claude Code's and Codex's, the flat ``openphysics-*.md`` files
  their sweeps remove;
- in each harness's agent location, the ``openphysics-*`` files of the
  adapter's suffix;
- the config files each harness's compose edits (``.mcp.json``, ``.claude/settings.json``,
  ``.codex/config.toml``, ``.opencode/opencode.json``);
- the root guidance files each harness's compose writes: ``CLAUDE.md`` for
  Claude Code, ``AGENTS.md`` for Codex, and both for OpenCode, which writes
  whichever of the two its major reads and takes a superseded block out of
  the other;
- whichever the harnesses, the ``main_agent*.md`` files under
  ``.openphysics/generated``.

A skill or agent location that is a link is read through the link. A skill
entry that is itself a link is a path of the surface, and contributes its
``SKILL.md`` alone, which is all a regeneration touches there: nothing else
reached through it is listed. A link at a harness's generated or agent root
is listed with the directory contents reached through it. Links to directories
within that walk are listed by themselves. Every name is listed: a file reached
under two names, through a linked location, is listed under both.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import _harness_files

#: The harnesses whose adapters write into a project.
HARNESSES: tuple[str, ...] = ("claude_code", "codex", "opencode")

#: Each harness's skill location, where its adapter writes the skill
#: directories, in the retire pass's scan order.
SKILL_LOCATIONS: tuple[tuple[str, tuple[str, str]], ...] = (
    ("claude_code", (".claude", "skills")),
    ("codex", (".codex", "skills")),
    ("opencode", (".opencode", "skill")),
)

#: Each harness's agent location and the suffix of the agent files its adapter
#: writes there, in the retire pass's scan order.
AGENT_LOCATIONS: tuple[tuple[str, tuple[str, str], str], ...] = (
    ("codex", (".codex", "agents"), ".toml"),
    ("opencode", (".opencode", "agent"), ".md"),
    ("claude_code", (".claude", "agents"), ".md"),
)

#: The config file each harness's compose edits.
COMPOSE_CONFIG_FILES: tuple[tuple[str, tuple[str, str]], ...] = (
    ("claude_code", (".claude", "settings.json")),
    ("codex", (".codex", "config.toml")),
    ("opencode", (".opencode", "opencode.json")),
)

#: The harnesses whose sweep removes the flat ``openphysics-*.md`` files of an
#: earlier layout from their skill location.
FLAT_SKILL_FILE_HARNESSES: frozenset[str] = frozenset({"claude_code", "codex"})

#: The root guidance files each harness's compose writes: Claude Code's
#: import line in ``CLAUDE.md``, Codex's block in ``AGENTS.md``, and
#: OpenCode's block in whichever of the two its major reads, a superseded block
#: taken out of the other.
ROOT_GUIDANCE_FILES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("claude_code", ("CLAUDE.md",)),
    ("codex", ("AGENTS.md",)),
    ("opencode", ("CLAUDE.md", "AGENTS.md")),
)

_SKILL_PREFIX = "openphysics-"
_MAIN_SKILL_STEM = "openphysics"
_SKILL_FILE = "SKILL.md"
_TRANSCRIPTS = "transcripts"


@dataclass(slots=True)
class Surface:
    """The paths a regeneration can write or remove, as they stand.

    ``paths`` holds every file, link or other entry found, by the name it was
    found under, in a fixed order; a directory is one of them only where it
    stands at the place of a file the surface names there: a config file, a
    root guidance file, or the ``SKILL.md`` of a skill entry that is a link.
    ``unlisted`` holds each directory of the surface that could not be
    listed, with the error that kept it: what lies in it is not known.
    ``directories`` holds every directory the surface looked into, by name,
    whether or not anything was there. ``removed_only`` holds the paths a
    regeneration only ever removes and never writes through: the children of
    a skill directory other than its ``SKILL.md``, the flat skill files, and
    a skill entry that is itself a link.
    """

    paths: list[Path] = field(default_factory=list)
    unlisted: dict[Path, OSError] = field(default_factory=dict)
    directories: list[Path] = field(default_factory=list)
    removed_only: set[Path] = field(default_factory=set)


def regeneration_surface(paths: Any, *, harnesses: Iterable[str]) -> Surface:
    """Every path a regeneration of ``harnesses`` in the project ``paths`` (a
    :class:`openphysics.project.ProjectPaths`) can write or remove, as it
    stands now; see the module's docstring for the list. An item of
    ``harnesses`` that is no harness of :data:`HARNESSES`, one that cannot be
    hashed among them, contributes nothing. Nothing is opened, and nothing
    raises."""
    # Compared by equality, so an item that cannot be hashed is never hashed.
    given = tuple(harnesses)
    wanted = frozenset(harness for harness in HARNESSES if harness in given)
    found = _Found()
    native = Path(paths.provider_native_root)
    generated = Path(paths.generated_dir)
    agents = Path(paths.agents_dir)

    for harness in HARNESSES:
        if harness in wanted:
            found.walk_root(generated / harness, transcripts=True)
    for entry in found.listing(generated):
        if (
            entry.name.startswith("main_agent")
            and entry.name.endswith(".md")
            and not _is_directory(entry)
        ):
            found.add(generated / entry.name)
    for harness in HARNESSES:
        if harness in wanted:
            found.walk_root(agents / harness, transcripts=False)

    for harness, parts in SKILL_LOCATIONS:
        if harness not in wanted:
            continue
        location = native.joinpath(*parts)
        for entry in found.listing(location):
            found.skill_entry(harness, location / entry.name, entry)

    for harness, parts, suffix in AGENT_LOCATIONS:
        if harness not in wanted:
            continue
        location = native.joinpath(*parts)
        for entry in found.listing(location):
            if (
                entry.name.startswith(_SKILL_PREFIX)
                and entry.name.endswith(suffix)
                and not _is_directory(entry)
            ):
                found.add(location / entry.name)

    for harness, parts in COMPOSE_CONFIG_FILES:
        if harness in wanted:
            config = native.joinpath(*parts)
            found.looked_into(config.parent)
            found.if_there(config)
    if "claude_code" in wanted and not paths.authoring_mode:
        found.if_there(Path(paths.root) / ".mcp.json")
    root_guidance = dict.fromkeys(
        name for harness, names in ROOT_GUIDANCE_FILES if harness in wanted for name in names
    )
    for name in root_guidance:
        found.if_there(Path(paths.root) / name)
    return Surface(
        paths=list(found.paths),
        unlisted=found.unlisted,
        directories=list(found.directories),
        removed_only=found.removed_only,
    )


class _Found:
    """What the surface has found so far."""

    def __init__(self) -> None:
        self.paths: dict[Path, None] = {}
        self.unlisted: dict[Path, OSError] = {}
        self.directories: dict[Path, None] = {}
        self.removed_only: set[Path] = set()

    def add(self, path: Path, *, removed_only: bool = False) -> None:
        self.paths[path] = None
        if removed_only:
            self.removed_only.add(path)

    def looked_into(self, directory: Path) -> None:
        self.directories[directory] = None

    def skill_entry(self, harness: str, path: Path, entry: os.DirEntry[str]) -> None:
        """The paths one entry of a skill location contributes."""
        name = entry.name
        if name != _MAIN_SKILL_STEM and not name.startswith(_SKILL_PREFIX):
            return
        if _harness_files.is_link(path):
            # The link itself is only ever removed; a regeneration writes
            # through it to its SKILL.md alone.
            self.add(path, removed_only=True)
            self.if_there(path / _SKILL_FILE)
            return
        if _is_directory(entry):
            for child in self.listing(path):
                if not _is_directory(child):
                    self.add(path / child.name, removed_only=child.name != _SKILL_FILE)
            return
        if harness in FLAT_SKILL_FILE_HARNESSES and name.endswith(".md"):
            self.add(path, removed_only=True)

    def walk_root(self, directory: Path, *, transcripts: bool) -> None:
        """Walk a harness directory, recording any link at the root itself."""
        if _harness_files.is_link(directory):
            self.looked_into(directory.parent)
            self.add(directory)
            if not _harness_files.kind(directory).is_dir:
                return
        self.walk(directory, skip_transcripts=transcripts)

    def walk(self, directory: Path, *, skip_transcripts: bool) -> None:
        for entry in self.listing(directory):
            path = directory / entry.name
            if _is_directory(entry):
                if skip_transcripts and entry.name == _TRANSCRIPTS:
                    continue
                self.walk(path, skip_transcripts=False)
            else:
                self.add(path)

    def listing(self, directory: Path) -> list[os.DirEntry[str]]:
        """The entries of ``directory``, following a link to it, in name
        order: none where nothing is there or it is no directory, and none
        where it cannot be listed, which is recorded in ``unlisted``."""
        self.looked_into(directory)
        try:
            with os.scandir(directory) as entries:
                return sorted(entries, key=lambda entry: entry.name)
        except (FileNotFoundError, NotADirectoryError):
            return []
        except OSError as exc:
            if _harness_files.kind(directory).kind == _harness_files.OTHER:
                return []
            self.unlisted[directory] = exc
            return []
        except ValueError:
            return []

    def if_there(self, path: Path) -> None:
        """Add ``path`` where anything stands there, a link that leads
        nowhere among them."""
        if _harness_files.is_link(path) or _harness_files.kind(path).kind != _harness_files.ABSENT:
            self.add(path)


def _is_directory(entry: os.DirEntry[str]) -> bool:
    """Whether ``entry`` is itself a directory, a link to one not counted."""
    return not _harness_files.is_link(entry.path) and _harness_files.kind(entry.path).is_dir


__all__ = [
    "AGENT_LOCATIONS",
    "COMPOSE_CONFIG_FILES",
    "FLAT_SKILL_FILE_HARNESSES",
    "HARNESSES",
    "ROOT_GUIDANCE_FILES",
    "SKILL_LOCATIONS",
    "Surface",
    "regeneration_surface",
]
