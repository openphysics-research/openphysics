"""While transcript reading is switched off, nothing reads a transcript.

``integration.transcript_reading`` is the user's consent to OpenPhysics reading
their provider's session transcripts. With it off, no reader of the service and
no view of the watcher discovers, stats or parses a source — also where the
watcher holds sessions read while it was on, and in a restarted service whose
persisted cursors would otherwise restore every quiet session. The two turn
readers say why they have nothing to show. Switched on again, the sessions are
served as before, and a session read before the switch is not reported again.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any, Callable

import pytest

from openphysics.providers.claude_code.adapter import ClaudeCodeAdapter
from openphysics.providers.claude_code_paths import project_transcript_dir
from openphysics.service import BackendService

_SESSION = "66666666-6666-4666-8666-666666666666"

_OFF_MESSAGE = (
    'Transcript reading is switched off for this project ("Read provider transcripts" '
    "in Settings), so there are no turns to show."
)


def _claude_rows() -> list[dict]:
    def envelope(kind: str, at: str, message: dict) -> dict:
        return {
            "type": kind,
            "message": message,
            "promptId": "p-1",
            "uuid": f"{kind}-{at}",
            "timestamp": at,
            "sessionId": _SESSION,
        }

    return [
        envelope("user", "2026-11-04T08:00:00Z", {"role": "user", "content": "store a node"}),
        envelope(
            "assistant",
            "2026-11-04T08:00:01Z",
            {
                "model": "claude-opus-4-6",
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "toolu_store",
                        "name": "mcp__openphysics__graph_store_node",
                        "input": {"label": "NODE_R", "content": "r"},
                    }
                ],
            },
        ),
        envelope(
            "user",
            "2026-11-04T08:00:02Z",
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_store", "content": "ok"}]},
        ),
        envelope(
            "assistant",
            "2026-11-04T08:00:03Z",
            {
                "model": "claude-opus-4-6",
                "role": "assistant",
                "content": [{"type": "text", "text": "Stored."}],
                "stop_reason": "end_turn",
            },
        ),
    ]


@pytest.fixture()
def reads(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    """Every discovery, stat and parse any Claude Code adapter is asked for."""
    seen: Counter[str] = Counter()
    for name in (
        "discover_transcripts",
        "transcript_source_stat",
        "transcript_source_stats",
        "parse_transcript_incrementally",
    ):
        original = getattr(ClaudeCodeAdapter, name)

        def counted(self, *args, _name=name, _original=original, **kwargs):
            seen[_name] += 1
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(ClaudeCodeAdapter, name, counted)
    return seen


@pytest.fixture()
def service(project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> BackendService:
    """A Claude Code project with one quiet session, synced once with reading
    on, so its cursor is persisted."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    transcript = project_transcript_dir(ClaudeCodeAdapter().claude_paths, project_root) / f"{_SESSION}.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("".join(json.dumps(row) + "\n" for row in _claude_rows()), encoding="utf-8")
    service = BackendService(project_root)
    service.initialize_project()
    service.sync_transcripts()
    assert str(transcript) in service.paths.load_transcript_cursors()["sources"]
    assert [session.session_id for session in service.transcripts.observe_sessions()] == [_SESSION]
    return service


def _set_reading(service: BackendService, enabled: bool) -> None:
    service.paths.update_config(
        lambda config: {
            **config,
            "integration": {**(config.get("integration") or {}), "transcript_reading": enabled},
        }
    )


_REPORT_ROWS = [
    {
        "id": "report-1",
        "payload": {"_attribution_layer": "1", "_subagent_session_id": _SESSION},
        "subagent_session_id": _SESSION,
        "brief_id": "brief-1",
        "tool_id": "comm.write_report",
    }
]

_READERS: dict[str, Callable[[BackendService], Any]] = {
    "sync_transcripts": lambda s: s.sync_transcripts(),
    "list_session_turns": lambda s: s.list_session_turns(_SESSION),
    "list_session_delegations": lambda s: s.list_session_delegations(_SESSION),
    "get_turn_status": lambda s: s.get_turn_status(),
    "get_turn_log": lambda s: s.get_turn_log(),
    "recent_sessions": lambda s: s._subscription_recent_sessions(),
    "recent_delegation_events": lambda s: s._subscription_recent_delegation_events(),
    "the watcher's poll": lambda s: s.transcripts.poll(),
    "the watcher's observe_sessions": lambda s: s.transcripts.observe_sessions(),
    "the watcher's check_attribution_assumptions": lambda s: s.transcripts.check_attribution_assumptions(
        _REPORT_ROWS
    ),
}


def _assert_nothing_is_read(service: BackendService, reads: Counter[str]) -> None:
    reads.clear()
    for name, reader in _READERS.items():
        reader(service)
        assert reads == Counter(), name
    assert service.transcripts.poll().changed_sources == []
    assert service.transcripts.observe_sessions() == []
    for answer in (service.get_turn_status(session_id=_SESSION), service.get_turn_log(session_id=_SESSION)):
        assert answer == {"ok": False, "errors": [{"message": _OFF_MESSAGE}]}


def _assert_served(service: BackendService) -> None:
    assert [session.session_id for session in service.transcripts.observe_sessions()] == [_SESSION]
    status = service.get_turn_status(session_id=_SESSION)
    assert status["ok"] is True and status["total_turns"] == 1
    log = service.get_turn_log(session_id=_SESSION)
    assert [call["arguments"]["label"] for turn in log["turns"] for call in turn["tool_calls"]] == ["NODE_R"]


def test_a_watcher_holding_sessions_reads_and_serves_nothing_while_reading_is_off(
    service: BackendService, reads: Counter[str]
) -> None:
    _set_reading(service, False)

    _assert_nothing_is_read(service, reads)

    _set_reading(service, True)
    result = service.transcripts.poll()
    assert (result.changed_sources, result.new_call_spans) == ([], [])
    _assert_served(service)


def test_the_watchers_peek_answers_nothing_while_reading_is_off(
    service: BackendService, project_root: Path
) -> None:
    """A session a read moved since the last poll is pending; with reading off
    the peek answers none of it, and the session is still pending once reading
    is on again."""
    transcript = project_transcript_dir(ClaudeCodeAdapter().claude_paths, project_root) / f"{_SESSION}.jsonl"
    second_turn = [
        {"type": "user", "message": {"role": "user", "content": "and another"}, "promptId": "p-2",
         "uuid": "user-p-2", "timestamp": "2026-11-04T08:01:00Z", "sessionId": _SESSION},
        {"type": "assistant",
         "message": {"model": "claude-opus-4-6", "role": "assistant",
                     "content": [{"type": "text", "text": "Done."}], "stop_reason": "end_turn"},
         "promptId": "p-2", "uuid": "assistant-p-2", "timestamp": "2026-11-04T08:01:01Z", "sessionId": _SESSION},
    ]
    with transcript.open("a", encoding="utf-8") as handle:
        handle.write("".join(json.dumps(row) + "\n" for row in second_turn))
    service.transcripts.observe_sessions()
    assert [session.session_id for session in service.transcripts.pending_sessions()] == [_SESSION]

    _set_reading(service, False)
    assert service.transcripts.pending_sessions() == []

    _set_reading(service, True)
    assert [session.session_id for session in service.transcripts.pending_sessions()] == [_SESSION]


def test_a_restarted_service_over_persisted_cursors_reads_nothing_while_reading_is_off(
    service: BackendService, project_root: Path, reads: Counter[str]
) -> None:
    _set_reading(service, False)
    restarted = BackendService(project_root)

    _assert_nothing_is_read(restarted, reads)

    _set_reading(restarted, True)
    result = restarted.transcripts.poll()
    assert (result.changed_sources, result.new_call_spans) == ([], [])
    assert reads["parse_transcript_incrementally"] == 1
    _assert_served(restarted)
