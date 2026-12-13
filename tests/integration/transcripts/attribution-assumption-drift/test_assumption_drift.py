"""Attribution-assumption-drift watch.

Synthesised transcript that contradicts the report row's
``_attribution_layer`` triggers a daemon-log diagnostic without
overwriting the committed report row, per ``portability.md``
§"Assumption-drift watch".
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

from openphysics.providers.base import (
    ObservedSession,
    ObservedTurn,
    ProviderAdapter,
    ProviderCapabilities,
    ToolCallObservation,
    TranscriptSource,
    TranscriptDiscovery,
)
from openphysics.providers.codex import CodexAdapter
from openphysics.service import BackendService
from openphysics.transcripts import TranscriptWatcher


class _StubAdapter(ProviderAdapter):
    provider_name = "stub"

    def __init__(self, sessions: list[ObservedSession]) -> None:
        self._sessions = sessions

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            skills="exact",
            native_delegation="exact",
            transcript_observation="exact",
        )

    def discover_transcripts(self, project_root: Path | None = None) -> TranscriptDiscovery:
        if project_root is None:
            return TranscriptDiscovery(complete=False)
        return TranscriptDiscovery(sources=[
            TranscriptSource(
                provider=self.provider_name,
                source_id=s.session_id,
                path=s.transcript_path,
                session_id=s.session_id,
                project_root=project_root.resolve(),
                membership_status="member",
                membership_reason="test_fixture",
            )
            for s in self._sessions
        ])

    def parse_transcript(self, path_or_source_id) -> ObservedSession:
        for s in self._sessions:
            if s.session_id == str(path_or_source_id) or str(s.transcript_path) == str(path_or_source_id):
                return s
        raise FileNotFoundError(path_or_source_id)

    def readiness_checks(self, project_root):
        return []

    def setup_actions(self):
        return []

    def run_setup_action(self, action_id, project_root):
        raise NotImplementedError

    def match_change_attribution(self, change_rows, observed_sessions):
        return []


def _brief_get_call(brief_id: str) -> ToolCallObservation:
    return ToolCallObservation(
        call_id=f"brief-get-{brief_id}",
        name="mcp__openphysics__comm_get_brief",
        arguments=f'{{"brief_id": "{brief_id}"}}',
        parsed_arguments={"brief_id": brief_id},
        turn_id=f"turn-{brief_id}",
    )


def _session(subagent_id: str, brief_id: str, tmp_path: Path) -> ObservedSession:
    call = _brief_get_call(brief_id)
    turn = ObservedTurn(turn_id=f"turn-{subagent_id}", tool_calls=[call])
    return ObservedSession(
        session_id=subagent_id,
        provider="stub",
        transcript_path=tmp_path / f"{subagent_id}.jsonl",
        transcript_source_id=subagent_id,
        session_kind="subagent",
        turns=[turn],
    )


def test_legacy_slot_without_timestamps_defers_to_ok(tmp_path: Path) -> None:
    """Two distinct subagents observed the same brief_id but tool calls
    carry no timestamps → the watcher cannot prove temporal overlap and
    must NOT fabricate drift. Sequential brief reuse is allowed for
    legacy-slot harnesses per portability.md, so without temporal
    evidence the safest behavior is ``ok``.

    The actual-drift case is exercised by
    test_legacy_slot_temporal_overlap_flags_drift below.
    """
    sub_a = _session("agent-A", "brief-1", tmp_path)
    sub_b = _session("agent-B", "brief-1", tmp_path)
    adapter = _StubAdapter([sub_a, sub_b])
    watcher = TranscriptWatcher(adapter, tmp_path, logger=MagicMock())

    rows = [
        {
            "id": "report-1",
            "payload": {"_attribution_layer": "legacy", "brief_id": "brief-1"},
            "brief_id": "brief-1",
            "tool_id": "comm.write_report",
        },
    ]
    findings = watcher.check_attribution_assumptions(rows, observed_sessions=[sub_a, sub_b])
    assert len(findings) == 1
    assert findings[0].status == "ok"


def test_drift_finding_never_overwrites_committed_report(
    project_root: Path, monkeypatch
) -> None:
    """Two legacy-slot subagents fire temporally-overlapping
    ``comm.get_brief`` → ``comm.write_report`` spans on the same brief, so
    the watcher produces a ``status="drift"`` finding. Driven through
    ``service.sync_transcripts()``, the watcher records its diagnostic
    out-of-band and leaves the committed report row's stored payload
    byte-identical: it emits findings, it never overwrites committed
    report state (``portability.md`` §"Assumption-drift watch").
    """
    codex_home = project_root.parent / ".codex-no-overwrite"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    sessions_dir = codex_home / "sessions" / "2026" / "05" / "26"

    def _span_rows(session_id: str, get_ts: str, write_ts: str) -> list[dict]:
        """Codex transcript firing a comm.get_brief → comm.write_report span."""
        return [
            {
                "timestamp": get_ts,
                "type": "session_meta",
                "payload": {
                    "id": session_id,
                    "timestamp": get_ts,
                        "cwd": str(project_root),
                    "originator": "codex_vscode",
                    "model": "gpt-5.4",
                },
            },
            {
                "timestamp": get_ts,
                "type": "event_msg",
                "payload": {"type": "task_started", "turn_id": f"turn-{session_id}"},
            },
            {
                "timestamp": get_ts,
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "comm_get_brief",
                    "namespace": "mcp__openphysics__",
                    "arguments": json.dumps({"brief_id": "brief-X"}),
                    "call_id": f"brief-get-{session_id}",
                },
            },
            {
                "timestamp": write_ts,
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "comm_write_report",
                    "namespace": "mcp__openphysics__",
                    "arguments": json.dumps({"brief_id": "brief-X"}),
                    "call_id": f"report-{session_id}",
                },
            },
            {
                "timestamp": write_ts,
                "type": "event_msg",
                "payload": {"type": "task_complete", "turn_id": f"turn-{session_id}"},
            },
        ]

    # Spans overlap in time: A=[18:00:00, 18:00:10], B=[18:00:05, 18:00:15].
    _write_jsonl(
        sessions_dir / "rollout-agent-A.jsonl",
        _span_rows("agent-A", "2026-05-26T18:00:00Z", "2026-05-26T18:00:10Z"),
    )
    _write_jsonl(
        sessions_dir / "rollout-agent-B.jsonl",
        _span_rows("agent-B", "2026-05-26T18:00:05Z", "2026-05-26T18:00:15Z"),
    )

    service = BackendService(project_root)
    service.initialize_project()
    adapter = CodexAdapter(codex_home=codex_home)
    service._provider = adapter
    service._transcripts = TranscriptWatcher(adapter, project_root, logger=service.logger)

    committed_payload = {
        "summary": "round 1 deliverables",
        "success_criteria": [],
        "failure_modes": [],
        "open_questions": [],
        "brief_id": "brief-X",
        "_attribution_layer": "legacy",
    }
    report_row = service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=None,
        round=1,
        payload=committed_payload,
    )
    report_id = report_row["id"]

    summary = service.sync_transcripts()
    # The temporally-overlapping legacy span pair must surface as drift.
    assert summary["attribution_drift_findings"]["drift"] >= 1

    # Contract: the committed report row's STORED payload is never
    # overwritten by the watcher — read it back byte-for-byte.
    after = service.store.get_communication(report_id)
    assert after["payload"] == committed_payload


def test_legacy_slot_sequential_brief_reuse_does_not_flag_drift(
    tmp_path: Path,
) -> None:
    """Regression: a strictly-sequential, id-less legacy-slot harness is
    allowed to reuse the same brief in a later session per
    portability.md. Two sessions whose comm.get_brief → comm.write_report spans
    do NOT overlap in time are legitimate sequential reuse, not drift.

    Previously the watcher counted distinct sessions with a matching
    comm.get_brief and would flag drift on ANY reuse — even sequential.
    """
    from datetime import UTC, datetime

    early = datetime(2026, 5, 26, 18, 0, 0, tzinfo=UTC)
    early_end = datetime(2026, 5, 26, 18, 5, 0, tzinfo=UTC)
    later = datetime(2026, 5, 26, 19, 0, 0, tzinfo=UTC)
    later_end = datetime(2026, 5, 26, 19, 5, 0, tzinfo=UTC)

    def session(sid: str, start, end):
        calls = [
            ToolCallObservation(
                call_id=f"bg-{sid}",
                name="mcp__openphysics__comm_get_brief",
                arguments='{"brief_id": "brief-X"}',
                parsed_arguments={"brief_id": "brief-X"},
                turn_id=f"t-{sid}",
                timestamp=start,
            ),
            ToolCallObservation(
                call_id=f"rw-{sid}",
                name="mcp__openphysics__comm_write_report",
                arguments='{"brief_id": "brief-X"}',
                parsed_arguments={"brief_id": "brief-X"},
                turn_id=f"t-{sid}",
                timestamp=end,
            ),
        ]
        return ObservedSession(
            session_id=sid,
            provider="stub",
            transcript_path=tmp_path / f"{sid}.jsonl",
            transcript_source_id=sid,
            session_kind="subagent",
            turns=[ObservedTurn(turn_id=f"t-{sid}", tool_calls=calls)],
        )

    s1 = session("sess-1", early, early_end)
    s2 = session("sess-2", later, later_end)
    adapter = _StubAdapter([s1, s2])
    watcher = TranscriptWatcher(adapter, tmp_path, logger=MagicMock())

    row = {
        "id": "report-reuse",
        "payload": {"_attribution_layer": "legacy", "brief_id": "brief-X"},
        "brief_id": "brief-X",
    }
    findings = watcher.check_attribution_assumptions(
        [row], observed_sessions=[s1, s2]
    )
    assert len(findings) == 1
    assert findings[0].status == "ok", (
        f"Sequential brief reuse must not be flagged as drift; got "
        f"{findings[0].status} with diagnostic: {findings[0].diagnostic}"
    )


def test_legacy_slot_temporal_overlap_flags_drift(tmp_path: Path) -> None:
    """Regression: when two sessions' comm.get_brief → comm.write_report spans
    overlap in time on the same brief, that's true parallel dispatch —
    the legacy-slot assumption is violated and the watcher must flag.
    """
    from datetime import UTC, datetime

    a_start = datetime(2026, 5, 26, 18, 0, 0, tzinfo=UTC)
    a_end = datetime(2026, 5, 26, 18, 10, 0, tzinfo=UTC)
    b_start = datetime(2026, 5, 26, 18, 5, 0, tzinfo=UTC)  # inside a's span
    b_end = datetime(2026, 5, 26, 18, 15, 0, tzinfo=UTC)

    def session(sid: str, start, end):
        calls = [
            ToolCallObservation(
                call_id=f"bg-{sid}",
                name="mcp__openphysics__comm_get_brief",
                arguments='{"brief_id": "brief-Y"}',
                parsed_arguments={"brief_id": "brief-Y"},
                turn_id=f"t-{sid}",
                timestamp=start,
            ),
            ToolCallObservation(
                call_id=f"rw-{sid}",
                name="mcp__openphysics__comm_write_report",
                arguments='{"brief_id": "brief-Y"}',
                parsed_arguments={"brief_id": "brief-Y"},
                turn_id=f"t-{sid}",
                timestamp=end,
            ),
        ]
        return ObservedSession(
            session_id=sid,
            provider="stub",
            transcript_path=tmp_path / f"{sid}.jsonl",
            transcript_source_id=sid,
            session_kind="subagent",
            turns=[ObservedTurn(turn_id=f"t-{sid}", tool_calls=calls)],
        )

    s_a = session("sess-A", a_start, a_end)
    s_b = session("sess-B", b_start, b_end)
    adapter = _StubAdapter([s_a, s_b])
    watcher = TranscriptWatcher(adapter, tmp_path, logger=MagicMock())

    row = {
        "id": "report-overlap",
        "payload": {"_attribution_layer": "legacy", "brief_id": "brief-Y"},
        "brief_id": "brief-Y",
    }
    findings = watcher.check_attribution_assumptions(
        [row], observed_sessions=[s_a, s_b]
    )
    assert len(findings) == 1
    assert findings[0].status == "drift"
    assert findings[0].diagnostic is not None
    assert "overlapping" in findings[0].diagnostic.lower()


def test_unstamped_row_is_skipped(tmp_path: Path) -> None:
    """Report rows without an ``_attribution_layer`` (unstamped) are
    silently skipped; the watcher only verifies what the report writer stamped.
    """
    adapter = _StubAdapter([])
    watcher = TranscriptWatcher(adapter, tmp_path, logger=MagicMock())
    rows = [
        {
            "id": "report-legacy-data",
            "payload": {"summary": "no attribution layer present"},
        },
    ]
    findings = watcher.check_attribution_assumptions(rows, observed_sessions=[])
    assert findings == []


# ────────────────────────────────────────────────────────────────────
# End-to-end: service.sync_transcripts() exercises the watcher path
# against a real store + project logger. This pins the
# success-checklist contract: a synthesised contradicting transcript
# triggers a daemon-log diagnostic AND the committed report row is
# untouched AND the *_from_transcript column is populated.
# ────────────────────────────────────────────────────────────────────


def _codex_brief_get_rows(
    *, session_id: str, brief_id: str, timestamp: str, cwd: str
) -> list[dict]:
    """Synthetic Codex transcript with a single ``comm.get_brief`` call."""
    return [
        {
            "timestamp": timestamp,
            "type": "session_meta",
            "payload": {
                "id": session_id,
                "timestamp": timestamp,
                "cwd": cwd,
                "originator": "codex_vscode",
                "model": "gpt-5.4",
            },
        },
        {
            "timestamp": timestamp,
            "type": "event_msg",
            "payload": {"type": "task_started", "turn_id": f"turn-{session_id}"},
        },
        {
            "timestamp": timestamp,
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "comm_get_brief",
                "namespace": "mcp__openphysics__",
                "arguments": json.dumps({"brief_id": brief_id}),
                "call_id": f"brief-get-{session_id}",
            },
        },
        {
            "timestamp": timestamp,
            "type": "response_item",
            "payload": {
                "type": "function_call_output",
                "call_id": f"brief-get-{session_id}",
                "output": "ok",
            },
        },
        {
            "timestamp": timestamp,
            "type": "event_msg",
            "payload": {"type": "task_complete", "turn_id": f"turn-{session_id}"},
        },
    ]


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
    )


def test_end_to_end_legacy_slot_drift_via_sync_transcripts(
    project_root: Path, monkeypatch
) -> None:
    """Synthesised legacy-slot overlap → service.sync_transcripts emits a
    daemon-log diagnostic, persists the watcher finding to
    ``agent_sessions.attribution_drift_diagnostic``, and leaves the
    committed report row's payload byte-identical.
    """
    codex_home = project_root.parent / ".codex"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    # Two distinct Codex subagent sessions both call comm.get_brief(brief-X) →
    # the legacy-slot assumption (sequential dispatch) is contradicted.
    sessions_dir = codex_home / "sessions" / "2026" / "05" / "26"
    _write_jsonl(
        sessions_dir / "rollout-agent-A.jsonl",
        _codex_brief_get_rows(
            session_id="agent-A", brief_id="brief-X", timestamp="2026-05-26T18:00:00Z",
            cwd=str(project_root),
        ),
    )
    _write_jsonl(
        sessions_dir / "rollout-agent-B.jsonl",
        _codex_brief_get_rows(
            session_id="agent-B", brief_id="brief-X", timestamp="2026-05-26T18:00:01Z",
            cwd=str(project_root),
        ),
    )

    service = BackendService(project_root)
    service.initialize_project()
    adapter = CodexAdapter(codex_home=codex_home)
    service._provider = adapter
    service._transcripts = TranscriptWatcher(adapter, project_root, logger=service.logger)

    # Commit a report row stamped legacy with brief_id=brief-X. The
    # payload is exactly what the attribution resolver would write.
    committed_payload = {
        "summary": "round 1 deliverables",
        "success_criteria": [],
        "failure_modes": [],
        "open_questions": [],
        "brief_id": "brief-X",
        "_attribution_layer": "legacy",
    }
    # target_id=None is allowed per data-model.md ("round is nullable;
    # pass None for round-less briefs/reports") and avoids the FK to
    # ``targets(id)``; the watcher's drift check only consumes the
    # payload's _attribution_layer and brief_id.
    report_row = service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=None,
        round=1,
        payload=committed_payload,
    )
    report_id = report_row["id"]

    # Drive the sync loop — this exercises the full watcher path:
    # poll → check_attribution_assumptions → degrade-log → persist.
    summary = service.sync_transcripts()
    assert summary["attribution_drift_findings"]["drift"] >= 1

    # Contract 1: the committed report row's payload is byte-identical.
    after = service.store.get_communication(report_id)
    assert after["payload"] == committed_payload

    # Contract 2: a daemon-log diagnostic landed in the project log file.
    log_lines = service.paths.log_path.read_text(encoding="utf-8").splitlines()
    drift_records = [
        json.loads(line)
        for line in log_lines
        if '"attribution_assumption_drift"' in line
    ]
    assert drift_records, "Expected an attribution_assumption_drift entry in the log file."
    assert drift_records[0]["level"] == "warning"
    assert drift_records[0]["component"] == "provider.codex"


def test_layer_1_stamp_disagrees_with_transcript_end_to_end(
    project_root: Path, monkeypatch
) -> None:
    """Layer-1 case: report stamped agent-A but transcript shows agent-B
    fired comm.write_report → diagnostic emitted, row unchanged.
    """
    codex_home = project_root.parent / ".codex"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    # Single Codex subagent transcript firing comm.write_report — its
    # session id will not match the stamped subagent id.
    sessions_dir = codex_home / "sessions" / "2026" / "05" / "26"
    rows = [
        {
            "timestamp": "2026-05-26T18:00:00Z",
            "type": "session_meta",
            "payload": {
                "id": "agent-B",
                "timestamp": "2026-05-26T18:00:00Z",
                "cwd": str(project_root),
                "originator": "codex_vscode",
                "model": "gpt-5.4",
            },
        },
        {
            "timestamp": "2026-05-26T18:00:01Z",
            "type": "event_msg",
            "payload": {"type": "task_started", "turn_id": "turn-agent-B"},
        },
        {
            "timestamp": "2026-05-26T18:00:02Z",
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "comm_write_report",
                "namespace": "mcp__openphysics__",
                "arguments": json.dumps(
                    {"brief_id": "brief-Y", "subagent_session_id": "agent-B"}
                ),
                "call_id": "report-call",
            },
        },
        {
            "timestamp": "2026-05-26T18:00:03Z",
            "type": "response_item",
            "payload": {
                "type": "function_call_output",
                "call_id": "report-call",
                "output": "ok",
            },
        },
        {
            "timestamp": "2026-05-26T18:00:04Z",
            "type": "event_msg",
            "payload": {"type": "task_complete", "turn_id": "turn-agent-B"},
        },
    ]
    _write_jsonl(sessions_dir / "rollout-agent-B.jsonl", rows)

    service = BackendService(project_root)
    service.initialize_project()
    adapter = CodexAdapter(codex_home=codex_home)
    service._provider = adapter
    service._transcripts = TranscriptWatcher(adapter, project_root, logger=service.logger)

    committed_payload = {
        "summary": "round 1",
        "success_criteria": [],
        "failure_modes": [],
        "open_questions": [],
        "brief_id": "brief-Y",
        "_attribution_layer": "1",
        "_subagent_session_id": "agent-A",
    }
    report_row = service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=None,
        round=1,
        payload=committed_payload,
    )

    summary = service.sync_transcripts()
    assert summary["attribution_drift_findings"]["drift"] >= 1

    # Report row unchanged.
    after = service.store.get_communication(report_row["id"])
    assert after["payload"] == committed_payload

    # *_from_transcript column populated against the stamped subagent id.
    db_path = service.paths.db_path
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        session_row = conn.execute(
            """
            SELECT session_id_from_transcript, attribution_drift_diagnostic
            FROM agent_sessions
            WHERE session_id = 'agent-A'
            """
        ).fetchone()
    assert session_row is not None
    assert session_row["session_id_from_transcript"] == "agent-B"
    assert session_row["attribution_drift_diagnostic"] is not None
    assert "Layer-1" in session_row["attribution_drift_diagnostic"]


def test_delegation_events_row_back_links_drift_finding(
    project_root: Path, monkeypatch
) -> None:
    """When a delegation_event already records the parent → child link
    for the stamped subagent, Layer-1 drift findings back-link onto
    that row via ``child_session_id_from_transcript`` and
    ``attribution_drift_diagnostic``. Wiring contract per
    ``hooks-and-scripts.md`` § "Redundant Observations" — the
    ``*_from_transcript`` columns must actually be populated.
    """
    codex_home = project_root.parent / ".codex-deleg"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    sessions_dir = codex_home / "sessions" / "2026" / "05" / "26"
    rows = [
        {
            "timestamp": "2026-05-26T18:00:00Z",
            "type": "session_meta",
            "payload": {
                "id": "agent-OBSERVED",
                "timestamp": "2026-05-26T18:00:00Z",
                "cwd": str(project_root),
                "originator": "codex_vscode",
                "model": "gpt-5.4",
            },
        },
        {
            "timestamp": "2026-05-26T18:00:01Z",
            "type": "event_msg",
            "payload": {"type": "task_started", "turn_id": "turn-obs"},
        },
        {
            "timestamp": "2026-05-26T18:00:02Z",
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "comm_write_report",
                "namespace": "mcp__openphysics__",
                "arguments": json.dumps(
                    {"brief_id": "brief-Z", "subagent_session_id": "agent-OBSERVED"}
                ),
                "call_id": "rw-obs",
            },
        },
        {
            "timestamp": "2026-05-26T18:00:03Z",
            "type": "event_msg",
            "payload": {"type": "task_complete", "turn_id": "turn-obs"},
        },
    ]
    _write_jsonl(sessions_dir / "rollout-agent-OBSERVED.jsonl", rows)

    service = BackendService(project_root)
    service.initialize_project()
    adapter = CodexAdapter(codex_home=codex_home)
    service._provider = adapter
    service._transcripts = TranscriptWatcher(adapter, project_root, logger=service.logger)

    # Pre-seed a delegation_event linking parent → agent-STAMPED so the
    # back-link target exists when the watcher fires.
    service.store.upsert_delegation_events(
        [
            {
                "delegation_event_id": "deleg-1",
                "provider": "codex",
                "parent_session_id": "parent-session",
                "child_session_id": "agent-STAMPED",
                "spawn_at": "2026-05-26T17:59:00Z",
                "observed_at": "2026-05-26T17:59:00Z",
                "confidence": "probable",
            }
        ]
    )

    # Commit a report row that stamps the wrong subagent (drift case).
    committed_payload = {
        "summary": "round 1",
        "success_criteria": [],
        "failure_modes": [],
        "open_questions": [],
        "brief_id": "brief-Z",
        "_attribution_layer": "1",
        "_subagent_session_id": "agent-STAMPED",
    }
    service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=None,
        round=1,
        payload=committed_payload,
    )

    summary = service.sync_transcripts()
    assert summary["attribution_drift_findings"]["drift"] >= 1

    db_path = service.paths.db_path
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        deleg = conn.execute(
            """
            SELECT child_session_id_from_transcript, attribution_drift_diagnostic
            FROM delegation_events
            WHERE delegation_event_id = 'deleg-1'
            """
        ).fetchone()
    assert deleg is not None
    assert deleg["child_session_id_from_transcript"] == "agent-OBSERVED"
    assert deleg["attribution_drift_diagnostic"] is not None
    assert "Layer-1" in deleg["attribution_drift_diagnostic"]


def test_watcher_processes_reports_past_first_twenty(
    project_root: Path, monkeypatch
) -> None:
    """Regression: the watcher previously called ``list_communications`` with
    ``limit=20`` and default ASC ordering, so it always saw the *oldest* 20
    rows. After >20 reports landed, every new report was silently skipped
    by the drift watcher — violating the contract that the
    watcher runs ``after each report row``.

    The fix uses a persisted watermark on ``project_state_values`` and
    pulls rows newer than the watermark. This test commits 25 reports,
    runs the sync, then commits one more and runs again — the 26th row
    must be processed (drift counted), not skipped.
    """
    codex_home = project_root.parent / ".codex-many-reports"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    sessions_dir = codex_home / "sessions" / "2026" / "05" / "26"
    _write_jsonl(
        sessions_dir / "rollout-agent-OBS.jsonl",
        _codex_brief_get_rows(
            session_id="agent-OBS",
            brief_id="brief-26",
            timestamp="2026-05-26T18:00:26Z",
            cwd=str(project_root),
        ),
    )

    service = BackendService(project_root)
    service.initialize_project()
    adapter = CodexAdapter(codex_home=codex_home)
    service._provider = adapter
    service._transcripts = TranscriptWatcher(adapter, project_root, logger=service.logger)

    for i in range(25):
        service.store.upsert_communication(
            kind="report",
            role_set="calculator",
            target_id=None,
            round=i + 1,
            payload={
                "summary": f"early-{i}",
                "success_criteria": [],
                "failure_modes": [],
                "open_questions": [],
                "brief_id": f"brief-early-{i}",
            },
        )

    # First sync clears the queue and persists the watermark at the
    # newest early row.
    service.sync_transcripts()

    # New report row beyond the legacy 20-row window. Stamp it
    # legacy with a brief_id whose transcript will contradict
    # sequential dispatch (we emit a single brief.get → that's the
    # only span on this brief, so it falls back to ``ok`` — but the
    # important contract is that the row is *processed at all*, which
    # we verify via the watermark advancement).
    service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=None,
        round=26,
        payload={
            "summary": "twenty-sixth",
            "success_criteria": [],
            "failure_modes": [],
            "open_questions": [],
            "brief_id": "brief-26",
            "_attribution_layer": "legacy",
        },
    )

    summary = service.sync_transcripts()
    assert summary["attribution_drift_findings"]["checked"] >= 1, (
        "The 26th report must be processed by the watcher; the old "
        "limit=20 ASC behavior would silently skip it."
    )

    # Watermark advanced to the newest report's rowid (monotonic, beats
    # per-second ``created_at`` collisions on rapid writes).
    watermark = service.store.get_state_value(
        "transcripts.attribution_drift_watermark"
    )
    assert isinstance(watermark, int) and watermark >= 26, (
        f"Watermark must advance past all 26 rows; got {watermark!r}."
    )
