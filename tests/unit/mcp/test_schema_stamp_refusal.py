"""The MCP server refuses tool calls on a database of another schema version.

The harness starts the server with its session, independently of the engine
that migrates the database at its start, so a server of a newer build can meet
a database the engine has not updated yet, and an older server a database a
newer engine has. Its queries are written for its own schema, so it reads the
stamp before every call and refuses on any other, naming both versions and the
way forward; it serves again once the stamp matches, and the first call served
after a lower stamp refreshes the readiness result. An existing database needs
a known stamp. A missing database or a backend whose paths name none
refuses nothing. The stamp is read after the project-initialized check and
before the call starts a kernel pool. A refusal for a lower stamp also calls
the function that has the database migrated where no engine is running, which
the directory's ``migration_starts`` fixture replaces by a recorder here.
"""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

import pytest

from openphysics.authoring_mode import MARKER_KIND, marker_path
from openphysics.errors import ProjectNotInitializedError, SchemaVersionMismatchError
from openphysics.logging import read_log_records
from openphysics.mcp import server
from openphysics.service import BackendService
from openphysics.store.migration import SCHEMA_VERSION

_BELOW = (
    f"This project's database is at schema version 3; this OpenPhysics build "
    f"needs version {SCHEMA_VERSION}."
)


class _Recorder:
    """A server factory that keeps each registered handler by its tool id."""

    def __init__(self, name: str) -> None:
        self.handlers: dict[str, Callable[..., Any]] = {}

    def tool(self, *, name: str, description: str, structured_output: bool):
        def register(handler: Callable[..., Any]) -> Callable[..., Any]:
            self.handlers[name] = handler
            return handler

        return register


def _stamp(db_path: Path) -> int:
    with closing(sqlite3.connect(db_path)) as conn:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _set_stamp(db_path: Path, stamp: int) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(f"PRAGMA user_version = {stamp}")
        conn.commit()


def _mismatch_rows(backend: BackendService) -> list[dict]:
    return [
        record
        for record in read_log_records(backend.paths)
        if record["event"] == "schema_version_mismatch"
    ]


@pytest.fixture
def backend(project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> BackendService:
    # No host tool resolves, so no kernel launcher is ever named.
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin))
    service = BackendService(project_root, process="mcp")
    service.initialize_project()
    return service


def test_every_tool_is_refused_below_the_servers_version_until_the_engine_updates_it(
    backend: BackendService,
) -> None:
    db_path = backend.paths.db_path
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("DROP TABLE product_judgments")
        conn.execute("PRAGMA user_version = 3")
        conn.commit()

    built = server.create_mcp_server(service=backend, mcp_factory=_Recorder)
    assert len(built.handlers) > 50

    for tool_id, handler in built.handlers.items():
        with pytest.raises(SchemaVersionMismatchError) as refused:
            asyncio.run(handler())
        message = str(refused.value)
        assert message.startswith(_BELOW), tool_id
        assert "no such" not in message
        assert not isinstance(refused.value.__context__, sqlite3.Error)

    assert _stamp(db_path) == 3
    [row] = _mismatch_rows(backend)
    assert row["level"] == "warning"
    assert row["message"] == (
        "Refused a tool call: the database's schema version is not this server's."
    )
    assert row["context"]["schema_version"] == 3
    assert row["context"]["expected_schema_version"] == SCHEMA_VERSION

    backend.store.ensure_project()
    assert _stamp(db_path) == SCHEMA_VERSION
    status = asyncio.run(
        built.handlers["workflow.get_status"](role_set="assistant", full=True)
    )
    assert isinstance(status, str) and status
    assert backend.wait_for_readiness_refresh(timeout=60)


def test_a_database_newer_than_the_server_is_refused_with_the_other_sentence(
    backend: BackendService,
) -> None:
    _set_stamp(backend.paths.db_path, SCHEMA_VERSION + 1)
    built = server.create_mcp_server(service=backend, mcp_factory=_Recorder)

    with pytest.raises(SchemaVersionMismatchError) as refused:
        asyncio.run(built.handlers["graph.get_index"]())

    assert str(refused.value).startswith(
        f"This project's database is at schema version {SCHEMA_VERSION + 1}, "
        "newer than this OpenPhysics server understands "
        f"(version {SCHEMA_VERSION})."
    )
    assert _stamp(backend.paths.db_path) == SCHEMA_VERSION + 1


def _proceeds(backend: Any) -> bool:
    """Whether a call through the server's wrapper reaches its handler."""
    metadata, _ = server.build_registry()["workflow.get_readiness"]
    reached: list[bool] = []

    def handler(given: Any) -> str:
        reached.append(True)
        return "served"

    wrapped = server._wrap_for_fastmcp(metadata, handler, backend)
    return asyncio.run(wrapped()) == "served" and reached == [True]


def _wrapped_readiness(backend: Any) -> Callable[..., Any]:
    metadata, _ = server.build_registry()["workflow.get_readiness"]
    return server._wrap_for_fastmcp(metadata, lambda given: "served", backend)


def test_an_uninitialized_project_is_told_so_before_its_stamp_is_read(
    backend: BackendService,
) -> None:
    _set_stamp(backend.paths.db_path, 3)
    backend.paths.config_path.unlink()

    with pytest.raises(ProjectNotInitializedError):
        asyncio.run(_wrapped_readiness(backend)())

    assert _mismatch_rows(backend) == []


def test_a_refused_call_starts_no_kernel_pool(
    backend: BackendService, monkeypatch: pytest.MonkeyPatch
) -> None:
    prewarmed: list[object] = []
    monkeypatch.setattr(server, "_prewarm_kernel_pools", prewarmed.append)
    wrapped = _wrapped_readiness(backend)

    _set_stamp(backend.paths.db_path, 3)
    with pytest.raises(SchemaVersionMismatchError):
        asyncio.run(wrapped())
    assert prewarmed == []

    _set_stamp(backend.paths.db_path, SCHEMA_VERSION)
    assert asyncio.run(wrapped()) == "served"
    assert prewarmed == [backend]
    assert backend.wait_for_readiness_refresh(timeout=60)


def test_graph_tool_refuses_an_existing_unstamped_database(backend: BackendService) -> None:
    backend.store.store_node(
        label="B", description="d", content="c",
        variables_introduced=[], variables_used=[], assumptions=[],
    )
    _set_stamp(backend.paths.db_path, 0)
    built = server.create_mcp_server(service=backend, mcp_factory=_Recorder)
    with pytest.raises(SchemaVersionMismatchError) as refused:
        asyncio.run(built.handlers["graph.get_node"](label="B"))
    assert refused.value.stamped == 0


def test_a_missing_database_in_authoring_mode_refuses_nothing(tmp_path: Path) -> None:
    root = tmp_path / "checkout"
    marker = marker_path(root)
    marker.parent.mkdir(parents=True)
    marker.write_text(f'{{"kind": "{MARKER_KIND}", "version": 1}}', encoding="utf-8")
    backend = BackendService(root, process="mcp")
    assert backend.initialized()
    assert not backend.paths.db_path.exists()

    assert _proceeds(backend)
    assert not backend.paths.db_path.exists()


def test_a_backend_whose_paths_name_no_database_refuses_nothing() -> None:
    class _Paths:
        root = "/tmp/openphysics-stamp-refusal-test"

    class _Backend:
        paths = _Paths()

        def initialized(self) -> bool:
            return True

        def log_tool_call(self, *args: object, **kwargs: object) -> None:
            return None

    assert _proceeds(_Backend())
