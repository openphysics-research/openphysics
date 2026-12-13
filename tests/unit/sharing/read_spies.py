"""Spies on the opens and reads of one origin file, whatever opens it.

An audit hook counts every open of the file by its path — `open`, `io.open`
and `os.open` raise the same event — so a count holds whichever function the
code under test reads through. A wrapper on `open` — `builtins.open`, and
`io.open`, which `Path.read_bytes` calls — hands each handle on the file,
opened by its path or by a descriptor on it, to a wrapper of the test's own,
which is how the bytes read are counted.

`returns_within` runs a call in a thread with a deadline, and on a timeout
releases a reader left waiting on a named pipe `named_pipe` made, so no thread
stays blocked for the rest of the worker.
"""

from __future__ import annotations

import builtins
import errno
import io
import os
import stat
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest


@dataclass
class Reads:
    opens: int = 0
    sizes: list[int] = field(default_factory=list)

    @property
    def total(self) -> int:
        return sum(self.sizes)


#: The listeners the audit hook calls with each path opened. A hook cannot be
#: removed, so it is added once and a test's listener is patched in and out.
_LISTENERS: tuple[Callable[[str], None], ...] = ()
_HOOKED = False


def _audit(event: str, args: tuple[Any, ...]) -> None:
    if event != "open" or not _LISTENERS or not args:
        return
    opened = args[0]
    # A descriptor's own open was counted by its path.
    if not isinstance(opened, (str, bytes, os.PathLike)):
        return
    path = os.path.abspath(os.fsdecode(opened))
    for listener in _LISTENERS:
        listener(path)


def _listen(monkeypatch: pytest.MonkeyPatch, listener: Callable[[str], None]) -> None:
    global _HOOKED
    if not _HOOKED:
        sys.addaudithook(_audit)
        _HOOKED = True
    monkeypatch.setattr(sys.modules[__name__], "_LISTENERS", (*_LISTENERS, listener))


def count_opens(monkeypatch: pytest.MonkeyPatch, target: Any, reads: Reads) -> None:
    """Count in ``reads`` every open of ``target`` by its path."""
    wanted = os.path.abspath(os.fspath(target))

    def listen(path: str) -> None:
        if path == wanted:
            reads.opens += 1

    _listen(monkeypatch, listen)


def opened_under(monkeypatch: pytest.MonkeyPatch, directory: Any) -> list[str]:
    """The name of every file opened under ``directory``, as it is opened."""
    root = os.path.abspath(os.fspath(directory)) + os.sep
    opened: list[str] = []

    def listen(path: str) -> None:
        if path.startswith(root):
            opened.append(os.path.basename(path))

    _listen(monkeypatch, listen)
    return opened


def wrap_reads(
    monkeypatch: pytest.MonkeyPatch, target: Any, wrap: Callable[[Any], Any]
) -> None:
    """Hand every handle `open` gives for reading ``target`` to ``wrap``."""
    real = builtins.open
    wanted = Path(os.path.abspath(os.fspath(target)))

    def spied(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        handle = real(file, mode, *args, **kwargs)
        if "r" in mode and "+" not in mode and _names(file, wanted):
            return wrap(handle)
        return handle

    monkeypatch.setattr(builtins, "open", spied)
    monkeypatch.setattr(io, "open", spied)


def _names(file: Any, wanted: Path) -> bool:
    """Whether ``file``, a path or a descriptor, is the file at ``wanted``."""
    if isinstance(file, int):
        try:
            return os.path.samestat(os.fstat(file), os.stat(wanted))
        except OSError:
            return False
    try:
        return Path(os.path.abspath(os.fspath(file))) == wanted
    except TypeError:
        return False


class _Counting:
    def __init__(self, handle: Any, reads: Reads) -> None:
        self._handle = handle
        self._reads = reads

    def __getattr__(self, attribute: str) -> Any:
        return getattr(self._handle, attribute)

    def __enter__(self) -> _Counting:
        self._handle.__enter__()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._handle.__exit__(*exc)

    def read(self, *args: Any) -> bytes:
        data = self._handle.read(*args)
        self._reads.sizes.append(len(data))
        return data

    def readinto(self, buffer: Any) -> int:
        count = self._handle.readinto(buffer)
        self._reads.sizes.append(count or 0)
        return count


def counting_reads(monkeypatch: pytest.MonkeyPatch, target: Any) -> Reads:
    """The opens of ``target`` and the byte count of every read of it."""
    reads = Reads()
    count_opens(monkeypatch, target, reads)
    wrap_reads(monkeypatch, target, lambda handle: _Counting(handle, reads))
    return reads


#: Every named pipe `named_pipe` made, so a timed-out reader can be released.
_PIPES: list[str] = []


def named_pipe(path: Any) -> Path:
    """Make a named pipe at ``path`` that `returns_within` can release."""
    os.mkfifo(path)
    _PIPES.append(os.fspath(path))
    return Path(path)


def release_pipes() -> None:
    """Open and close each named pipe's writing end, so a reader waiting in its
    open returns and then reads the end of the file."""
    for path in _PIPES:
        try:
            if not stat.S_ISFIFO(os.lstat(path).st_mode):
                continue
            descriptor = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
        except OSError as exc:
            if exc.errno not in (errno.ENOENT, errno.ENXIO, errno.ENOTDIR):
                raise
            continue
        os.close(descriptor)
    _PIPES.clear()


def returns_within(seconds: float, call: Callable[[], Any]) -> Any:
    """``call``'s result, or a failure where it has not returned in time: a
    reader waiting on a pipe or reading a device never would. On a timeout the
    reader is released from any pipe `named_pipe` made."""
    outcome: dict[str, Any] = {}

    def run() -> None:
        try:
            outcome["value"] = call()
        except BaseException as exc:  # pragma: no cover - reported below
            outcome["error"] = exc

    worker = threading.Thread(target=run, daemon=True, name="returns_within")
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        release_pipes()
        worker.join(5)
        pytest.fail(f"did not return within {seconds} s")
    if "error" in outcome:
        raise outcome["error"]
    return outcome["value"]
