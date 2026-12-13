"""What can stand at a harness file's path in place of a regular file, for the
tests of the adapters' reads and writes.

A named pipe (made by the sharing tests' `named_pipe`, so `returns_within`
releases a reader left waiting on it), a link to `/dev/zero` (a device node
cannot be made without privilege), a sparse regular file over the harness-file
module's bound, a link loop, and a link into a directory that cannot be
searched; for the capabilities' tests of a path that cannot be inspected, a
directory locked to a mode, the host's word on whether a mode binds, and one
path whose stat fails; and, for the tests of a write that fails partway, a
disk that is full once a number of bytes are written.
"""

from __future__ import annotations

import builtins
import errno
import os
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from openphysics.providers import _harness_files

_SHARING_TESTS = Path(__file__).resolve().parents[1] / "sharing"
if str(_SHARING_TESTS) not in sys.path:
    sys.path.insert(0, str(_SHARING_TESTS))

from read_spies import named_pipe, returns_within  # noqa: E402

POSIX = os.name == "posix"
ROOT = POSIX and os.geteuid() == 0

needs_posix = pytest.mark.skipif(
    not POSIX or not Path("/dev/zero").exists(),
    reason="named pipes, links and /dev/zero are POSIX here",
)
needs_unsearchable = pytest.mark.skipif(
    not POSIX or ROOT, reason="needs a directory the user cannot search"
)


def fifo(path: Path) -> Path:
    """A named pipe at ``path``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    return named_pipe(path)


def fifo_link(path: Path) -> Path:
    """A link at ``path`` to a named pipe beside the project's own files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    target = named_pipe(path.with_name(path.name + ".pipe"))
    path.symlink_to(target)
    return path


def zero_link(path: Path) -> Path:
    """A link at ``path`` to ``/dev/zero``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to("/dev/zero")
    return path


def over_bound(path: Path) -> Path:
    """A sparse regular file at ``path``, one byte over the bound."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        handle.truncate(_harness_files.MAX_BYTES + 1)
    return path


def loop(path: Path) -> Path:
    """A link at ``path`` to a partner link beside it that leads back to
    ``path``: nothing can be reached through either."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partner = path.with_name(path.name + ".partner")
    path.symlink_to(partner.name)
    partner.symlink_to(path.name)
    return path


#: Each hostile thing by name, made at a path.
HOSTILE: dict[str, Callable[[Path], Path]] = {
    "fifo": fifo,
    "fifo_link": fifo_link,
    "zero_link": zero_link,
    "over_bound": over_bound,
    "loop": loop,
}


def still_standing(path: Path, kind: str) -> bool:
    """Whether what ``HOSTILE[kind]`` made at ``path`` is still there, as it
    was made."""
    import stat

    try:
        if kind == "fifo":
            return stat.S_ISFIFO(os.lstat(path).st_mode)
        if kind in ("fifo_link", "zero_link", "loop"):
            return path.is_symlink()
        if kind == "over_bound":
            return path.stat().st_size == _harness_files.MAX_BYTES + 1
    except OSError:
        return False
    raise ValueError(kind)


@contextmanager
def locked(directory: Path, mode: int = 0) -> Iterator[Path]:
    """``directory`` made, then given ``mode`` for the block (by default none:
    unsearchable; ``0o311`` can be searched and not listed), then searchable
    again."""
    directory.mkdir(parents=True, exist_ok=True)
    directory.chmod(mode)
    try:
        yield directory
    finally:
        directory.chmod(0o755)


def _modes_are_enforced() -> bool:
    """Whether this host keeps the user out of a directory of mode 0: not so
    for the superuser, for a user modes do not bind, or on a file system that
    ignores them."""
    if not POSIX:
        return False
    with tempfile.TemporaryDirectory() as folder:
        probe = Path(folder) / "probe"
        probe.mkdir()
        (probe / "inside").write_text("probe")
        probe.chmod(0)
        try:
            os.stat(probe / "inside")
        except PermissionError:
            return True
        except OSError:
            return False
        finally:
            probe.chmod(0o755)
    return False


needs_enforced_modes = pytest.mark.skipif(
    not _modes_are_enforced(), reason="needs a directory the user cannot search"
)


def failing_stat(
    monkeypatch: pytest.MonkeyPatch, path: Path, error: int = errno.EIO
) -> None:
    """``os.stat`` of ``path`` alone fails with ``error``, as a network file
    system's can; every other path is stat'ed as it is. ``path_kind``,
    ``Path.exists`` and its kin stat through it, and so do the ``os.path``
    tests on POSIX; on Windows, CPython 3.12 and later answer
    ``os.path.exists``, ``isfile`` and ``isdir`` through functions of their own
    that do not."""
    target = os.fspath(path)
    real = os.stat

    def stat(candidate: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if not isinstance(candidate, int) and os.fspath(candidate) == target:
            raise OSError(error, os.strerror(error), target)
        return real(candidate, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)


def link_into(path: Path, directory: Path) -> Path:
    """A link at ``path`` to a file of the same name in ``directory``, which
    is given a regular file there before it is locked."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / path.name).write_text("{}\n", encoding="utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(directory / path.name)
    return path


class _FullAfter:
    """A write stream that takes ``room`` bytes in all and then raises
    ``ENOSPC``, as a disk that fills does."""

    def __init__(self, stream: Any, room: list[int]) -> None:
        self._stream = stream
        self._room = room

    def write(self, data: Any) -> int:
        if self._room[0] <= 0:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        written = self._stream.write(bytes(memoryview(data)[: self._room[0]]))
        self._room[0] -= written
        return written

    def __enter__(self) -> "_FullAfter":
        return self

    def __exit__(self, *exc: object) -> None:
        self._stream.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


def full_after(
    monkeypatch: pytest.MonkeyPatch, room: int, *, skip: int = 0, streams: int | None = None
) -> None:
    """Every file opened for writing by its descriptor — the harness-file
    module's write in place and its temporary file alike — takes ``room``
    bytes in all, written to the file, and then raises ``ENOSPC``. With
    ``skip``, that many such files are first written whole; with ``streams``,
    only that many after them meet the full disk, and the ones after are
    written whole again (a put-back after the disk freed)."""
    real = builtins.open
    left = [room]
    seen = [0]

    def opened(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        stream = real(file, mode, *args, **kwargs)
        if isinstance(file, int) and "w" in mode:
            seen[0] += 1
            faulted = seen[0] - skip
            if faulted >= 1 and (streams is None or faulted <= streams):
                return _FullAfter(stream, left)
        return stream

    monkeypatch.setattr(builtins, "open", opened)


def temporaries(directory: Path) -> list[str]:
    """The names of the temporary files a replacement leaves in
    ``directory``."""
    return sorted(
        entry.name
        for entry in directory.iterdir()
        if entry.name.startswith(".") and entry.name.endswith(".tmp")
    )


__all__ = [
    "HOSTILE",
    "POSIX",
    "ROOT",
    "failing_stat",
    "full_after",
    "temporaries",
    "fifo",
    "fifo_link",
    "link_into",
    "locked",
    "loop",
    "named_pipe",
    "needs_enforced_modes",
    "needs_posix",
    "needs_unsearchable",
    "over_bound",
    "returns_within",
    "still_standing",
    "zero_link",
]
