"""The `research_file` family: the project's own research files.

Its path classes cover the write-up, the environment records and the LaTeX
preamble under a `project` anchor; the per-(target,
revision) working directories under a `working_dir` anchor; a buildable paper's
note files under a `paper_dir` anchor. The object is the file's raw bytes, so
the family's whole job is to say which paths belong to it and where each one is
read from.

A research file is identified by its path, and the anchor is what survives a
local rename of the directory it sits in: a working directory is found by its
hidden `.openphysics-target` stamp rather than by its name, and the stamp itself
does not travel — the receiving side writes one from the target and revision the
anchor names. The other file families (`user_note_file`, `main_agent_file`,
`restricted_literature_file`) share the walk and the paper-note plan below.
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from ... import global_config
from ...errors import CaptureUnstableError
from ..types import (
    AnchorKind,
    CaptureContext,
    FamilyCategory,
    FamilyShape,
    FileAnchor,
    FilePlan,
)
from .literature_entry import citation_identity, papers_with_policy


#: Directory names that never travel from below the root of a tree a family
#: walks: dependency trees, build output and tool caches, each a `local` row of
#: the coverage table. A working directory's, a record directory's or an import
#: root's `__pycache__` is as local as the project root's; a planned root is
#: carried whatever its own name.
LOCAL_DIR_NAMES = frozenset(
    {
        ".venv",
        "build",
        "dist",
        "out",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
    }
)

#: The hidden identity stamp inside a shared working directory. It carries the
#: `(target, revision)` the directory belongs to and is written from the anchor
#: on the receiving side, so it is never published.
TARGET_STAMP_NAME = ".openphysics-target"

#: Environment records at the project root, each its own `project`-anchored file.
PROJECT_ROOT_FILES: tuple[str, ...] = (
    "Manifest.toml",
    "Project.toml",
    "requirements.txt",
)

#: The project LaTeX preamble, the one research file under `.openphysics/`.
PREAMBLE_PATH = ".openphysics/preamble.tex"

#: The write-up's project-relative folder, every file under which is a
#: `project`-anchored research file.
WRITE_UP_BASE = "write-up"

#: The suffix of a paper's note file, one name directly in its projection
#: folder.
PAPER_NOTE_SUFFIX = ".md"

#: Which of the two per-target working directories a `working_dir` anchor names.
WORKING_DIR_KINDS: tuple[str, ...] = ("calculations", "code")


# --- what a family's plans can claim, read off a stored path -----------------
#
# A walk descends into no directory named in `LOCAL_DIR_NAMES`, whatever a file
# is named, and takes a path's parts by `/` alone, a backslash being a character
# of a name on the file systems that allow it. These answer from the path alone,
# with the constants the plans read, so a checkpoint's file row can be held to
# what its family's plans claim (`FileFamily.carries`).


def carried_under(base: str, path: str) -> bool:
    """Whether a stored ``path`` is one `project_file_plans` can claim under the
    project-relative ``base``: below it, and no directory on its way below the
    base one a walk skips."""
    parts = path.split("/")
    prefix = base.split("/")
    if parts[: len(prefix)] != prefix or len(parts) <= len(prefix) or not parts[-1]:
        return False
    return not any(part in LOCAL_DIR_NAMES for part in parts[len(prefix) : -1])


def carried_in_working_dir(path: str) -> bool:
    """Whether a stored ``path`` is one `_working_dir_plans` can claim inside a
    stamped working directory: no directory on its way one a walk skips, and
    no file named as the stamp, at any depth."""
    parts = path.split("/")
    if not parts[-1] or parts[-1] == TARGET_STAMP_NAME:
        return False
    return not any(part in LOCAL_DIR_NAMES for part in parts[:-1])


def carried_paper_note(path: str) -> bool:
    """Whether a stored ``path`` is one `paper_note_plans` can claim in a
    paper's folder: one name, directly in the folder, ending
    `PAPER_NOTE_SUFFIX`."""
    return "/" not in path and path.endswith(PAPER_NOTE_SUFFIX)


# --- the disk, answered three ways ------------------------------------------
#
# Every path a capture's plans or its copy touch is asked one of the questions
# below, and each answers three ways: what is there, ``None`` where the path or
# a directory on its way does not exist, or `CaptureUnstableError` naming the
# path for any other error — a permission or an I/O error, a link that loops, a
# name too long (`sharing.md` §"Capture"). Each calls `os.lstat`, `os.stat` or
# `os.listdir` itself, so the answer does not depend on how a Python version
# reads an error inside `pathlib`'s own predicates.

#: What stands at a path, a symbolic link not followed.
PathKind = Literal["file", "directory", "link", "other"]

#: The errors that say a path is not there, rather than that it cannot be read.
_ABSENT = (FileNotFoundError, NotADirectoryError)


def unreadable(path: Path, error: OSError) -> CaptureUnstableError:
    """The refusal for a path a capture cannot read, naming it."""
    return CaptureUnstableError(f"{path} could not be read: {error.strerror or error}")


def path_kind(path: Path) -> PathKind | None:
    """What stands at ``path``, a link not followed; ``None`` where nothing does.

    Only the last component is not followed: a link among the directories on the
    way is followed, as `os.lstat` follows it.
    """
    try:
        mode = os.lstat(path).st_mode
    except _ABSENT:
        return None
    except OSError as exc:
        raise unreadable(path, exc) from exc
    return "link" if stat.S_ISLNK(mode) else _kind_of(mode)


def followed_kind(path: Path) -> PathKind | None:
    """What stands at ``path``, a link followed; ``None`` where nothing does.

    A link whose target is not there, or that loops, cannot be told: a base
    reached through it is not known to be absent (`sharing.md` §"Capture").
    """
    kind = path_kind(path)
    if kind != "link":
        return kind
    try:
        mode = os.stat(path).st_mode
    except OSError as exc:
        raise CaptureUnstableError(
            f"{path} is a symbolic link that could not be followed: "
            f"{exc.strerror or exc}"
        ) from exc
    return _kind_of(mode)


def base_kind(root: Path, relative: str) -> PathKind | None:
    """What stands at a family's base ``root / relative``, each link on the way
    followed; ``None`` where the base, or a directory on its way, does not exist.
    """
    path = root
    kind: PathKind | None = "directory"
    for part in PurePosixPath(relative).parts:
        if kind != "directory":
            return None
        path = path / part
        kind = followed_kind(path)
        if kind is None:
            return None
    return kind


def _kind_of(mode: int) -> PathKind:
    if stat.S_ISDIR(mode):
        return "directory"
    if stat.S_ISREG(mode):
        return "file"
    return "other"


def file_signature(path: Path) -> tuple[int, int] | None:
    """``(size, mtime_ns)`` of what stands at ``path``; ``None`` where nothing does."""
    try:
        status = os.stat(path)
    except _ABSENT:
        return None
    except OSError as exc:
        raise unreadable(path, exc) from exc
    return status.st_size, status.st_mtime_ns


def listed(directory: Path) -> list[Path] | None:
    """A directory's entries, sorted; ``None`` where no directory is there."""
    try:
        names = os.listdir(directory)
    except _ABSENT:
        return None
    except OSError as exc:
        raise CaptureUnstableError(
            f"{directory} could not be listed: {exc.strerror or exc}"
        ) from exc
    return sorted(directory / name for name in names)


def read_file(path: Path, *, follow: bool = False) -> bytes | None:
    """The bytes of the regular file at ``path``; ``None`` where none stands.

    With ``follow`` a link at ``path`` is followed to the file it names.
    """
    kind = followed_kind(path) if follow else path_kind(path)
    if kind != "file":
        return None
    try:
        with open(path, "rb") as reader:
            return reader.read()
    except _ABSENT:
        return None
    except OSError as exc:
        raise unreadable(path, exc) from exc


def check_settings_files(config_path: Path) -> None:
    """Refuse a settings file that is there and cannot be read, naming it.

    The project's ``config_path`` and the user-global settings file are read as
    a capture reads any file, a link followed: one that is not there holds no
    settings, and one that cannot be read refuses (`sharing.md` §"Capture").
    """
    for path in (config_path, global_config.global_config_path()):
        read_file(path, follow=True)


def walk_files(root: Path) -> list[str]:
    """Every regular file under ``root``, as sorted paths relative to it.

    ``root`` itself is followed where it is a link, as a family's base is
    (`sharing.md` §"Capture"); below it, the `local` directory names and every
    symbolic link, to a file or to a directory, are skipped: a link's target is a
    fact about this machine's filesystem, not content the project authored. Every
    family walks a tree through this, the directory families' roots included,
    which their plans have already taken to be directories.
    """
    if followed_kind(root) != "directory":
        return []
    found: list[str] = []
    for entry in _walk(root):
        found.append(entry.relative_to(root).as_posix())
    return sorted(found)


def _walk(directory: Path) -> Iterator[Path]:
    for entry in listed(directory) or ():
        kind = path_kind(entry)
        if kind == "directory":
            if entry.name in LOCAL_DIR_NAMES:
                continue
            yield from _walk(entry)
        elif kind == "file":
            yield entry


def read_target_stamp(directory: Path) -> tuple[str, int] | None:
    """``(target_id, revision)`` from a working directory's stamp, or ``None``.

    ``None`` for a directory with no stamp, an unreadable one, or one missing
    the two keys: without the stamp nothing identifies the loop the directory
    belongs to, so there is no anchor to publish it under. A capture reads the
    stamp through :func:`captured_stamp`, which refuses one it cannot read.
    """
    try:
        data = json.loads((directory / TARGET_STAMP_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return _stamp_of(data)


def captured_stamp(directory: Path) -> tuple[str, int] | None:
    """A working directory's stamp as a capture reads it.

    ``None`` for a directory with no stamp or one that names no loop, as
    :func:`read_target_stamp` answers; a stamp that is a link is followed, as
    that read follows it; a stamp that cannot be read, a link to one that is
    broken or loops, or a directory that cannot be searched for one, refuses
    naming the path (`sharing.md` §"File anchors").
    """
    raw = read_file(directory / TARGET_STAMP_NAME, follow=True)
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        return None
    return _stamp_of(data)


def _stamp_of(data: Any) -> tuple[str, int] | None:
    """The ``(target_id, revision)`` a parsed stamp names, or ``None``."""
    if not isinstance(data, dict):
        return None
    target_id = data.get("target_id")
    revision = data.get("revision")
    if not isinstance(target_id, str) or not isinstance(revision, int):
        return None
    if isinstance(revision, bool):
        return None
    return target_id, revision


def stamped_directories(shared_root: Path) -> dict[tuple[str, int], list[Path]]:
    """The stamped working directories under one `calculations/` or `code/` root.

    Keyed by stamp, each stamp's directories in sorted order. A stamp names one
    directory, the first (`sharing.md` §"File anchors"); a second carrying it is
    what a capture refuses. ``shared_root`` is a base, followed where it is a
    link; a directory under it that is a symbolic link is not one.
    """
    found: dict[tuple[str, int], list[Path]] = {}
    if followed_kind(shared_root) != "directory":
        return found
    for directory in listed(shared_root) or ():
        if path_kind(directory) != "directory":
            continue
        stamp = captured_stamp(directory)
        if stamp is not None:
            found.setdefault(stamp, []).append(directory)
    return found


def project_file_plans(
    context: CaptureContext, family: str, base: str
) -> list[FilePlan]:
    """One `project`-anchored plan per file under the project-relative ``base``.

    The base, and each directory on its way, is followed where it is a link.
    """
    root = context.paths.root
    directory = root / base
    if base_kind(root, base) != "directory":
        return []
    return [
        FilePlan(
            family=family,
            anchor=FileAnchor(kind="project"),
            path=f"{base}/{relative}",
            source=str(directory / relative),
        )
        for relative in walk_files(directory)
    ]


def paper_note_plans(
    context: CaptureContext, family: str, build_policy: str
) -> list[FilePlan]:
    """One `paper_dir`-anchored plan per note file beside a paper of ``build_policy``.

    A paper's projection folder holds its note files beside the retrieved
    material; only the notes are authored here, so only the folder's own
    markdown travels. The anchor carries the paper's citation identity, which
    the receiving side resolves through its own `papers.folder`.
    """
    literature = context.paths.literature_dir
    plans: list[FilePlan] = []
    if followed_kind(literature) != "directory":
        return plans
    for paper in papers_with_policy(context, build_policy):
        folder = literature / str(paper.get("folder") or "")
        if path_kind(folder) != "directory":
            continue
        anchor = FileAnchor(kind="paper_dir", paper=citation_identity(paper))
        for entry in listed(folder) or ():
            if not entry.name.endswith(PAPER_NOTE_SUFFIX) or path_kind(entry) != "file":
                continue
            plans.append(
                FilePlan(
                    family=family,
                    anchor=anchor,
                    path=entry.name,
                    source=str(entry),
                )
            )
    return plans


def _working_dir_plans(context: CaptureContext, family: str) -> list[FilePlan]:
    """One `working_dir`-anchored plan per file in each stamp's working directory."""
    root = context.paths.root
    plans: list[FilePlan] = []
    for dir_kind in WORKING_DIR_KINDS:
        for stamp, directories in sorted(stamped_directories(root / dir_kind).items()):
            directory = directories[0]
            target_id, revision = stamp
            anchor = FileAnchor(
                kind="working_dir",
                target=target_id,
                revision=revision,
                dir=dir_kind,
            )
            for relative in walk_files(directory):
                # The coverage table's `.openphysics-target` row is a path
                # class, so a stamp nested in the tree is as local as the
                # directory's own.
                if PurePosixPath(relative).name == TARGET_STAMP_NAME:
                    continue
                plans.append(
                    FilePlan(
                        family=family,
                        anchor=anchor,
                        path=relative,
                        source=str(directory / relative),
                    )
                )
    return plans


def _root_file_plans(context: CaptureContext, family: str) -> list[FilePlan]:
    """The `project`-anchored single files: the environment records and preamble."""
    root = context.paths.root
    plans: list[FilePlan] = []
    for relative in (*PROJECT_ROOT_FILES, PREAMBLE_PATH):
        candidate = root / relative
        if path_kind(candidate) == "file":
            plans.append(
                FilePlan(
                    family=family,
                    anchor=FileAnchor(kind="project"),
                    path=relative,
                    source=str(candidate),
                )
            )
    return plans


class _ResearchFileFamily:
    """The research files: write-up, working directories, environment, notes."""

    name = "research_file"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "file"
    APPLY: str | None = None
    #: The anchor a `research_file` contribution unit is taken under: under a
    #: `working_dir` anchor its Goal covers it, and under a `paper_dir` anchor
    #: its literature entry does (`sharing.md` §"Contribution units").
    anchor: AnchorKind = "project"
    #: Every anchor kind this family's plans carry.
    anchors: tuple[AnchorKind, ...] = ("project", "working_dir", "paper_dir")
    build_policy = "buildable"

    def plans(self, context: CaptureContext) -> tuple[FilePlan, ...]:
        return (
            *project_file_plans(context, self.name, WRITE_UP_BASE),
            *_root_file_plans(context, self.name),
            *_working_dir_plans(context, self.name),
            *paper_note_plans(context, self.name, self.build_policy),
        )

    def carries(self, anchor: FileAnchor, path: str) -> bool:
        """Under a `project` anchor a file under the write-up, an environment
        record or the preamble; under a `working_dir` anchor a file of the
        working directory; under a `paper_dir` anchor a note of the paper's."""
        if anchor.kind == "project":
            return (
                path in PROJECT_ROOT_FILES
                or path == PREAMBLE_PATH
                or carried_under(WRITE_UP_BASE, path)
            )
        if anchor.kind == "working_dir":
            return carried_in_working_dir(path)
        if anchor.kind == "paper_dir":
            return carried_paper_note(path)
        return False


FAMILY = _ResearchFileFamily()

#: A file family's object is its raw bytes, so no store method takes rows for it
#: (`sharing.md` §"The family registry").
APPLY = FAMILY.APPLY


__all__ = [
    "APPLY",
    "FAMILY",
    "LOCAL_DIR_NAMES",
    "PAPER_NOTE_SUFFIX",
    "PREAMBLE_PATH",
    "PROJECT_ROOT_FILES",
    "TARGET_STAMP_NAME",
    "WORKING_DIR_KINDS",
    "WRITE_UP_BASE",
    "carried_in_working_dir",
    "carried_paper_note",
    "carried_under",
    "paper_note_plans",
    "project_file_plans",
    "PathKind",
    "base_kind",
    "captured_stamp",
    "check_settings_files",
    "file_signature",
    "followed_kind",
    "listed",
    "path_kind",
    "read_file",
    "read_target_stamp",
    "stamped_directories",
    "unreadable",
    "walk_files",
]
