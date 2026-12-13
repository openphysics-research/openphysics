"""Opening a regular file without blocking, and what a path is.

:func:`open_regular_file` opens a path for reading or for writing only where
it is a regular file, or, for a write, where nothing is there yet. The path is
stat'ed first, so nothing that is not a regular file is opened at all; it is
then opened without blocking and without becoming the process's controlling
terminal, and its descriptor is tested again, since the entry may be replaced
between the two. A write empties nothing: it creates a missing file as a plain
``open`` does, through a dangling link where the link's directory exists, and
hands an existing one back as it stands, for its caller to write over from its
start. Links are followed.

:func:`path_kind` answers what is at a path — absent, a regular file, a
directory, something else, or a path that could not be inspected, with the
``OSError`` that kept it from being inspected — without raising and without
opening anything. When following links, a path at which nothing can be reached,
including a dangling link or a link loop, is absent.
"""

from __future__ import annotations

import errno
import os
import stat
from dataclasses import dataclass
from typing import BinaryIO, Literal


#: Opening without blocking: a pipe raced in at a name is opened and let go.
#: OS-TEST(windows): Windows has no ``O_NONBLOCK``; there the stat before the
#: open is what keeps a device from being opened (windows-checklist.md,
#: "Opening a regular file").
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)

#: A terminal raced in at a name is not made the process's controlling terminal.
_NOCTTY = getattr(os, "O_NOCTTY", 0)

_BINARY = getattr(os, "O_BINARY", 0)

#: The mode a created file asks for, under the umask, as ``open`` creates one.
_CREATE_MODE = 0o666


class NotRegularFileError(OSError):
    """The path holds something other than a regular file: a directory, a
    pipe, a socket or a device. Raised with ``EINVAL`` and the reason
    ``"not a regular file"``."""


def _not_regular(path: str | os.PathLike[str]) -> NotRegularFileError:
    return NotRegularFileError(errno.EINVAL, "not a regular file", os.fspath(path))


def open_regular_file(
    path: str | os.PathLike[str], *, write: bool = False
) -> tuple[BinaryIO, os.stat_result]:
    """Open the regular file at ``path`` and hand it back unbuffered, with what
    its descriptor reported when it was opened.

    For a read the file must be there. For a write a missing file is created
    and an existing one is opened as it stands, its bytes neither emptied nor
    written: the caller writes over it from its start and cuts it to the new
    length. The descriptor is handed back blocking.

    Raises ``FileNotFoundError`` or ``NotADirectoryError`` where nothing is
    there to read, ``NotRegularFileError`` where something other than a regular
    file is, and the ``OSError`` of the stat or the open otherwise; a path no
    file can have, one with a NUL in it, raises the stat's ``ValueError``.
    """
    try:
        found = os.stat(path)
    except FileNotFoundError:
        if not write:
            raise
    else:
        if not stat.S_ISREG(found.st_mode):
            raise _not_regular(path)
    if write:
        descriptor = os.open(
            path, os.O_WRONLY | os.O_CREAT | _NONBLOCK | _NOCTTY | _BINARY, _CREATE_MODE
        )
    else:
        descriptor = os.open(path, os.O_RDONLY | _NONBLOCK | _NOCTTY | _BINARY)
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise _not_regular(path)
        if _NONBLOCK:
            os.set_blocking(descriptor, True)
        # Unbuffered, so what is read from the file is what the reader asks for
        # and no buffer's worth more.
        handle = open(descriptor, "wb" if write else "rb", buffering=0)
    except BaseException:
        os.close(descriptor)
        raise
    return handle, opened  # type: ignore[return-value]


#: What :func:`path_kind` found.
ABSENT = "absent"
FILE = "file"
DIRECTORY = "directory"
OTHER = "other"
UNREADABLE = "unreadable"

Kind = Literal["absent", "file", "directory", "other", "unreadable"]

#: The errnos that mean nothing can be reached at the path: nothing is there, a
#: component above it is no directory, or its links lead round in a loop. Every
#: other failure means something may be there and could not be inspected.
ABSENT_ERRNOS = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ELOOP})


@dataclass(frozen=True, slots=True)
class PathKind:
    """What is at a path. ``error`` is the ``OSError`` that kept an
    ``unreadable`` path from being inspected, and ``None`` otherwise."""

    kind: Kind
    error: OSError | None = None

    @property
    def is_file(self) -> bool:
        return self.kind == FILE

    @property
    def is_dir(self) -> bool:
        return self.kind == DIRECTORY

    @property
    def exists(self) -> bool:
        """Whether something was found there, of whatever kind; a path that
        could not be inspected is not known to be absent."""
        return self.kind != ABSENT


def path_kind(
    path: str | os.PathLike[str], *, unreadable: set | None = None,
    follow_symlinks: bool = True,
) -> PathKind:
    """What is at ``path``, telling "nothing here" from "cannot tell".

    Follow links by default. With ``follow_symlinks=False``, a link itself is
    ``OTHER``, even if nothing can be reached through it.

    ``Path.exists``, ``is_file`` and ``is_dir`` cannot draw that line: they
    answer ``False`` for ``ENOENT``, ``ENOTDIR``, ``EBADF`` and ``ELOOP``
    alike, and on some Python versions raise every other error. Here
    ``ENOENT``, ``ENOTDIR`` and ``ELOOP`` are absent: nothing can be reached at
    the path, as at a dangling link. Every other failure — ``EACCES`` in a
    directory that cannot be searched, ``EBADF``, whatever the file system
    raises — is a path that could not be inspected, recorded in ``unreadable``
    where it is given so a caller can name it.
    """
    try:
        info = os.stat(path) if follow_symlinks else os.lstat(path)
    except ValueError:
        return PathKind(ABSENT)
    except OSError as exc:
        if exc.errno in ABSENT_ERRNOS:
            return PathKind(ABSENT)
        if unreadable is not None:
            unreadable.add(path)
        return PathKind(UNREADABLE, exc)
    if stat.S_ISDIR(info.st_mode):
        return PathKind(DIRECTORY)
    if stat.S_ISREG(info.st_mode):
        return PathKind(FILE)
    return PathKind(OTHER)


__all__ = [
    "ABSENT",
    "ABSENT_ERRNOS",
    "DIRECTORY",
    "FILE",
    "Kind",
    "NotRegularFileError",
    "OTHER",
    "PathKind",
    "UNREADABLE",
    "open_regular_file",
    "path_kind",
]
