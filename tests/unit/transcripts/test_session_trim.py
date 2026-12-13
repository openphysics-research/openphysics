"""What a session the transcript watcher holds keeps of its parse.

The watcher trims every session a parse returns before it keeps it or hands it
on: no message text, no raw arguments, an output only on the Wolfram compute
calls passive provenance reads back, and none of Codex's second copies of a
result, whether the output stays or not. Everything else is as the parse gave
it, so the
readers of a held session — the turn log, passive provenance, the attribution
matchers — answer as they would over the parse itself.
"""

from __future__ import annotations

import copy
import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import pytest

from openphysics.providers.base import (
    ObservedSession,
    ObservedTurn,
    ToolCallObservation,
    TranscriptMessage,
    trim_held_session,
)
from openphysics.providers.claude_code.adapter import ClaudeCodeAdapter
from openphysics.providers.claude_code_paths import project_transcript_dir
from openphysics.providers.codex import CodexAdapter
from openphysics.service import BackendService
from openphysics.transcripts import TranscriptWatcher

_CLAUDE_SESSION = "77777777-7777-4777-8777-777777777777"
_CODEX_SESSION = "88888888-8888-4888-8888-888888888888"
_WOLFRAM = "mcp__openphysics__cap_mathematica_evaluate"


@pytest.fixture(autouse=True)
def _private_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The service a test builds resolves its harness homes under the test's
    own directory."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _append_jsonl(path: Path, rows: list[dict]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


# --- Claude Code -------------------------------------------------------------


def _claude_envelope(kind: str, at: str, prompt: str, message: dict) -> dict:
    return {
        "type": kind,
        "message": message,
        "promptId": prompt,
        "uuid": f"{kind}-{prompt}-{at}",
        "timestamp": at,
        "sessionId": _CLAUDE_SESSION,
    }


def _claude_prompt(prompt: str, at: str, text: str) -> dict:
    return _claude_envelope("user", at, prompt, {"role": "user", "content": text})


def _claude_assistant(prompt: str, at: str, blocks: list[dict], *, done: bool = False) -> dict:
    message = {"model": "claude-opus-4-6", "role": "assistant", "content": blocks}
    if done:
        message["stop_reason"] = "end_turn"
    return _claude_envelope("assistant", at, prompt, message)


def _claude_result(prompt: str, at: str, call_id: str, content, *, error: bool = False) -> dict:
    block = {"type": "tool_result", "tool_use_id": call_id, "content": content}
    if error:
        block["is_error"] = True
    return _claude_envelope("user", at, prompt, {"role": "user", "content": [block]})


def _claude_tails() -> list[list[dict]]:
    """One Claude Code session in three appends: a Bash call whose result
    arrives in the next tail, a Wolfram evaluation whose result arrives in the
    one after, a failed graph write, and assistant prose throughout."""
    return [
        [
            _claude_prompt("p-1", "2026-11-01T10:00:00Z", "derive the integral"),
            _claude_assistant(
                "p-1",
                "2026-11-01T10:00:01Z",
                [
                    {"type": "text", "text": "Listing the scripts first."},
                    {"type": "tool_use", "id": "toolu_bash", "name": "Bash", "input": {"command": "ls scripts"}},
                ],
            ),
        ],
        [
            _claude_result("p-1", "2026-11-01T10:00:02Z", "toolu_bash", "calc.wl\nnotes.md"),
            _claude_assistant(
                "p-1",
                "2026-11-01T10:00:03Z",
                [
                    {
                        "type": "tool_use",
                        "id": "toolu_wolfram",
                        "name": _WOLFRAM,
                        "input": {"expression": "Integrate[x^2, x]", "libraries": ["ScalarPkg`"]},
                    }
                ],
            ),
        ],
        [
            _claude_result(
                "p-1",
                "2026-11-01T10:00:04Z",
                "toolu_wolfram",
                [{"type": "text", "text": json.dumps({"output": "x^3/3", "backend": "mathematica"})}],
            ),
            _claude_assistant(
                "p-1",
                "2026-11-01T10:00:05Z",
                [
                    {
                        "type": "tool_use",
                        "id": "toolu_store",
                        "name": "mcp__openphysics__graph_store_node",
                        "input": {"label": "NODE_T", "content": "x^3/3"},
                    }
                ],
            ),
            _claude_result("p-1", "2026-11-01T10:00:06Z", "toolu_store", "label taken", error=True),
            _claude_assistant(
                "p-1",
                "2026-11-01T10:00:07Z",
                [{"type": "text", "text": "The integral is x^3/3."}],
                done=True,
            ),
        ],
    ]


def _claude_project(project_root: Path, tails: list[list[dict]]) -> tuple[ClaudeCodeAdapter, Path]:
    adapter = ClaudeCodeAdapter(claude_home=project_root.parent / "claude-home")
    transcript = project_transcript_dir(adapter.claude_paths, project_root) / f"{_CLAUDE_SESSION}.jsonl"
    _write_jsonl(transcript, [row for tail in tails for row in tail])
    return adapter, transcript


# --- Codex -------------------------------------------------------------------


def _codex_rows(project_root: Path) -> list[dict]:
    """A Codex session with a function-call Wolfram evaluation, an MCP call
    completed through ``mcp_tool_call_end`` (output and a second copy of the
    result), a failed one, a Wolfram evaluation completed the same way, and
    assistant prose."""
    stamp = "2026-11-01T11:00:00Z"

    def at(second: int) -> str:
        return f"2026-11-01T11:00:{second:02d}Z"

    def mcp_end(second: int, call_id: str, tool: str, arguments: dict, result, **extra) -> dict:
        return {
            "timestamp": at(second),
            "type": "event_msg",
            "payload": {
                "type": "mcp_tool_call_end",
                "call_id": call_id,
                "turn_id": "turn-1",
                "invocation": {"server": "openphysics", "tool": tool, "arguments": arguments},
                "duration": {"secs": 0, "nanos": 5000000},
                "result": result,
                **extra,
            },
        }

    return [
        {
            "timestamp": stamp,
            "type": "session_meta",
            "payload": {
                "id": _CODEX_SESSION,
                "timestamp": stamp,
                "cwd": str(project_root),
                "originator": "codex_vscode",
                "model": "gpt-5.4",
            },
        },
        {"timestamp": stamp, "type": "event_msg", "payload": {"type": "task_started", "turn_id": "turn-1"}},
        {
            "timestamp": at(1),
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "evaluate_wolfram",
                "namespace": "mcp__openphysics__",
                "arguments": json.dumps({"expression": "Factor[x^2 - 1]"}),
                "call_id": "call-wolfram",
            },
        },
        {
            "timestamp": at(2),
            "type": "response_item",
            "payload": {
                "type": "function_call_output",
                "call_id": "call-wolfram",
                "output": json.dumps({"output": "(x - 1) (x + 1)", "backend": "mathematica"}),
            },
        },
        mcp_end(
            3,
            "call-report",
            "comm_write_report",
            {"brief_id": "brief-1"},
            {"Ok": {"content": [{"type": "text", "text": "Saved report."}], "structuredContent": {"saved": True}}},
        ),
        mcp_end(4, "call-failed", "graph_store_node", {"label": "NODE_C"}, None, status="failed"),
        mcp_end(
            5,
            "call-cap-wolfram",
            "cap_mathematica_evaluate",
            {"expression": "D[x^3, x]"},
            {"Ok": {"content": [{"type": "text", "text": "3 x^2"}]}},
        ),
        {
            "timestamp": at(6),
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "phase": "final_answer",
                "content": [{"type": "output_text", "text": "Reported."}],
            },
        },
        {"timestamp": at(7), "type": "event_msg", "payload": {"type": "task_complete", "turn_id": "turn-1"}},
    ]


def _codex_project(project_root: Path) -> tuple[CodexAdapter, Path]:
    codex_home = project_root.parent / ".codex"
    transcript = codex_home / "sessions" / "2026" / "11" / "01" / f"rollout-{_CODEX_SESSION}.jsonl"
    _write_jsonl(transcript, _codex_rows(project_root))
    return CodexAdapter(codex_home=codex_home), transcript


# --- helpers -------------------------------------------------------------------


def _held(watcher: TranscriptWatcher, session_id: str) -> ObservedSession:
    return {session.session_id: session for session in watcher.observe_sessions()}[session_id]


def _calls(session: ObservedSession) -> dict[str, ToolCallObservation]:
    return {call.call_id: call for call in session.all_tool_calls()}


def _turns(session: ObservedSession) -> list[dict]:
    return [asdict(turn) for turn in session.turns]


# --- the rule -----------------------------------------------------------------


def test_the_trim_blanks_what_no_reader_reads_and_keeps_the_rest() -> None:
    at = datetime(2026, 11, 1, 12, tzinfo=UTC)
    metadata = {"result": {"Ok": {"content": []}}, "duration": {"secs": 1}}
    wolfram_metadata = {"result": {"Ok": {"content": []}}, "duration": {"secs": 2}}
    opencode_metadata = {"files": [{"file": "notes/a.md"}], "sessionID": "ses_1"}
    session = ObservedSession(
        session_id="s",
        provider="stub",
        transcript_path=Path("s.jsonl"),
        transcript_source_id="s",
        turns=[
            ObservedTurn(
                turn_id="t",
                messages=[TranscriptMessage(role="assistant", text="prose", timestamp=at, phase="final")],
                tool_calls=[
                    ToolCallObservation(
                        call_id="a", name="mcp__openphysics__comm_write_report", arguments='{"x": 1}',
                        parsed_arguments={"x": 1}, output="saved", timestamp=at, turn_id="t",
                        is_error=True, result_metadata=metadata,
                    ),
                    ToolCallObservation(
                        call_id="b", name=_WOLFRAM, arguments='{"expression": "1"}',
                        parsed_arguments={"expression": "1"}, output="1", result_metadata=wolfram_metadata,
                    ),
                    ToolCallObservation(
                        call_id="c", name="openphysics_cap_mathematica_run_script", arguments="{}",
                        output="ran",
                    ),
                    ToolCallObservation(
                        call_id="d", name="write", arguments="{}", output="wrote", result_metadata=opencode_metadata,
                    ),
                    ToolCallObservation(call_id="e", name="Bash", arguments="ls", output="x", result_metadata="raw"),
                    ToolCallObservation(
                        call_id="f", name="run_wolfram_script", arguments="{}", output="script ran",
                    ),
                ],
            )
        ],
    )

    assert trim_held_session(session) is session

    [turn] = session.turns
    assert [(m.role, m.text, m.timestamp, m.phase) for m in turn.messages] == [("assistant", "", at, "final")]
    calls = {call.call_id: call for call in turn.tool_calls}
    assert all(call.arguments is None for call in calls.values())
    assert {call_id: call.output for call_id, call in calls.items()} == {
        "a": None, "b": "1", "c": "ran", "d": None, "e": None, "f": "script ran",
    }
    assert calls["a"].result_metadata is metadata
    assert metadata == {"result": None, "duration": {"secs": 1}}
    assert calls["b"].result_metadata is wolfram_metadata
    assert wolfram_metadata == {"result": None, "duration": {"secs": 2}}
    assert opencode_metadata == {"files": [{"file": "notes/a.md"}], "sessionID": "ses_1"}
    assert calls["e"].result_metadata == "raw"
    assert (calls["a"].parsed_arguments, calls["a"].is_error, calls["a"].timestamp, calls["a"].turn_id) == (
        {"x": 1}, True, at, "t",
    )
    before = copy.deepcopy(session)
    assert trim_held_session(session) == before


# --- through the watcher --------------------------------------------------------


def test_a_claude_session_through_the_watcher_holds_only_what_its_readers_read(
    project_root: Path,
) -> None:
    adapter, transcript = _claude_project(project_root, _claude_tails())
    parsed = adapter.parse_transcript(transcript)

    held = _held(TranscriptWatcher(adapter, project_root), _CLAUDE_SESSION)

    assert parsed.turns[0].messages and parsed.turns[0].messages[0].text
    assert [m.text for turn in held.turns for m in turn.messages] == ["", ""]
    calls, as_parsed = _calls(held), _calls(parsed)
    assert set(calls) == {"toolu_bash", "toolu_wolfram", "toolu_store"}
    assert all(call.arguments is None for call in calls.values())
    assert calls["toolu_wolfram"].output == as_parsed["toolu_wolfram"].output
    assert json.loads(calls["toolu_wolfram"].output)["output"] == "x^3/3"
    assert calls["toolu_bash"].output is None and as_parsed["toolu_bash"].output
    assert calls["toolu_store"].output is None
    for call_id, call in calls.items():
        reference = as_parsed[call_id]
        assert (call.name, call.parsed_arguments, call.timestamp, call.turn_id, call.is_error) == (
            reference.name, reference.parsed_arguments, reference.timestamp, reference.turn_id,
            reference.is_error,
        )
    assert calls["toolu_store"].is_error is True
    assert [(m.role, m.timestamp) for m in held.turns[0].messages] == [
        (m.role, m.timestamp) for m in parsed.turns[0].messages
    ]


def test_a_codex_session_through_the_watcher_drops_the_second_copy_of_a_result(
    project_root: Path,
) -> None:
    adapter, transcript = _codex_project(project_root)
    parsed = adapter.parse_transcript(transcript)

    held = _held(TranscriptWatcher(adapter, project_root), _CODEX_SESSION)

    calls, as_parsed = _calls(held), _calls(parsed)
    assert set(calls) == {"call-wolfram", "call-report", "call-failed", "call-cap-wolfram"}
    assert [m.text for turn in held.turns for m in turn.messages] == [""]
    assert all(call.arguments is None for call in calls.values())

    report = calls["call-report"]
    assert as_parsed["call-report"].output == "Saved report."
    assert as_parsed["call-report"].result_metadata["result"]["Ok"]["structuredContent"] == {"saved": True}
    assert report.output is None
    assert report.result_metadata == {"result": None, "duration": {"secs": 0, "nanos": 5000000}}

    # A Wolfram evaluation keeps its output and not the copy beside it.
    for call_id in ("call-wolfram", "call-cap-wolfram"):
        assert calls[call_id].output == as_parsed[call_id].output is not None
    assert as_parsed["call-cap-wolfram"].result_metadata["result"]["Ok"]["content"][0]["text"] == "3 x^2"
    assert calls["call-cap-wolfram"].result_metadata == {"result": None, "duration": {"secs": 0, "nanos": 5000000}}

    for call_id, call in calls.items():
        reference = as_parsed[call_id]
        assert (call.name, call.parsed_arguments, call.timestamp, call.turn_id, call.is_error) == (
            reference.name, reference.parsed_arguments, reference.timestamp, reference.turn_id,
            reference.is_error,
        )
        keys = set(reference.result_metadata or {}) - {"result"}
        assert {key: call.result_metadata[key] for key in keys} == {
            key: reference.result_metadata[key] for key in keys
        }
    assert calls["call-failed"].is_error is True and calls["call-report"].is_error is False


def test_a_claude_session_grown_tail_by_tail_equals_the_whole_parse_trimmed(
    project_root: Path,
) -> None:
    """A tool result that lands in a later tail than its call writes onto a
    call the watcher already trimmed; the next trim takes it again, except on
    the Wolfram call, whose output stays."""
    tails = _claude_tails()
    adapter, transcript = _claude_project(project_root, tails[:1])
    watcher = TranscriptWatcher(adapter, project_root)
    watcher.poll()
    for tail in tails[1:]:
        _append_jsonl(transcript, tail)
        watcher.poll()

    grown = _held(watcher, _CLAUDE_SESSION)
    whole = trim_held_session(ClaudeCodeAdapter(claude_home=project_root.parent / "claude-home").parse_transcript(transcript))

    assert _turns(grown) == _turns(whole)
    assert _calls(grown)["toolu_wolfram"].output is not None


def test_a_codex_session_grown_tail_by_tail_equals_the_whole_parse_trimmed(
    project_root: Path,
) -> None:
    adapter, transcript = _codex_project(project_root)
    rows = _codex_rows(project_root)
    _write_jsonl(transcript, rows[:3])
    watcher = TranscriptWatcher(adapter, project_root)
    watcher.poll()
    for start, end in ((3, 4), (4, 6), (6, len(rows))):
        _append_jsonl(transcript, rows[start:end])
        watcher.poll()

    grown = _held(watcher, _CODEX_SESSION)
    whole = trim_held_session(CodexAdapter(codex_home=project_root.parent / ".codex").parse_transcript(transcript))

    assert _turns(grown) == _turns(whole)
    assert _calls(grown)["call-wolfram"].output is not None


# --- the readers ---------------------------------------------------------------


class _Holding:
    """A watcher stand-in that hands out sessions as given."""

    def __init__(self, sessions: list[ObservedSession]) -> None:
        self.sessions = sessions

    def observe_sessions(self, *_args, **_kwargs):
        return list(self.sessions)


def _admitted(session: ObservedSession, project_root: Path) -> ObservedSession:
    session.membership_status = "member"
    session.membership_reason = "test"
    session.project_root = project_root.resolve()
    return session


def test_the_turn_log_over_a_held_session_is_the_turn_log_over_its_parse(
    project_root: Path, monkeypatch
) -> None:
    claude, claude_transcript = _claude_project(project_root, _claude_tails())
    codex, codex_transcript = _codex_project(project_root)
    service = BackendService(project_root)
    service.initialize_project()
    monkeypatch.setattr(service, "sync_transcripts", lambda: None)

    for adapter, transcript, session_id in (
        (claude, claude_transcript, _CLAUDE_SESSION),
        (codex, codex_transcript, _CODEX_SESSION),
    ):
        service._transcripts = _Holding([_admitted(adapter.parse_transcript(transcript), project_root)])
        before = service.get_turn_log(session_id=session_id)
        service._transcripts = TranscriptWatcher(adapter, project_root)
        after = service.get_turn_log(session_id=session_id)

        assert before["ok"] is True and before["turns"][0]["tool_calls"]
        assert after == before


def test_passive_provenance_over_a_held_session_records_what_its_parse_records(
    project_root: Path, monkeypatch
) -> None:
    claude, claude_transcript = _claude_project(project_root, _claude_tails())
    codex, codex_transcript = _codex_project(project_root)
    service = BackendService(project_root)
    service.initialize_project()
    monkeypatch.setattr(
        service.store,
        "get_passive_provenance_targets",
        lambda **_kwargs: {"stable_count": 1, "prenode_count": 0},
    )
    recorded: list[dict] = []

    def record(**kwargs):
        recorded.append(kwargs)
        return 1

    monkeypatch.setattr(service.store, "record_passive_provenance", record)

    for adapter, transcript, session_id in (
        (claude, claude_transcript, _CLAUDE_SESSION),
        (codex, codex_transcript, _CODEX_SESSION),
    ):
        recorded.clear()
        service._record_passive_provenance([adapter.parse_transcript(transcript)])
        before = list(recorded)
        recorded.clear()
        service._record_passive_provenance([_held(TranscriptWatcher(adapter, project_root), session_id)])

        assert before and recorded == before
