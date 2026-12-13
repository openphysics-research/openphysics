"""Anonymous persisted Codex fixtures, based on the upstream storage contract."""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from pathlib import Path

import pytest
import zstandard

from openphysics.providers.codex import CodexAdapter
from openphysics.providers.codex_rollouts import RolloutHistoryError, logical_lines
from openphysics.transcripts import TranscriptWatcher


PARENT = "00000000-0000-7000-8000-000000000001"
CHILD = "00000000-0000-7000-8000-000000000002"
REVERT = "00000000-0000-7000-8000-000000000003"
STAMP = "2026-10-18T00:00:00Z"


def row(ordinal: int, kind: str, payload: dict) -> dict:
    return {"timestamp": STAMP, "ordinal": ordinal, "type": kind, "payload": payload}


def meta(thread: str, project: Path, **extra) -> dict:
    return {
        "id": thread, "session_id": thread, "cwd": str(project), "timestamp": STAMP,
        "history_mode": "paginated", "originator": "codex_vscode", "model": "gpt-6.1-sol",
        "cli_version": "0.162.0-alpha.17.2", "thread_source": "user", **extra,
    }


def write(home: Path, thread: str, rows: list[dict], *, rollout: str | None = None, stamp: str = "2026-10-18T00-00-00") -> Path:
    ids = thread if rollout is None else f"{thread}_{rollout}"
    path = home / "sessions/2026/10/18" / f"rollout-{stamp}-{ids}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode(rows))
    return path


def encode(rows: list[dict]) -> bytes:
    return "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in rows).encode()


def start(n: int, turn: str) -> dict:
    return row(n, "event_msg", {"type": "task_started", "turn_id": turn})


def complete(n: int, turn: str) -> dict:
    return row(n, "event_msg", {"type": "task_complete", "turn_id": turn})


def message(n: int, text: str, *, turn: str = "local", identity: str = "reply", role: str = "assistant") -> dict:
    return row(n, "event_msg", {
        "type": "item_completed", "turn_id": turn, "thread_id": CHILD,
        "item": {"type": "AgentMessage" if role == "assistant" else "UserMessage", "id": identity,
                 "phase": "final_answer" if role == "assistant" else None, "content": [{"type": "Text" if role == "assistant" else "text", "text": text}]},
    })


def call(n: int, *, identity: str = "nested-call", turn: str = "local", **extra) -> dict:
    return row(n, "event_msg", {
        "type": "item_completed", "turn_id": turn, "thread_id": CHILD,
        "completed_at_ms": 1792281601250,
        "item": {"type": "McpToolCall", "id": identity, "server": "openphysics", "tool": "comm.write_report",
                 "arguments": {"brief_id": "anonymous-brief"}, "status": "completed",
                 "result": {"content": [{"type": "text", "text": "Saved anonymous report."}], "isError": False,
                            "structuredContent": {"anonymous": True}}, "duration": {"secs": 0, "nanos": 5000000}, **extra},
    })


def lineage(tmp_path: Path, *, subagent: bool = False) -> tuple[CodexAdapter, Path, Path]:
    project = tmp_path / "project"
    project.mkdir()
    (project / ".git").mkdir()
    home = tmp_path / "codex"
    parent_rows = [row(0, "session_meta", meta(PARENT, project)), start(1, "parent"),
                   call(2, identity="parent-write", turn="parent"), message(3, "Inherited assistant reply.", turn="parent"), complete(4, "parent")]
    parent = write(home, PARENT, parent_rows)
    header = meta(CHILD, project, history_base={"thread_id": PARENT, "end_ordinal_exclusive": 5, "end_byte_offset": parent.stat().st_size})
    if subagent:
        header.update(parent_thread_id=PARENT, thread_source="subagent", subagent_history_start_ordinal=6,
                      agent_role="openphysics-anonymous-reviewer", agent_nickname="Anonymous")
    child = write(home, CHILD, [row(5, "session_meta", header), start(6, "local"), call(7),
                               message(8, "Local assistant reply."), complete(9, "local")])
    return CodexAdapter(codex_home=home), parent, child


def test_logical_history_preserves_selected_identity_and_child_action_ownership(tmp_path: Path) -> None:
    adapter, parent, child = lineage(tmp_path, subagent=True)
    session = adapter.parse_transcript(child)
    assert session.session_id == CHILD
    assert session.parent_session_id == PARENT
    assert session.session_kind == "subagent"
    assert session.role_attribution == "anonymous-reviewer"
    assert session.display_name == "Anonymous"
    assert [turn.turn_id for turn in session.turns] == ["local"]
    assert [observation.call_id for observation in session.all_tool_calls()] == ["nested-call"]
    assert [observation.call_id for observation in adapter.parse_transcript(parent).all_tool_calls()] == ["parent-write"]
    assert {event.child_session_id for event in session.delegation_events} == {CHILD}


def test_main_fork_reconstructs_inherited_turns_without_inheriting_metadata(tmp_path: Path) -> None:
    adapter, _, child = lineage(tmp_path)
    session = adapter.parse_transcript(child)
    assert session.session_id == CHILD
    assert session.parent_session_id is None
    assert [turn.turn_id for turn in session.turns] == ["parent", "local"]


def test_canonical_legacy_filename_accepts_session_id_only_metadata(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    header = {"session_id": CHILD, "cwd": str(tmp_path), "timestamp": STAMP, "model": "anonymous-legacy-model"}
    path = write(tmp_path / "codex", CHILD, [
        {"timestamp": STAMP, "type": "session_meta", "payload": header},
        {"timestamp": STAMP, "type": "event_msg", "payload": {"type": "task_started", "turn_id": "legacy"}},
        {"timestamp": STAMP, "type": "event_msg", "payload": {"type": "agent_message", "message": "Legacy reply."}},
        {"timestamp": STAMP, "type": "event_msg", "payload": {"type": "task_complete", "turn_id": "legacy"}},
    ])
    adapter = CodexAdapter(codex_home=tmp_path / "codex")
    session = adapter.parse_transcript(path)
    assert session.session_id == CHILD
    assert session.turns[0].messages[0].text == "Legacy reply."
    assert [source.session_id for source in adapter.discover_transcripts(tmp_path).sources] == [CHILD]


@pytest.mark.parametrize("legacy", [False, True], ids=["typed", "legacy"])
@pytest.mark.parametrize("compressed", [False, True], ids=["plain", "zstd"])
@pytest.mark.parametrize("inherited", [False, True], ids=["local", "inherited"])
@pytest.mark.parametrize("newline", [b"\n", b"\r\n"], ids=["lf", "crlf"])
def test_unicode_separators_are_content_not_physical_records(
    tmp_path: Path, legacy: bool, compressed: bool, inherited: bool, newline: bytes,
) -> None:
    text = "Before\u0085middle\u2028more\u2029after."
    home = tmp_path / "codex"
    owner = PARENT if inherited else CHILD
    header = ({"session_id": owner, "cwd": str(tmp_path), "timestamp": STAMP}
              if legacy else meta(owner, tmp_path))
    reply = (row(2, "event_msg", {"type": "agent_message", "message": text})
             if legacy else message(2, text, turn="dialogue"))
    path = write(home, owner, [row(0, "session_meta", header), start(1, "dialogue"),
                               reply, complete(3, "dialogue")])
    path.write_bytes(path.read_bytes().replace(b"\n", newline))
    paths = [path]
    if inherited:
        path = write(home, CHILD, [row(4, "session_meta", meta(CHILD, tmp_path, history_base={
            "thread_id": PARENT, "end_ordinal_exclusive": 4, "end_byte_offset": path.stat().st_size,
        })), start(5, "suffix"), complete(6, "suffix")])
        path.write_bytes(path.read_bytes().replace(b"\n", newline))
        paths.append(path)
    if compressed:
        for physical in paths:
            Path(str(physical) + ".zst").write_bytes(zstandard.ZstdCompressor().compress(physical.read_bytes()))
            physical.unlink()
        path = Path(str(path) + ".zst")

    lines, _, _ = logical_lines(path)
    assert len(lines) == (6 if inherited else 4)
    assert all(isinstance(json.loads(line), dict) for line in lines)
    adapter = CodexAdapter(codex_home=home)
    session, offset, _ = adapter.parse_transcript_incrementally(path)
    assert session.session_id == CHILD
    assert [item.text for turn in session.turns for item in turn.messages] == [text]
    assert offset == path.stat().st_size
    if not compressed:
        next_text = "Next\u0085middle\u2028more\u2029message."
        ordinal = 7 if inherited else 4
        reply = (row(ordinal + 1, "event_msg", {"type": "agent_message", "message": next_text})
                 if legacy else message(ordinal + 1, next_text, turn="next", identity="next-reply"))
        with path.open("ab") as handle:
            handle.write(encode([start(ordinal, "next"), reply, complete(ordinal + 2, "next")]).replace(b"\n", newline))
        resumed, offset, _ = adapter.parse_transcript_incrementally(path, previous_session=session, offset=offset)
        assert [item.text for turn in resumed.turns for item in turn.messages] == [text, next_text]
        assert offset == path.stat().st_size
        assert asdict(resumed) == asdict(adapter.parse_transcript(path))


def test_canonical_rollout_filename_rejects_another_headers_owner(tmp_path: Path) -> None:
    path = write(tmp_path, CHILD, [row(0, "session_meta", meta(PARENT, tmp_path))])
    with pytest.raises(RolloutHistoryError, match="owner mismatch"):
        CodexAdapter(codex_home=tmp_path).parse_transcript(path)


@pytest.mark.parametrize("mirror_first", [True, False])
def test_completed_mcp_deduplicates_raw_mirrors_and_retains_result_and_completion_time(tmp_path: Path, mirror_first: bool) -> None:
    raw = row(2, "response_item", {"type": "function_call", "call_id": "nested-call",
              "name": "mcp__openphysics__comm_write_report", "arguments": '{"brief_id":"anonymous-brief"}'})
    typed = call(3)
    middle = [raw, typed] if mirror_first else [typed, raw]
    path = write(tmp_path, CHILD, [row(0, "session_meta", meta(CHILD, tmp_path)), start(1, "local"), *middle,
                 row(4, "response_item", {"type": "function_call_output", "call_id": "nested-call", "output": "raw mirror"}), complete(5, "local")])
    session = CodexAdapter(codex_home=tmp_path).parse_transcript(path)
    observed, = session.all_tool_calls()
    assert observed.call_id == "nested-call"
    assert observed.turn_id == "local"
    assert observed.matches_tool_id("comm.write_report")
    assert observed.output == "Saved anonymous report."
    assert not observed.is_error
    assert observed.timestamp.isoformat() == "2026-10-18T00:00:01.250000+00:00"
    assert observed.result_metadata["duration"]["nanos"] == 5000000
    assert observed.result_metadata["result"]["Ok"]["structuredContent"] == {"anonymous": True}


@pytest.mark.parametrize("extra,output", [
    ({"result": None, "status": "failed", "error": {"message": "Transport failure."}}, "Transport failure."),
    ({"result": {"content": [{"type": "text", "text": "Tool failure."}], "isError": True}}, "Tool failure."),
    ({"status": "failed"}, "Saved anonymous report."),
    ({"result": None}, None),
])
def test_completed_mcp_error_semantics(tmp_path: Path, extra: dict, output: str | None) -> None:
    path = write(tmp_path, CHILD, [row(0, "session_meta", meta(CHILD, tmp_path)), call(1, turn="explicit", **extra)])
    observed, = CodexAdapter(codex_home=tmp_path).parse_transcript(path).all_tool_calls()
    assert observed.turn_id == "explicit"
    assert observed.is_error
    assert observed.output == output


@pytest.mark.parametrize("typed_first", [True, False])
def test_agent_message_mirror_dedup_preserves_repeated_distinct_messages(tmp_path: Path, typed_first: bool) -> None:
    raw = row(2, "response_item", {"type": "message", "id": "reply", "role": "assistant", "phase": "final_answer",
                                  "content": [{"type": "output_text", "text": "Reply."}]})
    typed = message(3, "Reply.")
    middle = [typed, raw] if typed_first else [raw, typed]
    path = write(tmp_path, CHILD, [row(0, "session_meta", meta(CHILD, tmp_path)), start(1, "local"), *middle,
                                 message(4, "Reply.", identity="another-reply"), complete(5, "local")])
    session = CodexAdapter(codex_home=tmp_path).parse_transcript(path)
    assert [item.text for item in session.turns[0].messages] == ["Reply.", "Reply."]


@pytest.mark.parametrize("typed_first", [True, False])
@pytest.mark.parametrize("with_ids", [True, False])
def test_repeated_same_text_without_raw_ids_survives_incremental_mirror_pairing(
    tmp_path: Path, typed_first: bool, with_ids: bool,
) -> None:
    raw = [row(n, "response_item", {"type": "message", "role": "assistant", "phase": "final_answer",
                                  "content": [{"type": "output_text", "text": "Repeated."}]}) for n in (2, 3)]
    typed = [message(n, "Repeated.", identity=f"reply-{n}" if with_ids else None) for n in (4, 5)]
    first_group, second_group = (typed, raw) if typed_first else (raw, typed)
    path = write(tmp_path, CHILD, [row(0, "session_meta", meta(CHILD, tmp_path)), start(1, "local"), *first_group])
    adapter = CodexAdapter(codex_home=tmp_path)
    previous, offset, _ = adapter.parse_transcript_incrementally(path)
    assert len(previous.turns[0].messages) == 2
    with path.open("ab") as handle:
        handle.write(encode([*second_group, complete(6, "local")]))
    resumed, _, _ = adapter.parse_transcript_incrementally(path, previous_session=previous, offset=offset)
    assert [item.text for item in resumed.turns[0].messages] == ["Repeated.", "Repeated."]
    assert asdict(resumed) == asdict(adapter.parse_transcript(path))


def test_subagent_copied_model_context_is_not_projected_as_child_actions(tmp_path: Path) -> None:
    rows = [row(0, "session_meta", meta(CHILD, tmp_path, parent_thread_id=PARENT,
            thread_source="subagent", subagent_history_start_ordinal=5)),
            start(1, "inherited"), call(2, identity="parent-write", turn="inherited"), complete(3, "inherited"),
            row(4, "turn_context", {"cwd": str(tmp_path), "model": "parent-model"}),
            start(5, "local"), call(6), complete(7, "local")]
    path = write(tmp_path, CHILD, rows)
    session = CodexAdapter(codex_home=tmp_path).parse_transcript(path)
    assert session.session_id == CHILD and session.parent_session_id == PARENT
    assert session.model == "gpt-6.1-sol"
    assert [observation.call_id for observation in session.all_tool_calls()] == ["nested-call"]


def test_incremental_append_does_not_reread_logical_prefix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    adapter, _, child = lineage(tmp_path)
    previous, offset, _ = adapter.parse_transcript_incrementally(child)

    def reject_prefix_reread(*args, **kwargs):
        raise AssertionError("logical prefix was read again")

    monkeypatch.setattr("openphysics.providers.codex.logical_lines", reject_prefix_reread)
    with child.open("ab") as handle:
        handle.write(encode([start(10, "next"), call(11, identity="next-call", turn="next"), complete(12, "next")]))
    resumed, _, _ = adapter.parse_transcript_incrementally(child, previous_session=previous, offset=offset)
    assert [turn.turn_id for turn in resumed.turns] == ["parent", "local", "next"]


def test_discovery_shares_its_rollout_index_instead_of_rescanning_for_each_lineage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter, _, _ = lineage(tmp_path)

    def reject_rescan(*args, **kwargs):
        raise AssertionError("storage was enumerated again while resolving lineage")

    monkeypatch.setattr("openphysics.providers.codex_rollouts.rollout_paths", reject_rescan)
    assert {source.session_id for source in adapter.discover_transcripts(tmp_path / "project").sources} == {PARENT, CHILD}


@pytest.mark.parametrize("subagent", [True, False])
def test_incremental_matches_full_across_inheritance_mirrors_and_partial_utf8(tmp_path: Path, subagent: bool) -> None:
    adapter, _, child = lineage(tmp_path, subagent=subagent)
    first, offset, pending = adapter.parse_transcript_incrementally(child)
    before = asdict(first)
    extra = encode([start(10, "next"), message(11, "A λ reply.", turn="next", identity="next-reply"), complete(12, "next")])
    split = extra.index("λ".encode()) + 1
    with child.open("ab") as handle:
        handle.write(extra[:split])
    partial, partial_offset, _ = adapter.parse_transcript_incrementally(child, previous_session=first, offset=offset, pending_text=pending)
    assert partial_offset < child.stat().st_size
    with child.open("ab") as handle:
        handle.write(extra[split:])
    resumed, final_offset, _ = adapter.parse_transcript_incrementally(child, previous_session=partial, offset=partial_offset)
    assert asdict(resumed) == asdict(adapter.parse_transcript(child))
    assert asdict(first) == before
    assert final_offset == child.stat().st_size


def test_revert_resolves_rollout_id_and_excludes_abandoned_tail(tmp_path: Path) -> None:
    adapter, parent, child = lineage(tmp_path)
    old_rows = [json.loads(line) for line in child.read_text().splitlines()]
    cutoff_bytes = len(encode(old_rows[:2]))
    reverted = write(adapter.codex_home, CHILD, [row(7, "session_meta", meta(CHILD, tmp_path / "project",
        history_base={"thread_id": CHILD, "end_ordinal_exclusive": 7, "end_byte_offset": cutoff_bytes})),
        start(8, "reverted"), message(9, "Replacement reply.", turn="reverted"), complete(10, "reverted")], rollout=REVERT)
    # Old immutable storage can acquire a newer mtime through archival work.
    os.utime(child, ns=(2000000000000000000, 2000000000000000000))
    selected = adapter.discover_transcripts(tmp_path / "project")
    assert {source.path for source in selected.sources} == {parent, reverted}
    assert adapter.parse_transcript(CHILD).transcript_path == reverted
    messages = [item.text for turn in adapter.parse_transcript(reverted).turns for item in turn.messages]
    assert messages == ["Inherited assistant reply.", "Replacement reply."]
    # A further fork must resolve REVERT rather than select CHILD's current file.
    another = "00000000-0000-7000-8000-000000000004"
    next_path = write(adapter.codex_home, another, [row(11, "session_meta", meta(another, tmp_path / "project",
        history_base={"thread_id": REVERT, "end_ordinal_exclusive": 11, "end_byte_offset": reverted.stat().st_size}))])
    assert [turn.turn_id for turn in adapter.parse_transcript(next_path).turns] == ["parent", "local", "reverted"]


@pytest.mark.parametrize("fault", ["missing", "cycle", "byte", "ordinal", "partial", "negative"])
def test_invalid_history_fails_explicitly(tmp_path: Path, fault: str) -> None:
    adapter, parent, child = lineage(tmp_path)
    rows = [json.loads(line) for line in child.read_text().splitlines()]
    base = rows[0]["payload"]["history_base"]
    if fault == "missing":
        base["thread_id"] = REVERT
    elif fault == "cycle":
        base["thread_id"] = CHILD
    elif fault == "byte":
        base["end_byte_offset"] = parent.stat().st_size + 1
    elif fault == "ordinal":
        base["end_ordinal_exclusive"] = 4
    elif fault == "negative":
        base["end_byte_offset"] = -1
    else:
        base["end_byte_offset"] = parent.stat().st_size - 1
    child.write_bytes(encode(rows))
    with pytest.raises(RolloutHistoryError):
        adapter.parse_transcript(child)


def test_foreign_history_is_not_admitted_by_local_suffix(tmp_path: Path) -> None:
    adapter, parent, child = lineage(tmp_path)
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / ".git").mkdir()
    rows = [json.loads(line) for line in parent.read_text().splitlines()]
    rows[0]["payload"]["cwd"] = str(foreign)
    parent.write_bytes(encode(rows))
    child_rows = [json.loads(line) for line in child.read_text().splitlines()]
    child_rows[0]["payload"]["history_base"]["end_byte_offset"] = parent.stat().st_size
    child.write_bytes(encode(child_rows))
    discovery = adapter.discover_transcripts(tmp_path / "project")
    assert not discovery.sources
    assert not discovery.complete
    assert next(source for source in discovery.classifications if source.session_id == CHILD).membership_reason == "history_dependency_invalid"


def test_compressed_prefix_and_suffix_work_with_watcher_and_physical_cursor(tmp_path: Path) -> None:
    adapter, parent, child = lineage(tmp_path)
    expected = adapter.parse_transcript(child)
    watcher = TranscriptWatcher(adapter, tmp_path / "project")
    assert {session.session_id for session in watcher.observe_sessions()} == {PARENT, CHILD}
    for path in (parent, child):
        compressed = Path(str(path) + ".zst")
        compressed.write_bytes(zstandard.ZstdCompressor().compress(path.read_bytes()))
        path.unlink()
    compressed_child = Path(str(child) + ".zst")
    observed, offset, _ = adapter.parse_transcript_incrementally(compressed_child)
    assert offset == compressed_child.stat().st_size
    assert [asdict(turn) for turn in observed.turns] == [asdict(turn) for turn in expected.turns]
    assert observed.session_id == CHILD
    sessions = watcher.observe_sessions()
    assert {session.session_id for session in sessions} == {PARENT, CHILD}


def test_inode_replacement_resets_incremental_cursor(tmp_path: Path) -> None:
    adapter, _, child = lineage(tmp_path)
    first, offset, _ = adapter.parse_transcript_incrementally(child)
    replacement = child.with_suffix(".replacement")
    replacement.write_bytes(encode([row(0, "session_meta", meta(CHILD, tmp_path / "project")), start(1, "replacement"),
                                   message(2, "Replaced.", turn="replacement"), complete(3, "replacement")]))
    replacement.replace(child)
    observed, _, _ = adapter.parse_transcript_incrementally(child, previous_session=first, offset=offset)
    assert [turn.turn_id for turn in observed.turns] == ["replacement"]
