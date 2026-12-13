"""The tick's early store over OpenCode's transcripts.

OpenCode keeps its sessions in one database, and the watcher reads each admitted
session as a database source whose stat is its event cursor. A turn that lands
after the tick's poll, from inside its selection of change rows, is read by the
tick's read for the matcher; the tick stores it before the matcher can name it,
as it does over the files of the other providers
(`test_restart_equivalence.py`), and the change its call wrote is attributed to
it. A guard: the early store holds on the tree before this test.
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from openphysics.providers.opencode.adapter import OpenCodeAdapter
from openphysics.providers.opencode.transcripts import reset_change_gate
from openphysics.providers.opencode_paths import OpenCodePaths
from openphysics.service import BackendService
from openphysics.transcripts import TranscriptWatcher

_LOADER = Path(__file__).resolve().parents[3] / "unit" / "transcripts" / "opencode_fixture.py"
_spec = importlib.util.spec_from_file_location("_opencode_fixture_for_the_early_store", _LOADER)
assert _spec is not None and _spec.loader is not None
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)

_SESSION = "ses_early_store_session"


def _session(database: Path, project_root: Path, created: int) -> None:
    """An empty OpenCode 1 session opened in the project."""
    connection = sqlite3.connect(database)
    try:
        row = connection.execute(
            "SELECT project_id, version FROM session WHERE id = ?", (fx.MAIN_PARENT,)
        ).fetchone()
        connection.execute(
            "INSERT INTO session (id, project_id, slug, directory, title, version, time_created, time_updated) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (_SESSION, row[0], "early", str(project_root), "Early store", row[1], created, created),
        )
        connection.commit()
    finally:
        connection.close()


def _turn(
    database: Path, number: int, created: int, label: str, seq: int,
    *, tool: str = "openphysics_graph_store_node", arguments: dict[str, Any] | None = None,
) -> None:
    """Write a settled turn with one tool call and advance the session's cursor."""
    connection = sqlite3.connect(database)
    try:
        answered = created + 100

        def message(message_id: str, at: int, data: dict[str, Any]) -> None:
            connection.execute(
                "INSERT INTO message (id, session_id, time_created, time_updated, data) VALUES (?, ?, ?, ?, ?)",
                (message_id, _SESSION, at, at, json.dumps(data)),
            )

        def part(part_id: str, message_id: str, at: int, data: dict[str, Any]) -> None:
            connection.execute(
                "INSERT INTO part (id, message_id, session_id, time_created, time_updated, data) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (part_id, message_id, _SESSION, at, at, json.dumps(data)),
            )

        message(f"u{number}", created, {"role": "user", "time": {"created": created}})
        part(f"pu{number}", f"u{number}", created, {"type": "text", "text": f"prompt {number}"})
        message(
            f"a{number}",
            answered,
            {"role": "assistant", "parentID": f"u{number}",
             "time": {"created": answered, "completed": answered + 2}},
        )
        part(
            f"pa{number}",
            f"a{number}",
            answered,
            {"type": "tool", "tool": tool, "callID": f"call_{number}",
             "state": {"status": "completed", "input": arguments if arguments is not None else {
                           "label": label, "content": "x",
                       }, "output": "ok",
                       "time": {"start": answered, "end": answered + 1}}},
        )
        part(f"pt{number}", f"a{number}", answered, {"type": "text", "text": f"answer {number}"})
        connection.execute(
            "INSERT INTO event_sequence (aggregate_id, seq) VALUES (?, ?) "
            "ON CONFLICT(aggregate_id) DO UPDATE SET seq = excluded.seq",
            (_SESSION, seq),
        )
        connection.execute(
            "UPDATE session SET time_updated = ? WHERE id = ?", (answered + 2, _SESSION)
        )
        connection.commit()
    finally:
        connection.close()
    reset_change_gate()


def _store_node(service: BackendService, label: str) -> None:
    service.store.store_node(
        label=label,
        description=label,
        content="x",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="agent",
    )


def _rows_of(service: BackendService, label: str) -> list[tuple[Any, ...]]:
    connection = sqlite3.connect(service.paths.db_path)
    try:
        return [
            tuple(row)
            for row in connection.execute(
                "SELECT operation, session_id, turn_id FROM change_log"
                " WHERE target_label_snapshot = ? ORDER BY id",
                (label,),
            )
        ]
    finally:
        connection.close()


def test_a_turn_that_lands_in_the_selection_is_stored_before_its_change_is_attributed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_root, database = fx.stage_project(tmp_path)
    (project_root / ".git").mkdir(exist_ok=True)
    now_ms = int(datetime.now(UTC).timestamp() * 1000)
    _session(database, project_root, now_ms - 60_000)
    _turn(database, 1, now_ms - 50_000, "NODE_A", 10)
    service = BackendService(project_root)
    service.initialize_project()
    adapter = OpenCodeAdapter(
        opencode_paths=OpenCodePaths(
            home=tmp_path, data=tmp_path / "data", config=tmp_path / "config", database=database
        ),
        probe_database=False,
    )
    service._provider = adapter
    service._transcripts = TranscriptWatcher(
        adapter, project_root, logger=service.logger,
        reading_enabled=service._transcript_reading_enabled,
    )
    _store_node(service, "NODE_A")
    for _ in range(6):
        if service.sync_transcripts().get("skipped"):
            break
    assert _rows_of(service, "NODE_A") == [("create", _SESSION, "u1")]

    # A write of the user's, so the next tick has a row to select.
    service.store.store_node(
        label="NODE_U", description="u", content="u", variables_introduced=[],
        variables_used=[], assumptions=[], actor="human",
    )
    select = service.store.list_change_rows_for_attribution
    landed: list[bool] = []

    def a_turn_lands(**kwargs: Any) -> Any:
        if not landed:
            landed.append(True)
            _turn(database, 2, int(datetime.now(UTC).timestamp() * 1000) - 200, "NODE_B", 20)
            _store_node(service, "NODE_B")
        return select(**kwargs)

    monkeypatch.setattr(service.store, "list_change_rows_for_attribution", a_turn_lands)
    stored_when_matched: list[bool] = []
    match = adapter.match_change_attribution

    def matched(change_rows: Any, sessions: Any, **kwargs: Any) -> Any:
        stored_when_matched.append(
            "u2" in {row["turn_id"] for row in service.store.list_session_turns(_SESSION)}
        )
        return match(change_rows, sessions, **kwargs)

    monkeypatch.setattr(adapter, "match_change_attribution", matched)

    service.sync_transcripts()

    assert landed and stored_when_matched == [True]
    assert _rows_of(service, "NODE_B") == [("create", _SESSION, "u2")]


def test_opencode_1_confirms_an_admitted_report_when_v2_tables_make_discovery_incomplete(
    tmp_path: Path,
) -> None:
    project_root, database = fx.stage_project(tmp_path)
    (project_root / ".git").mkdir(exist_ok=True)
    now_ms = int(datetime.now(UTC).timestamp() * 1000)
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE session_v2 (id TEXT PRIMARY KEY)")
    _session(database, project_root, now_ms - 60_000)
    _turn(
        database, 1, now_ms - 50_000, "report", 10,
        tool="openphysics_comm_write_report", arguments={"brief_id": "readable"},
    )
    service = BackendService(project_root)
    service.initialize_project()
    adapter = OpenCodeAdapter(
        opencode_paths=OpenCodePaths(
            home=tmp_path, data=tmp_path / "data", config=tmp_path / "config", database=database,
        ),
        probe_database=False,
    )
    service._provider = adapter
    service._transcripts = TranscriptWatcher(adapter, project_root, logger=service.logger)
    discovery = adapter.discover_transcripts(project_root)
    assert not discovery.complete
    assert any(source.session_id == _SESSION for source in discovery.sources)
    service.store.upsert_communication(
        kind="report", role_set="calculator", round=1,
        payload={
            "brief_id": "readable", "_attribution_layer": "1", "_subagent_session_id": _SESSION,
        },
    )

    assert service.sync_transcripts()["attribution_drift_findings"] == {
        "checked": 1, "drift": 0, "unobserved": 0,
    }
    with sqlite3.connect(service.paths.db_path) as db:
        assert db.execute(
            "SELECT session_id_from_transcript FROM agent_sessions WHERE session_id = ?",
            (_SESSION,),
        ).fetchone() == (_SESSION,)
