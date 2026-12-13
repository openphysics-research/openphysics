"""Unit tests for the band-3 main-thread hooks (identity / turn-start / turn-end).

These advisory hooks read the raw harness envelope from stdin and POST to the
daemon. The tests pin the payload each builds, the ``workflow.get_status`` gate on
the identity hook, and the must-never-raise / never-POST contract on bad input.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

from openphysics.hooks import main_identity, turn_end, turn_start
from openphysics.hooks._post import post_to_daemon


def _run(module, raw, monkeypatch):
    captured: dict = {}

    def _fake_post(path, payload, *, cwd_hint):
        captured["path"] = path
        captured["payload"] = payload
        captured["cwd_hint"] = cwd_hint

    monkeypatch.setattr(module, "post_to_daemon", _fake_post)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(raw)))
    rc = module.main(["--harness", "claude_code"])
    return rc, captured


def test_turn_start_posts_session_id(monkeypatch) -> None:
    rc, captured = _run(
        turn_start,
        {"hook_event_name": "UserPromptSubmit", "session_id": "main-O", "cwd": "/w"},
        monkeypatch,
    )
    assert rc == 0
    assert captured["path"] == "/session/turn-start"
    assert captured["payload"]["session_id"] == "main-O"
    assert captured["cwd_hint"] == "/w"


def test_turn_end_posts_session_id(monkeypatch) -> None:
    rc, captured = _run(
        turn_end,
        {"hook_event_name": "Stop", "session_id": "main-O", "cwd": "/w"},
        monkeypatch,
    )
    assert rc == 0
    assert captured["path"] == "/session/turn-end"
    assert captured["payload"] == {"session_id": "main-O"}


def test_identity_posts_role_set_on_get_status(monkeypatch) -> None:
    rc, captured = _run(
        main_identity,
        {
            "hook_event_name": "PreToolUse",
            "session_id": "main-O",
            "tool_name": "mcp__openphysics__workflow_get_status",
            "tool_input": {"role_set": "orchestrator"},
            "cwd": "/w",
        },
        monkeypatch,
    )
    assert rc == 0
    assert captured["path"] == "/session/identity"
    assert captured["payload"]["session_id"] == "main-O"
    assert captured["payload"]["role_set"] == "orchestrator"
    assert captured["payload"]["cwd"] == "/w"


def test_identity_ignores_non_get_status_tool(monkeypatch) -> None:
    rc, captured = _run(
        main_identity,
        {
            "hook_event_name": "PreToolUse",
            "session_id": "main-O",
            "tool_name": "mcp__openphysics__comm_write_report",
            "tool_input": {"role_set": "curator"},
        },
        monkeypatch,
    )
    assert rc == 0
    assert captured == {}  # not get_status -> no POST


def test_identity_ignores_missing_role_set(monkeypatch) -> None:
    rc, captured = _run(
        main_identity,
        {
            "hook_event_name": "PreToolUse",
            "session_id": "main-O",
            "tool_name": "mcp__openphysics__workflow_get_status",
            "tool_input": {},
        },
        monkeypatch,
    )
    assert rc == 0
    assert captured == {}


def test_hooks_never_raise_or_post_on_bad_stdin(monkeypatch) -> None:
    for module in (main_identity, turn_start, turn_end):
        called = {"n": 0}

        def _fake_post(*_a, **_k):
            called["n"] += 1

        monkeypatch.setattr(module, "post_to_daemon", _fake_post)
        monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
        assert module.main(["--harness", "claude_code"]) == 0
        assert called["n"] == 0


def test_post_to_daemon_swallows_unresolvable_project(tmp_path: Path) -> None:
    # No daemon / no project at the hint -> best-effort: returns without raising
    # (the never-block-the-turn contract).
    post_to_daemon("/session/turn-start", {"session_id": "x"}, cwd_hint=str(tmp_path))
