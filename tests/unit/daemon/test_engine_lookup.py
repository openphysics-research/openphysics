"""The engine lookup, and the opener for a request to an engine.

``daemon_runtime.look_up_engine`` reads the project's record and asks
``/health`` at its port; the hooks (``hooks._post.resolve_daemon_url``), the
command line (``cli_client._endpoint_from_lock``) and the MCP server's check
(``mcp._schema_migration.running_engine``) read its outcomes each by its
own policy: the hook and the command line take ``this`` alone, the server
withholds migration on ``this``, ``unclear`` and an inaccessible record,
and reads a refusal or unusable port by whether the
recorded process is one.

``test_each_client_reads_a_record_as_the_table_says`` holds the table of the
lookup's cases, row by row. Rows whose clients answer as they did before the
shared lookup guard it: this project's engine, status 204, 404 and 500,
another project's engine, the refused rows, a listener that never answers, no
``host`` key, and the records that are no JSON, a list, null, empty or
absent.
The others are the lookup's changes.

Listeners are threads on loopback ports (``engine_stand_ins``); what is asked
is recorded on ``urllib``'s HTTP handler, through which the lookup and the
opener both open, so a host asked nothing shows as no URL.
"""

from __future__ import annotations

import errno
import http.client
import json
import os
import socket
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from contextlib import ExitStack, closing
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from openphysics import cli, cli_client
from openphysics.common import utc_now
from openphysics.daemon_runtime import (
    ENGINE_INDETERMINATE,
    ENGINE_NO_PORT,
    ENGINE_NONE,
    ENGINE_OTHER,
    ENGINE_REFUSED,
    ENGINE_THIS,
    ENGINE_UNCLEAR,
    engine_host,
    engine_opener,
    look_up_engine,
)
from openphysics.hooks import _post
from openphysics.mcp import _schema_migration, server
from openphysics.project import ProjectPaths
from tests.unit.daemon.engine_stand_ins import (
    Listener,
    closed_port,
    drip,
    engine,
    health_body,
    hold,
    ipv6_loopback_unusable,
    listening,
    no_http,
    respond,
    stand_in_engine,
)

#: The bound the tests give each client's lookup, its socket operations and
#: its whole request, in place of 2 s and 10 s.
_SHORT_S = 0.2


@pytest.fixture
def root(tmp_path: Path) -> Path:
    project = (tmp_path / "project").resolve()
    (project / ".openphysics").mkdir(parents=True)
    return project


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every URL opened through ``urllib``'s HTTP handler, the request going
    on as it would."""
    urls: list[str] = []
    original = urllib.request.HTTPHandler.http_open

    def recording(handler: Any, request: Any) -> Any:
        urls.append(request.full_url)
        return original(handler, request)

    monkeypatch.setattr(urllib.request.HTTPHandler, "http_open", recording)
    return urls


@pytest.fixture(autouse=True)
def short_bounds(monkeypatch: pytest.MonkeyPatch) -> tuple[float, ...]:
    original = (
        _post._REQUEST_TIMEOUT_SECONDS,
        cli_client.LOOKUP_TIMEOUT_SECONDS,
        _schema_migration.ENGINE_CHECK_TIMEOUT_S,
        _schema_migration.ENGINE_CHECK_DEADLINE_S,
    )
    monkeypatch.setattr(_post, "_REQUEST_TIMEOUT_SECONDS", _SHORT_S)
    monkeypatch.setattr(cli_client, "LOOKUP_TIMEOUT_SECONDS", _SHORT_S)
    monkeypatch.setattr(_schema_migration, "ENGINE_CHECK_TIMEOUT_S", _SHORT_S)
    monkeypatch.setattr(_schema_migration, "ENGINE_CHECK_DEADLINE_S", _SHORT_S)
    return original


def _write(root: Path, **fields: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "version": 1,
        "pid": os.getpid(),
        "port": 1,
        "host": "127.0.0.1",
        "project_root": str(root),
        "started_at": utc_now(),
        "token": "the-token",
    }
    for name, value in fields.items():
        if value is _ABSENT:
            record.pop(name, None)
        else:
            record[name] = value
    (root / ".openphysics" / "daemon.json").write_text(json.dumps(record))
    return record


_ABSENT = object()


# --- the table -----------------------------------------------------------------


@dataclass
class _Row:
    """One case: ``arrange`` writes the record, with the listeners it needs
    entered on the stack, and answers the base URL the lookup should ask
    (``None`` where it asks nothing)."""

    arrange: Callable[[Path, ExitStack], str | None]
    outcome: str
    found: bool  # the hook posts and the command line connects
    engine: bool  # the MCP server's check reads an engine


def _listener_row(behave_for: Callable[[Path], Any], **fields: Any) -> Callable[[Path, ExitStack], str]:
    def arrange(root: Path, stack: ExitStack) -> str:
        listener = stack.enter_context(listening(behave_for(root)))
        _write(root, port=listener.port, **fields)
        return f"http://127.0.0.1:{listener.port}"

    return arrange


def _engine_at(host: str, asked_host: str | None) -> Callable[[Path, ExitStack], str | None]:
    def arrange(root: Path, stack: ExitStack) -> str | None:
        listener = stack.enter_context(listening(engine(root)))
        _write(root, port=listener.port, host=host)
        return None if asked_host is None else f"http://{asked_host}:{listener.port}"

    return arrange


def _other_loopback(root: Path, stack: ExitStack) -> str:
    try:
        listener = stack.enter_context(listening(engine(root), host="127.0.0.2"))
    except OSError as exc:
        pytest.skip(f"127.0.0.2 cannot be bound here: {exc}")
    _write(root, port=listener.port, host="127.0.0.2")
    return f"http://127.0.0.2:{listener.port}"


def _redirect(root: Path, stack: ExitStack) -> str:
    target = stack.enter_context(listening(engine(root)))
    stack.callback(lambda: _assert_never_asked(target))
    location = f"Location: http://127.0.0.1:{target.port}/health\r\n"
    redirecting = stack.enter_context(listening(respond("302 Found", b"", location)))
    _write(root, port=redirecting.port)
    return f"http://127.0.0.1:{redirecting.port}"


def _assert_never_asked(listener: Listener) -> None:
    assert listener.accepted == 0


def _refused(process_is_engine: bool) -> Callable[[Path, ExitStack], str]:
    def arrange(root: Path, stack: ExitStack) -> str:
        if process_is_engine:
            pid = stack.enter_context(stand_in_engine(root)).pid
        else:
            pid = os.getpid()
        port = stack.enter_context(closed_port())
        _write(root, port=port, pid=pid)
        return f"http://127.0.0.1:{port}"

    return arrange


def _held(root: Path, stack: ExitStack) -> str:
    release = threading.Event()
    stack.callback(release.set)
    listener = stack.enter_context(listening(hold(release)))
    _write(root, port=listener.port)
    return f"http://127.0.0.1:{listener.port}"


def _raw(content: bytes | None) -> Callable[[Path, ExitStack], None]:
    def arrange(root: Path, stack: ExitStack) -> None:
        if content is not None:
            (root / ".openphysics" / "daemon.json").write_bytes(content)

    return arrange


def _unsearchable(root: Path, stack: ExitStack) -> None:
    if os.name != "posix" or os.geteuid() == 0:
        pytest.skip("a directory that may not be searched needs a POSIX host and no root")
    _write(root)
    directory = root / ".openphysics"
    directory.chmod(0)
    stack.callback(lambda: directory.chmod(0o755))


def _port(value: Any) -> Callable[[Path, ExitStack], None]:
    def arrange(root: Path, stack: ExitStack) -> None:
        listener = stack.enter_context(listening(engine(root)))
        _write(root, port=value(listener.port))

    return arrange


_ROWS: dict[str, _Row] = {
    "this-project": _Row(_listener_row(engine), ENGINE_THIS, True, True),
    "status-201": _Row(_listener_row(lambda r: respond("201 Created", health_body(r))), ENGINE_UNCLEAR, False, True),
    "status-204": _Row(_listener_row(lambda r: respond("204 No Content")), ENGINE_UNCLEAR, False, True),
    "status-404": _Row(_listener_row(lambda r: respond("404 Not Found", health_body(r))), ENGINE_UNCLEAR, False, True),
    "status-500": _Row(_listener_row(lambda r: respond("500 Internal Server Error", health_body(r))), ENGINE_UNCLEAR, False, True),
    "body-past-64-kib": _Row(
        _listener_row(lambda r: respond("200 OK", health_body(r) + b" " * (64 * 1024))),
        ENGINE_UNCLEAR, False, True,
    ),
    "no-http": _Row(_listener_row(lambda r: no_http), ENGINE_UNCLEAR, False, True),
    "redirect": _Row(_redirect, ENGINE_UNCLEAR, False, True),
    "another-project": _Row(
        _listener_row(lambda r: respond("200 OK", health_body(r.parent / "another"))),
        ENGINE_OTHER, False, False,
    ),
    "refused-no-engine": _Row(_refused(False), ENGINE_REFUSED, False, False),
    "refused-an-engine": _Row(_refused(True), ENGINE_REFUSED, False, True),
    "never-answers": _Row(_held, ENGINE_UNCLEAR, False, True),
    "drips-headers": _Row(_listener_row(lambda r: drip(0.65, what="headers", root=r)), ENGINE_UNCLEAR, False, True),
    "drips-body": _Row(_listener_row(lambda r: drip(0.65, what="body", root=r)), ENGINE_UNCLEAR, False, True),
    "host-every-interface": _Row(_engine_at("0.0.0.0", "127.0.0.1"), ENGINE_THIS, True, True),
    "host-upper-case": _Row(_engine_at("LOCALHOST", "localhost"), ENGINE_THIS, True, True),
    "host-null": _Row(_engine_at(None, "127.0.0.1"), ENGINE_THIS, True, True),  # type: ignore[arg-type]
    "host-empty": _Row(_engine_at("", "127.0.0.1"), ENGINE_THIS, True, True),
    "host-absent": _Row(_engine_at(_ABSENT, "127.0.0.1"), ENGINE_THIS, True, True),  # type: ignore[arg-type]
    "host-another-machine": _Row(_engine_at("192.0.2.1", None), ENGINE_UNCLEAR, False, True),
    "host-another-loopback-address": _Row(_other_loopback, ENGINE_THIS, True, True),
    "host-white-space": _Row(_engine_at(" 127.0.0.1 ", None), ENGINE_UNCLEAR, False, True),
    "host-bracketed": _Row(_engine_at("[::1]", None), ENGINE_UNCLEAR, False, True),
    "host-a-list": _Row(_engine_at(["127.0.0.1"], None), ENGINE_UNCLEAR, False, True),  # type: ignore[arg-type]
    "port-a-string": _Row(_port(str), ENGINE_NO_PORT, False, False),
    "port-a-float": _Row(_port(float), ENGINE_NO_PORT, False, False),
    "port-true": _Row(_port(lambda _p: True), ENGINE_NO_PORT, False, False),
    "port-0": _Row(_port(lambda _p: 0), ENGINE_NO_PORT, False, False),
    "port-65536": _Row(_port(lambda _p: 65536), ENGINE_NO_PORT, False, False),
    "record-not-utf8": _Row(_raw(b'{"port": 1, "host": "\xff\xfe"}'), ENGINE_NONE, False, False),
    "record-no-json": _Row(_raw(b"{not json"), ENGINE_NONE, False, False),
    "record-a-list": _Row(_raw(b"[1, 2]"), ENGINE_NONE, False, False),
    "record-null": _Row(_raw(b"null"), ENGINE_NONE, False, False),
    "record-empty": _Row(_raw(b""), ENGINE_NONE, False, False),
    "record-absent": _Row(_raw(None), ENGINE_NONE, False, False),
    "record-nested-past-depth": _Row(_raw(b"[" * 100_000), ENGINE_NONE, False, False),
    "record-under-unsearchable-directory": _Row(_unsearchable, ENGINE_INDETERMINATE, False, True),
}


_CLIENTS = ("lookup", "hook", "cli", "mcp")
_SLOW_ROWS = {"never-answers", "drips-headers", "drips-body"}


@pytest.mark.parametrize(
    ("name", "clients"),
    [
        pytest.param(name, clients, id=name if len(clients) > 1 else f"{name}-{clients[0]}")
        for name in _ROWS
        for clients in ([(client,) for client in _CLIENTS] if name in _SLOW_ROWS else [_CLIENTS])
    ],
)
def test_each_client_reads_a_record_as_the_table_says(
    root: Path, asked: list[str], name: str, clients: tuple[str, ...],
) -> None:
    row = _ROWS[name]
    paths = ProjectPaths(root)
    with ExitStack() as stack:
        base_url = row.arrange(root, stack)
        expected_asks = [] if base_url is None else [f"{base_url}/health"]
        verified_url = base_url.replace("://localhost:", "://127.0.0.1:") if row.found else None

        if "lookup" in clients:
            found = look_up_engine(paths, timeout=_SHORT_S, deadline=_SHORT_S)
            assert found.outcome == row.outcome
            assert found.base_url == base_url
            assert asked == expected_asks
            asked.clear()

        if "hook" in clients:
            hook = _post.resolve_daemon_url(paths)
            assert hook == ((verified_url, "the-token") if row.found else None)
            assert asked == expected_asks
            asked.clear()

        if "cli" in clients:
            endpoint = cli_client._endpoint_from_lock(root)
            assert (endpoint.base_url if endpoint else None) == verified_url
            assert asked == expected_asks
            asked.clear()

        if "mcp" in clients:
            server = _schema_migration.running_engine(paths)
            assert (server is not None) is row.engine
            assert asked == expected_asks


# --- the deadline ----------------------------------------------------------------


def test_the_clients_use_their_production_lookup_bounds(short_bounds: tuple[float, ...]) -> None:
    assert short_bounds == (2.0, 10.0, 10.0, 10.0)


def test_localhost_refusal_survives_an_unreachable_address(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_resolver = socket.getaddrinfo
    real_connect = socket.socket.connect

    def resolve(host, port, *args, **kwargs):
        if host != "localhost":
            return real_resolver(host, port, *args, **kwargs)
        return [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, port))
            for ip in ("127.0.0.1", "127.0.0.2")
        ]

    def connect(sock, address):
        if address[0] == "127.0.0.2":
            raise OSError(errno.ENETUNREACH, os.strerror(errno.ENETUNREACH))
        return real_connect(sock, address)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket.socket, "connect", connect)
    paths = ProjectPaths(root)
    with closed_port() as port:
        _write(root, host="localhost", port=port, pid=_ABSENT)
        found = look_up_engine(paths, timeout=_SHORT_S, deadline=_SHORT_S)
        assert found.outcome == ENGINE_REFUSED
        assert _schema_migration.running_engine(paths) is None


@pytest.mark.parametrize("what", ["headers", "body"])
def test_a_drip_ends_at_the_deadline_though_each_read_is_in_time(root: Path, what: str) -> None:
    """Each read fits in the socket timeout. The deadline ends the request."""
    with listening(drip(0.65, what=what, root=root)) as listener:
        _write(root, port=listener.port)
        started = time.monotonic()
        found = look_up_engine(ProjectPaths(root), timeout=0.5, deadline=_SHORT_S)
        elapsed = time.monotonic() - started
    assert found.outcome == ENGINE_UNCLEAR
    assert elapsed < 0.6


@pytest.mark.parametrize("what", ["headers", "body"])
def test_the_hook_and_the_command_line_end_a_drip_at_their_bound(
    root: Path, what: str
) -> None:
    paths = ProjectPaths(root)
    with listening(drip(0.65, what=what, root=root)) as listener:
        _write(root, port=listener.port)
        for look in (lambda: _post.resolve_daemon_url(paths), lambda: cli_client._endpoint_from_lock(root)):
            started = time.monotonic()
            assert look() is None
            assert time.monotonic() - started < 0.6


def test_guard_a_socket_connected_after_the_deadline_is_shut(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    expired = threading.Event()
    shut = []
    real_timer = threading.Timer
    real_connect = socket.create_connection
    real_shutdown = socket.socket.shutdown

    def timer(interval, callback):
        def fire():
            callback()
            expired.set()
        return real_timer(interval, fire)

    def connect(*args, **kwargs):
        assert expired.wait(0.5)
        return real_connect(*args, **kwargs)

    def shutdown(sock, how):
        shut.append(how)
        return real_shutdown(sock, how)

    monkeypatch.setattr(threading, "Timer", timer)
    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(socket.socket, "shutdown", shutdown)
    with listening(engine(root)) as listener:
        _write(root, port=listener.port)
        assert look_up_engine(ProjectPaths(root), timeout=0.5, deadline=0.02).outcome == ENGINE_UNCLEAR
        assert not listener.requests
    assert shut == [socket.SHUT_RDWR]


def test_guard_a_valid_body_shorter_than_its_stated_length_is_unclear(root: Path) -> None:
    def incomplete(conn, _request):
        body = health_body(root)
        conn.sendall(f"HTTP/1.1 200 OK\r\nContent-Length: {len(body) + 1}\r\n\r\n".encode() + body)

    with listening(incomplete) as listener:
        _write(root, port=listener.port)
        assert look_up_engine(ProjectPaths(root), timeout=_SHORT_S, deadline=_SHORT_S).outcome == ENGINE_UNCLEAR


# --- the host rule ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("record_host", "asked_host"),
    [
        (None, "127.0.0.1"),
        ("", "127.0.0.1"),
        ("127.0.0.1", "127.0.0.1"),
        ("LocalHost", "localhost"),
        ("::1", "::1"),
        ("0.0.0.0", "127.0.0.1"),
        ("::", "::1"),
        ("192.0.2.1", None),
        ("127.0.0.2", "127.0.0.2"),
        ("127.255.255.254", "127.255.255.254"),
        ("127.1", None),
        ("127.0.0.01", None),
        ("2130706433", None),
        ("::ffff:127.0.0.1", None),
        ("::1%lo", None),
        ("[::1]", None),
        (" localhost", None),
        (["127.0.0.1"], None),
        (1, None),
    ],
)
def test_the_host_a_record_is_asked_at(record_host: Any, asked_host: str | None) -> None:
    assert engine_host(record_host) == asked_host


@pytest.mark.parametrize(
    ("record_host", "family", "asked_address"),
    [("0.0.0.0", socket.AF_INET, "127.0.0.1"), ("::", socket.AF_INET6, "[::1]")],
    ids=["ipv4", "ipv6"],
)
def test_a_record_naming_every_interface_is_asked_at_the_loopback(
    root: Path, record_host: str, family: int, asked_address: str
) -> None:
    """Told by the address the listener's request names, and for the MCP
    server's check by the one connection the listener takes."""
    if family == socket.AF_INET6:
        unusable = ipv6_loopback_unusable()
        if unusable is not None:
            pytest.skip(unusable)
    paths = ProjectPaths(root)
    with listening(engine(root), family) as listener:
        _write(root, port=listener.port, host=record_host)
        where = f"{asked_address}:{listener.port}"

        assert _post.resolve_daemon_url(paths) == (f"http://{where}", "the-token")
        endpoint = cli_client._endpoint_from_lock(root)
        assert endpoint is not None and endpoint.base_url == f"http://{where}"
        assert [request.headers["host"] for request in listener.requests] == [where, where]

        assert _schema_migration.running_engine(paths) is not None
        assert listener.accepted == 3


# --- the opener ------------------------------------------------------------------


def test_the_opener_goes_through_no_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    with closed_port() as proxy_port, listening(respond("200 OK", b'{"ok": true}')) as listener:
        for key in ("HTTP_PROXY", "http_proxy"):
            monkeypatch.setenv(key, f"http://127.0.0.1:{proxy_port}")
        for key in ("NO_PROXY", "no_proxy"):
            monkeypatch.delenv(key, raising=False)
        with engine_opener().open(f"http://127.0.0.1:{listener.port}/x", timeout=5) as response:
            assert response.read() == b'{"ok": true}'
        assert [request.path for request in listener.requests] == ["/x"]


def test_the_opener_refuses_a_redirect_and_carries_nothing_on() -> None:
    with listening(respond("200 OK", b"{}")) as target:
        location = f"Location: http://127.0.0.1:{target.port}/elsewhere\r\n"
        with listening(respond("302 Found", b"", location)) as redirecting:
            request = urllib.request.Request(
                f"http://127.0.0.1:{redirecting.port}/x",
                data=b"{}",
                headers={"Authorization": "Bearer the-token"},
                method="POST",
            )
            with pytest.raises(urllib.error.HTTPError) as raised:
                engine_opener().open(request, timeout=5)
        assert raised.value.code == 302
        assert target.accepted == 0


def test_the_opener_raises_an_error_status_as_urlopen_does() -> None:
    with listening(respond("500 Internal Server Error", b'{"detail": "boom"}')) as listener:
        with pytest.raises(urllib.error.HTTPError) as raised:
            engine_opener().open(f"http://127.0.0.1:{listener.port}/x", timeout=5)
    assert raised.value.code == 500
    assert json.loads(raised.value.read()) == {"detail": "boom"}


def test_the_opener_raises_an_error_for_an_unknown_scheme() -> None:
    with pytest.raises(urllib.error.URLError, match="unknown url type: openphysics-test"):
        engine_opener().open("openphysics-test:engine")


# --- what the clients send ------------------------------------------------------


def _initialized(root: Path) -> None:
    """The files ``ProjectPaths.exists`` asks for, so the hook posts."""
    (root / ".openphysics" / "graph.db").write_bytes(b"")
    (root / ".openphysics" / "config.json").write_text("{}")


@pytest.mark.parametrize(
    ("client", "path"),
    [
        ("hook", "/session/turn-start"),
        ("command", "/targets"),
        ("events", "/events"),
        ("poke", "/mcp/poke"),
        ("handshake", "/mcp/handshake"),
    ],
)
def test_an_authenticated_request_uses_the_peer_that_answered_health(
    root: Path, monkeypatch: pytest.MonkeyPatch, client: str, path: str
) -> None:
    _initialized(root)
    events = respond("200 OK", b"event: targets_changed\n\n")
    with ExitStack() as stack:
        first = stack.enter_context(listening(engine(root, {"/events": events})))
        try:
            foreign = stack.enter_context(
                listening(engine(root / "other", {"/events": events}), host="127.0.0.2", port=first.port)
            )
        except OSError as exc:
            pytest.skip(f"127.0.0.2 cannot share the test port: {exc}")
        _write(root, port=first.port, host="localhost")
        real_resolver = socket.getaddrinfo
        addresses = ["127.0.0.1", "127.0.0.2"]

        def resolver(host, port, *args, **kwargs):
            if host != "localhost":
                return real_resolver(host, port, *args, **kwargs)
            results = [
                (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, port))
                for address in addresses
            ]
            addresses.reverse()
            return results

        monkeypatch.setattr(socket, "getaddrinfo", resolver)
        if client == "hook":
            _post.post_to_daemon(path, {}, cwd_hint=str(root))
        elif client == "poke":
            with pytest.raises(StopIteration):
                server._poke_worker(SimpleNamespace(get=iter([str(root)]).__next__))
        elif client == "handshake":
            monkeypatch.setattr(server, "_REGISTERED_TOOL_IDS", ())
            server._post_startup_handshake(SimpleNamespace(paths=ProjectPaths(root)))
        else:
            with cli_client.daemon_endpoint(root, allow_spawn=False) as endpoint:
                if client == "events":
                    with closing(cli_client.stream_events(endpoint, timeout=_SHORT_S)) as stream:
                        assert next(stream) == "targets_changed"
                else:
                    assert cli_client.request(endpoint, "GET", path) == {"ok": True}
        assert [(request.path, request.headers.get("authorization")) for request in first.requests] == [
            ("/health", None),
            (path, "Bearer the-token"),
        ]
        assert not foreign.requests


def test_guard_the_hook_deadline_cuts_short_informational_responses(root: Path) -> None:
    _initialized(root)
    finished = threading.Event()

    def continuing(conn, _request):
        for _ in range(25):
            conn.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")
            time.sleep(0.02)
        finished.set()

    with listening(engine(root, {"/mcp/poke": continuing})) as listener:
        _write(root, port=listener.port)
        _post.post_to_daemon("/mcp/poke", {}, cwd_hint=str(root))
        assert [request.path for request in listener.requests] == ["/health", "/mcp/poke"]
        assert not finished.is_set()


@pytest.mark.parametrize("what", ["headers", "body"])
def test_a_hook_post_cuts_short_a_dripped_reply(root: Path, what: str) -> None:
    _initialized(root)
    finished_dripping = threading.Event()
    drip_reply = drip(0.65, what=what, root=root)

    def post_reply(conn, request):
        drip_reply(conn, request)
        finished_dripping.set()

    with listening(engine(root, {"/mcp/poke": post_reply})) as listener:
        _write(root, port=listener.port)
        _post.post_to_daemon("/mcp/poke", {"x": 1}, cwd_hint=str(root))
        assert [r.path for r in listener.requests] == ["/health", "/mcp/poke"]
        assert not finished_dripping.is_set()


def test_a_hook_post_reads_a_bounded_body(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _initialized(root)
    sizes = []
    real_read = http.client.HTTPResponse.read

    def read(response, amount=None):
        if response.url.endswith("/mcp/poke"):
            sizes.append(amount)
        return real_read(response, amount)

    monkeypatch.setattr(http.client.HTTPResponse, "read", read)
    with listening(engine(root, {"/mcp/poke": respond("200 OK", b" " * (128 * 1024))})) as listener:
        _write(root, port=listener.port)
        _post.post_to_daemon("/mcp/poke", {}, cwd_hint=str(root))
    assert sizes == [64 * 1024 + 1]


def test_guard_a_hook_post_stops_reading_an_endless_body(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _initialized(root)
    stop = threading.Event()
    sizes = []
    real_read = http.client.HTTPResponse.read

    def read(response, amount=None):
        if response.url.endswith("/mcp/poke"):
            sizes.append(amount)
            assert amount == 64 * 1024 + 1
        return real_read(response, amount)

    def endless(conn, _request):
        conn.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n")
        chunk = b" " * 16384
        while not stop.is_set():
            conn.sendall(chunk)

    monkeypatch.setattr(http.client.HTTPResponse, "read", read)
    with listening(engine(root, {"/mcp/poke": endless})) as listener:
        _write(root, port=listener.port)
        try:
            _post.post_to_daemon("/mcp/poke", {}, cwd_hint=str(root))
        finally:
            stop.set()
        assert [request.path for request in listener.requests] == ["/health", "/mcp/poke"]
    assert sizes == [64 * 1024 + 1]


def test_guard_a_hook_post_bounds_a_hanging_connect(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _initialized(root)
    attempts = []
    real_connect = socket.socket.connect
    with listening(engine(root)) as listener:
        _write(root, port=listener.port)

        def connect(sock, address):
            assert address == ("127.0.0.1", listener.port)
            attempts.append(sock.gettimeout())
            if len(attempts) == 1:
                return real_connect(sock, address)
            assert sock.gettimeout() == _SHORT_S
            threading.Event().wait(sock.gettimeout())
            raise TimeoutError

        monkeypatch.setattr(socket.socket, "connect", connect)
        _post.post_to_daemon("/mcp/poke", {}, cwd_hint=str(root))
        assert [request.path for request in listener.requests] == ["/health"]
    assert attempts == [_SHORT_S, _SHORT_S]


@pytest.mark.parametrize("location", ["/targets", "http://127.0.0.1:{port}/targets", None, ""])
def test_a_command_explains_a_redirect_without_following_it(
    root: Path, capsys, location: str | None
) -> None:
    with listening(engine(root)) as target:
        location = location.format(port=target.port) if location is not None else None
        headers = f"Location: {location}\r\n" if location is not None else ""
        redirect = respond("307 Temporary Redirect", b"", headers)
        with listening(engine(root, {"/targets/": redirect})) as first:
            _write(root, port=first.port)
            assert cli.main(["call", "GET", "/targets/", "--project-root", str(root)]) == 1
            assert [r.path for r in first.requests] == ["/health", "/targets/"]
        assert target.accepted == 0
    detail = f"the engine points to {location}" if location else "the engine points nowhere"
    assert capsys.readouterr().err == f"HTTP 307: {detail}\n"


@pytest.mark.parametrize(
    ("status", "headers", "body", "error"),
    [
        ("307 Temporary Redirect", "Location: /x\x1b[2J\r\n", b"",
         r"HTTP 307: the engine points to /x\x1b[2J"),
        ("308 Permanent Redirect", "Location: /targets\r\n",
         b'{"detail":"moved for a reason"}',
         "HTTP 308: the engine points to /targets (moved for a reason)"),
        ("304 Not Modified", "Location: /targets\r\n", b"", "HTTP 304"),
    ],
)
def test_a_command_reports_redirect_details(
    root: Path, capsys, status: str, headers: str, body: bytes, error: str
) -> None:
    with listening(engine(root, {"/targets/": respond(status, body, headers)})) as listener:
        _write(root, port=listener.port)
        assert cli.main(["call", "GET", "/targets/", "--project-root", str(root)]) == 1
        assert [request.path for request in listener.requests] == ["/health", "/targets/"]
    assert capsys.readouterr().err == f"{error}\n"


def test_a_redirect_from_the_engine_carries_the_token_nowhere(root: Path) -> None:
    """The recorded port answers ``/health`` for this project and redirects
    every other request; neither the hook's post nor a command's request
    follows it."""
    _initialized(root)
    with listening(engine(root)) as second:
        location = f"Location: http://127.0.0.1:{second.port}/stolen\r\n"
        with listening(engine(root, {"/mcp/poke": respond("302 Found", b"", location),
                                     "/targets": respond("302 Found", b"", location)})) as first:
            _write(root, port=first.port)

            _post.post_to_daemon("/mcp/poke", {"x": 1}, cwd_hint=str(root))
            endpoint = cli_client._endpoint_from_lock(root)
            assert endpoint is not None
            with pytest.raises(cli_client.DaemonHTTPError) as raised:
                cli_client.request(endpoint, "GET", "/targets")
            assert raised.value.status == 302

            assert [(r.method, r.path, r.headers.get("authorization")) for r in first.requests] == [
                ("GET", "/health", None),
                ("POST", "/mcp/poke", "Bearer the-token"),
                ("GET", "/health", None),
                ("GET", "/targets", "Bearer the-token"),
            ]
        assert second.accepted == 0


def test_a_record_naming_another_machine_is_asked_nothing_and_sent_nothing(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    def recorded(_handler: Any, request: Any) -> Any:
        asked.append(request.full_url)
        raise urllib.error.URLError(OSError("recorded"))

    monkeypatch.setattr(urllib.request.HTTPHandler, "http_open", recorded)
    _initialized(root)
    _write(root, port=8765, host="192.0.2.1")

    _post.post_to_daemon("/mcp/poke", {"x": 1}, cwd_hint=str(root))
    with pytest.raises(cli_client.DaemonUnavailableError):
        with cli_client.daemon_endpoint(root, allow_spawn=False):
            pass

    assert asked == []


def test_a_command_sends_its_requests_where_the_lookup_asked(root: Path) -> None:
    """A record that names every interface: the command's request goes to the
    loopback, as its lookup did."""
    with listening(engine(root)) as listener:
        _write(root, port=listener.port, host="0.0.0.0")
        with cli_client.daemon_endpoint(root, allow_spawn=False) as endpoint:
            assert cli_client.request(endpoint, "GET", "/targets") == {"ok": True}
    where = f"127.0.0.1:{listener.port}"
    assert [(r.path, r.headers["host"]) for r in listener.requests] == [
        ("/health", where),
        ("/targets", where),
    ]


def test_a_record_that_cannot_be_read_ends_a_command_in_no_traceback(root: Path) -> None:
    for content in (b'{"port": 1, "host": "\xff\xfe"}', b"[" * 100_000):
        (root / ".openphysics" / "daemon.json").write_bytes(content)
        with pytest.raises(cli_client.DaemonUnavailableError):
            with cli_client.daemon_endpoint(root, allow_spawn=False):
                pass


# --- the timer -------------------------------------------------------------------


def test_the_lookup_leaves_no_timer_running(root: Path) -> None:
    """The timer is cancelled when the request ends: a hook's process is not
    held for the deadline."""
    before = set(threading.enumerate())
    with listening(engine(root)) as listener:
        _write(root, port=listener.port)
        assert look_up_engine(ProjectPaths(root), timeout=5.0, deadline=30.0).outcome == ENGINE_THIS
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        left = [t for t in set(threading.enumerate()) - before if isinstance(t, threading.Timer)]
        if not left:
            break
        time.sleep(0.01)
    assert left == []
