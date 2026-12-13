"""Claude Code's incremental parse, at the adapter.

A transcript handed to ``parse_transcript_incrementally`` tail by tail — tool
results landing in a later tail than their calls, a tail ending inside a line,
a second prompt — reconstructs exactly the session ``parse_transcript`` reads
from the whole file, on every field: message text, raw arguments and outputs
included, which a watcher's held session no longer carries.
"""

from __future__ import annotations

import json
from pathlib import Path

from openphysics.providers.claude_code.adapter import ClaudeCodeAdapter

_SESSION = "44444444-4444-4444-8444-444444444444"


def _envelope(kind: str, at: str, prompt: str, message: dict) -> dict:
    return {
        "type": kind,
        "message": message,
        "promptId": prompt,
        "uuid": f"{kind}-{prompt}-{at}",
        "timestamp": at,
        "sessionId": _SESSION,
    }


def _assistant(prompt: str, at: str, blocks: list[dict], *, done: bool = False) -> dict:
    message = {"model": "claude-opus-4-6", "role": "assistant", "content": blocks}
    if done:
        message["stop_reason"] = "end_turn"
    return _envelope("assistant", at, prompt, message)


def _result(prompt: str, at: str, call_id: str, content, *, error: bool = False) -> dict:
    block = {"type": "tool_result", "tool_use_id": call_id, "content": content}
    if error:
        block["is_error"] = True
    return _envelope("user", at, prompt, {"role": "user", "content": [block]})


def _lines() -> list[str]:
    rows = [
        _envelope("user", "2026-11-05T10:00:00Z", "p-1", {"role": "user", "content": "derive the integral"}),
        _assistant(
            "p-1",
            "2026-11-05T10:00:01Z",
            [
                {"type": "text", "text": "Listing the scripts first."},
                {"type": "tool_use", "id": "toolu_bash", "name": "Bash", "input": {"command": "ls scripts"}},
            ],
        ),
        _result("p-1", "2026-11-05T10:00:02Z", "toolu_bash", [{"type": "text", "text": "calc.wl\nnotes.md"}]),
        _assistant(
            "p-1",
            "2026-11-05T10:00:03Z",
            [
                {
                    "type": "tool_use",
                    "id": "toolu_wolfram",
                    "name": "mcp__openphysics__cap_mathematica_evaluate",
                    "input": {"expression": "Integrate[x^2, x]"},
                }
            ],
        ),
        _result(
            "p-1",
            "2026-11-05T10:00:04Z",
            "toolu_wolfram",
            [{"type": "text", "text": json.dumps({"output": "x^3/3", "backend": "mathematica"})}],
        ),
        _assistant(
            "p-1",
            "2026-11-05T10:00:05Z",
            [
                {
                    "type": "tool_use",
                    "id": "toolu_store",
                    "name": "mcp__openphysics__graph_store_node",
                    "input": {"label": "NODE_I", "content": "x^3/3"},
                }
            ],
        ),
        _result("p-1", "2026-11-05T10:00:06Z", "toolu_store", "label taken", error=True),
        _assistant("p-1", "2026-11-05T10:00:07Z", [{"type": "text", "text": "The integral is x^3/3."}], done=True),
        _envelope("user", "2026-11-05T10:01:00Z", "p-2", {"role": "user", "content": "and the derivative?"}),
        _assistant("p-2", "2026-11-05T10:01:01Z", [{"type": "text", "text": "It is x^2."}], done=True),
    ]
    return [json.dumps(row) + "\n" for row in rows]


def test_a_transcript_parsed_tail_by_tail_equals_its_whole_parse(tmp_path: Path) -> None:
    lines = _lines()
    whole_text = "".join(lines)
    # Tail ends: after the first call, after the second call with the next
    # line half written, after the failed write, and the end.
    cut_inside = len("".join(lines[:4])) + len(lines[4]) // 2
    cuts = [len("".join(lines[:2])), cut_inside, len("".join(lines[:7])), len(whole_text)]
    path = tmp_path / f"{_SESSION}.jsonl"
    path.write_text("", encoding="utf-8")
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / "claude-home")

    session, offset, pending = None, 0, ""
    written = 0
    for cut in cuts:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(whole_text[written:cut])
        written = cut
        session, offset, pending = adapter.parse_transcript_incrementally(
            path, previous_session=session, offset=offset, pending_text=pending
        )
        if cut == cut_inside:
            assert offset == len("".join(lines[:4]))

    whole = ClaudeCodeAdapter(claude_home=tmp_path / "claude-home").parse_transcript(path)

    assert offset == len(whole_text.encode("utf-8"))
    assert session == whole
    calls = {call.call_id: call for call in session.all_tool_calls()}
    assert json.loads(calls["toolu_bash"].arguments) == {"command": "ls scripts"}
    assert calls["toolu_bash"].output and "calc.wl" in calls["toolu_bash"].output
    assert json.loads(calls["toolu_wolfram"].output)["output"] == "x^3/3"
    assert calls["toolu_store"].output and calls["toolu_store"].is_error is True
    assert [message.text for turn in session.turns for message in turn.messages if message.text] == [
        message.text for turn in whole.turns for message in turn.messages if message.text
    ]
    assert "The integral is x^3/3." in [message.text for turn in session.turns for message in turn.messages]
    assert [turn.turn_id for turn in session.turns] == ["p-1", "p-2"]
