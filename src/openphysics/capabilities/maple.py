"""Maple capability and ``cmaple``-backed compute backend.

A second CAS capability beside Mathematica, built to the same shared
``ComputeBackend`` / ``CapabilityPlugin`` contract but following Maple's grain:
the kernel is driven directly (``cmaple`` + a controlled argv with the capture
wrapper fed on stdin), output is captured through base64-framed markers, and
resource limits ride the kernel's own ``-T`` flags.

Sandbox layering: the core evaluate/run_script + capture round-trip is wired first;
``_secure_flags`` returns nothing yet, so the kernel runs unsandboxed. There is
no MCP surface yet, so the backend is reachable only from tests until the
kernel secure mode is in place.
"""

from __future__ import annotations

import asyncio
import atexit
import base64
from contextlib import contextmanager, suppress
from contextvars import ContextVar
import fnmatch
import math
import os
import random
import re
import sys
import time
import weakref
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterator

from openphysics.common import ReadyCheck, utc_now
from openphysics.logging import ProjectLogger
from openphysics.oscompat import (
    MemoryWatchResult,
    MemoryWatchState,
    ProcessTreeController,
    detect_platform_profile,
    expand_user,
    project_executable_path,
)
from openphysics.oscompat.regular_files import path_kind
from openphysics.project import DEFAULT_CONFIG, ProjectPaths

from . import _compute_children
from .child_env import child_environment
from .base import (
    CallTimeout,
    CapabilityDefinition,
    CapabilityInstructionBlock,
    CapabilityOverrideDescriptor,
    CapabilityPlugin,
    CapabilityTool,
    ComputeBackend,
    ComputeResult,
    LICENSE_VERDICT_TTL_S,
    NamedExecutable,
    PersistedLicenseVerdict,
    StreamCollector,
    TrustedLibrary,
    coerce_command,
    directory_entries,
    effective_operating_mode,
    host_executable_check,
    inspection_reason,
    invalid_timeout_message,
    license_verdict_state_key,
    normalize_operating_mode,
    reap_after_kill,
    recorded_settings_revision,
    resolve_call_timeout,
    resolve_with_override,
    timeout_warning,
    trusted_library_dirs_message,
)
from .maple_paths import MAPLE_ENV_VAR, KernelNotExecutable, MapleKernel, resolve_maple_kernel
from .provenance import write_run_sidecar

# Capture markers — distinct from the Mathematica markers but the same shape.
_CAPTURE_START_MARKER = "__OPENPHYSICS_MAPLE_START__"
_CAPTURE_END_MARKER = "__OPENPHYSICS_MAPLE_END__"

# asyncio wall-timeout headroom over the kernel's -T CPU limit, so the kernel's
# own (clean, in-band) CPU stop fires first and the wall-timeout stays a true
# backstop for a wedged kernel.
_WALL_TIMEOUT_BUFFER_S = 15

_VERSION_NUMBER_RE = re.compile(r"\d+(?:\.\d+)+")

# The product name a result's kernel line carries, beside the installed version.
_KERNEL_PRODUCT = "Maple"

# The config knob a timeout message names as the user's lever.
_TIMEOUT_CONFIG_PATH = "capabilities.maple.timeout_seconds"

# Fallback for ``capabilities.maple.max_concurrent`` — the ceiling on evaluations
# running a kernel at the same time.
_DEFAULT_MAX_CONCURRENT = 4

# Fallback for ``capabilities.maple.kernel_pool.count``.
_DEFAULT_POOL_COUNT = 4

# Fallback for ``capabilities.maple.kernel_pool.idle_timeout_seconds`` — how long
# the pool stays warm after the last evaluation.
_DEFAULT_POOL_IDLE_TIMEOUT_S = 900

# Fallback and ceiling for ``capabilities.maple.kernel_pool.poll_hz``.
_DEFAULT_POOL_POLL_HZ = 20.0
_MAX_POOL_POLL_HZ = 200.0

# Time bound on reaping a stopped pooled kernel.
_POOL_REAP_TIMEOUT_S = 5.0

# The grace a discarded pooled kernel's process tree has between the
# termination and the kill, while an event loop runs.
_POOL_STOP_GRACE_S = 0.5

# How many kernels of a standing pool are replaced after exiting within their
# warm window, between one call and the next. A kernel that exits that early did
# not start, and its replacement is launched the same way.
_POOL_EARLY_EXIT_LIMIT = 3

# How long a license/activation verdict stays authoritative before the next call
# re-checks the install. The shared constant: the daemon reads the persisted copy
# of this verdict under the same bound, so writer and readers cannot drift apart.
_LICENSE_VERDICT_TTL_S = LICENSE_VERDICT_TTL_S

# The licensing subsystem naming itself. Observed verbatim from an expired Maple
# 2026 install, which prints (on **stdout**, exit code 1, in ~0.02s):
#
#     Maple initialization error, Feature has expired.
#     Feature:       Maple2026
#     Expire date:   11-jul-2026
#     License path:  <root>/license/license.dat:
#     FlexNet Licensing error:-10,32
#
# and from the older phrasing of the same block, which opens on `Invalid or
# missing license file` and closes on `FLEXlm error: -88,309`. Both patterns are
# fixed strings the licensing subsystem prints rather than licensing vocabulary:
# a Maple `Error, …` line is the evaluated program speaking, and its message is
# whatever that program passed to `error` — "no license path: given" included.
_LICENSE_DEFINITIVE_RES = (
    re.compile(r"flex(?:net|lm)\b[^\n]*\berror\b", re.IGNORECASE),
    re.compile(r"invalid\s+or\s+missing\s+licen[sc]e\s+file", re.IGNORECASE),
)

# Maple's startup-stage banner. It also fires for non-license initialization
# failures, so on its own it says only "the kernel never started"; it classifies
# as a license fault only alongside a licensing word.
_MAPLE_INIT_ERROR_RE = re.compile(r"maple\s+initialization\s+error", re.IGNORECASE)
_LICENSE_WORD_RE = re.compile(r"licen[sc]|activat|\bexpired\b", re.IGNORECASE)

# Agent-facing text for a freshly classified license failure.
_LICENSE_ERROR_MESSAGE = (
    "Maple is installed but not licensed on this machine: the kernel stopped "
    "during start-up without evaluating anything, reporting: {detail} "
    "Every Maple call fails this way until the installation's license is "
    "renewed, so retrying does not help."
)

# Agent-facing text when a cached license verdict is reused.
_LICENSE_FAST_FAIL_MESSAGE = (
    "Maple is installed but not licensed on this machine: a call at {checked_at} "
    "reported: {detail} "
    "Every Maple call fails this way until the installation's license is "
    "renewed, so retrying does not help. The license state is re-checked "
    "automatically within a minute, and immediately after any Maple settings "
    "change."
)


@dataclass(frozen=True, slots=True)
class LicenseVerdict:
    """A classified license/activation observation, when it was taken, and the
    configuration it was taken under.

    ``recorded_monotonic`` drives the TTL (a clock the host cannot move);
    ``checked_at`` is the wall-clock stamp reported to callers. ``route_key``
    and ``config_key`` are the two facts that can change the licensing answer
    without any call running: the resolved kernel (which install would be
    launched) and the settings revision at record time. A verdict is
    authoritative only while both still match, so renewing a license and
    pointing the config at the renewed install retires the verdict at once
    rather than at the end of its TTL."""

    status: str
    detail: str | None
    checked_at: str
    recorded_monotonic: float
    route_key: tuple[str, ...] | None = None
    config_key: Any = None

    def expired(self, *, now: float, ttl: float = _LICENSE_VERDICT_TTL_S) -> bool:
        return (now - self.recorded_monotonic) >= ttl

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "detail": self.detail, "checked_at": self.checked_at}


#: The verdict shape reported when nothing has been observed (or the last
#: observation aged out of the TTL window).
UNKNOWN_LICENSE_HEALTH: dict[str, Any] = {"status": "unknown", "detail": None, "checked_at": None}


def _optional_positive_int(value: Any, *, default: int) -> int | None:
    """Coerce a config value to an ``int >= 1``, or ``None`` for "no bound".

    ``None`` is a meaningful setting here, not a missing one: a null
    ``timeout_seconds`` removes the bound entirely. Anything uncoercible falls
    back to ``default`` rather than silently removing a limit the user meant to
    keep.
    """
    if value is None:
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, parsed)


def _positive_int(value: Any, *, default: int) -> int:
    """Coerce a config value to an ``int >= 1``; fall back to ``default``."""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, parsed)


def _bounded_rate(value: Any, *, default: float, maximum: float) -> float:
    """Coerce a config value to a rate in ``[1, maximum]``, taking an int or a
    float; fall back to ``default`` for anything that is not a finite number."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed):
        return default
    return min(maximum, max(1.0, parsed))


#: The lines of a licensing block that identify the *installation* rather than
#: the fault: FlexNet's serial-number line (``SN=…``, always a line of its own)
#: and the license file's location (``License path:  /…/license.dat``). Anchored
#: at the start of a line and shaped to what the licensing subsystem prints, so
#: kernel output that merely mentions a serial or a path is left intact.
_LICENSE_IDENTIFIER_LINE_RES = (
    re.compile(r"^\s*SN=\S*\s*$", re.IGNORECASE),
    re.compile(r"^\s*License path\s*:", re.IGNORECASE),
)


def _redact_license_identifiers(text: str) -> str:
    """``text`` with the licensing block's serial-number and license-path lines
    dropped, and nothing else changed.

    Applied wherever kernel output becomes an error or a detail an agent reads,
    so a start-up failure still reports what failed while the install's serial
    number and license-file location stay inside this process."""
    if not text:
        return text
    kept = [
        line
        for line in text.splitlines()
        if not any(pattern.match(line) for pattern in _LICENSE_IDENTIFIER_LINE_RES)
    ]
    return "\n".join(kept).strip()


def _first_line(text: str) -> str:
    """The first non-blank line of ``text`` that carries no license identifier —
    the summary line of a multi-line kernel diagnostic, used as the short
    ``detail`` on a license verdict. Skipping the identifier lines keeps the
    license serial number and license-file path out of the verdict."""
    for line in _redact_license_identifiers(text).splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def _classify_license_text(text: str) -> str | None:
    """The summary line when ``text`` is the licensing subsystem reporting a
    failure, else ``None``. Callers must only pass the output of a run that
    produced no capture payload — a payload means the kernel ran the wrapper, so
    whatever failed afterwards is the evaluated code, not the license."""
    if not text:
        return None
    if any(pattern.search(text) for pattern in _LICENSE_DEFINITIVE_RES):
        return _first_line(text) or None
    if _MAPLE_INIT_ERROR_RE.search(text) and _LICENSE_WORD_RE.search(text):
        return _first_line(text) or None
    return None


def _maple_defaults() -> dict[str, Any]:
    return dict(DEFAULT_CONFIG["capabilities"]["maple"])


def _maple_string(value: str) -> str:
    """Render a Python string as a Maple double-quoted string literal."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _join_output_sections(*sections: str | None) -> str:
    return "\n".join(section for section in sections if section).strip()


# Restricted tokens that name a file write the kernel's secure mode decides by
# path: under ``-z`` a write passes only to a ``--secure-write`` entry (the
# working trees, `_working_tree_globs`) and a read only to a ``--secure-read``
# entry, so the pre-scan defers these to the kernel where secure mode runs and
# is verifiable (auto/binary mode) and hard-blocks them in script mode, where
# enforcement is delegated to the routing command — the same split as the
# Wolfram guarded families. ``FileTools`` stays a hard block in every mode: it
# is the enumeration and probe surface as much as a write API.
_GUARDED_WRITE_TOKENS = frozenset({"fopen", "writeto", "appendto"})


def _dedupe_preserve_order(values: list[str]) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for value in values:
        normalized = value.strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        deduped.append(normalized)
    return deduped


def _split_lines(text: str | None) -> list[str]:
    if not text:
        return []
    return [line.strip() for line in text.splitlines() if line.strip()]


def _classify_output_lines(text: str) -> tuple[str, list[str], list[str]]:
    """Split a Maple printed-output block into ``(output, warnings, errors)``.

    Maple prints warnings (``Warning, …``) and *uncaught* errors (``Error, …``)
    to stdout — including auto-simplification errors such as ``1/0`` and the
    ``-T`` data-limit allocation error, which ``try/catch`` does not trap and
    after which execution simply continues. Detecting the ``Error, …`` line here
    is what turns those into a failure result; the *caught*-error path uses the
    wrapper's ``error`` field instead. Mirrors — functionally — Mathematica's
    message/warning separation, cheaply and after the fact."""
    out_lines: list[str] = []
    warnings: list[str] = []
    errors: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("Warning,"):
            warnings.append(stripped)
        elif stripped.startswith("Error,"):
            errors.append(stripped)
        else:
            out_lines.append(line)
    return "\n".join(out_lines).strip(), warnings, errors


_CAPTURE_START_LINE = re.compile(rf"^{re.escape(_CAPTURE_START_MARKER)}\r?$", re.MULTILINE)
_CAPTURE_END_LINE = re.compile(rf"^{re.escape(_CAPTURE_END_MARKER)}\r?$", re.MULTILINE)


def _read_capture(stdout: str, *, stopped: bool) -> tuple[dict[str, str] | None, str]:
    """Read the framed payload and the printed text around it."""
    start = _CAPTURE_START_LINE.search(stdout)
    if start is None:
        before, _, tail = stdout.rpartition("\n")
        if stopped and tail and _CAPTURE_START_MARKER.startswith(tail):
            return None, before.strip()
        return None, stdout.strip()

    before = stdout[: start.start()].strip()
    end = _CAPTURE_END_LINE.search(stdout, start.end())
    if end is None:
        return None, before

    payload_text = stdout[start.end() : end.start()].strip()
    after = stdout[end.end() :].strip()
    extra_output = _join_output_sections(before, after)

    payload = {
        "result": "",
        "warnings": "",
        "error": "",
        "seed_before": "",
        "seed_after": "",
    }
    for line in payload_text.splitlines():
        if ":" not in line:
            continue
        key, encoded_value = line.split(":", 1)
        if key not in payload:
            continue
        encoded_value = encoded_value.strip()
        if not encoded_value:
            payload[key] = ""
            continue
        try:
            payload[key] = base64.b64decode(encoded_value.encode("ascii"), validate=True).decode(
                "utf-8",
                errors="replace",
            )
        except (ValueError, UnicodeDecodeError):
            continue
    return payload, extra_output


def _stopped_call_output(payload: dict[str, str] | None, printed: str) -> str:
    result = payload["result"] if payload is not None else None
    return _redact_license_identifiers(_join_output_sections(printed, result))


def _parse_maple_version(raw: str) -> str | None:
    """Pull a dotted version (e.g. ``2026.1``) out of a Maple version banner
    such as the first line of ``license/version.txt`` (``Maple 2026.1``).
    Backticks, if present, are stripped first."""
    match = _VERSION_NUMBER_RE.search(raw.replace("`", ""))
    return match.group(0) if match else None


@dataclass(slots=True)
class KernelPoolConfig:
    """``capabilities.maple.kernel_pool`` — kernels started ahead of demand.

    ``count`` is how many kernels are held waiting; it is not a concurrency
    ceiling (``max_concurrent`` remains that).

    With ``enabled`` alone the pool is demand-started: nothing runs until the
    first evaluation, which starts its own kernel and leaves the pool filling
    behind it, and ``idle_timeout_seconds`` after the last evaluation the pool
    is gone again. ``always_on`` instead keeps ``count`` kernels standing from
    the moment an evaluation-serving process starts, so the first call is warm
    too. ``poll_hz`` is how often a waiting kernel checks for work — a pooled
    cmaple blocks on its stdin rather than polling, so on this capability the
    value is config-shape parity with the Mathematica pool and nothing reads
    it."""

    enabled: bool = False
    always_on: bool = False
    count: int = _DEFAULT_POOL_COUNT
    idle_timeout_seconds: int = _DEFAULT_POOL_IDLE_TIMEOUT_S
    poll_hz: float = _DEFAULT_POOL_POLL_HZ


def _kernel_pool_config(value: Any) -> KernelPoolConfig:
    """Coerce the ``kernel_pool`` config block, falling back to the defaults for
    a key the block does not carry and for a block that is absent or not a
    mapping."""
    raw = value if isinstance(value, dict) else {}
    return KernelPoolConfig(
        enabled=bool(raw.get("enabled", False)),
        always_on=bool(raw.get("always_on", False)),
        count=_positive_int(raw.get("count"), default=_DEFAULT_POOL_COUNT),
        idle_timeout_seconds=_positive_int(
            raw.get("idle_timeout_seconds"), default=_DEFAULT_POOL_IDLE_TIMEOUT_S
        ),
        poll_hz=_bounded_rate(
            raw.get("poll_hz"), default=_DEFAULT_POOL_POLL_HZ, maximum=_MAX_POOL_POLL_HZ
        ),
    )


@dataclass(slots=True)
class _WarmKernel:
    """A kernel started ahead of demand, still waiting for its program on stdin.

    ``signature`` is the argv it was started with. A claim is served only by a
    kernel whose signature matches the argv the call needs, so a pooled kernel is
    never handed a call it was not started for — the resource limits (``-T``) and
    the secure-mode read allowlist both live in that argv.

    ``spawned_at`` is the monotonic reading the kernel started at, which the pool
    measures the warm window against. ``watcher`` is the standing-pool task
    waiting for this kernel to exit (``always_on`` only).

    ``handle`` is the handle on the process taken when the kernel was spawned
    (:func:`_compute_children.child_handle`), so that a stop finds the process
    tree of that process and of no other; ``None`` where none could be had
    (a stand-in process), and the stop then kills the process itself."""

    process: Any
    command: list[str]
    signature: tuple[str, ...]
    spawned_at: float = 0.0
    watcher: Any = None
    handle: Any = None

    def alive(self) -> bool:
        return getattr(self.process, "returncode", None) is None

    def cleanup(self) -> None:
        """Nothing on disk belongs to a pooled cmaple: its program arrives on
        stdin. Kept so the pool can retire a kernel the same way in both CAS
        capabilities."""

    def kill(self) -> None:
        """Stop this kernel's process tree with no grace. The stop of the exit
        hook and of a kernel parked on an event loop that is gone, where
        nothing can be awaited."""
        if not self.alive():
            return
        if self.handle is None:
            self.kill_process()
            return
        try:
            _compute_children.stop_trees([self.handle], 0.0)
        except Exception:  # noqa: BLE001 — the process itself is still stopped
            self.kill_process()

    def kill_process(self) -> None:
        """Kill the process the pool started, and nothing beneath it."""
        with suppress(ProcessLookupError, OSError):
            self.process.kill()

    async def kill_and_reap(self) -> None:
        """Stop this kernel's process tree and collect it while the loop is
        still running (:func:`_stop_warm_kernels`).

        A discarded kernel that is simply dropped is reaped by its own process
        finalizer instead, behind the event loop's child watcher — which then
        finds the child gone and reports a made-up exit status."""
        await _stop_warm_kernels([self])


async def _stop_warm_kernels(kernels: list[_WarmKernel]) -> None:
    """Stop the process trees of ``kernels`` together and reap each kernel.

    The trees are sent the termination, and what is still alive after
    ``_POOL_STOP_GRACE_S`` is killed: one grace for the whole batch, waited out
    in a worker thread. A kernel with no handle is killed by its process's own
    ``kill()`` at once, before anything is awaited; every kernel of the batch
    is, where the tree stop raises."""
    stopping: list[_WarmKernel] = []
    for warm in kernels:
        if not warm.alive():
            continue
        if warm.handle is None:
            warm.kill_process()
        else:
            stopping.append(warm)
    if stopping:
        try:
            await asyncio.to_thread(
                _compute_children.stop_trees,
                [warm.handle for warm in stopping],
                _POOL_STOP_GRACE_S,
            )
        except Exception:  # noqa: BLE001 — the processes themselves are still stopped
            for warm in stopping:
                warm.kill_process()
    for warm in kernels:
        warm.cleanup()
    await asyncio.gather(
        *(
            reap_after_kill(warm.process, timeout=_POOL_REAP_TIMEOUT_S)
            for warm in kernels
        ),
        return_exceptions=True,
    )


#: Every pool with kernels alive, so an interpreter exit kills them rather than
#: orphaning processes that are waiting on input nothing will send.
_LIVE_POOLS: "weakref.WeakSet[_KernelPool]" = weakref.WeakSet()


@atexit.register
def _kill_pooled_kernels_at_exit() -> None:
    for pool in list(_LIVE_POOLS):
        pool.discard_all()


class _KernelPool:
    """Kernels started ahead of demand and held waiting for a program.

    One kernel serves one evaluation: :meth:`claim` removes it for good and the
    pool spawns a replacement in the background, so an agent pays a start-up cost
    only once it burns kernels faster than the refills complete.

    Nothing is started until a call asks for it. The first :meth:`claim` finds
    the pool empty and returns ``None`` — that call starts its own kernel — and
    leaves the fill running behind it. A warm window (``idle_timeout``) after the
    last call the kernels are stopped and the next call is a first call again;
    :meth:`_arm_idle_expiry` is what closes the window when no call ever comes.
    :meth:`prewarm` is the ``always_on`` exception, filling the pool with no call
    at all and holding it.

    A spawn that fails leaves the pool short and the claim unserved; the caller
    starts a kernel itself, which is the unpooled path and reports its own
    failure. The pool therefore stays silent about its own spawns."""

    def __init__(self) -> None:
        self._idle: list[_WarmKernel] = []
        self._pending = 0
        self._refills: set[asyncio.Task[None]] = set()
        self._reaps: set[asyncio.Task[None]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._target: tuple[str, ...] | None = None
        self._count = 0
        self._closed = False
        #: Monotonic reading of the last claim, or ``None`` while no call has
        #: reached this pool. The warm window is measured from it.
        self._last_call: float | None = None
        self._idle_timeout: float = float(_DEFAULT_POOL_IDLE_TIMEOUT_S)
        self._standing = False
        self._spawn: Callable[[], Awaitable[_WarmKernel | None]] | None = None
        self._idle_expiry: asyncio.TimerHandle | None = None
        #: Parked kernels that exited within their warm window, since the last
        #: call or prewarm (:meth:`_may_replace`).
        self._early_exits = 0
        _LIVE_POOLS.add(self)

    def claim(
        self,
        signature: tuple[str, ...],
        *,
        count: int,
        idle_timeout: float,
        standing: bool,
        spawn: Callable[[], Awaitable[_WarmKernel | None]],
    ) -> _WarmKernel | None:
        """A live kernel started with ``signature``, or ``None``.

        Synchronous by construction: it runs to completion between awaits, so a
        concurrent :meth:`drain` cannot interleave with it and hand out a kernel
        that is about to be killed."""
        self._sync_loop()
        self._closed = False
        self._standing = standing
        self._idle_timeout = float(idle_timeout)
        self._spawn = spawn
        self._early_exits = 0
        now = time.monotonic()
        if not standing and self._window_closed(now):
            # A whole window with no call: the pool is cold, and this call is a
            # first call again — it starts its own kernel and refills behind it.
            self._reap_idle()
        self._last_call = now
        if self._target != signature:
            # Kernels started for a different argv can never serve this call.
            self._reap_idle()
            self._target = signature
        claimed: _WarmKernel | None = None
        while self._idle:
            candidate = self._idle.pop(0)
            self._cancel_watch(candidate)
            if candidate.alive() and (now - candidate.spawned_at) < self._idle_timeout:
                claimed = candidate
                break
            # Exited while idle, or held past its own warm window: nothing to
            # hand a call to.
            self._schedule_reap(candidate)
        self._top_up(count=count, spawn=spawn)
        self._watch_idle()
        self._arm_idle_expiry()
        return claimed

    def prewarm(
        self,
        signature: tuple[str, ...],
        *,
        count: int,
        idle_timeout: float,
        spawn: Callable[[], Awaitable[_WarmKernel | None]],
    ) -> None:
        """Fill the pool with no call to serve — the ``always_on`` path.

        Schedules the spawns and returns; the kernels appear on the caller's
        event loop, which is the loop that will serve the calls."""
        self._sync_loop()
        self._closed = False
        self._standing = True
        self._idle_timeout = float(idle_timeout)
        self._spawn = spawn
        self._early_exits = 0
        self._cancel_idle_expiry()
        if self._target != signature:
            self._reap_idle()
            self._target = signature
        self._top_up(count=count, spawn=spawn)
        self._watch_idle()

    async def drain(self) -> None:
        """Stop every pooled kernel and let no in-flight refill outlive the call.

        The idle kernels' process trees are stopped together, under one grace.
        Awaits the refills already running rather than cancelling them: a
        cancelled spawn can still leave a started process behind with no handle
        to kill it. A standing pool stays drained until the next call, so a
        license failure is not answered with a fresh set of kernels that fail
        the same way."""
        self._closed = True
        self._target = None
        self._cancel_idle_expiry()
        in_flight = list(self._refills)
        if in_flight:
            await asyncio.gather(*in_flight, return_exceptions=True)
        await _stop_warm_kernels(self._discard_idle())
        outstanding = list(self._reaps)
        if outstanding:
            await asyncio.gather(*outstanding, return_exceptions=True)

    def discard_all(self) -> None:
        """Stop every idle kernel's tree with no grace, without awaiting — the
        exit-hook path."""
        self._closed = True
        self._target = None
        self._cancel_idle_expiry()
        for warm in self._discard_idle():
            warm.kill()

    @property
    def idle_count(self) -> int:
        return len(self._idle)

    # ------------------------------------------------------------- internals

    def _window_closed(self, now: float) -> bool:
        """Has a whole warm window passed since the last call reached the pool?"""
        return self._last_call is not None and (now - self._last_call) >= self._idle_timeout

    def _arm_idle_expiry(self) -> None:
        """Stop the parked kernels one warm window after this call.

        A pooled cmaple is blocked reading a stdin nothing will write, and
        nothing inside it ends that wait: ``-T`` bounds CPU time, which a
        blocked kernel never spends. So the window is held here, on the loop
        that owns the kernels. (A kernel whose host dies still exits: its stdin
        pipe closes with the host, and cmaple stops at end of input.)"""
        self._cancel_idle_expiry()
        if self._standing or self._closed or self._loop is None:
            return
        self._idle_expiry = self._loop.call_later(self._idle_timeout, self._expire_idle)

    def _expire_idle(self) -> None:
        self._idle_expiry = None
        if self._standing or self._closed:
            return
        self._reap_idle()

    def _cancel_idle_expiry(self) -> None:
        if self._idle_expiry is not None:
            self._idle_expiry.cancel()
            self._idle_expiry = None

    def _sync_loop(self) -> None:
        """Drop state belonging to a previous event loop. Kernels parked on a
        loop that is gone can never be awaited on this one, nor can that
        loop's refills and reaps."""
        loop = asyncio.get_running_loop()
        if self._loop is loop:
            return
        self._cancel_idle_expiry()
        for warm in self._discard_idle():
            warm.kill()
        self._refills.clear()
        self._reaps.clear()
        self._pending = 0
        self._loop = loop

    def _discard_idle(self) -> list[_WarmKernel]:
        """Take every idle kernel out of the pool and hand it to the caller,
        which stops it, so that each kernel is stopped once."""
        discarded = list(self._idle)
        for warm in discarded:
            self._cancel_watch(warm)
        self._idle.clear()
        return discarded

    def _reap_idle(self) -> None:
        """Discard every idle kernel and stop each in a task of its own."""
        for warm in self._discard_idle():
            self._schedule_reap(warm)

    def _schedule_reap(self, warm: _WarmKernel) -> None:
        task = asyncio.create_task(warm.kill_and_reap())
        self._reaps.add(task)
        task.add_done_callback(self._reaps.discard)

    def _top_up(
        self, *, count: int, spawn: Callable[[], Awaitable[_WarmKernel | None]]
    ) -> None:
        self._count = count
        vacancies = count - len(self._idle) - self._pending
        for _ in range(max(0, vacancies)):
            self._pending += 1
            task = asyncio.create_task(self._refill(spawn))
            self._refills.add(task)
            task.add_done_callback(self._refills.discard)

    async def _refill(self, spawn: Callable[[], Awaitable[_WarmKernel | None]]) -> None:
        warm: _WarmKernel | None = None
        try:
            warm = await spawn()
        except Exception:  # noqa: BLE001 — a failed refill degrades to a cold start
            warm = None
        finally:
            self._pending -= 1
        if warm is None:
            return
        # A drain, a re-target, or a window that closed while this spawn was in
        # flight must not leave the fresh kernel behind, and the pool must not
        # overshoot `count`.
        if (
            self._closed
            or warm.signature != self._target
            or len(self._idle) >= self._count
            or (not self._standing and self._window_closed(time.monotonic()))
        ):
            await warm.kill_and_reap()
            return
        self._idle.append(warm)
        self._watch(warm)

    def _watch(self, warm: _WarmKernel) -> None:
        """Standing pool only: replace this kernel once it exits.

        A standing pool is a promise that ``count`` kernels are ready, so a
        kernel that dies on its own — a crash, or a host it outlived — is
        replaced when it exits rather than at the next call
        (:meth:`_may_replace` bounds the replacements of kernels that never
        started)."""
        if not self._standing or self._spawn is None:
            return
        warm.watcher = asyncio.create_task(self._replace_on_exit(warm))

    def _watch_idle(self) -> None:
        """Watch every parked kernel, including one parked before the pool
        became standing."""
        if not self._standing:
            return
        for warm in self._idle:
            if warm.watcher is None:
                self._watch(warm)

    async def _replace_on_exit(self, warm: _WarmKernel) -> None:
        with suppress(Exception):
            await warm.process.wait()
        warm.watcher = None
        if self._closed or not self._standing:
            return
        if not any(parked is warm for parked in self._idle):
            return  # claimed or drained while we waited; not ours to replace
        self._idle = [parked for parked in self._idle if parked is not warm]
        warm.cleanup()
        if self._spawn is not None and self._may_replace(warm):
            self._top_up(count=self._count, spawn=self._spawn)

    def _may_replace(self, warm: _WarmKernel) -> bool:
        """Whether a standing pool starts a kernel in place of ``warm``, which
        exited while parked.

        A parked cmaple waits on its stdin for as long as its host lives. One
        that exits within its warm window did not start — the license server
        had no seat for it, the launcher failed — and a kernel started in its
        place meets the same refusal. The pool replaces the first
        ``_POOL_EARLY_EXIT_LIMIT`` of those and then leaves the vacancy open:
        the next call fills the pool again and the count starts over. A kernel
        that exits after a whole window is always replaced."""
        if (time.monotonic() - warm.spawned_at) >= self._idle_timeout:
            self._early_exits = 0
            return True
        self._early_exits += 1
        return self._early_exits <= _POOL_EARLY_EXIT_LIMIT

    def _cancel_watch(self, warm: _WarmKernel) -> None:
        watcher = warm.watcher
        warm.watcher = None
        if watcher is None:
            return
        # The exit hook reaches here as well, where the loop this watcher is
        # parked on may already be closed — and a kernel still has to be killed
        # after it.
        with suppress(RuntimeError):
            watcher.cancel()


@dataclass(slots=True)
class MapleConfig:
    enabled: bool = True
    operating_mode: str = "auto"
    maple_path: str | None = None
    maple_command: list[str] | None = None
    trusted_library_dirs: list[str] | None = None
    sandbox_enabled: bool = True
    restricted_symbols: list[str] | None = None
    #: Wall/CPU bound on one call, in seconds. ``None`` removes the bound.
    timeout_seconds: int | None = 60
    ram_limit_mb: int = 4096
    #: Ceiling on evaluations running a kernel at the same time.
    max_concurrent: int = _DEFAULT_MAX_CONCURRENT
    #: Kernels started ahead of demand. Off by default.
    kernel_pool: KernelPoolConfig = field(default_factory=KernelPoolConfig)

    @classmethod
    def from_project(cls, paths: ProjectPaths) -> "MapleConfig":
        return cls.from_capabilities(paths.load_config().get("capabilities", {}))

    @classmethod
    def from_capabilities(cls, capabilities: Any) -> "MapleConfig":
        """Build from a project ``capabilities`` settings block."""
        raw = _maple_defaults()
        section = (capabilities or {}).get("maple", {}) if capabilities else {}
        raw.update(section or {})
        return cls(
            enabled=bool(raw.get("enabled", True)),
            operating_mode=normalize_operating_mode(raw.get("operating_mode")),
            maple_path=raw.get("maple_path"),
            maple_command=coerce_command(raw.get("maple_command")),
            trusted_library_dirs=list(raw.get("trusted_library_dirs", [])),
            sandbox_enabled=bool(raw.get("sandbox_enabled", True)),
            restricted_symbols=list(raw.get("restricted_symbols", [])),
            timeout_seconds=_optional_positive_int(
                raw.get("timeout_seconds", 60), default=60
            ),
            ram_limit_mb=int(raw.get("ram_limit_mb", 4096)),
            max_concurrent=_positive_int(
                raw.get("max_concurrent"), default=_DEFAULT_MAX_CONCURRENT
            ),
            kernel_pool=_kernel_pool_config(raw.get("kernel_pool")),
        )

    def effective_mode(self) -> tuple[str, str | None]:
        """Return the operating mode in force, plus any degradation warning."""
        return effective_operating_mode(
            self.operating_mode, path=self.maple_path, command=self.maple_command
        )

    def effective_library_dirs(self) -> list[Path]:
        """Library roots to scan, in priority order.

        Roots come from project config only
        (``capabilities.maple.trusted_library_dirs``). No path is auto-trusted;
        duplicates and non-existent directories are dropped."""
        deduped: list[Path] = []
        seen: set[str] = set()
        for entry in self.trusted_library_dirs or []:
            try:
                resolved = Path(os.path.realpath(expand_user(entry)))
            except (OSError, ValueError):
                # ValueError: a path that holds a null character.
                continue
            key = str(resolved)
            if key in seen:
                continue
            seen.add(key)
            if os.path.exists(resolved) and os.path.isdir(resolved):
                deduped.append(resolved)
        return deduped


# Per-call memo for the live ``config`` property. A single evaluate reads it
# about a dozen times and every read re-parses the project config file. The memo
# is scoped to one call (a ContextVar, so concurrent calls each hold their own)
# and carries the ``ProjectPaths`` it was built from, so it is only reused by the
# backend that installed it. It never outlives the call, so a config edit still
# takes effect on the next one.
_CONFIG_MEMO: ContextVar[tuple[ProjectPaths, "MapleConfig"] | None] = ContextVar(
    "openphysics_maple_config_memo", default=None
)


class MapleKernelBackend(ComputeBackend):
    """Async compute backend that drives the ``cmaple`` kernel directly."""

    name = "maple"

    def __init__(
        self,
        paths: ProjectPaths,
        config: MapleConfig | None = None,
        *,
        store: Any | None = None,
        logger: ProjectLogger | None = None,
        process_controller: ProcessTreeController | None = None,
    ) -> None:
        self.paths = paths
        # Config is read live per access (not frozen at construction) so a
        # config-value change takes effect without an MCP restart; an explicitly
        # injected config pins the value. Mirrors WolframScriptBackend.
        self._config_override = config
        # The store is how a verdict recorded in this process reaches the daemon,
        # which serves the inbox and the dashboard's readiness rows but never runs
        # a kernel. Absent for a bare backend built outside the service.
        self._store = store
        self._library_cache: list[TrustedLibrary] | None = None
        self._library_cache_dirs: list[Path] | None = None
        self._version_cache: str | None = None
        self._version_cache_key: str | None = None
        # The last resolved kernel argv, recorded where a call resolves it
        # anyway. Read (never resolved) when keying a license verdict: resolving
        # there would put a filesystem probe on the path whose whole purpose is
        # to answer without touching the host.
        self._route_cache: tuple[str, ...] | None = None
        self._license_verdict: LicenseVerdict | None = None
        self._kernel_semaphore: asyncio.Semaphore | None = None
        self._kernel_semaphore_loop: asyncio.AbstractEventLoop | None = None
        self._kernel_semaphore_limit: int | None = None
        self._kernel_pool = _KernelPool()
        self._pool_prewarmed = False
        self.logger = logger
        self.process_controller = process_controller or ProcessTreeController()

    @property
    def config(self) -> MapleConfig:
        if self._config_override is not None:
            return self._config_override
        memo = _CONFIG_MEMO.get()
        if memo is not None and memo[0] is self.paths:
            return memo[1]
        return MapleConfig.from_project(self.paths)

    @contextmanager
    def _config_memo(self) -> Iterator[None]:
        """Pin one config read for the body of a single call."""
        token = _CONFIG_MEMO.set((self.paths, self.config))
        try:
            yield
        finally:
            _CONFIG_MEMO.reset(token)

    # ------------------------------------------------------------------ license

    def license_health(self) -> dict[str, Any]:
        """The current license/activation verdict for this install.

        ``status`` is ``"ok"`` after a call the kernel actually ran,
        ``"license_error"`` while a classified license failure is still inside
        the TTL window, and ``"unknown"`` before the first call or once the last
        verdict aged out. ``detail`` carries the kernel's own summary line."""
        verdict = self._live_license_verdict()
        if verdict is None:
            return dict(UNKNOWN_LICENSE_HEALTH)
        return verdict.to_dict()

    def _license_config_key(self) -> tuple[Any, ...]:
        """What the verdict is keyed on besides the route.

        The settings revision is the coarse half (the rule: any settings
        write retires the verdict, at the cost of at most one re-probe). The
        capability's own config block is the half that still works when no store
        is wired, and it is the only half a hand-edit of ``config.json`` outside
        the daemon moves — such an edit bumps no revision.
        """
        return (self._settings_revision(), repr(asdict(self.config)))

    def _license_route_key(self) -> tuple[str, ...] | None:
        """The resolved launcher the verdict was taken through, without probing.

        Read from the backend's own route cache only, for two reasons: resolving
        here would probe the filesystem on a path whose whole purpose is to
        answer without touching the host, and the cache is stable across the
        call boundary — a verdict recorded inside a call and read outside one
        has to compare like with like."""
        return self._route_cache

    def _live_license_verdict(self) -> LicenseVerdict | None:
        """The stored verdict if it is still authoritative, else ``None``.

        Authoritative means three things at once: inside the TTL window, taken
        under the configuration in force now, and taken through the kernel in
        force now. A verdict that fails any of them is dropped, so it is
        observed at most once past the moment it stopped applying."""
        verdict = self._license_verdict
        if verdict is None:
            return None
        if verdict.expired(now=time.monotonic()):
            self._license_verdict = None
            return None
        if verdict.config_key != self._license_config_key():
            self._license_verdict = None
            return None
        route_key = self._license_route_key()
        if route_key is not None and verdict.route_key != route_key:
            self._license_verdict = None
            return None
        return verdict

    def _cached_license_error(self) -> LicenseVerdict | None:
        """A live verdict, but only when it is a license failure."""
        verdict = self._live_license_verdict()
        if verdict is None or verdict.status != "license_error":
            return None
        return verdict

    def _new_verdict(self, *, status: str, detail: str | None) -> LicenseVerdict:
        """A verdict stamped with the configuration and kernel it was taken
        under, so a later read can tell whether it still applies."""
        return LicenseVerdict(
            status=status,
            detail=detail,
            checked_at=utc_now(),
            recorded_monotonic=time.monotonic(),
            route_key=self._license_route_key(),
            config_key=self._license_config_key(),
        )

    def _record_license_error(self, detail: str, *, command: list[str], duration_ms: int) -> None:
        self._license_verdict = self._new_verdict(status="license_error", detail=detail)
        self._persist_license_verdict(self._license_verdict)
        self._logger().degraded(
            "error",
            "capability.maple",
            "capability_execution_failed",
            "cmaple could not be licensed.",
            context={
                "backend": self.name,
                "command": command,
                "duration_ms": duration_ms,
                "failure_kind": "license",
                "detail": detail,
            },
            dedupe_key={"backend": self.name, "event": "license_error"},
        )

    def _record_compute_timeout(self) -> None:
        """Leave the timeout where the daemon's poke producer can see it.

        Best-effort, like the license verdict: the call has already failed, and
        a store write that fails must not turn one failure into two. The failure
        text reaches the dispatched subagent; this row is what reaches the main
        thread, which is the only one that can raise the ceiling.
        """
        store = self._store
        if store is None:
            return
        try:
            store.record_compute_timeout(self.name)
        except Exception:  # noqa: BLE001 — visibility is never worth a failed call
            self._logger().degraded(
                "warning",
                "capability.maple",
                "capability_execution_failed",
                "Could not record the compute timeout for the dashboard.",
                context={"backend": self.name, "failure_kind": "timeout_visibility"},
                dedupe_key={"backend": self.name, "event": "timeout_record_failed"},
            )

    def _persist_license_verdict(self, verdict: LicenseVerdict) -> None:
        """Publish the verdict where the daemon can read it — compute runs in the
        MCP process, the inbox and readiness rows are served by the daemon, and
        the two share only SQLite.

        Best-effort: a store write that fails must never turn into a failed
        compute call, and the in-process verdict already stands on its own."""
        store = self._store
        if store is None:
            return
        try:
            store.set_state_value(
                license_verdict_state_key(self.name),
                {
                    "status": verdict.status,
                    "detail": verdict.detail,
                    "checked_at": verdict.checked_at,
                    "route_signature": (
                        list(verdict.route_key) if verdict.route_key is not None else None
                    ),
                    # The revision the verdict's own key was taken at, not a
                    # fresh reading: the stored record and the in-process
                    # verdict have to describe the same moment, or a settings
                    # write landing between the two reads would leave the
                    # daemon honouring a record this process has already retired.
                    "config_revision": recorded_settings_revision(verdict.config_key),
                    "recorded_at": verdict.checked_at,
                },
                source="system",
            )
        except Exception:  # noqa: BLE001 — visibility is never worth a failed call
            self._logger().degraded(
                "warning",
                "capability.maple",
                "capability_execution_failed",
                "Could not publish the Maple license verdict for the dashboard.",
                context={"backend": self.name, "failure_kind": "license_visibility"},
                dedupe_key={"backend": self.name, "event": "license_persist_failed"},
            )

    def _settings_revision(self) -> int | None:
        """The project's ``settings`` revision counter, or ``None`` with no store
        wired — recorded beside the verdict so a reader can tell which
        configuration produced it."""
        store = self._store
        if store is None:
            return None
        try:
            return int(store.get_revision("settings"))
        except Exception:  # noqa: BLE001 — a verdict must never fail a call
            return None

    def _clear_license_error(self) -> None:
        """Record that the kernel ran the wrapper, which is proof of a license."""
        previous = self._license_verdict
        self._license_verdict = self._new_verdict(status="ok", detail=None)
        self._persist_license_verdict(self._license_verdict)
        if previous is not None and previous.status == "license_error":
            self._logger().recovered(
                "capability.maple",
                "capability_execution_failed",
                "cmaple is licensed again.",
                context={"backend": self.name, "failure_kind": "license"},
                dedupe_key={"backend": self.name, "event": "license_error"},
            )

    # -------------------------------------------------------------- concurrency

    def _kernel_slot(self) -> asyncio.Semaphore:
        """The gate on concurrent kernel launches, sized from
        ``capabilities.maple.max_concurrent``.

        Rebuilt when the running loop or the configured ceiling changes, so the
        semaphore never outlives the loop its waiters were parked on and the
        setting stays live like every other config knob."""
        loop = asyncio.get_running_loop()
        limit = self.config.max_concurrent
        if (
            self._kernel_semaphore is None
            or self._kernel_semaphore_loop is not loop
            or self._kernel_semaphore_limit != limit
        ):
            self._kernel_semaphore = asyncio.Semaphore(limit)
            self._kernel_semaphore_loop = loop
            self._kernel_semaphore_limit = limit
        return self._kernel_semaphore

    # ------------------------------------------------------------- kernel pool

    def _claim_warm_kernel(
        self, command: list[str], env: dict[str, str] | None
    ) -> _WarmKernel | None:
        """A kernel already started with ``command``, or ``None`` when pooling is
        off or the pool has none ready. Claiming also triggers the fill: the
        first call of a warm window finds nothing and leaves the pool filling
        behind it."""
        pool = self.config.kernel_pool
        if not pool.enabled:
            return None
        return self._kernel_pool.claim(
            tuple(command),
            count=pool.count,
            idle_timeout=pool.idle_timeout_seconds,
            standing=pool.always_on,
            spawn=lambda: self._spawn_warm_kernel(command, env),
        )

    def prewarm_kernel_pool(self) -> None:
        """Fill the pool before any call — ``kernel_pool.always_on``.

        Schedules the spawns on the running loop and returns; nothing is
        awaited, so the caller is not held for a kernel start-up. One attempt
        per backend: a pool switched to always-on later fills on its next call
        instead, and keeps standing from then on.

        The kernels are started with the argv an expression run derives from
        config, which is the only argv a pooled kernel can serve.

        Only a process that serves evaluations may call this — the kernels live
        on the calling loop and are claimed from it."""
        if self._pool_prewarmed:
            return
        self._pool_prewarmed = True
        pool = self.config.kernel_pool
        if not (pool.enabled and pool.always_on):
            return
        invocation = self._kernel_invocation(
            sandboxed=self.config.sandbox_enabled,
            secure_read_paths=[*self._trusted_read_globs(), *self._working_tree_globs()],
            secure_write_paths=self._working_tree_globs(),
            # The pool is filled under the configured bound; a call asking for a
            # tighter one derives a different argv and starts its own kernel,
            # which is the correct outcome — the -T limits are baked into argv.
            timeout_s=self.config.timeout_seconds,
        )
        if invocation is None:
            return
        command, env = invocation
        self._kernel_pool.prewarm(
            tuple(command),
            count=pool.count,
            idle_timeout=pool.idle_timeout_seconds,
            spawn=lambda: self._spawn_warm_kernel(command, env),
        )

    async def _spawn_warm_kernel(
        self, command: list[str], env: dict[str, str] | None
    ) -> _WarmKernel | None:
        """Start a kernel and leave it waiting on stdin.

        ``cmaple`` reads its program from stdin, so a kernel spawned with no
        input written is a started kernel that has done its initialisation and is
        blocked on the read — the same process a call would have started for
        itself, minus the wait."""
        started = time.monotonic()
        process = await _compute_children.spawn(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        return _WarmKernel(
            process=process,
            command=list(command),
            signature=tuple(command),
            spawned_at=started,
            handle=_compute_children.child_handle(process),
        )

    async def drain_kernel_pool(self) -> None:
        """Stop every pooled kernel. Called when a license failure makes further
        kernels pointless, and available to a host shutting the backend down."""
        await self._kernel_pool.drain()

    def resolve_kernel(
        self, *, not_inspected: list[tuple[Path, OSError]] | None = None,
    ) -> MapleKernel | None:
        mode, _ = self.config.effective_mode()
        if mode == "script":
            # Command override: no local install, so no kernel/env to derive.
            return None
        config_path = self.config.maple_path if mode == "binary" else None
        if config_path:
            config_path = project_executable_path(config_path, self.paths.root, explicit=True)
        return resolve_maple_kernel(config_path, not_inspected=not_inspected)

    def _kernel_identity(self) -> tuple[str | None, str | None]:
        """``(kernel, route)`` for a result: which kernel ran, reached how.

        Which install served a call is the difference two runs of the same input
        can turn on, and the agent has no other way to see it.
        """
        mode, _ = self.config.effective_mode()
        if mode == "script":
            argv = list(self.config.maple_command or [])
            launcher = Path(argv[0]).name if argv else "cmaple"
            # A routing command fronts a kernel this process never resolves, so
            # the version is not ours to report.
            return _KERNEL_PRODUCT, f"{launcher}, script mode"
        kernel = self.resolve_kernel()
        if kernel is None:
            return None, None
        version = self._installed_version(kernel)
        product = f"{_KERNEL_PRODUCT} {version}" if version else _KERNEL_PRODUCT
        launcher = Path(kernel.cmaple).name or kernel.cmaple
        return product, f"{launcher}, {mode} mode"

    def _installed_version(self, kernel: MapleKernel) -> str | None:
        """The install's recorded version, read once per resolved kernel."""
        if self._version_cache_key != kernel.cmaple:
            self._version_cache = _read_installed_version(kernel)
            self._version_cache_key = kernel.cmaple
        return self._version_cache

    def resolve_executable(
        self, *, not_inspected: list[tuple[Path, OSError]] | None = None,
    ) -> str | None:
        mode, _ = self.config.effective_mode()

        def kernel_executable() -> str | None:
            kernel = self.resolve_kernel(not_inspected=not_inspected)
            return kernel.cmaple if kernel else None

        return resolve_with_override(
            mode=mode,
            command=self.config.maple_command,
            binary_resolver=kernel_executable,
            auto_resolver=kernel_executable,
            project_root=self.paths.root,
        )

    async def evaluate(
        self,
        expression: str,
        *,
        output_form: str = "plain",
        sandbox: bool | None = None,
        libraries: list[str] | None = None,
        timeout: float | None = None,
    ) -> ComputeResult:
        with self._config_memo():
            refusal = invalid_timeout_message(timeout)
            if refusal is not None:
                return self._failure_result(
                    original_input=expression,
                    output_form=output_form,
                    source_kind="expression",
                    error=refusal,
                    sandboxed=self.config.sandbox_enabled if sandbox is None else sandbox,
                )
            return await self._evaluate(
                expression,
                output_form=output_form,
                sandbox=sandbox,
                libraries=libraries,
                bounds=self._call_timeout(timeout),
            )

    def _call_timeout(self, requested: float | None) -> CallTimeout:
        """The bound this call runs under, resolved inside the config memo so
        the ceiling is the one value the whole call sees."""
        return resolve_call_timeout(
            requested,
            ceiling=self.config.timeout_seconds,
            config_path=_TIMEOUT_CONFIG_PATH,
        )

    async def _evaluate(
        self,
        expression: str,
        *,
        output_form: str,
        sandbox: bool | None,
        libraries: list[str] | None,
        bounds: CallTimeout,
    ) -> ComputeResult:
        sandboxed = self.config.sandbox_enabled if sandbox is None else sandbox
        prescan_hit = self._prescan(expression, sandboxed)
        if prescan_hit is not None:
            self._log_prescan_block(prescan_hit, source_kind="expression", source_path=None)
            return self._failure_result(
                original_input=expression,
                output_form=output_form,
                source_kind="expression",
                error=f"Blocked by OpenPhysics sandbox pre-scan ({prescan_hit})",
                sandboxed=sandboxed,
            )
        selected, lib_error = self._resolve_requested_libraries(
            libraries, await self.list_libraries()
        )
        if lib_error is not None:
            return self._failure_result(
                original_input=expression,
                output_form=output_form,
                source_kind="expression",
                error=lib_error,
                sandboxed=sandboxed,
            )
        wrapper, build_error = self._build_inline_wrapper(
            expression, output_form=output_form, libraries=selected
        )
        if build_error is not None:
            return self._failure_result(
                original_input=expression,
                output_form=output_form,
                source_kind="expression",
                error=build_error,
                sandboxed=sandboxed,
            )
        return await self._run_wrapper(
            wrapper,
            source_kind="expression",
            original_input=expression,
            output_form=output_form,
            sandboxed=sandboxed,
            secure_read_paths=[*self._trusted_read_globs(), *self._working_tree_globs()],
            secure_write_paths=self._working_tree_globs(),
            libraries=selected,
            bounds=bounds,
            # An expression run's argv is config-derived, so a pooled kernel can
            # be started for it before the expression exists. A script run
            # allowlists the script's own path (`--secure-read=<script>`), so its
            # argv is only known once the call arrives — it always starts its own.
            poolable=True,
        )

    async def run_script(
        self,
        script_path: str | Path,
        *,
        output_form: str = "plain",
        sandbox: bool | None = None,
        timeout: float | None = None,
    ) -> ComputeResult:
        with self._config_memo():
            refusal = invalid_timeout_message(timeout)
            if refusal is not None:
                return self._failure_result(
                    original_input=str(script_path),
                    output_form=output_form,
                    source_kind="script",
                    error=refusal,
                    sandboxed=self.config.sandbox_enabled if sandbox is None else sandbox,
                    source_path=str(script_path),
                )
            return await self._run_script(
                script_path,
                output_form=output_form,
                sandbox=sandbox,
                bounds=self._call_timeout(timeout),
            )

    async def _run_script(
        self,
        script_path: str | Path,
        *,
        output_form: str,
        sandbox: bool | None,
        bounds: CallTimeout,
    ) -> ComputeResult:
        sandboxed = self.config.sandbox_enabled if sandbox is None else sandbox
        resolved = self._resolve_script_path(script_path)
        if isinstance(resolved, str):
            return self._failure_result(
                original_input=str(script_path),
                output_form=output_form,
                source_kind="script",
                error=resolved,
                sandboxed=sandboxed,
                source_path=str(script_path),
            )
        try:
            script_text = resolved.read_text(encoding="utf-8")
        except OSError as exc:
            return self._failure_result(
                original_input=str(script_path),
                output_form=output_form,
                source_kind="script",
                error=f"Script {script_path} could not be accessed ({inspection_reason(exc)}).",
                sandboxed=sandboxed,
                source_path=str(script_path),
            )
        prescan_hit = self._prescan(script_text, sandboxed)
        if prescan_hit is not None:
            self._log_prescan_block(prescan_hit, source_kind="script", source_path=str(resolved))
            return self._failure_result(
                original_input=script_text,
                output_form=output_form,
                source_kind="script",
                error=f"Blocked by OpenPhysics sandbox pre-scan ({prescan_hit})",
                sandboxed=sandboxed,
                source_path=str(resolved),
            )
        wrapper, build_error = self._build_script_wrapper(resolved, output_form=output_form)
        if build_error is not None:
            return self._failure_result(
                original_input=script_text,
                output_form=output_form,
                source_kind="script",
                error=build_error,
                sandboxed=sandboxed,
                source_path=str(resolved),
            )
        # Secure mode blocks the in-language `read` unless the script path is
        # allowlisted; the trusted-library roots and the working trees are
        # allowlisted alongside it so a script can read trusted archives (it
        # manages its own `libname`) and what an earlier run wrote.
        secure_read_paths = (
            [str(resolved), *self._trusted_read_globs(), *self._working_tree_globs()]
            if sandboxed
            else []
        )
        result = await self._run_wrapper(
            wrapper,
            source_kind="script",
            original_input=script_text,
            output_form=output_form,
            sandboxed=sandboxed,
            source_path=str(resolved),
            secure_read_paths=secure_read_paths,
            secure_write_paths=self._working_tree_globs() if sandboxed else [],
            bounds=bounds,
        )
        # The kernel run captured the seed; add the (file-based) version so the
        # sidecar record carries the same fields as the Wolfram side.
        if result.provenance is not None:
            kernel = self.resolve_kernel()
            version = (_read_installed_version(kernel) or "") if kernel is not None else ""
            result.provenance = {"version": version, **result.provenance}
        if write_run_sidecar(result, script_path=resolved, tool="Maple") is None:
            result.warnings.append(
                f"Could not write the run record under {resolved.parent / 'outputs'} "
                "(directory not writable)."
            )
        return result

    async def list_libraries(self, *, force_refresh: bool = False) -> list[TrustedLibrary]:
        # Live config: invalidate the discovery cache when the trusted dirs change.
        dirs = self.config.effective_library_dirs()
        if (
            self._library_cache is not None
            and not force_refresh
            and self._library_cache_dirs == dirs
        ):
            return list(self._library_cache)
        discovered: list[TrustedLibrary] = []
        seen: set[str] = set()
        # This call's own: a discovery that passed over a directory it could
        # not list is returned and not kept, so the next call lists again.
        passed_over: list[tuple[Path, OSError]] = []
        for root in dirs:
            for record in self._discover_libraries(root, passed_over):
                if record.context in seen:
                    continue
                seen.add(record.context or record.name)
                discovered.append(record)
        if not passed_over:
            self._library_cache = discovered
            self._library_cache_dirs = dirs
        return list(discovered)

    # --------------------------------------------------------------- internals

    def _resolve_script_path(self, script_path: str | Path) -> Path | str:
        path = expand_user(script_path)
        if not path.is_absolute():
            path = self.paths.root / path
        try:
            path = Path(os.path.realpath(path))
        except ValueError:
            # A path that holds a null character names no file.
            return f"Script not found: {script_path}"
        found = path_kind(path)
        if found.error is not None:
            return (
                f"Script {script_path} could not be accessed "
                f"({inspection_reason(found.error)})."
            )
        if not found.is_file:
            return f"Script not found: {script_path}"
        if path.suffix.lower() != ".mpl":
            return f"Script must have a .mpl extension, got: {path.suffix!r}"
        return path

    def _result_assignment(self, output_form: str) -> tuple[str, str | None]:
        # Format each operand of `[__op_val]` then join. The list wrap turns an
        # expression sequence (e.g. `solve`'s multiple roots, `seq`) into one
        # operand per element, so the result is rendered whole rather than
        # truncated to the first operand the way `sprintf("%a", <seq>)` would.
        # An empty result (NULL) yields an empty list, hence an empty string.
        # `eval` per element forces last-name-evaluation objects (arrays,
        # tables, procedures, modules) to their contents instead of their name;
        # it is idempotent on ordinary values and must be per-element because
        # `eval(<seq>)` would misparse as evaluation-at-a-point.
        if output_form == "plain":
            return (
                '__op_res := StringTools:-Join('
                '[seq(sprintf("%a", eval(__op_it)), __op_it in [__op_val])], ", "):',
                None,
            )
        if output_form == "tex":
            return (
                '__op_res := StringTools:-Join('
                "[seq(latex(eval(__op_it), output=string), __op_it in [__op_val])], \", \"):",
                None,
            )
        return "", f"Unknown output_form: {output_form!r}. Use 'tex' or 'plain'."

    def _build_inline_wrapper(
        self, expression: str, *, output_form: str, libraries: list[TrustedLibrary]
    ) -> tuple[str, str | None]:
        assignment, error = self._result_assignment(output_form)
        if error is not None:
            return "", error
        expr = expression.strip()
        if expr.endswith((";", ":")):
            expr = expr[:-1].rstrip()
        if not expr:
            return "", "Expression is empty."
        body = f"  __op_val := ( {expr} ):\n  {assignment}"
        return self._capture_wrapper(body, preamble=self._build_libname_preamble(libraries)), None

    def _build_script_wrapper(
        self, script_path: Path, *, output_form: str
    ) -> tuple[str, str | None]:
        assignment, error = self._result_assignment(output_form)
        if error is not None:
            return "", error
        # `read` is a statement; ditto (`%`) binds the script's last value.
        body = f"  read {_maple_string(str(script_path))}:\n  __op_val := %:\n  {assignment}"
        seed = random.randint(1, 2**63 - 1)
        return self._capture_wrapper(body, seed=seed), None

    def _build_libname_preamble(self, libraries: list[TrustedLibrary]) -> str:
        """Prepend the selected archives to ``libname`` so their saved names
        resolve at evaluation time. Empty when no library was requested."""
        if not libraries:
            return ""
        paths = ", ".join(_maple_string(library.path) for library in libraries)
        return f"libname := {paths}, libname:"

    def _trusted_read_globs(self) -> list[str]:
        """``<root>/*`` allowlist entries for each configured trusted-library
        root (config only), so the kernel may read the archives under
        secure mode."""
        return [f"{root}/*" for root in self.config.effective_library_dirs()]

    def _working_tree_globs(self) -> list[str]:
        """``<tree>/*`` allowlist entries for the project working trees —
        `calculations/`, `code/`, and their per-round record trees under
        `.openphysics/record/` — handed to the kernel as both ``--secure-read``
        and ``--secure-write`` entries, so a run can write its object of record
        under the tree it works in and a later run can read it back. Nothing
        else is writable: not the project root, not ``/tmp``. A tree that does
        not exist yet is still listed, since a pooled kernel's argv is built
        before the run it serves and the trees are created by the brief that
        starts the work."""
        paths = self.paths
        trees = [
            str(Path(os.path.realpath(tree)))
            for tree in (
                paths.calculations_dir,
                paths.code_dir,
                paths.record_calculations_dir,
                paths.record_code_dir,
            )
        ]
        return [f"{tree}/*" for tree in _dedupe_preserve_order(trees)]

    def _discover_libraries(
        self, root: Path, passed_over: list[tuple[Path, OSError]] | None = None
    ) -> list[TrustedLibrary]:
        """Find ``.mla`` archives under a trusted root — this level and one
        nested level — naming each by its file stem. A directory that cannot
        be listed holds none, and is added to ``passed_over`` where a list is
        given (:func:`directory_entries`)."""
        entries = directory_entries(root, passed_over)
        found = {entry for entry in entries if fnmatch.fnmatch(entry.name, "*.mla")}
        for folder in entries:
            if os.path.isdir(folder):
                found.update(
                    entry
                    for entry in directory_entries(folder, passed_over)
                    if fnmatch.fnmatch(entry.name, "*.mla")
                )
        candidates = sorted(found)
        records: list[TrustedLibrary] = []
        seen: set[str] = set()
        for archive in candidates:
            if not os.path.isfile(archive):
                continue
            name = archive.stem
            if name in seen:
                continue
            seen.add(name)
            records.append(self._build_library_record(archive, name))
        return records

    def _build_library_record(self, archive: Path, name: str) -> TrustedLibrary:
        resolved = Path(os.path.realpath(archive))
        return TrustedLibrary(
            kind="library",
            name=name,
            context=name,
            path=str(resolved),
            entrypoint=None,
            load_hint=f"libname := {_maple_string(str(resolved))}, libname:",
            bootstrap_var=None,
            children=[],
        )

    def _resolve_requested_libraries(
        self,
        requested: list[str] | None,
        discovered: list[TrustedLibrary],
    ) -> tuple[list[TrustedLibrary], str | None]:
        if requested is None:
            return [], None
        if not isinstance(requested, list):
            return [], "libraries must be a list of exact library names."
        registry = {(library.context or library.name): library for library in discovered}
        selected: list[TrustedLibrary] = []
        seen: set[str] = set()
        for item in requested:
            if not isinstance(item, str) or not item.strip():
                return [], "libraries must be a list of exact library names."
            name = item.strip()
            if name in seen:
                continue
            library = registry.get(name)
            if library is None:
                return [], (
                    f"Unknown library: {name!r}. "
                    "Use an exact name from list_maple_libraries()."
                )
            seen.add(name)
            selected.append(library)
        return selected, None

    def _capture_wrapper(
        self, try_body: str, *, preamble: str = "", seed: int | None = None
    ) -> str:
        """Wrap user code (``try_body``, which binds ``__op_res``) in the
        marker/base64 capture frame. An optional
        ``preamble`` (e.g. the trusted-library ``libname`` assignment) runs before
        the capture state is initialised.

        A script run passes ``seed``: a random ``OpenPhysicsSeed`` is injected
        (the agent may override it and call ``randomize(OpenPhysicsSeed)``) and
        captured before + after the body for the provenance sidecar. Expression
        runs pass ``seed=None`` and add nothing."""
        head = f"{preamble}\n" if preamble else ""
        seed_prelude = (
            f"OpenPhysicsSeed := {seed}:\n"
            '__op_seed_before := sprintf("%a", OpenPhysicsSeed):\n'
            if seed is not None
            else ""
        )
        seed_capture = (
            '__op_seed_after := sprintf("%a", OpenPhysicsSeed):\n'
            if seed is not None
            else ""
        )
        provenance_prints = (
            'printf("seed_before:%s\\n", StringTools:-Encode(__op_seed_before, encoding=base64)):\n'
            'printf("seed_after:%s\\n", StringTools:-Encode(__op_seed_after, encoding=base64)):\n'
            if seed is not None
            else ""
        )
        return (
            head
            + seed_prelude
            + "__op_warn := \"\":\n"
            "__op_err := \"\":\n"
            "__op_res := \"\":\n"
            "try\n"
            f"{try_body}\n"
            "catch:\n"
            '  __op_err := sprintf("%a", [lastexception]):\n'
            "end try:\n"
            + seed_capture
            + f'printf("\\n%s\\n", {_maple_string(_CAPTURE_START_MARKER)}):\n'
            'printf("result:%s\\n", StringTools:-Encode(__op_res, encoding=base64)):\n'
            'printf("warnings:%s\\n", StringTools:-Encode(__op_warn, encoding=base64)):\n'
            'printf("error:%s\\n", StringTools:-Encode(__op_err, encoding=base64)):\n'
            + provenance_prints
            + f'printf("%s\\n", {_maple_string(_CAPTURE_END_MARKER)}):\n'
        )

    def _secure_flags(
        self,
        sandboxed: bool,
        secure_read_paths: list[str],
        secure_write_paths: list[str] | None = None,
    ) -> list[str]:
        """Kernel secure-mode argv: ``-z`` (secure mode) + ``-s`` (skip init
        files, closing the ``.mapleinit`` autoload vector), plus a
        ``--secure-read`` allowlist entry per path the run is permitted to read
        (the trusted-library roots and the working trees; the script's own path
        under run_script) and a ``--secure-write`` entry per path it is
        permitted to write (the working trees). ``--secure-read`` accepts an
        exact path or a ``<dir>/*`` glob (verified); ``--secure-write`` is
        documented alongside it with the same value shape. Only what is handed
        in is allowlisted — no entry is implicit."""
        if not sandboxed:
            return []
        flags = ["-z", "-s"]
        for path in _dedupe_preserve_order(secure_read_paths):
            flags.append(f"--secure-read={path}")
        for path in _dedupe_preserve_order(secure_write_paths or []):
            flags.append(f"--secure-write={path}")
        return flags

    def _log_prescan_block(self, token: str, *, source_kind: str, source_path: str | None) -> None:
        """Record a pre-scan denial so a blocked symbol is auditable rather than
        silently rejected. The pre-scan runs before the kernel, so without this the
        deny leaves no trace (the kernel's own secure-mode errors never fire)."""
        self._logger().warning(
            "capability.maple",
            "capability_sandbox_blocked",
            "Maple input was blocked by the OpenPhysics sandbox pre-scan.",
            context={
                "backend": self.name,
                "restricted_symbol": token,
                "sandbox_layer": "prescan",
                "source_kind": source_kind,
                "source_path": source_path,
            },
        )

    def _prescan(self, text: str, sandboxed: bool) -> str | None:
        """Optional static deny-scan — defense-in-depth and fast feedback, not
        the security boundary (the kernel's secure mode is). When sandboxed,
        flag the first configured ``restricted_symbols`` token that appears as a
        whole identifier, so ``system`` matches ``system(...)`` and
        ``FileTools:-Remove`` but not ``systematic``.

        A write token (:data:`_GUARDED_WRITE_TOKENS`) is deferred to secure
        mode's ``--secure-write`` allowlist where the kernel runs secure mode
        and that is verifiable (auto/binary mode); the pre-scan would otherwise
        reject the very working-tree write the allowlist exists to permit. In
        ``script`` mode enforcement is delegated to the routing command, so the
        pre-scan hard-blocks the write tokens too."""
        if not sandboxed:
            return None
        mode, _ = self.config.effective_mode()
        guard_active = mode != "script"
        for token in self.config.restricted_symbols or []:
            if not token:
                continue
            if guard_active and token in _GUARDED_WRITE_TOKENS:
                continue  # defer to the kernel's secure-write allowlist
            if re.search(rf"(?<![A-Za-z0-9_]){re.escape(token)}(?![A-Za-z0-9_])", text):
                return token
        return None

    def _resource_flags(self, timeout_s: float | None) -> list[str]:
        """The kernel's own ``-T cpu,data,stack,core`` limits for this call.

        A zero field is Maple's "no limit", so an unbounded call passes ``0`` in
        the CPU slot and still carries the RAM limit beside it.
        """
        cpu = 0 if timeout_s is None else max(int(timeout_s), 0)
        data_kb = max(int(self.config.ram_limit_mb or 0), 0) * 1024
        if cpu == 0 and data_kb == 0:
            return []
        return ["-T", f"{cpu},{data_kb},0,0"]

    def _wall_timeout(self, timeout_s: float | None) -> float | None:
        """The asyncio backstop, held above the kernel's own CPU stop so the
        kernel reports in-band first.

        ``None`` is genuinely unbounded. It previously collapsed to a 15 s wall
        timeout — the buffer alone — which made "no timeout" the tightest
        setting available.
        """
        if timeout_s is None:
            return None
        return float(max(int(timeout_s), 0) + _WALL_TIMEOUT_BUFFER_S)

    async def _run_wrapper(
        self,
        wrapper_code: str,
        *,
        source_kind: str,
        original_input: str,
        output_form: str,
        sandboxed: bool,
        source_path: str | None = None,
        secure_read_paths: list[str] | None = None,
        secure_write_paths: list[str] | None = None,
        libraries: list[TrustedLibrary] | None = None,
        poolable: bool = False,
        bounds: CallTimeout | None = None,
    ) -> ComputeResult:
        """Gate a kernel launch on the cached license verdict and the concurrency
        ceiling, then run it.

        A live license verdict fails the call here rather than spawning: an
        unlicensed install stops during start-up the same way on every launch,
        and the verdict already names the cause. It also drains the kernel pool —
        every kernel in it would stop the same way."""
        call_bounds = bounds if bounds is not None else self._call_timeout(None)
        cached = self._cached_license_error()
        if cached is not None:
            await self.drain_kernel_pool()
            return self._failure_result(
                original_input=original_input,
                output_form=output_form,
                source_kind=source_kind,
                error=_LICENSE_FAST_FAIL_MESSAGE.format(
                    checked_at=cached.checked_at, detail=cached.detail or ""
                ),
                sandboxed=sandboxed,
                notes=list(call_bounds.notes),
                source_path=source_path,
                duration_ms=0,
            )
        # The wrapper is fed to the kernel on stdin — no scratch file on disk.
        async with self._kernel_slot():
            return await self._run_kernel(
                wrapper_code,
                source_kind=source_kind,
                original_input=original_input,
                output_form=output_form,
                sandboxed=sandboxed,
                source_path=source_path,
                secure_read_paths=secure_read_paths or [],
                secure_write_paths=secure_write_paths or [],
                libraries=libraries or [],
                poolable=poolable,
                bounds=call_bounds,
            )

    def _kernel_invocation(
        self,
        *,
        sandboxed: bool,
        secure_read_paths: list[str],
        secure_write_paths: list[str] | None = None,
        timeout_s: float | None = None,
    ) -> tuple[list[str], dict[str, str] | None] | None:
        """The argv and environment for a kernel serving this call, or ``None``
        when no kernel could be resolved.

        The capture wrapper is delivered on stdin; cmaple executes its stdin when
        given no program-file argument, so a routing command can forward the same
        stream to a remote kernel."""
        mode, _ = self.config.effective_mode()
        if mode == "script":
            # effective_mode() only reports "script" when the command is non-empty
            # (it degrades to "auto" otherwise). There is no local install to
            # derive MAPLE/lib paths from, so the routing command gets the bare
            # allowlisted environment.
            resolved = self.resolve_executable()
            if resolved is None:
                self._route_cache = None
                return None
            exe_argv = [resolved, *(self.config.maple_command or [])[1:]]
            kernel_env: dict[str, str] | None = child_environment()
        else:
            kernel = self.resolve_kernel()
            if kernel is None:
                self._route_cache = None
                return None
            exe_argv = [str(Path(kernel.cmaple).absolute())]
            kernel_env = kernel.env()
        # The launcher alone, without this call's own ``-T`` limits: "which
        # install" is what a license verdict is keyed on, and a per-call timeout
        # changing the resource flags must not retire one.
        self._route_cache = tuple(exe_argv)
        command = [
            *exe_argv,
            "-q",
            *self._resource_flags(timeout_s),
            *self._secure_flags(sandboxed, secure_read_paths, secure_write_paths),
        ]
        return command, kernel_env

    async def _stop_child(
        self, process: Any, process_pid: int | None, memory_task: Any
    ) -> None:
        """Stop the child's process tree and reap it.

        Shared by the timeout path and by any other failure of the drain: either
        way the caller has stopped reading a process that is still running, and
        the cleanup is not specific to the bound firing.

        Where the child has a process id the tree stop is the whole stop: the
        process's own ``kill()`` would first poll the child and so collect it
        ahead of the event loop, which then reports a made-up exit status. A
        process with no id is killed by its own ``kill()``.
        """
        await self._cancel_memory_watch(memory_task)
        if process_pid is not None:
            await asyncio.to_thread(
                self.process_controller.terminate_tree, process_pid, 0.5
            )
        elif getattr(process, "returncode", None) is None:
            with suppress(ProcessLookupError):
                process.kill()
        await reap_after_kill(process)

    async def _run_kernel(
        self,
        wrapper_code: str,
        *,
        source_kind: str,
        original_input: str,
        output_form: str,
        sandboxed: bool,
        source_path: str | None,
        secure_read_paths: list[str],
        secure_write_paths: list[str],
        libraries: list[TrustedLibrary],
        poolable: bool = False,
        bounds: CallTimeout | None = None,
    ) -> ComputeResult:
        call_bounds = bounds if bounds is not None else self._call_timeout(None)
        timeout_s = call_bounds.seconds
        notes = list(call_bounds.notes)
        started = time.perf_counter()
        invocation = self._kernel_invocation(
            sandboxed=sandboxed,
            secure_read_paths=secure_read_paths,
            secure_write_paths=secure_write_paths,
            timeout_s=timeout_s,
        )
        if invocation is None:
            self._logger().error(
                "capability.maple",
                "capability_executable_missing",
                "cmaple kernel is not available.",
                context={"backend": self.name, "source_kind": source_kind},
            )
            return self._failure_result(
                original_input=original_input,
                output_form=output_form,
                source_kind=source_kind,
                error="cmaple kernel not found",
                sandboxed=sandboxed,
                notes=notes,
                source_path=source_path,
                duration_ms=0,
            )
        command, kernel_env = invocation

        # A pooled kernel was started with this exact argv and is already blocked
        # reading stdin, so the only step left is the write `communicate` does
        # below. It is used once and never returned to the pool.
        warm = self._claim_warm_kernel(command, kernel_env) if poolable else None
        if warm is not None:
            process: Any = warm.process
        else:
            try:
                process = await _compute_children.spawn(
                    *command,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=kernel_env,
                )
            except Exception as exc:  # noqa: BLE001 — surfaced as a failure result
                duration_ms = int((time.perf_counter() - started) * 1000)
                self._logger().error(
                    "capability.maple",
                    "capability_execution_failed",
                    "Failed to launch cmaple subprocess.",
                    context={
                        "backend": self.name,
                        "command": command,
                        "duration_ms": duration_ms,
                        "exception": str(exc),
                    },
                )
                return self._failure_result(
                    original_input=original_input,
                    output_form=output_form,
                    source_kind=source_kind,
                    error=str(exc),
                    sandboxed=sandboxed,
                    notes=notes,
                    source_path=source_path,
                    duration_ms=duration_ms,
                    command=command,
                )

        memory_task: asyncio.Task[MemoryWatchResult] | None = None
        memory_state: MemoryWatchState | None = None
        ram_limit_bytes = self._ram_limit_bytes()
        process_pid = getattr(process, "pid", None)
        if ram_limit_bytes > 0 and process_pid is not None:
            memory_state = MemoryWatchState()
            memory_task = asyncio.create_task(
                self.process_controller.watch_rss_limit(
                    process_pid, ram_limit_bytes, state=memory_state
                )
            )

        wall_timeout = self._wall_timeout(timeout_s)
        collector = StreamCollector(process)
        try:
            stdout, stderr = await collector.collect(
                timeout=wall_timeout, input=wrapper_code.encode("utf-8")
            )
        except asyncio.TimeoutError:
            await self._stop_child(process, process_pid, memory_task)
            duration_ms = int((time.perf_counter() - started) * 1000)
            self._logger().error(
                "capability.maple",
                "capability_execution_timed_out",
                "cmaple execution timed out.",
                context={
                    "backend": self.name,
                    "command": command,
                    "duration_ms": duration_ms,
                    "wall_timeout_s": wall_timeout,
                },
            )
            self._record_compute_timeout()
            # The reads were incremental, so whatever the kernel emitted before
            # the kill is in hand rather than discarded with a cancelled
            # ``communicate()``.
            capture = _read_capture(collector.partial_stdout_unstripped(), stopped=True)
            return self._failure_result(
                original_input=original_input,
                output_form=output_form,
                source_kind=source_kind,
                error="cmaple timed out",
                sandboxed=sandboxed,
                output=_stopped_call_output(*capture),
                notes=notes,
                warnings=[timeout_warning(wall_timeout, call_bounds.source)],
                source_path=source_path,
                duration_ms=duration_ms,
                command=command,
            )
        except BaseException:
            # Any other failure of the drain — a broken pipe, a cancelled call —
            # leaves a live child nobody is reading. The kill is the timeout
            # branch's, not the timeout's.
            await self._stop_child(process, process_pid, memory_task)
            raise

        duration_ms = int((time.perf_counter() - started) * 1000)
        # A watch that is still running is cancelled: on an exit of the child's
        # own it would return only at its next poll, and one that stopped the
        # tree only after the tree's grace. What it decided is in its state,
        # stored before it stopped anything.
        await self._cancel_memory_watch(memory_task)
        memory_verdict = memory_state.verdict if memory_state is not None else None
        stderr_text = stderr.decode("utf-8", errors="replace").strip()
        ram_exceeded = memory_verdict is not None and memory_verdict.exceeded
        payload, printed = _read_capture(
            stdout.decode("utf-8", errors="replace"),
            stopped=ram_exceeded or process.returncode != 0,
        )

        # The RAM watch's verdict claims a run that failed: one that wrote no
        # capture payload, or exited with a non-zero code. A run that wrote its
        # payload and exited 0 reports what the payload holds, an allocation
        # error the wrapper caught included, whatever the watch saw. The branch
        # stands before the license classifier, which reads a run with no
        # payload.
        if (
            memory_verdict is not None
            and memory_verdict.exceeded
            and (payload is None or process.returncode != 0)
        ):
            warning = self._ram_limit_warning(memory_verdict)
            self._logger().error(
                "capability.maple",
                "capability_ram_limit_exceeded",
                "cmaple exceeded the configured process-tree RSS limit.",
                context={
                    "backend": self.name,
                    "command": command,
                    "duration_ms": duration_ms,
                    "configured_mib": self.config.ram_limit_mb,
                    "observed_mib": self._bytes_to_mib(memory_verdict.observed_bytes),
                },
            )
            return self._failure_result(
                original_input=original_input,
                output_form=output_form,
                source_kind=source_kind,
                error=warning,
                sandboxed=sandboxed,
                # The kernel had been printing before the RSS watch stopped it;
                # that buffer is the record the run is diagnosed from.
                output=_stopped_call_output(payload, printed),
                notes=notes,
                warnings=[warning],
                source_path=source_path,
                duration_ms=duration_ms,
                command=command,
            )

        if payload is None:
            # No payload: the kernel never ran the wrapper (a start-up failure
            # such as an unusable license), a syntax error, a kernel hard-stop
            # (e.g. CPU -T limit), or a crash. Surface the raw output as the
            # error. This is the only branch that can be a license fault — a
            # payload proves the kernel started, so every error carrying one is
            # the evaluated code's.
            # Redacted before it is used anywhere: an unlicensed install prints
            # its serial number and license-file path in this block, and this is
            # the branch that hands the kernel's own output to the caller.
            error_text = (
                _redact_license_identifiers(printed)
                or _redact_license_identifiers(stderr_text)
                or f"cmaple exited with code {process.returncode}"
            )
            # An expired install prints its licensing block on stdout, so both
            # streams are searched.
            license_detail = _classify_license_text(_join_output_sections(printed, stderr_text))
            if license_detail is not None:
                self._record_license_error(
                    license_detail, command=command, duration_ms=duration_ms
                )
                # Every pooled kernel stopped during start-up the same way, or is
                # about to; none of them can serve a call.
                await self.drain_kernel_pool()
                error_text = _LICENSE_ERROR_MESSAGE.format(detail=license_detail)
            else:
                self._logger().error(
                    "capability.maple",
                    "capability_execution_failed",
                    "cmaple produced no capture payload.",
                    context={
                        "backend": self.name,
                        "command": command,
                        "duration_ms": duration_ms,
                        "returncode": process.returncode,
                        "error": error_text,
                    },
                )
            return self._failure_result(
                original_input=original_input,
                output_form=output_form,
                source_kind=source_kind,
                error=error_text,
                sandboxed=sandboxed,
                notes=notes,
                source_path=source_path,
                duration_ms=duration_ms,
                command=command,
            )

        # The kernel ran the wrapper, so the install is licensed — including when
        # the payload carries an evaluation error.
        self._clear_license_error()
        # Seed keys are present only on script runs; expression runs leave them
        # empty and get provenance=None. Version is added by run_script (file-based).
        provenance: dict[str, str] | None = None
        if payload.get("seed_before"):
            provenance = {
                "seed_initial": payload["seed_before"],
                "seed_final": payload.get("seed_after", ""),
            }
        clean_output, output_warnings, output_errors = _classify_output_lines(printed)
        warnings = _dedupe_preserve_order([*_split_lines(payload["warnings"]), *output_warnings])

        # Failure when the wrapper caught an exception OR an uncaught `Error, …`
        # line was printed (auto-simplification / -T data limit / a numeric event).
        error_text = payload["error"] or ("\n".join(output_errors) if output_errors else "")
        if error_text:
            self._logger().warning(
                "capability.maple",
                "capability_evaluation_error",
                "Maple evaluation reported an error.",
                context={
                    "backend": self.name,
                    "duration_ms": duration_ms,
                    "error": error_text,
                },
            )
            return self._failure_result(
                original_input=original_input,
                output_form=output_form,
                source_kind=source_kind,
                error=error_text,
                sandboxed=sandboxed,
                # Everything the wrapper printed before it raised.
                output=clean_output,
                notes=notes,
                warnings=warnings,
                source_path=source_path,
                duration_ms=duration_ms,
                command=command,
                provenance=provenance,
            )

        result_output = _join_output_sections(clean_output, payload["result"])
        kernel, kernel_route = self._kernel_identity()
        return ComputeResult(
            output=result_output,
            output_form=output_form,
            backend=self.name,
            input=original_input,
            success=True,
            warnings=warnings,
            error=None,
            duration_ms=duration_ms,
            command=tuple(command),
            libraries=libraries,
            sandboxed=sandboxed,
            source_kind=source_kind,  # type: ignore[arg-type]
            source_path=source_path,
            notes=notes,
            kernel=kernel,
            kernel_route=kernel_route,
            provenance=provenance,
        )

    def _failure_result(
        self,
        *,
        original_input: str,
        output_form: str,
        source_kind: str,
        error: str,
        sandboxed: bool,
        output: str = "",
        notes: list[str] | None = None,
        warnings: list[str] | None = None,
        source_path: str | None = None,
        duration_ms: int | None = None,
        command: list[str] | None = None,
        provenance: dict[str, str] | None = None,
    ) -> ComputeResult:
        """A failed :class:`ComputeResult`.

        ``output`` carries whatever the run had already produced: a RAM stop, a
        timeout, and an evaluation error all leave a partial record, and
        discarding it turns each occurrence into a manual bisection.
        """
        kernel, kernel_route = self._kernel_identity()
        return ComputeResult(
            output=output,
            output_form=output_form,
            backend=self.name,
            input=original_input,
            success=False,
            warnings=list(warnings or []),
            error=error,
            duration_ms=duration_ms,
            command=tuple(command or ()),
            libraries=[],
            sandboxed=sandboxed,
            source_kind=source_kind,  # type: ignore[arg-type]
            source_path=source_path,
            notes=list(notes or []),
            kernel=kernel,
            kernel_route=kernel_route,
            provenance=provenance,
        )

    def _ram_limit_bytes(self) -> int:
        return max(int(self.config.ram_limit_mb or 0), 0) * 1024 * 1024

    async def _cancel_memory_watch(self, task: asyncio.Task[MemoryWatchResult] | None) -> None:
        """Cancel a watch that is still running. A watch that has ended with an
        exception is read here and its failure logged once; the call goes on
        as it does."""
        if task is None:
            return
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            return
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            self._logger().degraded(
                "warning",
                "capability.maple",
                "capability_execution_failed",
                "The memory watch of a compute call failed; the call ran without its RAM limit.",
                context={
                    "backend": self.name,
                    "failure_kind": "memory_watch",
                    "exception_type": type(error).__name__,
                    "exception": str(error),
                },
                dedupe_key={"backend": self.name, "event": "memory_watch_failed"},
            )

    def _ram_limit_warning(self, result: MemoryWatchResult) -> str:
        return (
            "RAM limit exceeded: "
            f"configured {self.config.ram_limit_mb} MiB, "
            f"observed {self._bytes_to_mib(result.observed_bytes):.1f} MiB "
            "RSS across process tree."
        )

    def _bytes_to_mib(self, value: int) -> float:
        return value / (1024 * 1024)

    def _logger(self) -> ProjectLogger:
        if self.logger is None:
            self.logger = ProjectLogger(self.paths, process="daemon")
        return self.logger


class MapleCapability(CapabilityPlugin):
    """Built-in Maple capability wrapper."""

    definition = CapabilityDefinition(
        capability_id="maple",
        display_name="Maple",
        description="Evaluate Maple expressions and scripts via your local Maple kernel.",
        tool_surface=(
            CapabilityTool(
                name="evaluate_maple",
                description="Evaluate a Maple expression.",
                surface="mcp",
            ),
            CapabilityTool(
                name="run_maple_script",
                description="Execute a Maple script.",
                surface="mcp",
            ),
            CapabilityTool(
                name="list_maple_libraries",
                description="List trusted Maple libraries.",
                surface="mcp",
            ),
        ),
        instruction_blocks=(
            CapabilityInstructionBlock(
                block_id="capability.maple.compute_guidance",
                title="Maple Compute Guidance",
                summary="Use small targeted Maple calls and keep stored results provenance-rich.",
            ),
        ),
        provider_constraints=(
            "Requires a local Maple installation on the machine running OpenPhysics.",
        ),
        override=CapabilityOverrideDescriptor(
            path_key="maple_path",
            command_key="maple_command",
            binary_label="cmaple binary",
        ),
    )

    def __init__(
        self,
        paths: ProjectPaths,
        config: MapleConfig | None = None,
        *,
        store: Any | None = None,
        logger: ProjectLogger | None = None,
    ) -> None:
        self.paths = paths
        # Live config; pass the override (not a snapshot) to the backend so both
        # read the same live value. Mirrors MathematicaCapability.
        self._config_override = config
        self.logger = logger or ProjectLogger(paths, process="daemon")
        self.store = store
        self.backend = MapleKernelBackend(paths, config, store=store, logger=self.logger)
        self._persisted_license = PersistedLicenseVerdict(
            store, self.definition.capability_id
        )

    @property
    def config(self) -> MapleConfig:
        return self._config_override or MapleConfig.from_project(self.paths)

    def enabled(self) -> bool:
        return self.config.enabled

    def disabled_readiness_checks(self) -> list[ReadyCheck]:
        return [
            ReadyCheck(
                id="capability_maple_disabled",
                label="Maple",
                status="ready",
                message="Maple capability is disabled for this project.",
            )
        ]

    def host_readiness_checks(self) -> list[ReadyCheck]:
        mode, mode_warning = self.config.effective_mode()

        if sys.platform == "darwin":
            # Name the framework roots that resolve_maple_kernel probes, so a
            # user hitting `blocking` has somewhere to point maple_path without
            # guessing. The path is covered by synthetic tests but still awaits
            # confirmation through the macOS compatibility check.
            install_hint = (
                "On macOS, set the binary path in Settings → Capabilities to "
                "your Maple.framework/Versions/<version> directory under "
                "/Library/Frameworks (or ~/Library/Frameworks), or install Maple."
            )
        else:
            install_hint = (
                "Set a binary path or routing command in "
                "Settings → Capabilities, or install Maple."
            )

        not_inspected: list[tuple[Path, OSError]] = []
        executable = self.backend.resolve_executable(not_inspected=not_inspected)
        if executable is None and not_inspected:
            location, error = not_inspected[0]
            executable_check = ReadyCheck(
                id="capability_maple_executable",
                label="Maple executable",
                status="blocking",
                message=(
                    str(error)
                    if isinstance(error, KernelNotExecutable)
                    else f"Maple kernel directory {location} could not be accessed ({inspection_reason(error)})."
                ),
            )
        else:
            executable_check = host_executable_check(
                check_id="capability_maple_executable",
                label="Maple executable",
                name="cmaple",
                resolved=executable,
                install_hint=install_hint,
                named=self._named_kernel(),
            )
        checks = [executable_check]
        # The install resolves but the last call could not be licensed. Reported
        # ``warning``, which leaves the capability available and degraded: the
        # host dependency is present, and the verdict expires on its own so the
        # first call past the TTL window re-checks it.
        license_health = self.license_health()
        if license_health.get("status") == "license_error":
            detail = str(license_health.get("detail") or "").strip()
            checks.append(
                ReadyCheck(
                    id="capability_maple_license",
                    label="Maple license",
                    status="warning",
                    # User- and agent-facing readiness message.
                    message=(
                        f"Maple is installed but not licensed on this machine: {detail} "
                        "Every Maple call fails this way until the license is fixed, "
                        "so retrying does not help."
                    ),
                )
            )

        if mode_warning:
            checks.append(
                ReadyCheck(
                    id="capability_maple_operating_mode",
                    label="Maple operating mode",
                    status="warning",
                    message=mode_warning,
                )
            )

        missing_dirs: list[str] = []
        not_inspected: dict[str, str] = {}
        for entry in self.config.trusted_library_dirs or []:
            path = expand_user(entry)
            found = path_kind(path)
            if found.error is not None:
                not_inspected[entry] = inspection_reason(found.error)
            elif not found.is_dir:
                missing_dirs.append(entry)
            else:
                passed_over: list[tuple[Path, OSError]] = []
                directory_entries(Path(os.path.realpath(path)), passed_over)
                if passed_over:
                    not_inspected[entry] = inspection_reason(passed_over[0][1])
        if missing_dirs or not_inspected:
            checks.append(
                ReadyCheck(
                    id="capability_maple_libraries",
                    label="Maple libraries",
                    status="warning",
                    message=trusted_library_dirs_message(missing_dirs, not_inspected),
                )
            )
        else:
            checks.append(
                ReadyCheck(
                    id="capability_maple_libraries",
                    label="Maple libraries",
                    status="ready",
                    message="Trusted library directories are available.",
                )
            )

        if not self.config.sandbox_enabled:
            checks.append(
                ReadyCheck(
                    id="capability_maple_sandbox",
                    label="Maple sandbox",
                    status="warning",
                    message="Sandbox mode is disabled; Maple evaluations may reach filesystem, process, or network functions.",
                )
            )
        elif mode == "script":
            checks.append(
                ReadyCheck(
                    id="capability_maple_sandbox",
                    label="Maple sandbox",
                    status="warning",
                    message="Sandbox flags are passed to the custom command, but enforcement is delegated to it.",
                )
            )
        else:
            checks.append(
                ReadyCheck(
                    id="capability_maple_sandbox",
                    label="Maple sandbox",
                    status="ready",
                    message="Sandbox mode is enabled.",
                )
            )
        return checks

    def _named_kernel(self) -> NamedExecutable | None:
        """The value the kernel's lookup is handed in the operating mode in
        force, as it reads it: the configured path in ``binary`` mode, the
        routing command's first word in ``script`` mode, and ``MAPLE`` in
        ``auto`` mode where it is set."""
        config = self.config
        mode, _ = config.effective_mode()
        if mode == "binary":
            return NamedExecutable.from_project(str(config.maple_path), self.paths.root, explicit=True)
        if mode == "script":
            command = config.maple_command or []
            return NamedExecutable.from_project(command[0], self.paths.root) if command else None
        value = os.environ.get(MAPLE_ENV_VAR)
        if value:
            return NamedExecutable(value, expanded=True, variable=MAPLE_ENV_VAR)
        return None

    async def evaluate(
        self,
        expression: str,
        *,
        output_form: str = "plain",
        sandbox: bool | None = None,
        libraries: list[str] | None = None,
        timeout: float | None = None,
    ) -> ComputeResult:
        return await self.backend.evaluate(
            expression,
            output_form=output_form,
            sandbox=sandbox,
            libraries=libraries,
            timeout=timeout,
        )

    async def run_script(
        self,
        script_path: str | Path,
        *,
        output_form: str = "plain",
        sandbox: bool | None = None,
        timeout: float | None = None,
    ) -> ComputeResult:
        return await self.backend.run_script(
            script_path, output_form=output_form, sandbox=sandbox, timeout=timeout
        )

    async def list_libraries(self, *, force_refresh: bool = False) -> list[TrustedLibrary]:
        return await self.backend.list_libraries(force_refresh=force_refresh)

    def license_health(self) -> dict[str, Any]:
        """``{"status", "detail", "checked_at"}`` for this install's Maple
        license, where ``status`` is ``"ok"``, ``"license_error"`` or
        ``"unknown"``. Read-only: the verdict is a by-product of calls that ran,
        so reading it never launches a kernel.

        This process's own verdict answers where there is one. Where there is
        not — the daemon, which serves the inbox and the readiness rows but never
        runs a kernel — the answer is the record the compute process persisted,
        under the same TTL."""
        health = self.backend.license_health()
        if health.get("status") != "unknown":
            return health
        return self._persisted_license.health() or health

    async def drain_kernel_pool(self) -> None:
        """Kill the kernels held waiting by ``capabilities.maple.kernel_pool``.
        For a host shutting the capability down; the pool also drains itself when
        a license failure makes further kernels pointless."""
        await self.backend.drain_kernel_pool()

    def prewarm_kernel_pool(self) -> None:
        """Start the kernels ``capabilities.maple.kernel_pool.always_on`` asks to
        have standing before the first call. No-op unless the pool is both
        enabled and always-on. Called from the process that serves evaluations,
        on the loop that will serve them."""
        self.backend.prewarm_kernel_pool()

    def _logger(self) -> ProjectLogger:
        if self.logger is None:
            self.logger = ProjectLogger(self.paths, process="daemon")
        return self.logger


# ----------------------------------- substitution-source surface (skill compose)


def list_libraries() -> list[dict[str, Any]]:
    """Structured listing of Maple trusted libraries for the skill compositor.

    Compose runs without an attached project, so per-project config roots are not
    consulted here: with an empty ``trusted_library_dirs`` this yields
    an empty list. The runtime backend (bound to project config) surfaces the
    real set via ``list_maple_libraries``. Returns flat dicts so downstream
    formatters need not know the ``TrustedLibrary`` shape."""
    config = MapleConfig()
    config.trusted_library_dirs = []
    backend = MapleKernelBackend(paths=ProjectPaths(root=detect_platform_profile().home), config=config)
    rows: list[dict[str, Any]] = []
    for root in config.effective_library_dirs():
        for record in backend._discover_libraries(root):
            rows.append(
                {
                    "id": record.context or record.name,
                    "display_name": record.name,
                    "context": record.context or "",
                    "path": record.path,
                }
            )
    rows.sort(key=lambda row: row["id"])
    return rows


def format_libraries_for_skill(rows: list[dict[str, Any]]) -> str:
    """Deterministic markdown for the ``{{maple:libraries}}`` token."""
    if not rows:
        return "_No trusted Maple libraries discovered on this machine._"
    lines: list[str] = []
    for row in sorted(rows, key=lambda r: r["id"]):
        context = row.get("context") or ""
        suffix = f" — context `{context}`" if context else ""
        lines.append(f"- **{row['display_name']}**{suffix}")
    return "\n".join(lines)


def _read_installed_version(kernel: MapleKernel) -> str | None:
    """Read the version banner from ``<root>/license/version.txt``.

    Its first line is the banner (e.g. ``Maple 2026.1``), the shape
    ``_parse_maple_version`` reads."""
    version_file = Path(kernel.root) / "license" / "version.txt"
    try:
        raw = version_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return None


def get_version() -> dict[str, Any] | None:
    """Substitution source for ``{{maple:version}}``.

    Reads the version from the install tree (``<root>/license/version.txt``)
    rather than cold-starting a kernel. Returns
    ``{"version": "<dotted>", "raw": "<banner>"}`` or ``None`` when the install
    cannot be located or the version file is missing/unparseable."""
    kernel = resolve_maple_kernel(MapleConfig().maple_path)
    if kernel is None:
        return None
    raw = _read_installed_version(kernel)
    if not raw:
        return None
    version = _parse_maple_version(raw)
    if version is None:
        return None
    return {"version": version, "raw": raw}


def format_version_for_skill(payload: dict[str, Any] | None) -> str:
    """Formatter for ``{{maple:version}}`` — the bare version string, or
    ``(version unknown)`` when it could not be read."""
    if not payload:
        return "(version unknown)"
    version = payload.get("version")
    if not isinstance(version, str) or not version:
        return "(version unknown)"
    return version

def _config_from_context(context: Any) -> MapleConfig:
    """Resolve the effective Maple settings for a compose context."""
    if context is None:
        return MapleConfig()
    capabilities = getattr(context, "capabilities", None)
    if capabilities:
        return MapleConfig.from_capabilities(capabilities)
    paths = getattr(context, "paths", None)
    if paths is not None:
        return MapleConfig.from_project(paths)
    return MapleConfig()


def get_timeout_seconds(context: Any = None) -> int | None:
    """Substitution source for ``{{maple:timeout}}``.

    The per-call bound (``capabilities.maple.timeout_seconds``) for the compose
    context's project settings; ``None`` when the bound is removed.
    """
    return _config_from_context(context).timeout_seconds


def format_timeout_for_skill(value: Any) -> str:
    """Formatter for ``{{maple:timeout}}`` — ``"60 s"``, or ``"none"``."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return "none"
    return f"{value} s"

