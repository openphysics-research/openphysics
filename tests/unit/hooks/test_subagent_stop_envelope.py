"""Which id the SubagentStop hook posts, per harness envelope shape.

The daemon can only attribute a stop to the id the hook picked out of the
envelope, and the whole path swallows failure by design — so the id choice is
pinned here, envelope shape by envelope shape, through the hook's own
``main()``. Claude Code 2.1.x fires SubagentStop on the parent thread:
``agent_id`` is the sidechain and ``session_id`` the parent, so an envelope
carrying both must never post the parent's.
"""

from __future__ import annotations

import io
import json

from openphysics.hooks import subagent_stop


def _run(raw, monkeypatch) -> tuple[int, dict]:
    captured: dict = {}

    def _fake_post(path, payload, *, cwd_hint):
        captured["path"] = path
        captured["payload"] = payload
        captured["cwd_hint"] = cwd_hint

    monkeypatch.setattr(subagent_stop, "post_to_daemon", _fake_post)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(raw)))
    return subagent_stop.main(["--harness", "claude_code"]), captured


def test_claude_code_envelope_posts_the_agent_id(monkeypatch) -> None:
    """The observed 2.1.235 shape: snake_case ``agent_id`` alongside the
    parent's ``session_id``."""
    rc, captured = _run(
        {
            "hook_event_name": "SubagentStop",
            "session_id": "main-orchestrator",
            "agent_id": "sidechain-7",
            "agent_type": "general-purpose",
            "agent_transcript_path": "/w/.claude/sidechain-7.jsonl",
            "cwd": "/w",
        },
        monkeypatch,
    )
    assert rc == 0
    assert captured["path"] == "/subagent/stop"
    assert captured["payload"]["subagent_session_id"] == "sidechain-7"
    assert captured["cwd_hint"] == "/w"


def test_camelcase_agent_id_posts_the_agent_id(monkeypatch) -> None:
    """The sidechain transcript schema already drifted between cases; the
    camelCase spelling of the same field resolves to the same subagent."""
    rc, captured = _run(
        {
            "hook_event_name": "SubagentStop",
            "session_id": "main-orchestrator",
            "agentId": "sidechain-7",
        },
        monkeypatch,
    )
    assert rc == 0
    assert captured["payload"]["subagent_session_id"] == "sidechain-7"


def test_explicit_subagent_session_id_is_accepted(monkeypatch) -> None:
    rc, captured = _run(
        {"hook_event_name": "SubagentStop", "subagent_session_id": "sidechain-7"},
        monkeypatch,
    )
    assert rc == 0
    assert captured["payload"]["subagent_session_id"] == "sidechain-7"


def test_session_id_never_overrides_an_agent_id(monkeypatch) -> None:
    """The regression pin: posting the parent's id resolves to no binding, and
    every downstream signal goes dark."""
    for key in ("agent_id", "agentId", "subagent_session_id"):
        _, captured = _run(
            {"hook_event_name": "SubagentStop", "session_id": "main-orchestrator", key: "sidechain-7"},
            monkeypatch,
        )
        assert captured["payload"]["subagent_session_id"] == "sidechain-7"


def test_session_id_alone_is_the_last_resort(monkeypatch) -> None:
    """A harness whose SubagentStop fires on the subagent thread names it in
    ``session_id``. The daemon refuses the id if it turns out to be a main
    thread, so posting it is safe."""
    rc, captured = _run(
        {"hook_event_name": "SubagentStop", "session_id": "sidechain-7"}, monkeypatch
    )
    assert rc == 0
    assert captured["payload"]["subagent_session_id"] == "sidechain-7"


def test_envelope_without_any_id_posts_nothing(monkeypatch) -> None:
    rc, captured = _run({"hook_event_name": "SubagentStop", "cwd": "/w"}, monkeypatch)
    assert rc == 0
    assert captured == {}


def test_non_string_ids_are_ignored(monkeypatch) -> None:
    rc, captured = _run(
        {"hook_event_name": "SubagentStop", "agent_id": 7, "session_id": ""},
        monkeypatch,
    )
    assert rc == 0
    assert captured == {}


def test_hook_never_raises_or_posts_on_bad_stdin(monkeypatch) -> None:
    called = {"n": 0}

    def _fake_post(*_a, **_k):
        called["n"] += 1

    monkeypatch.setattr(subagent_stop, "post_to_daemon", _fake_post)
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    assert subagent_stop.main(["--harness", "claude_code"]) == 0
    assert called["n"] == 0
