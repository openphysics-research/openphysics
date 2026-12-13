"""Capability plugin and compute backend interfaces."""

from __future__ import annotations

import asyncio
import math
import os
import subprocess
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Literal

from openphysics.common import ReadyCheck
from openphysics.oscompat import expand_user, find_executable, project_executable_path
from openphysics.oscompat.regular_files import path_kind


#: How long a classified CAS license/activation verdict stays authoritative.
#: One constant for every holder of that verdict: the compute backends that
#: record it in process memory, the record they persist to
#: ``project_state_values`` for the daemon, and the daemon-side readers of that
#: record (the ``cas_license`` attention item and the license readiness row).
#: A second, independently chosen staleness bound anywhere in that chain would
#: let two processes disagree about whether the same verdict still stands.
LICENSE_VERDICT_TTL_S = 60.0

#: ``project_state_values`` key holding one capability's persisted license
#: verdict. The compute process writes it on every record/clear; the daemon
#: reads it, since the two processes share only SQLite.
def license_verdict_state_key(capability_id: str) -> str:
    return f"cas_license_verdict:{capability_id}"


#: ``project_state_values`` key holding the kernel an MCP server last
#: identified for a compute capability. The MCP process, which evaluates,
#: writes it; the daemon, which composes the skills and serves the readiness
#: rows without evaluating, reads it.
def kernel_identity_state_key(capability_id: str) -> str:
    return f"cas_kernel_identity:{capability_id}"


#: How long one store read of a persisted verdict is reused. Purely a
#: read-coalescing window for the attention cache key, which is recomputed on
#: every SSE tick of every connected client: without it each tick would open its
#: own SQLite connection for a row that changes only when a compute call runs.
#: Deliberately *not* a staleness bound — expiry is always recomputed from the
#: record's own ``recorded_at`` against ``LICENSE_VERDICT_TTL_S``, so this window
#: delays noticing a *new* verdict and never extends an expired one.
_PERSISTED_VERDICT_POLL_S = 2.0


def recorded_settings_revision(config_key: Any) -> int | None:
    """The settings revision a verdict's ``config_key`` was taken at.

    The key is a tuple whose first element is that revision (``None`` when no
    store was wired to read it). Persisting that element rather than re-reading
    the revision keeps the stored record and the in-process verdict describing
    the same moment.
    """
    if isinstance(config_key, tuple) and config_key:
        first = config_key[0]
        return int(first) if isinstance(first, int) else None
    return None


class PersistedLicenseVerdict:
    """Reader for the license verdict a compute process left in the store.

    Compute runs in the MCP process; the attention inbox and the dashboard's
    readiness rows are served by the daemon, and the two share only SQLite. This
    is the daemon's side of that seam, and it applies the same two retirement
    rules the recording process applies to its own copy: the shared
    :data:`LICENSE_VERDICT_TTL_S`, and the settings revision the verdict was
    taken under. Without the second, a verdict the user has just fixed by
    changing a setting would keep the tier-1 inbox item and the readiness row
    standing for the rest of its TTL — the contract promises a capability
    settings change clears it.

    The route signature the writer records is deliberately *not* checked here:
    resolving a route is the compute process's business (it costs a kernel probe
    on Wolfram's side and a filesystem walk on Maple's), and this process could
    not recompute one to compare against. It is not a gap in the rule — a route
    changes because a config value changed, and the settings revision covers
    that. The field is kept because the stored record is a diagnostic a
    maintainer reads, and it names which install produced the verdict.
    """

    def __init__(self, store: Any | None, capability_id: str) -> None:
        self._store = store
        self._key = license_verdict_state_key(capability_id)
        self._cached: dict[str, Any] | None = None
        self._cached_revision: int | None = None
        self._cached_at: float | None = None

    def _refresh(self) -> None:
        """Take one reading of the store, at most once per poll window.

        Both reads live inside the one window: the attention cache key is
        recomputed on every SSE tick of every connected client, and a revision
        read is the same class of cost as the record read it qualifies.
        """
        store = self._store
        if store is None:
            return
        now = time.monotonic()
        if self._cached_at is not None and (now - self._cached_at) < _PERSISTED_VERDICT_POLL_S:
            return
        self._cached_at = now
        try:
            record = store.get_state_value(self._key)
        except Exception:  # noqa: BLE001 — a missing verdict is not an error
            record = None
        self._cached = record if isinstance(record, dict) else None
        # Only a record worth honouring costs the second read; the common state
        # is no record at all.
        if self._cached is None:
            self._cached_revision = None
            return
        try:
            self._cached_revision = int(store.get_revision("settings"))
        except Exception:  # noqa: BLE001 — an unreadable revision is not an error
            self._cached_revision = None

    def health(self) -> dict[str, Any] | None:
        """``{"status", "detail", "checked_at"}`` from the persisted record, or
        ``None`` when there is none, it has aged past the shared TTL, or the
        settings have moved since it was taken."""
        self._refresh()
        record = self._cached
        if record is None:
            return None
        recorded_at = record.get("recorded_at") or record.get("checked_at")
        age = _age_seconds(recorded_at)
        if age is None or age >= LICENSE_VERDICT_TTL_S:
            return None
        recorded_revision = record.get("config_revision")
        if (
            isinstance(recorded_revision, int)
            and self._cached_revision is not None
            and recorded_revision != self._cached_revision
        ):
            return None
        return {
            "status": str(record.get("status") or "unknown"),
            "detail": record.get("detail"),
            "checked_at": record.get("checked_at"),
        }


# Read size for the incremental stdout/stderr drain.
_STREAM_CHUNK_BYTES = 65536


class StreamLimitExceeded(Exception):
    """A child wrote more than its collector's limit to one of its streams."""

    def __init__(self, stream: str, limit_bytes: int) -> None:
        super().__init__(f"{stream} passed {limit_bytes} bytes")
        #: ``"stdout"`` or ``"stderr"``.
        self.stream = stream
        self.limit_bytes = limit_bytes


class StreamCollector:
    """Drain a child's stdout and stderr incrementally, keeping what arrived.

    ``communicate()`` buffers internally and hands the buffer over only on
    completion, so cancelling it at a timeout throws away everything the child
    had already written — the partial record a timed-out run is diagnosed from.
    Reading into buffers this object owns means the timeout path still holds
    them.

    ``limit_bytes`` bounds each stream separately: once either has delivered
    more than that many bytes, :meth:`collect` raises
    :class:`StreamLimitExceeded`, keeping what had arrived. ``None`` reads
    without a bound.
    """

    def __init__(self, process: Any, *, limit_bytes: int | None = None) -> None:
        self._process = process
        self._limit_bytes = limit_bytes
        self._stdout: list[bytes] = []
        self._stderr: list[bytes] = []

    async def _drain(self, stream: Any, into: list[bytes], name: str) -> None:
        if stream is None:
            return
        received = 0
        while True:
            chunk = await stream.read(_STREAM_CHUNK_BYTES)
            if not chunk:
                return
            into.append(chunk)
            received += len(chunk)
            if self._limit_bytes is not None and received > self._limit_bytes:
                raise StreamLimitExceeded(name, self._limit_bytes)

    async def _feed(self, payload: bytes | None) -> None:
        """Write the child's program to its stdin and close it.

        A child that dies mid-write leaves a broken pipe; that is the run
        failing, not this write, so it is swallowed and the streams still
        report what the child managed to say.
        """
        stdin = getattr(self._process, "stdin", None)
        if stdin is None:
            return
        try:
            if payload:
                stdin.write(payload)
                await stdin.drain()
            stdin.close()
        except (BrokenPipeError, ConnectionResetError, RuntimeError, OSError):
            return

    async def collect(
        self, *, timeout: float | None, input: bytes | None = None
    ) -> tuple[bytes, bytes]:
        """Both streams to EOF and the child reaped, bounded by ``timeout``.

        ``None`` means unbounded. Raises :class:`asyncio.TimeoutError` on the
        bound, and :class:`StreamLimitExceeded` on the collector's limit, after
        either of which :meth:`partial_stdout` still answers.

        Every other failure of the drain — a broken pipe, a cancelled call —
        raises too, and the caller's timeout handling covers only the bound. The
        cleanup below therefore hangs off every exit, not the timeout alone: a
        drain that died for any reason leaves a live child, and the caller has
        stopped reading it. Each read is cancelled there by itself: a ``gather``
        that one read failed is already done, and cancelling it leaves the
        other reads running.
        """
        tasks = [
            asyncio.ensure_future(self._feed(input)),
            asyncio.ensure_future(
                self._drain(self._process.stdout, self._stdout, "stdout")
            ),
            asyncio.ensure_future(
                self._drain(self._process.stderr, self._stderr, "stderr")
            ),
        ]
        try:
            async with asyncio.timeout(timeout):
                await asyncio.gather(*tasks)
                await self._process.wait()
        except BaseException:
            for task in tasks:
                task.cancel()
            with suppress(BaseException):
                await asyncio.gather(*tasks, return_exceptions=True)
            raise
        return b"".join(self._stdout), b"".join(self._stderr)

    def partial_stdout(self) -> str:
        """What the child had written to stdout when the bound fired."""
        return self.partial_stdout_unstripped().strip()

    def partial_stdout_unstripped(self) -> str:
        """What the child had written to stdout, as written: a line end at the
        end of it is the end of a whole line, and a reader of the stream needs
        to tell it from a line the child was still writing."""
        return b"".join(self._stdout).decode("utf-8", errors="replace")


@dataclass(frozen=True, slots=True)
class CallTimeout:
    """The wall bound one compute call runs under, and where it came from."""

    #: Seconds, or ``None`` for no bound at all.
    seconds: float | None
    #: What to name in a timeout message — the config path, or the call itself.
    source: str
    #: The clamp notice, when the requested value was cut down to the ceiling.
    notes: tuple[str, ...] = ()


def invalid_timeout_message(requested: Any) -> str | None:
    """Why ``requested`` cannot bound a call, or ``None`` when it can.

    A zero or negative bound would arm a timer that fires before the kernel
    starts, so every such call would report a timeout it never had a chance to
    avoid; a non-number cannot bound anything at all. Refused at the boundary
    with the reason and the two valid shapes, the way an unrecognised
    ``output_form`` is.
    """
    if requested is None:
        return None
    # Agent-facing refusal.
    advice = (
        "Pass a positive number of seconds, or omit it for the capability's "
        "Timeout setting."
    )
    try:
        value = float(requested)
    except (TypeError, ValueError):
        return f"Invalid timeout: {requested!r}. {advice}"
    if not math.isfinite(value) or value <= 0:
        return f"Invalid timeout: {requested!r}. {advice}"
    return None


def resolve_call_timeout(
    requested: float | None, *, ceiling: float | None, config_path: str
) -> CallTimeout:
    """Reconcile a per-call ``timeout`` with the capability's configured ceiling.

    No request takes the configured value. A request is honoured up to that
    value and clamped to it beyond — choosing the bound a computation may run
    for stays the user's decision, and the config knob is where they make it. A
    null ceiling removes it, so a null config with no request is unbounded.
    """
    if requested is None:
        return CallTimeout(seconds=ceiling, source=config_path)
    if ceiling is not None and requested > ceiling:
        # Agent-facing notice on a clamped call.
        notice = (
            f"Note: requested timeout {requested:g} s exceeds the system "
            f"ceiling; {ceiling:g} s applied (`{config_path}` — the user can "
            "raise or clear it in Settings → Capabilities)."
        )
        return CallTimeout(seconds=ceiling, source=config_path, notes=(notice,))
    return CallTimeout(seconds=requested, source="the timeout requested for this call")


def timeout_warning(timeout_s: float | None, source: str) -> str:
    """The warning a timed-out run carries, naming the bound that fired.

    ``source`` distinguishes the capability's Timeout setting from a bound the
    call itself asked for, since only the former is the user's to raise.
    """
    seconds = "no" if timeout_s is None else f"{timeout_s:g}"
    return f"Timed out after {seconds}s ({source})"


def _age_seconds(stamp: Any) -> float | None:
    """Seconds since an ISO-8601 UTC stamp, or ``None`` when unreadable.

    Wall clock rather than a monotonic reading, because the writer and the
    reader are different processes; a clock the host moved backwards yields a
    negative age, which reads as fresh and costs at most one extra TTL window.
    """
    if not isinstance(stamp, str) or not stamp:
        return None
    try:
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - parsed).total_seconds()


def screen_availability(readiness_checks: list[ReadyCheck]) -> tuple[bool, str]:
    """Host-screen a capability from its readiness checks.

    Unavailable when any check is ``blocking`` (a required host dependency is
    absent, e.g. 'julia not on PATH'); the reason is that check's message.
    ``warning`` / ``ready`` / ``unknown`` leave the capability available. This
    is the single source of the screening policy shared by the wizard and the
    Settings Capabilities group.
    """
    for check in readiness_checks:
        if check.status == "blocking":
            return False, check.message
    return True, ""


# Usability-probe results, keyed by the exact argv probed. Resolution answers
# "a file of that name exists"; only running it answers "and it works". The
# probe is a subprocess, and readiness refreshes on a cadence, so a short TTL
# keeps a refresh burst to one spawn per binary. Process-level: the daemon's
# capability objects are rebuilt often, the host's toolchain is not.
_USABILITY_TTL_SECONDS = 300.0
_usability_cache: dict[tuple[str, ...], tuple[bool, float]] = {}


def probe_executable_usable(
    executable: str,
    *,
    args: Sequence[str] = ("--version",),
    timeout: float = 5.0,
    ttl: float = _USABILITY_TTL_SECONDS,
) -> bool:
    """Whether ``executable`` actually runs — the cheap per-family usability probe.

    ``find_executable`` is ``shutil.which``: a name-exists lookup that never runs
    the binary, so a present-but-non-functional executable resolves and then
    fails on first use (confirmed on macOS without Xcode Command Line Tools,
    where ``/usr/bin/git`` exists as a shim that fails every invocation). This
    closes that gap for the families where running the tool is cheap and
    deterministic: a version banner is a pure read, costs tens of milliseconds,
    and takes the same argument on every platform.

    ``True`` when the command exits zero with output, ``False`` on a non-zero
    exit, an OS error spawning it, a timeout, or empty output — the
    present-but-broken signal. Result cached for ``ttl`` seconds against the
    exact argv, so a readiness burst spawns once.

    Families that cannot afford this are not probed: Git's macOS shim may open
    an installer dialog, licensed CAS kernels take seconds to launch, and a
    user-supplied routing command may make a remote round trip.
    """
    if not executable:
        return False
    key = (str(executable), *(str(item) for item in args))
    now = time.monotonic()
    cached = _usability_cache.get(key)
    if cached is not None and (now - cached[1]) < ttl:
        return cached[0]
    from openphysics.oscompat import probe_executable_version

    usable = (
        probe_executable_version(key[0], args=key[1:], timeout=timeout) is not None
    )
    _usability_cache[key] = (usable, now)
    return usable


@dataclass(frozen=True, slots=True)
class NamedExecutable:
    """What a person named for a capability's executable, as its lookup reads
    it: ``value`` is the value as written, ``expanded`` whether the lookup
    expands a leading ``~`` in it, and ``variable`` the environment variable it
    was read from, where it came from one. ``candidate`` is the lookup input
    when the setting was interpreted against the project root."""

    value: str
    expanded: bool = False
    variable: str | None = None
    candidate: str | None = None

    @classmethod
    def from_project(
        cls, value: str, root: Path | None, *, explicit: bool = False,
    ) -> NamedExecutable:
        return cls(value, candidate=project_executable_path(value, root, explicit=explicit))


def inspection_reason(error: BaseException) -> str:
    """The reason an error kept a path from being inspected: the system's own
    text where the error carries one, and the error's text otherwise."""
    return str(getattr(error, "strerror", None) or error)


def _named_not_inspected(named: NamedExecutable | None) -> str | None:
    """The reason ``named`` could not be inspected, or ``None`` where it was,
    or nothing was named. A value with no directory part is not inspected."""
    if named is None or not named.value:
        return None
    if named.candidate is not None:
        candidate = named.candidate
    else:
        candidate = expand_user(named.value) if named.expanded else Path(named.value)
    if not os.path.dirname(candidate):
        return None
    error = path_kind(candidate).error
    return None if error is None else inspection_reason(error)


def directory_entries(
    directory: Path, passed_over: list[tuple[Path, OSError]] | None = None
) -> list[Path]:
    """The entries of ``directory``, in the order the system lists them, and
    none where it cannot be listed; such a directory is added to
    ``passed_over``, with the error its listing raised, where a list is
    given."""
    try:
        names = os.listdir(directory)
    except OSError as error:
        if passed_over is not None:
            passed_over.append((directory, error))
        return []
    return [directory / name for name in names]


def trusted_library_dirs_message(
    missing: list[str], not_inspected: dict[str, str]
) -> str:
    """The libraries row's sentence for trusted library directories that are
    missing, and for those that could not be inspected, each with its reason."""
    sentences: list[str] = []
    if missing:
        sentences.append("Missing trusted library directories: " + ", ".join(sorted(missing)))
    if not_inspected:
        sentences.append(
            "Trusted library directories that could not be accessed: "
            + ", ".join(f"{entry} ({not_inspected[entry]})" for entry in sorted(not_inspected))
        )
    return ". ".join(sentences)


def host_executable_check(
    *,
    check_id: str,
    label: str,
    name: str,
    resolved: str | None,
    install_hint: str,
    usable: bool | None = None,
    unusable_remedy: str | None = None,
    named: NamedExecutable | None = None,
) -> ReadyCheck:
    """Build the canonical readiness check for a capability's required host
    executable, given that capability's own resolution of it.

    Host-screening (:func:`screen_availability`) keys on one signal: a ``blocking``
    check means a required host dependency is absent, so the capability is screened
    out of the wizard / Settings. An unresolved executable is therefore ``blocking``
    (never a soft ``warning``); a resolved one is ``ready``. Routing every
    executable-backed capability through this keeps that signal uniform — a new
    capability resolves its interpreter/engine however it must, calls this, and
    host-screening picks it up with no further wiring.

    ``usable`` carries the family's usability verdict when it ran one
    (:func:`probe_executable_usable`): ``False`` means the executable resolved
    but does not run, which is the same unavailability as absence — the
    capability would fail on first use either way — so it is ``blocking`` too,
    under a message that says which of the two happened. ``None`` means the
    family runs no probe, and resolution alone decides, as before.

    ``named`` is the value the capability's lookup was handed, where a setting
    in force or an environment override named one. Where the lookup found
    nothing and that value is a path that could not be inspected, the check is
    ``blocking`` under a message that says so, with the system's reason and no
    remedy; a lookup that found the executable is not second-guessed.
    """
    if resolved is None:
        reason = _named_not_inspected(named)
        if reason is not None and named is not None:
            if named.variable is not None:
                message = (
                    f"{label}: {named.value}, from the environment variable "
                    f"{named.variable}, could not be accessed ({reason})."
                )
            else:
                message = f"{label}: {named.value} could not be accessed ({reason})."
            return ReadyCheck(
                id=check_id,
                label=label,
                status="blocking",
                message=message,
            )
        return ReadyCheck(
            id=check_id,
            label=label,
            status="blocking",
            message=f"{label} ({name}) is not detected on your system.",
            remedy=install_hint,
        )
    if usable is False:
        return ReadyCheck(
            id=check_id,
            label=label,
            status="blocking",
            message=(
                f"{label} ({name}) resolves to {resolved} but does not run — "
                "the install is present and broken, so calls to it would fail."
            ),
            remedy=unusable_remedy or install_hint,
        )
    return ReadyCheck(
        id=check_id,
        label=label,
        status="ready",
        message=f"Using {name} at {resolved}.",
    )


OPERATING_MODES = ("auto", "binary", "script")


def normalize_operating_mode(value: object) -> str:
    """Coerce a configured operating mode to one of ``OPERATING_MODES`` (else auto)."""
    text = str(value or "").strip().lower()
    return text if text in OPERATING_MODES else "auto"


def coerce_command(value: object) -> list[str]:
    """Coerce a configured ``*_command`` to a list of string tokens.

    A non-list — or a list with any non-string item — is treated as **unset**
    (empty), never coerced. A bare string in particular must not be split into a
    character list: an ambiguous command fails loud as "no command" (the mode
    then degrades to auto with a warning), it is not guessed at.
    """
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return list(value)
    return []


def effective_operating_mode(
    operating_mode: str, *, path: str | None, command: list[str] | None
) -> tuple[str, str | None]:
    """The operating mode actually in force, plus a warning when the chosen mode's
    backing field is empty (it then degrades to ``auto``).

    The shared degradation rule behind every capability's executable-source
    override: a ``binary`` mode with no path, or a ``script`` mode with
    no command, falls back to auto-detection rather than failing silently.
    """
    if operating_mode == "binary" and not path:
        return "auto", (
            "Operating mode is 'binary' but no path is set; falling back to auto-detection."
        )
    if operating_mode == "script" and not command:
        return "auto", (
            "Operating mode is 'script' but no command is set; falling back to auto-detection."
        )
    return operating_mode, None


def resolve_with_override(
    *,
    mode: str,
    command: list[str] | None,
    binary_resolver: Callable[[], str | None],
    auto_resolver: Callable[[], str | None],
    project_root: Path | None = None,
) -> str | None:
    """Resolve the host executable using the effective operating-mode override.

    ``mode`` is the *effective* mode (post-:func:`effective_operating_mode`). In
    ``script`` mode checks the routing command's ``argv[0]`` as a project path or
    a name on PATH. ``binary`` and ``auto`` defer to the capability's resolvers.
    Readiness and invocation receive an absolute path.
    """
    if mode == "script":
        resolved = (
            find_executable([project_executable_path(command[0], project_root)])
            if command else None
        )
    elif mode == "binary":
        resolved = binary_resolver()
    else:
        resolved = auto_resolver()
    return str(Path(resolved).absolute()) if resolved else None


# --------------------------------------------------------- package presence probe


class PackagePresence(Enum):
    """Three-way result of a find-don't-load package probe.

    The gate fails *open*: ``available`` counts ``PRESENT`` **or** ``ERROR`` as usable,
    so a capability is omitted only on a ``ABSENT`` (a confident, exit-1 not-found). A
    spawn failure / timeout is ``ERROR`` and renders the capability *degraded*, never
    silently stripped — the opposite of collapsing absent↔error to one value (which is
    why this cannot reuse ``probe_executable_version``).
    """

    PRESENT = "present"
    ABSENT = "absent"
    ERROR = "error"


def classify_probe_returncode(returncode: int) -> PackagePresence:
    """Map a probe process's exit code to a :class:`PackagePresence`.

    The probe command (:func:`python_package_probe_argv`) is written so **exit 0 =
    present**, **exit 1 = confident absent**; any *other* exit code is an unexpected
    probe failure and classifies as ``ERROR`` (fail-open), alongside the spawn-error /
    timeout paths the runner catches.
    """
    if returncode == 0:
        return PackagePresence.PRESENT
    if returncode == 1:
        return PackagePresence.ABSENT
    return PackagePresence.ERROR


PACKAGE_PROBE_TIMEOUT_S = 10.0
PACKAGE_AVAILABILITY_TTL_S = 60.0

# Module-level cache so presence persists across composes (compose is per-trigger,
# not per-turn). Keyed on the full probe argv — the argv *is* the complete
# semantic key (interpreter, flags, package), so a changed interpreter override or
# probe form yields a fresh key (automatic invalidation). Value is
# ``(PackagePresence, monotonic_ts)``.
_package_presence_cache: dict[tuple[str, ...], tuple[PackagePresence, float]] = {}


def python_package_probe_argv(interpreter: str, package: str) -> list[str]:
    """``argv`` for a find-don't-load Python import probe (exit 0 present / 1 absent).

    ``importlib.util.find_spec`` locates a module without importing it, so package
    ``__init__`` side effects never run mid-compose. ``-I`` (isolated mode) keeps the
    daemon's cwd, ``PYTHONPATH``, and user site-packages out of the search path, so
    the probe answers for the interpreter's own environment — a stray ``sympy/``
    directory where the daemon happens to run must not read as present.
    """
    code = (
        "import importlib.util as u, sys; "
        f"sys.exit(0 if u.find_spec({package!r}) else 1)"
    )
    return [interpreter, "-I", "-c", code]


def probe_package_presence(
    argv: list[str],
    *,
    timeout: float = PACKAGE_PROBE_TIMEOUT_S,
    ttl: float = PACKAGE_AVAILABILITY_TTL_S,
) -> PackagePresence:
    """Run a find-don't-load package probe, TTL-cached and fail-open.

    Cached on the full ``argv`` tuple — the argv carries every input the result
    depends on. A fresh cached result (within ``ttl``) is returned without spawning.
    Otherwise the probe runs under a bounded timeout and the exit code is classified
    (:func:`classify_probe_returncode`); a spawn error / timeout classifies as
    ``ERROR`` (fail-open). The result is cached.
    """
    cache_key = tuple(argv)
    now = time.monotonic()
    cached = _package_presence_cache.get(cache_key)
    if cached is not None and (now - cached[1]) < ttl:
        return cached[0]
    try:
        completed = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        result = classify_probe_returncode(completed.returncode)
    except (OSError, subprocess.TimeoutExpired):
        result = PackagePresence.ERROR
    _package_presence_cache[cache_key] = (result, now)
    return result


def clear_package_presence_cache() -> None:
    """Drop all cached package-presence results (test/invalidation seam)."""
    _package_presence_cache.clear()


REAP_AFTER_KILL_TIMEOUT_S = 5.0


async def reap_after_kill(process: Any, *, timeout: float | None = None) -> None:
    """Collect a stopped child and drain its pipes under a hard time bound.

    Called once the child's process tree has been stopped: by an evaluation
    that stopped reading a running child (its timeout, its output limit, a
    drain that failed for any other reason), and by a kernel pool that
    discards a kernel. This final ``communicate()`` reaps the transport. A
    double-forked grandchild can inherit the stdout/stderr pipe and outlive
    the parent, so an unbounded drain would let a stopped call wait forever on
    a pipe nothing will close. Bounding it trades a possibly-incomplete (and
    discarded) final read for a guaranteed return.
    """
    bound = REAP_AFTER_KILL_TIMEOUT_S if timeout is None else timeout
    with suppress(asyncio.TimeoutError):
        await asyncio.wait_for(process.communicate(), timeout=bound)


@dataclass(slots=True, frozen=True)
class CapabilityTool:
    """Capability-contributed tool metadata."""

    name: str
    description: str
    surface: Literal["mcp", "daemon"]


@dataclass(slots=True, frozen=True)
class CapabilityInstructionBlock:
    """Composable instruction block metadata."""

    block_id: str
    title: str
    summary: str


@dataclass(slots=True, frozen=True)
class CapabilityOverrideDescriptor:
    """Declare a capability's host executable as override-able and name the
    config keys backing each operating mode. The backend owns this signal — the
    Settings UI renders the operating-mode control from it rather than hardcoding
    which capabilities can be routed, so the two cannot drift. The mode key is
    always ``operating_mode`` (under ``capabilities.<id>``), so it is implicit.
    """

    path_key: str  # binary-mode key, e.g. "wolframscript_path"
    command_key: str  # script-mode key, e.g. "wolframscript_command"
    binary_label: str  # file-select label, e.g. "wolframscript binary"


@dataclass(slots=True, frozen=True)
class CapabilityDefinition:
    """Provider-independent capability declaration."""

    capability_id: str
    display_name: str
    tool_surface: tuple[CapabilityTool, ...]
    instruction_blocks: tuple[CapabilityInstructionBlock, ...]
    #: One-line, user-facing summary of what the capability does — surfaced as the
    #: wizard / Settings hover hint when the capability is available (a first-time
    #: user should be able to tell what, e.g., "Cartography" is from this alone).
    description: str = ""
    provider_constraints: tuple[str, ...] = ()
    #: When set, the capability's host executable can be overridden (binary path or
    #: routing command); the Settings detail view renders the operating-mode control
    #: from this. ``None`` means toggle-only (no executable to route).
    override: CapabilityOverrideDescriptor | None = None


@dataclass(slots=True, frozen=True)
class TrustedLibrary:
    """Trusted library discovered for a compute backend."""

    kind: Literal["library", "collection"]
    name: str
    context: str | None
    path: str
    entrypoint: str | None = None
    load_hint: str | None = None
    bootstrap_var: str | None = None
    children: list["TrustedLibrary"] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ComputeResult:
    """Normalized compute result shared across compute backends."""

    output: str
    output_form: str
    backend: str
    input: str
    success: bool
    warnings: list[str] = field(default_factory=list)
    error: str | None = None
    duration_ms: int | None = None
    command: tuple[str, ...] = field(default_factory=tuple)
    libraries: list[TrustedLibrary] = field(default_factory=list)
    sandboxed: bool = False
    source_kind: Literal["expression", "script"] = "expression"
    source_path: str | None = None
    #: Operational notices rather than statements about the mathematics: how
    #: the call and its list of kernel messages were bounded (the per-call
    #: timeout clamp, the count of the messages not listed), and the lines the
    #: kernel's launcher wrote to its standard error on a run that wrote its
    #: result and exited cleanly. Kept apart from ``warnings``, which carries
    #: kernel diagnostics and drives the warning-class headline.
    notes: list[str] = field(default_factory=list)
    #: The kernel that served the call: product and version (``Wolfram 14.0.0``),
    #: absent the version when no identity was observed.
    kernel: str | None = None
    #: How that kernel was reached — launcher plus operating mode
    #: (``wolframscript -local, auto mode``).
    kernel_route: str | None = None
    #: CAS-agnostic run provenance (kernel version, injected/effective seed, …)
    #: for the sidecar record; populated on script runs. Sidecar-only — deliberately
    #: excluded from ``to_agent_dict`` (the agent does not need it echoed).
    provenance: dict[str, str] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["libraries"] = [library.to_dict() for library in self.libraries]
        return payload

    def to_agent_dict(self) -> dict[str, Any]:
        """Return an agent-facing payload that omits echoed input and internal
        plumbing fields. The agent already has the `input`/`command` it just
        sent, and does not need `backend`/`source_*`/`sandboxed`/`libraries`
        echoed back. We keep only the fields the agent needs to act on the
        result: the produced output, success/error, warnings, and timing —
        plus the kernel identity, which the agent cannot derive and which a
        result-divergence report is undiagnosable without."""
        payload: dict[str, Any] = {
            "output": self.output,
            "output_form": self.output_form,
            "success": self.success,
            "warnings": list(self.warnings),
            "duration_ms": self.duration_ms,
        }
        if self.notes:
            payload["notes"] = list(self.notes)
        if self.kernel:
            payload["kernel"] = self.kernel
        if self.kernel_route:
            payload["kernel_route"] = self.kernel_route
        if self.error:
            payload["error"] = self.error
        return payload


class ComputeBackend(ABC):
    """Abstract compute backend used by capability plugins."""

    name: str

    @abstractmethod
    async def evaluate(self, expression: str, **kwargs: Any) -> ComputeResult:
        """Evaluate an expression and return a normalized result."""

    @abstractmethod
    async def run_script(self, script_path: str | Path, **kwargs: Any) -> ComputeResult:
        """Run a script file and return a normalized result."""

    @abstractmethod
    async def list_libraries(self, *, force_refresh: bool = False) -> list[TrustedLibrary]:
        """Return trusted libraries visible to the backend."""


class CapabilityPlugin(ABC):
    """Provider-aware but provider-independent capability interface."""

    definition: CapabilityDefinition

    @property
    def capability_id(self) -> str:
        return self.definition.capability_id

    @property
    def display_name(self) -> str:
        return self.definition.display_name

    @abstractmethod
    def enabled(self) -> bool:
        """Whether the capability is enabled for the current project."""

    @abstractmethod
    def host_readiness_checks(self) -> list[ReadyCheck]:
        """Return this capability's machine probes, as if it were enabled.

        These answer one question — what is installed on this host and does it
        run — and nothing about the project's configuration. Probing a
        capability the user has switched off costs the same subprocess as
        probing an enabled one and gives the same answer, so the result is a
        host fact with a host lifetime: it survives every enable/disable write
        and is re-taken when the machine may have changed.
        """

    @abstractmethod
    def disabled_readiness_checks(self) -> list[ReadyCheck]:
        """Return the rows this capability shows while it is switched off.

        A placeholder standing in for the machine probes, so a disabled
        capability still occupies one readiness row saying why it is quiet.
        """

    def readiness_checks(self) -> list[ReadyCheck]:
        """Return capability-contributed readiness checks for the current config.

        The display view: the disabled placeholder while the capability is off,
        the machine probes while it is on. Assembly layers that hold a retained
        host snapshot make the same choice against live config instead of
        calling this, which is what lets a toggle re-render from cache.
        """
        if not self.enabled():
            return self.disabled_readiness_checks()
        return self.host_readiness_checks()

    def host_screening_checks(self) -> list[ReadyCheck]:
        """Return the host checks the availability screen reads.

        :meth:`host_readiness_checks` less any check that starts a compute
        kernel or opens a network connection, so the screen is cheap enough to
        run while the MCP server builds its tool list. Such a check is never
        ``blocking``, so leaving it out changes no verdict. The default is the
        whole of :meth:`host_readiness_checks`; a capability with such a check
        overrides this.
        """
        return self.host_readiness_checks()

    def available(self) -> bool:
        """The host screen: whether this capability's dependencies are present.

        Delegates to :func:`screen_availability` over the capability's
        screening checks (:meth:`host_screening_checks`) while it is enabled,
        and over its disabled placeholder while it is off. Consumed by
        :meth:`mcp_tools`'s tool-surface gate; the wizard and the Settings
        panel read the same screening through the service's cached host
        snapshot instead. Fails open by construction: only a ``blocking``
        check (a confident absence, e.g. an executable that did not resolve)
        marks a capability unavailable — an error-shaped condition is reported
        ``warning`` and leaves the capability available but degraded.
        """
        checks = (
            self.host_screening_checks()
            if self.enabled()
            else self.disabled_readiness_checks()
        )
        available, _reason = screen_availability(checks)
        return available

    def mcp_tools(self) -> tuple[CapabilityTool, ...]:
        """Return effective MCP tools for the current project config.

        Gated on ``enabled && available``: a capability whose host dependency is
        confidently absent contributes no tools, so an agent is never offered
        ``cap.maple.evaluate`` with no kernel installed only to have the call fail.
        Availability, not the enable toggle, is what degrades a capability whose
        host went missing. A capability that declares no MCP tool returns none
        without being screened.
        """
        tools = tuple(
            tool for tool in self.definition.tool_surface if tool.surface == "mcp"
        )
        if not tools or not self.enabled() or not self.available():
            return ()
        return tools


@dataclass(slots=True)
class CapabilityRegistry:
    """Small in-memory registry for built-in and configured capabilities."""

    _capabilities: dict[str, CapabilityPlugin] = field(default_factory=dict)

    def register(self, capability: CapabilityPlugin) -> CapabilityPlugin:
        self._capabilities[capability.capability_id] = capability
        return capability

    def get(self, capability_id: str) -> CapabilityPlugin | None:
        return self._capabilities.get(capability_id)

    def enabled(self) -> list[CapabilityPlugin]:
        return [capability for capability in self._capabilities.values() if capability.enabled()]

    def readiness_checks(self) -> list[ReadyCheck]:
        checks: list[ReadyCheck] = []
        for capability in self._capabilities.values():
            checks.extend(capability.readiness_checks())
        return checks

    def list(self) -> list[CapabilityPlugin]:
        return list(self._capabilities.values())
