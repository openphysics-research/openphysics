"""Codex envelope translator — Layer-1 hook wiring.

Feeds realistic Codex-shaped PreToolUse and PostToolUse envelopes through
``_envelopes/codex.py`` and asserts each maps to the normalized envelope
shape that ``pre_call.py`` / ``log_write.py`` consume. Mirrors the
Claude Code translator coverage in
``tests/integration/hooks/claude-code-envelope-translation/test_translator.py``.
"""

from __future__ import annotations

import pytest

from openphysics.hooks._envelopes import codex


def test_pre_tool_use_envelope_with_agent_id() -> None:
    raw = {
        "hook_event_name": "PreToolUse",
        "tool_name": "mcp__openphysics__comm_get_brief",
        "tool_input": {"brief_id": "brief-7"},
        "agent_id": "codex-agent-A",
        "session_id": "parent",
        "cwd": "/proj",
        "timestamp": "2026-05-26T12:00:00Z",
    }
    envelope = codex.translate(raw)
    assert envelope.event == "PreToolUse"
    assert envelope.tool_name == "mcp__openphysics__comm_get_brief"
    assert envelope.subagent_session_id == "codex-agent-A"
    assert envelope.tool_input == {"brief_id": "brief-7"}
    assert envelope.file_path is None
    assert envelope.cwd == "/proj"
    assert envelope.occurred_at == "2026-05-26T12:00:00Z"


def test_pre_tool_use_main_thread_falls_back_to_session_id() -> None:
    """Codex omits ``agent_id`` on main-thread calls; the translator
    falls back to ``session_id`` so the core Layer-1 plumbing
    sees a stable id.
    """
    raw = {
        "hook_event_name": "PreToolUse",
        "tool_name": "mcp__openphysics__comm_get_brief",
        "tool_input": {"brief_id": "brief-1"},
        "session_id": "main-thread",
    }
    envelope = codex.translate(raw)
    assert envelope.subagent_session_id == "main-thread"


def test_post_tool_use_envelope_extracts_file_path_from_write() -> None:
    raw = {
        "hook_event_name": "PostToolUse",
        "tool_name": "Write",
        "tool_input": {"file_path": "notes/x.md", "content": "..."},
        "session_id": "main",
    }
    envelope = codex.translate(raw)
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
    envelope = codex.translate(raw)
    assert envelope.file_path == "exploration.ipynb"


def test_pre_call_strategy_declares_updated_input() -> None:
    assert codex.pre_call_strategy() == "updated_input"


def test_unsupported_hook_event_name_raises() -> None:
    with pytest.raises(ValueError):
        codex.translate(
            {
                "hook_event_name": "SessionStart",
                "tool_name": "mcp__openphysics__comm_get_brief",
                "tool_input": {},
                "agent_id": "x",
            }
        )


def test_empty_subagent_id_returns_none() -> None:
    """Neither ``agent_id`` nor ``session_id`` → no subagent attribution."""
    raw = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Write",
        "tool_input": {"file_path": "x.md"},
    }
    envelope = codex.translate(raw)
    assert envelope.subagent_session_id is None
