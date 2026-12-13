from fastapi.testclient import TestClient
import pytest

from openphysics.daemon import create_app
from openphysics.daemon_runtime import DaemonRuntime
from openphysics.layout.coordinator import OwnershipLost
from openphysics.service import BackendService


def test_layout_reads_do_not_start_coordinator_and_activate_reports_missing_binary(project_root, monkeypatch, tmp_path):
    monkeypatch.setenv("OPENPHYSICS_BACKEND_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OPENPHYSICS_LAYOUT_EXECUTABLE", str(tmp_path / "absent"))
    backend = BackendService(project_root)
    backend.initialize_project()
    app = create_app(service=backend)
    client = TestClient(app)
    for _ in range(3):
        assert client.get("/graph").status_code == 200
        result = client.get("/graph/layout")
        assert result.status_code == 200
        assert result.json()["status"] == "unavailable"
    service = app.state.layout_service
    assert service.coordinator is None
    assert not (tmp_path / "home" / "cache" / "layout").exists()
    assert client.post("/graph/layout/activate", json={"client_id":"test"}).status_code == 503
    assert client.post("/graph/layout/activate", json={}).status_code == 400
    assert client.post("/graph/layout/recompute", json={"client_id":"test"}).status_code == 503
    assert client.post("/graph/layout/recompute", json={}).status_code == 400


def test_recompute_route_validates_client_and_returns_retained_scene(project_root, monkeypatch, tmp_path):
    monkeypatch.setenv("OPENPHYSICS_BACKEND_HOME", str(tmp_path / "home"))
    backend = BackendService(project_root)
    backend.initialize_project()
    app = create_app(service=backend)
    service = app.state.layout_service
    requests = []
    retained = {"status": "running", "generation": "1", "geometry": {"generation": "1"}}
    monkeypatch.setattr(service, "recompute", requests.append)
    monkeypatch.setattr(service, "read", lambda: retained)
    client = TestClient(app)
    response = client.post("/graph/layout/recompute", json={"client_id": "viewer"})
    assert response.status_code == 200
    assert response.json() == retained
    assert requests == ["viewer"]
    for client_id in (None, "", 1, "x" * 201):
        response = client.post("/graph/layout/recompute", json={"client_id": client_id})
        assert response.status_code == 400
    assert requests == ["viewer"]


def test_runtime_registration_is_lazy_validated_and_retries_are_durable(project_root, monkeypatch, tmp_path):
    import json
    import sys
    monkeypatch.setenv("OPENPHYSICS_BACKEND_HOME", str(tmp_path / "home"))
    backend = BackendService(project_root)
    app = create_app(service=backend)
    client = TestClient(app)
    payload = {"node_executable": sys.executable, "electron": False, "idle_timeout_minutes": 180}
    assert client.post("/graph/layout/runtime", json=payload).json() == {"ok": True}
    directory = tmp_path / "home" / "cache" / "layout" / "execution"
    config = json.loads((directory / "runtime.json").read_bytes())
    assert config["idle_timeout_minutes"] == 180 and config["retry"] is None
    assert not (directory / "broker.json").exists()
    assert app.state.layout_service.coordinator is None
    assert client.post("/graph/layout/runtime", json={**payload, "retry_native": True}).status_code == 200
    retried = json.loads((directory / "runtime.json").read_bytes())["retry"]
    assert isinstance(retried, str) and len(retried) == 32
    assert client.post("/graph/layout/runtime", json={**payload, "idle_timeout_minutes": 1}).status_code == 200
    assert json.loads((directory / "runtime.json").read_bytes())["retry"] == retried
    for invalid in ({"node_executable": "relative"}, {"idle_timeout_minutes": 0},
                    {"idle_timeout_minutes": True}, {"electron": "yes"}, {"retry_native": 1}):
        assert client.post("/graph/layout/runtime", json={**payload, **invalid}).status_code == 400


def test_other_project_registration_cannot_overwrite_manual_retry(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    import sys
    import threading
    from openphysics.layout import daemon

    monkeypatch.setenv("OPENPHYSICS_BACKEND_HOME", str(tmp_path / "home"))
    ordinary, manual = daemon.LayoutService(None), daemon.LayoutService(None)
    payload = {"node_executable": sys.executable}
    ordinary.configure_runtime(payload)
    read_config = daemon.runtime_config
    read_complete, release_read, retry_started = (threading.Event() for _ in range(3))

    def pause_ordinary_read(directory):
        value = read_config(directory)
        if threading.current_thread().name.startswith("ordinary"):
            read_complete.set()
            assert release_read.wait(5)
        return value

    def retry():
        retry_started.set()
        manual.configure_runtime({**payload, "retry_native": True})

    monkeypatch.setattr(daemon, "runtime_config", pause_ordinary_read)
    with (ThreadPoolExecutor(max_workers=1, thread_name_prefix="ordinary") as first,
          ThreadPoolExecutor(max_workers=1) as second):
        registration = first.submit(ordinary.configure_runtime, payload)
        try:
            assert read_complete.wait(5)
            retry_request = second.submit(retry)
            assert retry_started.wait(5)
            # A different service's process-local lock does not protect this
            # transaction. The shared OS lock must keep the retry behind it.
            with pytest.raises(TimeoutError):
                retry_request.result(timeout=.1)
        finally:
            release_read.set()
        registration.result(timeout=5)
        retry_request.result(timeout=5)
    nonce = read_config(ordinary.execution_directory)["retry"]
    assert isinstance(nonce, str) and len(nonce) == 32
    ordinary.configure_runtime(payload)
    assert read_config(ordinary.execution_directory)["retry"] == nonce


def test_corrupt_installed_native_receipt_prevents_launch(project_root, monkeypatch, tmp_path):
    import json
    from openphysics.layout.daemon import LayoutService
    monkeypatch.setenv("OPENPHYSICS_BACKEND_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("OPENPHYSICS_LAYOUT_EXECUTABLE", raising=False)
    native = tmp_path / "home" / "venv" / "native" / "layout-native"
    native.parent.mkdir(parents=True)
    native.write_bytes(b"not the declared artifact")
    (native.parent / "manifest.json").write_text(json.dumps({"target": "linux-x64", "sha256": "0" * 64}))
    backend = BackendService(project_root)
    backend.initialize_project()
    service = LayoutService(backend)
    with pytest.raises(ValueError, match="checksum"):
        service.activate("viewer")
    assert service.coordinator is None


def test_runtime_fence_uses_actual_takeover_lock(project_root):
    import pytest
    backend = BackendService(project_root)
    backend.initialize_project()
    old, new = [DaemonRuntime(project_root, host="127.0.0.1", port=port,
                              idle_timeout_seconds=0, lock_check_interval_seconds=1)
                for port in (8001,8002)]
    old.publish_lock_if_initialized()
    with old.layout_ownership():
        pass
    new.publish_lock_if_initialized()
    with pytest.raises(OwnershipLost):
        with old.layout_ownership():
            pytest.fail("superseded owner entered publication")
    with new.layout_ownership():
        pass
    new.cleanup_lock()
