"""Claude Code envelope translator (supports harness-independence).

Feeds realistic Claude-Code-shaped PreToolUse and PostToolUse envelopes
through ``_envelopes/claude_code.py`` and asserts each maps to the
normalized envelope shape that ``pre_call.py`` / ``log_write.py``
consume.
"""

from __future__ import annotations

from openphysics.hooks._envelopes import claude_code


def test_pre_tool_use_envelope_with_agent_id() -> None:
    raw = {
        "hook_event_name": "PreToolUse",
        "tool_name": "mcp__openphysics__comm_get_brief",
        "tool_input": {"brief_id": "brief-7"},
        "agent_id": "agent-A",
        "session_id": "parent",
        "cwd": "/proj",
        "timestamp": "2026-05-22T12:00:00Z",
    }
    envelope = claude_code.translate(raw)
    assert envelope.event == "PreToolUse"
    assert envelope.tool_name == "mcp__openphysics__comm_get_brief"
    assert envelope.subagent_session_id == "agent-A"
    assert envelope.tool_input == {"brief_id": "brief-7"}
    assert envelope.file_path is None
    assert envelope.cwd == "/proj"
    assert envelope.occurred_at == "2026-05-22T12:00:00Z"


def test_post_tool_use_envelope_extracts_file_path_from_write() -> None:
    raw = {
        "hook_event_name": "PostToolUse",
        "tool_name": "Write",
        "tool_input": {"file_path": "notes/x.md", "content": "..."},
        "session_id": "main",
    }
    envelope = claude_code.translate(raw)
    assert envelope.event == "PostToolUse"
    assert envelope.file_path == "notes/x.md"
    assert envelope.subagent_session_id == "main"


def test_post_tool_use_envelope_extracts_notebook_path() -> None:
    raw = {
        "hook_event_name": "PostToolUse",
        "tool_name": "NotebookEdit",
        "tool_input": {"notebook_path": "exploration.ipynb", "new_source": "..."},
        "session_id": "main",
    }
    envelope = claude_code.translate(raw)
    assert envelope.file_path == "exploration.ipynb"


def test_pre_call_strategy_declares_updated_input() -> None:
    assert claude_code.pre_call_strategy() == "updated_input"
