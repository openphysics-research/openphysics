"""Reading, writing and testing the files of a harness.

Every read, write and presence test the adapters make of a harness file — a
root guidance file, a staging copy or another file under
``.openphysics/generated/<harness>/`` and ``.openphysics/agents/<harness>/``,
a harness config file, a skill or agent file — goes through this module.

A file is opened only where it is a regular file
(:func:`openphysics.oscompat.regular_files.open_regular_file`): a pipe, a
socket, a device or a directory at the path, or at the far end of a link, is
never opened, and nothing waits on it. Links are followed. A read holds no
more than :data:`MAX_BYTES` of a file, and a file larger than that is refused
without being read through. A read answers the content or a :class:`Cannot`,
a write ``None`` or a :class:`Cannot`, and neither raises;
:func:`write_text_or_raise` alone raises, for the callers that report a file
they cannot write by its ``OSError``.

A :class:`Cannot` carries its kind — absent (for a read of a path at which
nothing can be reached: nothing there, a dangling link, a link loop), not a
regular file, larger than 16 MiB, not UTF-8 (for text), refused by the
operating system, or changed (for a replacement of a file that no longer
holds the bytes it was planned from) — and the exception behind it, so a
caller's sentence keeps the reason it shows for a file it cannot read or
write: the operating system's or the codec's own, or the words of the three
kinds no system error stands behind.

A text read and a text write treat line endings as ``Path.read_text`` and
``Path.write_text`` do. A write is made in place, through the path: a missing
file is created, and an existing one is written over from its start and then
cut to the new length, so a write that stops partway leaves the earlier bytes
after what it wrote.
:func:`read_text_exact` reads the text with its line endings as the file has
them. :func:`kind` answers what a path is without raising and without opening
it.

:func:`replace_bytes` puts new bytes in the place of a file a person shares
with OpenPhysics, so that a write that fails leaves the file whole: through a
link to the file it leads to, which stays a link; only while the file still
holds the bytes the write was planned from, which the caller names; and
through a temporary file beside it that carries its mode, and its owner, group
and extended attributes where the system lets it, and replaces it; a file it
creates takes the mode the caller names, where it names one. A file
with several names by hard link is written in place, so that the names
stay one file, and so is one whose directory takes no new file or whose
replacement the system refuses for a reason of permission or of place, and one
whose owner, group or extended attributes the temporary file cannot carry; a
write in place that fails puts the earlier bytes back where it can, and its
answer says where it could not.
:func:`replace_refusal` is its dry run: what refuses the write before
anything is written.

A link is the file or directory it leads to. Five functions are about links
and identity, and none of them raises: :func:`is_link` answers whether a path
is itself a link (a symlink or a junction); :func:`identity` which file or
directory a path leads to, and :func:`identities` that of each of several
paths; :func:`same_file` whether two paths lead to one; :func:`remove_link`
removes a link and leaves what it leads to.
"""

from __future__ import annotations

import errno
import hashlib
import io
import os
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterable, Literal

from openphysics.oscompat.regular_files import (
    ABSENT_ERRNOS,
    DIRECTORY,
    FILE,
    OTHER,
    UNREADABLE,
    NotRegularFileError,
    PathKind,
    open_regular_file,
    path_kind,
)

#: The largest file a read holds or a hash reads through.
MAX_BYTES = 16 * 1024 * 1024

#: How much of a file one piece of a read or a hash takes.
_PIECE = 1024 * 1024

#: The kinds of :class:`Cannot`.
ABSENT = "absent"
NOT_REGULAR = "not_regular"
TOO_LARGE = "too_large"
NOT_UTF8 = "not_utf8"
REFUSED = "refused"
CHANGED = "changed"

CannotKind = Literal["absent", "not_regular", "too_large", "not_utf8", "refused", "changed"]

#: The reasons, in words, of the three kinds no system error stands behind.
NOT_REGULAR_REASON = "not a regular file"
TOO_LARGE_REASON = "larger than 16 MiB"
CHANGED_REASON = "the file changed after OpenPhysics read it"


class TooLargeError(OSError):
    """A file larger than :data:`MAX_BYTES`, refused without being read
    through. Raised with ``EFBIG`` and the reason ``"larger than 16 MiB"``."""


class ChangedError(OSError):
    """A file that no longer holds the bytes a replacement was planned from,
    left as it stands. Raised with ``EAGAIN`` and :data:`CHANGED_REASON`."""


class NotPutBackError(OSError):
    """A write in place that failed and whose put-back failed too, so the file
    is not as it was. Carries the write's own ``errno``, a ``strerror`` that
    is :data:`NOT_PUT_BACK_REASON` over the write's reason, and that reason
    alone as :attr:`write_reason`, for a caller that words the put-back
    itself."""

    write_reason: str = ""


@dataclass(frozen=True, slots=True)
class Cannot:
    """Why a harness file could not be read or written.

    ``error`` is the exception behind it: the ``OSError`` of the operating
    system, the ``UnicodeError`` of the codec, or, for the three kinds no
    system error stands behind, an ``OSError`` whose ``strerror`` is the
    reason in words (:class:`NotRegularFileError`, :class:`TooLargeError`,
    :class:`ChangedError`). A write in place whose put-back failed carries a
    :class:`NotPutBackError`.
    """

    kind: CannotKind
    path: Path
    error: Exception

    @property
    def reason(self) -> str:
        """The reason as the sentences show the operating system's:
        ``strerror`` for a system error, the reason in words for a file that is
        not a regular file, is larger than 16 MiB or changed, and the codec's
        own message for a file that is not UTF-8."""
        if isinstance(self.error, OSError):
            return self.error.strerror or str(self.error)
        return str(self.error)

    @property
    def detail(self) -> str:
        """The reason as the sentences show an exception whole: ``str`` of the
        exception, and the reason in words for a file that is not a regular
        file, is larger than 16 MiB or changed."""
        if self.kind in (NOT_REGULAR, TOO_LARGE, CHANGED):
            return self.reason
        return str(self.error)

    def as_oserror(self) -> OSError:
        """The ``OSError`` a caller that raises for a file it cannot read or
        write raises: the one behind it, or, for a text that cannot be encoded
        or decoded, one carrying the codec's message."""
        if isinstance(self.error, OSError):
            return self.error
        return OSError(errno.EINVAL, str(self.error), os.fspath(self.path))


def kind(path: str | os.PathLike[str], *, unreadable: set | None = None) -> PathKind:
    """What is at ``path``, following links, without raising and without
    opening it: absent (nothing can be reached there, a link loop among them),
    a regular file, a directory, something else, or a path that could not be
    inspected, with the ``OSError`` that kept it from being inspected,
    recorded in ``unreadable`` where it is given."""
    return path_kind(path, unreadable=unreadable)


def is_link(path: str | os.PathLike[str]) -> bool:
    """Whether ``path`` is itself a link, a symlink or a junction, whatever
    it leads to and whether it leads anywhere; ``False`` for a path that is
    none, cannot be inspected or no file can have."""
    try:
        return os.path.islink(path) or os.path.isjunction(path)
    except (OSError, ValueError):
        return False


def identity(path: str | os.PathLike[str]) -> tuple[int, int] | None:
    """The file or directory ``path`` leads to, following links, as its device
    and inode; ``None`` where nothing can be reached there, it cannot be
    inspected, or the file system reports no inode for it. Two paths with one
    identity are one file or directory."""
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        return None
    if info.st_ino == 0:
        # OS-TEST(windows): a file system that reports no inode (some network
        # volumes) gives no identity, and the callers go by name
        # (windows-checklist.md, "A link at a harness location").
        return None
    return (info.st_dev, info.st_ino)


def identities(paths: Iterable[str | os.PathLike[str]]) -> set[tuple[int, int]]:
    """The :func:`identity` of each of ``paths`` that has one."""
    found = (identity(path) for path in paths)
    return {each for each in found if each is not None}


def same_file(first: str | os.PathLike[str], second: str | os.PathLike[str]) -> bool:
    """Whether two paths lead to one file or directory: by their
    :func:`identity` where both have one, by the resolved path otherwise;
    ``False`` where either cannot be inspected."""
    try:
        found = (kind(first), kind(second))
        if any(each.error is not None for each in found):
            return False
        both = (identity(first), identity(second))
        if both[0] is not None and both[1] is not None:
            return both[0] == both[1]
        return os.path.realpath(first) == os.path.realpath(second)
    except (OSError, ValueError):
        return False


def remove_link(path: str | os.PathLike[str]) -> OSError | None:
    """Remove the link at ``path`` itself, leaving what it leads to as it
    stands: a junction by removing the directory entry, a symlink by
    unlinking it. ``None`` once it is gone, or the ``OSError`` that kept it."""
    try:
        if os.path.isjunction(path):
            # OS-TEST(windows): a junction is removed as an empty directory is,
            # which leaves its target (windows-checklist.md, "A link at a
            # harness location").
            os.rmdir(path)
        else:
            os.unlink(path)
    except OSError as exc:
        return exc
    except ValueError as exc:
        # A path no file can have, such as one with a NUL in it.
        return OSError(errno.EINVAL, str(exc), os.fspath(path))
    return None


def _cannot_open(path: Path, exc: BaseException, *, write: bool) -> Cannot:
    """Why ``path`` could not be opened. For a read, a path at which nothing
    can be reached is absent; for a write, which creates an absent file, every
    error the system raises is its refusal, a link loop among them."""
    if isinstance(exc, NotRegularFileError):
        return Cannot(NOT_REGULAR, path, exc)
    if isinstance(exc, ValueError):
        # A path no file can have, such as one with a NUL in it.
        return Cannot(ABSENT if not write else REFUSED, path, OSError(errno.EINVAL, str(exc)))
    assert isinstance(exc, OSError)
    if not write and exc.errno in ABSENT_ERRNOS:
        return Cannot(ABSENT, path, exc)
    return Cannot(REFUSED, path, exc)


def _too_large(path: Path) -> Cannot:
    return Cannot(TOO_LARGE, path, TooLargeError(errno.EFBIG, TOO_LARGE_REASON, os.fspath(path)))


def read_bytes(path: str | os.PathLike[str]) -> bytes | Cannot:
    """The bytes of the regular file at ``path``, or why they cannot be read:
    absent where nothing can be reached at the path, a link loop among them.

    A file whose descriptor reports more than :data:`MAX_BYTES` is refused
    unread, and one that yields more than that is refused once it has, with no
    more than one byte past the bound read.
    """
    file_path = Path(path)
    try:
        handle, opened = open_regular_file(file_path)
    except (OSError, ValueError) as exc:
        return _cannot_open(file_path, exc, write=False)
    try:
        with handle:
            if opened.st_size > MAX_BYTES:
                return _too_large(file_path)
            pieces: list[bytes] = []
            total = 0
            while True:
                piece = handle.read(min(_PIECE, MAX_BYTES + 1 - total))
                if not piece:
                    break
                total += len(piece)
                if total > MAX_BYTES:
                    return _too_large(file_path)
                pieces.append(piece)
    except OSError as exc:
        return Cannot(REFUSED, file_path, exc)
    return b"".join(pieces)


def read_text(path: str | os.PathLike[str]) -> str | Cannot:
    """The UTF-8 text of the regular file at ``path``, its line endings read
    as ``Path.read_text`` reads them (``\\r\\n`` and a lone ``\\r`` as
    ``\\n``), or why it cannot be read."""
    data = read_bytes(path)
    if isinstance(data, Cannot):
        return data
    try:
        return io.TextIOWrapper(io.BytesIO(data), encoding="utf-8").read()
    except UnicodeDecodeError as exc:
        return Cannot(NOT_UTF8, Path(path), exc)


def read_text_exact(path: str | os.PathLike[str]) -> str | Cannot:
    """The UTF-8 text of the regular file at ``path`` with its line endings as
    the file has them, so that the text encoded is the file's bytes, or why it
    cannot be read."""
    data = read_bytes(path)
    if isinstance(data, Cannot):
        return data
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        return Cannot(NOT_UTF8, Path(path), exc)


def _write_all(handle: BinaryIO, data: bytes) -> None:
    """Write every byte of ``data`` to ``handle``, which may take part of what
    it is given at a time."""
    view = memoryview(data)
    while view:
        written = handle.write(view)
        view = view[written:]


def _write_over(handle: BinaryIO, data: bytes) -> None:
    """Write ``data`` over the open file from its start, and then cut the file
    to the length of ``data``: the file is not emptied first, so a write that
    stops partway leaves the earlier bytes after what it wrote."""
    _write_all(handle, data)
    handle.truncate(len(data))


def write_bytes(path: str | os.PathLike[str], data: bytes) -> Cannot | None:
    """Write ``data`` into the regular file at ``path``, in place, creating it
    where nothing is there; ``None`` once it is written, or why it cannot be.

    An existing file is written over from its start and then cut to the length
    of ``data`` (:func:`_write_over`). Nothing is written where the path holds
    something other than a regular file.
    """
    file_path = Path(path)
    try:
        handle, _opened = open_regular_file(file_path, write=True)
    except (OSError, ValueError) as exc:
        return _cannot_open(file_path, exc, write=True)
    try:
        with handle:
            _write_over(handle, data)
    except OSError as exc:
        return Cannot(REFUSED, file_path, exc)
    return None


def write_text(path: str | os.PathLike[str], text: str) -> Cannot | None:
    """Write ``text`` as UTF-8 into the regular file at ``path``, its line
    endings written as ``Path.write_text`` writes them, in place, creating it
    where nothing is there; ``None`` once it is written, or why it cannot be.
    A text that cannot be encoded is refused before the file is opened."""
    encoded = encode_text(path, text)
    if isinstance(encoded, Cannot):
        return encoded
    return write_bytes(path, encoded)


def encode_text(path: str | os.PathLike[str], text: str) -> bytes | Cannot:
    """``text`` as :func:`write_text` writes it into the file at ``path``:
    UTF-8, its ``\\n`` in the host's line ending; ``not_utf8`` for a text that
    cannot be encoded."""
    try:
        return (text if os.linesep == "\n" else text.replace("\n", os.linesep)).encode("utf-8")
    except UnicodeEncodeError as exc:
        return Cannot(NOT_UTF8, Path(path), exc)


def write_text_or_raise(path: str | os.PathLike[str], text: str) -> None:
    """:func:`write_text`, raising the exception behind a :class:`Cannot`: the
    ``OSError`` of a file that cannot be written."""
    cannot = write_text(path, text)
    if cannot is not None:
        raise cannot.as_oserror()


# --- replacing a file -------------------------------------------------------

#: The errnos of a temporary file that cannot be created, or of a replacement
#: the system refuses, for a reason of permission or of place: the write is
#: made in place instead.
_IN_PLACE_ERRNOS = frozenset(
    {errno.EACCES, errno.EPERM, errno.EROFS, errno.EBUSY, errno.EXDEV}
)

_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_NOCTTY = getattr(os, "O_NOCTTY", 0)
_BINARY = getattr(os, "O_BINARY", 0)


def _refused(path: Path, error: OSError) -> Cannot:
    return Cannot(REFUSED, path, error)


def _system_error(code: int, path: Path) -> OSError:
    return OSError(code, os.strerror(code), os.fspath(path))


def _write_target(path: Path) -> tuple[Path, os.stat_result | None] | Cannot:
    """The file a replacement of ``path`` lands on — the one a link leads to
    — with what its stat reported, ``None`` for a file the write would create;
    or why the write is refused.

    A link that leads nowhere is the file the write would create; a loop of
    links is refused, and so is a path that cannot be inspected. A target that
    is there must be a regular file the account may write, which is asked by
    opening it for writing without emptying it: that changes neither its bytes
    nor its modification time. A missing target needs a directory that takes a
    new file.
    """
    try:
        target = Path(os.path.realpath(path))
        info: os.stat_result | None = os.stat(target)
    except ValueError as exc:
        # A path no file can have, such as one with a NUL in it.
        return _refused(path, OSError(errno.EINVAL, str(exc), os.fspath(path)))
    except OSError as exc:
        if exc.errno not in (errno.ENOENT, errno.ENOTDIR):
            return _refused(path, exc)
        info = None
    if info is None:
        directory = target.parent
        try:
            found = os.stat(directory)
        except OSError as exc:
            return _refused(path, exc)
        if not stat.S_ISDIR(found.st_mode):
            return _refused(path, _system_error(errno.ENOTDIR, directory))
        if not os.access(directory, os.W_OK | os.X_OK):
            return _refused(path, _system_error(errno.EACCES, directory))
        return target, None
    if not stat.S_ISREG(info.st_mode):
        return Cannot(
            NOT_REGULAR, path, NotRegularFileError(errno.EINVAL, NOT_REGULAR_REASON, os.fspath(path))
        )
    try:
        descriptor = os.open(target, os.O_WRONLY | _NONBLOCK | _NOCTTY | _BINARY)
    except OSError as exc:
        return _refused(path, exc)
    os.close(descriptor)
    return target, info


def replace_refusal(path: str | os.PathLike[str]) -> Cannot | None:
    """What refuses a replacement of the file at ``path``, or ``None`` where
    nothing does; nothing is written.

    The dry run of :func:`replace_bytes` and its first step: the path resolved
    as the write resolves it, a target that is there and is no regular file
    refused (``not_regular``), a file the account may not write refused, a
    missing file refused where its directory is missing or takes no new file.
    Only "nothing there" is absent; a path that cannot be inspected, and a loop
    of links, is refused. A directory that takes no new file beside a file
    that is there is no refusal: the write is then made in place.
    """
    found = _write_target(Path(path))
    return found if isinstance(found, Cannot) else None


def _changed(path: Path, target: Path, expected: bytes | None) -> Cannot | None:
    """``changed`` where ``target`` no longer holds ``expected`` (``None``: a
    file that was absent), the read's own answer where it cannot be read, and
    ``None`` otherwise."""
    current = read_bytes(target)
    if isinstance(current, Cannot):
        if current.kind != ABSENT:
            return Cannot(current.kind, path, current.error)
        current = None
    if current == expected:
        return None
    return Cannot(CHANGED, path, ChangedError(errno.EAGAIN, CHANGED_REASON, os.fspath(path)))


def _set_mode(handle: int, temporary: Path, mode: int) -> None:
    """Give the open temporary file exactly ``mode``, which the umask may
    have narrowed at its creation."""
    # OS-TEST(windows): Python 3.13 and later have ``fchmod`` on Windows, where
    # a mode sets or clears the read-only attribute alone; an earlier Python
    # sets it through the name (windows-checklist.md, "A shared file replaced
    # through a temporary file").
    if hasattr(os, "fchmod"):
        os.fchmod(handle, mode)
    else:
        os.chmod(temporary, mode)


#: The errnos of a mode the temporary file cannot take, for a reason of
#: permission or for want of support: the write is made in place.
_MODE_IN_PLACE_ERRNOS = _IN_PLACE_ERRNOS | {errno.ENOTSUP, errno.ENOSYS, errno.EINVAL}

#: The errnos of a temporary file that cannot be created beside the target: a
#: reason of permission or of place, or a name too long for the directory.
_CREATE_IN_PLACE_ERRNOS = _IN_PLACE_ERRNOS | {errno.ENAMETOOLONG}


class _CannotCarry(Exception):
    """What the file carries beside its bytes cannot be given to the
    temporary file: the write is to be made in place."""


#: The errnos of an owner, a group or an attribute the temporary file cannot
#: take, for a reason of permission or for want of support, or a value the
#: file system will not hold: the write is made in place. Every other failure
#: while they are carried, a full disk or quota among them, is the answer.
_CARRY_IN_PLACE_ERRNOS = frozenset(
    {errno.EPERM, errno.EACCES, errno.ENOTSUP, errno.ENOSYS, errno.EINVAL, errno.E2BIG, errno.ERANGE}
)


def _carry(handle: int, temporary: Path, target: Path, info: os.stat_result) -> None:
    """Give the open temporary file what the file it replaces carries beside
    its bytes: its owner and group where they differ from the temporary
    file's, its extended attributes where the platform's Python can list them
    (a POSIX ACL is one), and its mode. Raises :class:`_CannotCarry` for what
    cannot be carried (:data:`_CARRY_IN_PLACE_ERRNOS`,
    :data:`_MODE_IN_PLACE_ERRNOS`), and the ``OSError`` of any other failure
    while the owner, the group, an attribute or the mode is carried, a full
    disk or quota among them."""
    own = os.fstat(handle)
    owner = info.st_uid if info.st_uid != own.st_uid else -1
    group = info.st_gid if info.st_gid != own.st_gid else -1
    if owner != -1 or group != -1:
        if not hasattr(os, "fchown"):
            raise _CannotCarry()
        try:
            os.fchown(handle, owner, group)
        except OSError as exc:
            if exc.errno in _CARRY_IN_PLACE_ERRNOS:
                raise _CannotCarry() from exc
            raise
    # OS-TEST(macos): Python has no ``listxattr`` on macOS, so a file's
    # extended attributes and its ACL are not carried there
    # (macos-checklist.md, "A shared file replaced through a temporary file").
    if hasattr(os, "listxattr"):
        try:
            _carry_attributes(handle, target)
        except OSError as exc:
            if exc.errno in _CARRY_IN_PLACE_ERRNOS:
                raise _CannotCarry() from exc
            raise
    try:
        _set_mode(handle, temporary, stat.S_IMODE(info.st_mode))
    except OSError as exc:
        if exc.errno in _MODE_IN_PLACE_ERRNOS:
            raise _CannotCarry() from exc
        raise


def _give_mode(handle: int, temporary: Path, mode: int) -> None:
    """Give the open temporary file of a file the write creates ``mode``.
    Raises :class:`_CannotCarry` for a mode it cannot take
    (:data:`_MODE_IN_PLACE_ERRNOS`), and the ``OSError`` of any other
    failure."""
    try:
        _set_mode(handle, temporary, mode)
    except OSError as exc:
        if exc.errno in _MODE_IN_PLACE_ERRNOS:
            raise _CannotCarry() from exc
        raise


def _carry_attributes(handle: int, target: Path) -> None:
    """Make the temporary file's extended attributes the target's: each of the
    target's whose value differs is set, and each the target has not is
    removed. A file system that keeps none has none to carry."""
    unsupported = (errno.ENOTSUP, errno.ENOSYS)
    try:
        names = os.listxattr(target)
    except OSError as exc:
        if exc.errno not in unsupported:
            raise
        names = []
    wanted = {name: os.getxattr(target, name) for name in names}
    try:
        present = os.listxattr(handle)
    except OSError as exc:
        if exc.errno in unsupported and not wanted:
            return
        raise
    for name in present:
        if name not in wanted:
            os.removexattr(handle, name)
    for name, value in wanted.items():
        if name not in present or os.getxattr(handle, name) != value:
            os.setxattr(handle, name, value)


#: What follows the reason of a write in place that failed and whose put-back
#: failed too.
NOT_PUT_BACK_REASON = "{reason}; the file could not be put back as it was"


def _in_place(
    path: Path, target: Path, data: bytes, expected: bytes | None, mode: int | None = None
) -> Cannot | None:
    """The write made in place, once the target still holds ``expected``.

    A file the write creates is given ``mode`` where one is named and the
    system lets it. A write that fails puts the earlier bytes, ``expected``,
    back where it can; a file that was absent is removed again
    (:func:`_put_back`, which leaves a file the write did not change as it
    stands) — and answers the write's own error, its reason followed by
    :data:`NOT_PUT_BACK_REASON`'s words where the file could not be put
    back."""
    changed = _changed(path, target, expected)
    if changed is not None:
        return changed
    cannot = write_bytes(path, data)
    if cannot is None:
        if expected is None and mode is not None:
            try:
                os.chmod(target, mode)
            except OSError:
                pass
        return None
    if _put_back(path, target, data, expected):
        return Cannot(cannot.kind, path, cannot.error)
    return Cannot(cannot.kind, path, _not_put_back(cannot.error, path))


def _not_put_back(error: Exception, path: Path) -> NotPutBackError:
    """``error`` as a :class:`NotPutBackError`, with
    :data:`NOT_PUT_BACK_REASON`'s words after its reason."""
    if isinstance(error, OSError):
        reason = error.strerror or str(error)
        code = error.errno if error.errno is not None else errno.EIO
    else:
        reason, code = str(error), errno.EIO
    failed = NotPutBackError(code, NOT_PUT_BACK_REASON.format(reason=reason), os.fspath(path))
    failed.write_reason = reason
    return failed


def _left_by_the_write(current: bytes, data: bytes, earlier: bytes) -> bool:
    """Whether ``current`` is what a write in place of ``data`` over
    ``earlier`` (``b""`` for a file the write created) leaves where it fails:
    a beginning of ``data`` followed by the rest of ``earlier``, the write
    having stopped partway or its cut having failed, or ``data`` whole."""
    if current == data:
        return True
    reach = min(len(current), len(data))
    # The longest beginning ``current`` shares with ``data``, found by halves
    # over views of the two, so no byte is copied.
    shared, low, high = memoryview(current), 0, reach
    wanted = memoryview(data)
    while low < high:
        middle = (low + high + 1) // 2
        if shared[:middle] == wanted[:middle]:
            low = middle
        else:
            high = middle - 1
    return current[low:] == earlier[low:]


def _put_back(path: Path, target: Path, data: bytes, earlier: bytes | None) -> bool:
    """Put the earlier bytes back after a write in place of ``data`` that
    failed, only while the file holds what the failed write leaves — a
    beginning of ``data`` followed by the rest of the earlier bytes
    (:func:`_left_by_the_write`) — so that a file the write did not change,
    or one holding anything else, a person's save that landed meanwhile,
    stands; so does a path that holds no regular file any more, nothing or a
    directory that another writer put there.

    A file that was there is written with the earlier bytes from its start
    and then cut to their length, so it is not emptied on the way; one that
    was absent and the write created is removed. Answers whether the file is
    as it was or as another writer left it: ``False`` where the file cannot
    be read to tell, and where the put-back failed and the file, read once
    more, is not as it was."""
    current = read_bytes(target)
    if isinstance(current, Cannot):
        return current.kind in (ABSENT, NOT_REGULAR)
    if current == earlier:
        return True
    if not _left_by_the_write(current, data, earlier or b""):
        return True
    if earlier is None:
        try:
            os.unlink(target)
        except OSError:
            return _as_it_was(target, None)
        return True
    if _overwrite(path, earlier) is None:
        return True
    return _as_it_was(target, earlier)


def _as_it_was(target: Path, earlier: bytes | None) -> bool:
    """Whether ``target``, read once more after a put-back that failed, is as
    it was: it holds ``earlier``, or nothing is there where it was absent."""
    current = read_bytes(target)
    if isinstance(current, Cannot):
        return current.kind == ABSENT and earlier is None
    return current == earlier


def _overwrite(path: Path, data: bytes) -> OSError | None:
    """Write ``data`` over the start of the regular file at ``path``, and then
    cut it to the length of ``data``; ``None`` once it is written, or the
    ``OSError`` that stopped it."""
    try:
        descriptor = os.open(path, os.O_WRONLY | _NONBLOCK | _NOCTTY | _BINARY)
    except OSError as exc:
        return exc
    except ValueError as exc:
        return OSError(errno.EINVAL, str(exc), os.fspath(path))
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise _system_error(errno.EINVAL, path)
        if _NONBLOCK:
            os.set_blocking(descriptor, True)
        stream = open(descriptor, "wb", buffering=0)
    except OSError as exc:
        os.close(descriptor)
        return exc
    try:
        with stream:
            _write_over(stream, data)
    except OSError as exc:
        return exc
    return None


def replace_bytes(
    path: str | os.PathLike[str],
    data: bytes,
    *,
    expected: bytes | None,
    mode: int | None = None,
) -> Cannot | None:
    """Put ``data`` in the place of the file ``path`` leads to; ``None`` once
    it is there, or why it is not, the file then as it was.

    ``expected`` is what the caller planned the write from: the bytes it read,
    or ``None`` for a file that was absent. ``mode`` is the mode a file the
    write creates takes, exactly; without it a created file has ``0o666``
    under the umask, and a file that is there keeps its own. In order: the
    target is resolved
    and refused as :func:`replace_refusal` refuses it; the target must hold
    ``expected``, else the answer is ``changed``; a target
    with more than one hard link is written in place (:func:`write_bytes`), so
    the names stay one file; otherwise a temporary file is created beside the
    target, exclusively (for a file the write creates, with ``0o666`` under
    the umask where no ``mode`` is named and with ``0o600`` where one is, so
    that no one else may read it before it has the mode), is given
    the target's owner and group where they differ from its own, its extended
    attributes where the platform's Python can list them, and its mode (for a
    file the write creates, ``mode``), is
    written, flushed and synced, the target is compared with ``expected`` once
    more, and the temporary file replaces it. A link stays a link.

    The write is made in place, once the target still holds ``expected``,
    where the temporary file cannot be created for a reason of permission or
    of place (``EACCES``, ``EPERM``, ``EROFS``, ``EBUSY``, ``EXDEV``) or a
    name too long for the directory; where the owner, the group or an
    attribute cannot be carried (``EPERM``, ``EACCES``, ``ENOTSUP``,
    ``ENOSYS``, ``EINVAL``, ``E2BIG``, ``ERANGE``), or the mode cannot be set
    for a reason of permission or of place or for want of support
    (``ENOTSUP``, ``ENOSYS``, ``EINVAL``); and where the replacement is
    refused for a reason of permission or of place. A write in place that
    fails puts the earlier bytes back where it can, only while the file holds
    what the failed write left, and answers its own error, whose reason says
    so where the file could not be put back. A failure of any other kind, a
    full disk among them, is the answer, and the file is as it was. The
    temporary file is removed on every path that does not replace.
    """
    file_path = Path(path)
    found = _write_target(file_path)
    if isinstance(found, Cannot):
        return found
    target, info = found
    changed = _changed(file_path, target, expected)
    if changed is not None:
        return changed
    if info is not None and info.st_nlink > 1:
        return _in_place(file_path, target, data, expected)
    answer = _through_temporary(file_path, target, info, data, expected, mode)
    if isinstance(answer, _InPlace):
        # The temporary file is gone by now.
        return _in_place(file_path, target, data, expected, mode)
    return answer


class _InPlace:
    """The answer of a replacement that is to be made in place instead."""


def _through_temporary(
    path: Path,
    target: Path,
    info: os.stat_result | None,
    data: bytes,
    expected: bytes | None,
    mode: int | None = None,
) -> Cannot | _InPlace | None:
    """The replacement of ``target`` through a temporary file beside it, which
    is removed on every path that does not replace. A temporary file for a
    target that is absent is created with no access for others and then given
    ``mode`` exactly, where one is named."""
    temporary = target.with_name(f".{target.name}.{secrets.token_hex(8)}.tmp")
    if info is not None:
        create_mode = stat.S_IMODE(info.st_mode)
    else:
        create_mode = 0o666 if mode is None else 0o600
    created = False
    replaced = False
    try:
        try:
            handle = os.open(
                temporary,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOCTTY | _BINARY,
                create_mode,
            )
        except OSError as exc:
            if exc.errno in _CREATE_IN_PLACE_ERRNOS:
                return _InPlace()
            return _refused(path, exc)
        created = True
        try:
            if info is not None:
                _carry(handle, temporary, target, info)
            elif mode is not None:
                _give_mode(handle, temporary, mode)
        except _CannotCarry:
            os.close(handle)
            return _InPlace()
        except OSError as exc:
            os.close(handle)
            return _refused(path, exc)
        try:
            with open(handle, "wb", buffering=0) as stream:
                _write_all(stream, data)
                os.fsync(stream.fileno())
        except OSError as exc:
            return _refused(path, exc)
        changed = _changed(path, target, expected)
        if changed is not None:
            return changed
        try:
            # OS-TEST(windows): Windows refuses the replacement of a file
            # another program holds open without delete sharing; the write is
            # then made in place (windows-checklist.md, "A shared file
            # replaced through a temporary file").
            os.replace(temporary, target)
        except OSError as exc:
            if exc.errno in _IN_PLACE_ERRNOS:
                return _InPlace()
            return _refused(path, exc)
        replaced = True
        return None
    finally:
        if created and not replaced:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def file_hash(path: str | os.PathLike[str]) -> str | Cannot:
    """The SHA-256 of the regular file at ``path``, hashed in pieces and
    holding none of it whole, or why it cannot be hashed. A file over
    :data:`MAX_BYTES` is refused without being read through."""
    file_path = Path(path)
    try:
        handle, opened = open_regular_file(file_path)
    except (OSError, ValueError) as exc:
        return _cannot_open(file_path, exc, write=False)
    digest = hashlib.sha256()
    try:
        with handle:
            if opened.st_size > MAX_BYTES:
                return _too_large(file_path)
            total = 0
            while True:
                piece = handle.read(min(_PIECE, MAX_BYTES + 1 - total))
                if not piece:
                    break
                total += len(piece)
                if total > MAX_BYTES:
                    return _too_large(file_path)
                digest.update(piece)
    except OSError as exc:
        return Cannot(REFUSED, file_path, exc)
    return digest.hexdigest()


__all__ = [
    "ABSENT",
    "CHANGED",
    "CHANGED_REASON",
    "Cannot",
    "ChangedError",
    "DIRECTORY",
    "FILE",
    "MAX_BYTES",
    "NOT_REGULAR",
    "NOT_REGULAR_REASON",
    "NOT_UTF8",
    "NotPutBackError",
    "OTHER",
    "PathKind",
    "REFUSED",
    "TOO_LARGE",
    "TOO_LARGE_REASON",
    "TooLargeError",
    "UNREADABLE",
    "encode_text",
    "file_hash",
    "identities",
    "identity",
    "is_link",
    "kind",
    "read_bytes",
    "read_text",
    "read_text_exact",
    "remove_link",
    "replace_bytes",
    "replace_refusal",
    "same_file",
    "write_bytes",
    "write_text",
    "write_text_or_raise",
]
