"""The MCP server process refuses tool calls on a database of another schema version.

One real ``python -m openphysics.mcp.server`` over pipes, on an initialized
temporary project, in the environment of the process-exit tests, with a
stand-in engine answering ``/health`` for the project, so that the server
starts no migration of its own. It answers a tool call; with the database's
stamp set below its own version the same call is an error naming both
versions, first with the sentence for nothing known and, once the server has
found the engine, with the sentence for an engine that is running; above it
the other direction's sentence; with the stamp restored the same process
serves again. The project log holds one ``schema_version_mismatch`` row for
each pair of versions it met, and no migration was started. The Wolfram and
Maple routes are stand-ins that refuse, named in the project's settings.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

from openphysics.logging import read_log_records
from openphysics.project import ProjectPaths
from openphysics.service import BackendService
from openphysics.store.migration import SCHEMA_VERSION
from tests.integration.server.server_process import Session, StandInEngine, _child_env

_HEAD = (
    "This project's database is at schema version 3; this OpenPhysics build "
    f"needs version {SCHEMA_VERSION}. "
)
_NOTHING_KNOWN = _HEAD + (
    "OpenPhysics updates it where no engine from before the update is running: "
    "call the tool again in about 10 seconds. A large project can take a minute, "
    "and this message stays until the update is done."
)
_ENGINE_RUNNING = _HEAD + (
    "An OpenPhysics engine is running and has not updated it. Ask the user to "
    "restart the engine, which updates the database as it starts: in VS Code, "
    "OpenPhysics: Restart Engine; in a terminal, `openphysics daemon stop`, then "
    "`openphysics target list`. If this message stays after that, the update "
    "failed and the project log says why."
)
#: How long the server may take to find the engine.
_FIND_BOUND_S = 60.0


def _refusing_stand_in(path: Path) -> Path:
    path.write_text("#!/bin/sh\necho 'stand-in kernel, not run here' >&2\nexit 97\n")
    path.chmod(0o755)
    return path


@pytest.fixture
def project(project_root: Path, tmp_path: Path, hermetic_identity_env: None) -> Path:
    BackendService(project_root).initialize_project()
    stand_in = _refusing_stand_in(tmp_path / "stand-in-kernel")
    config_path = project_root / ".openphysics" / "config.json"
    config = json.loads(config_path.read_text())
    capabilities = config.setdefault("capabilities", {})
    capabilities.setdefault("mathematica", {}).update(
        {"operating_mode": "binary", "wolframscript_path": str(stand_in)}
    )
    capabilities.setdefault("maple", {}).update(
        {"operating_mode": "script", "maple_command": [str(stand_in)]}
    )
    config_path.write_text(json.dumps(config, indent=2))
    return project_root


def _set_stamp(project_root: Path, stamp: int) -> None:
    with closing(sqlite3.connect(project_root / ".openphysics" / "graph.db")) as conn:
        conn.execute(f"PRAGMA user_version = {stamp}")
        conn.commit()


def _refusal(text: str) -> str:
    """The refusal's own text, after the harness-level prefix that names the tool."""
    prefix = "Error executing tool graph.get_index: "
    assert text.startswith(prefix), text
    return text.removeprefix(prefix)


def _mismatch_pairs(project_root: Path) -> list[tuple[int, int]]:
    return sorted(
        (
            record["context"]["schema_version"],
            record["context"]["expected_schema_version"],
        )
        for record in read_log_records(ProjectPaths(project_root))
        if record["event"] == "schema_version_mismatch"
    )


def test_the_server_refuses_another_schema_version_and_serves_once_it_matches(
    project: Path, tmp_path: Path
) -> None:
    engine = StandInEngine(project).start()
    try:
        with (tmp_path / "server-stderr.log").open("wb") as stderr:
            proc = subprocess.Popen(
                [sys.executable, "-m", "openphysics.mcp.server", "--project-root", str(project)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=stderr,
                env=_child_env(),
                cwd=project,
            )
            try:
                session = Session(proc)
                session.initialize()

                refused, served = session.call("graph.get_index")
                assert not refused, served

                _set_stamp(project, 3)
                refused, text = session.call("graph.get_index")
                assert refused
                assert _refusal(text) == _NOTHING_KNOWN
                deadline = time.monotonic() + _FIND_BOUND_S
                while True:
                    refused, text = session.call("graph.get_index")
                    assert refused
                    if _refusal(text) == _ENGINE_RUNNING:
                        break
                    assert _refusal(text) == _NOTHING_KNOWN
                    if time.monotonic() > deadline:
                        pytest.fail("the server did not find the running engine")
                    time.sleep(0.1)

                _set_stamp(project, SCHEMA_VERSION + 1)
                refused, text = session.call("graph.get_index")
                assert refused
                assert _refusal(text).startswith(
                    f"This project's database is at schema version {SCHEMA_VERSION + 1}, "
                    "newer than this OpenPhysics server understands "
                    f"(version {SCHEMA_VERSION})."
                )

                _set_stamp(project, SCHEMA_VERSION)
                refused, text = session.call("graph.get_index")
                assert not refused, text
                assert text == served
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
    finally:
        engine.stop()

    assert _mismatch_pairs(project) == [
        (3, SCHEMA_VERSION),
        (SCHEMA_VERSION + 1, SCHEMA_VERSION),
    ]
    assert engine.health_requests >= 1
    assert not [
        record
        for record in read_log_records(ProjectPaths(project))
        if record["event"] in ("schema_migration_started", "schema_migrated")
    ]
