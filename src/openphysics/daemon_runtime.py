"""Runtime helpers for the per-project OpenPhysics daemon process."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime
from ipaddress import IPv4Address, IPv4Network, ip_address
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .common import utc_now
from .oscompat import FileLock, enforce_owner_only_file, open_owner_only_file
from .oscompat.regular_files import ABSENT_ERRNOS, NotRegularFileError, open_regular_file
from .project import ProjectPaths, canonical_project_key


if TYPE_CHECKING:
    import psutil


READY_PREFIX = "OPENPHYSICS_DAEMON_READY "

# The publish/cleanup coordination lock tolerates brief contention (the
# read-compare-unlink and the write+replace are each microseconds), matching the
# config-write lock timeout.
_LOCK_COORDINATION_TIMEOUT_SECONDS = 5.0


def _lock_coordination_path(daemon_path: Path) -> Path:
    """Sibling lock file that serializes a lock publish against cleanup.

    A dedicated file — never the atomically-replaced ``daemon.json`` itself,
    whose inode changes on every publish, so an ``flock`` on it would not
    survive a replace — matching the ``log_lock_path`` pattern.
    """
    return daemon_path.with_name(f"{daemon_path.name}.lock")


#: Shape of the published lock record. A reader that finds a version it does
#: not know is reading a record written by a newer install.
DAEMON_LOCK_VERSION = 1
DAEMON_LOCK_BYTES = 64 * 1024


@dataclass(slots=True, frozen=True)
class DaemonLockRecord:
    pid: int
    port: int
    project_root: str
    started_at: str
    host: str = "127.0.0.1"
    token: str | None = None
    version: int = DAEMON_LOCK_VERSION

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def read_daemon_lock(path: str | Path) -> dict[str, Any] | None:
    """Read the record at ``path``. An absent or unreadable record reads as ``None``."""
    try:
        return read_daemon_lock_or_raise(path)
    except (OSError, ValueError, RecursionError):
        return None


def read_daemon_lock_or_raise(path: str | Path) -> dict[str, Any]:
    """Read the record as a UTF-8 JSON object from a regular file of at most 64 KiB."""
    handle, opened = open_regular_file(path)
    remaining = DAEMON_LOCK_BYTES
    raw = bytearray()
    with handle:
        if opened.st_size <= DAEMON_LOCK_BYTES:
            while remaining:
                chunk = handle.read(remaining)
                if not chunk:
                    break
                raw.extend(chunk)
                remaining -= len(chunk)
        if opened.st_size > DAEMON_LOCK_BYTES or (
            not remaining and os.fstat(handle.fileno()).st_size != DAEMON_LOCK_BYTES
        ):
            raise ValueError(f"the record exceeds {DAEMON_LOCK_BYTES // 1024} KiB")
    record = json.loads(raw.decode("utf-8"))
    if not isinstance(record, dict):
        raise ValueError("the record must be a JSON object")
    return record


_IPV4_LOOPBACK = IPv4Network("127.0.0.0/8")
#: A record that names every interface is asked at the loopback of that family.
EVERY_INTERFACE_HOSTS = {"0.0.0.0": "127.0.0.1", "::": "::1"}
#: The most of a ``/health`` body that is read; a longer one is not ``/health``'s.
ENGINE_HEALTH_BODY_BYTES = 64 * 1024

#: The outcomes of :func:`look_up_engine`.
ENGINE_NONE = "none"
ENGINE_INDETERMINATE = "indeterminate"
ENGINE_NO_PORT = "no_port"
ENGINE_REFUSED = "refused"
ENGINE_THIS = "this"
ENGINE_OTHER = "other"
ENGINE_UNCLEAR = "unclear"


def engine_host(record_host: Any) -> str | None:
    """The host a record naming ``record_host`` is asked at, or ``None`` where
    it is asked nothing.

    A missing or empty host means ``127.0.0.1``. The host may name ``localhost``
    in any case, an IPv4 loopback address in dotted decimal, or ``::1``.
    A wildcard address uses the loopback address of its family."""
    if record_host is None or record_host == "":
        return "127.0.0.1"
    if not isinstance(record_host, str):
        return None
    host = record_host.lower()
    if host in ("localhost", "::1"):
        # OS-TEST(windows), OS-TEST(macos): localhost addresses are tried in
        # resolver order, each under the socket's timeout.
        return host
    # OS-TEST(windows): Windows does not connect to 0.0.0.0 as such; an engine
    # started with ``--host 0.0.0.0`` is asked at 127.0.0.1 (windows-checklist.md,
    # "An engine's lookup").
    if host in EVERY_INTERFACE_HOSTS:
        return EVERY_INTERFACE_HOSTS[host]
    try:
        address = IPv4Address(host)
    except ValueError:
        return None
    return host if address in _IPV4_LOOPBACK else None


def _valid_remote_host(host: Any) -> bool:
    """Distinguish a remote address/name from a broken record without resolving it."""
    if not isinstance(host, str):
        return False
    try:
        ip_address(host)
        return True
    except ValueError:
        pass
    try:
        name = host.removesuffix(".").encode("idna").decode("ascii")
    except UnicodeError:
        return False
    labels = name.split(".")
    return (len(name) <= 253 and not all(label.isdigit() for label in labels)
            and all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                    for label in labels))


def engine_base_url(host: str, port: int) -> str:
    """``http://host:port``, an IPv6 host in brackets."""
    address = f"[{host}]" if ":" in host else host
    return f"http://{address}:{port}"


def record_port(record: dict[str, Any]) -> int | None:
    port = record.get("port")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        return None
    return port


def engine_opener(http_handler: Any = None) -> Any:
    """The opener for a request to an engine: through no proxy, a redirect
    refused (raised as the ``HTTPError`` of its status), and every status other
    than 2xx raised as ``urllib.request.urlopen`` raises it."""
    import urllib.request

    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.UnknownHandler(),
        urllib.request.HTTPHandler() if http_handler is None else http_handler,
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener


@dataclass(slots=True, frozen=True)
class EngineLookup:
    """What :func:`look_up_engine` found: the outcome, the record
    (``None`` for :data:`ENGINE_NONE`) and the base URL it asked (``None``
    where it asked nothing). A matching response carries its numeric peer."""

    outcome: str
    record: dict[str, Any] | None = None
    base_url: str | None = None
    peer: tuple[str, int] | None = None
    read_error: str | None = None


def request_engine_before_deadline(
    request: Any,
    *,
    timeout: float,
    deadline: float,
    body_limit: int,
    expected_status: int | None = None,
) -> tuple[bytes, tuple[str, int]] | None:
    """Return a bounded engine response body and its numeric peer.

    The socket timeout applies to each operation and each address tried during
    connect. At the request deadline a timer shuts the connected socket.
    An expired request, unexpected success status, or incomplete or oversized
    body returns ``None``. HTTP errors and connection refusals propagate, as do
    other transport errors before the deadline.
    """
    import http.client
    import socket
    import threading
    import urllib.error
    import urllib.request

    guard = threading.Lock()
    connected: list[socket.socket] = []
    expired = threading.Event()
    peer: tuple[str, int] | None = None

    def _shut(sock: socket.socket) -> None:
        # OS-TEST(windows), OS-TEST(macos): a socket shut from another thread
        # while a read waits on it ends the read (windows-checklist.md and
        # macos-checklist.md, "An engine's lookup").
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _cut() -> None:
        with guard:
            expired.set()
            for sock in connected:
                _shut(sock)

    def _connect_localhost(
        address: tuple[str, int],
        timeout: float,
        source_address: tuple[str, int] | None,
    ) -> socket.socket:
        try:
            return socket.create_connection(
                address, timeout, source_address, all_errors=True
            )
        except ExceptionGroup as errors:
            for error in errors.exceptions:
                if isinstance(error, ConnectionRefusedError):
                    raise error from None
            raise errors.exceptions[-1] from None

    class _KeepingConnection(http.client.HTTPConnection):
        """Keeps the socket it connects, which the response goes on reading
        from after ``urllib`` has let go of the connection."""

        def connect(self) -> None:
            nonlocal peer
            if self.host == "localhost":
                self._create_connection = _connect_localhost
            super().connect()
            with guard:
                connected.append(self.sock)
                if expired.is_set():
                    _shut(self.sock)
                    return
                host, port, *_ = self.sock.getpeername()
                if engine_host(host) != host:
                    raise ConnectionError
                peer = (host, port)

    class _DeadlineHandler(urllib.request.HTTPHandler):
        def do_open(self, http_class: Any, req: Any, **kwargs: Any) -> Any:
            return super().do_open(_KeepingConnection, req, **kwargs)

    opener = engine_opener(_DeadlineHandler())
    timer = threading.Timer(deadline, _cut)
    timer.daemon = True
    timer.start()
    try:
        with opener.open(request, timeout=timeout) as response:
            if expected_status is not None and response.status != expected_status:
                return None
            body = response.read(body_limit + 1)
            short = response.length is not None and response.length > 0
    except urllib.error.HTTPError as exc:
        exc.close()
        raise
    except OSError as exc:
        reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        if expired.is_set() and not isinstance(reason, ConnectionRefusedError):
            return None
        raise
    finally:
        timer.cancel()
        timer.join()
    if expired.is_set() or short or len(body) > body_limit or peer is None:
        return None
    return body, peer


def read_engine_record(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Return a decoded record or a read error. Missing and malformed records yield neither."""
    try:
        return read_daemon_lock_or_raise(path), None
    except (ValueError, RecursionError, NotRegularFileError) as exc:
        logging.getLogger(__name__).warning("Cannot decode engine record %s: %s", path, exc)
    except OSError as exc:
        if exc.errno not in ABSENT_ERRNOS:
            return None, exc.strerror or str(exc)
    return None, None


def look_up_engine(paths: Any, *, timeout: float, deadline: float) -> EngineLookup:
    """Read one record and ask for its bounded, status-200 project identity.

    An unusable address retains the decoded record. A missing or malformed
    record reads as none, and an inaccessible record as indeterminate.
    """
    import urllib.error

    from .project import health_payload_identifies

    expires = time.monotonic() + deadline
    record, error = read_engine_record(paths.daemon_path)
    if error is not None:
        return EngineLookup(ENGINE_INDETERMINATE, read_error=error)
    if record is None:
        return EngineLookup(ENGINE_NONE)
    port = record_port(record)
    if port is None:
        return EngineLookup(ENGINE_NO_PORT, record)
    host = engine_host(record.get("host"))
    if host is None:
        return EngineLookup(ENGINE_UNCLEAR, record)
    base_url = engine_base_url(host, port)
    remaining = expires - time.monotonic()
    if remaining <= 0:
        return EngineLookup(ENGINE_UNCLEAR, record, base_url)
    try:
        response = request_engine_before_deadline(
            f"{base_url}/health",
            timeout=timeout,
            deadline=remaining,
            body_limit=ENGINE_HEALTH_BODY_BYTES,
            expected_status=200,
        )
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, ConnectionRefusedError):
            return EngineLookup(ENGINE_REFUSED, record, base_url)
        return EngineLookup(ENGINE_UNCLEAR, record, base_url)
    except Exception:
        return EngineLookup(ENGINE_UNCLEAR, record, base_url)
    if response is None:
        return EngineLookup(ENGINE_UNCLEAR, record, base_url)
    body, peer = response
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        return EngineLookup(ENGINE_UNCLEAR, record, base_url)
    if not (
        isinstance(payload, dict)
        and isinstance(payload.get("fingerprint_salt"), str)
        and isinstance(payload.get("project_fingerprint"), str)
    ):
        return EngineLookup(ENGINE_UNCLEAR, record, base_url)
    try:
        if health_payload_identifies(payload, paths.root):
            return EngineLookup(ENGINE_THIS, record, base_url, peer)
    except Exception:
        return EngineLookup(ENGINE_UNCLEAR, record, base_url)
    return EngineLookup(ENGINE_OTHER, record, base_url)


@dataclass(slots=True, frozen=True)
class ProcessIdentity:
    status: str
    unreadable: str | None = None
    process: psutil.Process | None = field(default=None, repr=False, compare=False)


def process_at_start_time(
    pid: int, started: float, resolution: float = 1, *, process: psutil.Process | None = None
) -> ProcessIdentity:
    """Inspect an owner's PID and creation time without assuming its executable."""
    import psutil

    field = "process status"
    try:
        if process is None:
            process = psutil.Process(pid)
            if process.status() == psutil.STATUS_ZOMBIE:
                return ProcessIdentity("absent")
        field = "creation time"
        if process.create_time() >= started + resolution:
            return ProcessIdentity("indeterminate", "recorded start time")
        field = "process status"
        if not process.is_running():
            return ProcessIdentity("absent")
    except psutil.NoSuchProcess:
        return ProcessIdentity("absent")
    except (psutil.Error, OSError, ValueError, OverflowError):
        return ProcessIdentity("indeterminate", field)
    return ProcessIdentity("verified", process=process)


def recorded_engine_process(record: dict[str, Any], project_root: Path) -> ProcessIdentity:
    """Inspect this PID in the client's process namespace, without signalling it."""
    import psutil

    from ._daemon_arguments import serving_project_argument

    absent = ProcessIdentity("absent")
    pid = record.get("pid")
    if type(pid) is not int or pid <= 0:
        return absent
    # OS-TEST(windows), OS-TEST(macos): serving argv, cwd, process creation
    # time and access-denied results need verification on both platforms.
    field = "process status"
    try:
        process = psutil.Process(pid)
        if process.status() == psutil.STATUS_ZOMBIE:
            return absent
        field = "command line"
        argv = process.cmdline()
        if not argv:
            return ProcessIdentity("indeterminate", field)
        field = "executable"
        executable = process.exe()
        if not executable:
            return ProcessIdentity("indeterminate", field)
        argument = serving_project_argument(argv, executable)
        if not argument:
            return absent
        root = Path(argument)
        if not root.is_absolute():
            field = "working directory"
            cwd = process.cwd()
            if not cwd:
                return ProcessIdentity("indeterminate", field)
            root = Path(cwd) / root
        # The published root was resolved at launch. A link in the argument
        # may have moved since then. The record's spelling is the snapshot.
        field = "project root"
        key = canonical_project_key(root)
        recorded = record.get("project_root")
        if recorded is not None and (
            not isinstance(recorded, str) or os.path.normcase(os.path.normpath(recorded)) != key
        ):
            return ProcessIdentity("indeterminate", field)
        if key != canonical_project_key(project_root):
            return absent if recorded else ProcessIdentity("indeterminate", field)
        # utc_now() records whole seconds. A process born later in that same
        # second can own the record. Honour fractional timestamps as well.
        field = "recorded start time"
        stamp = record.get("started_at")
        if not isinstance(stamp, str):
            return ProcessIdentity("indeterminate", field)
        start = datetime.fromisoformat(stamp)
        if start.tzinfo is None:
            return ProcessIdentity("indeterminate", field)
        fraction = re.search(r"T\d\d:\d\d:\d\d[.,](\d+)", stamp)
        resolution = 10 ** -min(len(fraction[1]), 6) if fraction else 1
        return process_at_start_time(pid, start.timestamp(), resolution, process=process)
    except psutil.NoSuchProcess:
        return absent
    except (psutil.Error, OSError, OverflowError, ValueError):
        return ProcessIdentity("indeterminate", field)


@dataclass(slots=True, frozen=True)
class EngineDecision:
    action: str
    lookup: EngineLookup
    detail: str | None = None


# The extension sends these generation fields on stdin. The bearer token is
# never needed by the checker or returned to the parent process.
_CHECK_FIELDS = ("pid", "port", "host", "started_at", "project_root")


def _same_generation(current: dict | None, previous: dict | None, *, fields_only: bool) -> bool:
    if current is None or previous is None:
        return current is previous
    keys = _CHECK_FIELDS if fields_only else current.keys() | previous.keys()
    return all(type(current.get(k)) is type(previous.get(k)) and current.get(k) == previous.get(k)
               for k in keys)


def _changed_live_record(root: Path, found: EngineLookup, current: dict | None,
                         *, until: float, may_attach: bool) -> EngineDecision:
    # The extension owns its HTTP lookup. Report the survivor immediately so
    # it can try the replacement without ever interpreting this as permission to start.
    remaining = until - time.monotonic()
    if may_attach and current is not None and remaining > 0:
        replacement = look_up_engine(ProjectPaths(root), timeout=remaining, deadline=remaining)
        if replacement.outcome == ENGINE_THIS:
            return EngineDecision("attach", replacement)
    return EngineDecision("stopping_changed", found)


def _wait_for_exit(path: Path, root: Path, found: EngineLookup, process: psutil.Process,
                   *, until: float, fields_only: bool, may_attach: bool) -> EngineDecision:
    """Hold the verified process handle even if shutdown unlinks its record."""
    import psutil

    last_checked = found.record
    while True:
        try:
            alive = process.is_running() and process.status() != psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:
            alive = False
        except (psutil.Error, OSError):
            return EngineDecision("uninspectable", found, "process status")

        current, error = read_engine_record(path)
        if error is not None:
            return EngineDecision("unreadable", found, error)
        changed = not _same_generation(current, found.record, fields_only=fields_only)
        if not alive:
            if changed:
                return EngineDecision("changed", EngineLookup(ENGINE_UNCLEAR, current))
            return EngineDecision("start", found)
        remaining = until - time.monotonic()
        if changed and (fields_only or remaining <= 0):
            return EngineDecision("stopping_changed", found)
        if remaining <= 0:
            return EngineDecision("stopping", found)
        if changed and may_attach and not _same_generation(current, last_checked, fields_only=fields_only):
            last_checked = current
            replacement = _changed_live_record(root, found, current, until=until, may_attach=True)
            if replacement.action == "attach":
                return replacement
            continue
        time.sleep(min(0.1, remaining))


def _decision_for_record(path: Path, root: Path, found: EngineLookup, *,
                         until: float, replace: bool = False, wait_for_exit: bool = True,
                         fields_only: bool = False) -> EngineDecision:
    """Finish one lookup, including its pre-start generation check."""
    detail = None
    if found.outcome == ENGINE_THIS:
        if not replace:
            return EngineDecision("attach", found)
        action = "start"
    elif found.outcome == ENGINE_INDETERMINATE:
        # If the helper can now read the path, the caller must look again.
        if not fields_only:
            return EngineDecision("unreadable", found, found.read_error)
        action = "changed"
    elif found.record is None:
        action = "start"
    else:
        identity = recorded_engine_process(found.record, root)
        if identity.status == "absent":
            action = "start"
        elif identity.status == "indeterminate":
            action, detail = "uninspectable", identity.unreadable
        elif found.outcome == ENGINE_NO_PORT:
            action = "no_port"
        elif engine_host(found.record.get("host")) is None:
            action = "off_loopback" if _valid_remote_host(found.record.get("host")) else "invalid_host"
        elif found.outcome == ENGINE_OTHER:
            action = "other"
        elif found.outcome == ENGINE_REFUSED:
            if wait_for_exit:
                assert identity.process is not None
                return _wait_for_exit(path, root, found, identity.process, until=until,
                                      fields_only=fields_only, may_attach=not (replace or fields_only))
            action = "stopping"
        else:
            action = "unresponsive"

    current, error = read_engine_record(path)
    if error is not None:
        return EngineDecision("unreadable", found, error)
    if not _same_generation(current, found.record, fields_only=fields_only):
        if action == "uninspectable":
            return EngineDecision(action, found, detail)
        if action not in {"start", "changed"}:
            return _changed_live_record(root, found, current, until=until,
                                        may_attach=not (replace or fields_only))
        return EngineDecision("changed", EngineLookup(ENGINE_UNCLEAR, current))
    return EngineDecision(action, found, detail)


def decide_engine_start(paths: ProjectPaths, *, budget: float, replace: bool,
                        wait_for_exit: bool = True) -> EngineDecision:
    """One budget for lookup, shutdown polling and any changed generation."""
    until = time.monotonic() + budget
    remaining = budget
    while True:
        found = look_up_engine(paths, timeout=remaining, deadline=remaining)
        decision = _decision_for_record(paths.daemon_path, paths.root, found,
                                        until=until, replace=replace, wait_for_exit=wait_for_exit)
        remaining = until - time.monotonic()
        if decision.action != "changed" or remaining <= 0:
            return decision


def write_daemon_lock(path: str | Path, record: DaemonLockRecord) -> None:
    lock_path = Path(path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    # Per-publish temp name. Concurrent publishes are an expected event under
    # second-daemon-wins (an extension respawn while a CLI transient daemon
    # runs; two windows). A shared ``daemon.json.tmp`` lets an interleaved
    # A-write / B-write / A-replace leave B's ``os.replace`` with no source
    # file → ``FileNotFoundError``.
    temp_path = lock_path.with_name(
        f"{lock_path.name}.tmp.{os.getpid()}.{secrets.token_hex(8)}"
    )
    try:
        # The lock file carries the daemon's bearer token; any local process
        # that can read it drives the full API. The creation umask is not
        # trustworthy (a permissive umask would widen the file), so the temp is
        # opened owner-only from the first byte — POSIX mode 0600 or a protected
        # current-user-only Windows DACL — so the token never exists on disk at
        # wider access. Exclusive creation also refuses stale/symlink temp paths.
        fd = open_owner_only_file(temp_path)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(record.to_json(), indent=2, sort_keys=True) + "\n")
        os.replace(temp_path, lock_path)
        enforce_owner_only_file(lock_path)
    except Exception:
        # A successful replace leaves nothing behind; on any failure before it,
        # best-effort clear our own leftover temp so a crashed publish does not
        # litter the lock directory.
        temp_path.unlink(missing_ok=True)
        raise


def _record_matches_raw(current: dict[str, Any], record: DaemonLockRecord) -> bool:
    return (
        current.get("pid") == record.pid
        and current.get("port") == record.port
        and current.get("project_root") == record.project_root
        and current.get("started_at") == record.started_at
    )


def lock_matches(path: str | Path, record: DaemonLockRecord) -> bool:
    current = read_daemon_lock(path)
    if current is None:
        return False
    return _record_matches_raw(current, record)


def daemon_record_replaced(
    current: dict[str, Any] | None, previous: DaemonLockRecord
) -> bool:
    if current is None or record_port(current) is None:
        return False
    pid = current.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    for field in ("project_root", "started_at"):
        value = current.get(field)
        if not isinstance(value, str) or not value.strip():
            return False
    return not _record_matches_raw(current, previous)


class DaemonRuntime:
    """Owns daemon lock publication, ready output, and idle shutdown state."""

    def __init__(
        self,
        project_root: str | Path,
        *,
        host: str,
        port: int,
        idle_timeout_seconds: float,
        lock_check_interval_seconds: float,
    ) -> None:
        self.paths = ProjectPaths(Path(project_root).resolve())
        self.host = host
        self.port = port
        self.idle_timeout_seconds = idle_timeout_seconds
        self.lock_check_interval_seconds = lock_check_interval_seconds
        self.started_at = utc_now()
        # A monotonic companion to ``started_at``: the heartbeat row reports how
        # long this process has been up, and a wall clock that moves would
        # otherwise report a negative or jumped age.
        self._started_monotonic = time.monotonic()
        self.pid = os.getpid()
        # Per-daemon bearer token. Generated once at startup, published in the
        # 0600 lock file and the ready line, and required on every request the
        # app enforces (all routes except ``/health``).
        self.auth_token = secrets.token_urlsafe(32)
        self.last_request_at = time.monotonic()
        self.stop_reason: str | None = None
        self._lock_record: DaemonLockRecord | None = None
        self._lock_written = False
        self._open_streams = 0
        self._waiters: set[asyncio.Event] = set()

    @property
    def uptime_seconds(self) -> float:
        """Seconds since this runtime was constructed."""
        return time.monotonic() - self._started_monotonic

    @property
    def open_streams(self) -> int:
        """How many ``/events`` streams are currently held open."""
        return self._open_streams

    @property
    def lock_record(self) -> DaemonLockRecord:
        return DaemonLockRecord(
            pid=self.pid,
            port=self.port,
            project_root=str(self.paths.root),
            started_at=self.started_at,
            host=self.host,
            token=self.auth_token,
        )

    def set_bound_address(self, host: str, port: int) -> None:
        self.host = host
        self.port = port
        self._lock_record = None

    def mark_request(self) -> None:
        self.last_request_at = time.monotonic()

    def stream_opened(self) -> None:
        """Register an open long-lived stream (the ``/events`` SSE channel).

        An open stream is a connected client, so the daemon must not
        idle-reap itself while one is held — see :meth:`should_stop_for_idle`.
        """
        self._open_streams += 1
        self.mark_request()

    def stream_closed(self) -> None:
        """Deregister a closed stream and restart the idle clock from now.

        The daemon stays alive ``idle_timeout_seconds`` past the moment the
        last client disconnects, then reaps itself.
        """
        if self._open_streams > 0:
            self._open_streams -= 1
        self.mark_request()

    def register_waiter(self) -> asyncio.Event:
        """Hand a polling loop its own wake channel.

        One Event per loop: a single shared Event is cleared by whichever loop
        observes it first, leaving every other loop waiting on that same tick to
        sleep through the wake.
        """
        event = asyncio.Event()
        self._waiters.add(event)
        return event

    def unregister_waiter(self, event: asyncio.Event) -> None:
        """Drop a wake channel when its loop exits."""
        self._waiters.discard(event)

    def poke(self) -> None:
        """Wake every registered polling loop for an early re-read.

        The poke carries no state and asserts no change — it says only "look
        now", and each loop re-reads its own signatures exactly as it does on a
        timed tick. A poke that never arrives costs latency and nothing else.

        Runs on the event-loop thread: ``Event.set`` from a worker thread
        schedules through ``call_soon``, which does not wake a parked loop, so
        the wake would not land until the next timed tick.
        """
        for event in tuple(self._waiters):
            event.set()

    def ready_payload(self, *, initialized: bool) -> dict[str, Any]:
        return {
            "pid": self.pid,
            "port": self.port,
            "host": self.host,
            "project_root": str(self.paths.root),
            "started_at": self.started_at,
            "initialized": initialized,
        }

    def ready_line(self, *, initialized: bool) -> str:
        # The ready line carries the bearer token so a client that spawned this
        # daemon can authenticate to a pre-init instance (which never writes the
        # lock file). Kept off ``ready_payload`` so it does not reach the logged
        # ``log_context``; the ready line goes only to the spawner's pipe/stdout.
        payload = self.ready_payload(initialized=initialized)
        payload["token"] = self.auth_token
        return READY_PREFIX + json.dumps(payload, sort_keys=True)

    def log_context(self, *, initialized: bool | None = None) -> dict[str, Any]:
        payload = self.ready_payload(initialized=self.paths.exists() if initialized is None else initialized)
        if self.stop_reason:
            payload["stop_reason"] = self.stop_reason
        return payload

    @property
    def _lock_coordination_path(self) -> Path:
        return _lock_coordination_path(self.paths.daemon_path)

    def publish_lock_if_initialized(self) -> bool:
        if not self.paths.exists():
            return False
        record = self.lock_record
        # Publish under the coordination lock so a concurrently-exiting daemon's
        # cleanup cannot read the pre-takeover record, then unlink *this* record
        # after we replace it.
        with FileLock(
            self._lock_coordination_path,
            timeout_seconds=_LOCK_COORDINATION_TIMEOUT_SECONDS,
        ).acquire():
            write_daemon_lock(self.paths.daemon_path, record)
        self._lock_record = record
        self._lock_written = True
        return True

    @contextmanager
    def layout_ownership(self):
        """Fence layout launch/publication against the actual daemon takeover.

        Checking the owner before taking an unrelated cache lock leaves a race
        with daemon.json replacement. Hold its existing coordination lock across
        the short durable layout-state transition instead.
        """
        from .layout.coordinator import OwnershipLost

        with FileLock(
            self._lock_coordination_path,
            timeout_seconds=_LOCK_COORDINATION_TIMEOUT_SECONDS,
        ).acquire():
            if self._lock_record is None or not lock_matches(
                self.paths.daemon_path, self._lock_record
            ):
                raise OwnershipLost("Another daemon owns this project")
            yield

    def cleanup_lock(self) -> None:
        record = self._lock_record
        if record is None:
            return
        with FileLock(
            self._lock_coordination_path,
            timeout_seconds=_LOCK_COORDINATION_TIMEOUT_SECONDS,
        ).acquire():
            if lock_matches(self.paths.daemon_path, record):
                if self.paths.authoring_mode:
                    from .authoring_mode import wipe_tmp
                    wipe_tmp(self.paths.root)
                self.paths.daemon_path.unlink(missing_ok=True)

    def should_stop_for_idle(self) -> bool:
        if self.idle_timeout_seconds <= 0:
            return False
        if self._open_streams > 0:
            return False
        return time.monotonic() - self.last_request_at >= self.idle_timeout_seconds

    def should_stop_for_lock_change(self) -> bool:
        if not self._lock_written or self._lock_record is None:
            return False
        current = read_daemon_lock(self.paths.daemon_path)
        return daemon_record_replaced(current, self._lock_record)

    async def monitor_server(self, server: Any) -> None:
        from .capabilities._wolfram_runtime import start_sweep

        start_sweep(self.paths.wolfram_runtime_dir)
        while not getattr(server, "should_exit", False):
            await asyncio.sleep(max(0.1, self.lock_check_interval_seconds))
            if self.should_stop_for_idle():
                self.stop_reason = "idle_timeout"
                server.should_exit = True
                return
            if self.should_stop_for_lock_change():
                self.stop_reason = "lock_changed"
                server.should_exit = True
                return


def bound_address_from_uvicorn_server(
    server: Any, fallback_host: str, fallback_port: int
) -> tuple[str, int]:
    for bound_server in getattr(server, "servers", []) or []:
        for socket in getattr(bound_server, "sockets", []) or []:
            try:
                host, port, *_ = socket.getsockname()
                if isinstance(host, str) and isinstance(port, int):
                    return host, port
            except (OSError, TypeError, ValueError):
                continue
    return fallback_host, fallback_port


def _check_entry(argv: list[str]) -> int:
    """Finish the extension's failed lookup. The JSON input omits the token."""
    import sys

    if len(argv) != 4:
        return 2
    root, path, outcome, deadline_ms = argv
    if outcome not in {ENGINE_NONE, ENGINE_INDETERMINATE, ENGINE_UNCLEAR,
                       ENGINE_OTHER, ENGINE_REFUSED, ENGINE_NO_PORT}:
        return 2
    try:
        # Translate the caller's expiry once. Interpreter startup counts
        # against the same budget as lookup, and polling uses monotonic time.
        remaining = int(deadline_ms) / 1000 - time.time()
        until = time.monotonic() + max(0, min(10, remaining))
        previous = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if previous is not None and not isinstance(previous, dict):
            return 2
        if (previous is None) != (outcome in {ENGINE_NONE, ENGINE_INDETERMINATE}):
            return 2
    except (ValueError, OverflowError, RecursionError):
        return 2
    decision = _decision_for_record(
        Path(path), Path(root), EngineLookup(outcome, previous), until=until, fields_only=True
    )
    record = decision.lookup.record or {}
    line = {"version": 1, "decision": decision.action}
    for key, kind in (("pid", int), ("port", int), ("host", str), ("started_at", str)):
        value = record.get(key)
        line[key] = value if type(value) is kind else None
    if decision.detail is not None:
        line["detail"] = decision.detail
    print(json.dumps(line, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    import sys

    raise SystemExit(_check_entry(sys.argv[1:]))
