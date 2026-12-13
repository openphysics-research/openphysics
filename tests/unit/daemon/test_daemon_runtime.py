from __future__ import annotations

import builtins
import io
import os
import stat
import sys
import threading
import time
from pathlib import Path

import pytest

from openphysics import daemon_runtime
from openphysics.daemon import create_app
from openphysics.daemon_runtime import (
    DAEMON_LOCK_VERSION,
    DaemonLockRecord,
    DaemonRuntime,
    lock_matches,
    read_daemon_lock,
    write_daemon_lock,
)
from openphysics.oscompat import open_owner_only_file
from openphysics.project import ProjectPaths


def _route_endpoint(app, path: str, method: str):
    for route in app.routes:
        if getattr(route, "path", None) == path and method.upper() in getattr(route, "methods", set()):
            return route.endpoint
    raise AssertionError(f"Route {method} {path} not found")


def test_daemon_lock_record_round_trips(project_root: Path) -> None:
    paths = ProjectPaths(project_root)
    record = DaemonLockRecord(
        pid=123,
        port=4567,
        project_root=str(project_root.resolve()),
        started_at="2026-04-25T12:00:00Z",
    )

    write_daemon_lock(paths.daemon_path, record)

    assert read_daemon_lock(paths.daemon_path) == record.to_json()
    assert lock_matches(paths.daemon_path, record) is True


def test_published_lock_stamps_the_record_version(project_root: Path) -> None:
    """Every published record carries its shape version, so a reader meeting a
    record a newer install wrote can say so rather than guess."""
    paths = ProjectPaths(project_root)
    runtime = DaemonRuntime(
        project_root,
        host="127.0.0.1",
        port=42,
        idle_timeout_seconds=1.0,
        lock_check_interval_seconds=1.0,
    )

    write_daemon_lock(paths.daemon_path, runtime.lock_record)

    assert read_daemon_lock(paths.daemon_path)["version"] == DAEMON_LOCK_VERSION


def test_lock_record_carries_bearer_token(project_root: Path) -> None:
    """The runtime generates a per-daemon bearer token and publishes it on its
    lock record so clients reading ``daemon.json`` can authenticate."""
    runtime = DaemonRuntime(
        project_root,
        host="127.0.0.1",
        port=42,
        idle_timeout_seconds=1.0,
        lock_check_interval_seconds=1.0,
    )
    assert runtime.auth_token
    assert runtime.lock_record.token == runtime.auth_token

    paths = ProjectPaths(project_root)
    write_daemon_lock(paths.daemon_path, runtime.lock_record)
    assert read_daemon_lock(paths.daemon_path)["token"] == runtime.auth_token


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file mode bits")
def test_write_daemon_lock_is_owner_only(project_root: Path) -> None:
    """The lock file carries the bearer token, so it is written 0600 regardless
    of the process umask."""
    paths = ProjectPaths(project_root)
    prior_umask = os.umask(0)  # a permissive umask must not widen the lock file
    try:
        write_daemon_lock(
            paths.daemon_path,
            DaemonLockRecord(
                pid=1,
                port=2,
                project_root=str(project_root.resolve()),
                started_at="2026-04-25T12:00:00Z",
                token="tok",
            ),
        )
        mode = stat.S_IMODE(os.stat(paths.daemon_path).st_mode)
        assert mode == 0o600, oct(mode)
    finally:
        os.umask(prior_umask)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file mode bits")
def test_lock_temp_is_owner_only_from_birth(project_root: Path, monkeypatch) -> None:
    """The staged temp is created 0600 — the token never exists on disk at a
    wider mode, even between creation and the atomic replace."""
    paths = ProjectPaths(project_root)
    prior_umask = os.umask(0)

    creation_modes: list[int] = []
    creation_flags: list[int] = []
    real_open = os.open

    def spying_open(path, flags, mode=0o777, *args, **kwargs):
        if ".tmp." in str(path):
            creation_modes.append(mode)
            creation_flags.append(flags)
        return real_open(path, flags, mode, *args, **kwargs)

    staged_modes: list[int] = []
    real_replace = os.replace

    def spying_replace(src, dst):
        staged_modes.append(stat.S_IMODE(os.stat(src).st_mode))
        return real_replace(src, dst)

    monkeypatch.setattr("openphysics.oscompat.security.os.open", spying_open)
    monkeypatch.setattr("openphysics.daemon_runtime.os.replace", spying_replace)
    try:
        write_daemon_lock(
            paths.daemon_path,
            DaemonLockRecord(
                pid=1,
                port=2,
                project_root=str(project_root.resolve()),
                started_at="2026-04-25T12:00:00Z",
                token="tok",
            ),
        )
        assert creation_modes == [0o600]  # restrictive from the open() itself
        assert creation_flags[0] & os.O_EXCL  # stale/symlink temps are refused
        assert staged_modes == [0o600]  # and still restrictive at replace time
    finally:
        os.umask(prior_umask)


def _windows_dacl_sddl(path: Path) -> str:
    """Return a file's DACL as SDDL; called only by Windows-gated tests."""
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    descriptor = wintypes.LPVOID()
    dacl = wintypes.LPVOID()
    advapi32.GetNamedSecurityInfoW.argtypes = (
        wintypes.LPWSTR,
        ctypes.c_int,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.LPVOID),
    )
    advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
    dacl_security_information = 0x00000004
    se_file_object = 1
    error = advapi32.GetNamedSecurityInfoW(
        str(path),
        se_file_object,
        dacl_security_information,
        None,
        None,
        ctypes.byref(dacl),
        None,
        ctypes.byref(descriptor),
    )
    if error:
        raise ctypes.WinError(error)

    sddl_ptr = wintypes.LPWSTR()
    advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = (
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(wintypes.DWORD),
    )
    advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = (wintypes.HLOCAL,)
    kernel32.LocalFree.restype = wintypes.HLOCAL
    try:
        if not advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            descriptor,
            1,
            dacl_security_information,
            ctypes.byref(sddl_ptr),
            None,
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            sddl = sddl_ptr.value
        finally:
            kernel32.LocalFree(ctypes.cast(sddl_ptr, wintypes.LPVOID))
    finally:
        kernel32.LocalFree(descriptor)
    return sddl


def _assert_current_user_only_dacl(sddl: str) -> None:
    assert sddl.startswith("D:P"), sddl
    assert sddl.count("(") == 1, sddl
    assert "(A;" in sddl, sddl
    assert all(f";;;{principal})" not in sddl for principal in ("WD", "BU", "AU"))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DACL inspection")
def test_owner_only_windows_file_is_restricted_before_first_write(tmp_path: Path) -> None:
    """Inspect the native CreateFileW result before any secret byte is written."""
    path = tmp_path / "birth-permissions.json"
    fd = open_owner_only_file(path)
    os.close(fd)
    _assert_current_user_only_dacl(_windows_dacl_sddl(path))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DACL inspection")
def test_write_daemon_lock_has_protected_single_principal_dacl(
    project_root: Path,
) -> None:
    """The published Windows lock retains the protected current-user DACL."""
    paths = ProjectPaths(project_root)
    write_daemon_lock(
        paths.daemon_path,
        DaemonLockRecord(
            pid=1,
            port=2,
            project_root=str(project_root.resolve()),
            started_at="2026-04-25T12:00:00Z",
            token="tok",
        ),
    )
    assert read_daemon_lock(paths.daemon_path)["token"] == "tok"

    _assert_current_user_only_dacl(_windows_dacl_sddl(paths.daemon_path))


def test_open_stream_suppresses_idle_shutdown(project_root: Path) -> None:
    """An open SSE stream is a connected client: the daemon must not
    idle-reap itself while one is held, regardless of how long ago the last
    discrete request arrived."""
    runtime = DaemonRuntime(
        project_root,
        host="127.0.0.1",
        port=12345,
        idle_timeout_seconds=0.001,
        lock_check_interval_seconds=0.01,
    )
    # No streams, stale last_request → idle.
    time.sleep(0.005)
    assert runtime.should_stop_for_idle() is True

    # An open stream suppresses idle even well past the timeout.
    runtime.stream_opened()
    time.sleep(0.005)
    assert runtime.should_stop_for_idle() is False

    # Closing the last stream restarts the idle clock from now; the daemon
    # reaps only after the timeout elapses post-disconnect.
    runtime.stream_closed()
    assert runtime.should_stop_for_idle() is False
    time.sleep(0.005)
    assert runtime.should_stop_for_idle() is True


def test_idle_disabled_entirely_when_timeout_non_positive(project_root: Path) -> None:
    """CLI-spawned daemons pass ``--idle-timeout-seconds 0`` to opt out of
    self-shutdown entirely."""
    runtime = DaemonRuntime(
        project_root,
        host="127.0.0.1",
        port=12345,
        idle_timeout_seconds=0,
        lock_check_interval_seconds=0.01,
    )
    time.sleep(0.005)
    assert runtime.should_stop_for_idle() is False


def test_preinit_runtime_does_not_create_openphysics_dir(project_root: Path) -> None:
    runtime = DaemonRuntime(
        project_root,
        host="127.0.0.1",
        port=12345,
        idle_timeout_seconds=900,
        lock_check_interval_seconds=1,
    )

    assert runtime.publish_lock_if_initialized() is False
    runtime.cleanup_lock()

    assert not ProjectPaths(project_root).openphysics_dir.exists()


# Step 1 bedrock fields required by ``POST /project/initialize`` per
# ``daemon-api-contract.md`` §Project Lifecycle.
_INIT_PAYLOAD = {
    "provider": "claude_code",
    "assistant_orchestrator": "split",
}


def test_initialize_endpoint_publishes_daemon_lock(project_root: Path) -> None:
    runtime = DaemonRuntime(
        project_root,
        host="127.0.0.1",
        port=23456,
        idle_timeout_seconds=900,
        lock_check_interval_seconds=1,
    )
    app = create_app(project_root=project_root, runtime=runtime)
    endpoint = _route_endpoint(app, "/project/initialize", "POST")

    response = endpoint(payload=_INIT_PAYLOAD)

    assert response["initialized"] is True
    lock = read_daemon_lock(ProjectPaths(project_root).daemon_path)
    assert lock is not None
    assert lock["pid"] == runtime.pid
    assert lock["port"] == 23456
    assert lock["project_root"] == str(project_root.resolve())


def test_initialize_with_explicit_ambient_root_publishes_daemon_lock(
    project_root: Path,
) -> None:
    """A client passing the daemon's own root explicitly (natural for any tool
    that always sends the workspace path) must still publish daemon.json. The
    scoped branch previously ran on ``project_root is not None`` and skipped the
    publish, so no lock was written — discovery could not find the daemon and
    spawned a duplicate, and ``_lock_written`` stayed False so the daemon never
    yielded to takeover."""
    from openphysics.service import BackendService

    backend = BackendService(project_root, process="daemon")
    runtime = DaemonRuntime(
        project_root,
        host="127.0.0.1",
        port=23456,
        idle_timeout_seconds=900,
        lock_check_interval_seconds=1,
    )
    app = create_app(project_root=project_root, service=backend, runtime=runtime)
    endpoint = _route_endpoint(app, "/project/initialize", "POST")

    payload = {**_INIT_PAYLOAD, "project_root": str(backend.paths.root)}
    response = endpoint(payload=payload)

    assert response["initialized"] is True
    lock = read_daemon_lock(ProjectPaths(project_root).daemon_path)
    assert lock is not None
    assert lock["pid"] == runtime.pid
    assert lock["port"] == 23456
    # The daemon now yields to a genuine takeover instead of running forever.
    assert runtime._lock_written is True


def test_interleaved_publishes_do_not_lose_a_temp_file(
    project_root: Path, monkeypatch
) -> None:
    """Two daemons publishing concurrently must not race to FileNotFoundError on
    a shared temp file. Each publish gets a distinct temp, so daemon B's
    ``os.replace`` still finds its own source even when B publishes fully in the
    window between A's temp write and A's replace."""
    paths = ProjectPaths(project_root)
    paths.openphysics_dir.mkdir(parents=True, exist_ok=True)
    root = str(project_root.resolve())
    rec_a = DaemonLockRecord(pid=111, port=1, project_root=root, started_at="a")
    rec_b = DaemonLockRecord(pid=222, port=2, project_root=root, started_at="b")

    current_pid = {"value": 111}
    monkeypatch.setattr(daemon_runtime.os, "getpid", lambda: current_pid["value"])
    real_replace = daemon_runtime.os.replace
    interleaved = {"done": False}

    def replace_with_b_publishing_in_the_window(src, dst):
        if not interleaved["done"]:
            interleaved["done"] = True
            current_pid["value"] = 222
            write_daemon_lock(paths.daemon_path, rec_b)
            current_pid["value"] = 111
        return real_replace(src, dst)

    monkeypatch.setattr(
        daemon_runtime.os, "replace", replace_with_b_publishing_in_the_window
    )
    # Previously this raised FileNotFoundError on the second replace.
    write_daemon_lock(paths.daemon_path, rec_a)

    assert read_daemon_lock(paths.daemon_path) is not None
    # Neither publish left a temp behind.
    assert list(paths.daemon_path.parent.glob(f"{paths.daemon_path.name}.tmp*")) == []


def test_write_daemon_lock_clears_its_temp_on_failure(
    project_root: Path, monkeypatch
) -> None:
    """A publish that fails at ``os.replace`` must not litter the lock directory
    with a half-written temp."""
    paths = ProjectPaths(project_root)
    paths.openphysics_dir.mkdir(parents=True, exist_ok=True)
    rec = DaemonLockRecord(
        pid=1, port=1, project_root=str(project_root.resolve()), started_at="x"
    )

    def boom(src, dst):
        raise OSError("replace failed")

    monkeypatch.setattr(daemon_runtime.os, "replace", boom)
    try:
        write_daemon_lock(paths.daemon_path, rec)
    except OSError:
        pass
    else:  # pragma: no cover - the patched replace always raises
        raise AssertionError("expected the patched os.replace to raise")

    assert list(paths.daemon_path.parent.glob(f"{paths.daemon_path.name}.tmp*")) == []


def test_missing_lock_does_not_trigger_self_stop(project_root: Path) -> None:
    """A *missing* daemon.json is not a takeover signal — only a lock that
    exists and differs is. Self-reaping on a missing file (deleted by a racing
    cleanup) is how two daemons both died."""
    runtime = DaemonRuntime(
        project_root,
        host="127.0.0.1",
        port=23456,
        idle_timeout_seconds=900,
        lock_check_interval_seconds=1,
    )
    app = create_app(project_root=project_root, runtime=runtime)
    _route_endpoint(app, "/project/initialize", "POST")(payload=_INIT_PAYLOAD)
    paths = ProjectPaths(project_root)

    # Own lock present: no takeover.
    assert runtime.should_stop_for_lock_change() is False
    # A different daemon's record present: yield to takeover.
    write_daemon_lock(
        paths.daemon_path,
        DaemonLockRecord(
            pid=999999,
            port=34567,
            project_root=str(project_root.resolve()),
            started_at="2026-04-25T12:30:00Z",
        ),
    )
    assert runtime.should_stop_for_lock_change() is True
    # Lock vanished (a racing cleanup deleted a record): do NOT self-reap.
    paths.daemon_path.unlink()
    assert runtime.should_stop_for_lock_change() is False


def _not_utf8(lock: Path) -> None:
    lock.write_bytes(b'{"port": 1, "host": "\xff\xfe"}')


def _nested(lock: Path) -> None:
    lock.write_bytes(b"[" * 100_000)


def _unsearchable(lock: Path) -> None:
    if os.name != "posix" or os.geteuid() == 0:
        pytest.skip("a directory that may not be searched needs a POSIX host and no root")
    lock.parent.chmod(0)


@pytest.mark.parametrize(
    "spoil", [_not_utf8, _nested, _unsearchable], ids=["not-utf8", "nested", "unsearchable"]
)
def test_a_record_that_cannot_be_read_is_none_and_stops_no_engine(
    project_root: Path, spoil
) -> None:
    """The reader answers ``None`` for a record it cannot read or decode, and
    the engine's lock monitor reads it as no takeover rather than raising."""
    paths = ProjectPaths(project_root)
    paths.openphysics_dir.mkdir(parents=True, exist_ok=True)
    paths.db_path.write_bytes(b"")
    paths.config_path.write_text("{}")
    runtime = DaemonRuntime(
        project_root,
        host="127.0.0.1",
        port=23456,
        idle_timeout_seconds=900,
        lock_check_interval_seconds=1,
    )
    assert runtime.publish_lock_if_initialized()
    spoil(paths.daemon_path)
    try:
        assert read_daemon_lock(paths.daemon_path) is None
        assert lock_matches(paths.daemon_path, runtime.lock_record) is False
        assert runtime.should_stop_for_lock_change() is False
    finally:
        paths.openphysics_dir.chmod(0o755)


@pytest.mark.parametrize("extra", [0, 1], ids=["guard-at-limit", "over-limit"])
def test_the_size_of_the_daemon_record_is_bounded(tmp_path: Path, extra: int) -> None:
    lock = tmp_path / "daemon.json"
    lock.write_bytes(b'{"port": 23456}'.ljust(64 * 1024 + extra, b" "))
    assert read_daemon_lock(lock) == (None if extra else {"port": 23456})


def test_an_empty_record_does_not_replace_the_engine(project_root: Path) -> None:
    paths = ProjectPaths(project_root)
    paths.openphysics_dir.mkdir(parents=True, exist_ok=True)
    paths.db_path.touch()
    paths.config_path.write_text("{}")
    runtime = DaemonRuntime(
        project_root, host="127.0.0.1", port=12345,
        idle_timeout_seconds=900, lock_check_interval_seconds=2,
    )
    assert runtime.publish_lock_if_initialized()
    paths.daemon_path.write_text("{}")
    assert runtime.should_stop_for_lock_change() is False


def test_a_daemon_record_can_arrive_in_short_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from openphysics.oscompat.regular_files import open_regular_file

    lock = tmp_path / "daemon.json"
    lock.write_bytes(b'{"port": 23456}')
    requested = []

    class ShortReads:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.handle.close()

        def read(self, size):
            requested.append(size)
            return self.handle.read(min(size, 5))

    def open_in_short_reads(path):
        handle, opened = open_regular_file(path)
        return ShortReads(handle), opened

    monkeypatch.setattr(daemon_runtime, "open_regular_file", open_in_short_reads, raising=False)
    assert read_daemon_lock(lock) == {"port": 23456}
    assert requested == [65536, 65531, 65526, 65521]


@pytest.mark.parametrize("extra", [0, 1], ids=["at-limit", "over-limit"])
def test_guard_a_record_is_bounded_even_if_it_grows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: int
) -> None:
    limit = 64 * 1024
    lock = tmp_path / "daemon.json"
    lock.write_bytes(b'{"port": 23456}'.ljust(limit - 1, b" "))
    real_open = daemon_runtime.open_regular_file

    def open_then_grow(path):
        handle, opened = real_open(path)
        try:
            with lock.open("ab") as writer:
                writer.write(b" " * (1 + extra))
        except BaseException:
            handle.close()
            raise
        return handle, opened

    monkeypatch.setattr(daemon_runtime, "open_regular_file", open_then_grow)
    assert read_daemon_lock(lock) == (None if extra else {"port": 23456})


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX special files")
@pytest.mark.parametrize("kind", ["fifo", "device"])
def test_guard_a_non_regular_daemon_record_is_never_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    lock = tmp_path / "daemon.json"
    if kind == "fifo":
        os.mkfifo(lock)
    else:
        lock.symlink_to(os.devnull)

    def forbid_lock_open(opener):
        def guarded(path, *args, **kwargs):
            assert path not in (lock, str(lock))
            return opener(path, *args, **kwargs)
        return guarded

    monkeypatch.setattr(builtins, "open", forbid_lock_open(builtins.open))
    monkeypatch.setattr(io, "open", forbid_lock_open(io.open))
    monkeypatch.setattr(os, "open", forbid_lock_open(os.open))
    assert read_daemon_lock(lock) is None


def test_concurrent_cleanup_and_publish_never_drop_the_lock(
    project_root: Path,
) -> None:
    """An exiting daemon's cleanup racing a new daemon's takeover publish must
    never leave daemon.json missing. Publish and read-compare-unlink are
    serialized under the coordination FileLock, so the survivor is always the
    new daemon's record — regardless of which thread wins the race."""
    boot = DaemonRuntime(
        project_root,
        host="127.0.0.1",
        port=1,
        idle_timeout_seconds=900,
        lock_check_interval_seconds=1,
    )
    app = create_app(project_root=project_root, runtime=boot)
    _route_endpoint(app, "/project/initialize", "POST")(payload=_INIT_PAYLOAD)
    paths = ProjectPaths(project_root)

    for _ in range(100):
        old = DaemonRuntime(
            project_root,
            host="127.0.0.1",
            port=1111,
            idle_timeout_seconds=900,
            lock_check_interval_seconds=1,
        )
        new = DaemonRuntime(
            project_root,
            host="127.0.0.1",
            port=2222,
            idle_timeout_seconds=900,
            lock_check_interval_seconds=1,
        )
        old.publish_lock_if_initialized()
        barrier = threading.Barrier(2)

        def do_cleanup() -> None:
            barrier.wait()
            old.cleanup_lock()

        def do_publish() -> None:
            barrier.wait()
            new.publish_lock_if_initialized()

        threads = [
            threading.Thread(target=do_cleanup),
            threading.Thread(target=do_publish),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        lock = read_daemon_lock(paths.daemon_path)
        assert lock is not None, "cleanup dropped the takeover publish's lock"
        assert lock["port"] == 2222


def test_cleanup_only_removes_owned_daemon_lock(project_root: Path) -> None:
    runtime = DaemonRuntime(
        project_root,
        host="127.0.0.1",
        port=23456,
        idle_timeout_seconds=900,
        lock_check_interval_seconds=1,
    )
    app = create_app(project_root=project_root, runtime=runtime)
    _route_endpoint(app, "/project/initialize", "POST")(payload=_INIT_PAYLOAD)
    paths = ProjectPaths(project_root)
    replacement = DaemonLockRecord(
        pid=999999,
        port=34567,
        project_root=str(project_root.resolve()),
        started_at="2026-04-25T12:30:00Z",
    )
    write_daemon_lock(paths.daemon_path, replacement)

    runtime.cleanup_lock()

    assert read_daemon_lock(paths.daemon_path) == replacement.to_json()
    assert runtime.should_stop_for_lock_change() is True
