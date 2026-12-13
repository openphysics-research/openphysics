"""Cross-process file locks."""

from __future__ import annotations

import errno
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Iterator


class FileLockTimeout(TimeoutError):
    """A competing holder kept the lock past the waiter's deadline."""


class FileLock:
    """Bounded OS-native exclusive lock on a lock file."""

    def __init__(self, path: str | Path, *, timeout_seconds: float = 0.25) -> None:
        self.path = Path(path)
        self.timeout_seconds = max(timeout_seconds, 0.0)

    @contextmanager
    def acquire(self) -> Iterator[BinaryIO]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a+b") as handle:
            if os.name == "nt":  # pragma: no cover - Windows-specific behavior
                yield from self._acquire_windows(handle)
            else:
                yield from self._acquire_unix(handle)

    def _deadline(self) -> float:
        return time.monotonic() + self.timeout_seconds

    def _acquire_windows(self, handle: BinaryIO) -> Iterator[BinaryIO]:
        import msvcrt

        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        deadline = self._deadline()
        while True:
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as exc:
                # OS-TEST(windows): verify "File lock errors" in windows-checklist.md.
                # The Windows CRT reports a conflicting byte-range lock as EACCES.
                if exc.errno != errno.EACCES:
                    raise
                if time.monotonic() >= deadline:
                    raise FileLockTimeout(f"Timed out acquiring lock: {self.path}") from None
                time.sleep(0.01)
        try:
            yield handle
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

    def _acquire_unix(self, handle: BinaryIO) -> Iterator[BinaryIO]:
        import fcntl

        deadline = self._deadline()
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                    raise
                if time.monotonic() >= deadline:
                    raise FileLockTimeout(f"Timed out acquiring lock: {self.path}") from None
                time.sleep(0.01)
        try:
            yield handle
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
