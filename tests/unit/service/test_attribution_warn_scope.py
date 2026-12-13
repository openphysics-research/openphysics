"""Unattributed-change warnings are daemon-emitted, agent-scoped.

The logger's degraded-state dedup is per process while one MCP server process
spawns per agent session, so any process but the long-lived daemon re-warns
the whole stale backlog on its first sweep. System-actor rows have the
inheritance lane and can never match a transcript call. `recovered` events
are not warnings and keep firing from every process.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from openphysics.logging import read_log_records
from openphysics.providers.base import ToolCallObservation
from openphysics.service import BackendService


def _service(project_root: Path, *, process: str = "daemon") -> BackendService:
    service = BackendService(project_root, process=process)
    service.initialize_project()
    return service


def _row(change_id: int, actor: str) -> dict[str, object]:
    return {
        "change_id": change_id,
        "actor": actor,
        "operation": "store_node",
        "node_label_snapshot": "NODE",
        "target_kind": None,
        "target_label_snapshot": None,
    }


def _attribution(change_id: int, status: str, ambiguity: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        change_id=change_id, status=status, explanation=None,
        session_id=None, turn_id=None, ambiguity=ambiguity,
    )


def _events(service: BackendService) -> list[str]:
    return [record.get("event") for record in read_log_records(service.paths)]


def test_daemon_warns_once_per_agent_row(project_root: Path) -> None:
    service = _service(project_root)
    service._log_attribution_events([_row(1, "agent")], [_attribution(1, "unattributed")])
    assert _events(service).count("change_unattributed") == 1


def test_system_rows_never_warn(project_root: Path) -> None:
    service = _service(project_root)
    service._log_attribution_events(
        [_row(1, "system")],
        [_attribution(1, "unattributed"), _attribution(1, "ambiguous")],
    )
    events = _events(service)
    assert "change_unattributed" not in events
    assert "change_attribution_ambiguous" not in events


def test_mcp_process_never_warns(project_root: Path) -> None:
    service = _service(project_root, process="mcp")
    service._log_attribution_events(
        [_row(1, "agent"), _row(2, "agent")],
        [_attribution(1, "unattributed"), _attribution(2, "ambiguous")],
    )
    events = _events(service)
    assert "change_unattributed" not in events
    assert "change_attribution_ambiguous" not in events


def test_ambiguous_warning_names_which_ambiguity_it_found(project_root: Path) -> None:
    """`ambiguous` is both "two calls I could not separate" and "one call too
    weak to credit". A maintainer reading the log responds to those
    differently, so the warning has to say which one it is."""
    service = _service(project_root)
    service._log_attribution_events(
        [_row(1, "agent"), _row(2, "agent")],
        [
            _attribution(1, "ambiguous", ambiguity="low_score"),
            _attribution(2, "ambiguous", ambiguity="runner_up"),
        ],
    )
    messages = [
        record.get("message")
        for record in read_log_records(service.paths)
        if record.get("event") == "change_attribution_ambiguous"
    ]
    assert messages == [
        "A single transcript call matched a change-log row too weakly to attribute.",
        "Multiple transcript calls remained plausible for a change-log row.",
    ]


def test_daemon_recovery_still_clears_a_warned_row(project_root: Path) -> None:
    service = _service(project_root)
    service._log_attribution_events([_row(1, "agent")], [_attribution(1, "unattributed")])
    service._log_attribution_events([_row(1, "agent")], [_attribution(1, "certain")])
    assert "change_attribution_recovered" in _events(service)


def test_turn_write_counter_accepts_dotted_tool_ids(project_root: Path) -> None:
    service = _service(project_root)
    calls = [
        ToolCallObservation(
            call_id="exec-1", name="mcp__openphysics__graph.store_node",
            arguments=None, parsed_arguments={"label": "N"},
        ),
        ToolCallObservation(
            call_id="c2", name="mcp__openphysics__store_node", arguments=None,
        ),
        ToolCallObservation(
            call_id="c3", name="mcp__openphysics__workflow.get_status", arguments=None,
        ),
    ]
    session = SimpleNamespace(
        turns=[SimpleNamespace(turn_id="t1", started_at=None, completed_at=None, tool_calls=calls)]
    )
    payload = service._turn_record_payloads(session)[0]
    # Dotted (code-mode) and flat spellings both count; reads never do.
    assert payload["openphysics_writes"] == 2
