"""Turn boundaries from current and legacy Claude Code JSONL envelopes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openphysics.providers.claude_code import ClaudeCodeAdapter


def _row(kind: str, second: int, **fields: object) -> dict:
    return {
        "type": kind,
        "sessionId": "session",
        "timestamp": f"2026-10-18T10:00:{second:02d}Z",
        **fields,
    }


def _prompt(prompt_id: str, second: int) -> dict:
    return _row("user", second, promptId=prompt_id,
                message={"role": "user", "content": "Read and write the fixture."})


def _assistant(content: list[dict], reason: str | None, second: int) -> dict:
    return _row("assistant", second, message={
        "role": "assistant", "model": "claude-sonnet-5-5",
        "content": content, "stop_reason": reason,
    })


@pytest.mark.parametrize("result_prompt_id", [None, "prompt", "tool-envelope-id"])
def test_tool_results_do_not_close_the_prompt_turn(
    tmp_path: Path, result_prompt_id: str | None,
) -> None:
    """Poll after every record: neither tool results nor EOF imply completion.

    Older results omit promptId; current 2.1.296/2.1.301 results repeat it.
    Even a result with a distinct envelope ID is still a tool result.
    """
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    path = tmp_path / "session.jsonl"
    rows = [_prompt("prompt", 0)]
    for call_id, name, second in [("read", "Read", 1), ("write", "Write", 3)]:
        rows.append(_assistant([
            {"type": "tool_use", "id": call_id, "name": name,
             "input": {"file_path": "/tmp/fixture.txt"}},
        ], "tool_use", second))
        result = _row("user", second + 1, message={"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": call_id, "content": f"{name} ok"},
        ]})
        if result_prompt_id is not None:
            result["promptId"] = result_prompt_id
        rows.append(result)
    # Presentation text can precede further work. It also does not close a turn.
    rows.append(_assistant([{"type": "text", "text": "Checking the result."}], None, 5))
    rows.append(_assistant([{"type": "text", "text": "Hello."}], "end_turn", 6))

    session = None
    offset = 0
    for index, row in enumerate(rows):
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")
        session, offset, _ = adapter.parse_transcript_incrementally(
            path, previous_session=session, offset=offset,
        )
        assert session == adapter.parse_transcript(path)
        assert len(session.turns) == 1
        turn = session.turns[0]
        assert turn.turn_id == "prompt"
        final = index == len(rows) - 1
        assert turn.status == ("completed" if final else "in_progress")
        assert (turn.completed_at is not None) == final

    assert [(call.name, call.output) for call in session.all_tool_calls()] == [
        ("Read", "Read ok"), ("Write", "Write ok"),
    ]
    assert [message.text for message in session.turns[0].messages] == [
        "Checking the result.", "Hello.",
    ]
    assert session.turns[0].completed_at.isoformat() == "2026-10-18T10:00:06+00:00"


def test_waiting_retry_and_new_prompt_have_distinct_boundaries(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    path = tmp_path / "session.jsonl"
    rows = [_prompt("first", 0), _row(
        "system", 1, subtype="api_error", retryAttempt=1, retryInMs=1000,
    )]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    session, offset, _ = adapter.parse_transcript_incrementally(path)
    assert session.turns[0].status == "in_progress"
    assert session.turns[0].completed_at is None

    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(_prompt("second", 2)) + "\n")
    session, _, _ = adapter.parse_transcript_incrementally(
        path, previous_session=session, offset=offset,
    )
    assert session == adapter.parse_transcript(path)
    assert [(turn.turn_id, turn.status) for turn in session.turns] == [
        ("first", "completed"), ("second", "in_progress"),
    ]
