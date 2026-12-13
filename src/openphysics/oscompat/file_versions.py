"""Change tokens for regular source files, independent of creation time."""

from __future__ import annotations

import errno
import hashlib
import os
from pathlib import Path
from stat import S_ISREG


_WINDOWS_CREATION_TIME = os.name == "nt"


def file_change_token(read: os.stat_result, source: int | str | Path | None) -> tuple[str, int]:
    """A status-change token for the stat's actual file.

    Python 3.12 Windows ctime is creation time. Query FILE_BASIC_INFO.ChangeTime
    instead; unsupported metadata (including a zero ChangeTime) requires a
    full content digest. Source access/read failures never produce a token.
    """
    if not _WINDOWS_CREATION_TIME:
        return "ctime_ns", read.st_ctime_ns
    if isinstance(source, int):
        return _descriptor_token(read, source)
    if source is None:
        raise ValueError("A Windows file version requires its path or open descriptor")
    descriptor = os.open(source, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        return _descriptor_token(read, descriptor)
    finally:
        os.close(descriptor)


def _descriptor_token(read: os.stat_result, descriptor: int) -> tuple[str, int]:
    current = os.fstat(descriptor)
    if not S_ISREG(current.st_mode):
        raise OSError(errno.EINVAL, "not a regular source file")
    if _identity(current) != _identity(read):
        raise OSError(errno.EAGAIN, "source changed while its version was read")
    try:
        changed = _windows_change_time(descriptor)
    except OSError:
        changed = None
    if changed is not None and changed > 0:
        return "windows_change_100ns", changed
    # Origin readers are unbuffered. Read the same descriptor, preserving its
    # position and the caller's sized-reader bookkeeping. Do not reopen a path
    # that could already name another file.
    offset = os.lseek(descriptor, 0, os.SEEK_CUR)
    digest = hashlib.sha256()
    count = 0
    try:
        os.lseek(descriptor, 0, os.SEEK_SET)
        while chunk := os.read(descriptor, min(1024 * 1024, current.st_size - count + 1)):
            count += len(chunk)
            if count > current.st_size:
                raise OSError(errno.EAGAIN, "source grew while its version was read")
            digest.update(chunk)
        if count != current.st_size or _identity(os.fstat(descriptor)) != _identity(current):
            raise OSError(errno.EAGAIN, "source changed while its version was read")
    finally:
        os.lseek(descriptor, offset, os.SEEK_SET)
    return "sha256", int.from_bytes(digest.digest(), "big")


def _identity(read: os.stat_result) -> tuple[int, int, int, int]:
    return read.st_dev, read.st_ino, read.st_size, read.st_mtime_ns


def _windows_change_time(descriptor: int) -> int:
    """The opened handle's FILE_BASIC_INFO.ChangeTime, in 100 ns ticks."""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class FileBasicInfo(ctypes.Structure):
        _fields_ = [
            ("CreationTime", ctypes.c_int64), ("LastAccessTime", ctypes.c_int64),
            ("LastWriteTime", ctypes.c_int64), ("ChangeTime", ctypes.c_int64),
            ("FileAttributes", wintypes.DWORD),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    query = kernel.GetFileInformationByHandleEx
    query.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    query.restype = wintypes.BOOL
    info = FileBasicInfo()
    if not query(msvcrt.get_osfhandle(descriptor), 0, ctypes.byref(info), ctypes.sizeof(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    return info.ChangeTime
