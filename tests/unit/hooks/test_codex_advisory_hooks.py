"""Codex advisory/liveness hooks parse Codex's verified hook envelopes.

The advisory hooks (``main_identity``, ``turn_start``, ``turn_end``,
``subagent_stop``) read the raw stdin envelope directly — they bypass the
``NormalizedEnvelope`` translator, which serves only the attribution hooks
(``hooks/_envelope.py`` documents that only ``pre_call`` / ``log_write`` see it).
These envelopes are built from Codex's verified input schema
(``codex-rs hooks/src/schema.rs``, v0.142.2): snake_case ``session_id`` / ``cwd``,
``agent_id`` on subagent events, and no ``timestamp`` field.
"""

from __future__ import annotations

import io
import json
import sys
import urllib.request
from typing import Any

import pytest

from openphysics.hooks import main_identity, subagent_stop, turn_end, turn_start


def _feed_stdin(monkeypatch: Any, payload: dict[str, Any]) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))


def test_main_identity_extracts_session_and_role_from_codex_envelope(
    monkeypatch: Any,
) -> None:
    """A Codex ``PreToolUse`` envelope on ``workflow.get_status`` yields the main
    thread's ``session_id`` and the ``role_set`` argument."""
    captured: dict[str, Any] = {}

    def fake_post(path: str, payload: dict[str, Any], *, cwd_hint: str | None) -> None:
        captured.update(path=path, payload=payload, cwd_hint=cwd_hint)

    monkeypatch.setattr(main_identity, "post_to_daemon", fake_post)
    _feed_stdin(
        monkeypatch,
        {
            "session_id": "main-1",
            "turn_id": "t-1",
            "cwd": "/work/proj",
            "hook_event_name": "PreToolUse",
            "model": "gpt-x",
            "permission_mode": "default",
            "tool_name": "mcp__openphysics__workflow_get_status",
            "tool_input": {"role_set": "assistant"},
            "tool_use_id": "u-1",
        },
    )
    assert main_identity.main(["--harness", "codex"]) == 0
    assert captured["path"] == "/session/identity"
    assert captured["payload"]["session_id"] == "main-1"
    assert captured["payload"]["role_set"] == "assistant"
    assert captured["cwd_hint"] == "/work/proj"


def test_main_identity_ignores_non_status_tool(monkeypatch: Any) -> None:
    """The belt-and-suspenders tool guard drops a PreToolUse on any other tool."""
    posted: list[Any] = []
    monkeypatch.setattr(
        main_identity, "post_to_daemon", lambda *a, **k: posted.append((a, k))
    )
    _feed_stdin(
        monkeypatch,
        {
            "session_id": "main-1",
            "cwd": "/work/proj",
            "tool_name": "mcp__openphysics__comm_write_report",
            "tool_input": {"role_set": "assistant"},
        },
    )
    assert main_identity.main(["--harness", "codex"]) == 0
    assert posted == []


def test_turn_start_extracts_session_from_codex_envelope(monkeypatch: Any) -> None:
    """A Codex ``UserPromptSubmit`` envelope carries ``session_id`` + ``cwd``."""
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        turn_start,
        "post_to_daemon",
        lambda path, payload, *, cwd_hint: captured.update(
            path=path, payload=payload, cwd_hint=cwd_hint
        ),
    )
    _feed_stdin(
        monkeypatch,
        {
            "session_id": "main-9",
            "turn_id": "t-2",
            "cwd": "/work/proj",
            "hook_event_name": "UserPromptSubmit",
            "prompt": "hello",
        },
    )
    assert turn_start.main(["--harness", "codex"]) == 0
    assert captured["path"] == "/session/turn-start"
    assert captured["payload"]["session_id"] == "main-9"
    assert captured["cwd_hint"] == "/work/proj"


def test_turn_end_extracts_session_from_codex_envelope(monkeypatch: Any) -> None:
    """A Codex ``Stop`` envelope carries ``session_id`` + ``cwd`` (no ``agent_id``)."""
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        turn_end,
        "post_to_daemon",
        lambda path, payload, *, cwd_hint: captured.update(
            path=path, payload=payload, cwd_hint=cwd_hint
        ),
    )
    _feed_stdin(
        monkeypatch,
        {
            "session_id": "main-9",
            "turn_id": "t-2",
            "cwd": "/work/proj",
            "hook_event_name": "Stop",
            "stop_hook_active": False,
            "last_assistant_message": "done",
        },
    )
    assert turn_end.main(["--harness", "codex"]) == 0
    assert captured["path"] == "/session/turn-end"
    assert captured["payload"]["session_id"] == "main-9"


def test_subagent_stop_uses_agent_id_not_session_id() -> None:
    """The crux: Codex ``SubagentStop`` carries ``session_id`` (the MAIN session)
    AND ``agent_id`` (the subagent). ``pre_call`` injected the subagent's
    ``agent_id`` as the brief binding key, so the stop notice must report
    ``agent_id`` — not the main ``session_id`` — or it would resolve the wrong brief.
    """
    extracted = subagent_stop._extract_subagent_session_id(
        {
            "session_id": "main-1",
            "agent_id": "sub-7",
            "agent_type": "explorer",
            "cwd": "/work/proj",
            "hook_event_name": "SubagentStop",
            "stop_hook_active": False,
        }
    )
    assert extracted == "sub-7"


@pytest.mark.parametrize("initialized", [False, True])
def test_guard_subagent_stop_self_gates_without_openphysics(
    monkeypatch: Any, tmp_path: Any, initialized: bool
) -> None:
    asked = []

    def _record(_handler, request):
        asked.append(request.full_url)
        raise OSError("recorded")

    state = tmp_path / ".openphysics"
    state.mkdir()
    (state / "daemon.json").write_text(json.dumps({"port": 8765}))
    if initialized:
        (state / "graph.db").touch()
        (state / "config.json").write_text("{}")
    monkeypatch.setattr(urllib.request.HTTPHandler, "http_open", _record)
    monkeypatch.setenv("OPENPHYSICS_PROJECT_ROOT", str(tmp_path))
    _feed_stdin(
        monkeypatch,
        {
            "session_id": "main-1",
            "agent_id": "sub-7",
            "cwd": str(tmp_path),
            "hook_event_name": "SubagentStop",
        },
    )
    assert subagent_stop.main(["--harness", "codex"]) == 0
    assert asked == (["http://127.0.0.1:8765/health"] if initialized else [])
