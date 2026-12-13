"""A daemon told to stop never takes the project's lock.

The respawn storm's fourth link: uvicorn's SIGTERM handler only sets
`should_exit`, and nothing in its `startup()` checks the flag before setting
`started`. So a child the extension had given up on and signalled still
reached `run_daemon`'s publish, wrote `daemon.json`, printed its ready line —
evicting the daemon the user was working against, which self-reaps on a lock
that is not its own — and only then shut itself down. Every spawn therefore
replaced a working daemon with one about to exit
(`daemon-respawn-storm-when-startup-outlasts-the-ready-deadline`).
"""

from __future__ import annotations

import asyncio
import json
import sys
import types
from pathlib import Path

import pytest

from openphysics import daemon as daemon_module
from openphysics.daemon_runtime import READY_PREFIX, DaemonRuntime, read_daemon_lock


class _FakeServer:
    """Enough of `uvicorn.Server` for `run_daemon`'s own control flow.

    The lifespan is not what is under test here; the flag the serve loop
    carries when the bind completes is.
    """

    def __init__(self, config, *, should_exit: bool, bind_error: OSError | None = None) -> None:
        self.config = config
        self.started = False
        self.should_exit = should_exit
        self.bind_error = bind_error
        self.servers: list[object] = []

    async def serve(self) -> None:
        if self.bind_error is not None:
            raise self.bind_error
        self.started = True
        # A real serve returns once `should_exit` is honored; here it settles
        # immediately so `run_daemon` can fall through to its `finally`.
        await asyncio.sleep(0)


def _install_fake_uvicorn(
    monkeypatch: pytest.MonkeyPatch, *, should_exit: bool, bind_error: OSError | None = None
) -> None:
    module = types.ModuleType("uvicorn")

    class _Config:
        def __init__(self, app, **kwargs) -> None:
            self.app = app
            self.kwargs = kwargs

    module.Config = _Config  # type: ignore[attr-defined]
    module.Server = lambda config: _FakeServer(  # type: ignore[attr-defined]
        config, should_exit=should_exit, bind_error=bind_error
    )
    monkeypatch.setitem(sys.modules, "uvicorn", module)


def _run(project_root: Path, capsys, monkeypatch, *, should_exit: bool):
    _install_fake_uvicorn(monkeypatch, should_exit=should_exit)
    # `create_app`'s lifespan never runs under the fake server, so the app is
    # only constructed; keep it cheap.
    monkeypatch.setattr(daemon_module, "create_app", lambda *a, **k: _App())
    asyncio.run(
        daemon_module.run_daemon(project_root=project_root, host="127.0.0.1", port=0)
    )
    return capsys.readouterr().out


class _App:
    """A stand-in for the FastAPI app: `run_daemon` only stashes the server."""

    class _State:
        pass

    def __init__(self) -> None:
        self.state = _App._State()


@pytest.mark.parametrize("should_exit", [False, True])
def test_the_lock_and_the_ready_line_follow_should_exit(
    should_exit: bool, project_root: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openphysics.daemon_runtime import DaemonRuntime
    from openphysics.service import BackendService

    BackendService(project_root).initialize_project()
    lock = project_root / ".openphysics" / "daemon.json"
    lock.unlink(missing_ok=True)
    # `run_daemon`'s own `finally` unlinks the lock again, so the published
    # record is not observable on disk after the run: count the publish.
    published: list[bool] = []
    real_publish = DaemonRuntime.publish_lock_if_initialized
    monkeypatch.setattr(
        DaemonRuntime,
        "publish_lock_if_initialized",
        lambda self: published.append(True) or real_publish(self),
    )

    out = _run(project_root, capsys, monkeypatch, should_exit=should_exit)

    if should_exit:
        assert published == [], (
            "a process already told to stop must not publish the lock a live "
            "daemon self-reaps on"
        )
        assert not lock.exists()
        assert "OPENPHYSICS_DAEMON_READY" not in out
    else:
        assert published == [True]
        assert "OPENPHYSICS_DAEMON_READY" in out


@pytest.mark.parametrize(
    ("host", "addresses", "expected"),
    [
        ("127.1", [("127.0.0.1", 54321)], ("127.0.0.1", 54321)),
        ("localhost", [("::1", 54321, 0, 0), ("127.0.0.1", 12345)], ("::1", 54321)),
        pytest.param("localhost", [], ("localhost", 4321), id="guard-fallback"),
        pytest.param("0.0.0.0", [("0.0.0.0", 54321)], ("0.0.0.0", 54321), id="guard-ipv4-wildcard"),
        pytest.param("::", [("::", 54321, 0, 0)], ("::", 54321), id="guard-ipv6-wildcard"),
    ],
)
def test_the_lock_and_ready_line_report_one_bound_address(
    project_root: Path, capsys, monkeypatch: pytest.MonkeyPatch, host, addresses, expected
) -> None:
    _install_fake_uvicorn(monkeypatch, should_exit=False)
    uvicorn = sys.modules["uvicorn"]
    server_factory = uvicorn.Server

    def server_with_sockets(config):
        server = server_factory(config)
        sockets = [types.SimpleNamespace(getsockname=lambda address=address: address) for address in addresses]
        server.servers = [types.SimpleNamespace(sockets=sockets)]
        return server

    monkeypatch.setattr(uvicorn, "Server", server_with_sockets)
    monkeypatch.setattr(daemon_module, "create_app", lambda *a, **k: _App())
    paths = project_root / ".openphysics"
    paths.mkdir(exist_ok=True)
    (paths / "config.json").write_text("{}")
    (paths / "graph.db").touch()
    published = []
    real_publish = DaemonRuntime.publish_lock_if_initialized

    def publish(runtime):
        did_publish = real_publish(runtime)
        published.append((read_daemon_lock(runtime.paths.daemon_path), runtime.log_context()))
        return did_publish

    monkeypatch.setattr(DaemonRuntime, "publish_lock_if_initialized", publish)
    asyncio.run(daemon_module.run_daemon(project_root=project_root, host=host, port=4321))
    ready = json.loads(capsys.readouterr().out.removeprefix(READY_PREFIX))
    [(record, context)] = published
    for data in (ready, record, context):
        assert (data["host"], data["port"]) == expected


def test_guard_a_failed_bind_publishes_no_readiness(
    project_root: Path, capsys, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_uvicorn(monkeypatch, should_exit=False, bind_error=OSError("address in use"))
    monkeypatch.setattr(daemon_module, "create_app", lambda *a, **k: _App())
    monkeypatch.setattr(
        DaemonRuntime, "publish_lock_if_initialized",
        lambda self: pytest.fail("the failed bind tried to publish a record"),
    )
    paths = project_root / ".openphysics"
    paths.mkdir(exist_ok=True)
    (paths / "config.json").write_text("{}")
    (paths / "graph.db").touch()
    with pytest.raises(OSError, match="address in use"):
        asyncio.run(daemon_module.run_daemon(project_root=project_root))
    assert not (paths / "daemon.json").exists()
    assert READY_PREFIX not in capsys.readouterr().out


@pytest.mark.parametrize("entry", ["module", "cli"])
def test_serving_record_outlives_process_cleanup(project_root, monkeypatch, entry):
    import atexit
    from openphysics import cli
    from openphysics import authoring_mode

    marker = authoring_mode.marker_path(project_root)
    marker.parent.mkdir(exist_ok=True)
    marker.write_text(json.dumps({"kind": authoring_mode.MARKER_KIND}))
    record = authoring_mode.authoring_daemon_lock_path(project_root)
    _install_fake_uvicorn(monkeypatch, should_exit=False)
    monkeypatch.setattr(daemon_module, "create_app", lambda *a, **k: _App())
    monkeypatch.setattr(daemon_module.signal, "signal", lambda *args: None)
    cleanups = []
    # Capture the serving process's exit handler without leaving it on pytest's process.
    monkeypatch.setattr(atexit, "register", cleanups.append)
    actual_wipe = authoring_mode.wipe_tmp
    observed = []

    def wipe(root):
        observed.append(record.is_file())
        actual_wipe(root)

    monkeypatch.setattr(authoring_mode, "wipe_tmp", wipe)
    args = ["--project-root", str(project_root)]
    assert (daemon_module.main(args) if entry == "module" else cli.main(["daemon", *args])) == 0
    assert record.is_file()
    for cleanup in reversed(cleanups):
        cleanup()
    assert observed == [False, True]  # startup, then final authoring scratch cleanup
    assert not record.exists()
