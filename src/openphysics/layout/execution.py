"""Execution exclusion that remains owned by an orphaned native layout worker.

The caller supplies a stable application-wide gate path. Never unlink or replace
that file: POSIX flock protects its inode, not the pathname. Acquire the gate
before taking the short project state lock, then verify ownership, issue durable
generation files and call ``lease.spawn`` while still holding the project lock.
The returned Popen represents the supervisor; native exit status is in completion.
"""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from ..oscompat import open_owner_only_file

DEFAULT_LOG_LIMIT = 64 * 1024


def write_immutable(path: Path, data: bytes) -> None:
    """Atomically expose a fully written file without replacing an existing one.

File contents are fsynced before publication. POSIX also fsyncs the containing
directory. Windows has atomic visibility and file-content flushing here; this
helper does not promise directory-entry persistence across power loss there.
"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        # Hard-link publication is atomic and fails if the destination exists.
        # Unsupported filesystems fail closed rather than weaken immutability.
        os.link(temporary, path)
        if os.name == "posix":
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        os.unlink(temporary)


@dataclass(frozen=True, slots=True)
class JobFiles:
    """One attempt's paths inside a caller-owned project/cache namespace."""

    directory: Path
    generation: int

    @classmethod
    def for_generation(cls, directory: str | Path, generation: int) -> JobFiles:
        if type(generation) is not int or generation < 1:
            raise ValueError("generation must be a positive integer")
        return cls(Path(directory).resolve(), generation)

    @property
    def request(self) -> Path:
        return self.directory / f"request-{self.generation}.bin"

    @property
    def result(self) -> Path:
        return self.directory / f"result-{self.generation}.bin"

    @property
    def output(self) -> Path:
        """Unpublished engine output, validated/promoted after the gate releases."""
        return self.directory / f"result-{self.generation}.bin.pending"

    @property
    def previous_work(self) -> Path:
        """Verified prior generation, unwrapped for this engine invocation."""
        return self.directory / f"prior-{self.generation}.work"

    @property
    def launch(self) -> Path:
        return self.directory / f"launch-{self.generation}.json"

    @property
    def started(self) -> Path:
        return self.directory / f"started-{self.generation}.json"

    @property
    def stdout(self) -> Path:
        return self.directory / f"stdout-{self.generation}.log"

    @property
    def stderr(self) -> Path:
        return self.directory / f"stderr-{self.generation}.log"

    @property
    def completion(self) -> Path:
        return self.directory / f"completion-{self.generation}.json"

    def write_request(self, data: bytes) -> None:
        write_immutable(self.request, data)


class ExecutionGate:
    """Nonblocking exclusion across every coordinator sharing ``path``.

On POSIX the lease owns an open-file-description flock. On Windows it owns a
CreateFile handle with sharing disabled; inherited handles retain that same
file object's sharing restriction. Neither mechanism depends on saved PIDs.
"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).resolve()

    def try_acquire(self) -> ExecutionLease | None:
        # A warm runtime owns the same OS gate for its entire lifetime. All
        # callers, including native-only/headless callers, first request a
        # logical reservation from that owner. An IPC failure is not evidence
        # of termination: only acquiring the OS gate permits a replacement.
        from .broker import existing_lease, start_if_configured

        disabled = self.path.parent / "disabled"
        if disabled.exists():
            return None
        available, lease = existing_lease(self.path.parent)
        if available:
            if lease is not None and disabled.exists():
                lease.close()
                return None
            return lease
        lease = self._try_acquire_local()
        if lease is None:
            return None
        if disabled.exists():
            lease.close()
            return None
        lease = start_if_configured(self.path.parent, lease)
        if disabled.exists():
            lease.close()
            return None
        return lease

    def _try_acquire_local(self) -> ExecutionLease | None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            fd = _open_windows_gate(self.path)
            return ExecutionLease(fd, directory=self.path.parent) if fd is not None else None
        if os.name != "posix":
            raise NotImplementedError(f"layout execution gate unsupported on {os.name}")
        import fcntl

        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            os.close(fd)
            if error.errno in (errno.EACCES, errno.EAGAIN):
                return None
            raise
        return ExecutionLease(fd, directory=self.path.parent)


class ExecutionLease:
    """A single owner's gate descriptor, consumed by a successful spawn.

Closing the lease closes only this descriptor. In particular it never issues
LOCK_UN, which would also release the child's inherited flock.
"""

    def __init__(self, fd: int, *, directory: Path | None = None) -> None:
        self._fd: int | None = fd
        self.directory = directory

    def __enter__(self) -> ExecutionLease:
        if self._fd is None:
            raise RuntimeError("execution lease is closed")
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def close(self) -> None:
        if self._fd is not None:
            fd, self._fd = self._fd, None
            os.close(fd)

    def spawn(
        self,
        argv: Sequence[str | os.PathLike[str]],
        *,
        files: JobFiles,
        cwd: str | Path | None = None,
        env: Mapping[str, str] | None = None,
        max_log_bytes: int = DEFAULT_LOG_LIMIT,
    ) -> subprocess.Popen[bytes]:
        """Launch a detached supervisor and transfer the gate to it.

The immutable launch record reserves this attempt. Requests must already be
durable. No supervisor stream is piped to the daemon. Its internal pipe readers
drain native output into bounded files, independently of the daemon's lifetime.
The native child itself also inherits the gate, protecting a supervisor crash.
"""
        if self._fd is None:
            raise RuntimeError("execution lease is closed")
        if self.directory is not None and (self.directory / "disabled").exists():
            raise RuntimeError("Graph layout is disabled while the backend is removed.")
        prepare_launch(argv, files, max_log_bytes)
        command = [
            sys.executable,
            os.fspath(Path(__file__).with_name("_worker.py")),
            str(_gate_token(self._fd)),
            os.fspath(files.launch),
        ]
        options = (
            {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
            if os.name == "nt"
            else {"start_new_session": True}
        )
        process = _popen_with_gate(
            self._fd,
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=cwd,
            env=env,
            **options,
        )
        self.close()
        return process


def prepare_launch(argv: Sequence[str | os.PathLike[str]], files: JobFiles,
                   max_log_bytes: int, **metadata: object) -> None:
    """Reserve the durable attempt before either native or Wasm execution."""
    if not argv or type(max_log_bytes) is not int or not 0 <= max_log_bytes <= 16 * 1024 * 1024:
        raise ValueError("argv is required and max_log_bytes must be between 0 and 16 MiB")
    if not files.request.is_file():
        raise FileNotFoundError(files.request)
    for path in (files.result, files.output, files.started, files.stdout, files.stderr, files.completion):
        if path.exists():
            raise FileExistsError(path)
    os.close(open_owner_only_file(files.output))
    record = {"version": 1, "generation": files.generation,
              "argv": [os.fspath(part) for part in argv],
              "max_log_bytes": max_log_bytes, **metadata}
    write_immutable(files.launch, json.dumps(record).encode("utf-8"))


def _gate_token(fd: int) -> int:
    if os.name == "nt":
        import msvcrt

        return msvcrt.get_osfhandle(fd)
    return fd


def _adopt_gate(token: int) -> int:
    if os.name == "nt":
        import msvcrt

        fd = msvcrt.open_osfhandle(token, os.O_RDWR | os.O_BINARY)
    else:
        fd = token
    os.set_inheritable(fd, False)
    return fd


def _popen_with_gate(fd: int, argv: Sequence[str], **kwargs: object) -> subprocess.Popen[bytes]:
    if os.name != "nt":
        return subprocess.Popen(argv, close_fds=True, pass_fds=(fd,), **kwargs)
    handle = _gate_token(fd)
    inheritable = os.get_handle_inheritable(handle)
    os.set_handle_inheritable(handle, True)
    try:
        startup = subprocess.STARTUPINFO()
        startup.lpAttributeList = {"handle_list": [handle]}
        return subprocess.Popen(argv, close_fds=True, startupinfo=startup, **kwargs)
    finally:
        os.set_handle_inheritable(handle, inheritable)


def _open_windows_gate(path: Path) -> int | None:
    # CreateFile sharing restrictions belong to the open file object, unlike
    # LockFileEx byte locks. See Microsoft's CreateFileW and handle inheritance
    # docs. Native Windows lifecycle tests must run on a Windows host.
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    create.restype = wintypes.HANDLE
    handle = create(str(path), 0xC0000000, 0, None, 4, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        error = ctypes.get_last_error()
        if error == 32:  # ERROR_SHARING_VIOLATION: another lease is alive.
            return None
        raise ctypes.WinError(error)
    try:
        return msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
    except BaseException:
        close = kernel.CloseHandle
        close.argtypes = [wintypes.HANDLE]
        close.restype = wintypes.BOOL
        close(handle)
        raise
