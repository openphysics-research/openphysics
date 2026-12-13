"""Tests for the Claude Code provider adapter."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from openphysics.errors import OpenPhysicsError
from openphysics.project import ProjectPaths
from openphysics.providers.claude_code import ClaudeCodeAdapter
from openphysics.providers.claude_code.hooks_settings import write_claude_hooks_settings
from openphysics.providers.claude_code_paths import (
    _encode_resolved_project_path,
    encode_project_dir,
    project_transcript_dir,
    resolve_claude_code_paths,
)


# ── Helpers ───────────────────────────────────────────────────────────────────


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _claude_session_rows(
    *,
    session_id: str,
    label: str,
    call_id: str,
    prompt_id: str,
    timestamp: str,
    model: str = "claude-opus-4-6",
) -> list[dict]:
    """Produce a minimal synthetic Claude Code JSONL transcript."""
    return [
        # First line: permission-mode
        {
            "type": "permission-mode",
            "permissionMode": "default",
            "sessionId": session_id,
        },
        # User turn start (has promptId)
        {
            "parentUuid": None,
            "isSidechain": False,
            "type": "user",
            "message": {
                "role": "user",
                "content": f"Please store node {label}.",
            },
            "promptId": prompt_id,
            "uuid": "uuid-user-1",
            "timestamp": timestamp,
            "sessionId": session_id,
            "cwd": "/tmp/project",
        },
        # Assistant with MCP tool call
        {
            "parentUuid": "uuid-user-1",
            "isSidechain": False,
            "type": "assistant",
            "message": {
                "model": model,
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": call_id,
                        "name": "mcp__openphysics__graph_store_node",
                        "input": {
                            "label": label,
                            "content": "x^2",
                        },
                    }
                ],
                "stop_reason": "tool_use",
            },
            "requestId": "req-1",
            "uuid": "uuid-asst-1",
            "timestamp": "2026-04-23T18:00:01Z",
            "sessionId": session_id,
            "cwd": "/tmp/project",
        },
        # User with tool_result
        {
            "parentUuid": "uuid-asst-1",
            "isSidechain": False,
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": call_id,
                        "content": "ok",
                    }
                ],
            },
            "uuid": "uuid-user-2",
            "timestamp": "2026-04-23T18:00:02Z",
            "sessionId": session_id,
            "cwd": "/tmp/project",
        },
        # Assistant final reply
        {
            "parentUuid": "uuid-user-2",
            "isSidechain": False,
            "type": "assistant",
            "message": {
                "model": model,
                "role": "assistant",
                "content": [
                    {
                        "type": "text",
                        "text": f"Stored {label} successfully.",
                    }
                ],
                "stop_reason": "end_turn",
            },
            "requestId": "req-2",
            "uuid": "uuid-asst-2",
            "timestamp": "2026-04-23T18:00:03Z",
            "sessionId": session_id,
            "cwd": "/tmp/project",
        },
    ]


@dataclass
class _FakeBundle:
    """Minimal stand-in for InstructionBundle used in render tests."""

    bundle_id: str
    bundle_kind: str
    roles: tuple
    body: str
    title: str = ""
    visibility_request: Any = None
    content_hash: str = "abc123"
    role_id: str | None = None
    capability_id: str | None = None
    provides_tools: tuple = ()
    member_uid: str | None = None
    member_name: str | None = None
    member_slot: str | None = None
    member_model: str | None = None
    member_effort: str | None = None
    readers: tuple = ()
    main_skill_stems: tuple = ()


# ── Path encoding tests ───────────────────────────────────────────────────────


def test_encode_project_dir_unix() -> None:
    path = Path("/home/user/myproject")
    assert encode_project_dir(path) == "-home-user-myproject"


def test_encode_project_dir_nested() -> None:
    path = Path("/home/alice/OneDrive/Software/openphysics")
    assert encode_project_dir(path) == "-home-alice-OneDrive-Software-openphysics"


def test_encode_project_dir_windows_drive_keeps_drive_letter_first() -> None:
    """Windows project keys do not gain the POSIX path's leading dash."""

    assert _encode_resolved_project_path(
        r"C:\Users\researcher\OneDrive\Desktop\OpenPhysicsProjects"
    ) == "C--Users-researcher-OneDrive-Desktop-OpenPhysicsProjects"


def test_encode_project_dir_windows_unc_starts_with_flattened_separators() -> None:
    assert _encode_resolved_project_path(
        r"\\server\share\physics.project"
    ) == "--server-share-physics-project"


def test_encode_project_dir_flattens_underscore_and_dot() -> None:
    """Claude Code flattens every non-alphanumeric character, not just separators.

    Encoding only the separators mis-addresses any project path carrying an
    underscore or a dot: the computed directory does not exist, so
    ``transcript_sources`` returns nothing and the whole attribution chain
    silently no-ops.
    """
    assert (
        encode_project_dir(Path("/home/researcher/openphysics/dev/openphysics-dev_1"))
        == "-home-researcher-openphysics-dev-openphysics-dev-1"
    )
    assert encode_project_dir(Path("/tmp/tmp.BvYXXx3MrZ")) == "-tmp-tmp-BvYXXx3MrZ"
    assert encode_project_dir(Path("/home/user/my_proj.v2")) == "-home-user-my-proj-v2"


def test_encode_project_dir_yields_only_alnum_and_dash() -> None:
    encoded = encode_project_dir(Path("/home/user/a_b.c-d e+f"))
    assert set(encoded) <= set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-")
    assert encoded.startswith("-")


def test_project_transcript_dir_returns_correct_path(tmp_path: Path) -> None:
    claude_home = tmp_path / ".claude"
    paths = resolve_claude_code_paths(claude_home=str(claude_home))
    project_root = Path("/home/user/project")
    result = project_transcript_dir(paths, project_root)
    assert result == claude_home / "projects" / "-home-user-project"


# ── Transcript parsing tests ──────────────────────────────────────────────────


def test_parse_transcript_reconstructs_turn_and_tool_call(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    transcript_path = tmp_path / "session-a.jsonl"
    rows = _claude_session_rows(
        session_id="session-a",
        label="NODE_A",
        call_id="call-a",
        prompt_id="prompt-a",
        timestamp="2026-04-23T18:00:00Z",
    )
    _write_jsonl(transcript_path, rows)

    session = adapter.parse_transcript(transcript_path)

    assert session.session_id == "session-a"
    assert session.model == "claude-opus-4-6"
    assert session.cwd == "/tmp/project"
    assert len(session.turns) == 1

    turn = session.turns[0]
    assert turn.turn_id == "prompt-a"
    assert len(turn.tool_calls) == 1

    call = turn.tool_calls[0]
    assert call.name == "mcp__openphysics__graph_store_node"
    assert call.call_id == "call-a"
    assert call.output == "ok"

    # Assistant message text
    assert any("Stored NODE_A" in msg.text for msg in turn.messages)

    # Top-level transcripts (not under subagents/) are user-launched main sessions
    # even when they never delegate via the Agent tool.
    assert session.session_kind == "main"


def test_parse_transcript_subagent_id_comes_from_the_agent_id_envelope(
    tmp_path: Path,
) -> None:
    """A subagent transcript records the parent thread in ``sessionId`` and the
    subagent's own id in ``agentId``.

    ``agentId`` is the value the PreToolUse hook injects as
    ``subagent_session_id`` and the id ``agent_sessions`` is keyed by, so it is
    the session's own identity; the envelope ``sessionId`` is the parent link.
    """
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    subagent_dir = tmp_path / "parent-sess" / "subagents"
    subagent_dir.mkdir(parents=True)
    transcript_path = subagent_dir / "agent-af1c7b407737ed64c.jsonl"
    rows = _claude_session_rows(
        session_id="parent-sess",
        label="NODE_S",
        call_id="call-s",
        prompt_id="prompt-s",
        timestamp="2026-04-23T18:00:00Z",
    )
    for row in rows:
        row["agentId"] = "af1c7b407737ed64c"
        row["isSidechain"] = True
    _write_jsonl(transcript_path, rows)

    session = adapter.parse_transcript(transcript_path)

    assert session.session_kind == "subagent"
    assert session.session_id == "af1c7b407737ed64c"
    assert session.parent_session_id == "parent-sess"
    assert session.subagent_id == "af1c7b407737ed64c"
    assert session.attribution_identity() == "af1c7b407737ed64c"


def test_parse_transcript_subagent_id_falls_back_to_the_filename(
    tmp_path: Path,
) -> None:
    """Without an ``agentId`` envelope field the filename still carries the id."""
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    subagent_dir = tmp_path / "parent-sess" / "subagents"
    subagent_dir.mkdir(parents=True)
    transcript_path = subagent_dir / "agent-deadbeef.jsonl"
    _write_jsonl(
        transcript_path,
        _claude_session_rows(
            session_id="parent-sess",
            label="NODE_S",
            call_id="call-s",
            prompt_id="prompt-s",
            timestamp="2026-04-23T18:00:00Z",
        ),
    )

    session = adapter.parse_transcript(transcript_path)
    assert session.subagent_id == "deadbeef"


def test_parse_transcript_main_session_has_no_subagent_id(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    transcript_path = tmp_path / "session-main.jsonl"
    _write_jsonl(
        transcript_path,
        _claude_session_rows(
            session_id="session-main",
            label="NODE_M",
            call_id="call-m",
            prompt_id="prompt-m",
            timestamp="2026-04-23T18:00:00Z",
        ),
    )
    session = adapter.parse_transcript(transcript_path)
    assert session.subagent_id is None
    assert session.attribution_identity() == "session-main"


def test_parse_transcript_extracts_session_metadata(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    transcript_path = tmp_path / "session-b.jsonl"
    rows = _claude_session_rows(
        session_id="session-b",
        label="NODE_B",
        call_id="call-b",
        prompt_id="prompt-b",
        timestamp="2026-04-23T09:00:00Z",
    )
    _write_jsonl(transcript_path, rows)

    session = adapter.parse_transcript(transcript_path)
    assert session.provider == "claude_code"
    assert session.transcript_path == transcript_path


def test_parse_transcript_multi_turn(tmp_path: Path) -> None:
    """Two prompt_id user messages should create two turns."""
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    transcript_path = tmp_path / "session-multi.jsonl"

    turn1_rows = _claude_session_rows(
        session_id="session-multi",
        label="NODE_1",
        call_id="call-1",
        prompt_id="prompt-1",
        timestamp="2026-04-23T10:00:00Z",
    )
    turn2_rows = _claude_session_rows(
        session_id="session-multi",
        label="NODE_2",
        call_id="call-2",
        prompt_id="prompt-2",
        timestamp="2026-04-23T10:05:00Z",
    )
    # Remove the first permission-mode from the second batch (would be duplicate)
    turn2_rows = [r for r in turn2_rows if r.get("type") != "permission-mode"]
    _write_jsonl(transcript_path, turn1_rows + turn2_rows)

    session = adapter.parse_transcript(transcript_path)
    assert len(session.turns) == 2
    assert session.turns[0].turn_id == "prompt-1"
    assert session.turns[1].turn_id == "prompt-2"


def test_parse_transcript_detects_delegation_event(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    transcript_path = tmp_path / "session-main.jsonl"

    rows = [
        {"type": "permission-mode", "permissionMode": "default", "sessionId": "session-main"},
        {
            "type": "user",
            "message": {"role": "user", "content": "Delegate to curator."},
            "promptId": "prompt-x",
            "uuid": "u1",
            "timestamp": "2026-04-23T12:00:00Z",
            "sessionId": "session-main",
            "cwd": "/tmp/proj",
        },
        {
            "type": "assistant",
            "message": {
                "model": "claude-opus-4-6",
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "call-agent-1",
                        "name": "Agent",
                        "input": {
                            "subagent_type": "curator",
                            "prompt": "Curate draft:NODE_TMP",
                            "description": "Curate the draft node",
                        },
                    }
                ],
                "stop_reason": "tool_use",
            },
            "requestId": "req-x",
            "uuid": "u2",
            "timestamp": "2026-04-23T12:00:01Z",
            "sessionId": "session-main",
            "cwd": "/tmp/proj",
        },
    ]
    _write_jsonl(transcript_path, rows)

    session = adapter.parse_transcript(transcript_path)

    assert session.session_kind == "main"
    assert len(session.delegation_events) == 1

    ev = session.delegation_events[0]
    assert ev.provider == "claude_code"
    assert ev.parent_session_id == "session-main"
    assert ev.provider_action == "Agent"
    assert ev.inferred_roles == ["curator"]
    assert ev.confidence == "probable"
    assert "draft:NODE_TMP" in ev.inferred_targets


def test_delegating_sidechain_stays_a_subagent(tmp_path: Path) -> None:
    """A subagent that delegates is still a subagent.

    The transcript's location under ``subagents/`` is what settles the kind; an
    ``Agent`` tool_use inside it is the subagent's own delegation, not evidence
    that the thread is main. Reading it as main files the sidechain as a main
    thread — poisoning ``is_main_session``, presence and reclassification —
    while its delegation event still belongs to it.
    """
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    transcript_path = tmp_path / "parent-sess" / "subagents" / "agent-c0ffee.jsonl"

    rows = [
        {
            "type": "user",
            "message": {"role": "user", "content": "Delegate onward."},
            "promptId": "prompt-s",
            "uuid": "u1",
            "timestamp": "2026-04-23T12:00:00Z",
            "sessionId": "parent-sess",
            "agentId": "c0ffee",
            "isSidechain": True,
            "cwd": "/tmp/proj",
        },
        {
            "type": "assistant",
            "message": {
                "model": "claude-opus-4-6",
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "call-agent-s",
                        "name": "Agent",
                        "input": {
                            "subagent_type": "curator",
                            "prompt": "Curate draft:NODE_TMP",
                        },
                    }
                ],
                "stop_reason": "tool_use",
            },
            "requestId": "req-s",
            "uuid": "u2",
            "timestamp": "2026-04-23T12:00:01Z",
            "sessionId": "parent-sess",
            "agentId": "c0ffee",
            "isSidechain": True,
            "cwd": "/tmp/proj",
        },
    ]
    _write_jsonl(transcript_path, rows)

    session = adapter.parse_transcript(transcript_path)

    assert session.session_kind == "subagent"
    assert session.session_id == "c0ffee"
    assert session.parent_session_id == "parent-sess"
    assert len(session.delegation_events) == 1
    assert session.delegation_events[0].parent_session_id == "c0ffee"


def test_parse_transcript_incremental(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    transcript_path = tmp_path / "session-inc.jsonl"

    first_rows = _claude_session_rows(
        session_id="session-inc",
        label="NODE_INC",
        call_id="call-inc",
        prompt_id="prompt-inc",
        timestamp="2026-04-23T15:00:00Z",
    )
    _write_jsonl(transcript_path, first_rows)

    session1, offset1, pending1 = adapter.parse_transcript_incrementally(transcript_path)
    assert len(session1.turns) == 1
    assert offset1 == transcript_path.stat().st_size
    assert pending1 == ""

    # Append a second turn.
    second_turn_rows = [
        {
            "type": "user",
            "message": {"role": "user", "content": "Follow-up."},
            "promptId": "prompt-inc-2",
            "uuid": "u-follow",
            "timestamp": "2026-04-23T15:05:00Z",
            "sessionId": "session-inc",
            "cwd": "/tmp/project",
        },
        {
            "type": "assistant",
            "message": {
                "model": "claude-opus-4-6",
                "role": "assistant",
                "content": [{"type": "text", "text": "Done."}],
                "stop_reason": "end_turn",
            },
            "requestId": "req-2",
            "uuid": "u-asst-follow",
            "timestamp": "2026-04-23T15:05:01Z",
            "sessionId": "session-inc",
            "cwd": "/tmp/project",
        },
    ]
    with transcript_path.open("a", encoding="utf-8") as fh:
        for row in second_turn_rows:
            fh.write(json.dumps(row) + "\n")

    session2, offset2, pending2 = adapter.parse_transcript_incrementally(
        transcript_path,
        previous_session=session1,
        offset=offset1,
        pending_text=pending1,
    )
    assert len(session2.turns) == 2
    assert offset2 == transcript_path.stat().st_size
    assert pending2 == ""


# ── Transcript sources tests ──────────────────────────────────────────────────


def test_transcript_sources_scoped_to_project(tmp_path: Path) -> None:
    claude_home = tmp_path / ".claude"
    adapter = ClaudeCodeAdapter(claude_home=claude_home)

    project_root = Path("/home/user/myproject")
    project_dir = claude_home / "projects" / encode_project_dir(project_root)
    project_dir.mkdir(parents=True)

    # Create two session transcripts for this project.
    (project_dir / "session-111.jsonl").write_text("{}\n", encoding="utf-8")
    (project_dir / "session-222.jsonl").write_text("{}\n", encoding="utf-8")

    # Create transcript for a different project (should be excluded).
    other_dir = claude_home / "projects" / "-home-user-otherproject"
    other_dir.mkdir(parents=True)
    (other_dir / "session-999.jsonl").write_text("{}\n", encoding="utf-8")

    sources = adapter.transcript_sources(project_root)
    source_ids = {s.source_id for s in sources}

    assert "session-111" in source_ids
    assert "session-222" in source_ids
    assert "session-999" not in source_ids


def test_transcript_sources_includes_subagent_transcripts(tmp_path: Path) -> None:
    claude_home = tmp_path / ".claude"
    adapter = ClaudeCodeAdapter(claude_home=claude_home)

    project_root = Path("/home/user/myproject")
    project_dir = claude_home / "projects" / encode_project_dir(project_root)

    parent_session_id = "parent-session-abc"
    subagent_dir = project_dir / parent_session_id / "subagents"
    subagent_dir.mkdir(parents=True)
    (subagent_dir / "agent-a1b2c3d4.jsonl").write_text("{}\n", encoding="utf-8")

    sources = adapter.transcript_sources(project_root)
    source_ids = {s.source_id for s in sources}

    assert f"{parent_session_id}/agent-a1b2c3d4" in source_ids


def test_transcript_sources_finds_underscored_project_dir(tmp_path: Path) -> None:
    """Discovery must reach a project whose path contains ``_`` or ``.``.

    The directory name here is written out literally rather than through
    ``encode_project_dir`` so the test pins the real on-disk layout Claude Code
    produces, not whatever the encoder happens to compute.
    """
    claude_home = tmp_path / ".claude"
    adapter = ClaudeCodeAdapter(claude_home=claude_home)

    project_root = Path("/home/user/openphysics-dev_1")
    project_dir = claude_home / "projects" / "-home-user-openphysics-dev-1"
    project_dir.mkdir(parents=True)
    (project_dir / "session-abc.jsonl").write_text("{}\n", encoding="utf-8")

    sources = adapter.transcript_sources(project_root)
    assert {s.source_id for s in sources} == {"session-abc"}


def test_transcript_sources_returns_empty_for_nonexistent_project(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    sources = adapter.transcript_sources(Path("/nonexistent/project"))
    assert sources == []


def test_transcript_sources_returns_empty_when_no_project_root(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    sources = adapter.transcript_sources(None)
    assert sources == []


# ── Readiness checks tests ────────────────────────────────────────────────────


def test_readiness_fails_when_mcp_json_missing(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    checks = adapter.readiness_checks(tmp_path)
    check = next(c for c in checks if c.id == "mcp_config")
    assert check.status == "blocking"
    assert check.severity == "error"
    assert check.setup_action_id == "claude_code.create_mcp_config"


def test_readiness_flags_missing_attribution_hook(tmp_path: Path) -> None:
    """Without .claude/settings.json registering the pre_call hook, the
    attribution-hooks readiness check blocks (the parallel-subagent collision
    guard at the readiness surface)."""
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    checks = adapter.readiness_checks(tmp_path)
    hooks_check = next(c for c in checks if c.id == "hooks_registration")
    assert hooks_check.status == "blocking"
    assert hooks_check.severity == "error"
    assert hooks_check.setup_action_id == "claude_code.create_mcp_config"


def test_readiness_passes_attribution_hook_after_setup(tmp_path: Path) -> None:
    """run_setup_action registers the pre_call hook, so the attribution-hooks
    readiness check passes afterward."""
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    adapter.run_setup_action("create_mcp_config", tmp_path)
    checks = adapter.readiness_checks(tmp_path)
    hooks_check = next(c for c in checks if c.id == "hooks_registration")
    assert hooks_check.status == "ready"


def test_readiness_reads_hooks_from_provider_native_root_in_authoring_mode(
    tmp_path: Path,
) -> None:
    """In authoring mode the compose path writes ``.claude/settings.json`` under
    ``provider_native_root`` (``.tmp/native/``), not the repo root. The hooks
    readiness check must look there too, so a hook compose wrote is found rather
    than reported missing."""
    from openphysics.authoring_mode import (
        MARKER_KIND,
        MARKER_VERSION,
        marker_path,
        tmp_native_root,
    )
    from openphysics.project import ProjectPaths
    from openphysics.providers.claude_code.hooks_settings import (
        write_claude_hooks_settings,
    )

    # Mark the workspace as the authoring install repo.
    marker = marker_path(tmp_path)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(
        json.dumps({"kind": MARKER_KIND, "marker_version": MARKER_VERSION}),
        encoding="utf-8",
    )
    assert ProjectPaths(tmp_path).provider_native_root == tmp_native_root(tmp_path)

    # Compose writes the hooks under the native root, not the repo root.
    write_claude_hooks_settings(tmp_native_root(tmp_path))
    assert not (tmp_path / ".claude" / "settings.json").exists()

    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    checks = adapter.readiness_checks(tmp_path)
    hooks_check = next(c for c in checks if c.id == "hooks_registration")
    assert hooks_check.status == "ready"


def test_readiness_fails_on_malformed_mcp_json(tmp_path: Path) -> None:
    (tmp_path / ".mcp.json").write_text("not json{{{", encoding="utf-8")
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    checks = adapter.readiness_checks(tmp_path)
    assert checks[0].status == "blocking"
    assert "could not be parsed" in checks[0].message


def test_readiness_fails_when_openphysics_entry_missing(tmp_path: Path) -> None:
    config = {"mcpServers": {"other-server": {"command": "foo", "args": []}}}
    (tmp_path / ".mcp.json").write_text(json.dumps(config), encoding="utf-8")
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    checks = adapter.readiness_checks(tmp_path)
    assert checks[0].status == "blocking"
    assert "no 'mcpServers.openphysics' entry" in checks[0].message


def test_readiness_fails_when_wrong_project_root(tmp_path: Path) -> None:
    other_root = tmp_path / "other"
    other_root.mkdir()
    config = {
        "mcpServers": {
            "openphysics": {
                "command": "uv",
                "args": ["run", "python", "-m", "openphysics.mcp.server", "--project-root", str(other_root)],
            }
        }
    }
    (tmp_path / ".mcp.json").write_text(json.dumps(config), encoding="utf-8")
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    checks = adapter.readiness_checks(tmp_path)
    assert checks[0].status == "blocking"
    assert str(other_root) in checks[0].message


def test_readiness_passes_with_correct_mcp_json(tmp_path: Path) -> None:
    config = {
        "mcpServers": {
            "openphysics": {
                "command": "uv",
                "args": ["run", "python", "-m", "openphysics.mcp.server", "--project-root", str(tmp_path.resolve())],
            }
        }
    }
    (tmp_path / ".mcp.json").write_text(json.dumps(config), encoding="utf-8")
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    checks = adapter.readiness_checks(tmp_path)
    assert checks[0].status == "ready"
    assert checks[0].severity == "info"


# ── Setup action tests ────────────────────────────────────────────────────────


def test_setup_action_create_mcp_config_creates_file(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    result = adapter.run_setup_action("create_mcp_config", tmp_path)

    assert result.action_id == "create_mcp_config"
    mcp_path = tmp_path / ".mcp.json"
    assert mcp_path in result.changed_files
    assert mcp_path.exists()

    config = json.loads(mcp_path.read_text())
    assert "mcpServers" in config
    assert "openphysics" in config["mcpServers"]
    openphysics_entry = config["mcpServers"]["openphysics"]
    assert "--project-root" in openphysics_entry["args"]
    root_index = openphysics_entry["args"].index("--project-root")
    assert Path(openphysics_entry["args"][root_index + 1]).resolve() == tmp_path.resolve()


def test_setup_action_create_mcp_config_preserves_other_entries(tmp_path: Path) -> None:
    existing = {"mcpServers": {"other-server": {"command": "foo", "args": ["bar"]}}}
    (tmp_path / ".mcp.json").write_text(json.dumps(existing), encoding="utf-8")

    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    adapter.run_setup_action("create_mcp_config", tmp_path)

    config = json.loads((tmp_path / ".mcp.json").read_text())
    assert "other-server" in config["mcpServers"]
    assert "openphysics" in config["mcpServers"]


def test_setup_action_unknown_raises(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    with pytest.raises(ValueError, match="Unsupported"):
        adapter.run_setup_action("unknown_action", tmp_path)


def test_setup_action_then_readiness_passes(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    adapter.run_setup_action("create_mcp_config", tmp_path)
    checks = adapter.readiness_checks(tmp_path)
    assert checks[0].status == "ready"


def test_setup_action_creates_claude_md_with_import_when_missing(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    result = adapter.run_setup_action("create_mcp_config", tmp_path)

    claude_md = tmp_path / "CLAUDE.md"
    assert claude_md.exists()
    text = claude_md.read_text(encoding="utf-8")
    assert "@.openphysics/generated/claude_code/CLAUDE.md" in text
    # Managed-block markers are present so a future tool could spot the block.
    assert "openphysics: managed import" in text
    assert claude_md in result.changed_files
    assert result.metadata["claude_md_import_added"] is True


def test_setup_action_appends_import_to_existing_claude_md(tmp_path: Path) -> None:
    """Existing user content must be preserved verbatim."""
    user_text = "# My project\n\nHand-authored guidance the agent should follow.\n"
    (tmp_path / "CLAUDE.md").write_text(user_text, encoding="utf-8")

    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    adapter.run_setup_action("create_mcp_config", tmp_path)

    text = (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")
    assert text.startswith(user_text.rstrip())
    assert "@.openphysics/generated/claude_code/CLAUDE.md" in text


def test_setup_action_is_idempotent_for_claude_md(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    adapter.run_setup_action("create_mcp_config", tmp_path)
    first = (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")

    result = adapter.run_setup_action("create_mcp_config", tmp_path)
    second = (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")

    assert first == second
    assert result.metadata["claude_md_import_added"] is False
    assert (tmp_path / "CLAUDE.md") not in result.changed_files


def test_setup_action_respects_hand_rolled_import_line(tmp_path: Path) -> None:
    """A user can hand-roll the import without our managed-block markers."""
    (tmp_path / "CLAUDE.md").write_text(
        "@.openphysics/generated/claude_code/CLAUDE.md\n# Notes\n\nMore notes.\n",
        encoding="utf-8",
    )

    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    result = adapter.run_setup_action("create_mcp_config", tmp_path)

    text = (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")
    # Should not have appended a managed block.
    assert "openphysics: managed import" not in text
    assert result.metadata["claude_md_import_added"] is False


def test_render_skill_artifacts_installs_managed_include(tmp_path: Path) -> None:
    """Installs managed `@` include lines into the adapter-selected
    root entry file": every regenerate adds the managed include line to the
    project-root CLAUDE.md so the generated bundle is never orphaned."""
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    bundle = _FakeBundle(
        bundle_id="staff.orchestrator",
        bundle_kind="staff",
        roles=("orchestrator",),
        role_id="orchestrator",
        title="OpenPhysics Skill: Orchestrator",
        body="# Body\n",
        member_uid="main-1",
        member_name="openphysics-orchestrator",
        member_slot="main",
    )

    targets = adapter.render_skill_artifacts([bundle], ProjectPaths(tmp_path))
    claude_md = tmp_path / "CLAUDE.md"
    assert claude_md.exists(), "regenerate must install the managed @ include"
    assert "@.openphysics/generated/claude_code/CLAUDE.md" in claude_md.read_text(
        encoding="utf-8"
    )
    canon = next(t for t in targets if t.artifact_kind == "canon_project_instructions")
    assert canon.visibility_status == "exact"
    assert canon.setup_required is False

    # Second regenerate is idempotent: the managed block is not duplicated.
    adapter.render_skill_artifacts([bundle], ProjectPaths(tmp_path))
    text = claude_md.read_text(encoding="utf-8")
    assert text.count("@.openphysics/generated/claude_code/CLAUDE.md") == 1


def test_render_skill_artifacts_registers_pre_call_hook(tmp_path: Path) -> None:
    """Regression: the live compose path must write .claude/settings.json with the
    pre_call PreToolUse attribution hook.

    Before the fix, render_skill_artifacts rendered agents/skills but never wrote
    the hook settings, so every real project shipped with zero hooks and parallel
    subagents collided on the shared active-brief slot (cross-routed reports). This
    asserts the compose path now registers the hook + the rest of the hook set, and
    surfaces a hooks_settings RenderTarget."""
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    bundle = _FakeBundle(
        bundle_id="staff.calculator",
        bundle_kind="staff",
        roles=("calculator",),
        role_id="calculator",
        title="OpenPhysics Skill: Calculator",
        body="# Body\n",
        member_uid="sub-calc",
        member_name="openphysics-calculator",
        member_slot="subagent",
    )

    targets = adapter.render_skill_artifacts([bundle], ProjectPaths(tmp_path))

    settings_path = tmp_path / ".claude" / "settings.json"
    assert settings_path.exists(), "compose must write .claude/settings.json hooks"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    hook_events = settings.get("hooks", {})
    assert set(hook_events) == {
        "PreToolUse",
        "PostToolUse",
        "UserPromptSubmit",
        "Stop",
        "SubagentStop",
    }
    pre_cmds = [
        h.get("command", "")
        for entry in hook_events["PreToolUse"]
        for h in entry.get("hooks", [])
    ]
    assert any("openphysics.hooks.pre_call" in c for c in pre_cmds)
    assert any("openphysics.hooks.main_identity" in c for c in pre_cmds)
    assert any(t.artifact_kind == "harness_hooks_settings" for t in targets)


def test_render_skill_artifacts_preserves_user_hooks(tmp_path: Path) -> None:
    """The live render hook-merge must keep a pre-existing user-authored hook in
    .claude/settings.json alongside the OpenPhysics entries (end-to-end through
    render_skill_artifacts, not just the _merged_hook_entries unit)."""
    settings_dir = tmp_path / ".claude"
    settings_dir.mkdir(parents=True, exist_ok=True)
    (settings_dir / "settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "MyCustomTool",
                            "hooks": [{"type": "command", "command": "/usr/bin/my-audit"}],
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    bundle = _FakeBundle(
        bundle_id="staff.calculator",
        bundle_kind="staff",
        roles=("calculator",),
        role_id="calculator",
        title="OpenPhysics Skill: Calculator",
        body="# Body\n",
        member_uid="sub-calc",
        member_name="openphysics-calculator",
        member_slot="subagent",
    )

    adapter.render_skill_artifacts([bundle], ProjectPaths(tmp_path))

    settings = json.loads((settings_dir / "settings.json").read_text(encoding="utf-8"))
    pre_cmds = [
        h.get("command", "")
        for entry in settings["hooks"]["PreToolUse"]
        for h in entry.get("hooks", [])
    ]
    # The user's hook survives, and ours was added alongside it.
    assert "/usr/bin/my-audit" in pre_cmds
    assert any("openphysics.hooks.pre_call" in c for c in pre_cmds)


def _pre_tool_use_commands(settings_path: Path) -> list[str]:
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    return [
        h.get("command", "")
        for entry in settings["hooks"]["PreToolUse"]
        for h in entry.get("hooks", [])
    ]


def _colocated_settings(*, user_first: bool) -> dict:
    """A user handler co-located under OpenPhysics's *exact* PreToolUse matcher."""
    from openphysics.providers.claude_code.hooks_settings import _PRE_TOOL_USE_MATCHER

    user_hook = {"type": "command", "command": "/usr/bin/my-audit"}
    ours = {"type": "command", "command": "python -m openphysics.hooks.pre_call --harness claude_code"}
    handlers = [user_hook, ours] if user_first else [ours, user_hook]
    return {"hooks": {"PreToolUse": [{"matcher": _PRE_TOOL_USE_MATCHER, "hooks": handlers}]}}


@pytest.mark.parametrize("user_first", [True, False])
def test_colocated_user_handler_under_our_matcher_is_preserved_not_duplicated(
    tmp_path: Path, user_first: bool
) -> None:
    """A user handler co-located inside OpenPhysics's own matcher group is
    kept, and ours appears exactly once — for both handler orderings. Entry-level
    ownership double-registered (user-first) or dropped the user handler
    (ours-first); handler-level keying fixes both."""
    settings_dir = tmp_path / ".claude"
    settings_dir.mkdir(parents=True, exist_ok=True)
    settings_path = settings_dir / "settings.json"
    settings_path.write_text(json.dumps(_colocated_settings(user_first=user_first)), encoding="utf-8")

    write_claude_hooks_settings(tmp_path)

    cmds = _pre_tool_use_commands(settings_path)
    assert "/usr/bin/my-audit" in cmds, "co-located user handler must survive"
    pre_call = [c for c in cmds if "openphysics.hooks.pre_call" in c]
    assert len(pre_call) == 1, "our handler must be registered exactly once"


def test_colocated_merge_is_idempotent(tmp_path: Path) -> None:
    """A second compose over a co-located group is byte-identical (no drift)."""
    settings_dir = tmp_path / ".claude"
    settings_dir.mkdir(parents=True, exist_ok=True)
    settings_path = settings_dir / "settings.json"
    settings_path.write_text(json.dumps(_colocated_settings(user_first=True)), encoding="utf-8")

    _, first_hash = write_claude_hooks_settings(tmp_path)
    _, second_hash = write_claude_hooks_settings(tmp_path)
    assert first_hash == second_hash
    cmds = _pre_tool_use_commands(settings_path)
    assert "/usr/bin/my-audit" in cmds
    assert len([c for c in cmds if "openphysics.hooks.pre_call" in c]) == 1


# ── Change attribution tests ──────────────────────────────────────────────────


def test_change_attribution_matches_by_tool_and_label(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")

    # Build two sessions: one with a matching call, one unrelated.
    transcript_a = tmp_path / "session-a.jsonl"
    rows_a = _claude_session_rows(
        session_id="session-a",
        label="NODE_A",
        call_id="call-a",
        prompt_id="prompt-a",
        timestamp="2026-04-23T18:00:00Z",
    )
    _write_jsonl(transcript_a, rows_a)

    transcript_b = tmp_path / "session-b.jsonl"
    rows_b = _claude_session_rows(
        session_id="session-b",
        label="NODE_B",
        call_id="call-b",
        prompt_id="prompt-b",
        timestamp="2026-04-23T18:05:00Z",
    )
    _write_jsonl(transcript_b, rows_b)

    session_a = adapter.parse_transcript(transcript_a)
    session_b = adapter.parse_transcript(transcript_b)

    change_rows = [
        {
            "change_id": "1",
            "tool_name": "store_node",
            "label": "NODE_A",
            "changed_at": "2026-04-23T18:00:01Z",
        },
        {
            "change_id": "2",
            "tool_name": "store_node",
            "label": "UNMATCHED_NODE",
            "changed_at": "2026-04-23T19:00:00Z",
        },
    ]

    results = adapter.match_change_attribution(change_rows, [session_a, session_b])
    assert len(results) == 2

    result_map = {r.change_id: r for r in results}
    assert result_map["1"].status in {"certain", "probable"}
    assert result_map["1"].session_id == "session-a"
    assert result_map["2"].status in {"unattributed", "ambiguous"}


def test_change_attribution_blames_the_sidechain_not_its_parent(tmp_path: Path) -> None:
    """A sidechain transcript's envelope ``sessionId`` names the PARENT thread;
    its own identity is ``agentId`` — the id the PreToolUse hook injects and the
    id ``agent_sessions`` rows are keyed by. Stamping ``change_log.session_id``
    with the raw ``sessionId`` credits the main thread with a subagent's write
    and joins the row to a session that never made it."""
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")

    transcript = tmp_path / "agent-af2bf732.jsonl"
    rows = _claude_session_rows(
        session_id="parent-thread",
        label="NODE_S",
        call_id="call-s",
        prompt_id="prompt-s",
        timestamp="2026-04-23T18:00:00Z",
    )
    for row in rows:
        if row.get("type") in {"user", "assistant"}:
            row["isSidechain"] = True
            row["agentId"] = "af2bf732"
    _write_jsonl(transcript, rows)

    session = adapter.parse_transcript(transcript)
    assert session.session_id == "parent-thread"
    assert session.attribution_identity() == "af2bf732"

    change_rows = [
        {
            "change_id": "1",
            "tool_name": "store_node",
            "label": "NODE_S",
            "changed_at": "2026-04-23T18:00:01Z",
        }
    ]
    [result] = adapter.match_change_attribution(change_rows, [session])
    assert result.status in {"certain", "probable"}
    assert result.session_id == "af2bf732"


def test_change_attribution_empty_sessions_returns_unattributed(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    rows = [{"change_id": "x", "tool_name": "store_node", "label": "NODE_X"}]
    results = adapter.match_change_attribution(rows, [])
    assert results[0].status == "unattributed"


def test_dependency_reference_does_not_outrank_primary_label(tmp_path: Path) -> None:
    """When a later call mentions an earlier node's label only in `dependencies`,
    that's a reference, not a write. Attribution must prefer the call whose
    `label` field matches over a closer-in-time call that merely depends on the
    label."""
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    transcript_path = tmp_path / "session-d.jsonl"

    def _assistant_call(*, parent: str, uuid: str, ts: str, call_id: str, args: dict) -> dict:
        return {
            "parentUuid": parent, "type": "assistant",
            "message": {"model": "claude-sonnet-4-6", "role": "assistant", "content": [
                {"type": "tool_use", "id": call_id,
                 "name": "mcp__openphysics__graph_store_node", "input": args},
            ]},
            "uuid": uuid, "timestamp": ts,
            "sessionId": "session-d", "cwd": "/tmp/project",
        }

    rows = [
        {"type": "permission-mode", "permissionMode": "default", "sessionId": "session-d"},
        {
            "parentUuid": None, "type": "user", "promptId": "p1",
            "message": {"role": "user", "content": "store nodes"},
            "uuid": "u0", "timestamp": "2026-04-27T19:00:00Z",
            "sessionId": "session-d", "cwd": "/tmp/project",
        },
        # Primary write of NODE_X
        _assistant_call(parent="u0", uuid="a1", ts="2026-04-27T19:00:10Z",
                        call_id="call-x",
                        args={"label": "NODE_X", "content": "x"}),
        # Later call writing NODE_Y but referencing NODE_X in dependencies. This
        # call is closer in time to the change for NODE_X but is NOT the writer.
        _assistant_call(parent="a1", uuid="a2", ts="2026-04-27T19:00:14Z",
                        call_id="call-y",
                        args={"label": "NODE_Y", "content": "y",
                              "dependencies": ["NODE_X"]}),
    ]
    _write_jsonl(transcript_path, rows)
    session = adapter.parse_transcript(transcript_path)

    # Change for NODE_X lands between the two calls' timestamps; the dependency
    # reference call is actually closer in time.
    change_rows = [{
        "change_id": "1", "tool_name": "store_node",
        "label": "NODE_X", "changed_at": "2026-04-27T19:00:13Z",
    }]
    results = adapter.match_change_attribution(change_rows, [session])
    assert results[0].tool_call_id == "call-x"
    assert results[0].status in {"certain", "probable"}


def _node_w_session(
    adapter, transcript_path: Path, *, write: bool = True, read: bool = True
) -> object:
    """A session touching NODE_W: a write of it, a `graph.get_prenode` read of
    it, or both.

    The read is the trap `_PRIMARY_LABEL_KEYS` sets: it carries `label`, so
    before the write gate a pure read scored the full primary-overlap bonus —
    4.0, exactly the `probable` floor."""
    rows: list[dict] = [
        {"type": "permission-mode", "permissionMode": "default", "sessionId": "session-w"},
        {
            "parentUuid": None, "type": "user", "promptId": "p1",
            "message": {"role": "user", "content": "work on NODE_W"},
            "uuid": "u0", "timestamp": "2026-04-27T19:00:00Z",
            "sessionId": "session-w", "cwd": "/tmp/project",
        },
    ]
    if write:
        rows.append({
            "parentUuid": "u0", "type": "assistant",
            "message": {"model": "claude-sonnet-4-6", "role": "assistant", "content": [
                {"type": "tool_use", "id": "call-write",
                 "name": "mcp__openphysics__graph_store_node",
                 "input": {"label": "NODE_W", "content": "w"}},
            ]},
            "uuid": "a1", "timestamp": "2026-04-27T19:00:10Z",
            "sessionId": "session-w", "cwd": "/tmp/project",
        })
    if read:
        rows.append({
            "parentUuid": "a1" if write else "u0", "type": "assistant",
            "message": {"model": "claude-sonnet-4-6", "role": "assistant", "content": [
                {"type": "tool_use", "id": "call-read",
                 "name": "mcp__openphysics__graph_get_prenode",
                 "input": {"label": "NODE_W"}},
            ]},
            "uuid": "a2", "timestamp": "2026-04-27T19:00:20Z",
            "sessionId": "session-w", "cwd": "/tmp/project",
        })
    _write_jsonl(transcript_path, rows)
    return adapter.parse_transcript(transcript_path)


def test_a_read_naming_the_label_is_not_a_candidate(tmp_path: Path) -> None:
    """A read cannot have produced a `change_log` row, so it must not be scored
    against one — least of all at the full primary-label bonus. With the read as
    the only call naming the row, the honest answer is `unattributed`."""
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    session = _node_w_session(adapter, tmp_path / "session-w.jsonl", write=False)

    [result] = adapter.match_change_attribution(
        [{"change_id": "1", "label": "NODE_W", "changed_at": "2026-04-27T19:00:21Z"}],
        [session],
    )

    assert result.status == "unattributed"
    assert result.session_id is None


def test_a_write_candidate_beyond_the_window_is_not_a_candidate(tmp_path: Path) -> None:
    """Past the window the time term already contributed nothing, but the
    candidate still won on its label alone. Two hours from the row it is
    dropped, and a row left with no candidate stays `unattributed`."""
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    session = _node_w_session(adapter, tmp_path / "session-w.jsonl", read=False)

    [result] = adapter.match_change_attribution(
        [{"change_id": "1", "label": "NODE_W", "changed_at": "2026-04-27T21:00:10Z"}],
        [session],
    )

    assert result.status == "unattributed"
    assert result.session_id is None


def test_a_write_candidate_inside_the_window_still_attributes(tmp_path: Path) -> None:
    """The window is generous by design: fifty minutes out, the write is still
    the row's writer and attributes as it did before."""
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    session = _node_w_session(adapter, tmp_path / "session-w.jsonl")

    [result] = adapter.match_change_attribution(
        [{"change_id": "1", "label": "NODE_W", "changed_at": "2026-04-27T19:50:10Z"}],
        [session],
    )

    assert result.status in {"certain", "probable"}
    assert result.tool_call_id == "call-write"


def test_batch_paper_registration_attributes_its_change_rows(tmp_path: Path) -> None:
    """`lit_register_papers` names its write targets one level in, as
    `papers[].identifiers`, and a paper's change row carries the resolved key in
    `target_label_snapshot`. Both sides have to speak that vocabulary before a
    literature row can leave `ambiguous`."""
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    transcript_path = tmp_path / "session-lit.jsonl"
    rows = [
        {"type": "permission-mode", "permissionMode": "default", "sessionId": "session-lit"},
        {
            "parentUuid": None, "type": "user", "promptId": "p1",
            "message": {"role": "user", "content": "register these papers"},
            "uuid": "u0", "timestamp": "2026-04-27T19:00:00Z",
            "sessionId": "session-lit", "cwd": "/tmp/project",
        },
        {
            "parentUuid": "u0", "type": "assistant",
            "message": {"model": "claude-sonnet-4-6", "role": "assistant", "content": [
                {"type": "tool_use", "id": "call-lit",
                 "name": "mcp__openphysics__lit_register_papers",
                 "input": {"papers": [
                     {"identifiers": ["Dolan:2001tt"], "relevance": "conformal blocks", "tier": 1},
                     {"identifiers": ["Firat:2024ajp"], "relevance": "string field theory", "tier": 1},
                 ]}},
            ]},
            "uuid": "a1", "timestamp": "2026-04-27T19:00:10Z",
            "sessionId": "session-lit", "cwd": "/tmp/project",
        },
    ]
    _write_jsonl(transcript_path, rows)
    session = adapter.parse_transcript(transcript_path)

    def _paper_row(change_id: str, paper_key: str) -> dict:
        return {
            "change_id": change_id, "operation": "paper_register",
            "target_kind": "paper", "target_id": "7",
            "target_label_snapshot": paper_key, "field": "paper",
            "new_value": paper_key, "actor": "agent",
            "created_at": "2026-04-27T19:00:11Z",
        }

    results = adapter.match_change_attribution(
        [_paper_row("1", "Dolan:2001tt"), _paper_row("2", "Firat:2024ajp")],
        [session],
    )

    assert [result.status for result in results] == ["certain", "certain"]
    assert [result.tool_call_id for result in results] == ["call-lit", "call-lit"]
    assert results[0].matched_labels == ["Dolan:2001tt"]
    assert results[1].matched_labels == ["Firat:2024ajp"]


def test_failed_tool_calls_excluded_from_attribution_candidates(tmp_path: Path) -> None:
    """A retry-after-error pattern should attribute the change to the SUCCESSFUL
    call, not get muddled by the failed first attempt. Reproduces the
    GAUSSIAN_INTEGRAL_STANDARD smoke-test failure."""
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    transcript_path = tmp_path / "session-r.jsonl"
    rows: list[dict] = [
        {"type": "permission-mode", "permissionMode": "default", "sessionId": "session-r"},
        {
            "parentUuid": None, "type": "user", "promptId": "prompt-1",
            "message": {"role": "user", "content": "store a node"},
            "uuid": "u1", "timestamp": "2026-04-27T19:00:00Z",
            "sessionId": "session-r", "cwd": "/tmp/project",
        },
        # First call: fails (missing required fields)
        {
            "parentUuid": "u1", "type": "assistant",
            "message": {"model": "claude-sonnet-4-6", "role": "assistant", "content": [
                {"type": "tool_use", "id": "call-fail", "name": "mcp__openphysics__graph_store_node",
                 "input": {"label": "NODE_R", "content": "x^2"}}
            ]},
            "uuid": "a1", "timestamp": "2026-04-27T19:00:01Z",
            "sessionId": "session-r", "cwd": "/tmp/project",
        },
        # Tool error response
        {
            "parentUuid": "a1", "type": "user", "promptId": "prompt-2",
            "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "call-fail",
                 "content": "Error: validation failed", "is_error": True}
            ]},
            "uuid": "u2", "timestamp": "2026-04-27T19:00:02Z",
            "sessionId": "session-r", "cwd": "/tmp/project",
        },
        # Retry: succeeds
        {
            "parentUuid": "u2", "type": "assistant",
            "message": {"model": "claude-sonnet-4-6", "role": "assistant", "content": [
                {"type": "tool_use", "id": "call-ok", "name": "mcp__openphysics__graph_store_node",
                 "input": {"label": "NODE_R", "content": "x^2",
                           "variables_introduced": [], "variables_used": [], "assumptions": []}}
            ]},
            "uuid": "a2", "timestamp": "2026-04-27T19:00:30Z",
            "sessionId": "session-r", "cwd": "/tmp/project",
        },
        {
            "parentUuid": "a2", "type": "user",
            "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "call-ok", "content": "ok"}
            ]},
            "uuid": "u3", "timestamp": "2026-04-27T19:00:31Z",
            "sessionId": "session-r", "cwd": "/tmp/project",
        },
    ]
    _write_jsonl(transcript_path, rows)
    session = adapter.parse_transcript(transcript_path)

    # Parser tracks is_error from the tool_result envelope
    failed_calls = [c for c in session.all_tool_calls() if c.is_error]
    assert {c.call_id for c in failed_calls} == {"call-fail"}

    change_rows = [{
        "change_id": "1", "tool_name": "store_node",
        "label": "NODE_R", "changed_at": "2026-04-27T19:00:35Z",
    }]
    results = adapter.match_change_attribution(change_rows, [session])
    assert len(results) == 1
    # Attribution should pick the successful retry, not be ambiguous between two
    # equally-scored candidates.
    assert results[0].status in {"certain", "probable"}
    assert results[0].tool_call_id == "call-ok"


def test_setup_action_writes_settings_with_mcp_permission(tmp_path: Path) -> None:
    """Configure MCP also pre-approves OpenPhysics MCP tool calls so the agent is
    not prompted on every graph interaction."""
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    result = adapter.run_setup_action("create_mcp_config", tmp_path)

    settings_path = tmp_path / ".claude" / "settings.local.json"
    assert settings_path in result.changed_files
    assert settings_path.exists()
    settings = json.loads(settings_path.read_text())
    assert "openphysics" in settings.get("enabledMcpjsonServers", [])
    # enableAllProjectMcpServers is intentionally NOT set: it would pre-approve
    # every current and future .mcp.json server, not just openphysics. The
    # explicit enabledMcpjsonServers list is the whole consent.
    assert "enableAllProjectMcpServers" not in settings
    assert "mcp__openphysics" in settings.get("permissions", {}).get("allow", [])


def test_setup_action_settings_merges_with_existing(tmp_path: Path) -> None:
    settings_dir = tmp_path / ".claude"
    settings_dir.mkdir()
    (settings_dir / "settings.local.json").write_text(
        json.dumps({
            "permissions": {"allow": ["Bash(ls:*)"]},
            "someOtherSetting": "preserve-me",
            # Stamped by earlier setup runs; the rewrite drops the blanket
            # grant and keeps consent on the explicit server list.
            "enableAllProjectMcpServers": True,
        }),
        encoding="utf-8",
    )

    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    adapter.run_setup_action("create_mcp_config", tmp_path)

    settings = json.loads((settings_dir / "settings.local.json").read_text())
    assert settings["someOtherSetting"] == "preserve-me"
    assert "Bash(ls:*)" in settings["permissions"]["allow"]
    assert "mcp__openphysics" in settings["permissions"]["allow"]
    assert "enableAllProjectMcpServers" not in settings


# ── G1a: refuse to rewrite an unparseable harness-config file ────────────────


def test_setup_action_refuses_unparseable_mcp_config(tmp_path: Path) -> None:
    """An unparseable .mcp.json is left untouched rather than silently replaced
    (which would drop the user's other MCP servers)."""
    garbled = '{"mcpServers": {"other": {}},}'  # trailing comma → invalid JSON
    (tmp_path / ".mcp.json").write_text(garbled, encoding="utf-8")

    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    with pytest.raises(OpenPhysicsError):
        adapter.run_setup_action("create_mcp_config", tmp_path)
    assert (tmp_path / ".mcp.json").read_text(encoding="utf-8") == garbled


def test_setup_action_refuses_unparseable_settings_local(tmp_path: Path) -> None:
    settings_dir = tmp_path / ".claude"
    settings_dir.mkdir()
    garbled = '{"permissions": {"allow": []},}'
    (settings_dir / "settings.local.json").write_text(garbled, encoding="utf-8")

    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    with pytest.raises(OpenPhysicsError):
        adapter.run_setup_action("create_mcp_config", tmp_path)
    assert (settings_dir / "settings.local.json").read_text(encoding="utf-8") == garbled


def test_write_hooks_settings_refuses_unparseable(tmp_path: Path) -> None:
    settings_dir = tmp_path / ".claude"
    settings_dir.mkdir()
    garbled = '{"hooks": {},}'
    (settings_dir / "settings.json").write_text(garbled, encoding="utf-8")

    with pytest.raises(OpenPhysicsError):
        write_claude_hooks_settings(tmp_path)
    assert (settings_dir / "settings.json").read_text(encoding="utf-8") == garbled


# ── Skill artifact rendering tests ───────────────────────────────────────────


def test_render_skill_artifacts_subagent_creates_agent_definition(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")

    bundle = _FakeBundle(
        bundle_id="staff.curator",
        bundle_kind="staff",
        roles=("curator",),
        role_id="curator",
        title="OpenPhysics Skill: Curator",
        body="# Curator instructions\n\nDo curation work.",
        member_uid="sub-cur",
        member_name="openphysics-curator",
        member_slot="subagent",
    )

    targets = adapter.render_skill_artifacts([bundle], ProjectPaths(tmp_path))

    target_kinds = {target.artifact_kind for target in targets}
    assert "custom_agent_definition" in target_kinds
    assert "canon_project_instructions" in target_kinds

    canonical_file = (
        tmp_path / ".openphysics" / "agents" / "claude_code" / "openphysics-curator.md"
    )
    native_file = tmp_path / ".claude" / "agents" / "openphysics-curator.md"
    assert canonical_file.exists()
    assert native_file.exists()
    assert canonical_file.read_text(encoding="utf-8") == native_file.read_text(
        encoding="utf-8"
    )
    target_destinations = {Path(target.destination) for target in targets}
    assert canonical_file in target_destinations, (
        "RenderTarget.destination must point at the canonical OpenPhysics adapter "
        "location (.openphysics/agents/<harness>/<name>.md) per portability.md."
    )

    content = canonical_file.read_text(encoding="utf-8")
    assert "name: openphysics-curator" in content
    assert "model:" in content
    assert "color: green" in content
    assert "Curator instructions" in content
    lines = content.splitlines()
    assert lines[0] == "---"
    second_close = content.index("---", 4)
    assert second_close > 0


def test_render_skill_artifacts_main_writes_the_persona_skills(tmp_path: Path) -> None:
    """The main staff bundle must NOT land in .claude/agents/ (Claude Code
    would treat it as a spawnable subagent and the orchestrator could spawn a
    copy of itself); it renders as the persona skills under .claude/skills/."""
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    bundle = _FakeBundle(
        bundle_id="staff.orchestrator",
        bundle_kind="staff",
        roles=("orchestrator",),
        role_id="orchestrator",
        title="OpenPhysics Skill: Orchestrator",
        body="# Orchestrator persona body\n",
        member_uid="main-1",
        member_name="openphysics-orchestrator",
        member_slot="main",
        readers=("orchestrator",),
        main_skill_stems=(("openphysics-orchestrator", "Take the Orchestrator role."),),
    )

    targets = adapter.render_skill_artifacts([bundle], ProjectPaths(tmp_path))

    # No .claude/agents/ or .openphysics/agents/claude_code/ file for the
    # main bundle. The canonical location must not be populated either,
    # since Claude Code would still treat it as spawnable if mirrored.
    assert not (tmp_path / ".claude" / "agents" / "openphysics-orchestrator.md").exists()
    assert not (
        tmp_path / ".openphysics" / "agents" / "claude_code" / "openphysics-orchestrator.md"
    ).exists()

    skill = tmp_path / ".claude" / "skills" / "openphysics-orchestrator" / "SKILL.md"
    content = skill.read_text(encoding="utf-8")
    assert "name: openphysics-orchestrator" in content
    assert "description: Take the Orchestrator role." in content
    # The mains' tools are the session's, so no allowed-tools is written.
    assert "allowed-tools" not in content
    assert "Orchestrator persona body" in content
    # The retired persona artifact is not written.
    generated = tmp_path / ".openphysics" / "generated"
    assert not list(generated.glob("main_agent*.md"))

    persona_targets = [t for t in targets if t.artifact_kind == "main_agent_persona"]
    assert len(persona_targets) == 1
    assert persona_targets[0].destination == str(skill)


def test_render_skill_artifacts_merged_main_writes_every_assigned_stem(
    tmp_path: Path,
) -> None:
    """A merged joint-AO persona renders under both role stems and the bare
    `openphysics` entry point, from the one body."""
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    merged = _FakeBundle(
        bundle_id="staff.orchestrator--assistant",
        bundle_kind="staff",
        roles=("orchestrator", "assistant"),
        role_id="orchestrator",
        title="OpenPhysics Skill: Orchestrator-Assistant",
        body="# Merged persona body\n",
        member_uid="main-1",
        member_name="openphysics-main",
        member_slot="main",
        readers=("orchestrator", "assistant"),
        main_skill_stems=(
            ("openphysics-orchestrator", "Take the Orchestrator role."),
            ("openphysics-assistant", "Take the Assistant role."),
            ("openphysics", "Start an OpenPhysics main thread."),
        ),
    )

    targets = adapter.render_skill_artifacts([merged], ProjectPaths(tmp_path))

    skills = tmp_path / ".claude" / "skills"
    for stem in ("openphysics", "openphysics-assistant", "openphysics-orchestrator"):
        content = (skills / stem / "SKILL.md").read_text(encoding="utf-8")
        assert f"name: {stem}" in content
        assert "Merged persona body" in content
    persona_targets = [t for t in targets if t.artifact_kind == "main_agent_persona"]
    assert {Path(t.destination).parent.name for t in persona_targets} == {
        "openphysics",
        "openphysics-assistant",
        "openphysics-orchestrator",
    }


def test_render_skill_artifacts_emits_thin_canon_claude_md(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")

    bundle = _FakeBundle(
        bundle_id="staff.curator",
        bundle_kind="staff",
        roles=("curator",),
        role_id="curator",
        title="OpenPhysics Skill: Curator",
        body="# Curator instructions\n",
        member_uid="sub-cur",
        member_name="openphysics-curator",
        member_slot="subagent",
    )

    canon_body = "# OpenPhysics Project\n\nManaged framing.\n"
    targets = adapter.render_skill_artifacts(
        [bundle],
        ProjectPaths(tmp_path),
        canon_body=canon_body,
    )

    canon_targets = [t for t in targets if t.artifact_kind == "canon_project_instructions"]
    assert len(canon_targets) == 1
    canon = canon_targets[0]
    # render_skill_artifacts installs the managed @ include, so the canon
    # bundle is always reachable.
    assert canon.visibility_status == "exact"

    generated_file = tmp_path / ".openphysics" / "generated" / "claude_code" / "CLAUDE.md"
    assert generated_file.exists()
    content = generated_file.read_text()
    # The canon file is the flat authored body — no subagent directory
    # listing, and no role bodies.
    assert "Managed framing." in content
    assert "openphysics-curator" not in content
    assert "Curator instructions" not in content


def test_render_skill_artifacts_removes_stale_agents(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")

    agents_dir = tmp_path / ".claude" / "agents"
    agents_dir.mkdir(parents=True)

    stale_file = agents_dir / "openphysics-reviewer.md"
    stale_file.write_text("old content", encoding="utf-8")

    bundle = _FakeBundle(
        bundle_id="staff.curator",
        bundle_kind="staff",
        roles=("curator",),
        role_id="curator",
        title="OpenPhysics Skill: Curator",
        body="Curator body.",
        member_uid="sub-cur",
        member_name="openphysics-curator",
        member_slot="subagent",
    )
    adapter.render_skill_artifacts([bundle], ProjectPaths(tmp_path))

    assert not stale_file.exists()
    assert (agents_dir / "openphysics-curator.md").exists()


def test_render_skill_artifacts_model_from_member(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")

    bundle = _FakeBundle(
        bundle_id="staff.calculator",
        bundle_kind="staff",
        roles=("calculator",),
        role_id="calculator",
        title="OpenPhysics Skill: Calculator",
        body="Calculator body.",
        member_uid="sub-der",
        member_name="openphysics-calculator",
        member_slot="subagent",
        member_model="sonnet",
    )

    adapter.render_skill_artifacts([bundle], ProjectPaths(tmp_path))

    agent_file = tmp_path / ".claude" / "agents" / "openphysics-calculator.md"
    content = agent_file.read_text()
    assert "model: sonnet" in content


@pytest.mark.parametrize(
    "hostile", ["opus: rogue", "opus #nightly", "o'brien\nmodel", "  spaced out  "]
)
def test_render_skill_artifacts_hostile_model_keeps_frontmatter_parseable(
    tmp_path: Path, hostile: str
) -> None:
    """A free-typed staffing model value must not corrupt the agent frontmatter.

    The staffing panel's Other… entry reaches this renderer verbatim, so a
    value carrying YAML indicator characters (`:`, `#`, quotes, line breaks)
    must land as one quoted scalar — parseable, and reading back as the string
    that was typed, whitespace and all.
    """
    yaml = pytest.importorskip("yaml")
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")

    bundle = _FakeBundle(
        bundle_id="staff.calculator",
        bundle_kind="staff",
        roles=("calculator",),
        role_id="calculator",
        title="OpenPhysics Skill: Calculator",
        body="Calculator body.",
        member_uid="sub-der",
        member_name="openphysics-calculator",
        member_slot="subagent",
        member_model=hostile,
    )

    adapter.render_skill_artifacts([bundle], ProjectPaths(tmp_path))

    content = (tmp_path / ".claude" / "agents" / "openphysics-calculator.md").read_text()
    frontmatter = content.split("---\n", 1)[1].split("\n---", 1)[0]
    parsed = yaml.safe_load(frontmatter)
    assert parsed["model"] == hostile
    assert parsed["tools"]  # the rest of the frontmatter survives intact
    assert parsed["color"]


def test_render_skill_artifacts_capability_standalone_to_skills_dir(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")

    bundle = _FakeBundle(
        bundle_id="capability.mathematica",
        bundle_kind="capability_standalone",
        roles=(),
        capability_id="mathematica",
        title="Capability: Mathematica",
        body="# Mathematica capability\n\nSymbolic algebra.\n",
    )

    targets = adapter.render_skill_artifacts([bundle], ProjectPaths(tmp_path))

    cap_targets = [t for t in targets if t.artifact_kind == "capability_reference"]
    assert len(cap_targets) == 1
    skill_file = tmp_path / ".claude" / "skills" / "openphysics-mathematica" / "SKILL.md"
    assert skill_file.exists()
    text = skill_file.read_text()
    assert text.startswith("---\n")
    assert "name: openphysics-mathematica" in text
    assert "description:" in text
    assert "Symbolic algebra" in text
    assert "Mathematica capability" in text
    # Visibility upgraded to "exact" now that Claude Code recognizes the skill.
    assert cap_targets[0].visibility_status == "exact"


def test_capability_allowed_tools_render_in_claude_mcp_form(tmp_path: Path) -> None:
    # provides_tools are authored as flat capability_tool_name aliases; the
    # SKILL.md allowed-tools must render them in Claude Code's MCP wire form
    # (resolved alias -> canonical tool_id -> mcp__openphysics__*), the same
    # form the role tools: list uses. Bare aliases would not match.
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    bundle = _FakeBundle(
        bundle_id="capability.literature",
        bundle_kind="capability_standalone",
        roles=(),
        capability_id="literature",
        title="Capability: Literature",
        body="# Literature capability\n\nRead papers.\n",
        provides_tools=("list_papers", "get_paper_metadata"),
    )

    targets = adapter.render_skill_artifacts([bundle], ProjectPaths(tmp_path))

    skill_file = tmp_path / ".claude" / "skills" / "openphysics-literature" / "SKILL.md"
    text = skill_file.read_text()
    assert "allowed-tools:" in text
    assert "mcp__openphysics__lit_list_papers" in text
    assert "mcp__openphysics__lit_get_paper_metadata" in text
    # The flat alias must NOT leak through verbatim.
    assert "- list_papers" not in text
    cap_target = next(t for t in targets if t.artifact_kind == "capability_reference")
    assert cap_target.visibility_status == "exact"


def test_capability_allowed_tools_flags_unresolved_alias(tmp_path: Path) -> None:
    # An alias with no registry match is an authoring drift: it is omitted from
    # allowed-tools and surfaced as a diagnostic (advisory_only + note), not
    # silently dropped.
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    bundle = _FakeBundle(
        bundle_id="capability.literature",
        bundle_kind="capability_standalone",
        roles=(),
        capability_id="literature",
        title="Capability: Literature",
        body="# Literature capability\n\nRead papers.\n",
        provides_tools=("list_papers", "not_a_real_tool"),
    )

    targets = adapter.render_skill_artifacts([bundle], ProjectPaths(tmp_path))

    skill_file = tmp_path / ".claude" / "skills" / "openphysics-literature" / "SKILL.md"
    text = skill_file.read_text()
    assert "mcp__openphysics__lit_list_papers" in text
    assert "not_a_real_tool" not in text
    cap_target = next(t for t in targets if t.artifact_kind == "capability_reference")
    assert cap_target.visibility_status == "advisory_only"
    assert any("not_a_real_tool" in note for note in cap_target.compatibility_notes)


def test_render_skill_artifacts_cleans_stale_capability_skill_dirs(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")

    skills_dir = tmp_path / ".claude" / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    # Pre-existing stale entries: a flat file from the old schema and a stale
    # subdirectory from a previously composed capability that no longer exists.
    stale_flat = skills_dir / "openphysics-old.md"
    stale_flat.write_text("legacy", encoding="utf-8")
    stale_dir = skills_dir / "openphysics-removed"
    stale_dir.mkdir()
    (stale_dir / "SKILL.md").write_text("---\nname: openphysics-removed\n---\n", encoding="utf-8")

    bundle = _FakeBundle(
        bundle_id="capability.mathematica",
        bundle_kind="capability_standalone",
        roles=(),
        capability_id="mathematica",
        title="Capability: Mathematica",
        body="# Mathematica capability\n\nSymbolic algebra.\n",
    )

    adapter.render_skill_artifacts([bundle], ProjectPaths(tmp_path))

    assert not stale_flat.exists()
    assert not stale_dir.exists()
    assert (skills_dir / "openphysics-mathematica" / "SKILL.md").exists()


# ── Capabilities tests ────────────────────────────────────────────────────────


def test_capabilities_returns_expected_statuses(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    caps = adapter.capabilities()
    assert caps.skills == "exact"
    assert caps.native_delegation == "exact"
    assert caps.transcript_observation == "exact"
    assert caps.context_policies["fresh"] == "exact"
    assert caps.context_policies["resume_existing"] == "advisory_only"


# ── resolve_instruction_visibility tests ─────────────────────────────────────


def test_resolve_visibility_staff_subagent_is_exact(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")

    class _FakeVis:
        bundle_id = "staff.curator"
        member_slot = "subagent"

    result = adapter.resolve_instruction_visibility(_FakeVis())
    assert result["status"] == "exact"


def test_resolve_visibility_staff_main_is_advisory(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")

    class _FakeVis:
        bundle_id = "staff.orchestrator"
        member_slot = "main"

    result = adapter.resolve_instruction_visibility(_FakeVis())
    assert result["status"] == "advisory_only"


# ── resolve_model_effort tests ────────────────────────────────────────────────


def test_resolve_model_effort_subagent_is_exact(tmp_path: Path) -> None:
    """A subagent's model and effort are written into its agent definition's
    frontmatter, which Claude Code applies when it spawns the subagent."""
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    staffing = {
        "curator": {"assignment": "subagent", "model": "sonnet", "effort": "high"},
    }
    result = adapter.resolve_model_effort(staffing)
    assert result["curator"]["model"]["status"] == "exact"
    assert result["curator"]["effort"]["status"] == "exact"
    assert result["curator"]["effort"]["requested"] == "high"


def test_resolve_model_effort_main_is_advisory(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    staffing = {
        "orchestrator": {"assignment": "main", "model": "opus", "effort": "high"},
    }
    result = adapter.resolve_model_effort(staffing)
    assert result["orchestrator"]["model"]["status"] == "advisory_only"
    assert result["orchestrator"]["effort"]["status"] == "advisory_only"


# ── _build_agent_frontmatter: capability preload sigil ────────────────────────


def _stub_bundle(**kwargs: Any) -> Any:
    """Minimal duck-typed bundle for ``_build_agent_frontmatter``."""
    @dataclass
    class _Bundle:
        bundle_id: str = "openphysics-test"
        roles: tuple[str, ...] = ("test",)
        role_id: str = "test"
        member_name: str | None = None
        member_model: str | None = None
        composed_tool_ids: tuple[str, ...] = ()
        preload_capability_ids: tuple[str, ...] = ()

    return _Bundle(**kwargs)


def test_build_agent_frontmatter_emits_skills_field_when_preload_set() -> None:
    """A bundle carrying ``preload_capability_ids`` renders a ``skills:``
    YAML line whose entries match the ``_capability_skill_name`` shape.
    """
    from openphysics.providers.claude_code.adapter import _build_agent_frontmatter

    bundle = _stub_bundle(
        preload_capability_ids=("literature", "mathematica"),
    )
    out = _build_agent_frontmatter(bundle)
    # Claude Code expects kebab-case skill names with the openphysics- prefix.
    assert "skills: [openphysics-literature, openphysics-mathematica]" in out


def test_build_agent_frontmatter_omits_skills_field_when_no_preload() -> None:
    """When no capability is preloaded the ``skills:`` field is suppressed
    so the agent file remains as small as possible."""
    from openphysics.providers.claude_code.adapter import _build_agent_frontmatter

    bundle = _stub_bundle(preload_capability_ids=())
    out = _build_agent_frontmatter(bundle)
    assert "skills:" not in out


# --- the JSON files a second compose or configure does not write ------------

_OLD_NS = 1_000_000_000


def _aged(paths: list[Path]) -> dict[Path, tuple[int, int, bytes]]:
    """Give each file an old modification time; answer its time, inode and
    bytes."""
    import os

    for path in paths:
        os.utime(path, ns=(_OLD_NS, _OLD_NS))
    return {path: (path.stat().st_mtime_ns, path.stat().st_ino, path.read_bytes()) for path in paths}


def _state(paths: list[Path]) -> dict[Path, tuple[int, int, bytes]]:
    return {path: (path.stat().st_mtime_ns, path.stat().st_ino, path.read_bytes()) for path in paths}


def test_a_second_compose_leaves_the_settings_files_modification_time(tmp_path: Path) -> None:
    import copy

    from openphysics.adapters import regenerate
    from openphysics.project import DEFAULT_CONFIG

    config = copy.deepcopy(DEFAULT_CONFIG)
    staff = [m for m in config["staff"] if m.get("slot") == "main"]
    regenerate(tmp_path, staff=staff, capabilities=config["capabilities"], harnesses=("claude_code",))
    settings = tmp_path / ".claude" / "settings.json"
    before = _aged([settings])

    regenerate(tmp_path, staff=staff, capabilities=config["capabilities"], harnesses=("claude_code",))

    assert _state([settings]) == before


def test_a_second_configure_leaves_the_three_files_modification_times(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude-home")
    adapter.run_setup_action("create_mcp_config", tmp_path)
    files = [
        tmp_path / ".mcp.json",
        tmp_path / ".claude" / "settings.local.json",
        tmp_path / ".claude" / "settings.json",
    ]
    before = _aged(files)

    adapter.run_setup_action("create_mcp_config", tmp_path)

    assert _state(files) == before


def test_a_file_that_holds_the_entries_in_its_own_layout_is_not_reformatted(
    tmp_path: Path,
) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude-home")
    adapter.run_setup_action("create_mcp_config", tmp_path)
    local = tmp_path / ".claude" / "settings.local.json"
    compact = json.dumps(json.loads(local.read_text(encoding="utf-8")), separators=(",", ":"))
    local.write_text(compact, encoding="utf-8")

    adapter.run_setup_action("create_mcp_config", tmp_path)

    assert local.read_text(encoding="utf-8") == compact


def test_a_settings_file_claude_code_changed_meanwhile_is_loaded_once_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude Code writes ``.claude/settings.local.json`` itself: a key it
    wrote between the load and the replacement is kept, and ours is added to
    it."""
    from openphysics.providers import _harness_files

    local = tmp_path / ".claude" / "settings.local.json"
    local.parent.mkdir()
    local.write_text('{"model": "a"}\n', encoding="utf-8")
    real = _harness_files.replace_bytes
    calls: list[Path] = []

    def meanwhile(path, data, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(Path(path))
        if Path(path) == local and calls.count(local) == 1:
            local.write_text('{"model": "a", "theme": "dark"}\n', encoding="utf-8")
        return real(path, data, **kwargs)

    monkeypatch.setattr(_harness_files, "replace_bytes", meanwhile)
    ClaudeCodeAdapter._write_claude_settings(tmp_path)

    settings = json.loads(local.read_text(encoding="utf-8"))
    assert calls.count(local) == 2
    assert settings["theme"] == "dark" and settings["model"] == "a"
    assert "openphysics" in settings["enabledMcpjsonServers"]


def test_the_configure_names_the_json_files_it_wrote(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude-home")
    files = [
        tmp_path / ".mcp.json",
        tmp_path / ".claude" / "settings.local.json",
        tmp_path / ".claude" / "settings.json",
    ]
    first = adapter.run_setup_action("create_mcp_config", tmp_path)
    assert all(path in first.changed_files for path in files)

    second = adapter.run_setup_action("create_mcp_config", tmp_path)
    assert not any(path in second.changed_files for path in files)

    (tmp_path / ".claude" / "settings.local.json").write_text("{}\n", encoding="utf-8")
    third = adapter.run_setup_action("create_mcp_config", tmp_path)
    assert [path for path in files if path in third.changed_files] == [files[1]]
