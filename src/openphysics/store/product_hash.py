"""The one hasher for every judged product.

A Critic's verdict is bound to the content it certified by a hash. Every
consumer — the read surfaces that serve a product, the write path that records a
verdict, the completion gate, the saved Stage resolution snapshots, the v3→v4
backfill — computes that hash here and nowhere else, so canonicalization cannot
drift between the surface that hands a hash to a Critic and the one that checks
it back.

Three product kinds, three shapes:

* **A node** (prenode or stable) hashes its substantive part: ``content``,
  ``description``, ``paper_references``, and its direct dependencies. Labels,
  timestamps, review state and target attribution are not substantive.
  :func:`substantive_hash` is the *unchained* hash — the node alone, its
  dependencies by identity. A dependency's identity is its ``uid``, the travel
  identity a node keeps in every workspace that holds it, so the same content
  hashes alike wherever it is held. :func:`judged_hash` adds each direct
  dependency's own unchained hash beside its uid, one level and no further: an
  edit to a declared dependency lapses the dependent's approval, an edit two
  levels up does not. That is the review model the code states elsewhere
  (``node_lifecycle`` resets a direct dependent's review pass and no deeper): a
  pass covers the node's own content and the soundness of its *declared*
  dependencies. Transitivity is the completion gate's, not the hash's — with
  X → Y → Q, an edit to X lapses Y, the target cannot complete until Y is
  re-judged, and if Y must change then Q lapses in turn.

  A declared dependency that resolves to no node contributes nothing, so
  creating it later does not lapse the dependent.

* **A file** hashes its bytes. A ``.ipynb`` is hashed with every cell's
  ``outputs`` and ``execution_count`` stripped (the ``nbstripout`` convention),
  so re-executing a notebook whose source did not change keeps its hash. Any
  other format that embeds execution output in its own bytes is hashed as it is
  and churns in the safe direction — a spurious re-review, never a missed edit.

* **A directory** — a Coder's code product — hashes one Merkle root over the
  sorted ``<relative posix path>\\t<file hash>`` lines of everything under it
  except the execution by-products and the caches :data:`_EXCLUDED` names. The
  code is what is verified; execution output is part of the deliverable and not
  of the judged unit, and a re-run that rewrites ``output/`` changes nothing a
  Critic judged.

A fourth kind has no location of its own: a **target completion** is the whole
work judged against the target's deliverables, and :func:`target_completion_hash`
covers the deliverables together with every product's own hash.

A path that no longer exists hashes to the sentinel :data:`DELETED`, so a
verdict on a deletion binds to the absence and lapses when the path reappears.
A file that cannot be read or reached, and a directory holding a member that
cannot be read, hash to the sentinel :data:`UNREADABLE`; no verdict lands or
counts on it, and it is never kept in the memo.

Known limitation: ``file_hash`` is over raw bytes and ``common.stable_hash``
does not normalize Unicode, so a checkout that rewrites line endings
(``core.autocrlf`` on Windows) or a client that re-normalizes text changes a
hash with no edit a reader would recognize. The direction is safe.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any
import stat
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from ..common import stable_hash
from ..oscompat.regular_files import (
    ABSENT,
    ABSENT_ERRNOS,
    NotRegularFileError,
    open_regular_file,
)


#: The hash of a product whose path no longer resolves on disk.
DELETED = "deleted"

#: The hash of a product that cannot be read or reached: a file the process
#: may not read, or a code directory holding something it cannot read, tell
#: apart or list. No verdict lands or counts on it.
UNREADABLE = "unreadable"

#: The hidden identity stamp a shared working directory carries. It is backend
#: bookkeeping, written when the brief is, and never part of the judged code.
_TARGET_STAMP_NAME = ".openphysics-target"

#: Paths :func:`directory_hash` skips, as an OpenPhysics-owned list. It overlaps
#: the managed ``.gitignore`` template and is not derived from it — neither the
#: template nor the project's own ``.gitignore`` is consulted. A pattern ending
#: in ``/`` names a directory and matches at any depth; every other pattern is a
#: filename glob.
#:
#: ``output/`` and ``figures/`` are the execution by-products the documented
#: directory shape defines; the rest are build and tool caches.
_EXCLUDED: tuple[str, ...] = (
    "output/",
    "figures/",
    "__pycache__/",
    ".venv/",
    "node_modules/",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ipynb_checkpoints/",
    "*.egg-info/",
    "*.pyc",
    ".DS_Store",
    "*.swp",
)

#: The characters that make a pattern a glob rather than a literal name.
_GLOB_CHARS = frozenset("*?[")

_EXCLUDED_DIRS: tuple[str, ...] = tuple(
    pattern[:-1] for pattern in _EXCLUDED if pattern.endswith("/")
)
_EXCLUDED_FILES: tuple[str, ...] = tuple(
    pattern for pattern in _EXCLUDED if not pattern.endswith("/")
)

# Most patterns are literal names. Matching those by set membership first keeps
# the per-entry cost of a walk over a large code directory off `fnmatch`, which
# the attention cache key's stat signature runs once per file per tick.
_LITERAL_DIRS = frozenset(p for p in _EXCLUDED_DIRS if not _GLOB_CHARS & set(p))
_GLOB_DIRS = tuple(p for p in _EXCLUDED_DIRS if p not in _LITERAL_DIRS)
_LITERAL_FILES = frozenset(p for p in _EXCLUDED_FILES if not _GLOB_CHARS & set(p))
_GLOB_FILES = tuple(p for p in _EXCLUDED_FILES if p not in _LITERAL_FILES)


def excluded_directory(name: str) -> bool:
    """Whether a directory of this name is skipped wherever it appears.

    Public so a walk can prune the subtree rather than test every leaf under it.
    """
    return name in _LITERAL_DIRS or any(
        fnmatch.fnmatch(name, pattern) for pattern in _GLOB_DIRS
    )


def excluded_file(name: str) -> bool:
    """Whether a file of this name is skipped: the identity stamp, or a cache."""
    return (
        name == _TARGET_STAMP_NAME
        or name in _LITERAL_FILES
        or any(fnmatch.fnmatch(name, pattern) for pattern in _GLOB_FILES)
    )


def _normalized_paper_references(paper_references: Sequence[str] | None) -> list[str]:
    """Paper references as the store holds them: stored order, kept whole.

    Order is significant. ``_normalize_paper_references`` dedupes and preserves
    order, and the store's own change detection compares the lists in order, so
    the hash and the ``change_log`` agree on what a change is; a reorder-only
    re-emission lapses the judgment, which is the safe direction.
    """
    return [str(ref) for ref in (paper_references or [])]


def substantive_hash(
    *,
    content: str | None,
    description: str | None,
    dependency_uids: Iterable[str] | None,
    paper_references: Sequence[str] | None,
) -> str:
    """The *unchained* hash of one node — prenode or stable.

    Its dependencies enter by ``uid`` alone. This is what
    ``draft_resolution_targets.resolved_hash`` records as a shared resolution
    snapshot and what a dependency contributes to its dependent's
    :func:`judged_hash`. Narrative freshness uses a separate content-dirty marker.
    """
    return stable_hash(
        {
            "content": content or "",
            "description": description or "",
            "dependencies": sorted(str(uid) for uid in (dependency_uids or ())),
            "paper_references": _normalized_paper_references(paper_references),
        }
    )


def judged_hash(
    *,
    content: str | None,
    description: str | None,
    dependency_uids: Iterable[str] | None,
    paper_references: Sequence[str] | None,
    dependency_hashes: Mapping[str, str],
) -> str:
    """The hash a prenode is judged at: its own substantive part, chained one
    level into its direct dependencies.

    ``dependency_hashes`` maps each resolvable direct dependency's ``uid`` to
    that node's :func:`substantive_hash`. A declared dependency that resolves
    to no node is absent from the mapping and contributes nothing.
    """
    uids = sorted(str(uid) for uid in (dependency_uids or ()))
    return stable_hash(
        {
            "content": content or "",
            "description": description or "",
            "dependencies": uids,
            "paper_references": _normalized_paper_references(paper_references),
            "dependency_hashes": sorted(
                [str(uid), str(digest)] for uid, digest in dependency_hashes.items()
            ),
        }
    )


def _notebook_normal_form(raw: bytes) -> bytes:
    """A notebook's bytes with cell outputs and execution counts stripped."""
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        # A document nested past the parser's depth has no normal form either.
        return raw
    if not isinstance(document, dict) or not isinstance(document.get("cells"), list):
        return raw
    cells = []
    for cell in document["cells"]:
        if not isinstance(cell, dict):
            cells.append(cell)
            continue
        cells.append(
            {
                key: value
                for key, value in cell.items()
                if key not in ("outputs", "execution_count")
            }
        )
    stripped = {**document, "cells": cells}
    return json.dumps(stripped, sort_keys=True, separators=(",", ":")).encode("utf-8")


def checked_file_hash(path: str | os.PathLike[str]) -> str:
    """:func:`file_hash`, raising the ``OSError`` that kept the file from being
    read or reached where :func:`file_hash` answers :data:`UNREADABLE`.

    :data:`DELETED` where nothing is at the path (``ENOENT``, ``ENOTDIR``,
    ``ELOOP``), where it is a link or anything but a regular file, and where
    the file went between the look and the read. The read opens the file
    without blocking (:func:`~openphysics.oscompat.open_regular_file`), so a
    pipe raced in at the name is not waited on.
    """
    try:
        info = os.lstat(path)
    except ValueError:
        return DELETED
    except OSError as exc:
        if exc.errno in ABSENT_ERRNOS:
            return DELETED
        raise
    if not stat.S_ISREG(info.st_mode):
        return DELETED
    # OS-TEST(windows): a file another program holds without read sharing
    # fails this open while its stat answers (windows-checklist.md, "A product
    # file that cannot be read").
    # OS-TEST(macos): a folder held back until the user consents answers
    # EPERM here (macos-checklist.md, "A product file that cannot be read").
    try:
        handle, _opened = open_regular_file(path)
    except NotRegularFileError:
        return DELETED
    except OSError as exc:
        if exc.errno in ABSENT_ERRNOS:
            return DELETED
        raise
    with handle:
        raw = handle.read()
    if Path(path).suffix == ".ipynb":
        raw = _notebook_normal_form(raw)
    return hashlib.sha256(raw).hexdigest()


def file_hash(path: Path) -> str:
    """sha256 of one file's bytes, :data:`DELETED` when it does not resolve, or
    :data:`UNREADABLE` when it cannot be read or reached. Never raises.

    A symlink is not a file product: it resolves to :data:`DELETED` like an
    absent path, so a link cannot smuggle content into a judged unit.
    """
    try:
        return checked_file_hash(path)
    except OSError:
        return UNREADABLE


@dataclass(slots=True)
class DirectoryWalk:
    """What a walk of a code directory found.

    ``files`` are the regular files it would hash, as ``(relative path, path)``
    in the walk's order: each directory's entries by name, depth first.
    ``unreadable`` are the members that could not be read, told apart or
    listed, as ``(relative path, error)`` in the order met; a walk that stops at
    the first holds that one alone. The relative path is ``""`` for the root.
    """

    files: list[tuple[str, str]] = field(default_factory=list)
    unreadable: list[tuple[str, OSError]] = field(default_factory=list)


def walk_directory(
    root: str | os.PathLike[str], *, test_reads: bool, stop_at_first: bool
) -> DirectoryWalk:
    """Walk a code directory by :func:`os.scandir`, as :func:`directory_hash`
    reads it.

    A directory :func:`excluded_directory` names is pruned before anything
    under it is listed or stat-ed, a file :func:`excluded_file` names is passed
    over, and so are links and whatever is neither a file nor a directory. A
    subdirectory that cannot be listed, and an entry that cannot be told
    apart, is a member that cannot be read; so, with ``test_reads``, is a file
    that cannot be opened for reading, which the walk tests before anything is
    hashed. A member that went while the walk ran is passed over.
    ``stop_at_first`` ends the walk at the first member that cannot be read.
    """
    found = DirectoryWalk()
    stack: list[tuple[str, str]] = [(os.fspath(root), "")]
    while stack:
        directory, prefix = stack.pop()
        try:
            with os.scandir(directory) as listing:
                entries = sorted(listing, key=lambda entry: entry.name)
        except OSError as exc:
            if exc.errno in ABSENT_ERRNOS and prefix:
                continue
            found.unreadable.append((prefix, exc))
            if stop_at_first:
                return found
            continue
        subdirectories: list[tuple[str, str]] = []
        for entry in entries:
            relative = f"{prefix}/{entry.name}" if prefix else entry.name
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if not excluded_directory(entry.name):
                        subdirectories.append((entry.path, relative))
                    continue
                if not entry.is_file(follow_symlinks=False) or excluded_file(entry.name):
                    continue
                if test_reads:
                    # OS-TEST(windows), OS-TEST(macos): the open a lock or a
                    # withheld consent refuses (the checklists' "A product file
                    # that cannot be read").
                    handle, _opened = open_regular_file(entry.path)
                    handle.close()
            except NotRegularFileError:
                continue
            except OSError as exc:
                if exc.errno in ABSENT_ERRNOS:
                    continue
                found.unreadable.append((relative, exc))
                if stop_at_first:
                    return found
                continue
            found.files.append((relative, entry.path))
        # Depth first in name order: the stack takes the last name first.
        stack.extend(reversed(subdirectories))
    return found


def _root_kind(path: str | os.PathLike[str]) -> tuple[str, OSError | None]:
    """What stands at a product's root, its last component not followed:
    ``absent``, ``directory``, ``file``, ``link``, ``other`` or
    ``unreadable`` with the error that kept it from being inspected."""
    try:
        info = os.lstat(path)
    except ValueError:
        return ABSENT, None
    except OSError as exc:
        if exc.errno in ABSENT_ERRNOS:
            return ABSENT, None
        return UNREADABLE, exc
    if stat.S_ISLNK(info.st_mode):
        return "link", None
    if stat.S_ISDIR(info.st_mode):
        return "directory", None
    if stat.S_ISREG(info.st_mode):
        return "file", None
    return "other", None


def directory_hash(root: Path) -> str:
    """The Merkle root over a code directory, :data:`DELETED` when absent, or
    :data:`UNREADABLE` when a file it hashes cannot be read, an entry cannot be
    told apart or a subdirectory cannot be listed. Never raises.

    Symlinks and non-files are skipped, as are the ``.openphysics-target`` stamp
    and every path :data:`_EXCLUDED` names, a skipped directory before anything
    under it is listed (:func:`walk_directory`). Each path enters as the bytes
    the file system names it by (:func:`os.fsencode`), so a name that is not
    valid UTF-8 hashes as it stands on disk and a UTF-8 name as its UTF-8.

    The walk tests that each file can be read before any is hashed and stops at
    the first that cannot, so a directory with a member that stays unreadable
    costs a listing and not a hash of the whole.
    """
    kind, _error = _root_kind(root)
    if kind == UNREADABLE:
        return UNREADABLE
    if kind != "directory":
        return DELETED
    walk = walk_directory(root, test_reads=True, stop_at_first=True)
    if walk.unreadable:
        return UNREADABLE
    lines: list[bytes] = []
    for relative, path in walk.files:
        try:
            digest = checked_file_hash(path)
        except OSError:
            return UNREADABLE
        lines.append(os.fsencode(relative) + b"\t" + digest.encode("ascii"))
    lines.sort()
    return hashlib.sha256(b"\n".join(lines)).hexdigest()


def unreadable_member(
    kind: str, path: Path
) -> tuple[str | None, OSError] | None:
    """Why a product hashes to :data:`UNREADABLE`: ``(member, error)``, the
    member ``None`` for the path itself and, for a directory, the relative path
    of the first member the walk could not read; ``None`` where nothing that
    cannot be read is found (the product changed since it was hashed).
    """
    if kind != "directory":
        try:
            checked_file_hash(path)
        except OSError as exc:
            return None, exc
        return None
    root_kind, error = _root_kind(path)
    if error is not None:
        return None, error
    if root_kind != "directory":
        return None
    walk = walk_directory(path, test_reads=True, stop_at_first=True)
    if walk.unreadable:
        relative, exc = walk.unreadable[0]
        return (relative or None), exc
    for relative, member in walk.files:
        try:
            checked_file_hash(member)
        except OSError as exc:
            return relative, exc
    return None


def stat_signature(kind: str, path: Path) -> tuple[Any, ...]:
    """The cheap identity of a product on disk — stat only, no byte read.

    A file: ``(1, mtime_ns, permission bits)``, ``(0, None)`` where nothing is
    there, and ``("unreadable", errno)`` where the path cannot be inspected, so
    a path made unreachable and one deleted read apart (:func:`path_kind`'s
    line).

    A directory: ``(file count, newest mtime_ns, the root's kind, the members
    that could not be listed or told apart, an order-free digest of each
    file's relative path and permission bits)``, walked with :func:`os.scandir`,
    an excluded subtree pruned whole rather than tested leaf by leaf, so a
    re-run rewriting ``output/`` does not move it. The permission bits make it
    follow a change of mode in either direction, which moves no mtime.

    Its miss is the same one the report-time scan discloses: a rewrite that
    preserves both the timestamp and the file count is invisible to it; and
    unreadability that moves neither mode nor time (a lock, an ACL, an owner).
    """
    if kind != "directory":
        # OS-TEST(windows), OS-TEST(macos): a lock or a withheld consent moves
        # neither the mode nor the time, so the signature does not follow it
        # (the checklists' "A product file that cannot be read").
        try:
            info = os.stat(path, follow_symlinks=False)
        except ValueError:
            return 0, None
        except OSError as exc:
            if exc.errno in ABSENT_ERRNOS:
                return 0, None
            return UNREADABLE, exc.errno
        return 1, info.st_mtime_ns, stat.S_IMODE(info.st_mode)
    root_kind, _error = _root_kind(path)
    count = 0
    newest: int | None = None
    unseen: list[str] = []
    digest = 0
    stack: list[tuple[str, str]] = [(os.fspath(path), "")]
    while stack:
        directory, prefix = stack.pop()
        try:
            with os.scandir(directory) as listing:
                entries = list(listing)
        except OSError:
            unseen.append(prefix)
            continue
        for entry in entries:
            relative = f"{prefix}/{entry.name}" if prefix else entry.name
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir():
                    if not excluded_directory(entry.name):
                        stack.append((entry.path, relative))
                    continue
                if not entry.is_file() or excluded_file(entry.name):
                    continue
                info = entry.stat(follow_symlinks=False)
            except OSError:
                unseen.append(relative)
                continue
            count += 1
            stamp = info.st_mtime_ns
            newest = stamp if newest is None else max(newest, stamp)
            member = hashlib.blake2b(
                os.fsencode(relative) + b"\0" + str(stat.S_IMODE(info.st_mode)).encode("ascii"),
                digest_size=16,
            ).digest()
            digest = (digest + int.from_bytes(member, "big")) % _DIGEST_MODULUS
    return count, newest, root_kind, tuple(sorted(unseen)), digest


#: The modulus of the directory signature's order-free digest: a sum of
#: 128-bit member digests.
_DIGEST_MODULUS = 1 << 128


#: The memo :func:`product_hash` consults and the keys this pass touched, when a
#: caller has opened one.
_MEMO: ContextVar[tuple[dict[tuple[Any, ...], str], set[tuple[Any, ...]]] | None] = (
    ContextVar("_product_hash_memo", default=None)
)


@contextmanager
def memoized_by_stat(memo: dict[tuple[Any, ...], str]) -> Iterator[None]:
    """Serve :func:`product_hash` from ``memo``, keyed on the stat signature.

    Opt-in, and entered by one caller only: the attention derivation, which
    re-hashes the *same* completed targets' products every time an unrelated
    channel invalidates its cache. Everything else — the completion gate, the
    Critic's worklist, the judgment write path — hashes bytes every time, so a
    verdict stays bound to content rather than to a timestamp.

    ``memo`` is the caller's own dict and lives as long as the caller, so on the
    way out it is reduced to what *this* pass asked for. Every edit to a judged
    file mints a fresh key, and a daemon that never dropped the old ones would
    carry one entry per historical state of every product for its whole life.
    The pass takes no lock: two passes over one memo on different threads do
    not fail, but each drops what the other stored, so a caller whose passes
    can run on several threads serializes them.
    """
    touched: set[tuple[Any, ...]] = set()
    token = _MEMO.set((memo, touched))
    try:
        yield
    finally:
        _MEMO.reset(token)
        # The keys are copied in one step and a key another pass already
        # dropped is skipped, so a concurrent insert or prune cannot fail this.
        for key in list(memo):
            if key not in touched:
                memo.pop(key, None)


def product_hash(kind: str, path: Path) -> str:
    """Dispatch to the hasher for a ``file`` or ``directory`` product."""
    entry = _MEMO.get()
    if entry is None:
        return directory_hash(path) if kind == "directory" else file_hash(path)
    memo, touched = entry
    key = (kind, str(path), *stat_signature(kind, path))
    touched.add(key)
    digest = memo.get(key)
    if digest is None:
        digest = directory_hash(path) if kind == "directory" else file_hash(path)
        # An unreadable product is hashed again at the next read: what made it
        # unreadable may move neither its mode nor its time.
        if digest != UNREADABLE:
            memo[key] = digest
    return digest


def target_completion_hash(
    *,
    deliverables_json: str | None,
    products: Iterable[tuple[str, str, str]],
) -> str:
    """The hash of a target's completion: the work as it stands, over the set
    that survives curation.

    ``deliverables_json`` is the target row's ``deliverables`` column as stored;
    ``products`` is every product of the revision as ``(kind, ref, live hash)``.
    Content, not identity: an author who narrows what a product claims would
    otherwise have the product re-judged in isolation while the whole-work
    verdict cast against the old claim survived to complete the target.

    So any change to the work — a product edited, added, removed, a file
    renamed, a prenode re-emitted under a new handle, the deliverables edited —
    lapses the verdict and puts it back in front of the Critic. Curation does
    not: a resolved prenode keeps its content and stays in the set, so the
    membership rule rather than the hash is what leaves it alone.
    """
    return stable_hash(
        {
            "deliverables": deliverables_json or "",
            "products": sorted(
                [str(kind), str(ref), str(digest)] for kind, ref, digest in products
            ),
        }
    )


__all__ = [
    "DELETED",
    "DirectoryWalk",
    "UNREADABLE",
    "checked_file_hash",
    "directory_hash",
    "excluded_directory",
    "excluded_file",
    "file_hash",
    "judged_hash",
    "memoized_by_stat",
    "product_hash",
    "stat_signature",
    "substantive_hash",
    "target_completion_hash",
    "unreadable_member",
    "walk_directory",
]
