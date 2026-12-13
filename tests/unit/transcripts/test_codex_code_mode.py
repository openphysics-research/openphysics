from __future__ import annotations

import json
from pathlib import Path

from openphysics.providers.codex import CodexAdapter


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _main_meta_row(*, session_id: str, timestamp: str, cwd: str) -> dict:
    return {
        "timestamp": timestamp,
        "type": "session_meta",
        "payload": {
            "session_id": session_id,
            "id": session_id,
            "timestamp": timestamp,
            "cwd": cwd,
            "originator": "codex_vscode",
            "cli_version": "0.146.0-alpha.9.2",
            "source": "vscode",
            "thread_source": "user",
            "model_provider": "openai",
        },
    }


def _subagent_meta_row(
    *,
    session_id: str,
    parent_session_id: str,
    timestamp: str,
    cwd: str,
    role: str = "openphysics-curator",
    nickname: str | None = "Zeno",
    thread_source: str | None = "subagent",
) -> dict:
    """A subagent rollout header.

    ``payload.session_id`` is the parent thread's id and ``payload.id`` the
    thread's own, which is the pairing the parser has to read the right way
    round. ``originator`` matches a main thread's, so the subagent marks are
    ``thread_source`` and the ``source.subagent.thread_spawn`` map.
    """
    payload = {
        "session_id": parent_session_id,
        "id": session_id,
        "parent_thread_id": parent_session_id,
        "timestamp": timestamp,
        "cwd": cwd,
        "originator": "codex_vscode",
        "cli_version": "0.146.0-alpha.9.2",
        "source": {
            "subagent": {
                "thread_spawn": {
                    "parent_thread_id": parent_session_id,
                    "depth": 1,
                    "agent_path": "/root/curator_r0",
                    "agent_nickname": nickname,
                    "agent_role": role,
                }
            }
        },
        "agent_role": role,
        "agent_path": "/root/curator_r0",
        "model_provider": "openai",
        "multi_agent_version": "v2",
    }
    if thread_source is not None:
        payload["thread_source"] = thread_source
    if nickname is not None:
        payload["agent_nickname"] = nickname
    return {"timestamp": timestamp, "type": "session_meta", "payload": payload}


def _turn_context_row(*, turn_id: str, timestamp: str, cwd: str) -> dict:
    return {
        "timestamp": timestamp,
        "type": "turn_context",
        "payload": {"turn_id": turn_id, "cwd": cwd, "model": "gpt-5.4"},
    }


def _task_started_row(*, turn_id: str, timestamp: str) -> dict:
    return {
        "timestamp": timestamp,
        "type": "event_msg",
        "payload": {"type": "task_started", "turn_id": turn_id},
    }


def _exec_cell_row(*, call_id: str, timestamp: str) -> dict:
    """The code-mode cell that runs the calls, not the calls themselves."""
    return {
        "timestamp": timestamp,
        "type": "response_item",
        "payload": {
            "type": "custom_tool_call",
            "id": "ctc_1",
            "status": "completed",
            "call_id": call_id,
            "name": "exec",
            "input": "const brief = await openphysics['comm.get_brief']({brief_id})",
        },
    }


def _mcp_call_row(
    *,
    call_id: str,
    tool: str,
    arguments: dict,
    timestamp: str,
    text: str = "ok",
    is_error: bool = False,
) -> dict:
    return {
        "timestamp": timestamp,
        "type": "event_msg",
        "payload": {
            "type": "mcp_tool_call_end",
            "call_id": call_id,
            "invocation": {"server": "openphysics", "tool": tool, "arguments": arguments},
            "duration": {"secs": 1, "nanos": 716021600},
            "result": {
                "Ok": {
                    "content": [{"type": "text", "text": text}],
                    "structuredContent": {"result": text},
                    "isError": is_error,
                }
            },
        },
    }


def _admit_for_attribution(session, project_root: Path):
    session.membership_status = "member"
    session.project_root = project_root.resolve()
    return session


def test_code_mode_call_record_becomes_a_matchable_tool_call(tmp_path: Path) -> None:
    codex_home = tmp_path / ".codex"
    transcript_path = codex_home / "sessions" / "rollout-main.jsonl"
    _write_jsonl(
        transcript_path,
        [
            _main_meta_row(session_id="session-a", timestamp="2026-08-04T22:15:54Z", cwd=str(tmp_path)),
            _turn_context_row(turn_id="turn-a", timestamp="2026-08-04T22:15:55Z", cwd=str(tmp_path)),
            _task_started_row(turn_id="turn-a", timestamp="2026-08-04T22:15:56Z"),
            _exec_cell_row(call_id="call_meJ6VQUHi0LWtiUEIdwrJSS4", timestamp="2026-08-04T22:16:00Z"),
            _mcp_call_row(
                call_id="exec-55555555-5555-4555-8555-555555555555",
                tool="comm.get_brief",
                arguments={"brief_id": "brief-3c7f2eb1e0b5429b"},
                timestamp="2026-08-04T22:16:02Z",
                text="Brief:\nDeliverables:",
            ),
        ],
    )

    adapter = CodexAdapter(codex_home=codex_home)
    session = adapter.parse_transcript(transcript_path)

    assert len(session.turns) == 1
    calls = session.turns[0].tool_calls
    # The exec cell contributes no call of its own: it is the container, and
    # its ``call_...`` id is in a different namespace from the ``exec-`` ids.
    assert len(calls) == 1
    call = calls[0]
    assert call.call_id == "exec-55555555-5555-4555-8555-555555555555"
    assert call.name == "mcp__openphysics__comm.get_brief"
    assert call.tool_id() == "comm.get_brief"
    assert call.parsed_arguments == {"brief_id": "brief-3c7f2eb1e0b5429b"}
    assert json.loads(call.arguments) == {"brief_id": "brief-3c7f2eb1e0b5429b"}
    assert call.output == "Brief:\nDeliverables:"
    assert call.is_error is False
    assert call.turn_id == "turn-a"
    assert call.timestamp.isoformat() == "2026-08-04T22:16:02+00:00"


def test_code_mode_turn_keeps_every_call_one_exec_cell_emitted(tmp_path: Path) -> None:
    codex_home = tmp_path / ".codex"
    transcript_path = codex_home / "sessions" / "rollout-main.jsonl"
    _write_jsonl(
        transcript_path,
        [
            _main_meta_row(session_id="session-a", timestamp="2026-08-04T22:15:54Z", cwd=str(tmp_path)),
            _task_started_row(turn_id="turn-a", timestamp="2026-08-04T22:15:56Z"),
            _exec_cell_row(call_id="call_meJ6VQUHi0LWtiUEIdwrJSS4", timestamp="2026-08-04T22:16:00Z"),
            _mcp_call_row(
                call_id="exec-1",
                tool="workflow.get_status",
                arguments={},
                timestamp="2026-08-04T22:16:01Z",
            ),
            _mcp_call_row(
                call_id="exec-2",
                tool="graph.search",
                arguments={"query": "phi4"},
                timestamp="2026-08-04T22:16:02Z",
            ),
            _mcp_call_row(
                call_id="exec-3",
                tool="graph.get_nodes",
                arguments={"labels": ["NODE_A", "NODE_B"]},
                timestamp="2026-08-04T22:16:03Z",
            ),
        ],
    )

    adapter = CodexAdapter(codex_home=codex_home)
    session = adapter.parse_transcript(transcript_path)

    calls = session.all_tool_calls()
    assert [call.call_id for call in calls] == ["exec-1", "exec-2", "exec-3"]
    assert [call.tool_id() for call in calls] == [
        "workflow.get_status",
        "graph.search",
        "graph.get_nodes",
    ]
    assert {call.turn_id for call in calls} == {"turn-a"}


def test_code_mode_calls_coexist_with_the_function_call_path(tmp_path: Path) -> None:
    codex_home = tmp_path / ".codex"
    transcript_path = codex_home / "sessions" / "rollout-main.jsonl"
    _write_jsonl(
        transcript_path,
        [
            _main_meta_row(session_id="session-a", timestamp="2026-08-04T22:15:54Z", cwd=str(tmp_path)),
            _task_started_row(turn_id="turn-a", timestamp="2026-08-04T22:15:56Z"),
            {
                "timestamp": "2026-08-04T22:16:00Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "store_node",
                    "namespace": "mcp__openphysics__",
                    "arguments": json.dumps({"label": "NODE_A"}),
                    "call_id": "call-a",
                },
            },
            {
                "timestamp": "2026-08-04T22:16:01Z",
                "type": "response_item",
                "payload": {"type": "function_call_output", "call_id": "call-a", "output": "ok"},
            },
            _mcp_call_row(
                call_id="exec-1",
                tool="comm.write_report",
                arguments={"summary": "done"},
                timestamp="2026-08-04T22:16:02Z",
            ),
        ],
    )

    adapter = CodexAdapter(codex_home=codex_home)
    session = adapter.parse_transcript(transcript_path)

    calls = session.all_tool_calls()
    assert [call.name for call in calls] == [
        "mcp__openphysics__store_node",
        "mcp__openphysics__comm.write_report",
    ]
    assert calls[0].output == "ok"
    assert calls[1].output == "ok"


def test_code_mode_call_without_an_ok_result_is_recorded_as_an_error(tmp_path: Path) -> None:
    codex_home = tmp_path / ".codex"
    transcript_path = codex_home / "sessions" / "rollout-main.jsonl"
    _write_jsonl(
        transcript_path,
        [
            _main_meta_row(session_id="session-a", timestamp="2026-08-04T22:15:54Z", cwd=str(tmp_path)),
            _task_started_row(turn_id="turn-a", timestamp="2026-08-04T22:15:56Z"),
            _mcp_call_row(
                call_id="exec-1",
                tool="comm.get_brief",
                arguments={"brief_id": "brief-1"},
                timestamp="2026-08-04T22:16:01Z",
                text="Error executing tool comm.get_brief: no such brief",
                is_error=True,
            ),
            {
                "timestamp": "2026-08-04T22:16:02Z",
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "call_id": "exec-2",
                    "invocation": {"server": "openphysics", "tool": "graph.search", "arguments": {}},
                    "result": {"Err": "server closed the connection"},
                },
            },
            {
                "timestamp": "2026-08-04T22:16:03Z",
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "call_id": "exec-3",
                    "invocation": {"server": "openphysics", "tool": "graph.search", "arguments": {}},
                },
            },
            {
                "timestamp": "2026-08-04T22:16:04Z",
                "type": "event_msg",
                "payload": {"type": "mcp_tool_call_end", "call_id": "exec-4"},
            },
        ],
    )

    adapter = CodexAdapter(codex_home=codex_home)
    session = adapter.parse_transcript(transcript_path)

    calls = session.all_tool_calls()
    # The fourth record names no tool, so it can carry no attribution and is
    # skipped rather than recorded as a call.
    assert [call.call_id for call in calls] == ["exec-1", "exec-2", "exec-3"]
    assert [call.is_error for call in calls] == [True, True, True]
    assert calls[0].output == "Error executing tool comm.get_brief: no such brief"
    assert calls[1].output == "server closed the connection"
    assert calls[2].output is None


def test_subagent_rollout_header_sets_kind_role_parent_and_spawn_event(tmp_path: Path) -> None:
    codex_home = tmp_path / ".codex"
    transcript_path = codex_home / "sessions" / "rollout-child.jsonl"
    _write_jsonl(
        transcript_path,
        [
            _subagent_meta_row(
                session_id="child-1",
                parent_session_id="session-a",
                timestamp="2026-08-04T22:33:14Z",
                cwd=str(tmp_path),
                role="openphysics-calculator-critic",
                nickname="Wegener",
            ),
            _task_started_row(turn_id="turn-c", timestamp="2026-08-04T22:33:15Z"),
            _mcp_call_row(
                call_id="exec-1",
                tool="comm.get_brief",
                arguments={"brief_id": "brief-1"},
                timestamp="2026-08-04T22:33:33Z",
            ),
        ],
    )

    adapter = CodexAdapter(codex_home=codex_home)
    session = adapter.parse_transcript(transcript_path)

    assert session.session_id == "child-1"
    assert session.session_kind == "subagent"
    assert session.role_attribution == "calculator-critic"
    # A transcript-declared role is certain — it must survive the staffing
    # fallback and later upserts — and the nickname is the display identity.
    assert session.role_attribution_confidence == "certain"
    assert session.display_name == "Wegener"
    assert session.parent_session_id == "session-a"

    assert len(session.delegation_events) == 1
    event = session.delegation_events[0]
    assert event.delegation_event_id == "session-a:child-1:2026-08-04T22:33:14+00:00"
    assert event.provider == "codex"
    assert event.parent_session_id == "session-a"
    assert event.child_session_id == "child-1"
    assert event.provider_action == "thread_spawn"
    assert event.confidence == "certain"
    assert event.inferred_roles == ["calculator-critic"]
    assert event.spawn_at.isoformat() == "2026-08-04T22:33:14+00:00"
    assert "Wegener" in event.evidence_note


def test_subagent_header_is_read_from_the_source_map_without_thread_source(tmp_path: Path) -> None:
    codex_home = tmp_path / ".codex"
    transcript_path = codex_home / "sessions" / "rollout-child.jsonl"
    _write_jsonl(
        transcript_path,
        [
            _subagent_meta_row(
                session_id="child-1",
                parent_session_id="session-a",
                timestamp="2026-08-04T22:33:14Z",
                cwd=str(tmp_path),
                thread_source=None,
            )
        ],
    )

    adapter = CodexAdapter(codex_home=codex_home)
    session = adapter.parse_transcript(transcript_path)

    assert session.session_kind == "subagent"
    assert session.role_attribution == "curator"
    assert session.parent_session_id == "session-a"
    assert len(session.delegation_events) == 1


def test_main_rollout_header_with_string_source_stays_main(tmp_path: Path) -> None:
    codex_home = tmp_path / ".codex"
    transcript_path = codex_home / "sessions" / "rollout-main.jsonl"
    _write_jsonl(
        transcript_path,
        [
            _main_meta_row(session_id="session-a", timestamp="2026-08-04T22:15:54Z", cwd=str(tmp_path)),
            _task_started_row(turn_id="turn-a", timestamp="2026-08-04T22:15:56Z"),
        ],
    )

    adapter = CodexAdapter(codex_home=codex_home)
    session = adapter.parse_transcript(transcript_path)

    assert session.session_kind == "main"
    assert session.role_attribution is None
    assert session.parent_session_id is None
    assert session.delegation_events == []


def test_incremental_parse_resumes_code_mode_subagent_state(tmp_path: Path) -> None:
    """The header lands in the first chunk only.

    Kind, role, parent and the spawn event are read once and must survive the
    rehydration that every later chunk starts from.
    """
    codex_home = tmp_path / ".codex"
    transcript_path = codex_home / "sessions" / "rollout-child.jsonl"
    _write_jsonl(
        transcript_path,
        [
            _subagent_meta_row(
                session_id="child-1",
                parent_session_id="session-a",
                timestamp="2026-08-04T22:33:14Z",
                cwd=str(tmp_path),
            ),
            _task_started_row(turn_id="turn-c", timestamp="2026-08-04T22:33:15Z"),
            _mcp_call_row(
                call_id="exec-1",
                tool="comm.get_brief",
                arguments={"brief_id": "brief-1"},
                timestamp="2026-08-04T22:33:33Z",
            ),
        ],
    )

    adapter = CodexAdapter(codex_home=codex_home)
    first, offset, pending = adapter.parse_transcript_incrementally(transcript_path)
    assert first.session_kind == "subagent"

    with transcript_path.open("a", encoding="utf-8") as handle:
        for row in [
            _mcp_call_row(
                call_id="exec-2",
                tool="graph.store_node",
                arguments={"label": "NODE_A"},
                timestamp="2026-08-04T22:34:00Z",
            ),
            {
                "timestamp": "2026-08-04T22:34:10Z",
                "type": "event_msg",
                "payload": {"type": "task_complete", "turn_id": "turn-c"},
            },
        ]:
            handle.write(json.dumps(row) + "\n")

    resumed, _, _ = adapter.parse_transcript_incrementally(
        transcript_path,
        previous_session=first,
        offset=offset,
        pending_text=pending,
    )
    reparsed = adapter.parse_transcript(transcript_path)

    assert resumed.session_kind == "subagent"
    assert resumed.role_attribution == "curator"
    assert resumed.parent_session_id == "session-a"
    assert [event.delegation_event_id for event in resumed.delegation_events] == [
        event.delegation_event_id for event in reparsed.delegation_events
    ]
    assert [call.call_id for call in resumed.all_tool_calls()] == ["exec-1", "exec-2"]
    assert [call.turn_id for call in resumed.all_tool_calls()] == ["turn-c", "turn-c"]
    assert resumed.turns[0].status == "completed"


def test_code_mode_call_attributes_a_change_row(tmp_path: Path) -> None:
    codex_home = tmp_path / ".codex"
    transcript_path = codex_home / "sessions" / "rollout-child.jsonl"
    _write_jsonl(
        transcript_path,
        [
            _subagent_meta_row(
                session_id="child-1",
                parent_session_id="session-a",
                timestamp="2026-08-04T22:33:14Z",
                cwd=str(tmp_path),
            ),
            _task_started_row(turn_id="turn-c", timestamp="2026-08-04T22:33:15Z"),
            _mcp_call_row(
                call_id="exec-1",
                tool="graph.store_node",
                arguments={"label": "NODE_A", "description": "Node A"},
                timestamp="2026-08-04T22:33:33Z",
            ),
        ],
    )

    adapter = CodexAdapter(codex_home=codex_home)
    observed = [_admit_for_attribution(adapter.parse_transcript(transcript_path), tmp_path)]
    matches = adapter.match_change_attribution(
        [
            {
                "change_id": "change-1",
                "operation": "create",
                "label": "NODE_A",
                "changed_at": "2026-08-04T22:33:34Z",
            }
        ],
        observed,
    )

    assert matches[0].status in {"certain", "probable"}
    assert matches[0].session_id == "child-1"
    assert matches[0].turn_id == "turn-c"
    assert matches[0].tool_call_id == "exec-1"
