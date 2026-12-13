from __future__ import annotations

import json
import sys
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from openphysics.logging import ProjectLogger, read_log_records
from openphysics.project import ProjectPaths
from openphysics.providers.codex import CodexAdapter
from openphysics.providers.codex_paths import project_codex_config_path
from openphysics.service import BackendService
from openphysics.transcripts import TranscriptWatcher


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _recent(offset_seconds: int = 0) -> str:
    """A transcript stamp near now, for a fixture matched against live rows.

    Change attribution bounds a candidate at
    ``CHANGE_ATTRIBUTION_WINDOW_SECONDS`` from the row it might have written, so
    a fixture whose transcript is dated years from the ``change_log`` row it is
    meant to attribute proves nothing. Tests that pass their own ``created_at``
    keep their fixed stamps; only the ones matching against rows the store wrote
    at test time need this.
    """

    base = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=1)
    return (base + timedelta(seconds=offset_seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _shift(timestamp: str, seconds: int) -> str:
    """``timestamp`` moved on by ``seconds``, in the same wire spelling."""

    moved = datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=UTC
    ) + timedelta(seconds=seconds)
    return moved.strftime("%Y-%m-%dT%H:%M:%SZ")


def _codex_session_rows(
    *,
    session_id: str,
    label: str,
    call_id: str,
    turn_id: str,
    timestamp: str,
    cwd: str = "/tmp/project",
) -> list[dict]:
    return [
        {
            "timestamp": timestamp,
            "type": "session_meta",
            "payload": {
                "id": session_id,
                "timestamp": timestamp,
                "cwd": cwd,
                "originator": "codex_vscode",
            },
        },
        {
            "timestamp": timestamp,
            "type": "turn_context",
            "payload": {
                "turn_id": turn_id,
                "cwd": cwd,
                "model": "gpt-5.4",
            },
        },
        {
            "timestamp": timestamp,
            "type": "event_msg",
            "payload": {"type": "task_started", "turn_id": turn_id},
        },
        {
            "timestamp": _shift(timestamp, 1),
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "graph_store_node",
                "namespace": "mcp__openphysics__",
                "arguments": json.dumps({"label": label, "content": "x"}),
                "call_id": call_id,
            },
        },
        {
            "timestamp": _shift(timestamp, 2),
            "type": "response_item",
            "payload": {
                "type": "function_call_output",
                "call_id": call_id,
                "output": "ok",
            },
        },
        {
            "timestamp": _shift(timestamp, 3),
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "phase": "commentary",
                "content": [{"type": "output_text", "text": f"Created {label}"}],
            },
        },
        {
            "timestamp": _shift(timestamp, 4),
            "type": "event_msg",
            "payload": {"type": "task_complete", "turn_id": turn_id},
        },
    ]


def _admit_for_attribution(session, project_root: Path):
    session.membership_status = "member"
    session.project_root = project_root.resolve()
    return session


def test_codex_parse_transcript_reconstructs_turns_and_tool_calls(tmp_path: Path) -> None:
    codex_home = tmp_path / ".codex"
    transcript_path = codex_home / "sessions" / "2026" / "04" / "23" / "rollout-session-a.jsonl"
    _write_jsonl(
        transcript_path,
        _codex_session_rows(
            session_id="session-a",
            label="NODE_A",
            call_id="call-a",
            turn_id="turn-a",
            timestamp="2026-04-23T18:00:00Z",
        )
        + [
            {
                "timestamp": "2026-04-23T18:01:00Z",
                "type": "event_msg",
                "payload": {"type": "task_started", "turn_id": "turn-b"},
            },
            {
                "timestamp": "2026-04-23T18:01:01Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "exec_command",
                    "arguments": json.dumps({"cmd": "pwd"}),
                    "call_id": "call-b",
                },
            },
            {
                "timestamp": "2026-04-23T18:01:02Z",
                "type": "event_msg",
                "payload": {"type": "turn_aborted", "turn_id": "turn-b"},
            },
        ],
    )

    adapter = CodexAdapter(codex_home=codex_home)
    session = adapter.parse_transcript(transcript_path)

    assert session.session_id == "session-a"
    assert session.session_kind == "main"
    assert session.model == "gpt-5.4"
    assert len(session.turns) == 2
    assert session.turns[0].turn_id == "turn-a"
    assert session.turns[0].status == "completed"
    assert session.turns[0].tool_calls[0].name == "mcp__openphysics__graph_store_node"
    assert session.turns[0].tool_calls[0].parsed_arguments["label"] == "NODE_A"
    assert session.turns[0].messages[0].text == "Created NODE_A"
    assert session.turns[1].status == "aborted"


def test_codex_readiness_and_fix_mcp_routing(tmp_path: Path) -> None:
    codex_home = tmp_path / ".codex"
    config_path = codex_home / "config.toml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        'model = "gpt-5.4"\n\n'
        '[mcp_servers.openphysics]\n'
        'command = "uv"\n'
        'args = ["run", "--frozen", "python", "-m", "openphysics.mcp.server", "--project-root", "/tmp/elsewhere"]\n',
        encoding="utf-8",
    )
    project_root = tmp_path / "workspace"
    project_root.mkdir()

    adapter = CodexAdapter(codex_home=codex_home)
    initial = adapter.readiness_checks(project_root)
    assert initial[0].status == "blocking"
    assert initial[0].setup_action_id == "codex.fix_mcp_routing"

    result = adapter.run_setup_action("fix_mcp_routing", project_root)
    # Migration writes the per-project entry and rewrites the global config
    # (stale MCP entry removed, attribution hooks (re)registered).
    project_config = project_codex_config_path(project_root)
    assert project_config in result.changed_files
    assert config_path in result.changed_files
    # The stale global MCP entry pointing at /tmp/elsewhere is retired.
    assert "mcp_servers" not in tomllib.loads(config_path.read_text(encoding="utf-8"))

    updated = adapter.readiness_checks(project_root)
    assert updated[0].status == "ready"
    openphysics_config = tomllib.loads(project_config.read_text(encoding="utf-8"))[
        "mcp_servers"
    ]["openphysics"]
    # The MCP spawn command is the daemon's own interpreter (the daemon
    # is by construction running under the interpreter that has
    # openphysics importable). Pin the structural shape, not the literal
    # path which depends on the dev environment.
    assert openphysics_config["command"] == sys.executable
    assert "--project-root" in openphysics_config["args"]
    assert str(project_root.resolve()) in openphysics_config["args"]


def test_codex_setup_action_writes_complete_mcp_server_for_empty_config(tmp_path: Path) -> None:
    codex_home = tmp_path / ".codex"
    project_root = tmp_path / "workspace"
    project_root.mkdir()

    adapter = CodexAdapter(codex_home=codex_home)
    adapter.run_setup_action("fix_mcp_routing", project_root)

    # Per-project routing: the complete MCP server entry is written into
    # <project>/.codex/config.toml, not the user-global home config.
    config = tomllib.loads(
        project_codex_config_path(project_root).read_text(encoding="utf-8")
    )
    openphysics_config = config["mcp_servers"]["openphysics"]
    assert openphysics_config["command"] == sys.executable
    assert "--project-root" in openphysics_config["args"]
    assert str(project_root.resolve()) in openphysics_config["args"]
    assert "env" not in openphysics_config


def test_codex_readiness_accepts_complete_legacy_env_routing(tmp_path: Path) -> None:
    """A complete env-based routing in the user-global config still resolves the
    project root, but it is the legacy single-entry form per-project routing
    retires. Readiness reports it as a non-blocking ``warning`` (global fallback)
    that nudges migration to ``<project>/.codex/config.toml`` — not a hard block.
    """
    codex_home = tmp_path / ".codex"
    config_path = codex_home / "config.toml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    project_root = tmp_path / "workspace"
    project_root.mkdir()
    config_path.write_text(
        'model = "gpt-5.4"\n\n'
        '[mcp_servers.openphysics]\n'
        'command = "uv"\n'
        'args = ["run", "--frozen", "python", "-m", "openphysics.mcp.server"]\n\n'
        '[mcp_servers.openphysics.env]\n'
        f'OPENPHYSICS_PROJECT_ROOT = "{project_root.resolve()}"\n',
        encoding="utf-8",
    )

    adapter = CodexAdapter(codex_home=codex_home)
    checks = adapter.readiness_checks(project_root)

    routing = next(c for c in checks if c.id == "mcp_routing")
    assert routing.status == "warning"
    assert routing.setup_action_id == "codex.fix_mcp_routing"


def test_codex_readiness_rejects_incomplete_env_only_routing(tmp_path: Path) -> None:
    codex_home = tmp_path / ".codex"
    config_path = codex_home / "config.toml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    project_root = tmp_path / "workspace"
    project_root.mkdir()
    config_path.write_text(
        '[mcp_servers.openphysics.env]\n'
        f'OPENPHYSICS_PROJECT_ROOT = "{project_root.resolve()}"\n',
        encoding="utf-8",
    )

    adapter = CodexAdapter(codex_home=codex_home)
    checks = adapter.readiness_checks(project_root)

    assert checks[0].status == "blocking"
    assert "no complete project-root target" in checks[0].message


def test_codex_readiness_degrades_on_malformed_config(tmp_path: Path) -> None:
    codex_home = tmp_path / ".codex"
    config_path = codex_home / "config.toml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text("[mcp_servers.openphysics.env\n", encoding="utf-8")
    project_root = tmp_path / "workspace"
    project_root.mkdir()

    adapter = CodexAdapter(codex_home=codex_home)
    checks = adapter.readiness_checks(project_root)

    assert checks[0].id == "mcp_routing"
    assert checks[0].status == "blocking"
    assert checks[0].severity == "error"
    assert "could not be read" in checks[0].message


def test_codex_change_attribution_prefers_matching_tool_and_label(tmp_path: Path) -> None:
    codex_home = tmp_path / ".codex"
    adapter = CodexAdapter(codex_home=codex_home)

    first_path = codex_home / "archived_sessions" / "rollout-session-a.jsonl"
    second_path = codex_home / "archived_sessions" / "rollout-session-b.jsonl"
    _write_jsonl(
        first_path,
        _codex_session_rows(
            session_id="session-a",
            label="NODE_A",
            call_id="call-a",
            turn_id="turn-a",
            timestamp="2026-04-23T18:00:00Z",
            cwd=str(tmp_path),
        ),
    )
    _write_jsonl(
        second_path,
        _codex_session_rows(
            session_id="session-b",
            label="NODE_B",
            call_id="call-b",
            turn_id="turn-b",
            timestamp="2026-04-23T18:05:00Z",
        ),
    )

    observed = [
        _admit_for_attribution(adapter.parse_transcript(first_path), tmp_path),
        _admit_for_attribution(adapter.parse_transcript(second_path), tmp_path),
    ]
    matches = adapter.match_change_attribution(
        [
            {
                "change_id": "change-1",
                "tool_name": "create_node",
                "label": "NODE_A",
                "changed_at": "2026-04-23T18:00:01Z",
            },
            {
                "change_id": "change-2",
                "tool_name": "delete_node",
                "label": "NODE_Z",
                "changed_at": "2026-04-23T19:00:01Z",
            },
        ],
        observed,
    )

    assert matches[0].status == "certain"
    assert matches[0].session_id == "session-a"
    assert matches[0].turn_id == "turn-a"
    assert matches[1].status == "unattributed"


def _codex_read_call_rows(
    *, session_id: str, label: str, turn_id: str, timestamp: str, cwd: str
) -> list[dict]:
    """A session whose only OpenPhysics call is a `graph.get_prenode` read of
    ``label`` — the shape that scored the full label bonus against a write row
    before the candidate set was restricted to write tools."""

    return [
        {
            "timestamp": timestamp,
            "type": "session_meta",
            "payload": {"id": session_id, "timestamp": timestamp, "cwd": cwd},
        },
        {
            "timestamp": timestamp,
            "type": "event_msg",
            "payload": {"type": "task_started", "turn_id": turn_id},
        },
        {
            "timestamp": _shift(timestamp, 1),
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "graph_get_prenode",
                "namespace": "mcp__openphysics__",
                "arguments": json.dumps({"label": label}),
                "call_id": "call-read",
            },
        },
        {
            "timestamp": _shift(timestamp, 2),
            "type": "response_item",
            "payload": {
                "type": "function_call_output",
                "call_id": "call-read",
                "output": "ok",
            },
        },
        {
            "timestamp": _shift(timestamp, 3),
            "type": "event_msg",
            "payload": {"type": "task_complete", "turn_id": turn_id},
        },
    ]


def test_codex_a_read_naming_the_label_is_not_a_candidate(tmp_path: Path) -> None:
    """A read cannot have produced a `change_log` row, so it must not be scored
    against one. With the read as the only call naming the row, the answer is
    `unattributed`."""
    codex_home = tmp_path / ".codex"
    adapter = CodexAdapter(codex_home=codex_home)
    path = codex_home / "archived_sessions" / "rollout-session-r.jsonl"
    _write_jsonl(
        path,
        _codex_read_call_rows(
            session_id="session-r",
            label="NODE_A",
            turn_id="turn-r",
            timestamp="2026-04-23T18:00:00Z",
            cwd=str(tmp_path),
        ),
    )
    observed = [_admit_for_attribution(adapter.parse_transcript(path), tmp_path)]

    [match] = adapter.match_change_attribution(
        [{"change_id": "c1", "label": "NODE_A", "changed_at": "2026-04-23T18:00:02Z"}],
        observed,
    )

    assert match.status == "unattributed"
    assert match.session_id is None


@pytest.mark.parametrize(
    ("changed_at", "expected"),
    [
        # Fifty minutes out: still this write's row, and it attributes as before.
        ("2026-04-23T18:50:01Z", {"certain", "probable"}),
        # Two hours out: no write within a call's duration of the row, so the
        # field is empty and the row stays unattributed.
        ("2026-04-23T20:00:01Z", {"unattributed"}),
    ],
)
def test_codex_change_attribution_bounds_a_candidate_in_time(
    tmp_path: Path, changed_at: str, expected: set[str]
) -> None:
    codex_home = tmp_path / ".codex"
    adapter = CodexAdapter(codex_home=codex_home)
    path = codex_home / "archived_sessions" / "rollout-session-a.jsonl"
    _write_jsonl(
        path,
        _codex_session_rows(
            session_id="session-a",
            label="NODE_A",
            call_id="call-a",
            turn_id="turn-a",
            timestamp="2026-04-23T18:00:00Z",
            cwd=str(tmp_path),
        ),
    )
    observed = [_admit_for_attribution(adapter.parse_transcript(path), tmp_path)]

    [match] = adapter.match_change_attribution(
        [{"change_id": "c1", "label": "NODE_A", "changed_at": changed_at}], observed
    )

    assert match.status in expected


def test_transcript_watcher_polls_changed_sources_and_persists_cursor_state(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    codex_home = tmp_path / ".codex"
    transcript_path = codex_home / "sessions" / "2026" / "04" / "23" / "rollout-session-a.jsonl"
    _write_jsonl(
        transcript_path,
        _codex_session_rows(
            session_id="session-a",
            label="NODE_A",
            call_id="call-a",
            turn_id="turn-a",
            timestamp="2026-04-23T18:00:00Z",
            cwd=str(tmp_path),
        ),
    )

    adapter = CodexAdapter(codex_home=codex_home)
    watcher = TranscriptWatcher(adapter, tmp_path)

    first = watcher.poll()
    assert first.changed_sources == [transcript_path]
    assert [session.session_id for session in first.sessions] == ["session-a"]

    second = watcher.poll()
    assert second.changed_sources == []
    assert second.sessions == []

    with transcript_path.open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "timestamp": "2026-04-23T18:02:00Z",
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "phase": "final_answer",
                        "content": [{"type": "output_text", "text": "Done"}],
                    },
                }
            )
            + "\n"
        )

    third = watcher.poll()
    assert third.changed_sources == [transcript_path]
    assert third.sessions[0].session_id == "session-a"
    exported = watcher.export_state()
    assert str(transcript_path) in exported["sources"]


def test_transcript_watcher_uses_incremental_offsets_for_appended_updates(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / ".git").mkdir()
    codex_home = tmp_path / ".codex"
    transcript_path = codex_home / "sessions" / "2026" / "04" / "23" / "rollout-session-b.jsonl"
    _write_jsonl(
        transcript_path,
        _codex_session_rows(
            session_id="session-b",
            label="NODE_B",
            call_id="call-b",
            turn_id="turn-a",
            timestamp="2026-04-23T18:00:00Z",
            cwd=str(tmp_path),
        ),
    )

    adapter = CodexAdapter(codex_home=codex_home)
    offsets: list[int] = []
    original = adapter.parse_transcript_incrementally

    def recording_parse(path_or_source_id, *, previous_session=None, offset=0, pending_text=""):
        offsets.append(offset)
        return original(
            path_or_source_id,
            previous_session=previous_session,
            offset=offset,
            pending_text=pending_text,
        )

    monkeypatch.setattr(adapter, "parse_transcript_incrementally", recording_parse)
    watcher = TranscriptWatcher(adapter, tmp_path)

    first = watcher.poll()
    first_size = transcript_path.stat().st_size
    assert first.sessions[0].turns[0].turn_id == "turn-a"

    with transcript_path.open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "timestamp": "2026-04-23T18:02:00Z",
                    "type": "event_msg",
                    "payload": {"type": "task_started", "turn_id": "turn-b"},
                }
            )
            + "\n"
        )
        handle.write(
            json.dumps(
                {
                    "timestamp": "2026-04-23T18:02:01Z",
                    "type": "event_msg",
                    "payload": {"type": "task_complete", "turn_id": "turn-b"},
                }
            )
            + "\n"
        )

    second = watcher.poll()

    assert offsets == [0, first_size]
    assert len(second.sessions[0].turns) == 2
    assert second.sessions[0].turns[1].turn_id == "turn-b"


def _second_turn_rows(turn_id: str, call_id: str, label: str, timestamp: str) -> list[dict]:
    """A later turn of an existing Codex session: the session rows minus the
    ``session_meta`` the first turn carried."""
    return _codex_session_rows(
        session_id="unused", label=label, call_id=call_id, turn_id=turn_id, timestamp=timestamp
    )[1:]


def _append_jsonl(path: Path, rows: list[dict]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


def _recording_offsets(adapter, monkeypatch) -> list[int]:
    """The ``offset`` of every parse the adapter is asked for."""
    offsets: list[int] = []
    original = adapter.parse_transcript_incrementally

    def recording_parse(path_or_source_id, *, previous_session=None, offset=0, pending_text=""):
        offsets.append(offset)
        return original(
            path_or_source_id,
            previous_session=previous_session,
            offset=offset,
            pending_text=pending_text,
        )

    monkeypatch.setattr(adapter, "parse_transcript_incrementally", recording_parse)
    return offsets


def test_observe_sessions_extends_the_cached_session_rather_than_reparsing(
    tmp_path: Path, monkeypatch
) -> None:
    """The snapshot brings a grown source up to date by the same step the poll
    uses: a parse of the appended tail onto the cached session, never a parse
    of the whole file."""
    adapter, watcher, _, transcript_path, _ = _watched_transcript(tmp_path, "session-c")
    offsets = _recording_offsets(adapter, monkeypatch)

    watcher.poll()
    first_size = transcript_path.stat().st_size
    _append_jsonl(transcript_path, _turn_b_rows())

    [session] = watcher.observe_sessions()

    assert offsets == [0, first_size]
    assert [turn.turn_id for turn in session.turns] == ["turn-a", "turn-b"]
    assert watcher.observe_sessions() == [session]
    assert offsets == [0, first_size]


def test_a_tail_the_snapshot_parsed_still_reaches_the_next_poll(tmp_path: Path) -> None:
    """A poll's delta is relative to the last poll, not to the last update:
    a tool call the snapshot parsed first is still new evidence to the sync
    cycle, with its span, and the poll after that one rests."""
    _, watcher, _, transcript_path, _ = _watched_transcript(tmp_path, "session-d")
    watcher.poll()
    _append_jsonl(
        transcript_path,
        _second_turn_rows("turn-b", "call-b", "NODE_B", "2026-04-23T18:05:00Z"),
    )

    watcher.observe_sessions()
    delta = watcher.poll()

    assert delta.changed_sources == [transcript_path]
    assert [turn.turn_id for turn in delta.sessions[0].turns] == ["turn-a", "turn-b"]
    assert len(delta.new_call_spans) == 1
    assert delta.new_call_spans[0][0].isoformat().startswith("2026-04-23T18:05:01")
    rested = watcher.poll()
    assert rested.changed_sources == [] and rested.new_call_spans == []
    assert rested.fingerprint == delta.fingerprint


def test_a_session_extended_tail_by_tail_equals_the_session_parsed_whole(
    tmp_path: Path,
) -> None:
    """Growing a cached session through three appends reconstructs exactly what
    one parse of the finished file does — the equivalence the shared update
    step rests on. Codex rows here; the Claude Code shape is checked below."""
    _, grown, _, transcript_path, _ = _watched_transcript(tmp_path, "session-e")
    grown.poll()
    for turn_id, call_id, label, at in (
        ("turn-b", "call-b", "NODE_B", "2026-04-23T18:05:00Z"),
        ("turn-c", "call-c", "NODE_C", "2026-04-23T18:10:00Z"),
    ):
        _append_jsonl(transcript_path, _second_turn_rows(turn_id, call_id, label, at))
        grown.poll()
    _append_jsonl(transcript_path, _turn_b_rows()[:1])  # an open turn at the end
    grown.poll()

    [extended] = grown.observe_sessions()
    [whole] = TranscriptWatcher(CodexAdapter(codex_home=tmp_path / ".codex"), tmp_path).observe_sessions()

    assert [turn.turn_id for turn in extended.turns] == ["turn-a", "turn-b", "turn-c"]
    assert extended == whole


def test_a_claude_session_extended_tail_by_tail_equals_the_session_parsed_whole(
    project_root: Path,
) -> None:
    adapter, main_path, _ = _claude_transcript_tree(project_root)
    grown = TranscriptWatcher(adapter, project_root)
    grown.poll()
    for prompt in ("prompt-2", "prompt-3"):
        _append_jsonl(
            main_path,
            _claude_rows(session_id=_SIDECHAIN_PARENT, agent_id=None, prompt_id=prompt, text=prompt)[1:],
        )
        grown.poll()

    extended = {s.session_id: s for s in grown.observe_sessions()}
    whole = {s.session_id: s for s in TranscriptWatcher(adapter, project_root).observe_sessions()}

    assert [t.turn_id for t in extended[_SIDECHAIN_PARENT].turns] == [
        "prompt-main",
        "prompt-2",
        "prompt-3",
    ]
    assert extended == whole


def test_a_claude_turn_cut_by_a_poll_boundary_stays_one_turn(project_root: Path) -> None:
    """A poll lands between a prompt and the assistant rows that answer it.
    The turn must remain open until the assistant finishes; the next tail
    attaches to it rather than opening a synthetic turn beside it."""
    adapter, main_path, _ = _claude_transcript_tree(project_root)
    rows = _claude_rows(session_id=_SIDECHAIN_PARENT, agent_id=None, prompt_id="prompt-2", text="two")[1:]
    grown = TranscriptWatcher(adapter, project_root)
    grown.poll()
    _append_jsonl(main_path, rows[:1])  # the user prompt alone
    grown.poll()
    pending = {s.session_id: s for s in grown.observe_sessions()}
    assert pending[_SIDECHAIN_PARENT].turns[-1].status == "in_progress"
    _append_jsonl(main_path, rows[1:])  # its assistant answer
    grown.poll()

    extended = {s.session_id: s for s in grown.observe_sessions()}
    whole = {s.session_id: s for s in TranscriptWatcher(adapter, project_root).observe_sessions()}

    turn = extended[_SIDECHAIN_PARENT].turns[-1]
    assert turn.turn_id == "prompt-2" and turn.status == "completed"
    # The answer's one message, which the watcher holds without its text.
    assert [(m.role, m.timestamp.isoformat()) for m in turn.messages] == [
        ("assistant", "2026-04-23T18:00:03+00:00")
    ]
    assert extended == whole


def test_a_partial_last_line_is_parsed_once_its_newline_arrives(tmp_path: Path) -> None:
    """A poll that catches a record half-written leaves it unread; the poll
    that finds its newline parses it whole, exactly once."""
    _, watcher, _, transcript_path, _ = _watched_transcript(tmp_path, "session-f")
    watcher.poll()
    [row] = _turn_b_rows()[:1]
    line = json.dumps(row) + "\n"
    with transcript_path.open("a", encoding="utf-8") as handle:
        handle.write(line[: len(line) // 2])
    cut = watcher.poll()
    with transcript_path.open("a", encoding="utf-8") as handle:
        handle.write(line[len(line) // 2 :])
    whole = watcher.poll()

    assert cut.changed_sources == [] and whole.changed_sources == [transcript_path]
    [session] = whole.sessions
    assert [turn.turn_id for turn in session.turns] == ["turn-a", "turn-b"]
    assert watcher.observe_sessions() == TranscriptWatcher(
        CodexAdapter(codex_home=tmp_path / ".codex"), tmp_path
    ).observe_sessions()


class _RecordingLogger:
    """Records the events a watcher emits, without touching the filesystem."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def degraded(self, level, component, event, message, *, context=None, dedupe_key=None, profile="diagnostic"):
        self.events.append((event, dict(context or {})))
        return True

    def recovered(self, component, event, message, *, context=None, dedupe_key=None, profile="diagnostic"):
        self.events.append((event, dict(context or {})))
        return True

    def error(self, component, event, message, *, context=None, profile="diagnostic"):
        self.events.append((event, dict(context or {})))
        return True


def _turn_b_rows() -> list[dict]:
    return [
        {
            "timestamp": "2026-04-23T18:02:00Z",
            "type": "event_msg",
            "payload": {"type": "task_started", "turn_id": "turn-b"},
        },
        {
            "timestamp": "2026-04-23T18:02:01Z",
            "type": "event_msg",
            "payload": {"type": "task_complete", "turn_id": "turn-b"},
        },
    ]


def _watched_transcript(tmp_path: Path, session_id: str) -> tuple:
    """A watcher over one codex transcript, plus its adapter/logger/path/rows."""
    (tmp_path / ".git").mkdir(exist_ok=True)
    codex_home = tmp_path / ".codex"
    transcript_path = codex_home / "sessions" / "2026" / "04" / "23" / f"rollout-{session_id}.jsonl"
    rows = _codex_session_rows(
        session_id=session_id,
        label="NODE_A",
        call_id="call-a",
        turn_id="turn-a",
        timestamp="2026-04-23T18:00:00Z",
        cwd=str(tmp_path),
    )
    _write_jsonl(transcript_path, rows)
    adapter = CodexAdapter(codex_home=codex_home)
    logger = _RecordingLogger()
    return adapter, TranscriptWatcher(adapter, tmp_path, logger=logger), logger, transcript_path, rows


def test_transcript_appended_to_during_parse_is_accepted(tmp_path: Path, monkeypatch) -> None:
    """A live transcript gains bytes while it is being parsed. Device and inode
    hold, so the parse stands as far as it read and the appended tail arrives on
    the next poll from the stored offset."""
    adapter, watcher, logger, transcript_path, _ = _watched_transcript(tmp_path, "session-append")
    original = adapter.parse_transcript_incrementally
    appended: list[bool] = []

    def parse_then_append(path_or_source_id, *, previous_session=None, offset=0, pending_text=""):
        parsed = original(
            path_or_source_id,
            previous_session=previous_session,
            offset=offset,
            pending_text=pending_text,
        )
        if not appended:
            appended.append(True)
            with transcript_path.open("a", encoding="utf-8") as handle:
                for row in _turn_b_rows():
                    handle.write(json.dumps(row) + "\n")
        return parsed

    monkeypatch.setattr(adapter, "parse_transcript_incrementally", parse_then_append)

    first = watcher.poll()
    assert first.changed_sources == [transcript_path]
    assert [session.session_id for session in first.sessions] == ["session-append"]
    assert [event for event, _ in logger.events if event == "transcript_parse_failed"] == []

    second = watcher.poll()
    assert [turn.turn_id for turn in second.sessions[0].turns] == ["turn-a", "turn-b"]


def test_transcript_truncated_during_parse_is_reparsed_from_zero(tmp_path: Path, monkeypatch) -> None:
    """Truncation in place drops the bytes the parse just consumed, so that
    parse is void — but the file is still the same file, and re-reading it from
    the start is what the truncation case asks for."""
    adapter, watcher, logger, transcript_path, rows = _watched_transcript(tmp_path, "session-truncate")
    prefix = "".join(json.dumps(row) + "\n" for row in rows[:3])
    original = adapter.parse_transcript_incrementally
    offsets: list[int] = []

    def parse_then_truncate(path_or_source_id, *, previous_session=None, offset=0, pending_text=""):
        parsed = original(
            path_or_source_id,
            previous_session=previous_session,
            offset=offset,
            pending_text=pending_text,
        )
        offsets.append(offset)
        if len(offsets) == 1:
            transcript_path.write_text(prefix, encoding="utf-8")
        return parsed

    monkeypatch.setattr(adapter, "parse_transcript_incrementally", parse_then_truncate)

    result = watcher.poll()

    assert offsets == [0, 0]
    assert [session.session_id for session in result.sessions] == ["session-truncate"]
    assert [event for event, _ in logger.events if event == "transcript_parse_failed"] == []
    exported = watcher.export_state()
    assert exported["sources"][str(transcript_path)]["offset"] == len(prefix.encode("utf-8"))


def test_transcript_replaced_during_parse_is_rejected(tmp_path: Path, monkeypatch) -> None:
    """A path that names a different file after the parse is the condition the
    guard exists for: the parse describes bytes that are no longer there."""
    adapter, watcher, logger, transcript_path, _ = _watched_transcript(tmp_path, "session-replace")
    original = adapter.parse_transcript_incrementally
    replaced: list[bool] = []

    def parse_then_replace(path_or_source_id, *, previous_session=None, offset=0, pending_text=""):
        parsed = original(
            path_or_source_id,
            previous_session=previous_session,
            offset=offset,
            pending_text=pending_text,
        )
        if not replaced:
            replaced.append(True)
            stand_in = tmp_path / "stand-in.jsonl"
            _write_jsonl(
                stand_in,
                _codex_session_rows(
                    session_id="session-replace",
                    label="NODE_Z",
                    call_id="call-z",
                    turn_id="turn-z",
                    timestamp="2026-04-23T19:00:00Z",
                    cwd=str(tmp_path),
                ),
            )
            stand_in.replace(transcript_path)
        return parsed

    monkeypatch.setattr(adapter, "parse_transcript_incrementally", parse_then_replace)

    result = watcher.poll()

    assert result.changed_sources == []
    assert result.sessions == []
    failures = [context for event, context in logger.events if event == "transcript_parse_failed"]
    assert len(failures) == 1
    assert failures[0]["exception"] == "transcript source identity changed during parse"


def test_sync_transcripts_persists_sessions_turns_delegations_and_provenance(
    project_root: Path,
    monkeypatch,
) -> None:
    codex_home = project_root.parent / ".codex"
    transcript_path = codex_home / "sessions" / "2026" / "04" / "23" / "rollout-session-a.jsonl"
    _write_jsonl(
        transcript_path,
        [
            {
                "timestamp": _recent(0),
                "type": "session_meta",
                "payload": {
                    "id": "session-a",
                    "timestamp": _recent(0),
                    "cwd": str(project_root),
                    "model": "gpt-5.4",
                },
            },
            {
                "timestamp": _recent(0),
                "type": "event_msg",
                "payload": {"type": "task_started", "turn_id": "turn-a"},
            },
            {
                "timestamp": _recent(1),
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "evaluate_wolfram",
                    "namespace": "mcp__openphysics__",
                    "arguments": json.dumps(
                        {
                            "expression": "Integrate[x^2, x]",
                            "libraries": ["ScalarPkg`"],
                        }
                    ),
                    "call_id": "compute-a",
                },
            },
            {
                "timestamp": _recent(2),
                "type": "response_item",
                "payload": {
                    "type": "function_call_output",
                    "call_id": "compute-a",
                    "output": json.dumps({"output": "x^3/3", "backend": "mathematica"}),
                },
            },
            {
                "timestamp": _recent(3),
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "graph_store_node",
                    "namespace": "mcp__openphysics__",
                    "arguments": json.dumps({"label": "NODE_A", "description": "Node A"}),
                    "call_id": "store-a",
                },
            },
            {
                "timestamp": _recent(4),
                "type": "response_item",
                "payload": {
                    "type": "function_call_output",
                    "call_id": "store-a",
                    "output": "ok",
                },
            },
            {
                "timestamp": _recent(5),
                "type": "event_msg",
                "payload": {"type": "task_complete", "turn_id": "turn-a"},
            },
        ],
    )
    # The spawn is recorded in the child rollout's own header, so the parent →
    # child link reaches the store from the child's observation.
    _write_jsonl(
        codex_home / "sessions" / "2026" / "04" / "23" / "rollout-session-child.jsonl",
        [
            {
                "timestamp": _recent(6),
                "type": "session_meta",
                "payload": {
                    "session_id": "session-a",
                    "id": "child-1",
                    "parent_thread_id": "session-a",
                    "timestamp": _recent(6),
                    "cwd": str(project_root),
                    "originator": "codex_vscode",
                    "model": "gpt-5.4",
                    "source": {
                        "subagent": {
                            "thread_spawn": {
                                "parent_thread_id": "session-a",
                                "depth": 1,
                                "agent_path": "/root/curator_r0",
                                "agent_nickname": "Zeno",
                                "agent_role": "openphysics-curator",
                            }
                        }
                    },
                    "thread_source": "subagent",
                    "agent_nickname": "Zeno",
                    "agent_role": "openphysics-curator",
                },
            },
        ],
    )

    monkeypatch.setattr("openphysics.store.utc_now", lambda: _recent(3))

    service = BackendService(project_root)
    service.initialize_project()
    service.store.store_node(
        label="NODE_A",
        description="Node A",
        content=r"\frac{x^3}{3}",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="agent",
    )
    adapter = CodexAdapter(codex_home=codex_home)
    service._provider = adapter
    service._transcripts = TranscriptWatcher(adapter, project_root)

    first = service.sync_transcripts()
    second = service.sync_transcripts()
    sessions = {row["session_id"]: row for row in service.store.list_sessions()}
    turns = service.store.list_session_turns("session-a")
    delegations = service.store.list_session_delegations("session-a")
    change = service.store.get_change_log(limit=1)[0]
    detail = service.store.get_node_full("NODE_A")

    assert first["changed_sources"] == 2
    assert second["provenance_inserted"] == 0
    assert sessions["session-a"]["created_count"] == 1
    assert sessions["child-1"]["session_kind"] == "subagent"
    assert sessions["child-1"]["role_attribution"] == "curator"
    assert sessions["child-1"]["role_attribution_confidence"] == "certain"
    assert sessions["child-1"]["display_name"] == "Zeno"
    assert turns[0]["tool_calls"] == 2
    assert delegations[0]["child_session_id"] == "child-1"
    assert delegations[0]["provider_action"] == "thread_spawn"
    assert delegations[0]["inferred_roles"] == ["curator"]
    assert change.session_id == "session-a"
    assert change.turn_id == "turn-a"
    assert change.attribution_status in {"certain", "probable"}
    assert len(detail.provenance) == 1
    assert detail.provenance[0].backend == "mathematica"
    assert detail.provenance[0].input == "Integrate[x^2, x]"
    assert detail.provenance[0].output == "x^3/3"
    assert detail.provenance[0].libraries == ["ScalarPkg`"]
    offsets = service.paths.load_transcript_cursors()
    assert str(transcript_path) in offsets["sources"]


def test_sync_transcripts_skips_matching_without_fresh_evidence(
    project_root: Path,
    monkeypatch,
) -> None:
    """The 2s sync loop must idle cheap on a static attribution queue.

    A project whose remaining rows are permanently ambiguous (an archived
    history the transcripts can never disambiguate) previously re-parsed
    every transcript and re-matched the whole queue on every tick. The pass
    now runs only when an input moved — queue movement or transcript changes —
    and converges: a verdict equal to the one already persisted is not written,
    so it does not bump the revision the quiet gate reads.
    """
    codex_home = project_root.parent / ".codex"
    (codex_home / "sessions").mkdir(parents=True)
    service = BackendService(project_root)
    service.initialize_project()
    service.store.store_node(
        label="NODE_A",
        description="Node A",
        content=r"\alpha",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="agent",
    )
    adapter = CodexAdapter(codex_home=codex_home)
    calls: list[int] = []
    real_match = adapter.match_change_attribution

    def spy(change_rows, sessions, *, should_stop=None):
        calls.append(len(change_rows))
        return real_match(change_rows, sessions, should_stop=should_stop)

    monkeypatch.setattr(adapter, "match_change_attribution", spy)
    service._provider = adapter
    service._transcripts = TranscriptWatcher(adapter, project_root)

    service.sync_transcripts()
    assert len(calls) == 1, "first pass always matches"
    service.sync_transcripts()
    service.sync_transcripts()
    assert len(calls) == 1, "a static queue with no transcript changes must not re-match"

    # queue movement re-arms the pass
    service.store.store_node(
        label="NODE_B",
        description="Node B",
        content=r"\beta",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="agent",
    )
    service.sync_transcripts()
    assert len(calls) == 2
    service.sync_transcripts()
    assert len(calls) == 2

    # new transcript evidence re-arms the pass even with an unchanged queue
    _write_jsonl(
        codex_home / "sessions" / "2026" / "04" / "23" / "rollout-session-fresh.jsonl",
        [
            {
                "timestamp": "2026-04-23T18:00:00Z",
                "type": "session_meta",
                "payload": {
                    "id": "session-fresh",
                    "timestamp": "2026-04-23T18:00:00Z",
                    "cwd": str(project_root),
                    "model": "gpt-5.4",
                },
            },
        ],
    )
    service.sync_transcripts()
    assert len(calls) == 3
    # That pass recorded the session, which moves a store revision the quiet
    # gate reads, so one convergence tick follows and then the loop rests.
    service.sync_transcripts()
    service.sync_transcripts()
    assert len(calls) == 4, "the pass converges rather than re-matching forever"


def _settle_sync(service) -> None:
    """Sync until the pass rests.

    A pass that applies attributions bumps the ``changes`` revision, so the
    tick after it runs one convergence pass before everything is quiet.
    """
    for _ in range(5):
        if service.sync_transcripts().get("skipped"):
            return
    raise AssertionError("transcript sync never settled")


def _queue_read_spy(service, monkeypatch) -> list[int]:
    """Count materializations of the attribution queue (the sweep's cost)."""
    reads: list[int] = []
    real_read = service.store.list_change_rows_for_attribution

    def spy(*, windows):
        rows = real_read(windows=windows)
        reads.append(len(rows))
        return rows

    monkeypatch.setattr(service.store, "list_change_rows_for_attribution", spy)
    return reads


def _all_open_attribution_rows(service) -> list[dict]:
    """Every row still open for attribution, whatever its age.

    The production read takes the windows this tick's evidence can reach; a
    test that wants the whole queue asks for the whole range.
    """
    return service.store.list_change_rows_for_attribution(
        windows=[("0000-01-01T00:00:00Z", "9999-12-31T23:59:59Z")]
    )


def _service_with_codex(project_root: Path, codex_home: Path):
    service = BackendService(project_root)
    service.initialize_project()
    service.store.store_node(
        label="NODE_A",
        description="Node A",
        content=r"\alpha",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="agent",
    )
    adapter = CodexAdapter(codex_home=codex_home)
    service._provider = adapter
    service._transcripts = TranscriptWatcher(adapter, project_root)
    return service


def test_sync_transcripts_skips_the_pipeline_when_no_input_moved(
    project_root: Path,
    monkeypatch,
) -> None:
    """Ten transcript-facing reads sync before they read; ``get_blame`` is one.

    On a project where neither the transcripts nor the store have moved since
    the last sync there is nothing to learn, and the pass must not open the
    attribution queue — whose cost tracks the whole change log — to find that
    out. The gate is the poll's own fingerprint plus the revision counters
    behind the sync's store-side inputs.
    """
    codex_home = project_root.parent / ".codex"
    (codex_home / "sessions").mkdir(parents=True)
    service = _service_with_codex(project_root, codex_home)
    queue_reads = _queue_read_spy(service, monkeypatch)

    _settle_sync(service)
    settled = len(queue_reads)
    assert settled >= 1, "the first pass always sweeps"

    quiet = service.sync_transcripts()
    assert quiet["skipped"] is True
    assert len(queue_reads) == settled

    service.get_blame("NODE_A")
    service.list_sessions()
    service.get_diff_since("2026-01-01T00:00:00Z")
    assert len(queue_reads) == settled, "read-path syncs inherit the skip"


def test_sync_transcripts_reopens_the_pipeline_on_fresh_evidence(
    project_root: Path,
    monkeypatch,
) -> None:
    """The gate rests on evidence, not on a clock: a transcript that changed —
    or a change row written since the last pass — puts the full pipeline back
    on the next sync."""
    codex_home = project_root.parent / ".codex"
    (codex_home / "sessions").mkdir(parents=True)
    service = _service_with_codex(project_root, codex_home)
    queue_reads = _queue_read_spy(service, monkeypatch)
    _settle_sync(service)
    settled = len(queue_reads)

    _write_jsonl(
        codex_home / "sessions" / "2026" / "04" / "23" / "rollout-session-a.jsonl",
        _codex_session_rows(
            session_id="session-a",
            label="NODE_A",
            call_id="call-a",
            turn_id="turn-a",
            timestamp=_recent(),
            cwd=str(project_root),
        ),
    )
    summary = service.sync_transcripts()
    assert "skipped" not in summary
    assert summary["changed_sources"] == 1
    assert len(queue_reads) == settled + 1
    change = service.store.get_change_log(limit=1)[0]
    assert change.session_id == "session-a"

    _settle_sync(service)
    settled = len(queue_reads)
    service.store.store_node(
        label="NODE_B",
        description="Node B",
        content=r"\beta",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="agent",
    )
    summary = service.sync_transcripts()
    assert "skipped" not in summary
    assert len(queue_reads) == settled + 1


def test_sync_transcripts_does_not_duplicate_existing_provenance(
    project_root: Path,
    monkeypatch,
) -> None:
    codex_home = project_root.parent / ".codex"
    transcript_path = codex_home / "sessions" / "2026" / "04" / "23" / "rollout-session-b.jsonl"
    _write_jsonl(
        transcript_path,
        [
            {
                "timestamp": "2026-04-23T18:00:00Z",
                "type": "session_meta",
                "payload": {
                    "id": "session-b",
                    "timestamp": "2026-04-23T18:00:00Z",
                    "cwd": str(project_root),
                    "model": "gpt-5.4",
                },
            },
            {
                "timestamp": "2026-04-23T18:00:00Z",
                "type": "event_msg",
                "payload": {"type": "task_started", "turn_id": "turn-b"},
            },
            {
                "timestamp": "2026-04-23T18:00:01Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "evaluate_wolfram",
                    "namespace": "mcp__openphysics__",
                    "arguments": json.dumps({"expression": "Factor[x^2 - 1]"}),
                    "call_id": "compute-b",
                },
            },
            {
                "timestamp": "2026-04-23T18:00:02Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call_output",
                    "call_id": "compute-b",
                    "output": json.dumps({"output": "(x - 1) (x + 1)", "backend": "mathematica"}),
                },
            },
            {
                "timestamp": "2026-04-23T18:00:03Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "graph_store_node",
                    "namespace": "mcp__openphysics__",
                    "arguments": json.dumps({"label": "NODE_B", "description": "Node B"}),
                    "call_id": "store-b",
                },
            },
            {
                "timestamp": "2026-04-23T18:00:04Z",
                "type": "event_msg",
                "payload": {"type": "task_complete", "turn_id": "turn-b"},
            },
        ],
    )

    monkeypatch.setattr("openphysics.store.utc_now", lambda: "2026-04-23T18:00:03Z")

    service = BackendService(project_root)
    service.initialize_project()
    service.store.store_node(
        label="NODE_B",
        description="Node B",
        content=r"x^2 - 1",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="agent",
    )
    service.store.record_provenance(
        label="NODE_B",
        backend="mathematica",
        input_text="Factor[x^2 - 1]",
        output_text="(x - 1) (x + 1)",
    )
    adapter = CodexAdapter(codex_home=codex_home)
    service._provider = adapter
    service._transcripts = TranscriptWatcher(adapter, project_root)

    service.sync_transcripts()
    detail = service.store.get_node_full("NODE_B")

    assert len(detail.provenance) == 1


def test_codex_parse_transcript_handles_namespace_field_and_turn_context_model(tmp_path: Path) -> None:
    """Parser combines namespace+name for MCP calls and reads model from turn_context."""
    codex_home = tmp_path / ".codex"
    transcript_path = codex_home / "sessions" / "2026" / "04" / "27" / "rollout-ns-test.jsonl"
    _write_jsonl(
        transcript_path,
        [
            {
                "timestamp": "2026-04-27T14:27:43Z",
                "type": "session_meta",
                "payload": {
                    "id": "session-ns",
                    "timestamp": "2026-04-27T14:27:40Z",
                    "cwd": "/tmp/project",
                },
            },
            {
                "timestamp": "2026-04-27T14:27:43Z",
                "type": "turn_context",
                "payload": {
                    "turn_id": "turn-ns",
                    "cwd": "/tmp/project",
                    "model": "gpt-5.5",
                },
            },
            {
                "timestamp": "2026-04-27T14:27:43Z",
                "type": "event_msg",
                "payload": {"type": "task_started", "turn_id": "turn-ns"},
            },
            {
                "timestamp": "2026-04-27T14:27:44Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "graph_store_nodes_batch",
                    "namespace": "mcp__openphysics__",
                    "arguments": json.dumps({"nodes": [{"label": "NS_NODE", "content": r"\alpha"}]}),
                    "call_id": "call-ns",
                },
            },
            {
                "timestamp": "2026-04-27T14:27:45Z",
                "type": "event_msg",
                "payload": {"type": "task_complete", "turn_id": "turn-ns"},
            },
        ],
    )

    adapter = CodexAdapter(codex_home=codex_home)
    session = adapter.parse_transcript(transcript_path)

    assert session.model == "gpt-5.5"
    assert len(session.turns) == 1
    call = session.turns[0].tool_calls[0]
    assert call.name == "mcp__openphysics__graph_store_nodes_batch"
    assert call.tool_id() == "graph_store_nodes_batch"

    _admit_for_attribution(session, tmp_path)
    matches = adapter.match_change_attribution(
        [{"change_id": "c1", "node_label_snapshot": "NS_NODE", "created_at": "2026-04-27T14:27:49Z"}],
        [session],
    )
    assert matches[0].status in {"certain", "probable"}
    assert matches[0].session_id == "session-ns"
    assert matches[0].turn_id == "turn-ns"


def test_codex_change_attribution_upgrades_ambiguous_when_retries_share_same_turn(tmp_path: Path) -> None:
    """Multiple retries of the same batch write should still attribute to probable, not ambiguous."""
    codex_home = tmp_path / ".codex"
    transcript_path = codex_home / "archived_sessions" / "rollout-retries.jsonl"
    _write_jsonl(
        transcript_path,
        [
            {
                "timestamp": "2026-04-27T14:27:43Z",
                "type": "session_meta",
                "payload": {"id": "session-retry", "timestamp": "2026-04-27T14:27:40Z", "cwd": "/tmp"},
            },
            {
                "timestamp": "2026-04-27T14:27:43Z",
                "type": "event_msg",
                "payload": {"type": "task_started", "turn_id": "turn-retry"},
            },
            {
                "timestamp": "2026-04-27T14:29:10Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "graph_store_nodes_batch",
                    "namespace": "mcp__openphysics__",
                    "arguments": json.dumps({"nodes": [{"label": "NODE_X"}, {"label": "NODE_Y"}]}),
                    "call_id": "call-retry-1",
                },
            },
            {
                "timestamp": "2026-04-27T14:29:24Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "graph_store_nodes_batch",
                    "namespace": "mcp__openphysics__",
                    "arguments": json.dumps({"nodes": [{"label": "NODE_X"}, {"label": "NODE_Y"}]}),
                    "call_id": "call-retry-2",
                },
            },
            {
                "timestamp": "2026-04-27T14:29:47Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "graph_store_nodes_batch",
                    "namespace": "mcp__openphysics__",
                    "arguments": json.dumps({"nodes": [{"label": "NODE_X"}, {"label": "NODE_Y"}]}),
                    "call_id": "call-retry-3",
                },
            },
            {
                "timestamp": "2026-04-27T14:29:50Z",
                "type": "event_msg",
                "payload": {"type": "task_complete", "turn_id": "turn-retry"},
            },
        ],
    )

    adapter = CodexAdapter(codex_home=codex_home)
    session = adapter.parse_transcript(transcript_path)
    _admit_for_attribution(session, tmp_path)
    matches = adapter.match_change_attribution(
        [
            {"change_id": "c1", "node_label_snapshot": "NODE_X", "created_at": "2026-04-27T14:29:49Z"},
            {"change_id": "c2", "node_label_snapshot": "NODE_Y", "created_at": "2026-04-27T14:29:49Z"},
        ],
        [session],
    )

    assert matches[0].status in {"certain", "probable"}
    assert matches[0].session_id == "session-retry"
    assert matches[0].turn_id == "turn-retry"
    assert matches[1].status in {"certain", "probable"}
    assert matches[1].session_id == "session-retry"


def test_codex_batch_paper_registration_attributes_its_change_rows(tmp_path: Path) -> None:
    """`lit_register_papers` names its write targets one level in, as
    `papers[].identifiers`, and a paper's change row carries the resolved key in
    `target_label_snapshot`. Both sides have to speak that vocabulary before a
    literature row can leave `ambiguous`."""
    codex_home = tmp_path / ".codex"
    transcript_path = codex_home / "archived_sessions" / "rollout-session-lit.jsonl"
    _write_jsonl(
        transcript_path,
        [
            {
                "timestamp": "2026-04-27T19:00:00Z",
                "type": "session_meta",
                "payload": {"id": "session-lit", "timestamp": "2026-04-27T19:00:00Z", "cwd": str(tmp_path)},
            },
            {
                "timestamp": "2026-04-27T19:00:00Z",
                "type": "event_msg",
                "payload": {"type": "task_started", "turn_id": "turn-lit"},
            },
            {
                "timestamp": "2026-04-27T19:00:10Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "lit_register_papers",
                    "namespace": "mcp__openphysics__",
                    "arguments": json.dumps(
                        {"papers": [{"identifiers": ["Dolan:2001tt"], "relevance": "blocks", "tier": 1}]}
                    ),
                    "call_id": "call-lit",
                },
            },
            {
                "timestamp": "2026-04-27T19:00:12Z",
                "type": "event_msg",
                "payload": {"type": "task_complete", "turn_id": "turn-lit"},
            },
        ],
    )

    adapter = CodexAdapter(codex_home=codex_home)
    session = _admit_for_attribution(adapter.parse_transcript(transcript_path), tmp_path)
    [result] = adapter.match_change_attribution(
        [
            {
                "change_id": "1", "operation": "paper_register",
                "target_kind": "paper", "target_id": "7",
                "target_label_snapshot": "Dolan:2001tt", "field": "paper",
                "new_value": "Dolan:2001tt", "actor": "agent",
                "created_at": "2026-04-27T19:00:11Z",
            }
        ],
        [session],
    )

    assert result.status == "certain"
    assert result.session_id == "session-lit"
    assert result.turn_id == "turn-lit"
    assert result.matched_labels == ["Dolan:2001tt"]


def test_derive_role_attribution_from_staffing_handles_one_two_and_zero_main_roles() -> None:
    from openphysics.service import _derive_role_attribution_from_staffing

    role, confidence = _derive_role_attribution_from_staffing(
        {"orchestrator": {"assignment": "main"}, "calculator": {"assignment": "disabled"}}
    )
    assert role == "orchestrator"
    assert confidence == "certain"

    role, confidence = _derive_role_attribution_from_staffing(
        {
            "orchestrator": {"assignment": "main"},
            "calculator": {"assignment": "main"},
            "curator": {"assignment": "disabled"},
        }
    )
    assert role == "calculator, orchestrator"
    assert confidence == "probable"

    role, confidence = _derive_role_attribution_from_staffing({"orchestrator": {"assignment": "disabled"}})
    assert role is None
    assert confidence == "unattributed"

    role, confidence = _derive_role_attribution_from_staffing(None)
    assert role is None
    assert confidence == "unattributed"


def test_sync_transcripts_populates_role_attribution_from_staffing(
    project_root: Path,
    monkeypatch,
) -> None:
    codex_home = project_root.parent / ".codex"
    transcript_path = codex_home / "sessions" / "2026" / "04" / "27" / "rollout-role.jsonl"
    _write_jsonl(
        transcript_path,
        _codex_session_rows(
            session_id="session-role",
            label="NODE_R",
            call_id="call-role",
            turn_id="turn-role",
            timestamp="2026-04-27T18:00:00Z",
            cwd=str(project_root),
        ),
    )

    monkeypatch.setattr("openphysics.store.utc_now", lambda: "2026-04-27T18:00:03Z")

    service = BackendService(project_root)
    service.initialize_project()
    service.update_staff_setting(
        [
            {
                "uid": "main-1",
                "slot": "main",
                "enabled": True,
                "roles": ["orchestrator", "assistant"],
                "model": None,
                "effort": None,
            }
        ]
    )
    adapter = CodexAdapter(codex_home=codex_home)
    service._provider = adapter
    service._transcripts = TranscriptWatcher(adapter, project_root)

    service.sync_transcripts()
    sessions = service.store.list_sessions()
    record = next(s for s in sessions if s["session_id"] == "session-role")
    assert record["session_kind"] == "main"
    assert record["role_attribution"] == "assistant, orchestrator"
    assert record["role_attribution_confidence"] == "probable"


def test_codex_parser_skips_malformed_line_and_keeps_cursor_advancing(tmp_path: Path) -> None:
    """A corrupt line must not retire the source.

    The watcher advances its per-file cursor only when the adapter returns a
    session, so a parser that raises re-reads the same offset on every later
    poll and the source never reports again. The parser therefore skips the
    bad line and keeps going, exactly as the Claude Code parser does.
    """
    (tmp_path / ".git").mkdir()
    codex_home = tmp_path / ".codex"
    transcript_path = codex_home / "sessions" / "2026" / "04" / "23" / "rollout-corrupt.jsonl"
    _write_jsonl(
        transcript_path,
        _codex_session_rows(
            session_id="session-corrupt",
            label="NODE_C",
            call_id="call-c",
            turn_id="turn-a",
            timestamp="2026-04-23T18:00:00Z",
            cwd=str(tmp_path),
        ),
    )

    adapter = CodexAdapter(codex_home=codex_home)
    watcher = TranscriptWatcher(adapter, tmp_path)

    first = watcher.poll()
    assert [s.session_id for s in first.sessions] == ["session-corrupt"]
    first_offset = watcher.export_state()["sources"][str(transcript_path)]["offset"]

    # A corrupt line, then valid data behind it.
    with transcript_path.open("a", encoding="utf-8") as handle:
        handle.write("{not valid json\n")
        handle.write(
            json.dumps(
                {
                    "timestamp": "2026-04-23T18:02:00Z",
                    "type": "event_msg",
                    "payload": {"type": "task_started", "turn_id": "turn-b"},
                }
            )
            + "\n"
        )

    second = watcher.poll()
    assert [s.session_id for s in second.sessions] == ["session-corrupt"]
    second_offset = watcher.export_state()["sources"][str(transcript_path)]["offset"]
    assert second_offset > first_offset
    # The valid line behind the corrupt one was still parsed.
    assert "turn-b" in {turn.turn_id for turn in second.sessions[0].turns}

    # A later append still surfaces — the source is not poisoned.
    with transcript_path.open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "timestamp": "2026-04-23T18:03:00Z",
                    "type": "event_msg",
                    "payload": {"type": "task_complete", "turn_id": "turn-b"},
                }
            )
            + "\n"
        )

    third = watcher.poll()
    assert [s.session_id for s in third.sessions] == ["session-corrupt"]
    assert watcher.export_state()["sources"][str(transcript_path)]["offset"] > second_offset


def test_codex_parser_skips_function_call_missing_call_id_or_name(tmp_path: Path) -> None:
    """A ``function_call`` item lacking ``call_id``/``name`` is skipped.

    Such an item cannot be correlated to its output or matched against a
    canonical tool id, so it carries no attribution value; raising on it would
    poison the watcher cursor for the whole source.
    """
    codex_home = tmp_path / ".codex"
    transcript_path = codex_home / "sessions" / "2026" / "04" / "23" / "rollout-partial.jsonl"
    rows = _codex_session_rows(
        session_id="session-partial",
        label="NODE_P",
        call_id="call-p",
        turn_id="turn-a",
        timestamp="2026-04-23T18:00:00Z",
    )
    rows.insert(
        3,
        {
            "timestamp": "2026-04-23T18:00:01Z",
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "comm.get_brief",
                "arguments": "{}",
            },
        },
    )
    rows.insert(
        4,
        {
            "timestamp": "2026-04-23T18:00:01Z",
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "call_id": "call-nameless",
                "arguments": "{}",
            },
        },
    )
    _write_jsonl(transcript_path, rows)

    adapter = CodexAdapter(codex_home=codex_home)
    session = adapter.parse_transcript(transcript_path)

    call_ids = {call.call_id for call in session.all_tool_calls()}
    assert "call-p" in call_ids
    assert "call-nameless" not in call_ids
    assert len(call_ids) == 1


def test_session_record_payload_keys_a_sidechain_by_its_own_identity() -> None:
    """A Claude Code sidechain stamps the parent thread in ``session_id`` and
    its own identity in ``subagent_id``; the stored record must key on the
    latter or every subagent transcript overwrites the main session's row."""
    from openphysics.providers.base import ObservedSession
    from openphysics.service import BackendService

    sidechain = ObservedSession(
        session_id="6bfd815d-parent-thread",
        provider="claude_code",
        transcript_path=Path("/tmp/subagents/agent-af2bf73277a98df1e.jsonl"),
        transcript_source_id="src-1",
        session_kind="subagent",
        subagent_id="af2bf73277a98df1e",
    )
    payload = BackendService._session_record_payload(None, sidechain, [])
    assert payload["session_id"] == "af2bf73277a98df1e"
    assert payload["session_kind"] == "subagent"

    main = ObservedSession(
        session_id="6bfd815d-parent-thread",
        provider="claude_code",
        transcript_path=Path("/tmp/6bfd815d-parent-thread.jsonl"),
        transcript_source_id="src-2",
        session_kind="main",
    )
    assert (
        BackendService._session_record_payload(None, main, [])["session_id"]
        == "6bfd815d-parent-thread"
    )


def test_sidechain_rows_are_reachable_from_the_session_readers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Session records and turns are keyed by ``attribution_identity()``.
    Readers that matched stored rows against the raw ``session_id`` — the
    PARENT thread on a Claude sidechain — could not reach a single subagent
    row: the sidechain vanished from GET /sessions and its turns served empty."""
    from openphysics.providers.base import ObservedSession, ObservedTurn
    from openphysics.service import BackendService

    project = tmp_path / "proj"
    project.mkdir()
    service = BackendService(project)
    service.initialize_project()

    main_file = tmp_path / "6bfd815d.jsonl"
    main_file.write_text("{}\n")
    side_file = tmp_path / "subagents" / "agent-af2bf732.jsonl"
    side_file.parent.mkdir()
    side_file.write_text("{}\n")
    main = ObservedSession(
        session_id="6bfd815d",
        provider="claude_code",
        transcript_path=main_file,
        transcript_source_id="6bfd815d",
        membership_status="member",
        session_kind="main",
        turns=[ObservedTurn(turn_id="turn-main-1")],
    )
    side = ObservedSession(
        session_id="6bfd815d",
        provider="claude_code",
        transcript_path=side_file,
        transcript_source_id="agent-af2bf732",
        membership_status="member",
        session_kind="subagent",
        subagent_id="af2bf732",
        parent_session_id="6bfd815d",
        turns=[ObservedTurn(turn_id="turn-side-1")],
    )

    # Persist through the same writers ``sync_transcripts`` uses, so the stored
    # keying under test is the real one.
    for session in (main, side):
        record = service._session_record_payload(session, [])
        service.store.upsert_session_record(record)
        service.store.upsert_turn_records(
            record["session_id"], service._turn_record_payloads(session)
        )

    class FakeTranscripts:
        def observe_sessions(self, *_args, **_kwargs):
            return [main, side]

    monkeypatch.setattr(service, "sync_transcripts", lambda: None)
    service._transcripts = FakeTranscripts()

    rows = {row["session_id"]: row for row in service._owned_session_rows(limit=20)}
    assert sorted(rows) == ["6bfd815d", "af2bf732"]
    # Reachable means *served*, not degraded to the boundary-state placeholder.
    assert rows["af2bf732"]["transcript_path"] == str(side_file)
    assert rows["af2bf732"]["session_kind"] == "subagent"
    assert rows["6bfd815d"]["transcript_path"] == str(main_file)

    assert [turn["turn_id"] for turn in service.list_session_turns("af2bf732")] == [
        "turn-side-1"
    ]
    assert [turn["turn_id"] for turn in service.list_session_turns("6bfd815d")] == [
        "turn-main-1"
    ]


def test_passive_provenance_follows_the_sidechain_identity(tmp_path: Path) -> None:
    """``change_log.session_id`` carries the writer's ``attribution_identity()``,
    so the two passive-provenance queries must select on the same id. Selecting
    on a sidechain's raw ``session_id`` looks up the parent thread's rows and
    the subagent's compute call links to nothing."""
    from datetime import datetime, timezone

    from openphysics.providers.base import (
        ObservedSession,
        ObservedTurn,
        ToolCallObservation,
    )
    from openphysics.service import BackendService

    project = tmp_path / "proj"
    project.mkdir()
    service = BackendService(project)
    service.initialize_project()
    service.store.store_node(
        label="NODE_S",
        description="A node written by the sidechain.",
        content="x^2",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
    )

    [change] = [
        row
        for row in _all_open_attribution_rows(service)
        if row["node_label_snapshot"] == "NODE_S" and row["operation"] == "create"
    ]
    # ``change_log.session_id`` has a foreign key onto ``agent_sessions``, whose
    # rows the watcher keys by identity — so only the identity is stampable.
    service.store.upsert_session_record(
        {
            "session_id": "af2bf732",
            "display_name": None,
            "session_kind": "subagent",
            "role_attribution": None,
            "role_attribution_confidence": "unattributed",
            "provider": "claude_code",
            "model": None,
            "transcript_path": str(tmp_path / "agent-af2bf732.jsonl"),
            "started_at": None,
            "updated_at": None,
            "ended_at": None,
            "staffing_snapshot": [],
        }
    )
    service.store.upsert_turn_records(
        "af2bf732", [{"turn_id": "turn-side-1", "turn_index": 0}]
    )
    # The stamp the Claude adapter now writes for a sidechain-authored change.
    service.store.apply_change_attributions(
        [
            {
                "change_id": change["change_id"],
                "status": "certain",
                "explanation": "test",
                "session_id": "af2bf732",
                "turn_id": "turn-side-1",
            }
        ]
    )

    call = ToolCallObservation(
        call_id="call-w",
        # The name ``_record_passive_provenance`` recognizes as a Wolfram call.
        name="mcp__openphysics__evaluate_wolfram",
        arguments=None,
        timestamp=datetime(2026, 4, 23, 18, 0, tzinfo=timezone.utc),
        turn_id="turn-side-1",
        output="Integrate[x^2, x] = x^3/3",
        parsed_arguments={"expression": "Integrate[x^2, x]"},
    )
    sidechain = ObservedSession(
        session_id="parent-thread",
        provider="claude_code",
        transcript_path=tmp_path / "agent-af2bf732.jsonl",
        transcript_source_id="agent-af2bf732",
        session_kind="subagent",
        subagent_id="af2bf732",
        turns=[ObservedTurn(turn_id="turn-side-1", tool_calls=[call])],
    )

    assert service._record_passive_provenance([sidechain]) == 1
    assert service.store.get_provenance_count("NODE_S") == 1


def test_session_kind_backfill_reaches_a_sidechain_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The unknown-kind backfill matches store ids (identity keys) against
    observed sessions. Keyed on the raw ``session_id``, the parent thread and
    every one of its sidechains collapsed onto one entry."""
    from openphysics.providers.base import ObservedSession
    from openphysics.service import BackendService

    project = tmp_path / "proj"
    project.mkdir()
    service = BackendService(project)
    service.initialize_project()

    main_file = tmp_path / "6bfd815d.jsonl"
    main_file.write_text("{}\n")
    side_file = tmp_path / "agent-af2bf732.jsonl"
    side_file.write_text("{}\n")
    stored_main = ObservedSession(
        session_id="6bfd815d",
        provider="claude_code",
        transcript_path=main_file,
        transcript_source_id="6bfd815d",
        session_kind="unknown",
    )
    stored_side = ObservedSession(
        session_id="6bfd815d",
        provider="claude_code",
        transcript_path=side_file,
        transcript_source_id="agent-af2bf732",
        session_kind="unknown",
        subagent_id="af2bf732",
    )
    for session in (stored_main, stored_side):
        service.store.upsert_session_record(
            service._session_record_payload(session, [])
        )
    assert sorted(service.store.list_unknown_kind_session_ids()) == [
        "6bfd815d",
        "af2bf732",
    ]

    # Re-parsing now names both kinds.
    main = ObservedSession(
        session_id="6bfd815d",
        provider="claude_code",
        transcript_path=main_file,
        transcript_source_id="6bfd815d",
        session_kind="main",
    )
    side = ObservedSession(
        session_id="6bfd815d",
        provider="claude_code",
        transcript_path=side_file,
        transcript_source_id="agent-af2bf732",
        session_kind="subagent",
        subagent_id="af2bf732",
    )

    assert service._backfill_session_kind([main, side]) == 2
    kinds = {
        row["session_id"]: row["session_kind"]
        for row in service.store.list_sessions(limit=None)
    }
    assert kinds == {"6bfd815d": "main", "af2bf732": "subagent"}


def test_sync_transcripts_keys_a_sidechains_turns_by_its_own_identity(
    project_root: Path,
) -> None:
    """The turn write goes through ``sync_transcripts``, not a hand-rolled call
    to the store: the id the turns land under is the one the session record was
    keyed by (``attribution_identity()``). Keyed by the raw ``session_id``, a
    Claude sidechain's turns are written under the PARENT thread — where they
    collide with the parent's own turn ids and are unreachable from every reader
    that asks for the subagent."""
    from openphysics.providers.base import ObservedSession, ObservedTurn
    from openphysics.transcripts import TranscriptPollResult

    main_file = project_root.parent / "6bfd815d.jsonl"
    main_file.write_text("{}\n")
    side_file = project_root.parent / "agent-af2bf732.jsonl"
    side_file.write_text("{}\n")
    main = ObservedSession(
        session_id="6bfd815d",
        provider="claude_code",
        transcript_path=main_file,
        transcript_source_id="6bfd815d",
        membership_status="member",
        session_kind="main",
        turns=[ObservedTurn(turn_id="turn-main-1")],
    )
    side = ObservedSession(
        # A sidechain's envelope ``sessionId`` IS the parent thread's id.
        session_id="6bfd815d",
        provider="claude_code",
        transcript_path=side_file,
        transcript_source_id="agent-af2bf732",
        membership_status="member",
        session_kind="subagent",
        subagent_id="af2bf732",
        parent_session_id="6bfd815d",
        turns=[ObservedTurn(turn_id="turn-side-1")],
    )

    service = BackendService(project_root)
    service.initialize_project()

    class FakeWatcher:
        adapter = service.provider

        def poll(self):
            return TranscriptPollResult(
                changed_sources=[main_file, side_file], sessions=[main, side]
            )

        def observe_sessions(self, *_args, **_kwargs):
            return [main, side]

        def pending_sessions(self):
            return []

        def report_again(self, _result):
            pass

        def export_state(self):
            return {}

    service._transcripts = FakeWatcher()

    service.sync_transcripts()

    assert [row["turn_id"] for row in service.store.list_session_turns("af2bf732")] == [
        "turn-side-1"
    ]
    assert [row["turn_id"] for row in service.store.list_session_turns("6bfd815d")] == [
        "turn-main-1"
    ]


_SIDECHAIN_PARENT = "66666666-6666-4666-8666-666666666666"
_SIDECHAIN_AGENT = "af2bf73277a98df1e"


def _claude_rows(
    *, session_id: str, agent_id: str | None, prompt_id: str, text: str
) -> list[dict]:
    """Claude Code 2.1 JSONL. On a sidechain every line carries the PARENT
    thread as ``sessionId`` and the subagent's own id as ``agentId``."""
    rows: list[dict] = [
        {"type": "permission-mode", "permissionMode": "default", "sessionId": session_id},
        {
            "parentUuid": None,
            "type": "user",
            "message": {"role": "user", "content": text},
            "promptId": prompt_id,
            "uuid": f"user-{prompt_id}",
            "timestamp": "2026-04-23T18:00:00Z",
            "sessionId": session_id,
        },
        {
            "parentUuid": f"user-{prompt_id}",
            "type": "assistant",
            "message": {
                "model": "claude-opus-4-6",
                "role": "assistant",
                "content": [{"type": "text", "text": text}],
                "stop_reason": "end_turn",
            },
            "uuid": f"asst-{prompt_id}",
            "timestamp": "2026-04-23T18:00:03Z",
            "sessionId": session_id,
        },
    ]
    if agent_id is not None:
        for row in rows:
            row["agentId"] = agent_id
            row["isSidechain"] = True
    return rows


def _claude_transcript_tree(project_root: Path, *, agent_file: str = "agent-" + _SIDECHAIN_AGENT):
    """Lay a main transcript and one sidechain under a private Claude home and
    return ``(adapter, main_path, sidechain_path)``."""
    from openphysics.providers.claude_code.adapter import ClaudeCodeAdapter
    from openphysics.providers.claude_code_paths import project_transcript_dir

    adapter = ClaudeCodeAdapter(claude_home=project_root.parent / "claude-home")
    transcript_dir = project_transcript_dir(adapter.claude_paths, project_root)
    transcript_dir.mkdir(parents=True)
    main_path = transcript_dir / f"{_SIDECHAIN_PARENT}.jsonl"
    _write_jsonl(
        main_path,
        _claude_rows(
            session_id=_SIDECHAIN_PARENT,
            agent_id=None,
            prompt_id="prompt-main",
            text="delegate the calculation",
        ),
    )
    sidechain_path = transcript_dir / _SIDECHAIN_PARENT / "subagents" / f"{agent_file}.jsonl"
    sidechain_path.parent.mkdir(parents=True)
    _write_jsonl(
        sidechain_path,
        _claude_rows(
            session_id=_SIDECHAIN_PARENT,
            agent_id=agent_file.removeprefix("agent-") or None,
            prompt_id="prompt-side",
            text="calculated",
        ),
    )
    return adapter, main_path, sidechain_path


def test_claude_sidechain_survives_discovery_parse_and_acceptance(
    project_root: Path,
) -> None:
    """A Claude Code sidechain's identity is in its path: the bare agent id
    names the file, the parent uuid names the directory. Discovery must stamp
    both, or ``_accept_session`` compares an identity-less source against a
    parse that has one and refuses every subagent transcript."""
    adapter, _, sidechain_path = _claude_transcript_tree(project_root)

    [main_source, side_source] = adapter.discover_transcripts(project_root).sources
    assert main_source.session_id is None
    assert side_source.session_id == _SIDECHAIN_AGENT
    assert side_source.parent_session_id == _SIDECHAIN_PARENT

    result = TranscriptWatcher(adapter, project_root).poll()

    [side] = [s for s in result.sessions if s.session_kind == "subagent"]
    assert side.transcript_path == sidechain_path
    assert side.session_id == _SIDECHAIN_AGENT
    assert side.subagent_id == _SIDECHAIN_AGENT
    assert side.parent_session_id == _SIDECHAIN_PARENT
    assert side.attribution_identity() == _SIDECHAIN_AGENT
    assert [turn.turn_id for turn in side.turns] == ["prompt-side"]
    assert {s.session_id for s in result.sessions} == {
        _SIDECHAIN_PARENT,
        _SIDECHAIN_AGENT,
    }


def test_sidechain_transcript_merges_into_the_mcp_side_session_row(
    project_root: Path,
) -> None:
    """The MCP side records a subagent's brief binding under the bare agent id
    the PreToolUse hook injects. The transcript half must land on that same key,
    enriching the row rather than arriving as a second, unrelated session."""
    service = BackendService(project_root)
    service.initialize_project()
    target = service.store.target_create(label="Sidechain fixture")
    brief = service.store.upsert_communication(
        kind="brief",
        role_set="calculator-critic",
        target_id=target["id"],
        round=1,
        payload={"success_criteria": ["x"], "failure_modes": ["DO NOT skip"]},
    )
    service.store.bind_active_brief(
        session_id=_SIDECHAIN_AGENT, brief_id=brief["id"], staffing_snapshot="[]"
    )

    adapter, _, sidechain_path = _claude_transcript_tree(project_root)
    service._transcripts = TranscriptWatcher(adapter, project_root)

    service.sync_transcripts()

    rows = {row["session_id"]: row for row in service.store.list_sessions()}
    assert set(rows) == {_SIDECHAIN_PARENT, _SIDECHAIN_AGENT}
    side = rows[_SIDECHAIN_AGENT]
    assert side["brief_id"] == brief["id"]
    assert side["session_kind"] == "subagent"
    assert side["provider"] == "claude_code"
    assert side["transcript_path"] == str(sidechain_path)
    assert [r["turn_id"] for r in service.store.list_session_turns(_SIDECHAIN_AGENT)] == [
        "prompt-side"
    ]
    assert [r["turn_id"] for r in service.store.list_session_turns(_SIDECHAIN_PARENT)] == [
        "prompt-main"
    ]


def test_acceptance_still_refuses_a_sidechain_with_no_identity(
    project_root: Path,
) -> None:
    """The strict check stays strict: a sidechain file whose name carries no
    agent id has no identity to merge on, and is refused rather than admitted
    anonymously under whatever the envelope happens to say."""
    adapter, _, sidechain_path = _claude_transcript_tree(project_root, agent_file="agent-")

    watcher = TranscriptWatcher(adapter, project_root)
    [side_source] = [
        source
        for source in adapter.discover_transcripts(project_root).sources
        if source.path == sidechain_path
    ]
    with pytest.raises(ValueError, match="parsed session id disagrees"):
        watcher._accept_session(side_source, adapter.parse_transcript(sidechain_path))

    assert [s.session_kind for s in watcher.poll().sessions] == ["main"]


def test_turn_readers_resolve_a_subagent_by_its_own_id(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``GET /sessions`` serves a sidechain under its ``attribution_identity()``,
    so that is the id an agent hands back to the turn readers. Matched against
    the raw ``session_id`` the reader walks past the subagent and answers with
    the parent thread's turns, or reports the session as unobserved."""
    from openphysics.providers.base import ObservedSession, ObservedTurn

    main_file = project_root.parent / "6bfd815d.jsonl"
    main_file.write_text("{}\n")
    side_file = project_root.parent / "agent-af2bf732.jsonl"
    side_file.write_text("{}\n")
    main = ObservedSession(
        session_id="6bfd815d",
        provider="claude_code",
        transcript_path=main_file,
        transcript_source_id="6bfd815d",
        session_kind="main",
        turns=[ObservedTurn(turn_id="turn-main-1")],
    )
    side = ObservedSession(
        session_id="6bfd815d",
        provider="claude_code",
        transcript_path=side_file,
        transcript_source_id="agent-af2bf732",
        session_kind="subagent",
        subagent_id="af2bf732",
        parent_session_id="6bfd815d",
        turns=[ObservedTurn(turn_id="turn-side-1")],
    )

    class FakeWatcher:
        def observe_sessions(self, *_args, **_kwargs):
            return [main, side]

    service = BackendService(project_root)
    service.initialize_project()
    monkeypatch.setattr(service, "sync_transcripts", lambda: None)
    service._transcripts = FakeWatcher()

    status = service.get_turn_status(session_id="af2bf732")
    assert status["ok"] is True
    assert status["session_kind"] == "subagent"
    assert status["session_id"] == "af2bf732"
    assert status["current_turn"]["turn_id"] == "turn-side-1"

    log = service.get_turn_log(session_id="af2bf732")
    assert log["ok"] is True
    assert [turn["turn_id"] for turn in log["turns"]] == ["turn-side-1"]

    # The parent still answers on its own id — the identity pass runs first, so
    # the sidechain never displaces it on the id they share.
    parent = service.get_turn_status(session_id="6bfd815d")
    assert parent["session_kind"] == "main"
    assert parent["current_turn"]["turn_id"] == "turn-main-1"


def test_passive_provenance_reads_the_registered_compute_tool_ids(
    project_root: Path,
) -> None:
    """The compute calls provenance is derived from are matched by canonical MCP
    tool id. A harness records ``cap.mathematica.evaluate`` as
    ``mcp__<server>__cap_mathematica_evaluate``; matched against the capability's
    tool-surface name instead, no observed call is ever a compute call and the
    passive link never forms."""
    from datetime import datetime, timezone

    from openphysics.providers.base import (
        ObservedSession,
        ObservedTurn,
        ToolCallObservation,
    )

    service = BackendService(project_root)
    service.initialize_project()
    service.store.store_node(
        label="NODE_W",
        description="A node written in the same turn as the compute call.",
        content="x^2",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
    )
    [change] = [
        row
        for row in _all_open_attribution_rows(service)
        if row["node_label_snapshot"] == "NODE_W" and row["operation"] == "create"
    ]
    service.store.upsert_session_record(
        {
            "session_id": "session-w",
            "display_name": None,
            "session_kind": "main",
            "role_attribution": None,
            "role_attribution_confidence": "unattributed",
            "provider": "claude_code",
            "model": None,
            "transcript_path": str(project_root.parent / "session-w.jsonl"),
            "started_at": None,
            "updated_at": None,
            "ended_at": None,
            "staffing_snapshot": [],
        }
    )
    service.store.upsert_turn_records("session-w", [{"turn_id": "turn-w", "turn_index": 0}])
    service.store.apply_change_attributions(
        [
            {
                "change_id": change["change_id"],
                "status": "certain",
                "explanation": "test",
                "session_id": "session-w",
                "turn_id": "turn-w",
            }
        ]
    )

    def _session(call: ToolCallObservation) -> ObservedSession:
        return ObservedSession(
            session_id="session-w",
            provider="claude_code",
            transcript_path=project_root.parent / "session-w.jsonl",
            transcript_source_id="session-w",
            session_kind="main",
            turns=[ObservedTurn(turn_id="turn-w", tool_calls=[call])],
        )

    evaluate = ToolCallObservation(
        call_id="call-w",
        # The wire form of `cap.mathematica.evaluate`, as the registry renders it.
        name="mcp__openphysics__cap_mathematica_evaluate",
        arguments=None,
        timestamp=datetime(2026, 4, 23, 18, 0, tzinfo=timezone.utc),
        turn_id="turn-w",
        output="Integrate[x^2, x] = x^3/3",
        parsed_arguments={"expression": "Integrate[x^2, x]"},
    )

    assert service._record_passive_provenance([_session(evaluate)]) == 1
    detail = service.store.get_node_full("NODE_W")
    assert detail.provenance[0].input == "Integrate[x^2, x]"
    assert detail.provenance[0].backend == "mathematica"

    # `cap.mathematica.run_script` takes its input from `script_path`, and the
    # two ids must not be confused: a run recorded as an evaluate loses its input.
    run_script = ToolCallObservation(
        call_id="call-r",
        name="mcp__openphysics__cap_mathematica_run_script",
        arguments=None,
        timestamp=datetime(2026, 4, 23, 18, 5, tzinfo=timezone.utc),
        turn_id="turn-w",
        output="x^3/3",
        parsed_arguments={"script_path": "scripts/calc.wl"},
    )
    assert service._record_passive_provenance([_session(run_script)]) == 1
    detail = service.store.get_node_full("NODE_W")
    assert {row.input for row in detail.provenance} == {
        "Integrate[x^2, x]",
        "scripts/calc.wl",
    }


def test_a_poll_reports_the_span_of_the_calls_it_parsed_for_the_first_time(
    project_root: Path,
) -> None:
    """A tick's attribution windows are built from these spans.

    A source parsed from cursor 0 — new, or reclassified — contributes the span
    of every call it holds, since none of them has been scored against the
    queue before. An incremental parse contributes only the tail beyond the
    calls the last parse left.
    """
    codex_home = project_root.parent / ".codex"
    transcript = codex_home / "sessions" / "2026" / "04" / "23" / "rollout-span.jsonl"
    first = _codex_session_rows(
        session_id="session-span",
        label="NODE_SPAN",
        call_id="call-1",
        turn_id="turn-1",
        timestamp="2026-04-23T18:00:00Z",
        cwd=str(project_root),
    )
    _write_jsonl(transcript, first)

    adapter = CodexAdapter(codex_home=codex_home)
    watcher = TranscriptWatcher(adapter, project_root)

    opened = watcher.poll()
    assert len(opened.new_call_spans) == 1
    low, high = opened.new_call_spans[0]
    assert low is not None and high is not None
    assert low.isoformat().startswith("2026-04-23T18:00:01")

    # Nothing grew: no source is parsed, so no span is reported.
    assert watcher.poll().new_call_spans == []

    # One more call appended: the span covers the tail, not the whole file.
    _write_jsonl(
        transcript,
        first
        + [
            {
                "timestamp": "2026-04-23T19:30:00Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "graph_store_node",
                    "namespace": "mcp__openphysics__",
                    "arguments": json.dumps({"label": "NODE_TAIL", "content": "y"}),
                    "call_id": "call-2",
                },
            }
        ],
    )
    grown = watcher.poll()
    assert len(grown.new_call_spans) == 1
    low, high = grown.new_call_spans[0]
    assert low == high
    assert low.isoformat().startswith("2026-04-23T19:30:00")


def test_a_new_call_without_a_timestamp_reports_an_unbounded_span(
    project_root: Path,
) -> None:
    """Nothing bounds which rows an undated call could have written, so the
    span refuses to claim one — and the source is named once in the log."""
    codex_home = project_root.parent / ".codex"
    transcript = codex_home / "sessions" / "2026" / "04" / "23" / "rollout-undated.jsonl"
    rows = _codex_session_rows(
        session_id="session-undated",
        label="NODE_UNDATED",
        call_id="call-1",
        turn_id="turn-1",
        timestamp="2026-04-23T18:00:00Z",
        cwd=str(project_root),
    )
    for row in rows:
        if row.get("payload", {}).get("type") == "function_call":
            row.pop("timestamp", None)
    _write_jsonl(transcript, rows)

    adapter = CodexAdapter(codex_home=codex_home)
    watcher = TranscriptWatcher(adapter, project_root)
    watcher.logger = ProjectLogger(ProjectPaths(project_root), process="daemon")

    result = watcher.poll()
    assert result.new_call_spans == [(None, None)]
    assert any(
        record["event"] == "transcript_call_without_timestamp"
        for record in read_log_records(ProjectPaths(project_root))
    )


def test_stored_turns_read_in_the_order_they_started(project_root: Path) -> None:
    """A turn's stored index is its place in the parse that last stored it,
    which an undo hands to the replacing turn; and a start time written on a
    whole second carries no fraction, so it sorts after a later one that does
    when compared as text. The turns read by the moment each started."""
    service = BackendService(project_root)
    service.initialize_project()
    service.store.upsert_session_record(
        {
            "session_id": "ordered",
            "session_kind": "main",
            "staffing_snapshot": [],
            "provider": "codex",
            "started_at": "2026-11-01T09:00:00Z",
        }
    )
    service.store.upsert_turn_records(
        "ordered",
        [
            {"turn_id": "t-second", "turn_index": 0, "started_at": "2026-11-01T10:00:00.500000Z"},
            {"turn_id": "t-first", "turn_index": 1, "started_at": "2026-11-01T10:00:00Z"},
            {"turn_id": "t-third", "turn_index": 1, "started_at": "2026-11-01T10:00:01Z"},
        ],
    )

    assert [turn["turn_id"] for turn in service.store.list_session_turns("ordered")] == [
        "t-first",
        "t-second",
        "t-third",
    ]
