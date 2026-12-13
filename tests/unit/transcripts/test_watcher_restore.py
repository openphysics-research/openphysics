"""A watcher built over another's cursors, with sources that did not change.

The unchanged-stat shortcut holds only for a source whose session the watcher
holds. A watcher started from persisted cursors holds none, so it reads each
unchanged source whole once: the session comes back for every reader, and the
read is reported to no one — no changed source, no new-call span, the same
fingerprint — since what the source holds is in the store already. A pass
the daemon's stop ends leaves the sources it did not reach for the next one,
and a restore that failed on I/O or a locked database is tried again after a
fixed interval.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest

from openphysics import transcripts as transcripts_module

from openphysics.providers.base import (
    ObservedSession,
    ProviderAdapter,
    ProviderCapabilities,
    TranscriptDiscovery,
    TranscriptSource,
)
from openphysics.providers.codex import CodexAdapter
from openphysics.providers.opencode import transcripts as opencode1
from openphysics.providers.opencode.v2.adapter import OpenCode2Adapter
from openphysics.providers.opencode_paths import OpenCodePaths
from openphysics.service import BackendService
from openphysics.transcripts import RESTORE_RETRY_SECONDS, TranscriptWatcher

from opencode_fixture import V2_CHILD, stage_v2_project, v2_insert, v2_rows

_SESSION = "99999999-9999-4999-8999-999999999999"


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _append_jsonl(path: Path, rows: list[dict]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


def _codex_turn(turn: str, call_id: str, label: str, minute: int) -> list[dict]:
    def at(second: int) -> str:
        return f"2026-11-02T09:{minute:02d}:{second:02d}Z"

    return [
        {"timestamp": at(0), "type": "event_msg", "payload": {"type": "task_started", "turn_id": turn}},
        {
            "timestamp": at(1),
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
            "timestamp": at(2),
            "type": "response_item",
            "payload": {"type": "function_call_output", "call_id": call_id, "output": "ok"},
        },
        {"timestamp": at(3), "type": "event_msg", "payload": {"type": "task_complete", "turn_id": turn}},
    ]


def _codex_project(project_root: Path) -> tuple[Path, Path]:
    codex_home = project_root.parent / ".codex"
    transcript = codex_home / "sessions" / "2026" / "11" / "02" / f"rollout-{_SESSION}.jsonl"
    header = {
        "timestamp": "2026-11-02T09:00:00Z",
        "type": "session_meta",
        "payload": {
            "id": _SESSION,
            "timestamp": "2026-11-02T09:00:00Z",
            "cwd": str(project_root),
            "originator": "codex_vscode",
            "model": "gpt-5.4",
        },
    }
    _write_jsonl(
        transcript,
        [header, *_codex_turn("turn-1", "call-1", "NODE_A", 1), *_codex_turn("turn-2", "call-2", "NODE_B", 2)],
    )
    return codex_home, transcript


def _turns(session: ObservedSession) -> list[dict]:
    return [asdict(turn) for turn in session.turns]


def _by_id(sessions: list[ObservedSession]) -> dict[str, ObservedSession]:
    return {session.session_id: session for session in sessions}


def _counting(adapter: ProviderAdapter, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The ``offset`` of every parse the adapter is asked for."""
    offsets: list[int] = []
    original = adapter.parse_transcript_incrementally

    def counted(path_or_source_id, **kwargs):
        offsets.append(kwargs.get("offset", 0))
        return original(path_or_source_id, **kwargs)

    monkeypatch.setattr(adapter, "parse_transcript_incrementally", counted)
    return offsets


# --- a file source ---------------------------------------------------------------


def test_a_restarted_watcher_restores_an_unchanged_file_source_and_reports_nothing(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    codex_home, transcript = _codex_project(project_root)
    first = TranscriptWatcher(CodexAdapter(codex_home=codex_home), project_root)
    first.poll()
    last = first.poll()
    held = _by_id(first.observe_sessions())
    state = first.export_state()

    adapter = CodexAdapter(codex_home=codex_home)
    offsets = _counting(adapter, monkeypatch)
    restarted = TranscriptWatcher(adapter, project_root, cursor_state=state)

    result = restarted.poll()
    assert (result.changed_sources, result.sessions, result.new_call_spans) == ([], [], [])
    assert result.fingerprint == last.fingerprint
    assert offsets == [0]

    restored = _by_id(restarted.observe_sessions())
    assert set(restored) == set(held) == {_SESSION}
    assert _turns(restored[_SESSION]) == _turns(held[_SESSION])
    assert [call.parsed_arguments["label"] for call in restored[_SESSION].all_tool_calls()] == [
        "NODE_A",
        "NODE_B",
    ]
    assert restarted.export_state() == state
    rested = restarted.poll()
    assert (rested.changed_sources, rested.new_call_spans) == ([], [])
    assert rested.fingerprint == last.fingerprint
    assert offsets == [0]

    # A tail appended afterwards reports its own call alone.
    _append_jsonl(transcript, _codex_turn("turn-3", "call-3", "NODE_C", 3))
    grown = restarted.poll()
    assert grown.changed_sources == [transcript]
    [(low, high)] = grown.new_call_spans
    assert low == high
    assert low.isoformat() == "2026-11-02T09:03:01+00:00"
    assert offsets[1:] == [state["sources"][str(transcript)]["offset"]]


def test_a_restore_read_first_by_the_snapshot_reaches_no_poll(
    project_root: Path,
) -> None:
    """``observe_sessions()`` may be the first reader after a restart; the read
    it makes is still reported to no poll."""
    codex_home, _ = _codex_project(project_root)
    first = TranscriptWatcher(CodexAdapter(codex_home=codex_home), project_root)
    first.poll()
    last = first.poll()

    restarted = TranscriptWatcher(
        CodexAdapter(codex_home=codex_home), project_root, cursor_state=first.export_state()
    )

    assert set(_by_id(restarted.observe_sessions())) == {_SESSION}
    result = restarted.poll()
    assert (result.changed_sources, result.sessions, result.new_call_spans) == ([], [], [])
    assert result.fingerprint == last.fingerprint


# --- a database source ------------------------------------------------------------


def _opencode_adapter(database: Path, tmp_path: Path) -> OpenCode2Adapter:
    return OpenCode2Adapter(
        opencode_paths=OpenCodePaths(
            home=tmp_path, data=tmp_path / "data", config=tmp_path / "config", database=database
        )
    )


@pytest.mark.opencode_major(2)
def test_a_restarted_watcher_restores_unchanged_database_sources_and_reports_nothing(
    tmp_path: Path,
) -> None:
    project_root, database = stage_v2_project(
        tmp_path, "native", message_filter=lambda row: not (row["session_id"] == V2_CHILD and row["seq"] > 10)
    )
    connection = sqlite3.connect(database)
    try:
        final = connection.execute(
            "SELECT seq FROM event_sequence WHERE aggregate_id = ?", (V2_CHILD,)
        ).fetchone()[0]
        connection.execute("UPDATE event_sequence SET seq = 10 WHERE aggregate_id = ?", (V2_CHILD,))
        connection.commit()
    finally:
        connection.close()
    first = TranscriptWatcher(_opencode_adapter(database, tmp_path), project_root)
    first.poll()
    last = first.poll()
    held = _by_id(first.observe_sessions())
    state = first.export_state()
    opencode1.reset_change_gate()

    restarted = TranscriptWatcher(_opencode_adapter(database, tmp_path), project_root, cursor_state=state)

    result = restarted.poll()
    assert (result.changed_sources, result.sessions, result.new_call_spans) == ([], [], [])
    assert result.fingerprint == last.fingerprint
    restored = _by_id(restarted.observe_sessions())
    assert set(restored) == set(held) and len(held) > 1
    for session_id, session in held.items():
        assert _turns(restored[session_id]) == _turns(session), session_id
    assert any(call.parsed_arguments for call in restored[V2_CHILD].all_tool_calls())
    assert restarted.export_state() == state

    # The child grows: only the calls the new rows carry are new evidence.
    connection = sqlite3.connect(database)
    try:
        for row in v2_rows(tmp_path / "v2", "native", "session_message"):
            if row["session_id"] == V2_CHILD and row["seq"] > 10:
                v2_insert(connection, "session_message", row)
        connection.execute("UPDATE event_sequence SET seq = ? WHERE aggregate_id = ?", (final, V2_CHILD))
        connection.commit()
    finally:
        connection.close()
    opencode1.reset_change_gate()

    grown = restarted.poll()
    after = _by_id(restarted.observe_sessions())[V2_CHILD]
    seen = {call.call_id for call in held[V2_CHILD].all_tool_calls()}
    fresh = [call for call in after.all_tool_calls() if call.call_id not in seen]
    assert fresh
    assert [path for path in grown.changed_sources] == [restored[V2_CHILD].transcript_path]
    stamps = [call.timestamp for call in fresh]
    expected = (min(stamps), max(stamps)) if None not in stamps else (None, None)
    assert grown.new_call_spans == [expected]


# --- the cursor state a poll reports up to -------------------------------------------


def test_a_poll_s_cursor_state_stops_where_its_report_does(project_root: Path) -> None:
    """A tail a snapshot reads after the poll is pending for the next poll:
    the poll's cursor state does not cover it, so a watcher built from that
    state reports the tail, where one built from a later export would restore
    the session and report nothing."""
    codex_home, transcript = _codex_project(project_root)
    watcher = TranscriptWatcher(CodexAdapter(codex_home=codex_home), project_root)
    reported = watcher.poll()
    at_the_poll = transcript.stat().st_size
    assert reported.cursor_state == watcher.export_state()

    _append_jsonl(transcript, _codex_turn("turn-3", "call-3", "NODE_C", 3))
    watcher.observe_sessions()
    later = watcher.export_state()

    key = str(transcript)
    assert reported.cursor_state["sources"][key]["offset"] == at_the_poll
    assert later["sources"][key]["offset"] == transcript.stat().st_size > at_the_poll

    from_the_poll = TranscriptWatcher(CodexAdapter(codex_home=codex_home), project_root, cursor_state=reported.cursor_state)
    result = from_the_poll.poll()
    assert result.changed_sources == [transcript]
    assert {call.call_id for session in result.sessions for call in session.all_tool_calls()} >= {"call-3"}

    from_later = TranscriptWatcher(CodexAdapter(codex_home=codex_home), project_root, cursor_state=later)
    silent = from_later.poll()
    assert (silent.changed_sources, silent.new_call_spans) == ([], [])


def test_a_report_handed_back_is_reported_again(project_root: Path) -> None:
    codex_home, transcript = _codex_project(project_root)
    watcher = TranscriptWatcher(CodexAdapter(codex_home=codex_home), project_root)
    watcher.poll()
    _append_jsonl(transcript, _codex_turn("turn-3", "call-3", "NODE_C", 3))
    first = watcher.poll()
    assert first.changed_sources == [transcript] and len(first.new_call_spans) == 1

    watcher.report_again(first)
    again = watcher.poll()

    assert again.changed_sources == first.changed_sources
    assert again.sessions == first.sessions
    assert again.new_call_spans == first.new_call_spans
    assert watcher.poll().changed_sources == []


def test_a_hand_back_keeps_a_newer_parse_of_the_source(project_root: Path) -> None:
    """The handed-back session is older than one a reader parsed since: the
    newer stays pending, and the handed-back spans go in front of its own."""
    codex_home, transcript = _codex_project(project_root)
    watcher = TranscriptWatcher(CodexAdapter(codex_home=codex_home), project_root)
    watcher.poll()
    _append_jsonl(transcript, _codex_turn("turn-3", "call-3", "NODE_C", 3))
    first = watcher.poll()
    [old_session] = first.sessions
    _append_jsonl(transcript, _codex_turn("turn-4", "call-4", "NODE_D", 4))
    watcher.observe_sessions()
    assert "call-4" not in {call.call_id for call in old_session.all_tool_calls()}

    watcher.report_again(first)
    again = watcher.poll()

    [session] = again.sessions
    assert "call-4" in {call.call_id for call in session.all_tool_calls()}
    assert [turn.turn_id for turn in session.turns][-1] == "turn-4"
    assert again.new_call_spans[0] == first.new_call_spans[0]
    [(low, high)] = again.new_call_spans[1:]
    assert low.isoformat() == "2026-11-02T09:04:01+00:00"


# --- a read that fails ------------------------------------------------------------


class _FileSourceAdapter(ProviderAdapter):
    """File sources whose parse the test can make raise — ``fail`` an
    exception to raise, or true for a parser's own error; parses counted, and
    ``on_parse`` called with the path of each."""

    provider_name = "stub"

    def __init__(self, root: Path, path: Path, *more: Path) -> None:
        self.root = root.resolve()
        self.path = path
        self.paths = [path, *more]
        self.fail: object = False
        self.parses = 0
        self.on_parse = None

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(skills="exact", native_delegation="exact", transcript_observation="exact")

    def discover_transcripts(self, project_root: Path | None = None) -> TranscriptDiscovery:
        return TranscriptDiscovery(
            sources=[
                TranscriptSource(
                    provider=self.provider_name,
                    source_id=self._session_id(path),
                    path=path,
                    session_id=self._session_id(path),
                    project_root=self.root,
                    membership_status="member",
                    membership_reason="test",
                )
                for path in self.paths
            ]
        )

    def _session_id(self, path: Path) -> str:
        return "s1" if path == self.path else path.stem

    def parse_transcript(self, path_or_source_id):  # pragma: no cover - not used
        raise AssertionError("the watcher parses incrementally")

    def parse_transcript_incrementally(self, path_or_source_id, *, previous_session=None, offset=0, pending_text=""):
        self.parses += 1
        path = Path(path_or_source_id)
        if self.on_parse is not None:
            self.on_parse(path)
        if isinstance(self.fail, BaseException):
            raise self.fail
        if self.fail:
            raise ValueError("a record this parser cannot read")
        session_id = self._session_id(path)
        session = ObservedSession(
            session_id=session_id, provider=self.provider_name, transcript_path=path, transcript_source_id=session_id
        )
        return session, path.stat().st_size, ""

    def readiness_checks(self, project_root):
        return []

    def setup_actions(self):
        return []

    def run_setup_action(self, action_id, project_root):  # pragma: no cover
        raise NotImplementedError

    def match_change_attribution(self, change_rows, observed_sessions, *, should_stop=None):
        return []


class _RecordingLogger:
    def __init__(self) -> None:
        self.events: list[str] = []

    def degraded(self, level, component, event, message, *, context=None, dedupe_key=None, profile="diagnostic"):
        self.events.append(event)
        return True

    def recovered(self, component, event, message, *, context=None, dedupe_key=None, profile="diagnostic"):
        return True

    def error(self, component, event, message, *, context=None, profile="diagnostic"):
        self.events.append(event)
        return True

    def info(self, component, event, message, *, context=None, profile="diagnostic"):
        return True


def test_a_restore_that_fails_is_made_once_and_again_after_the_file_changes(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    path = root.parent / "s1.jsonl"
    path.write_text("{}\n", encoding="utf-8")
    first = TranscriptWatcher(_FileSourceAdapter(root, path), root)
    first.poll()

    adapter = _FileSourceAdapter(root, path)
    adapter.fail = True
    logger = _RecordingLogger()
    restarted = TranscriptWatcher(adapter, root, cursor_state=first.export_state(), logger=logger)

    assert restarted.poll().sessions == []
    assert restarted.observe_sessions() == []
    restarted.poll()
    assert adapter.parses == 1
    assert logger.events.count("transcript_parse_failed") == 1

    # The file changes: it is read again, and once it parses, it is new
    # evidence like any source that changed since its cursor.
    with path.open("a", encoding="utf-8") as handle:
        handle.write("{}\n")
    adapter.fail = False
    result = restarted.poll()
    assert adapter.parses == 2
    assert [session.session_id for session in result.sessions] == ["s1"]


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The watcher's monotonic clock, set by the test."""
    now = [1000.0]
    monkeypatch.setattr(transcripts_module, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


@pytest.mark.parametrize(
    "error",
    [OSError(24, "Too many open files"), sqlite3.OperationalError("database is locked")],
    ids=["an I/O error", "a locked database"],
)
def test_a_restore_that_fails_on_io_is_tried_again_once_the_interval_has_passed(
    tmp_path: Path, clock: list[float], error: Exception
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    path = root.parent / "s1.jsonl"
    path.write_text("{}\n", encoding="utf-8")
    first = TranscriptWatcher(_FileSourceAdapter(root, path), root)
    first.poll()
    last = first.poll()

    adapter = _FileSourceAdapter(root, path)
    adapter.fail = error
    logger = _RecordingLogger()
    restarted = TranscriptWatcher(adapter, root, cursor_state=first.export_state(), logger=logger)
    assert restarted.observe_sessions() == []
    adapter.fail = False

    for _ in range(3):
        assert restarted.poll().sessions == []
        assert restarted.observe_sessions() == []
    clock[0] += RESTORE_RETRY_SECONDS - 1
    assert restarted.observe_sessions() == []
    assert adapter.parses == 1

    clock[0] += 1
    result = restarted.poll()
    assert (result.changed_sources, result.sessions, result.new_call_spans) == ([], [], [])
    assert result.fingerprint == last.fingerprint
    assert [session.session_id for session in restarted.observe_sessions()] == ["s1"]
    assert adapter.parses == 2
    assert logger.events.count("transcript_parse_failed") == 1


def test_a_restore_a_parser_refuses_waits_for_the_stat_past_the_interval(
    tmp_path: Path, clock: list[float]
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    path = root.parent / "s1.jsonl"
    path.write_text("{}\n", encoding="utf-8")
    first = TranscriptWatcher(_FileSourceAdapter(root, path), root)
    first.poll()

    adapter = _FileSourceAdapter(root, path)
    adapter.fail = True
    restarted = TranscriptWatcher(adapter, root, cursor_state=first.export_state(), logger=_RecordingLogger())
    restarted.poll()
    adapter.fail = False

    clock[0] += 10 * RESTORE_RETRY_SECONDS
    assert restarted.poll().sessions == []
    assert restarted.observe_sessions() == []
    assert adapter.parses == 1


# --- a stop ---------------------------------------------------------------------


def test_a_stop_during_a_restore_leaves_the_sources_it_did_not_reach_for_the_next_pass(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    paths = [root.parent / f"s{index}.jsonl" for index in range(1, 5)]
    for path in paths:
        path.write_text("{}\n", encoding="utf-8")
    first = TranscriptWatcher(_FileSourceAdapter(root, *paths), root)
    first.poll()
    last = first.poll()
    state = first.export_state()

    adapter = _FileSourceAdapter(root, *paths)
    stop = [False]
    read: list[Path] = []

    def reading(path: Path) -> None:
        read.append(path)
        stop[0] = True

    adapter.on_parse = reading
    restarted = TranscriptWatcher(adapter, root, cursor_state=state, should_stop=lambda: stop[0])

    stopped = restarted.poll()
    assert read == paths[:1]
    assert (stopped.changed_sources, stopped.sessions, stopped.new_call_spans) == ([], [], [])
    assert [session.session_id for session in restarted.observe_sessions()] == ["s1"]
    assert restarted.export_state() == state

    stop[0] = False
    adapter.on_parse = read.append
    result = restarted.poll()
    assert read == paths
    assert (result.changed_sources, result.sessions, result.new_call_spans) == ([], [], [])
    assert result.fingerprint == last.fingerprint
    assert [session.session_id for session in restarted.observe_sessions()] == ["s1", "s2", "s3", "s4"]
    assert restarted.export_state() == state


# --- through the service ----------------------------------------------------------


def test_the_service_observes_a_quiet_session_after_a_restart(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A persisted cursor restores the quiet session and its recorded turns."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    codex_home, transcript = _codex_project(project_root)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    service = BackendService(project_root)
    service.initialize_project()
    service.update_provider_setting("codex")
    service.sync_transcripts()
    cursor = service.paths.load_transcript_cursors()["sources"][str(transcript)]
    assert cursor["session_id"] == _SESSION
    assert cursor["offset"] == transcript.stat().st_size

    restarted = BackendService(project_root)

    assert type(restarted.provider) is CodexAdapter
    assert set(_by_id(restarted.transcripts.observe_sessions())) == {_SESSION}
    status = restarted.get_turn_status(session_id=_SESSION)
    assert status["ok"] is True and status["total_turns"] == 2
    log = restarted.get_turn_log(session_id=_SESSION)
    assert [call["arguments"]["label"] for turn in log["turns"] for call in turn["tool_calls"]] == [
        "NODE_A",
        "NODE_B",
    ]
