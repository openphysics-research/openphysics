"""Guarded ``opencode`` subcommands, the database path one of them answers, and
the installed version the adapter renders for.

Two callers ask the installed binary questions: readiness (``--version`` and
the database-path subcommand, for its rows) and the adapter (``--version``, for
the major it renders, and the database-path subcommand, for the database
transcript observation reads). Both go through :func:`run_opencode`, which
holds the operational rules a probe of this harness needs:

- stdin is ``/dev/null``. ``opencode run`` awaits the whole of a non-TTY stdin
  before it does anything, and an inherited pipe nobody closes hangs it
  forever; the same rule is cheap insurance for every other subcommand.
- the child gets its own process group, and a timeout kills the group rather
  than the child alone. A binary reached through a version-manager shim is a
  wrapper script, and killing the wrapper leaves whatever it spawned running
  with no parent to reap it.
- nothing raises. A missing binary, a non-zero exit, and a timeout all come
  back as a :class:`ProbeResult` the caller grades.

Only subcommands that cost no model call belong here: ``--version``, and the
database-path subcommand of each major — ``db path`` on OpenCode 1,
``debug paths db`` on OpenCode 2, which removed the former.

**The version memo.** Which OpenCode major is installed decides the forms the
adapter writes, and it is module-level state so that an adapter rebuilt on a
settings change keeps it: one :class:`VersionEntry` per executable path, read
without waiting (one ``dict.get``) and stored under :data:`_memo_lock`.
:func:`resolve_version` fills an entry — by the ``--version`` banner, else by
the evidence ladder over the session database OpenCode's own rule names, else
by the OpenCode 2 default — and :func:`installed_entry` /
:func:`installed_major` read it. :func:`reset_version_memo` and
:func:`seed_version_memo` are the test seam.
"""

from __future__ import annotations

import os
import re
import signal
import sqlite3
import subprocess
import threading
import time
import logging
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, Mapping, Protocol, Sequence

from ..opencode_paths import (
    DATABASE_FROM_RULE_NO_BINARY,
    DATABASE_FROM_RULE_SILENT,
    DATABASE_FROM_RULE_UNUSABLE,
    IN_MEMORY_DB,
    OpenCodePaths,
    find_opencode_executable,
    resolve_opencode_paths,
)


_log = logging.getLogger(__name__)

#: Seconds a single ``opencode`` subcommand may take before it is abandoned.
PROBE_TIMEOUT_SECONDS = 10.0

#: The bound on the adapter's one database probe. Shorter than the readiness
#: bound because it sits in front of transcript observation rather than in a
#: TTL-cached background refresh; the reference install answers in under a
#: second.
DATABASE_PROBE_TIMEOUT_SECONDS = 5.0

#: The subcommand that prints the session database OpenCode 1 opens.
DATABASE_PATH_ARGS: tuple[str, ...] = ("db", "path")

#: The OpenCode 2 subcommand that prints the session database path. OpenCode 2
#: removed ``db path``; ``debug paths db`` prints the one path and a newline,
#: resolves ``OPENCODE_DB`` and the channel, and opens nothing.
DATABASE_PATH_ARGS_V2: tuple[str, ...] = ("debug", "paths", "db")

#: The subcommand that prints the version banner.
VERSION_ARGS: tuple[str, ...] = ("--version",)

#: Seconds a version resolution that found no banner and no kept version waits
#: before it asks the binary again, so a transient failure does not lock the
#: evidence ladder's verdict in and a broken binary is not spawned on every call.
PROBE_RETRY_SECONDS = 60.0

#: The major rendered when nothing says which OpenCode is installed: no banner,
#: and no session database naming either major's tables.
DEFAULT_MAJOR = 2

#: How a :class:`VersionEntry` was decided. ``test`` is the seam's: an entry a
#: test seeded, which nothing re-evaluates until the memo is reset.
EVIDENCE_BANNER = "banner"
EVIDENCE_DATABASE = "database"
EVIDENCE_DEFAULT = "default"
EVIDENCE_TEST = "test"

#: The banner OpenCode 1 prints (``1.18.26``) and the one OpenCode 2 prints
#: (``opencode v2.1.2``), matched against the whole of the banner's last
#: non-empty line, so another program's banner (``node v22.1.0``) and a worded
#: one (``opencode version 1.18.26``) read as no version.
_VERSION_RE = re.compile(
    r"(?:opencode\s+)?v?(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.+-]*)?"
)


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """What one guarded subcommand did.

    ``returncode`` is ``None`` when the binary never started (it is missing, or
    not executable) and when the probe was killed on its timeout, which
    ``timed_out`` distinguishes.
    """

    args: tuple[str, ...]
    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool

    @property
    def ok(self) -> bool:
        """The command ran to completion and reported success."""
        return self.returncode == 0 and not self.timed_out

    @property
    def output(self) -> str | None:
        """The successful command's stripped stdout, or ``None``.

        A failed run answers nothing — its stderr is diagnostic, never the
        value the caller asked for — and neither does a successful one that
        printed nothing.
        """
        if not self.ok:
            return None
        return self.stdout.strip() or None


class ProbeRunner(Protocol):
    """The shape :func:`run_opencode` presents, so a caller can inject one."""

    def __call__(
        self,
        args: Sequence[str],
        *,
        executable: str,
        timeout: float = ...,
    ) -> ProbeResult: ...


def run_opencode(
    args: Sequence[str],
    *,
    executable: str,
    timeout: float = PROBE_TIMEOUT_SECONDS,
) -> ProbeResult:
    """Run one ``opencode`` subcommand under the guards this module documents."""
    argv = tuple(str(arg) for arg in args)
    popen_kwargs: dict[str, Any] = {}
    if os.name == "posix":
        popen_kwargs["start_new_session"] = True
    try:
        process = subprocess.Popen(  # noqa: S603 - argv list, no shell
            [executable, *argv],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            # A wrong program, or a wrapper, can print bytes that are not the
            # locale's encoding. ``surrogateescape`` decodes them without
            # raising and round-trips them through ``Path``, so a database path
            # with such a byte is still the path the binary named.
            errors="surrogateescape",
            **popen_kwargs,
        )
    except (OSError, ValueError):
        return ProbeResult(
            args=argv, returncode=None, stdout="", stderr="", timed_out=False
        )
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        terminate_process_group(process)
        return ProbeResult(
            args=argv, returncode=None, stdout="", stderr="", timed_out=True
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        terminate_process_group(process)
        return ProbeResult(
            args=argv, returncode=None, stdout="", stderr="", timed_out=False
        )
    return ProbeResult(
        args=argv,
        returncode=process.returncode,
        stdout=stdout or "",
        stderr=stderr or "",
        timed_out=False,
    )


#: The environment variable that names the ``opencode`` binary in place of the
#: ``PATH`` lookup (:func:`find_opencode_executable`).
EXECUTABLE_OVERRIDE_VAR = "OPENPHYSICS_OPENCODE_PATH"


def executable_override(env: Mapping[str, str] | None = None) -> str | None:
    """The value :data:`EXECUTABLE_OVERRIDE_VAR` is set to, or ``None`` when it
    is unset or empty, which the lookup reads as unset. While it is set the
    lookup consults nothing else, so with no executable found it is the
    override that names none."""
    environment = os.environ if env is None else env
    return environment.get(EXECUTABLE_OVERRIDE_VAR) or None


def _find_executable(env: Mapping[str, str] | None = None) -> str | None:
    """The executable :func:`find_opencode_executable` names, or ``None`` —
    also when the lookup itself raises an ``OSError``, a ``RuntimeError`` or a
    ``ValueError``. Every lookup this module performs goes through here, so no
    reader of the memo raises on a bad override."""
    try:
        return find_opencode_executable(env=env)
    except (OSError, RuntimeError, ValueError):
        return None


def terminate_process_group(process: "subprocess.Popen[str]") -> None:
    """Kill a probe and everything it spawned, then reap it."""
    killed = False
    if os.name == "posix":
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            killed = True
        except (OSError, AttributeError):
            killed = False
    if not killed:
        try:
            process.kill()
        except OSError:
            pass
    try:
        process.communicate(timeout=PROBE_TIMEOUT_SECONDS)
    except (subprocess.SubprocessError, OSError):
        pass


#: Which database-path subcommand a probe asks: OpenCode 1's, OpenCode 2's, or
#: OpenCode 2's first and OpenCode 1's after it, for a binary whose major
#: nothing has decided.
DatabaseArm = Literal[1, 2, "auto"]


def probe_database_path(
    *,
    executable: str | None = None,
    env: Mapping[str, str] | None = None,
    runner: ProbeRunner | None = None,
    timeout: float = DATABASE_PROBE_TIMEOUT_SECONDS,
    major: DatabaseArm = 1,
) -> str | None:
    """What the database-path subcommand reported, or ``None`` when nothing
    answered.

    ``major`` names the arm: ``1`` asks ``db path``, ``2`` asks ``debug paths
    db``, and ``"auto"`` asks ``debug paths db`` and then ``db path`` only on
    OpenCode 1's signature — exit 1, no timeout, an empty stdout (its help goes
    to stderr) — so an OpenCode 2 answer that is not a database path, and a
    timeout, are returned for grading rather than replaced.

    The answer is the run's last non-empty line, which is how the version
    banner is read too: a wrapper script that prints something of its own ahead
    of the binary's output does not cost the answer. Whether the line is a
    database path is :func:`usable_database_answer`'s question, not this one's.

    Every OpenCode 1 subcommand that starts the runtime opens the database as
    part of starting it — ``opencode models`` and ``opencode mcp list`` create
    it exactly as ``db path`` does, while ``--version`` and ``--help``, which
    the argument parser answers on its own, create nothing — so asking an
    install OpenCode has never run creates that database, schema and the
    ``-wal`` and ``-shm`` sidecars, as OpenCode's own first run would. Where it
    cannot be opened (a data directory that is not writable, an
    ``$OPENCODE_DB`` naming a directory that does not exist) the subcommand
    exits non-zero and answers nothing. OpenCode 2's ``debug paths db`` opens
    nothing.
    """
    binary = executable or _find_executable(env)
    if not binary:
        return None
    run = runner if runner is not None else run_opencode

    def ask(args: tuple[str, ...]) -> ProbeResult:
        return run(args, executable=binary, timeout=timeout)

    if major == 1:
        return database_answer(ask(DATABASE_PATH_ARGS).output)
    if major == 2:
        return database_answer(ask(DATABASE_PATH_ARGS_V2).output)
    first = ask(DATABASE_PATH_ARGS_V2)
    if first.returncode == 1 and not first.timed_out and not first.stdout.strip():
        # OpenCode 1's signature: it answers the OpenCode 2 subcommand with
        # exit 1, an empty stdout and its help on stderr.
        return database_answer(ask(DATABASE_PATH_ARGS).output)
    # Anything else — an answer, usable or not, or a timeout — is not OpenCode
    # 1's, and goes back for grading as it is.
    return database_answer(first.output)


def usable_database_answer(reported: str) -> bool:
    """Whether a reported line can be taken as the database OpenCode opens.

    A subprocess's stdout is not evidence merely because the process exited 0:
    a broken shim, a stale wrapper, or an ``OPENPHYSICS_OPENCODE_PATH`` pointing
    at the wrong program can all print something else and succeed. OpenCode
    prints the literal ``:memory:`` or an absolute path (``Database.path()``
    joins a relative ``$OPENCODE_DB`` onto the data directory before printing),
    so anything else is not an answer to this question and the rule stands
    instead.
    """
    if reported == IN_MEMORY_DB:
        return True
    if any(character < " " for character in reported):
        # Control characters: a colored error line, a NUL that would take the
        # sqlite open down rather than resolve to a file.
        return False
    candidate = Path(reported)
    return candidate.is_absolute() and bool(candidate.name)


def database_answer(text: str | None) -> str | None:
    """The line a ``db path`` run answered with: its last non-empty one.

    The version banner is read the same way, so a wrapper script that prints
    something of its own ahead of the binary's output costs neither answer.
    """
    for line in reversed((text or "").splitlines()):
        candidate = line.strip()
        if candidate:
            return candidate
    return None


def resolve_paths(
    *,
    probe_database: bool = True,
    executable: str | None = None,
    env: Mapping[str, str] | None = None,
    runner: ProbeRunner | None = None,
    timeout: float = DATABASE_PROBE_TIMEOUT_SECONDS,
    major: DatabaseArm = 1,
) -> OpenCodePaths:
    """OpenCode's roots, with the database the installed binary reports.

    The probe is the whole point: an install off the release channels opens
    ``opencode-<channel>.db``, and the channel is not something to infer.
    Where ``probe_database`` is false the rule in
    :func:`~openphysics.providers.opencode_paths.resolve_database_path` stands
    unasked; where the probe was made and did not decide the path, the rule
    stands and :attr:`OpenCodePaths.database_source` records which of the three
    ways it failed — no binary to ask, no answer, or an answer that is not a
    database path — because readiness tells the reader which happened.
    ``major`` is :func:`probe_database_path`'s arm.
    """
    if not probe_database:
        return resolve_opencode_paths(env=env)
    binary = executable or _find_executable(env)
    if not binary:
        return _ruled(env, DATABASE_FROM_RULE_NO_BINARY)
    reported = probe_database_path(
        executable=binary, runner=runner, timeout=timeout, major=major
    )
    if reported is None:
        return _ruled(env, DATABASE_FROM_RULE_SILENT)
    if not usable_database_answer(reported):
        return _ruled(env, DATABASE_FROM_RULE_UNUSABLE)
    return resolve_opencode_paths(env=env, database=reported)


def _ruled(env: Mapping[str, str] | None, source: str) -> OpenCodePaths:
    """The rule's answer, carrying why the probe did not supply one."""
    return replace(resolve_opencode_paths(env=env), database_source=source)


# --- the installed version -------------------------------------------------


def parse_opencode_version(banner: str) -> tuple[int, int, int] | None:
    """The release triple from an ``opencode --version`` banner.

    OpenCode 1 prints the bare triple (``1.18.26``) and OpenCode 2 a worded
    line (``opencode v2.1.2``); both parse. A prerelease suffix is carried by
    the same release line, so ``2.0.0-beta`` reads as ``(2, 0, 0)``. The banner
    is read from its last non-empty line, as the database answer is, and that
    line must be the banner whole: anything without three numeric components,
    or with words other than a leading ``opencode``, reads as ``None`` and
    readiness reports the version as unverified. So does ``0.0.0``, the stamp
    a snapshot build carries (``0.0.0-main-202601010000``), which says nothing
    about which implementation it is; a real ``0.x.y`` banner parses.
    """
    for line in reversed((banner or "").strip().splitlines()):
        candidate = line.strip()
        if not candidate:
            continue
        match = _VERSION_RE.fullmatch(candidate)
        if match is None:
            return None
        version = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
        return None if version == (0, 0, 0) else version
    return None


def probe_version(
    executable: str,
    runner: ProbeRunner | None = None,
    *,
    timeout: float = DATABASE_PROBE_TIMEOUT_SECONDS,
) -> tuple[int, int, int] | None:
    """The parsed ``--version`` banner of ``executable``, or ``None``.

    ``--version`` is answered by the argument parser, so it starts no runtime
    and opens no database on either major; the bound is the database probe's,
    since the probe can sit under the compose mutex at daemon start.
    """
    run = runner if runner is not None else run_opencode
    return parse_opencode_version(
        run(VERSION_ARGS, executable=executable, timeout=timeout).output or ""
    )


def implementation_major(major: int) -> int:
    """The implementation that renders for a major: 2 for any major of at
    least 2, else 1. A 0.x banner gets the OpenCode 1 forms and a 3.x one the
    OpenCode 2 forms, so every reader of the memo selects the same class."""
    return 2 if major >= 2 else 1


@dataclass(frozen=True, slots=True)
class VersionEntry:
    """What the memo holds for one executable path.

    ``mtime_ns`` is the executable's modification time when the entry was
    stored (``None`` for an executable that could not be stat-ed, and for the
    entry of no executable at all); a changed mtime re-probes. ``version`` is
    the parsed banner, or ``None`` when no banner was ever parsed for this
    path; ``major`` is the banner's major, else the evidence ladder's verdict,
    else :data:`DEFAULT_MAJOR`. ``verified`` says a parsed banner backs the
    version. ``probed_at`` is the monotonic time of the last resolution, which
    the retry window counts from. ``evidence`` is one of
    :data:`EVIDENCE_BANNER`, :data:`EVIDENCE_DATABASE`,
    :data:`EVIDENCE_DEFAULT` and :data:`EVIDENCE_TEST`. ``kept`` marks a
    version carried over a re-probe that failed, which is asked again once the
    retry window has passed.
    """

    mtime_ns: int | None
    version: tuple[int, int, int] | None
    major: int
    verified: bool
    probed_at: float
    evidence: str
    kept: bool = False

    @property
    def version_text(self) -> str:
        """The version as ``X.Y.Z``; ``""`` when no version is known."""
        if self.version is None:
            return ""
        return ".".join(str(part) for part in self.version)


#: The memo key of the wildcard test seed, which answers every executable that
#: has no entry of its own. Executables are keyed by their path, and the
#: resolution made with no executable found by the empty string.
_WILDCARD: None = None

_memo: dict[str | None, VersionEntry] = {}
_memo_lock = threading.Lock()
_in_flight: dict[str, threading.Event] = {}


def _clock() -> float:
    return time.monotonic()


def _mtime_ns(executable: str) -> int | None:
    if not executable:
        return None
    try:
        return os.stat(executable).st_mtime_ns
    except (OSError, ValueError):
        return None


def _cold_entry() -> VersionEntry:
    return VersionEntry(
        mtime_ns=None,
        version=None,
        major=DEFAULT_MAJOR,
        verified=False,
        probed_at=0.0,
        evidence=EVIDENCE_DEFAULT,
    )


#: Whether :func:`installed_entry`'s catch-all has logged, once per process.
_entry_failure_logged = False


def _newest(entries: list[VersionEntry]) -> VersionEntry | None:
    return max(entries, key=lambda entry: entry.probed_at) if entries else None


def installed_entry(*, env: Mapping[str, str] | None = None) -> VersionEntry:
    """The memo's answer for the installed OpenCode, without waiting or probing.

    The entry of the executable :func:`find_opencode_executable` names, else
    the wildcard seed, else the newest banner-verified entry of any executable,
    else the newest database-evidence entry of any executable — so a binary
    that stopped being found (a ``PATH`` the daemon lost) keeps the verdict it
    had — else the entry stored when no executable was found, else a cold entry
    carrying the default major. Never raises; a defect inside it is logged once
    per process and answers the cold entry.
    """
    global _entry_failure_logged
    try:
        executable = _find_executable(env)
        if executable:
            entry = _memo.get(executable)
            if entry is not None:
                return entry
        entry = _memo.get(_WILDCARD)
        if entry is not None:
            return entry
        held = [entry for key, entry in list(_memo.items()) if key]
        entry = _newest(
            [e for e in held if e.evidence == EVIDENCE_BANNER and e.verified]
        ) or _newest([e for e in held if e.evidence == EVIDENCE_DATABASE])
        if entry is not None:
            return entry
        entry = _memo.get("")
        if entry is not None:
            return entry
    except Exception as exc:
        if not _entry_failure_logged:
            _entry_failure_logged = True
            _log.warning("The OpenCode version memo could not be read: %r", exc)
    return _cold_entry()


def installed_major(*, env: Mapping[str, str] | None = None) -> int:
    """The implementation major of :func:`installed_entry`: 2 or 1."""
    return implementation_major(installed_entry(env=env).major)


def _is_current(entry: VersionEntry, key: str, mtime_ns: int | None, now: float) -> bool:
    """Whether a stored entry still answers for ``key`` without a new probe."""
    if key and entry.mtime_ns != mtime_ns:
        return False
    if key and entry.version is not None and not entry.kept:
        return True
    return now - entry.probed_at < PROBE_RETRY_SECONDS


def resolve_version(
    executable: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
    runner: ProbeRunner | None = None,
    timeout: float = DATABASE_PROBE_TIMEOUT_SECONDS,
) -> VersionEntry:
    """Resolve an OpenCode's version into the memo and return the answer.

    With ``executable`` given, that executable's entry; without, the
    installed OpenCode's, which is :func:`installed_entry`'s answer after the
    resolution stored — so the two never disagree, also when the binary has
    vanished and an older verified verdict outranks the no-executable entry.
    See :func:`_resolve_key` for the resolution itself.
    """
    resolved = _resolve_key(executable, env=env, runner=runner, timeout=timeout)
    if executable:
        return resolved
    return installed_entry(env=env)


def _resolve_key(
    executable: str | None,
    *,
    env: Mapping[str, str] | None,
    runner: ProbeRunner | None,
    timeout: float,
) -> VersionEntry:
    """Resolve one executable's version into the memo and return its entry.

    ``executable`` defaults to the one :func:`find_opencode_executable` names.
    A stored entry answers while the executable's mtime matches — an entry
    with no version, or with a version a failed re-probe kept, only until
    :data:`PROBE_RETRY_SECONDS` have passed — and a seeded test entry, the
    executable's own or the wildcard, always does. Otherwise ``--version`` is
    asked once under ``timeout``: a parsed banner is stored as the version; a
    probe that printed nothing keeps the previous entry's version where there
    is one (marked ``kept``, so the window applies to it); anything else — a
    banner that does not parse, the ``0.0.0`` stamp — stores the evidence
    ladder's verdict (:func:`ladder_verdict`) with no version.
    With no executable at all the ladder decides, under the empty key.

    A caller that finds a probe of the same executable already in flight waits
    for it, bounded by ``timeout``, rather than spawning a second one. The
    probe runs outside the memo lock; only the store happens inside it.
    """
    key = executable if executable else (_find_executable(env) or "")
    entry = _memo.get(key)
    if entry is None and _WILDCARD in _memo:
        return _memo[_WILDCARD]
    if entry is not None and entry.evidence == EVIDENCE_TEST:
        return entry
    mtime_ns = _mtime_ns(key)
    if entry is not None and _is_current(entry, key, mtime_ns, _clock()):
        return entry

    with _memo_lock:
        # A probe that finished between the read above and this lock has
        # stored its entry and left the in-flight table; that entry answers.
        stored = _memo.get(key)
        if stored is not None and stored is not entry and (
            stored.evidence == EVIDENCE_TEST
            or _is_current(stored, key, mtime_ns, _clock())
        ):
            return stored
        event = _in_flight.get(key)
        owner = event is None
        if owner:
            event = threading.Event()
            _in_flight[key] = event
    assert event is not None
    if not owner:
        event.wait(timeout)
        settled = _memo.get(key)
        if settled is not None:
            return settled
        return entry if entry is not None else _cold_entry()

    try:
        resolved = _resolved_entry(
            key, entry, mtime_ns, env=env, runner=runner, timeout=timeout
        )
        with _memo_lock:
            current = _memo.get(key)
            if current is not None and current.evidence == EVIDENCE_TEST:
                return current
            _memo[key] = resolved
        return resolved
    finally:
        with _memo_lock:
            _in_flight.pop(key, None)
        event.set()


def _resolved_entry(
    key: str,
    previous: VersionEntry | None,
    mtime_ns: int | None,
    *,
    env: Mapping[str, str] | None,
    runner: ProbeRunner | None,
    timeout: float,
) -> VersionEntry:
    """One resolution's entry, from the banner, the kept version, or the ladder."""
    if key:
        run = runner if runner is not None else run_opencode
        result = run(VERSION_ARGS, executable=key, timeout=timeout)
        version = parse_opencode_version(result.output or "")
        if version is not None:
            return VersionEntry(
                mtime_ns=mtime_ns,
                version=version,
                major=version[0],
                verified=True,
                probed_at=_clock(),
                evidence=EVIDENCE_BANNER,
            )
        if (
            previous is not None
            and previous.version is not None
            and not result.stdout.strip()
        ):
            # Silence — a failure, a timeout — keeps what the last banner said.
            # A binary that answers with something that is not a version has
            # changed, and the ladder decides for it.
            return replace(
                previous, mtime_ns=mtime_ns, probed_at=_clock(), kept=True
            )
    major, evidence = ladder_verdict(env=env)
    return VersionEntry(
        mtime_ns=mtime_ns,
        version=None,
        major=major,
        verified=False,
        probed_at=_clock(),
        evidence=evidence,
    )


def record_version(executable: str | None, banner: str | None) -> None:
    """Store a banner another caller read — readiness's own ``--version``.

    Only a banner that parses is stored, and never over a seeded test entry,
    so a version-manager shim that keeps its mtime across a version switch is
    corrected by the next readiness pass.
    """
    if not executable:
        return
    version = parse_opencode_version(banner or "")
    if version is None:
        return
    mtime_ns = _mtime_ns(executable)
    with _memo_lock:
        current = _memo.get(executable)
        if current is not None and current.evidence == EVIDENCE_TEST:
            return
        _memo[executable] = VersionEntry(
            mtime_ns=mtime_ns,
            version=version,
            major=version[0],
            verified=True,
            probed_at=_clock(),
            evidence=EVIDENCE_BANNER,
        )


def ladder_verdict(*, env: Mapping[str, str] | None = None) -> tuple[int, str]:
    """The major the session database says is installed, and how it was decided.

    The database is the one OpenCode's own rule names (``$OPENCODE_DB``, then
    the channel rule; no probe), opened read-only once: a ``session_v2`` table
    is OpenCode 2's, which creates it at its first start; a legacy ``session``
    table without it is OpenCode 1's. No database, ``:memory:``, neither
    table, or a resolution that fails is no evidence, and the default major
    stands. Never raises.

    The open is ``mode=ro``. On a WAL-mode database no process has open, that
    open creates the ``-wal`` and ``-shm`` sidecars beside it, as OpenCode's
    own first open does and as the transcript reader's does. ``immutable=1``
    would create nothing, but it tells SQLite the file cannot change: it reads
    the main file without the WAL, so a table a running OpenCode has not yet
    checkpointed — ``session_v2`` on a fresh install — is not seen, and a
    concurrent write can be read half-done.
    """
    try:
        database = resolve_opencode_paths(env=env).database
    except Exception:
        database = None
    if database is not None:
        tables = _session_tables(database)
        if "session_v2" in tables:
            return 2, EVIDENCE_DATABASE
        if "session" in tables:
            return 1, EVIDENCE_DATABASE
    return DEFAULT_MAJOR, EVIDENCE_DEFAULT


def _session_tables(database: Path) -> set[str]:
    """Which of the two session tables ``database`` holds; empty on any failure."""
    try:
        if not database.is_file():
            return set()
        connection = sqlite3.connect(
            f"{database.absolute().as_uri()}?mode=ro", uri=True, timeout=1.0
        )
    except (OSError, ValueError, sqlite3.Error):
        return set()
    try:
        rows = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name IN ('session', 'session_v2')"
        ).fetchall()
    except sqlite3.Error:
        return set()
    finally:
        connection.close()
    return {str(row[0]) for row in rows}


def reset_version_memo() -> None:
    """Forget every entry (the test seam)."""
    with _memo_lock:
        _memo.clear()


def seed_version_memo(
    executable: str | Path | None,
    version: tuple[int, int, int] | None,
    *,
    evidence: str = EVIDENCE_TEST,
    major: int | None = None,
) -> None:
    """Install an entry (the test seam).

    ``executable=None`` installs the wildcard, which answers every executable
    that has no entry of its own. An ``evidence="test"`` entry is never
    re-evaluated — neither the retry window nor the ladder touches it — until
    :func:`reset_version_memo`. ``major`` is the entry's major when
    ``version`` is ``None``; it defaults to the version's major.
    """
    key = None if executable is None else str(executable)
    if version is not None:
        entry_major = int(version[0])
    else:
        entry_major = DEFAULT_MAJOR if major is None else int(major)
    entry = VersionEntry(
        mtime_ns=_mtime_ns(key) if key else None,
        version=tuple(version) if version is not None else None,  # type: ignore[arg-type]
        major=entry_major,
        verified=version is not None,
        probed_at=_clock(),
        evidence=evidence,
    )
    with _memo_lock:
        _memo[key] = entry


__all__ = [
    "DATABASE_PATH_ARGS",
    "DATABASE_PATH_ARGS_V2",
    "DATABASE_PROBE_TIMEOUT_SECONDS",
    "DEFAULT_MAJOR",
    "EVIDENCE_BANNER",
    "EVIDENCE_DATABASE",
    "EVIDENCE_DEFAULT",
    "EVIDENCE_TEST",
    "EXECUTABLE_OVERRIDE_VAR",
    "PROBE_RETRY_SECONDS",
    "PROBE_TIMEOUT_SECONDS",
    "ProbeResult",
    "ProbeRunner",
    "VERSION_ARGS",
    "VersionEntry",
    "database_answer",
    "executable_override",
    "implementation_major",
    "installed_entry",
    "installed_major",
    "ladder_verdict",
    "parse_opencode_version",
    "probe_database_path",
    "probe_version",
    "record_version",
    "reset_version_memo",
    "resolve_paths",
    "resolve_version",
    "run_opencode",
    "seed_version_memo",
    "terminate_process_group",
    "usable_database_answer",
]
