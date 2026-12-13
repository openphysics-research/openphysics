"""A tick that cannot store what its poll reported hands the report back.

The cursor file holds what the store holds: a tick writes it from its poll's
cursor state once it has stored the report. A tick that fails after its poll,
or that a stop ends, writes no cursor file and hands the report back to the
watcher, whose next poll reports the same sessions again.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openphysics.providers.claude_code.adapter import ClaudeCodeAdapter
from openphysics.providers.claude_code_paths import project_transcript_dir
from openphysics.service import BackendService

_SESSION = "77777777-7777-4777-8777-777777777771"


def _turn(prompt: str, minute: int, label: str) -> list[dict]:
    def envelope(kind: str, second: int, message: dict) -> dict:
        return {
            "type": kind,
            "message": message,
            "promptId": prompt,
            "uuid": f"{kind}-{prompt}-{second}",
            "timestamp": f"2026-11-06T08:{minute:02d}:{second:02d}Z",
            "sessionId": _SESSION,
        }

    return [
        envelope("user", 0, {"role": "user", "content": f"store {label}"}),
        envelope(
            "assistant",
            1,
            {
                "model": "claude-opus-4-6",
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": f"toolu_{prompt}",
                        "name": "mcp__openphysics__graph_store_node",
                        "input": {"label": label, "content": "x"},
                    }
                ],
            },
        ),
        envelope(
            "user",
            2,
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"toolu_{prompt}", "content": "ok"}]},
        ),
        envelope(
            "assistant",
            3,
            {"model": "claude-opus-4-6", "role": "assistant", "content": [{"type": "text", "text": "Stored."}],
             "stop_reason": "end_turn"},
        ),
    ]


def _append(path: Path, rows: list[dict]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


@pytest.fixture()
def project(project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[BackendService, Path]:
    """A Claude Code project with one session, synced until it rests, and a
    second turn appended since: the next tick has something to store."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    transcript = project_transcript_dir(ClaudeCodeAdapter().claude_paths, project_root) / f"{_SESSION}.jsonl"
    transcript.parent.mkdir(parents=True)
    _append(transcript, _turn("p-1", 0, "NODE_A"))
    service = BackendService(project_root)
    service.initialize_project()
    for _ in range(4):
        if service.sync_transcripts().get("skipped"):
            break
    _append(transcript, _turn("p-2", 1, "NODE_B"))
    return service, transcript


def _turn_ids(service: BackendService) -> list[str]:
    return [row["turn_id"] for row in service.store.list_session_turns(_SESSION)]


def _cursor_file(service: BackendService) -> bytes:
    return service.paths.transcript_cursors_path.read_bytes()


def _raise_once(monkeypatch: pytest.MonkeyPatch, owner: object, name: str) -> list[int]:
    original = getattr(owner, name)
    calls: list[int] = []

    def once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError(f"{name} failed once")
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, name, once)
    return calls


def _assert_the_next_tick_stores_the_report(service: BackendService, transcript: Path, before: bytes) -> None:
    summary = service.sync_transcripts()
    assert summary["changed_sources"] == 1
    assert _turn_ids(service) == ["p-1", "p-2"]
    after = json.loads(_cursor_file(service))
    assert _cursor_file(service) != before
    assert after["sources"][str(transcript)]["offset"] == transcript.stat().st_size


def test_a_tick_whose_matcher_fails_writes_no_cursor_file_and_reports_again(
    project: tuple[BackendService, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    service, transcript = project
    service.store.store_node(
        label="NODE_B", description="B", content="x", variables_introduced=[], variables_used=[],
        assumptions=[], actor="agent",
    )
    before = _cursor_file(service)
    _raise_once(monkeypatch, ClaudeCodeAdapter, "match_change_attribution")

    with pytest.raises(RuntimeError, match="failed once"):
        service.sync_transcripts()
    assert _cursor_file(service) == before

    _assert_the_next_tick_stores_the_report(service, transcript, before)


def test_a_tick_whose_session_write_fails_writes_no_cursor_file_and_reports_again(
    project: tuple[BackendService, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    service, transcript = project
    before = _cursor_file(service)
    _raise_once(monkeypatch, service.store, "upsert_session_record")

    with pytest.raises(RuntimeError, match="failed once"):
        service.sync_transcripts()
    assert _cursor_file(service) == before
    assert _turn_ids(service) == ["p-1"]

    _assert_the_next_tick_stores_the_report(service, transcript, before)


def test_a_stop_after_the_poll_leaves_the_report_pending(
    project: tuple[BackendService, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    service, transcript = project
    before = _cursor_file(service)
    watcher = service.transcripts
    poll = watcher.poll

    def poll_then_stop():
        result = poll()
        service._stop_requested.set()
        return result

    monkeypatch.setattr(watcher, "poll", poll_then_stop)
    service.sync_transcripts()
    assert _cursor_file(service) == before
    assert _turn_ids(service) == ["p-1"]

    monkeypatch.setattr(watcher, "poll", poll)
    service._stop_requested.clear()
    result = watcher.poll()
    assert result.changed_sources == [transcript]
    assert [turn.turn_id for turn in result.sessions[0].turns] == ["p-1", "p-2"]
