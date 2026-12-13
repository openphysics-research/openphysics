"""Thin FastMCP dispatcher for the OpenPhysics MCP boundary.

The single MCP-server topology. The dispatcher's
only jobs are:

- collect the per-domain tool registry (decorators applied at import time
  populate each module's ``__mcp_tools__`` bucket),
- drop tools whose ``capability_owner`` capability is disabled in this
  project,
- wrap each handler in a closure that injects the
  :class:`BackendService`, applies the project-initialized check and refuses
  a database stamped at another schema version,
  exposes the metadata-declared ``__signature__`` so FastMCP introspects
  the parameter list correctly, and emits a ``tool_call`` audit-log entry
  (``surface="mcp"``) around each invocation,
- where it refuses for a database older than this build, hand the database
  to :mod:`._schema_migration`, which, where no engine is running, starts the
  engine's start-up migration as a detached process of its own
  (``python -P -m openphysics.daemon --migrate``) and has the readiness result
  refreshed once the database is current, and
- run as a module, end the process when its stdio session ends, its parent
  dies or it is sent SIGTERM or SIGHUP, stopping first the compute kernels it
  started for evaluations and for its kernel pools (:func:`_run_as_process`,
  :func:`_watch_parent`, :func:`_install_exit_signal_handlers`).

No ``@mcp_tool`` decorations live in this module — the
``tests/contract/mcp-boundaries/`` gate enforces dispatcher thinness by
decorator-absence, not line count.
"""

from __future__ import annotations

import os

#: The parent process id, read before the package imports below, which take a
#: noticeable part of a second. A parent that dies before this read leaves the
#: process recording its re-parent as the parent, and the watchdog never fires;
#: the ``openphysics`` package import that runs ahead of this module is the part
#: of that window no code here can close.
_PARENT_PID_AT_IMPORT = os.getppid()

import _thread
import argparse
import asyncio
import atexit
import functools
import inspect
import queue
import signal
import sys
import threading
import time
import traceback
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, NoReturn

from ..capabilities import _compute_children, _wolfram_runtime
from ..errors import ProjectNotInitializedError, SchemaVersionMismatchError
from ..service import BackendService
from ..store.migration import SCHEMA_VERSION, database_is_missing, stamped_schema_version
from ..version import backend_version, installed_backend_version
from . import (
    cap_tools,
    cluster_tools,
    comm_tools,
    graph_tools,
    guidance_tools,
    lit_tools,
    setting_tools,
    share_tools,
    target_tools,
    workflow_tools,
)
from . import _schema_migration
from .registry import Handler, Registry, ToolMetadata, collect_registry


def _import_fastmcp() -> type:
    from mcp.server.fastmcp import FastMCP  # type: ignore

    return FastMCP


_TOOL_MODULES = (
    graph_tools,
    cap_tools,
    lit_tools,
    target_tools,
    comm_tools,
    guidance_tools,
    workflow_tools,
    cluster_tools,
    setting_tools,
    share_tools,
)


def build_registry() -> Registry:
    """Collect every ``@mcp_tool`` declaration across the per-domain modules."""

    return collect_registry(list(_TOOL_MODULES))


@functools.lru_cache(maxsize=1)
def capability_tool_alias_map() -> dict[str, str]:
    """Map each capability tool alias to its canonical namespaced ``tool_id``.

    Capability ``provides_tools`` lists are authored as flat aliases (the
    ``capability_tool_name`` on the tool's registry metadata). The namespace
    prefix is not string-derivable (``literature`` → ``lit.``, ``mathematica``
    → ``cap.mathematica.``), so both the compositor (role tool-list injection)
    and the provider adapters (SKILL.md ``allowed-tools``) resolve aliases
    through this map. The registry is static per process, hence the cache.
    """

    return {
        str(metadata.capability_tool_name): tool_id
        for tool_id, (metadata, _) in build_registry().items()
        if getattr(metadata, "capability_tool_name", None)
    }


def _enabled_tools(
    registry: Registry, backend: BackendService
) -> list[tuple[ToolMetadata, Handler]]:
    """Drop tools whose owning capability is disabled or has gated this tool out.

    ``capability_owner=None`` tools are always emitted. Capability-owned tools
    require (a) the owning capability to be in ``capabilities.enabled()`` and
    (b) the capability's ``mcp_tools()`` to expose the per-tool surface name
    (matched against :attr:`ToolMetadata.capability_tool_name`). This honors
    fine-grained gating such as ``literature.scholar_enabled=False`` dropping
    only ``lit.search_scholar``.
    """

    enabled_capabilities = backend.capabilities.enabled()
    enabled_tool_names: dict[str, set[str]] = {}
    for capability in enabled_capabilities:
        mcp_tools = getattr(capability, "mcp_tools", None)
        names: set[str] = set()
        if callable(mcp_tools):
            for tool in mcp_tools():
                names.add(getattr(tool, "name", ""))
        enabled_tool_names[capability.capability_id] = names

    out: list[tuple[ToolMetadata, Handler]] = []
    for metadata, handler in registry.values():
        if metadata.capability_owner is None:
            out.append((metadata, handler))
            continue
        owner_tools = enabled_tool_names.get(metadata.capability_owner)
        if owner_tools is None:
            continue
        if (
            metadata.capability_tool_name is not None
            and metadata.capability_tool_name not in owner_tools
        ):
            continue
        out.append((metadata, handler))
    return out


# Generic sanity bound on a formatted tool reply: the catch-all so a tool
# returning user-supplied data cannot silently blow the harness per-result
# cap. Held open — far above any reply a tool produces — with the machinery
# kept as a knob; the tests turn it down to pin the notice. Config-free
# constant.
_MAX_TOOL_REPLY_BYTES = 16 * 1024 * 1024
_ORIENTATION_CHARS = 2048


def _size_labels(size: int) -> tuple[str, str]:
    """``("16.1 MB", "16 MB")`` — the oversize and the bound, in the bound's
    own unit. The oversize ceils to a tenth so a reply just over the bound
    never rounds down into "16 MB exceeds the 16 MB bound"."""
    mega = 1024 * 1024
    unit, name = (mega, "MB") if _MAX_TOOL_REPLY_BYTES >= mega else (1024, "KB")
    tenths = -(-size * 10 // unit)
    return f"{tenths / 10:.1f} {name}", f"{_MAX_TOOL_REPLY_BYTES // unit} {name}"


def _bound_output_size(result: Any) -> Any:
    """Cap an oversized formatted reply with a structured too-large notice.

    A reply over :data:`_MAX_TOOL_REPLY_BYTES` is replaced by a short notice
    plus the first ~2 KB of the payload for orientation, so the agent gets a
    directive to narrow the query instead of an over-cap dump. Non-string
    results (there are none today) pass through untouched.
    """
    if not isinstance(result, str):
        return result
    size = len(result.encode("utf-8"))
    if size <= _MAX_TOOL_REPLY_BYTES:
        return result
    over, bound = _size_labels(size)
    notice = (
        f"[output truncated: {over} exceeds the {bound} tool-reply bound; "
        "narrow the query (fewer rows, a filter, or the per-item read).]"
    )
    return f"{notice}\n\n{result[:_ORIENTATION_CHARS]}"


# Single-slot queue feeding one worker thread. The slot is the coalescer: while a
# poke is in flight, every further tool call collapses into the one pending slot,
# so a burst of writes costs one in-flight poke plus at most one trailing repeat.
_POKE_QUEUE: queue.Queue[str] | None = None
_POKE_QUEUE_LOCK = threading.Lock()


def _poke_worker(pending: queue.Queue[str]) -> None:
    from ..hooks._post import post_to_daemon

    while True:
        cwd_hint = pending.get()
        try:
            post_to_daemon("/mcp/poke", {}, cwd_hint=cwd_hint)
        except Exception:
            continue


def _poke_daemon(backend: BackendService) -> None:
    """Tell the daemon to re-read project state now, rather than on its next tick.

    Off-thread by necessity: ``post_to_daemon`` spends a ``/health`` identity
    round-trip plus the POST, each under its own timeout, and a tool reply must
    not wait on either — inline, an unreachable daemon would cost the agent more
    than the latency this removes. The worker is a daemon thread, so a stdio
    server still exits the moment its harness closes the pipe.

    Fires on every successful call, reads included. The poke asserts nothing, so
    a spurious one costs the daemon a single signature read it was going to make
    within the next couple of seconds anyway, and the loops' floor bounds how
    often even a storm of them can land.
    """
    global _POKE_QUEUE
    try:
        with _POKE_QUEUE_LOCK:
            if _POKE_QUEUE is None:
                _POKE_QUEUE = queue.Queue(maxsize=1)
                threading.Thread(
                    target=_poke_worker,
                    args=(_POKE_QUEUE,),
                    name="openphysics-mcp-poke",
                    daemon=True,
                ).start()
            pending = _POKE_QUEUE
        pending.put_nowait(str(backend.paths.root))
    except queue.Full:
        return
    except Exception:
        return


def _prewarm_kernel_pools(backend: BackendService) -> None:
    """Start any always-on CAS kernel pool on this server's event loop.

    Kernels belong to the process that serves evaluations, which is this one:
    ``cap.*.evaluate`` runs the kernel here, and the daemon (which builds its
    own capability registry for readiness) never evaluates. The trigger is a
    tool call rather than server construction because the pool's kernels are
    claimed from the loop they were started on, and that loop does not exist
    until FastMCP runs. Each capability accepts the call once per process and
    is a no-op unless its pool is enabled and always-on, so this stays a
    dictionary walk after the first tool call.

    Scheduling only — the spawns run in the background and the call this rode
    in on is not held for them."""
    try:
        capabilities = backend.capabilities.list()
    except Exception:
        return
    for capability in capabilities:
        prewarm = getattr(capability, "prewarm_kernel_pool", None)
        if not callable(prewarm):
            continue
        try:
            prewarm()
        except Exception:
            continue


def _prewarm_readiness(backend: BackendService) -> None:
    """Start this process's readiness computation as the server comes up.

    ``comm.get_brief`` and ``workflow.get_status`` serve a cached envelope, and
    the first agent-facing read of a fresh process finds that cache cold and
    computes inline — the capability probes (subprocess spawns, HTTP
    reachability behind multi-second timeouts) land on the agent's first tool
    call. Starting the same computation here moves it into the window between
    the server binding and the agent's first call.

    Scheduling only: the work runs on the service's own refresh thread, under the
    latch that already keeps one refresh in flight, and a project whose cache is
    warm is left alone."""
    try:
        backend.prewarm_readiness()
    except Exception:
        return


def _resolve_harness_version(backend: BackendService) -> None:
    """Resolve the installed harness version on a background thread.

    The service is built before the server listens, and the provider it builds
    reads the version memo, which a fresh process holds nothing in. Resolving
    here — OpenCode's ``--version``, under the probe's 5 s bound — keeps the
    spawn off the ``initialize`` handshake; the provider accessor replaces an
    instance built before the memo was warm at its next access."""

    def resolve() -> None:
        try:
            backend.provider.resolve_harness_version(backend.paths.root)
        except Exception:
            return

    try:
        threading.Thread(
            target=resolve, name="openphysics-harness-version", daemon=True
        ).start()
    except Exception:
        return


def _refuse_another_schema_version(backend: BackendService, tool_id: str) -> None:
    """Refuse a tool call on a database stamped at another schema version.

    The server's queries are written for its own schema: on any other stamp a
    read fails on a missing table or column. The stamp is read on every call
    (:func:`stamped_schema_version`), so the server serves again once the
    database is updated, and the first such read after a lower stamp refreshes
    the readiness result and forgets the server's attempt
    (:func:`._schema_migration.forget_the_attempt`). An existing database needs
    a readable stamp. A missing database or a backend whose paths name none
    can still serve tools for those contexts. Each pair of versions is logged once. For a stamp below
    this build's the refusal's sentence is the one for what the server knows
    (:func:`._schema_migration.lower_stamp_situation`), and
    :func:`._schema_migration.start_schema_migration` is called, which waits
    for nothing; what either raises changes nothing of the refusal."""
    db_path = getattr(getattr(backend, "paths", None), "db_path", None)
    if db_path is None:
        return
    stamped = stamped_schema_version(db_path)
    if stamped is None and database_is_missing(db_path):
        return
    if stamped == SCHEMA_VERSION:
        try:
            _schema_migration.forget_the_attempt(backend)
        except Exception:
            pass
        return
    try:
        backend.logger.degraded(
            "warning",
            "store",
            "schema_version_mismatch",
            "Refused a tool call: the database's schema version is not this server's.",
            context={
                "path": str(db_path),
                "operation": "tool_call",
                "tool_id": tool_id,
                "schema_version": stamped,
                "expected_schema_version": SCHEMA_VERSION,
            },
            dedupe_key={
                "event": "schema_version_mismatch",
                "schema_version": stamped,
                "expected_schema_version": SCHEMA_VERSION,
            },
        )
    except Exception:
        pass
    if stamped is None or stamped <= 0:
        raise SchemaVersionMismatchError(stamped, SCHEMA_VERSION)
    if not _schema_migration.is_lower(stamped):
        raise SchemaVersionMismatchError(stamped, SCHEMA_VERSION)
    try:
        situation = _schema_migration.lower_stamp_situation(backend)
    except Exception:
        situation = SchemaVersionMismatchError.UPDATING
    try:
        _schema_migration.start_schema_migration(backend)
    except Exception:
        pass
    raise SchemaVersionMismatchError(stamped, SCHEMA_VERSION, situation)


def _wrap_for_fastmcp(
    metadata: ToolMetadata, handler: Handler, backend: BackendService
) -> Callable[..., Any]:
    """Build the FastMCP-facing closure.

    FastMCP introspects ``handler.__signature__`` for the user-facing
    parameter list; the wrapper exposes the metadata-declared signature
    (no ``backend`` parameter) and the tool's docstring.

    FastMCP runs a single event loop and awaits coroutine handlers; a plain
    sync handler would be called inline on that loop. A store-writing handler
    (``graph.*`` / ``target.*`` / ``comm.*``) blocks on ``BEGIN IMMEDIATE`` with
    ``busy_timeout`` (up to 5s), which inline freezes pings, cancellations, and
    every concurrent tool. So both kinds of handler are wrapped ``async def``: a
    capability-backed coroutine (e.g. ``lit.*``) is awaited directly; a sync
    handler is run via :func:`asyncio.to_thread`, keeping the loop free while it
    blocks, which previously froze capability calls on the event loop.
    FastMCP picks the path with :func:`inspect.iscoroutinefunction` (it reads
    code flags, not the patched ``__signature__``), so the wrapper must be a
    genuine ``async def``. Each store call opens its own SQLite connection
    (``_connect``), so running it off the loop thread is safe.
    """

    def _begin() -> float:
        if not backend.initialized():
            raise ProjectNotInitializedError(
                "OpenPhysics project not initialized. "
                "Open this folder in VSCode and run 'Initialize OpenPhysics'."
            )
        _refuse_another_schema_version(backend, metadata.tool_id)
        return time.perf_counter()

    # Audit the MCP boundary the same way BackendService._dispatch audits the
    # daemon boundary: MCP handlers call backend components directly (not via
    # _dispatch), so without this the agent's whole workflow leaves no
    # tool_call trail in openphysics.jsonl.
    def _finish(started: float, ok: bool, error_type: str | None, kwargs: dict[str, Any]) -> None:
        duration_ms = int((time.perf_counter() - started) * 1000)
        backend.log_tool_call(
            "mcp",
            metadata.tool_id,
            duration_ms,
            ok,
            error_type=error_type,
            subagent_session_id=kwargs.get("subagent_session_id"),
        )
        if ok:
            _poke_daemon(backend)

    if inspect.iscoroutinefunction(handler):

        async def fastmcp_handler(*args: Any, **kwargs: Any) -> Any:
            started = _begin()
            _prewarm_kernel_pools(backend)
            ok = True
            error_type: str | None = None
            try:
                return _bound_output_size(await handler(backend, *args, **kwargs))
            except BaseException as exc:
                ok = False
                error_type = type(exc).__name__
                raise
            finally:
                _finish(started, ok, error_type, kwargs)

    else:

        async def fastmcp_handler(*args: Any, **kwargs: Any) -> Any:
            started = _begin()
            _prewarm_kernel_pools(backend)
            ok = True
            error_type: str | None = None
            try:
                return _bound_output_size(
                    await asyncio.to_thread(handler, backend, *args, **kwargs)
                )
            except BaseException as exc:
                ok = False
                error_type = type(exc).__name__
                raise
            finally:
                _finish(started, ok, error_type, kwargs)

    safe_name = metadata.tool_id.replace(".", "_")
    fastmcp_handler.__name__ = safe_name
    fastmcp_handler.__qualname__ = safe_name
    fastmcp_handler.__doc__ = metadata.description or f"OpenPhysics MCP tool: {metadata.tool_id}."
    fastmcp_handler.__signature__ = metadata.signature  # type: ignore[attr-defined]
    return fastmcp_handler


def create_mcp_server(
    project_root: str | Path | None = None,
    *,
    service: BackendService | None = None,
    mcp_factory: Callable[..., Any] | None = None,
) -> Any:
    """Construct the FastMCP server, register every enabled tool, and return it,
    with the registered tool ids, sorted, recorded on it
    (:data:`_TOOL_IDS_ATTRIBUTE`) for the startup handshake."""

    backend = service or BackendService(project_root, process="mcp")

    @asynccontextmanager
    async def lifespan(_server):
        _wolfram_runtime.start_sweep(backend.paths.wolfram_runtime_dir)
        yield {}

    if mcp_factory is None:
        server = _import_fastmcp()("openphysics", lifespan=lifespan)
    else:
        server = mcp_factory("openphysics")
    registry = build_registry()
    registered: list[str] = []
    for metadata, handler in _enabled_tools(registry, backend):
        registered.append(metadata.tool_id)
        wrapped = _wrap_for_fastmcp(metadata, handler, backend)
        register = getattr(server, "tool", None)
        if callable(register):
            # Unstructured replies only: every handler returns one string, and
            # FastMCP's default auto-declares an ``outputSchema`` for ``-> str``
            # and then ships the same text twice (``content`` and
            # ``structuredContent``). Harnesses that expose the whole result
            # object to the agent (Codex Code Mode) put both copies in context.
            server.tool(
                name=metadata.tool_id,
                description=metadata.description,
                structured_output=False,
            )(wrapped)
        else:
            server.register(metadata.tool_id, wrapped)
    try:
        setattr(server, _TOOL_IDS_ATTRIBUTE, sorted(registered))
    except (AttributeError, TypeError):
        pass
    return server


#: The attribute :func:`create_mcp_server` records the registered tool ids on.
_TOOL_IDS_ATTRIBUTE = "_openphysics_tool_ids"

#: The tool ids the server :func:`main` built registered, read from it before
#: the handshake starts; ``None`` where the server recorded none.
_REGISTERED_TOOL_IDS: list[str] | None = None


def _registered_tool_ids(backend: BackendService) -> list[str]:
    """Return the tool ids this server registers under the current config."""
    return sorted(
        metadata.tool_id
        for metadata, _ in _enabled_tools(build_registry(), backend)
    )


def _post_startup_handshake(backend: BackendService) -> None:
    """POST the one-shot startup handshake to the daemon.

    Carries the server's start time + registered tool list so the daemon can
    detect a capability toggle that left the running tool list stale: the ids
    the server's build registered (:data:`_REGISTERED_TOOL_IDS`), or, where
    the server recorded none, the ids computed from the current config.
    Reuses the hooks daemon-discovery plumbing (lock-file port + bearer token +
    ``/health`` identity check). Best-effort — ``post_to_daemon`` swallows every
    failure. :func:`main` runs it on a daemon thread of its own, so neither
    the discovery nor the request delays the server's start."""
    from ..common import utc_now
    from ..hooks._post import post_to_daemon

    try:
        tools = _REGISTERED_TOOL_IDS
        if tools is None:
            tools = _registered_tool_ids(backend)
        post_to_daemon(
            "/mcp/handshake",
            {"started_at": utc_now(), "tools": list(tools)},
            cwd_hint=str(backend.paths.root),
        )
    except Exception:
        return


def _start_startup_handshake(backend: BackendService) -> None:
    """Run :func:`_post_startup_handshake` on a daemon thread."""
    try:
        threading.Thread(
            target=_post_startup_handshake,
            args=(backend,),
            name="openphysics-mcp-handshake",
            daemon=True,
        ).start()
    except Exception:
        return


#: Seconds between the parent watchdog's comparisons of the parent process id.
_PARENT_POLL_SECONDS = 1.0

# OS-TEST(windows): Windows does not re-parent an orphan, so ``os.getppid()``
# keeps returning a dead parent's id and the watchdog could never fire; the
# stdin end-of-file exit is the only one there (os-compat/windows-checklist.md).
_PARENT_WATCHDOG_SUPPORTED = sys.platform != "win32"

#: Seconds from the start of an exit to the deadline that ends the process
#: whatever the exit is still doing.
_EXIT_DEADLINE_S = 3.0

#: The claim on the exit. Taken without waiting and never released: the thread
#: that takes it ends the process.
_EXIT_LOCK = threading.Lock()
#: The thread that holds the claim, or ``None`` before an exit has begun.
_EXIT_CLAIM_THREAD: int | None = None
#: The deadline armed by the claim.
_EXIT_DEADLINE: threading.Timer | None = None
#: The backend the signal route writes its line through, set by :func:`main`
#: once it has built one.
_EXIT_BACKEND: BackendService | None = None


def _begin_exit(status: int) -> bool:
    """Claim the exit, arm its deadline and stop the compute children.

    Every way the server ends calls this first, before anything that can
    block: the project log's line can wait on the log's lock and then on a
    stderr pipe nobody reads, and so can a crash's traceback. The claim is
    :data:`_EXIT_LOCK`, taken without waiting; the deadline is a daemon timer
    that ends the process with ``status`` after :data:`_EXIT_DEADLINE_S`, so
    everything the exit does afterwards is bounded; the sweep stops the
    Mathematica and Maple kernels this process started for evaluations and
    for its kernel pools. Where the deadline cannot be armed, the sweep is
    made and the process leaves at once with ``status``.

    Returns whether the calling thread holds the claim: ``True`` for the thread
    that takes it, and again for that thread on a later call, which does
    nothing; ``False`` for any other thread once the claim is taken."""
    global _EXIT_CLAIM_THREAD, _EXIT_DEADLINE
    caller = threading.get_ident()
    if _EXIT_CLAIM_THREAD == caller:
        return True
    if not _EXIT_LOCK.acquire(blocking=False):
        return False
    _EXIT_CLAIM_THREAD = caller
    try:
        deadline = threading.Timer(_EXIT_DEADLINE_S, os._exit, args=(status,))
        deadline.daemon = True
        deadline.start()
        _EXIT_DEADLINE = deadline
    except BaseException:
        # Nothing would bound what follows: stop the children and leave now,
        # without the line.
        _stop_compute_children()
        os._exit(status)
    _stop_compute_children()
    return True


def _stop_compute_children() -> None:
    """Stop the process trees of the compute kernels this process started for
    evaluations and for its kernel pools."""
    try:
        _compute_children.stop_all()
    except BaseException:
        return


def _wait_for_the_exit() -> NoReturn:
    """Hold a thread that lost the claim until the exit that holds it ends the
    process."""
    while True:
        time.sleep(60)


def _exit_process(status: int) -> NoReturn:
    """End the server process now, without waiting on non-daemon threads.

    A normal interpreter exit joins every non-daemon thread before it runs the
    exit hooks, so a non-daemon thread still running when the session ends (an
    AnyIO worker thread, for one) holds a process that no client is attached to.
    This runs the exit hooks itself — ``logging.shutdown`` and the CAS kernel
    pools' kill of their idle kernels are among them — flushes the standard
    streams, and leaves through :func:`os._exit`, all inside the deadline
    :func:`_begin_exit` armed. Every thread that goes past the first line
    holds the claim, so :func:`_begin_exit` has already stopped the compute
    children and closed their registry: a thread that does not hold the claim
    begins the exit here, and where another thread holds it, this one waits
    until the process is gone."""
    if not _begin_exit(status):
        _wait_for_the_exit()
    try:
        atexit._run_exitfuncs()
    except BaseException:
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except BaseException:
            pass
    os._exit(status)


def _log_self_exit(
    backend: BackendService,
    reason: str,
    exc: BaseException | None = None,
    context: Mapping[str, Any] | None = None,
) -> None:
    """Record, in the project log, that the server is ending its own process.

    ``reason`` is ``stdin_eof``, ``parent_gone``, ``signal`` or ``exception``;
    ``context`` carries further keys for the line. ``backend_version`` is the
    version the process is running, and ``installed_backend_version`` is added
    where the installed distribution has since become another. An uninitialized project
    gets no line: the server never creates ``.openphysics/``. Best-effort, like
    every log write."""
    try:
        if not backend.initialized():
            return
        running = backend_version()
        line_context: dict[str, Any] = {
            "pid": os.getpid(),
            "backend_version": running,
            "reason": reason,
        }
        installed = installed_backend_version()
        if installed != running:
            line_context["installed_backend_version"] = installed
        if context:
            line_context.update(context)
        if exc is not None:
            line_context["exception_type"] = type(exc).__name__
            line_context["exception"] = str(exc)[:200]
        backend.logger.info(
            "mcp",
            "mcp_server_stopped",
            f"OpenPhysics MCP server ending its process ({reason}).",
            context=line_context,
        )
    except Exception:
        return


def _install_exit_signal_handlers() -> None:
    """End the process on SIGTERM and, where the platform has it, SIGHUP.

    Without a handler either signal ends the process with no exit hook run,
    and a kernel an evaluation is using outlives the server. A signal whose
    disposition is ``SIG_IGN`` here keeps it: whoever started the process
    asked for it to be ignored."""
    # OS-TEST(windows): a harness ends a server there with TerminateProcess,
    # which delivers no signal and runs no handler, and there is no SIGHUP; the
    # exits that stop the kernels there are end-of-file and a crash
    # (os-compat/windows-checklist.md, "MCP server exit").
    # OS-TEST(macos): the handler runs on the main thread, the event loop's;
    # that it runs within milliseconds on an idle loop and that the sweep then
    # takes each kernel's tree is pinned on Linux only
    # (os-compat/macos-checklist.md, "MCP server exit").
    for name in ("SIGTERM", "SIGHUP"):
        signum = getattr(signal, name, None)
        if signum is None:
            continue
        try:
            if signal.getsignal(signum) == signal.SIG_IGN:
                continue
            signal.signal(signum, _on_exit_signal)
        except (OSError, RuntimeError, ValueError):
            continue


def _on_exit_signal(signum: int, frame: Any) -> None:
    """The signal handler: start the signal's exit on a thread of its own and
    return.

    A handler runs on the main thread, between two bytecodes of whatever that
    thread was doing, which may be holding a lock the exit needs (the
    registry's, the claim, a lock inside the threading module) or writing to a
    pipe nobody reads. So it does no work there: it starts a bare thread, which
    takes no lock of the threading module, and returns. Where no thread can be
    started, the process leaves at once with the signal's status."""
    try:
        _thread.start_new_thread(_exit_on_signal, (signum,))
    except BaseException:
        os._exit(128 + signum)


def _exit_on_signal(signum: int) -> None:
    """The signal's exit, on its own thread: the same ending as every route,
    with status 128 plus the signal's number. A thread that finds the exit
    already claimed, by an earlier signal or another route, ends. Before
    :func:`main` has built the backend there is no line to write."""
    status = 128 + signum
    if not _begin_exit(status):
        return
    backend = _EXIT_BACKEND
    if backend is not None:
        try:
            name = signal.Signals(signum).name
        except ValueError:
            name = str(signum)
        _log_self_exit(backend, "signal", context={"signal": name})
    _exit_process(status)


def _watch_parent(
    parent_pid: int, backend: BackendService, getppid: Callable[[], int] = os.getppid
) -> None:
    """Exit the process once its immediate parent is gone.

    The parent is gone when the process's parent id stops being ``parent_pid``:
    a POSIX system re-parents an orphan to init or a subreaper. A spawner that
    dies while something else still holds the write end of this server's stdin
    never delivers end-of-file, so this poll is what ends the server then. The
    watch is on the immediate parent: a launcher that starts the server and
    exits while a client holds the pipes ends the server too. The known
    spawners — the harnesses, through the adapters' MCP launch commands — start
    it directly."""
    while True:
        time.sleep(_PARENT_POLL_SECONDS)
        if getppid() != parent_pid:
            if not _begin_exit(0):
                _wait_for_the_exit()
            _log_self_exit(backend, "parent_gone")
            _exit_process(0)


def _start_parent_watchdog(parent_pid: int, backend: BackendService) -> None:
    """Start :func:`_watch_parent` on a daemon thread, where the OS re-parents
    an orphan."""
    if not _PARENT_WATCHDOG_SUPPORTED:
        return
    threading.Thread(
        target=_watch_parent,
        args=(parent_pid, backend),
        name="openphysics-mcp-parent-watchdog",
        daemon=True,
    ).start()


def main(argv: list[str] | None = None) -> int:
    """Serve the MCP tools over stdio until the client closes the session.

    Returns ``0`` once ``server.run()`` returns, which is when stdin reaches
    end-of-file. The watchdog started once the backend exists ends the process
    if the parent recorded at import (:data:`_PARENT_PID_AT_IMPORT`) dies. Run
    as a module, the process then leaves through :func:`_exit_process`; the
    project log gets one ``mcp_server_stopped`` line naming why, written once
    the route has claimed the exit (:func:`_begin_exit`)."""
    global _EXIT_BACKEND, _REGISTERED_TOOL_IDS
    parser = argparse.ArgumentParser(
        description="Run the OpenPhysics MCP server over stdio.",
    )
    parser.add_argument(
        "--project-root",
        help="Workspace root containing the OpenPhysics project.",
    )
    args = parser.parse_args(argv)
    backend = BackendService(args.project_root, process="mcp")
    _EXIT_BACKEND = backend
    _start_parent_watchdog(_PARENT_PID_AT_IMPORT, backend)
    try:
        server = create_mcp_server(service=backend)
        _REGISTERED_TOOL_IDS = getattr(server, _TOOL_IDS_ATTRIBUTE, None)
        _start_startup_handshake(backend)
        _resolve_harness_version(backend)
        _schema_migration.note_schema_stamp(backend)
        _prewarm_readiness(backend)
        server.run()
    except BaseException as exc:
        if not _begin_exit(_crash_status(exc)):
            _wait_for_the_exit()
        _log_self_exit(backend, "exception", exc)
        raise
    if not _begin_exit(0):
        _wait_for_the_exit()
    _log_self_exit(backend, "stdin_eof")
    return 0


def _crash_status(exc: BaseException) -> int:
    """The status the process ends with when ``exc`` leaves :func:`main`: a
    ``SystemExit`` keeps the status the interpreter gives it, anything else
    is ``1``."""
    if isinstance(exc, SystemExit):
        if exc.code is None:
            return 0
        if isinstance(exc.code, int):
            return exc.code
    return 1


def _run_as_process() -> NoReturn:
    """The module entry point: :func:`main`, then :func:`_exit_process`.

    The stdio session is over once ``main`` returns or raises, so no client is
    left to serve. A usage error from the argument parser exits the ordinary
    way; it is raised before any thread starts. A crash claims the exit before
    its traceback is printed, where :func:`main` has not claimed it already, so
    a stderr pipe nobody reads holds the process no longer than the deadline.
    The traceback is best-effort: stderr may be a broken pipe by then. The
    signal handlers are installed first, so a signal at any point after ends
    the process the same way."""
    _install_exit_signal_handlers()
    try:
        status = main()
    except SystemExit:
        raise
    except BaseException:
        if not _begin_exit(1):
            _wait_for_the_exit()
        try:
            traceback.print_exc()
        except BaseException:
            pass
        _exit_process(1)
    _exit_process(status)


if __name__ == "__main__":
    _run_as_process()
