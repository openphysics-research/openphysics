"""Shared daemon transport for the headless CLI.

Every project-mode CLI command reaches a running daemon over localhost HTTP —
the same surface the VSCode extension drives — rather than calling
``BackendService`` in-process. This keeps one model with the extension and
inherits the daemon's post-write responsibilities (recompose, reconcile, payload
shaping).

This module owns daemon resolution (lockfile → health-check → transient-spawn
fallback) and the generic request helper that Layer 1 (``openphysics call``) and
the Layer-2 subcommands share.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import shlex
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from .daemon_runtime import (
    ENGINE_THIS,
    READY_PREFIX,
    EngineDecision,
    EngineLookup,
    decide_engine_start,
    engine_base_url,
    engine_opener,
    look_up_engine,
)
from .project import ProjectPaths

#: The socket timeout and whole-request deadline for the engine lookup.
LOOKUP_TIMEOUT_SECONDS = 10.0

# How long to wait for a freshly-spawned daemon to print its ready line before
# giving up (it binds a port, then prints — a bind that never prints would
# otherwise hang the read).
READY_TIMEOUT_SECONDS = 30.0
_REDIRECT_DETAIL_BYTES = 64 * 1024


class DaemonUnavailableError(RuntimeError):
    """No daemon could be resolved or spawned for the project root."""


class DaemonHTTPError(RuntimeError):
    """The daemon answered with a non-2xx status."""

    def __init__(self, status: int, detail: Any) -> None:
        self.status = status
        self.detail = detail
        super().__init__(f"daemon returned HTTP {status}: {detail}")


@dataclass
class DaemonEndpoint:
    host: str
    port: int
    project_root: Path
    token: str | None = None

    @property
    def base_url(self) -> str:
        return engine_base_url(self.host, self.port)


def _endpoint_from_lock(project_root: Path) -> DaemonEndpoint | None:
    """Resolve a live daemon from ``.openphysics/daemon.json`` if healthy.

    A SIGKILL/OOM'd daemon leaves its lock behind, and daemons bind ephemeral
    ports, so a later daemon for a *different* project can bind the recorded
    port. The lookup supplies the numeric address and port that answered
    ``/health`` for this project.
    """
    found = look_up_engine(
        ProjectPaths(project_root),
        timeout=LOOKUP_TIMEOUT_SECONDS,
        deadline=LOOKUP_TIMEOUT_SECONDS,
    )
    return _matching_endpoint(found, project_root)


def _matching_endpoint(found: EngineLookup, project_root: Path) -> DaemonEndpoint | None:
    if found.outcome != ENGINE_THIS or found.record is None or found.peer is None:
        return None
    host, port = found.peer
    token = found.record.get("token")
    return DaemonEndpoint(
        host=host,
        port=port,
        project_root=project_root.resolve(),
        token=token if isinstance(token, str) else None,
    )


def _shell_root(root: Path) -> str:
    if os.name == "nt":
        return "'" + str(root).replace("'", "''") + "'"
    return shlex.quote(str(root))


def _start_refusal(paths: ProjectPaths, decision: EngineDecision) -> str:
    record = decision.lookup.record or {}
    labels = [f"{label} {record[key]}" for key, label in (("pid", "PID"), ("port", "port"))
              if type(record.get(key)) is int]
    which = f" ({', '.join(labels)})" if labels else ""
    if decision.action == "unreadable":
        return (f"OpenPhysics could not read {paths.daemon_path}{which} ({decision.detail}). "
                "Check which process serves this project before stopping it.")
    if decision.action == "uninspectable":
        return (f"OpenPhysics could not verify the {decision.detail} of the recorded process{which}. "
                "Check which process serves this project before stopping it.")
    if decision.action == "off_loopback":
        return (f"The engine record{which} names host {record.get('host')!r}. "
                "OpenPhysics sent no request there. Check which process serves this project "
                "on that host. If you own it, stop it where it runs, then try again.")
    if decision.action == "changed":
        return f"The engine record changed during the check{which}. Try again."

    # These cases have a verified process but no usable shutdown endpoint.
    manual = ("If you own the recorded process, check that it serves this project "
              "before ending it. Once it stops, try again.")
    if decision.action == "other":
        return f"Another project answered at the recorded engine's port{which}. {manual}"
    if decision.action == "no_port":
        return f"The engine record{which} has no usable port. {manual}"
    if decision.action == "invalid_host":
        return f"The engine record{which} has an invalid host {record.get('host')!r}. {manual}"
    if decision.action == "stopping_changed":
        return f"The engine{which} is still running after its record changed. {manual}"

    run = "In PowerShell, run" if os.name == "nt" else "Run"
    recovery = (f"{run} `openphysics daemon stop --project-root {_shell_root(paths.root)}`. "
                "If that fails and you own the process, check that it serves this project "
                "before ending it. Once it stops, try again.")
    if decision.action == "stopping":
        return (f"This project's engine{which} refused the connection and may be shutting down. "
                f"Try again in a moment. {recovery}")
    assert decision.action == "unresponsive"
    return f"The recorded engine{which} did not answer for this project. {recovery}"


def engine_for_start(root: Path, *, replace: bool, wait_for_exit: bool = True) -> DaemonEndpoint | None:
    paths = ProjectPaths(root.resolve())
    decision = decide_engine_start(paths, budget=LOOKUP_TIMEOUT_SECONDS, replace=replace,
                                   wait_for_exit=wait_for_exit)
    if decision.action == "attach":
        endpoint = _matching_endpoint(decision.lookup, paths.root)
        assert endpoint is not None
        return endpoint
    if decision.action != "start":
        raise DaemonUnavailableError(_start_refusal(paths, decision))
    return None


def _spawn_transient_daemon(project_root: Path) -> tuple[DaemonEndpoint, subprocess.Popen[str]]:
    """Spawn a short-lived daemon and parse its ready line.

    Mirrors ``cli._drive_init_via_daemon``: the daemon prints one
    ``OPENPHYSICS_DAEMON_READY {…}`` line on stdout once it has bound a port. A
    short idle timeout means the process exits on its own if the caller is
    interrupted before the explicit shutdown.
    """
    process = subprocess.Popen(
        [
            sys.executable,
            "-P",
            "-m",
            "openphysics.daemon",
            "--project-root",
            str(project_root),
            "--port",
            "0",
            "--idle-timeout-seconds",
            "60",
            "--log-level",
            "warning",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert process.stdout is not None
    # Bound the wait for the ready line: if the daemon binds but never prints it,
    # a watchdog kills the process so the read loop hits EOF instead of hanging.
    watchdog = threading.Timer(READY_TIMEOUT_SECONDS, lambda: _terminate(process))
    watchdog.start()
    try:
        for raw_line in process.stdout:
            line = raw_line.rstrip("\n")
            if line.startswith(READY_PREFIX):
                # Cancel the watchdog *before* anything else on the success path,
                # so a timer firing at ~READY_TIMEOUT cannot kill a healthy daemon.
                watchdog.cancel()
                ready = json.loads(line[len(READY_PREFIX):])
                ready_token = ready.get("token")
                endpoint = DaemonEndpoint(
                    host=ready.get("host", "127.0.0.1"),
                    port=int(ready["port"]),
                    project_root=project_root.resolve(),
                    token=ready_token if isinstance(ready_token, str) else None,
                )
                # Drain stdout/stderr in the background so the daemon never blocks
                # on a full pipe during a long-lived command (e.g. `--watch`).
                _drain_pipes(process)
                return endpoint, process
            if process.poll() is not None:
                break
    finally:
        watchdog.cancel()
    stderr_text = process.stderr.read() if process.stderr is not None else ""
    _terminate(process)
    raise DaemonUnavailableError(
        "Daemon did not report ready before exit.\n" + (stderr_text or "")
    )


def _drain_pipes(process: subprocess.Popen[str]) -> None:
    """Consume the child's stdout/stderr on daemon threads to avoid a pipe block."""

    def _drain(stream: Any) -> None:
        with contextlib.suppress(Exception):
            for _ in stream:
                pass

    for stream in (process.stdout, process.stderr):
        if stream is not None:
            threading.Thread(target=_drain, args=(stream,), daemon=True).start()


def _terminate(process: subprocess.Popen[str]) -> None:
    with contextlib.suppress(Exception):
        process.terminate()
    try:
        process.wait(timeout=3.0)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(Exception):
            process.kill()


@contextlib.contextmanager
def daemon_endpoint(
    project_root: str | Path, *, allow_spawn: bool = True
) -> Iterator[DaemonEndpoint]:
    """Yield a live daemon endpoint for ``project_root``.

    Resolution order: a healthy daemon recorded in the lockfile, else (when
    ``allow_spawn``) a transient daemon spawned for the duration of the
    ``with`` block and shut down on exit. A transient daemon is shut down via
    ``POST /admin/shutdown`` so its lockfile and ``.tmp`` are cleaned.
    """
    root = Path(project_root).resolve()
    existing = engine_for_start(root, replace=False, wait_for_exit=allow_spawn)
    if existing is not None:
        yield existing
        return
    if not allow_spawn:
        raise DaemonUnavailableError(
            f"No running daemon for {root}. Start one with "
            f"`openphysics daemon --project-root {_shell_root(root)}`."
        )
    endpoint, process = _spawn_transient_daemon(root)
    # Credential refresh mutates the yielded endpoint. Preserve the daemon we
    # actually spawned so cleanup can never send /admin/shutdown to a replacement
    # daemon that took over the lock while the command was running.
    owned_endpoint = DaemonEndpoint(
        host=endpoint.host,
        port=endpoint.port,
        project_root=endpoint.project_root,
        token=endpoint.token,
    )
    try:
        yield endpoint
    finally:
        # Always reap the child, even if the graceful-shutdown POST is interrupted
        # (a second Ctrl-C raises KeyboardInterrupt — a BaseException — mid-POST).
        try:
            with contextlib.suppress(Exception):
                shutdown_headers = {"Content-Type": "application/json"}
                if owned_endpoint.token:
                    shutdown_headers["Authorization"] = (
                        f"Bearer {owned_endpoint.token}"
                    )
                engine_opener().open(
                    urllib.request.Request(
                        f"{owned_endpoint.base_url}/admin/shutdown",
                        data=b"{}",
                        headers=shutdown_headers,
                        method="POST",
                    ),
                    timeout=2.0,
                ).read()
        finally:
            _terminate(process)


def resolve_project_root(args: Any, group_dest: str) -> str:
    """Resolve a command's project root from either ``--project-root`` position.

    Prefers the command's own ``--project-root`` (post-subcommand) when supplied;
    else the top-level ``--project-root`` (pre-subcommand); else ``.``. The
    per-command flag defaults to ``None`` (not ``"."``), so an explicit
    ``--project-root .`` is honored as a deliberate choice and a global flag
    placed before the subcommand is never silently ignored.
    """
    group_value = getattr(args, group_dest, None)
    if group_value is not None:
        return group_value
    return getattr(args, "project_root", None) or "."


def render_result(
    result: Any, *, formatter: Any | None = None, as_json: bool = False
) -> int:
    """Print a daemon result and return the process exit code.

    Renders through ``formatter`` (else indented JSON), flushes, and returns ``1``
    when the result is a domain rejection — an ``{ok: false, errors}`` envelope
    some write endpoints return at HTTP 200 — so scripts can branch on the exit
    code uniformly across command groups. Returns ``0`` otherwise.
    """
    if as_json or formatter is None:
        json.dump(result, sys.stdout, indent=2, sort_keys=True, default=str)
        print()
    else:
        print(formatter(result))
    sys.stdout.flush()
    if isinstance(result, dict) and result.get("ok") is False:
        return 1
    return 0


def stream_events(
    endpoint: DaemonEndpoint, *, timeout: float = 3600.0
) -> Iterator[str]:
    """Yield SSE event names from the daemon ``/events`` stream.

    Minimal text/event-stream reader: yields each frame's ``event:`` name (the
    invalidation hint). Payloads are not parsed — the caller re-fetches the
    authoritative read on the relevant event, mirroring the extension. On a
    dropped connection or a 401 it re-reads the identity-checked daemon lock
    and reconnects (daemon takeover / token rotation), so it blocks until the
    lock stops resolving to a live matching daemon or ``timeout``.
    """
    retried_unauthorized = False
    while True:
        events_request = urllib.request.Request(f"{endpoint.base_url}/events")
        if endpoint.token:
            events_request.add_header("Authorization", f"Bearer {endpoint.token}")
        try:
            with engine_opener().open(events_request, timeout=timeout) as response:
                retried_unauthorized = False
                for raw in response:
                    line = raw.decode("utf-8", errors="replace").rstrip("\n")
                    if line.startswith("event:"):
                        yield line[len("event:"):].strip()
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and not retried_unauthorized:
                _refresh_endpoint(endpoint)
                retried_unauthorized = True
                continue
            raise _daemon_http_error(exc) from exc

        # A clean EOF is expected during daemon takeover. Re-read the lock and
        # identity-check /health before reconnecting the long-lived watch.
        _refresh_endpoint(endpoint)


def request(
    endpoint: DaemonEndpoint,
    method: str,
    path: str,
    *,
    body: Any | None = None,
    query: dict[str, Any] | None = None,
    timeout: float = 30.0,
) -> Any:
    """Perform one daemon HTTP call and return the parsed JSON response.

    Raises :class:`DaemonHTTPError` on a non-2xx status, surfacing FastAPI's
    ``{"detail": …}`` body when present.
    """
    try:
        return _request_once(
            endpoint, method, path, body=body, query=query, timeout=timeout
        )
    except DaemonHTTPError as exc:
        if exc.status != 401:
            raise
    _refresh_endpoint(endpoint)
    # Exactly one replay. Authentication middleware rejects the stale-token
    # request before dispatch, so retrying a write cannot duplicate a mutation.
    return _request_once(endpoint, method, path, body=body, query=query, timeout=timeout)


def _refresh_endpoint(endpoint: DaemonEndpoint) -> None:
    """Refresh ``endpoint`` in place from an identity-checked daemon lock."""
    fresh = _endpoint_from_lock(endpoint.project_root)
    if fresh is None:
        raise DaemonUnavailableError(
            "Daemon credentials could not be refreshed from a live, matching lock."
        )
    if not fresh.token:
        raise DaemonUnavailableError("Daemon lock is missing its bearer token.")
    endpoint.host = fresh.host
    endpoint.port = fresh.port
    endpoint.token = fresh.token


def _request_once(
    endpoint: DaemonEndpoint,
    method: str,
    path: str,
    *,
    body: Any | None,
    query: dict[str, Any] | None,
    timeout: float,
) -> Any:
    url = f"{endpoint.base_url}{path if path.startswith('/') else '/' + path}"
    if query:
        url = f"{url}?{urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})}"
    data = None
    headers: dict[str, str] = {}
    if endpoint.token:
        headers["Authorization"] = f"Bearer {endpoint.token}"
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    http_request = urllib.request.Request(
        url, data=data, headers=headers, method=method.upper()
    )
    try:
        with engine_opener().open(http_request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise _daemon_http_error(exc) from exc
    return json.loads(raw) if raw else None


def http_redirect_detail(exc: urllib.error.HTTPError) -> str | None:
    if not 300 <= exc.code < 400 or exc.code == 304:
        return None
    location = exc.headers.get("Location") if exc.headers is not None else None
    payload = None
    with contextlib.suppress(OSError, ValueError, RecursionError, http.client.HTTPException):
        body = exc.read(_REDIRECT_DETAIL_BYTES + 1)
        if len(body) <= _REDIRECT_DETAIL_BYTES:
            payload = json.loads(body)
    detail = payload.get("detail") if isinstance(payload, dict) else None
    destination = f"the engine points to {location}" if location else "the engine points nowhere"
    message = destination if detail is None or detail == "" else f"{destination} ({detail})"
    return "".join(char if char.isprintable() else repr(char)[1:-1] for char in message)


def _daemon_http_error(exc: urllib.error.HTTPError) -> DaemonHTTPError:
    with exc:
        if (redirect := http_redirect_detail(exc)) is not None:
            return DaemonHTTPError(exc.code, redirect)
        detail = exc.read().decode("utf-8", errors="replace")
    with contextlib.suppress(json.JSONDecodeError):
        payload = json.loads(detail)
        detail = payload.get("detail", detail) if isinstance(payload, dict) else detail
    return DaemonHTTPError(exc.code, detail)
