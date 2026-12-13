"""Unit tests for the shared CLI transport helpers in ``cli_client``.

These cover the two review-fix code paths that previously had no direct test:
``render_result`` (the ``{ok:false}`` → exit-1 fix) and ``resolve_project_root``
(the global-vs-per-command ``--project-root`` resolution).
"""

from __future__ import annotations

import argparse
import io
import subprocess
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import pytest

import openphysics.cli_client as cli_client_module
from openphysics import cli
from openphysics.cli_client import (
    DaemonHTTPError,
    DaemonEndpoint,
    DaemonUnavailableError,
    _endpoint_from_lock,
    daemon_endpoint,
    render_result,
    request,
    resolve_project_root,
    stream_events,
)
from openphysics.daemon_runtime import DaemonLockRecord, write_daemon_lock
from openphysics.project import ProjectPaths
from tests.unit.daemon.engine_stand_ins import engine, listening, respond


@pytest.fixture(autouse=True)
def short_engine_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_client_module, "LOOKUP_TIMEOUT_SECONDS", 0.3)


def _capture(result, **kw) -> tuple[int, str]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = render_result(result, **kw)
    return code, buf.getvalue()


# ── render_result: the exit-code fix ────────────────────────────────────────


def test_render_result_ok_false_envelope_exits_1() -> None:
    code, out = _capture({"ok": False, "errors": ["bad"]})
    assert code == 1
    assert "bad" in out  # the rejection is still printed


def test_render_result_ok_true_exits_0() -> None:
    code, _ = _capture({"ok": True, "target": {"id": "T1"}})
    assert code == 0


def test_render_result_no_ok_key_exits_0() -> None:
    # A plain read payload (list, or a dict without `ok`) is a success.
    assert _capture([{"id": "T1"}])[0] == 0
    assert _capture({"research_question": "Q"})[0] == 0


def test_render_result_uses_formatter_else_json() -> None:
    _, rendered = _capture({"x": 1}, formatter=lambda r: f"FMT:{r['x']}")
    assert rendered.strip() == "FMT:1"
    _, as_json = _capture({"x": 1}, formatter=lambda r: "FMT", as_json=True)
    assert '"x": 1' in as_json  # --json forces raw JSON over the formatter


# ── resolve_project_root: the global-vs-per-command fix ─────────────────────


def _ns(**kw) -> argparse.Namespace:
    return argparse.Namespace(**kw)


def test_resolve_prefers_per_command_value() -> None:
    args = _ns(target_project_root="/cmd", project_root="/global")
    assert resolve_project_root(args, "target_project_root") == "/cmd"


def test_resolve_falls_back_to_global_when_per_command_unset() -> None:
    # The per-command flag defaults to None; the global (pre-subcommand) wins.
    args = _ns(target_project_root=None, project_root="/global")
    assert resolve_project_root(args, "target_project_root") == "/global"


def test_resolve_explicit_dot_is_honored_over_global() -> None:
    # An explicit `--project-root .` is a deliberate choice, not "unset".
    args = _ns(target_project_root=".", project_root="/global")
    assert resolve_project_root(args, "target_project_root") == "."


def test_resolve_defaults_to_dot_when_nothing_set() -> None:
    assert resolve_project_root(_ns(target_project_root=None, project_root=None), "target_project_root") == "."
    # Tolerates a namespace with no global attribute at all.
    assert resolve_project_root(_ns(target_project_root=None), "target_project_root") == "."


# ── _endpoint_from_lock: health-identity check + token read ─────────────────
#
# The engines are stand-ins on loopback ports (``engine_stand_ins``): the lookup
# and every request go through the opener of ``daemon_runtime``, not
# ``urlopen``.


def _write_lock(root: Path, *, port: int, token: str = "tok") -> None:
    write_daemon_lock(
        ProjectPaths(root).daemon_path,
        DaemonLockRecord(
            pid=1, port=port, project_root=str(root.resolve()),
            started_at="2026-01-01T00:00:00Z", token=token,
        ),
    )


def _project(tmp_path: Path, name: str = "proj") -> Path:
    root = tmp_path / name
    root.mkdir()
    return root.resolve()


def _calls(listener) -> list[tuple[str, str, str | None]]:
    return [(r.method, r.path, r.headers.get("authorization")) for r in listener.requests]


_UNAUTHORIZED = respond("401 Unauthorized", b'{"detail":"stale token"}')


def test_endpoint_from_lock_accepts_matching_identity(tmp_path: Path) -> None:
    root = _project(tmp_path)
    with listening(engine(root)) as listener:
        _write_lock(root, port=listener.port)
        endpoint = _endpoint_from_lock(root)
    assert endpoint is not None
    assert endpoint.port == listener.port
    assert endpoint.token == "tok"  # token carried from daemon.json


def test_endpoint_from_lock_rejects_mismatched_identity(tmp_path: Path) -> None:
    """A stale lock whose recorded port is now bound by a *different*
    project's daemon must not be trusted."""
    root = _project(tmp_path)
    other = _project(tmp_path, "other")
    with listening(engine(other)) as listener:
        _write_lock(root, port=listener.port)
        assert _endpoint_from_lock(root) is None
        assert _calls(listener) == [("GET", "/health", None)]


def test_request_refreshes_rotated_token_and_retries_once(tmp_path: Path) -> None:
    """A 401 is retried only after the fresh lock passes /health identity."""
    root = _project(tmp_path)
    with listening(engine(root, {"/target/update": _UNAUTHORIZED})) as old, \
            listening(engine(root)) as new:
        _write_lock(root, port=new.port, token="new-token")
        endpoint = DaemonEndpoint(
            host="127.0.0.1", port=old.port, project_root=root, token="old-token"
        )

        assert request(endpoint, "POST", "/target/update", body={"x": 1}) == {"ok": True}

    assert _calls(old) == [("POST", "/target/update", "Bearer old-token")]
    assert _calls(new) == [
        ("GET", "/health", None),
        ("POST", "/target/update", "Bearer new-token"),
    ]
    assert endpoint.port == new.port
    assert endpoint.token == "new-token"


def test_request_replays_only_once_when_refreshed_token_is_rejected(tmp_path: Path) -> None:
    root = _project(tmp_path)
    with listening(engine(root, {"/target/update": _UNAUTHORIZED})) as old, \
            listening(engine(root, {"/target/update": _UNAUTHORIZED})) as new:
        _write_lock(root, port=new.port, token="new-token")
        endpoint = DaemonEndpoint(
            host="127.0.0.1", port=old.port, project_root=root, token="old-token"
        )

        with pytest.raises(DaemonHTTPError) as exc_info:
            request(endpoint, "POST", "/target/update", body={"x": 1})

    assert exc_info.value.status == 401
    assert _calls(old) == [("POST", "/target/update", "Bearer old-token")]
    assert _calls(new) == [
        ("GET", "/health", None),
        ("POST", "/target/update", "Bearer new-token"),
    ]


def test_request_does_not_replay_against_a_different_project(tmp_path: Path) -> None:
    root = _project(tmp_path)
    other = _project(tmp_path, "other")
    with listening(engine(root, {"/graph": _UNAUTHORIZED})) as old, \
            listening(engine(other)) as foreign:
        _write_lock(root, port=foreign.port, token="new-token")
        endpoint = DaemonEndpoint(
            host="127.0.0.1", port=old.port, project_root=root, token="old-token"
        )

        with pytest.raises(DaemonUnavailableError, match="live, matching lock"):
            request(endpoint, "GET", "/graph")

    assert _calls(old) == [("GET", "/graph", "Bearer old-token")]
    assert _calls(foreign) == [("GET", "/health", None)]
    assert endpoint.port == old.port
    assert endpoint.token == "old-token"


def test_event_stream_refreshes_rotated_credentials_before_reconnecting(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path)
    events = respond(
        "200 OK", b"event: targets_changed\ndata: {}\n\n", "Content-Type: text/event-stream\r\n"
    )
    with listening(engine(root, {"/events": _UNAUTHORIZED})) as old, \
            listening(engine(root, {"/events": events})) as new:
        _write_lock(root, port=new.port, token="new-token")
        endpoint = DaemonEndpoint(
            host="127.0.0.1", port=old.port, project_root=root, token="old-token"
        )

        stream = stream_events(endpoint, timeout=10.0)
        try:
            assert next(stream) == "targets_changed"
        finally:
            stream.close()

    assert _calls(old) == [("GET", "/events", "Bearer old-token")]
    assert _calls(new)[:2] == [
        ("GET", "/health", None),
        ("GET", "/events", "Bearer new-token"),
    ]


def test_transient_cleanup_shuts_down_only_the_daemon_it_spawned(
    tmp_path: Path, monkeypatch
) -> None:
    """An in-command credential refresh must not redirect cleanup to a takeover."""
    root = _project(tmp_path)
    process = object()
    terminated: list[object] = []
    with listening(engine(root)) as spawned_engine, listening(engine(root)) as replacement:
        spawned = DaemonEndpoint(
            host="127.0.0.1", port=spawned_engine.port, project_root=root,
            token="owned-token",
        )
        monkeypatch.setattr(cli_client_module, "_endpoint_from_lock", lambda _root: None)
        monkeypatch.setattr(
            cli_client_module,
            "_spawn_transient_daemon",
            lambda _root: (spawned, process),
        )
        monkeypatch.setattr(
            cli_client_module, "_terminate", lambda child: terminated.append(child)
        )

        with daemon_endpoint(root) as endpoint:
            endpoint.port = replacement.port
            endpoint.token = "replacement-token"

    assert _calls(spawned_engine) == [("POST", "/admin/shutdown", "Bearer owned-token")]
    assert replacement.accepted == 0
    assert terminated == [process]


def test_the_init_and_upgrade_transport_uses_a_bracketed_ready_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    process = SimpleNamespace(
        stdout=io.StringIO('OPENPHYSICS_DAEMON_READY {"host": "::1", "port": 12345}\n'),
        wait=lambda **_: None,
    )
    shutdown = []

    def open_request(request, **_):
        shutdown.append(request.full_url)
        return io.BytesIO()

    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(cli, "engine_opener", lambda: SimpleNamespace(open=open_request))
    with cli._transient_daemon(tmp_path) as (base, _):
        assert base == "http://[::1]:12345"
    assert shutdown == ["http://[::1]:12345/admin/shutdown"]
