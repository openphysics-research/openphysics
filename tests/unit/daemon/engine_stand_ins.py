"""Stand-ins for a recorded engine, for the tests of the engine lookup and of
the requests a client sends an engine.

A :class:`Listener` is a socket listening on a loopback port, served by a
thread: it reads each request whole, records it, and hands the connection to
the behaviour the test gives it, which answers. :func:`closed_port` holds a
port to which a connection is refused; :func:`stand_in_process` starts a
process whose command line holds the arguments a test gives it.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from openphysics.project import project_fingerprint

#: The bound on every wait of a stand-in: a request's read, a child's line.
BOUND_S = 10.0


@dataclass
class Request:
    """A request a listener read: its request line, its headers (names in
    lower case) and its body."""

    line: str
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""

    @property
    def method(self) -> str:
        return self.line.split(" ", 1)[0]

    @property
    def path(self) -> str:
        parts = self.line.split(" ")
        return parts[1] if len(parts) > 1 else ""


def read_request(conn: socket.socket) -> Request | None:
    """Read one request whole, its body by its ``Content-Length``; ``None``
    where the peer closes before its headers end."""
    data = b""
    conn.settimeout(BOUND_S)
    while b"\r\n\r\n" not in data:
        chunk = conn.recv(4096)
        if not chunk:
            return None
        data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        name, _, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()
    length = int(headers.get("content-length", "0") or 0)
    while len(body) < length:
        chunk = conn.recv(4096)
        if not chunk:
            break
        body += chunk
    return Request(lines[0], headers, body)


Behaviour = Callable[[socket.socket, Request], None]


def respond(status: str, body: bytes = b"", headers: str = "Content-Type: application/json\r\n") -> Behaviour:
    def behave(conn: socket.socket, _request: Request) -> None:
        conn.sendall(
            f"HTTP/1.1 {status}\r\n{headers}Content-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n".encode() + body
        )

    return behave


def health_body(root: Path) -> bytes:
    """``/health``'s body for an engine serving ``root``."""
    salt = "0123456789abcdef"
    return json.dumps(
        {"ok": True, "fingerprint_salt": salt, "project_fingerprint": project_fingerprint(root, salt)}
    ).encode()


def engine(root: Path, routes: dict[str, Behaviour] | None = None) -> Behaviour:
    """An engine serving ``root``: ``/health`` answers for it, a path in
    ``routes`` as its behaviour says, any other path ``{"ok": true}``."""

    def behave(conn: socket.socket, request: Request) -> None:
        if request.path == "/health":
            respond("200 OK", health_body(root))(conn, request)
        elif routes and request.path.split("?", 1)[0] in routes:
            routes[request.path.split("?", 1)[0]](conn, request)
        else:
            respond("200 OK", b'{"ok": true}')(conn, request)

    return behave


def hold(release: threading.Event) -> Behaviour:
    """Reads the request and answers nothing until ``release`` is set."""

    def behave(_conn: socket.socket, _request: Request) -> None:
        release.wait(BOUND_S)

    return behave


def drip(seconds: float, *, what: str, root: Path) -> Behaviour:
    """Sends a status line, headers and this project's ``/health`` body a
    byte every 0.02 seconds for ``seconds``: the headers (``what`` is
    ``"headers"``) or, the headers sent whole, the body."""

    def behave(conn: socket.socket, _request: Request) -> None:
        body = health_body(root) + b" " * 4000
        head = (
            "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            + "X-Pad: " + "a" * 400 + "\r\n"
            + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
        ).encode()
        if what == "headers":
            dripped = head
        else:
            conn.sendall(head)
            dripped = body
        end = time.monotonic() + seconds
        for index in range(len(dripped)):
            if time.monotonic() > end:
                return
            conn.sendall(dripped[index:index + 1])
            time.sleep(0.02)

    return behave


def reset(conn: socket.socket, _request: Request) -> None:
    conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")


def no_http(conn: socket.socket, _request: Request) -> None:
    conn.sendall(b"\x00\x01not http at all\r\n\r\n")


class Listener:
    """A listening socket on a loopback port, served by a thread."""

    def __init__(
        self, behave: Behaviour, family: int = socket.AF_INET, *,
        host: str | None = None, port: int = 0,
    ) -> None:
        if host is None:
            host = "::1" if family == socket.AF_INET6 else "127.0.0.1"
        self.sock = socket.create_server((host, port), family=family)
        self.port = self.sock.getsockname()[1]
        self.accepted = 0
        self.requests: list[Request] = []
        self.behave = behave
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.accepted += 1
            with conn:
                try:
                    request = read_request(conn)
                    if request is None:
                        continue
                    self.requests.append(request)
                    self.behave(conn, request)
                except OSError:
                    pass

    def close(self) -> None:
        self.sock.close()


@contextmanager
def listening(
    behave: Behaviour, family: int = socket.AF_INET, *,
    host: str | None = None, port: int = 0,
) -> Iterator[Listener]:
    listener = Listener(behave, family, host=host, port=port)
    try:
        yield listener
    finally:
        listener.close()


@contextmanager
def closed_port() -> Iterator[int]:
    """A loopback port to which a connection is refused: a plain socket bound
    to it, without ``SO_REUSEADDR``, and not listening, held until the block
    ends, so no other listener can take the port meanwhile."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        yield sock.getsockname()[1]


#: The stand-in's first line, written before it sleeps.
STAND_IN_READY = b"stand-in ready"


@contextmanager
def stand_in_process(*arguments: str) -> Iterator[subprocess.Popen[bytes]]:
    """A process of this interpreter that sleeps, with ``arguments`` on its
    command line after the script; ended by its process id.

    It yields once the child has written its first line, which the child
    writes before it sleeps: until then the child's command line may still be
    its parent's, or empty. The line is read by a thread, the wait for it
    bounded at :data:`BOUND_S`."""
    with _ready_process([sys.executable, "-c", _SLEEP_SCRIPT, *arguments]) as child:
        yield child


_SLEEP_SCRIPT = (
    "import time; print('stand-in ready', flush=True); time.sleep(120)"
)


@contextmanager
def stand_in_engine(root: Path, *arguments: str, console: bool = False, interpreter: str = sys.executable):
    """Run a sleeping script with the same argv and cwd as a serving engine."""
    from tempfile import TemporaryDirectory

    with TemporaryDirectory(dir=root.parent) as folder:
        package = Path(folder) / "openphysics"
        package.mkdir()
        (package / "__init__.py").touch()
        (package / "daemon.py").write_text(_SLEEP_SCRIPT)
        argv = [interpreter, "-m", "openphysics.daemon"]
        if console:
            script = Path(folder) / "bin" / "openphysics"
            script.parent.mkdir()
            script.write_text(_SLEEP_SCRIPT)
            argv = [interpreter, str(script), "daemon"]
        argv.extend(arguments or ["--project-root", str(root)])
        # -m searches cwd first. The disposable package always shadows the
        # installed engine, even when testing a relative project root.
        with _ready_process(argv, cwd=root.parent, env={**os.environ, "PYTHONPATH": folder}) as child:
            yield child


@contextmanager
def _ready_process(argv: list[str], **options) -> Iterator[subprocess.Popen[bytes]]:
    proc = subprocess.Popen(
        argv,
        **options,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert proc.stdout is not None
        first: list[bytes] = []
        reader = threading.Thread(
            target=lambda: first.append(proc.stdout.readline()), daemon=True
        )
        reader.start()
        reader.join(BOUND_S)
        if first != [STAND_IN_READY + b"\n"]:
            pytest.fail(f"the stand-in did not write its line within {BOUND_S:.0f} s")
        yield proc
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        if proc.stdout is not None:
            proc.stdout.close()


#: The bound on the probe's connection to a listener on the IPv6 loopback.
IPV6_PROBE_BOUND_S = 3.0


def ipv6_loopback_unusable() -> str | None:
    """Why a connection to the IPv6 loopback cannot be made here, or ``None``.

    A listening socket on ``::1`` for the probe alone, and a connection to it
    within :data:`IPV6_PROBE_BOUND_S`; both are closed."""
    if not socket.has_ipv6:
        return "no IPv6 on this host"
    try:
        server = socket.create_server(("::1", 0), family=socket.AF_INET6)
    except OSError:
        return "no IPv6 loopback on this host"
    with server:
        try:
            socket.create_connection(
                ("::1", server.getsockname()[1]), timeout=IPV6_PROBE_BOUND_S
            ).close()
        except OSError:
            return (
                "a connection to a listener on the IPv6 loopback does not arrive "
                f"within {IPV6_PROBE_BOUND_S:g} s on this host"
            )
    return None
