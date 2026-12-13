"""Daemon startup migrates a database persisted by an older release.

Installing a new build replaces the code but not the project's ``graph.db``;
the daemon's first start after the upgrade is where the two meet. The
properties under test: a stale stamp is migrated to the running schema before
the version transition is recorded (which needs migrated tables); a current
database is left alone; and a migration failure costs the migration and an
error row, not the boot — readiness keeps reporting the mismatch.
"""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.errors import SchemaVersionMismatchError
from openphysics.logging import read_log_records
from openphysics.service import BackendService
from openphysics.store.migration import SCHEMA_VERSION


@pytest.fixture(autouse=True)
def _fast_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENPHYSICS_SUPPRESS_AUTONOMOUS_COMPOSE", "1")


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root, process="daemon")
    service.initialize_project()
    return service


def _start_daemon(
    project_root: Path, *, service: BackendService | None = None
) -> None:
    app = create_app(project_root=project_root, service=service)

    async def run() -> None:
        async with app.router.lifespan_context(app):
            return None

    asyncio.run(run())


def _records(service: BackendService, event: str) -> list[dict]:
    return [
        record
        for record in read_log_records(service.paths)
        if record["event"] == event
    ]


def _stamp(service: BackendService, version: int) -> None:
    with sqlite3.connect(service.paths.db_path) as conn:
        conn.execute(f"PRAGMA user_version = {version}")
        conn.commit()


def _stamped(service: BackendService) -> int:
    with sqlite3.connect(service.paths.db_path) as conn:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])


def test_startup_migrates_a_stale_database_before_recording_the_transition(
    project_root: Path,
) -> None:
    service = _service(project_root)
    _stamp(service, 1)
    with sqlite3.connect(service.paths.db_path) as conn:
        conn.execute("DROP TABLE version_transitions")
        conn.commit()

    _start_daemon(project_root, service=service)

    assert _stamped(service) == SCHEMA_VERSION
    migrated = _records(service, "schema_migrated")
    assert len(migrated) == 1
    assert migrated[0]["context"]["from_version"] == 1
    assert migrated[0]["context"]["to_version"] == SCHEMA_VERSION
    # The transition write follows the migration, so its table is back.
    assert len(service.store.list_version_transitions()) == 1
    assert _records(service, "version_transition_record_failed") == []


def test_a_current_database_starts_without_a_migration(
    project_root: Path,
) -> None:
    service = _service(project_root)

    _start_daemon(project_root, service=service)

    assert _stamped(service) == SCHEMA_VERSION
    assert _records(service, "schema_migrated") == []


def test_a_migration_failure_still_lets_the_daemon_boot(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    _stamp(service, 1)

    def _fail() -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(service.store, "ensure_project", _fail)

    _start_daemon(project_root, service=service)

    assert _stamped(service) == 1
    failures = _records(service, "schema_migration_failed")
    assert len(failures) == 1
    assert failures[0]["level"] == "error"
    assert failures[0]["context"]["exception_type"] == "OperationalError"
    assert _records(service, "daemon_started")
    assert _records(service, "daemon_stopped")


@pytest.mark.parametrize("version", [SCHEMA_VERSION - 1, SCHEMA_VERSION + 1])
def test_an_incompatible_stamp_closes_graph_routes_and_startup_writes(project_root, monkeypatch, version):
    service = _service(project_root)
    service.store.store_node(
        label="LEAF", description="d", content="c", actor="human",
        variables_introduced=[], variables_used=[], assumptions=[],
    )
    _stamp(service, version)
    service.paths.migration_lock_path.mkdir(exist_ok=True)
    writes = []
    monkeypatch.setattr(service, "seed_default_staffing", lambda **kwargs: writes.append("staffing"))
    monkeypatch.setattr(service, "reconcile_git_identity", lambda: writes.append("identity"))
    monkeypatch.setattr(service, "host_report_for_ui", lambda kind: pytest.fail("ordinary readiness ran"))
    app = create_app(service=service)
    app.state.server = SimpleNamespace(should_exit=False)

    embedded = TestClient(app)
    assert embedded.get("/graph").status_code == 409
    assert embedded.post("/node/LEAF/delete", json={}).status_code == 409
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        ready = client.get("/readiness").json()
        assert ready["overall_status"] == "blocking"
        assert [check["id"] for check in ready["checks"]] == ["project"]
        assert client.get("/graph").status_code == 409
        assert client.post("/node/LEAF/delete", json={}).status_code == 409
        assert client.post("/admin/shutdown").status_code == 200
        assert app.state.server.should_exit is True
    assert writes == []
    assert _stamped(service) == version
    with pytest.raises(SchemaVersionMismatchError):
        service.store.get_node("LEAF")
    with sqlite3.connect(service.paths.db_path) as conn:
        assert conn.execute("SELECT label FROM nodes").fetchall() == [("LEAF",)]


def test_scoped_initialization_checks_its_own_schema_before_writing_config(project_root):
    service = _service(project_root)
    scoped = _service(project_root / "child")
    _stamp(scoped, SCHEMA_VERSION - 1)
    old_config = scoped.paths.config_path.read_bytes()
    client = TestClient(create_app(service=service))

    response = client.post("/project/initialize", json={
        "project_root": str(scoped.paths.root),
        "provider": "claude_code",
        "assistant_orchestrator": "joint",
        "research_question": "change the scoped project",
    })
    assert response.status_code == 409
    assert scoped.paths.config_path.read_bytes() == old_config
    assert _stamped(scoped) == SCHEMA_VERSION - 1
    assert client.get("/graph").status_code == 200


def test_unstamped_legacy_graph_cannot_be_read_or_bootstrapped(project_root):
    service = _service(project_root)
    for label, dependencies in (("T", []), ("B", ["T"])):
        service.store.store_node(
            label=label, description="d", content="c", actor="human",
            variables_introduced=[], variables_used=[], assumptions=[],
            dependencies=dependencies,
        )
    with sqlite3.connect(service.paths.db_path) as conn:
        conn.execute("ALTER TABLE nodes ADD COLUMN flag_source_node_id INTEGER REFERENCES nodes")
        conn.execute("""
            UPDATE nodes SET flagged = 1, flag_reason = 'upstream flagged: T',
                flag_source_node_id = (SELECT node_id FROM nodes WHERE label = 'T')
            WHERE label = 'B'
        """)
        conn.execute("PRAGMA user_version = 0")
    config_before = service.paths.config_path.read_bytes()

    with pytest.raises(SchemaVersionMismatchError):
        service.store.get_node("B")
    with pytest.raises(SchemaVersionMismatchError):
        service.store.ensure_project()
    with TestClient(create_app(service=service)) as client:
        assert client.get("/graph").status_code == 409
        assert client.post("/project/initialize", json={
            "provider": "claude_code", "assistant_orchestrator": "joint",
        }).status_code == 409
        assert client.get("/node/B").status_code == 409
    assert _stamped(service) == 0
    assert service.paths.config_path.read_bytes() == config_before
    with sqlite3.connect(service.paths.db_path) as conn:
        assert conn.execute(
            "SELECT flagged, flag_source_node_id IS NOT NULL FROM nodes WHERE label = 'B'"
        ).fetchone() == (1, 1)


def test_wizard_repairs_empty_schema_and_starts_graph_workers_once(project_root, monkeypatch):
    service = BackendService(project_root, process="daemon")
    service.paths.ensure_dirs()
    service.paths.save_config({})
    service.paths.db_path.touch()
    monkeypatch.setattr(service, "_disable_absent_capabilities", lambda: [])
    monkeypatch.setattr(service, "ensure_project_venv", lambda **kwargs: {})
    monkeypatch.setattr(service, "compose_for_initialization", lambda: None)
    payload = {"provider": "claude_code", "assistant_orchestrator": "joint"}
    tasks = ("startup_task", "inflight_reconcile_task", "sharing_discovery_task", "hook_firing_task")
    app = create_app(service=service)

    with TestClient(app) as client:
        assert client.get("/graph").status_code == 409
        for task in tasks:
            assert not hasattr(app.state, task)
        validation = client.post("/project/wizard", json={"step": 1, "draft": payload})
        assert validation.status_code == 200
        assert validation.json()["ok"]
        assert client.post("/project/initialize", json=payload).json()["initialized"]
        assert client.get("/graph").status_code == 200
        initial = [getattr(app.state, task) for task in tasks]
        assert client.post("/project/initialize", json=payload).json()["initialized"]
        assert [getattr(app.state, task) for task in tasks] == initial


def test_a_database_brought_current_after_startup_starts_the_graph_workers_once(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine's own start-up migration fails, and the database is migrated
    while the engine runs: the first graph request that passes the schema check
    starts the workers the start-up check held back."""
    service = _service(project_root)
    _stamp(service, SCHEMA_VERSION - 1)
    migrate = service.store.ensure_project
    attempts: list[int] = []

    def fails_once() -> None:
        attempts.append(1)
        if len(attempts) == 1:
            raise sqlite3.OperationalError("disk I/O error")
        migrate()

    monkeypatch.setattr(service.store, "ensure_project", fails_once)
    monkeypatch.setattr(service, "ensure_project_venv", lambda **kwargs: {})
    tasks = ("startup_task", "inflight_reconcile_task", "sharing_discovery_task", "hook_firing_task")
    app = create_app(project_root=project_root, service=service)

    with TestClient(app) as client:
        assert client.get("/graph").status_code == 409
        for task in tasks:
            assert not hasattr(app.state, task)

        service.store.ensure_project()
        assert _stamped(service) == SCHEMA_VERSION

        assert client.get("/graph").status_code == 200
        assert client.get("/graph").status_code == 200
        started = [getattr(app.state, task) for task in tasks]
        assert client.get("/graph").status_code == 200
        assert [getattr(app.state, task) for task in tasks] == started
