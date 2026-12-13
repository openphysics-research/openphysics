"""The MCP server has an older database migrated where no engine is running.

The server's gate (``server._refuse_another_schema_version``) refuses every
tool call on a database stamped at another schema version than this build's.
For a stamp below it, the gate asks this module which sentence the refusal
gives (:func:`lower_stamp_situation`) and calls :func:`start_schema_migration`,
which waits for nothing: in the idle phase it starts a thread that looks for an
engine (:func:`running_engine`) and, where there is none and the stamp is still
the lower one, starts the engine's start-up migration as a detached process of
its own (``python -P -m openphysics.daemon --migrate``,
:func:`start_migration_process`) and waits for it. Once the gate reads this
build's version after a lower stamp, :func:`forget_the_attempt` refreshes the
readiness result and forgets the attempt. :func:`note_schema_stamp` is the read
``server.main`` makes before the readiness prewarm.

What the server keeps is one record, :data:`STATE`, read and written under
:data:`STATE_LOCK`.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..errors import SchemaVersionMismatchError, UnreadableEngineRecord
from ..store.migration import SCHEMA_VERSION, stamped_schema_version

if TYPE_CHECKING:
    from ..service import BackendService


#: Each socket operation of the request that asks a recorded engine's
#: ``/health`` is bounded by this many seconds: the extension's own bound for
#: an engine that is slow, not dead.
ENGINE_CHECK_TIMEOUT_S = 10.0
#: The whole of that request, the status line and the headers with the body,
#: is bounded by this many seconds.
ENGINE_CHECK_DEADLINE_S = 10.0

PHASE_IDLE = "idle"
PHASE_CHECKING = "checking"
PHASE_MIGRATING = "migrating"
PHASE_NOT_SUCCEEDED = "not succeeded"


@dataclass(slots=True)
class MigrationState:
    """What the server keeps of the migration it has an older database run.

    ``lower_seen``: a stamp below this build's has been read and no readiness
    refresh has followed. ``phase``: :data:`PHASE_IDLE`, a check for an
    engine running (:data:`PHASE_CHECKING`), the migration process running
    (:data:`PHASE_MIGRATING`) or that process ended with the database still
    older (:data:`PHASE_NOT_SUCCEEDED`). ``engine``: the ``pid`` and
    ``started_at`` of the record of the engine the last check found, its read failure, or
    ``None``. ``generation`` moves on each time the gate forgets the attempt;
    a thread writes its result only under the generation it started under.
    Read and written under :data:`STATE_LOCK`."""

    lower_seen: bool = False
    phase: str = PHASE_IDLE
    engine: tuple[Any, Any] | UnreadableEngineRecord | None = None
    generation: int = 0


STATE_LOCK = threading.Lock()
STATE = MigrationState()


def is_lower(stamped: int | None) -> bool:
    return stamped is not None and 0 < stamped < SCHEMA_VERSION


def settle(state: MigrationState, generation: int, **fields: Any) -> None:
    """Write a thread's result into ``state``, where the gate has not forgotten
    the attempt since the thread started."""
    with STATE_LOCK:
        if state.generation != generation:
            return
        for name, value in fields.items():
            setattr(state, name, value)


def record_identity(record: Mapping[str, Any]) -> tuple[Any, Any]:
    return (record.get("pid"), record.get("started_at"))


def running_engine(paths: Any) -> Mapping[str, Any] | UnreadableEngineRecord | None:
    """Check once before migration. An unclear reply or inaccessible record
    withholds migration. A refusal or unusable port calls for a process check.
    An inaccessible record carries its path and the read failure."""
    from ..daemon_runtime import (
        ENGINE_INDETERMINATE,
        ENGINE_NO_PORT,
        ENGINE_REFUSED,
        ENGINE_THIS,
        ENGINE_UNCLEAR,
        look_up_engine,
        recorded_engine_process,
    )

    found = look_up_engine(
        paths, timeout=ENGINE_CHECK_TIMEOUT_S, deadline=ENGINE_CHECK_DEADLINE_S
    )
    if found.outcome == ENGINE_INDETERMINATE:
        assert found.read_error is not None
        return UnreadableEngineRecord(str(paths.daemon_path), found.read_error)
    if found.record is None:
        return None
    if found.outcome in (ENGINE_THIS, ENGINE_UNCLEAR):
        return found.record
    if found.outcome in (ENGINE_NO_PORT, ENGINE_REFUSED):
        if recorded_engine_process(found.record, paths.root).status != "absent":
            return found.record
    return None


def start_migration_process(project_root: Path) -> subprocess.Popen[bytes]:
    """Start ``python -P -m openphysics.daemon --project-root <root> --migrate``
    with this server's interpreter, detached: in a session of its own, with the
    null device on its three standard streams and none of this process's
    descriptors, so that it runs to its end whether or not the server does."""
    # OS-TEST(windows): ``DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP``; that the
    # process outlives a harness that ends the server's process tree or job, and
    # holds none of its handles, is unverified there
    # (os-compat/windows-checklist.md, "MCP server's migration process").
    # OS-TEST(macos): ``start_new_session``; the process outliving the server's
    # exit and a signal to its process group is pinned on Linux only
    # (os-compat/macos-checklist.md, "MCP server's migration process").
    options: dict[str, Any] = (
        {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    return subprocess.Popen(
        [
            sys.executable,
            "-P",
            "-m",
            "openphysics.daemon",
            "--project-root",
            str(project_root),
            "--migrate",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        **options,
    )


def migration_row_context(
    db_path: Path, pid: int | None, stamped: int | None
) -> dict[str, Any]:
    return {
        "path": str(db_path),
        "operation": "migrate",
        "pid": pid,
        "schema_version": stamped,
        "expected_schema_version": SCHEMA_VERSION,
    }


def log_migration_not_done(
    backend: BackendService,
    db_path: Path,
    stamped: int | None,
    *,
    pid: int | None,
    status: int | None,
    exc: BaseException | None = None,
) -> None:
    context = migration_row_context(db_path, pid, stamped)
    context["status"] = status
    if exc is not None:
        context["exception_type"] = type(exc).__name__
        context["exception"] = str(exc)
    try:
        backend.logger.error(
            "store",
            "schema_migration_not_done",
            "The migration this server started did not bring the database to "
            "this build's schema version.",
            context=context,
        )
    except Exception:
        pass


def refresh_readiness(backend: BackendService) -> None:
    """Have the readiness result follow a database that has become current.
    What either call raises changes nothing."""
    try:
        backend.invalidate_readiness_report()
    except Exception:
        pass
    try:
        backend.prewarm_readiness()
    except Exception:
        pass


def migration_attempt(
    backend: BackendService, state: MigrationState, generation: int
) -> None:
    """The thread :func:`start_schema_migration` starts: look for an engine,
    and where there is none and the database is still older, start the
    migration process and wait for it. Lets nothing escape: an exception before
    the process is started leaves the phase idle, one after it not succeeded."""
    started = False
    try:
        engine = running_engine(backend.paths)
        if engine is not None:
            identity = record_identity(engine) if isinstance(engine, Mapping) else engine
            settle(state, generation, phase=PHASE_IDLE, engine=identity)
            return
        settle(state, generation, engine=None)
        db_path = backend.paths.db_path
        stamped = stamped_schema_version(db_path)
        if not is_lower(stamped):
            settle(state, generation, phase=PHASE_IDLE)
            return
        try:
            child = start_migration_process(Path(backend.paths.root).resolve())
        except Exception as exc:
            started = True
            settle(state, generation, phase=PHASE_NOT_SUCCEEDED)
            log_migration_not_done(
                backend, db_path, stamped, pid=None, status=None, exc=exc
            )
            return
        started = True
        settle(state, generation, phase=PHASE_MIGRATING)
        try:
            backend.logger.info(
                "store",
                "schema_migration_started",
                "Started the migration of the project's database: no engine is running.",
                context=migration_row_context(db_path, child.pid, stamped),
            )
        except Exception:
            pass
        status = child.wait()
        stamped = stamped_schema_version(db_path)
        if stamped == SCHEMA_VERSION:
            settle(state, generation, phase=PHASE_IDLE)
            refresh_readiness(backend)
        elif is_lower(stamped):
            settle(state, generation, phase=PHASE_NOT_SUCCEEDED)
            log_migration_not_done(
                backend, db_path, stamped, pid=child.pid, status=status
            )
        else:
            settle(state, generation, phase=PHASE_IDLE)
    except Exception:
        settle(
            state,
            generation,
            phase=PHASE_NOT_SUCCEEDED if started else PHASE_IDLE,
        )


def start_schema_migration(backend: BackendService) -> None:
    """Have an older database migrated where no engine is running.

    Called by the gate each time it refuses a call for a stamp below this
    build's. In any phase but idle it does nothing; in idle it sets the phase
    to checking and starts :func:`migration_attempt` on a daemon thread, and
    returns without waiting for it. Where the thread cannot be started the
    phase goes back to idle."""
    with STATE_LOCK:
        state = STATE
        if state.phase != PHASE_IDLE:
            return
        state.phase = PHASE_CHECKING
        generation = state.generation
    try:
        threading.Thread(
            target=migration_attempt,
            args=(backend, state, generation),
            name="openphysics-mcp-schema-migration",
            daemon=True,
        ).start()
    except Exception:
        settle(state, generation, phase=PHASE_IDLE)


def note_schema_stamp(backend: BackendService) -> None:
    """Mark a stamp below this build's as seen, as ``server.main`` does before
    the readiness prewarm, so that the gate's first read of this build's
    version refreshes the readiness result. Best effort: raises nothing."""
    try:
        db_path = getattr(getattr(backend, "paths", None), "db_path", None)
        if db_path is None:
            return
        if is_lower(stamped_schema_version(db_path)):
            with STATE_LOCK:
                STATE.lower_seen = True
    except Exception:
        return


def lower_stamp_situation(backend: BackendService) -> str | UnreadableEngineRecord:
    """Which sentence the refusal for a lower stamp gives: what the server can
    read now. The migration it started did not succeed; else an engine it
    found is still the one recorded; else nothing known."""
    with STATE_LOCK:
        state = STATE
        state.lower_seen = True
        phase = state.phase
        engine = state.engine
    if phase == PHASE_NOT_SUCCEEDED:
        return SchemaVersionMismatchError.NOT_UPDATED
    from ..daemon_runtime import read_engine_record

    path = backend.paths.daemon_path
    record, error = read_engine_record(path)
    if error is not None:
        return UnreadableEngineRecord(str(path), error)
    if record is not None and record_identity(record) == engine:
        return SchemaVersionMismatchError.ENGINE_RUNNING
    return SchemaVersionMismatchError.UPDATING


def forget_the_attempt(backend: BackendService) -> None:
    """The gate read this build's version: where a lower stamp was seen and no
    refresh has followed, clear the mark, forget the attempt (the phase idle,
    no engine remembered, the generation moved on) and refresh readiness."""
    with STATE_LOCK:
        state = STATE
        if not state.lower_seen:
            return
        state.lower_seen = False
        state.phase = PHASE_IDLE
        state.engine = None
        state.generation += 1
    refresh_readiness(backend)
