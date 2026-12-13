"""The initialization progress snapshot and the early lock publish.

``POST /project/initialize`` publishes where it is while it runs and retains
the finished run's outcome, so a client whose transport gave up can read what
actually happened. The lock rides the store-create step rather than the end of
the route, which is what lets a window activating mid-initialization find this
daemon instead of spawning a second one.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openphysics import daemon as daemon_module
from openphysics import daemon_runtime
from openphysics.daemon import create_app
from openphysics.daemon_runtime import DaemonRuntime
from openphysics.project import ProjectPaths
from openphysics.service import BackendService


# Step 1 bedrock fields required by ``POST /project/initialize`` per
# ``daemon-api-contract.md`` §Project Lifecycle.
_INIT_PAYLOAD = {"provider": "claude_code", "assistant_orchestrator": "split"}

_STAGES = {
    "creating",
    "capabilities",
    "provider_setup",
    "composing",
    "finalize",
}


def _route_endpoint(app, path: str, method: str):
    for route in app.routes:
        if getattr(route, "path", None) == path and method.upper() in getattr(
            route, "methods", set()
        ):
            return route.endpoint
    raise AssertionError(f"Route {method} {path} not found")


def _record_stages(backend: BackendService, observed: list[str]) -> None:
    """Record every stage the run publishes, in order, still publishing it."""
    begin = backend._init_progress_begin
    stage = backend._init_progress_stage

    def recording_begin(client_request_id: str | None = None) -> None:
        begin(client_request_id)
        observed.append(str(backend.initialize_progress()["stage"]))

    def recording_stage(name: str) -> None:
        stage(name)
        observed.append(name)

    backend._init_progress_begin = recording_begin  # type: ignore[method-assign]
    backend._init_progress_stage = recording_stage  # type: ignore[method-assign]


def test_progress_is_inactive_before_any_initialization(project_root: Path) -> None:
    app = create_app(project_root=project_root)
    assert _route_endpoint(app, "/project/initialize/progress", "GET")() == {
        "active": False
    }


def test_progress_answers_before_the_project_exists(project_root: Path) -> None:
    """The route is due an answer on a pre-init daemon: the wizard polls it
    while the very call that creates the project is in flight."""
    client = TestClient(create_app(project_root=project_root))

    response = client.get("/project/initialize/progress")

    assert response.status_code == 200, response.text
    assert response.json() == {"active": False}
    assert not ProjectPaths(project_root).openphysics_dir.exists()


def test_progress_requires_the_bearer_token(project_root: Path) -> None:
    client = TestClient(create_app(project_root=project_root, auth_token="tok"))

    assert client.get("/project/initialize/progress").status_code == 401
    authorized = client.get(
        "/project/initialize/progress", headers={"Authorization": "Bearer tok"}
    )
    assert authorized.status_code == 200, authorized.text


def test_fresh_init_walks_every_stage_in_order(project_root: Path) -> None:
    backend = BackendService(project_root, process="daemon")
    observed: list[str] = []
    _record_stages(backend, observed)
    app = create_app(service=backend)

    _route_endpoint(app, "/project/initialize", "POST")(payload=_INIT_PAYLOAD)

    assert observed == [
        "creating",
        "capabilities",
        "provider_setup",
        "composing",
        "finalize",
    ]
    assert set(observed) == _STAGES


def test_reinit_skips_the_stages_whose_work_it_short_circuits(
    project_root: Path,
) -> None:
    """The host capability screen and the provider setup actions run once, at
    project creation. A re-initialization never reaches them, so those stages
    are simply absent — the display is label-based and renders what arrives."""
    backend = BackendService(project_root, process="daemon")
    app = create_app(service=backend)
    endpoint = _route_endpoint(app, "/project/initialize", "POST")
    endpoint(payload=_INIT_PAYLOAD)

    observed: list[str] = []
    _record_stages(backend, observed)
    endpoint(payload=_INIT_PAYLOAD)

    assert observed == ["creating", "composing", "finalize"]


def test_a_reinit_under_a_new_provider_names_the_setup_it_reruns(
    project_root: Path,
) -> None:
    """Switching harness on the Back path reruns the setup actions the fresh-init
    branch would have run. The poller sees the same stage either way."""
    backend = BackendService(project_root, process="daemon")
    app = create_app(service=backend)
    endpoint = _route_endpoint(app, "/project/initialize", "POST")
    endpoint(payload=_INIT_PAYLOAD)

    observed: list[str] = []
    _record_stages(backend, observed)
    endpoint(payload={**_INIT_PAYLOAD, "provider": "codex"})

    assert observed == [
        "creating",
        "provider_setup",
        "composing",
        "finalize",
    ]


def test_terminal_snapshot_retains_the_response_and_echoes_the_request_id(
    project_root: Path,
) -> None:
    backend = BackendService(project_root, process="daemon")
    app = create_app(service=backend)

    response = _route_endpoint(app, "/project/initialize", "POST")(
        payload={**_INIT_PAYLOAD, "client_request_id": "wizard-run-7"}
    )
    progress = _route_endpoint(app, "/project/initialize/progress", "GET")()

    assert progress["active"] is False
    assert progress["client_request_id"] == "wizard-run-7"
    assert progress["outcome"] == response


def test_a_refused_init_retains_its_refusal_as_the_outcome(
    project_root: Path, monkeypatch
) -> None:
    """A provider setup that fails answers ``ok: false`` rather than raising,
    and that answer is the run's outcome — a recovering client reads the
    refusal instead of guessing."""
    backend = BackendService(project_root, process="daemon")
    monkeypatch.setattr(
        backend,
        "run_provider_setup_action",
        lambda **_: (_ for _ in ()).throw(RuntimeError("no harness here")),
    )
    app = create_app(service=backend)

    response = _route_endpoint(app, "/project/initialize", "POST")(
        payload=_INIT_PAYLOAD
    )
    progress = _route_endpoint(app, "/project/initialize/progress", "GET")()

    assert response["ok"] is False
    assert progress == {"active": False, "outcome": response}


def test_an_unhandled_failure_leaves_no_outcome_to_read(
    project_root: Path, monkeypatch
) -> None:
    backend = BackendService(project_root, process="daemon")
    monkeypatch.setattr(
        BackendService,
        "request_compose",
        lambda self, **kwargs: (_ for _ in ()).throw(RuntimeError("compose exploded")),
    )
    app = create_app(service=backend)

    with pytest.raises(RuntimeError):
        _route_endpoint(app, "/project/initialize", "POST")(
            payload={**_INIT_PAYLOAD, "client_request_id": "wizard-run-8"}
        )

    assert _route_endpoint(app, "/project/initialize/progress", "GET")() == {
        "active": False
    }


def test_concurrent_initializations_do_not_interleave(project_root: Path) -> None:
    """Two requests against one daemon serialize on the owning service: the
    second run's first stage lands after the first run's outcome is retained,
    never inside it."""
    backend = BackendService(project_root, process="daemon")
    events: list[str] = []
    events_lock = threading.Lock()
    begin = backend._init_progress_begin
    finish = backend._init_progress_finish

    def recording_begin(client_request_id: str | None = None) -> None:
        with events_lock:
            events.append("begin")
        begin(client_request_id)

    def recording_finish(outcome: Any) -> None:
        finish(outcome)
        with events_lock:
            events.append("finish")

    backend._init_progress_begin = recording_begin  # type: ignore[method-assign]
    backend._init_progress_finish = recording_finish  # type: ignore[method-assign]
    endpoint = _route_endpoint(create_app(service=backend), "/project/initialize", "POST")

    threads = [
        threading.Thread(target=lambda: endpoint(payload=_INIT_PAYLOAD))
        for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)

    assert events == ["begin", "finish", "begin", "finish"]


def test_step2_publishes_pending_initialization_progress(project_root: Path, monkeypatch) -> None:
    backend = BackendService(project_root, process="daemon")
    backend.store.ensure_project()
    backend.paths.write_initialization_phase("stages")
    entered, release = threading.Event(), threading.Event()
    setup = backend.run_initial_provider_setup

    def held_setup():
        entered.set()
        assert release.wait(15)
        return setup()

    monkeypatch.setattr(backend, "run_initial_provider_setup", held_setup)
    http = TestClient(create_app(service=backend))
    progress_url = "/project/initialize/progress"
    with ThreadPoolExecutor(max_workers=1) as pool:
        commit = pool.submit(http.post, "/project/wizard-step2/commit", json={"client_request_id": "finish"})
        try:
            assert entered.wait(15)
            assert http.get(progress_url).json() == {
                "active": True, "stage": "provider_setup", "client_request_id": "finish",
            }
        finally:
            release.set()
        outcome = commit.result(timeout=30).json()

    assert outcome["ok"] is True
    assert http.get(progress_url).json() == {
        "active": False, "outcome": outcome, "client_request_id": "finish",
    }


def test_the_lock_is_published_before_the_slow_work_and_only_once(
    project_root: Path, monkeypatch
) -> None:
    """The lock rides the store-create step: by the time the capability screen
    runs, discovery can already find this daemon. One write serves the whole
    route — there is no second publish once the work finishes."""
    runtime = DaemonRuntime(
        project_root,
        host="127.0.0.1",
        port=34567,
        idle_timeout_seconds=900,
        lock_check_interval_seconds=1,
    )
    backend = BackendService(project_root, process="daemon")
    daemon_path = ProjectPaths(project_root).daemon_path
    published: list[str] = []
    write_lock = daemon_runtime.write_daemon_lock
    monkeypatch.setattr(
        daemon_runtime,
        "write_daemon_lock",
        lambda path, record: (published.append("write"), write_lock(path, record))[1],
    )
    seen_at_stage: dict[str, bool] = {}
    stage = backend._init_progress_stage

    def recording_stage(name: str) -> None:
        seen_at_stage[name] = daemon_path.exists()
        stage(name)

    backend._init_progress_stage = recording_stage  # type: ignore[method-assign]
    app = create_app(service=backend, runtime=runtime)

    _route_endpoint(app, "/project/initialize", "POST")(payload=_INIT_PAYLOAD)

    assert seen_at_stage["capabilities"] is True
    assert seen_at_stage["finalize"] is True
    assert published == ["write"]
