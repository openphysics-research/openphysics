"""A provider setup action runs under the project's compose mutex.

``run_provider_setup_action`` makes its one call of the adapter's action under
``_compose_mutex``, so two actions of one project, or an action and a compose
or an upgrade, never write its harness files at once. An action asked through
``POST /provider/setup-action``, and the setup of a switch asked through
``POST /settings/provider``, wait ``_SETUP_ACTION_LOCK_WAIT_SECONDS`` in all; an
initialization keeps the mutex's own wait. An expired wait raises
``ComposeLockTimeout``, the action not run: the action's route answers 400
with its message, a switch answers the message as its setup's error, and an
initialization as its ``_provider_setup`` error.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openphysics import daemon as daemon_module
from openphysics import service as service_module
from openphysics.daemon import create_app
from openphysics.providers.base import SetupActionResult
from openphysics.providers.claude_code import ClaudeCodeAdapter
from openphysics.providers.codex import CodexAdapter
from openphysics.service import BackendService

_ACTION = "claude_code.create_mcp_config"
_INIT_PAYLOAD = {"provider": "claude_code", "assistant_orchestrator": "split"}


def _process_lock_message(seconds: str) -> str:
    return (
        f"Timed out waiting for this process's compose lock ({seconds}s); another "
        "compose, upgrade or setup action is still running."
    )


class _Recorder:
    """A fake of the adapter's action: it records when each run starts and
    ends, and takes ``hold`` seconds."""

    def __init__(self, hold: float = 0.0) -> None:
        self.hold = hold
        self.spans: list[tuple[float, float]] = []
        self._guard = threading.Lock()

    def install(self, monkeypatch: pytest.MonkeyPatch, adapter: type) -> None:
        recorder = self

        def run_setup_action(self, action_id: str, project_root: Path) -> SetupActionResult:
            start = time.monotonic()
            time.sleep(recorder.hold)
            with recorder._guard:
                recorder.spans.append((start, time.monotonic()))
            return SetupActionResult(action_id=action_id, message="recorded")

        monkeypatch.setattr(adapter, "run_setup_action", run_setup_action)


@pytest.fixture()
def backend(project_root: Path) -> BackendService:
    service = BackendService(project_root, process="daemon")
    service.initialize_project()
    return service


def test_an_action_waits_for_the_compose_lock_and_runs_once_it_is_released(
    backend: BackendService, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = _Recorder()
    recorder.install(monkeypatch, ClaudeCodeAdapter)
    backend._compose_lock.acquire()
    answered: list[Any] = []
    worker = threading.Thread(
        target=lambda: answered.append(backend.run_provider_setup_action(action_id=_ACTION)),
        daemon=True,
    )
    worker.start()
    time.sleep(0.5)
    assert recorder.spans == [], "the action ran while a compose held the lock"
    released = time.monotonic()
    backend._compose_lock.release()
    worker.join(10)
    assert not worker.is_alive()
    [(start, _end)] = recorder.spans
    assert start >= released
    assert answered and answered[0]["message"] == "recorded"


def test_two_actions_started_together_never_overlap(
    backend: BackendService, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = _Recorder(hold=0.3)
    recorder.install(monkeypatch, ClaudeCodeAdapter)
    barrier = threading.Barrier(2)

    def run() -> None:
        barrier.wait()
        backend.run_provider_setup_action(action_id=_ACTION)

    workers = [threading.Thread(target=run, daemon=True) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(10)
    assert len(recorder.spans) == 2
    first, second = sorted(recorder.spans)
    assert first[1] <= second[0], f"the two runs overlapped: {recorder.spans}"


def test_a_compose_waits_for_an_action_that_holds_the_lock(
    backend: BackendService, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = threading.Event()
    leave = threading.Event()

    def run_setup_action(self, action_id: str, project_root: Path) -> SetupActionResult:
        entered.set()
        leave.wait(10)
        return SetupActionResult(action_id=action_id, message="held")

    monkeypatch.setattr(ClaudeCodeAdapter, "run_setup_action", run_setup_action)
    worker = threading.Thread(
        target=lambda: backend.run_provider_setup_action(action_id=_ACTION), daemon=True
    )
    worker.start()
    assert entered.wait(10)
    # The action holds the mutex: the lock a compose takes first is not free.
    assert backend._compose_lock.acquire(timeout=0.2) is False
    leave.set()
    worker.join(10)
    assert backend._compose_lock.acquire(timeout=5) is True
    backend._compose_lock.release()


def test_a_wait_that_expires_answers_400_after_its_bound_and_the_action_is_not_run(
    backend: BackendService, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = _Recorder()
    recorder.install(monkeypatch, ClaudeCodeAdapter)
    monkeypatch.setattr(daemon_module, "_SETUP_ACTION_LOCK_WAIT_SECONDS", 1.0)
    client = TestClient(create_app(service=backend))
    backend._compose_lock.acquire()
    try:
        started = time.monotonic()
        response = client.post("/provider/setup-action", json={"action_id": _ACTION})
        waited = time.monotonic() - started
    finally:
        backend._compose_lock.release()
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == _process_lock_message("1")
    assert 1.0 <= waited < 10.0
    assert recorder.spans == []


def test_the_route_s_bound_is_25_seconds() -> None:
    assert daemon_module._SETUP_ACTION_LOCK_WAIT_SECONDS == 25.0


def test_a_switch_whose_setup_meets_a_held_lock_answers_the_wait_as_its_error(
    backend: BackendService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The provider has changed whatever its setup did, so the switch answers
    200 with the expired wait as its setup's error, no action having run."""
    recorder = _Recorder()
    recorder.install(monkeypatch, CodexAdapter)
    monkeypatch.setattr(daemon_module, "_SETUP_ACTION_LOCK_WAIT_SECONDS", 1.0)
    monkeypatch.setattr(BackendService, "request_compose", lambda self, **kwargs: None)
    client = TestClient(create_app(service=backend))
    backend._compose_lock.acquire()
    try:
        started = time.monotonic()
        response = client.post("/settings/provider", json={"provider": "codex"})
        waited = time.monotonic() - started
    finally:
        backend._compose_lock.release()
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["provider"] == "codex"
    assert body["provider_setup"] == {"results": [], "error": _process_lock_message("1")}
    assert 1.0 <= waited < 10.0
    assert recorder.spans == []


def test_a_switch_passes_under_the_lock(
    backend: BackendService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(BackendService, "request_compose", lambda self, **kwargs: None)
    client = TestClient(create_app(service=backend))
    response = client.post("/settings/provider", json={"provider": "codex"})
    assert response.status_code == 200, response.text
    setup = response.json()["provider_setup"]
    assert setup["error"] is None
    assert [result["action_id"] for result in setup["results"]] == ["fix_mcp_routing"]


def test_an_initialization_passes_under_the_lock(project_root: Path) -> None:
    client = TestClient(create_app(project_root=project_root))
    response = client.post("/project/initialize", json=_INIT_PAYLOAD)
    assert response.status_code == 200, response.text
    assert response.json().get("initialized") is True
    assert (project_root / ".mcp.json").is_file()


def test_an_initialization_whose_setup_meets_a_held_lock_answers_the_wait(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The initialization keeps the mutex's own wait, here shortened; an
    expired one is the initialization's ``_provider_setup`` error."""
    recorder = _Recorder()
    recorder.install(monkeypatch, ClaudeCodeAdapter)
    monkeypatch.setattr(service_module, "_COMPOSE_LOCK_TIMEOUT_SECONDS", 1.0)
    backend = BackendService(project_root, process="daemon")
    client = TestClient(create_app(service=backend))
    backend._compose_lock.acquire()
    try:
        started = time.monotonic()
        response = client.post("/project/initialize", json=_INIT_PAYLOAD)
        waited = time.monotonic() - started
    finally:
        backend._compose_lock.release()
    assert response.status_code == 200, response.text
    assert response.json() == {
        "ok": False,
        "errors": [{"field": "_provider_setup", "message": _process_lock_message("1")}],
    }
    assert waited >= 1.0
    assert recorder.spans == []


def test_a_re_initialization_under_another_provider_meets_a_held_lock_the_same_way(
    backend: BackendService, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = _Recorder()
    recorder.install(monkeypatch, CodexAdapter)
    monkeypatch.setattr(service_module, "_COMPOSE_LOCK_TIMEOUT_SECONDS", 1.0)
    client = TestClient(create_app(service=backend))
    backend._compose_lock.acquire()
    try:
        response = client.post(
            "/project/initialize", json={**_INIT_PAYLOAD, "provider": "codex"}
        )
    finally:
        backend._compose_lock.release()
    assert response.status_code == 200, response.text
    assert response.json() == {
        "ok": False,
        "errors": [{"field": "_provider_setup", "message": _process_lock_message("1")}],
    }
    assert recorder.spans == []


def test_an_expired_wait_is_logged_as_a_warning_and_drops_no_cache(
    backend: BackendService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The action has not run, so nothing it reports on has changed."""
    recorder = _Recorder()
    recorder.install(monkeypatch, ClaudeCodeAdapter)
    logged: dict[str, list[str]] = {"warning": [], "error": []}
    for level in logged:
        monkeypatch.setattr(
            backend.logger,
            level,
            lambda source, event, *args, _level=level, **kwargs: logged[_level].append(event),
        )
    dropped: list[str] = []
    monkeypatch.setattr(
        backend, "invalidate_readiness_report", lambda *args, **kwargs: dropped.append("readiness")
    )
    attention = object()
    backend._attention_cache = attention  # type: ignore[assignment]
    backend._compose_lock.acquire()
    try:
        with pytest.raises(service_module.ComposeLockTimeout):
            backend.run_provider_setup_action(action_id=_ACTION, lock_wait=0.3)
    finally:
        backend._compose_lock.release()
    assert logged["warning"] == ["provider_setup_action_lock_wait_expired"]
    assert logged["error"] == []
    assert dropped == []
    assert backend._attention_cache is attention
    assert recorder.spans == []


def test_the_bound_is_counted_from_the_methods_entry(
    backend: BackendService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The harness version's probe comes before the lock, inside the bound."""
    recorder = _Recorder()
    recorder.install(monkeypatch, ClaudeCodeAdapter)
    monkeypatch.setattr(
        BackendService, "_resolve_harness_version", lambda self, *args, **kwargs: time.sleep(1.0)
    )
    backend._compose_lock.acquire()
    try:
        started = time.monotonic()
        with pytest.raises(service_module.ComposeLockTimeout) as raised:
            backend.run_provider_setup_action(action_id=_ACTION, lock_wait=2.0)
        waited = time.monotonic() - started
    finally:
        backend._compose_lock.release()
    assert str(raised.value) == _process_lock_message("2")
    assert 2.0 <= waited < 2.8
    assert recorder.spans == []


def test_the_project_lock_waits_what_is_left_of_the_bound(
    backend: BackendService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another process holds the project's file lock; this process's lock is
    freed after a second, and the file lock's wait is what is left of the
    bound, not the bound again."""
    from openphysics.oscompat import FileLock

    recorder = _Recorder()
    recorder.install(monkeypatch, ClaudeCodeAdapter)
    held = FileLock(backend.paths.openphysics_dir / "compose.lock", timeout_seconds=5)
    backend._compose_lock.acquire()
    release = threading.Timer(1.0, backend._compose_lock.release)
    with held.acquire():
        release.start()
        try:
            started = time.monotonic()
            with pytest.raises(service_module.ComposeLockTimeout) as raised:
                backend.run_provider_setup_action(action_id=_ACTION, lock_wait=2.0)
            waited = time.monotonic() - started
        finally:
            release.join()
    assert str(raised.value) == (
        "Timed out waiting for the project's compose lock (2s); another OpenPhysics "
        "process is writing this project's harness files."
    )
    assert 2.0 <= waited < 2.8
    assert recorder.spans == []
