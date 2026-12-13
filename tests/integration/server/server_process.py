"""What the tests that drive a real MCP server process share.

The server's environment: no OpenCode executable, an in-memory OpenCode
database, a ``PATH`` without the machine's harness binaries, and proxy
variables naming a closed local port, so the literature capability's
reachability probes fail fast without leaving the host. The line helpers of
the JSON-RPC handshake, and a session over a server process's pipes. And a
stand-in engine: a local listener that answers
``/health`` for one project, as that project's engine does, with a
``daemon.json`` record naming it, so that a server finds an engine running.
"""

from __future__ import annotations

import json
import os
import queue
import secrets
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import IO, Any

import pytest

from openphysics.common import utc_now
from openphysics.daemon_runtime import DaemonLockRecord, write_daemon_lock
from openphysics.project import ProjectPaths, project_fingerprint

#: How long the server may take to answer ``initialize``: about a second on an
#: idle host, which builds the tool list and listens while the readiness
#: computation and the startup handshake run on threads of their own. The bound
#: is for a host under load.
_STARTUP_BOUND_S = 90.0

_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "openphysics-process-exit-test", "version": "0"},
    },
}

_HARNESS_BINARIES = ("opencode", "opencode1")
_CLOSED_PROXY = "http://127.0.0.1:9"


def _left_out(entry: str) -> bool:
    """Whether the child's ``PATH`` leaves the entry out: one that holds a
    harness binary, and one the user may not search: a child whose ``PATH``
    holds that one raises `PermissionError` looking up a command that is
    nowhere, where on a host without one it raises `FileNotFoundError`."""
    for name in _HARNESS_BINARIES:
        try:
            if (Path(entry) / name).exists():
                return True
        except OSError:
            return True
    return False


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    env["OPENPHYSICS_OPENCODE_PATH"] = "/nonexistent/openphysics-tests/opencode"
    env["OPENCODE_DB"] = ":memory:"
    env.pop("OPENPHYSICS_PROJECT_ROOT", None)
    env["PATH"] = os.pathsep.join(
        entry
        for entry in env.get("PATH", "").split(os.pathsep)
        if entry and not _left_out(entry)
    )
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env[key] = env[key.lower()] = _CLOSED_PROXY
    env["NO_PROXY"] = env["no_proxy"] = "localhost,127.0.0.1"
    return env


def _initialize_line() -> bytes:
    return (json.dumps(_INITIALIZE) + "\n").encode()


def _read_line(stream: IO[bytes], timeout: float) -> bytes:
    lines: queue.Queue[bytes] = queue.Queue()
    threading.Thread(target=lambda: lines.put(stream.readline()), daemon=True).start()
    try:
        return lines.get(timeout=timeout)
    except queue.Empty:
        pytest.fail(f"the server did not answer initialize within {timeout:.0f} s")


#: How long one tool call may take to answer.
_CALL_BOUND_S = 60.0


class Session:
    """A JSON-RPC session over a server process's pipes."""

    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        assert proc.stdin is not None and proc.stdout is not None
        self._stdin: IO[bytes] = proc.stdin
        self._lines: queue.Queue[bytes] = queue.Queue()
        threading.Thread(target=self._read, args=(proc.stdout,), daemon=True).start()
        self._next_id = 1

    def _read(self, stream: IO[bytes]) -> None:
        for line in iter(stream.readline, b""):
            self._lines.put(line)

    def _send(self, data: bytes) -> None:
        self._stdin.write(data)
        self._stdin.flush()

    def _answer(self, request_id: int, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                pytest.fail(f"no answer to request {request_id} within {timeout:.0f} s")
            try:
                message = json.loads(self._lines.get(timeout=remaining))
            except queue.Empty:
                continue
            if message.get("id") == request_id:
                return message

    def initialize(self) -> None:
        self._send(_initialize_line())
        assert "result" in self._answer(1, _STARTUP_BOUND_S)
        self._send(b'{"jsonrpc": "2.0", "method": "notifications/initialized"}\n')

    def call(self, name: str, arguments: dict[str, Any] | None = None) -> tuple[bool, str]:
        """``(isError, text)`` of one tool call."""
        self._next_id += 1
        request = {
            "jsonrpc": "2.0",
            "id": self._next_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        }
        self._send((json.dumps(request) + "\n").encode())
        result = self._answer(self._next_id, _CALL_BOUND_S)["result"]
        text = "".join(part.get("text", "") for part in result["content"])
        return bool(result.get("isError")), text


class StandInEngine:
    """A listener on the loopback that answers ``/health`` for ``root`` and
    every other request with an empty JSON object, and the ``daemon.json``
    record that names it. :meth:`start` publishes the record; :meth:`stop`
    closes the listener and removes the record."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()
        self.paths = ProjectPaths(self.root)
        self.health_requests = 0
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> StandInEngine:
        engine = self

        class _Handler(BaseHTTPRequestHandler):
            def _answer(self, payload: dict[str, Any]) -> None:
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802 - the handler's protocol
                if self.path == "/health":
                    engine.health_requests += 1
                    salt = secrets.token_hex(16)
                    self._answer(
                        {
                            "ok": True,
                            "fingerprint_salt": salt,
                            "project_fingerprint": project_fingerprint(engine.root, salt),
                        }
                    )
                else:
                    self._answer({})

            def do_POST(self) -> None:  # noqa: N802 - the handler's protocol
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                self._answer({})

            def log_message(self, format: str, *args: Any) -> None:
                return None

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        write_daemon_lock(
            self.paths.daemon_path,
            DaemonLockRecord(
                pid=os.getpid(),
                port=int(self._server.server_address[1]),
                project_root=str(self.root),
                started_at=utc_now(),
                token=secrets.token_urlsafe(16),
            ),
        )
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(5)
            self._thread = None
        self.paths.daemon_path.unlink(missing_ok=True)
