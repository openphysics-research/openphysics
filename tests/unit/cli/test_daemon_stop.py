"""The ``openphysics daemon stop`` CLI in this process.

``_run_daemon_stop`` reads the project-mode record at
``.openphysics/daemon.json`` and sends the shutdown request to the loopback
address allowed by the engine's host rule. It reports the path of a record
it cannot read. ``_run_daemon`` ends the command with 130
wherever in it an interrupt arrives.
"""

from __future__ import annotations

import argparse
from contextlib import nullcontext
import json
import os
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from openphysics import cli
from openphysics.cli import _run_daemon_stop
from tests.unit.daemon.engine_stand_ins import listening, respond


def _write_project_mode_lockfile(root: Path, *, port: object, **fields: object) -> None:
    openphysics_dir = root / ".openphysics"
    openphysics_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "host": "127.0.0.1",
        "pid": 99999,
        "port": port,
        "project_root": str(root),
        "started_at": "2026-05-24T00:00:00Z",
        "token": "tok",
    }
    record.update(fields)
    (openphysics_dir / "daemon.json").write_text(json.dumps(record), encoding="utf-8")


def test_guard_daemon_stop_posts_directly_from_its_record(project_root: Path, capsys) -> None:
    """Posts /admin/shutdown using the project-mode lockfile path. The lock
    stays in place, so the command is asked not to wait for its release."""
    with listening(respond("200 OK", b'{"ok": true}')) as listener:
        _write_project_mode_lockfile(project_root, port=listener.port)
        args = argparse.Namespace(stop_project_root=str(project_root), no_wait=True)
        rc = _run_daemon_stop(args)

    assert rc == 0
    assert [(r.method, r.path, r.headers.get("authorization")) for r in listener.requests] == [
        ("POST", "/admin/shutdown", "Bearer tok")
    ]
    assert capsys.readouterr().out == f"Requested daemon shutdown on 127.0.0.1:{listener.port}.\n"


def test_a_record_naming_another_host_is_sent_nothing(
    project_root: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    asked: list[str] = []

    def recorded(_handler: object, request: urllib.request.Request) -> None:
        asked.append(request.full_url)
        raise urllib.error.URLError(OSError("recorded"))

    monkeypatch.setattr(urllib.request.HTTPHandler, "http_open", recorded)
    _write_project_mode_lockfile(project_root, port=8765, host="192.0.2.1")

    rc = _run_daemon_stop(argparse.Namespace(stop_project_root=str(project_root), no_wait=True))

    assert rc == 1
    assert asked == []
    assert capsys.readouterr().err == (
        "The engine's record names the host 192.0.2.1. OpenPhysics stops "
        "engines at localhost, a dotted-decimal IPv4 address in 127.0.0.0/8, or ::1.\n"
    )


def test_a_record_naming_every_interface_is_stopped_at_the_loopback(
    project_root: Path, capsys
) -> None:
    with listening(respond("200 OK", b'{"ok": true}')) as listener:
        _write_project_mode_lockfile(project_root, port=listener.port, host="0.0.0.0")
        rc = _run_daemon_stop(
            argparse.Namespace(stop_project_root=str(project_root), no_wait=True)
        )

    assert rc == 0
    assert [r.headers["host"] for r in listener.requests] == [f"127.0.0.1:{listener.port}"]
    assert capsys.readouterr().out == f"Requested daemon shutdown on 127.0.0.1:{listener.port}.\n"


@pytest.mark.parametrize(
    "invalid_port", [lambda port: port + 65536, lambda port: f"{port}/x?y=", lambda port: [port],
                     lambda _: 0, lambda _: False],
    ids=["wraps", "path", "list", "zero", "false"],
)
def test_an_invalid_port_is_rejected_before_opening(
    project_root: Path, monkeypatch: pytest.MonkeyPatch, capsys, invalid_port
) -> None:
    asked = []

    def record(handler, request):
        asked.append(request.full_url)
        raise urllib.error.URLError(OSError("recorded"))

    monkeypatch.setattr(urllib.request.HTTPHandler, "http_open", record)
    _write_project_mode_lockfile(project_root, port=invalid_port(12345))
    lock = project_root / ".openphysics" / "daemon.json"

    assert _run_daemon_stop(argparse.Namespace(stop_project_root=str(project_root), no_wait=True)) == 1
    assert asked == []
    assert capsys.readouterr().err == f"The port in {lock} is not a port number.\n"


@pytest.mark.parametrize("include_null", [False, True])
def test_guard_a_missing_or_null_port_reads_as_missing(project_root: Path, capsys, include_null: bool) -> None:
    _write_project_mode_lockfile(project_root, port=None)
    lock = project_root / ".openphysics" / "daemon.json"
    if not include_null:
        record = json.loads(lock.read_text())
        del record["port"]
        lock.write_text(json.dumps(record))
    assert _run_daemon_stop(argparse.Namespace(stop_project_root=str(project_root), no_wait=True)) == 1
    assert capsys.readouterr().err == "Lockfile is missing the bound port.\n"


def _not_utf8(lock: Path) -> None:
    lock.write_bytes(b'{"port": 1, "host": "\xff\xfe"}')


def _nested(lock: Path) -> None:
    lock.write_bytes(b"[" * 100_000)


def _not_a_mapping(lock: Path) -> None:
    lock.write_text("[1, 2]")


@pytest.mark.parametrize(
    "write", [_not_utf8, _nested, _not_a_mapping], ids=["not-utf8", "nested", "not-a-mapping"]
)
def test_a_record_that_cannot_be_read_is_named_by_its_path(
    project_root: Path, capsys, write
) -> None:
    lock = project_root / ".openphysics" / "daemon.json"
    lock.parent.mkdir(parents=True)
    write(lock)

    rc = _run_daemon_stop(argparse.Namespace(stop_project_root=str(project_root), no_wait=True))

    assert rc == 1
    assert capsys.readouterr().err.startswith(f"Cannot read lockfile {lock}: ")


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0,
    reason="a directory that may not be searched needs a POSIX host and no root",
)
def test_a_record_under_a_directory_that_may_not_be_searched_is_named_by_its_path(
    project_root: Path, capsys
) -> None:
    """The record cannot be inspected: it is not taken for an absent one."""
    _write_project_mode_lockfile(project_root, port=8765)
    directory = project_root / ".openphysics"
    directory.chmod(0)
    try:
        rc = _run_daemon_stop(
            argparse.Namespace(stop_project_root=str(project_root), no_wait=True)
        )
    finally:
        directory.chmod(0o755)

    assert rc == 1
    assert capsys.readouterr().err == f"Cannot read lockfile {directory / 'daemon.json'}: Permission denied\n"


def test_daemon_stop_returns_error_when_no_lockfile(project_root: Path) -> None:
    args = argparse.Namespace(stop_project_root=str(project_root))
    rc = _run_daemon_stop(args)
    assert rc == 1


def test_stop_wait_compares_the_snapshot_it_read(
    project_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_project_mode_lockfile(project_root, port=8765)
    lock = project_root / ".openphysics" / "daemon.json"
    original = json.loads(lock.read_text())
    read = cli.read_daemon_lock

    def read_then_replace(path):
        snapshot = read(path)
        staged = path.with_suffix(".tmp")
        staged.write_text("{")
        staged.replace(path)
        return snapshot

    monkeypatch.setattr(cli, "read_daemon_lock", read_then_replace)
    assert cli._daemon_record_released(lock, original) is False
    assert lock.read_text() == "{"


@pytest.mark.parametrize("record", [{}, {"pid": 42, "port": 8765}])
def test_stop_wait_requires_a_replacement_engine_record(project_root: Path, record: dict) -> None:
    _write_project_mode_lockfile(project_root, port=8765)
    lock = project_root / ".openphysics" / "daemon.json"
    original = json.loads(lock.read_text())
    lock.write_text(json.dumps(record))
    assert cli._daemon_record_released(lock, original) is False


@pytest.mark.parametrize("command", ["init", "upgrade", "stop"])
@pytest.mark.parametrize("location", ["/canonical", "http://127.0.0.1:{port}/canonical", None, ""])
def test_cli_shims_explain_a_redirect_without_following_it(
    project_root: Path, monkeypatch: pytest.MonkeyPatch, capsys, command: str, location: str | None,
) -> None:
    with listening(respond("200 OK")) as target:
        location = location.format(port=target.port) if location is not None else None
        headers = f"Location: {location}\r\n" if location is not None else ""
        with listening(respond("307 Temporary Redirect", b"", headers)) as listener:
            _write_project_mode_lockfile(project_root, port=listener.port)
            monkeypatch.setattr(
                cli, "_transient_daemon",
                lambda *args, **kwargs: nullcontext((f"http://127.0.0.1:{listener.port}", {})),
            )
            if command == "init":
                assert cli._drive_init_via_daemon(project_root, {}) == 1
                path = "/project/initialize"
            elif command == "upgrade":
                assert cli._drive_upgrade_via_daemon(project_root, {}) == 1
                path = "/project/upgrade"
            else:
                args = argparse.Namespace(stop_project_root=str(project_root), no_wait=True)
                assert _run_daemon_stop(args) == 1
                path = "/admin/shutdown"
            assert [(request.method, request.path) for request in listener.requests] == [("POST", path)]
        assert target.accepted == 0
    prefix = "Shutdown request failed: " if command == "stop" else ""
    detail = f"the engine points to {location}" if location else "the engine points nowhere"
    assert capsys.readouterr().err == f"{prefix}HTTP 307: {detail}\n"


def test_foreground_daemon_reports_a_bind_failure(project_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def unable_to_bind(**kwargs):
        raise SystemExit(1)

    monkeypatch.setattr(cli, "run_daemon", unable_to_bind)
    monkeypatch.setattr(cli.signal, "signal", lambda *args: None)
    assert cli.main(["daemon", "--project-root", str(project_root)]) == 1


def test_an_interrupt_in_the_stop_ends_the_command_with_130(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def interrupted(_args: argparse.Namespace) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_run_daemon_stop", interrupted)
    try:
        rc = cli._run_daemon(argparse.Namespace(daemon_command="stop"))
    except KeyboardInterrupt:
        pytest.fail("the interrupt left `_run_daemon`")
    assert rc == 130
