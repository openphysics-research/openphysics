"""Overlapping-session attribution.

Two synthetic subagent transcripts that fire ``report.write`` concurrently
against the same MCP server: the watcher's attribution check still
returns the correct per-subagent finding because each report row carries
its own ``_subagent_session_id`` stamp from the attribution resolver.

Ambiguous attribution is a valid outcome; this
test pins the canonical "two concurrent subagents, two distinct reports,
no mistaken cross-attribution" case rather than the ambiguous one.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from openphysics.providers.base import (
    ObservedSession,
    ObservedTurn,
    ProviderCapabilities,
    ProviderAdapter,
    ToolCallObservation,
    TranscriptSource,
    TranscriptDiscovery,
)
from openphysics.transcripts import TranscriptWatcher


class _StubAdapter(ProviderAdapter):
    """Bare-minimum adapter that returns hard-coded observed sessions."""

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
            if str(s.transcript_path) == str(path_or_source_id) or s.session_id == str(path_or_source_id):
                return s
        raise FileNotFoundError(path_or_source_id)

    def readiness_checks(self, project_root: Path):
        return []

    def setup_actions(self):
        return []

    def run_setup_action(self, action_id, project_root):
        raise NotImplementedError

    def match_change_attribution(self, change_rows, observed_sessions):
        return []


def _build_report_call(subagent_id: str, brief_id: str) -> ToolCallObservation:
    """A canonical ``report.write`` tool call as it appears in transcripts."""
    return ToolCallObservation(
        call_id=f"call-{subagent_id}",
        name="mcp__openphysics__comm_write_report",
        arguments='{"brief_id": "%s", "subagent_session_id": "%s"}' % (brief_id, subagent_id),
        parsed_arguments={"brief_id": brief_id, "subagent_session_id": subagent_id},
        turn_id=f"turn-{subagent_id}",
    )


def _build_session(subagent_id: str, brief_id: str, tmp_path: Path) -> ObservedSession:
    call = _build_report_call(subagent_id, brief_id)
    turn = ObservedTurn(turn_id=f"turn-{subagent_id}", tool_calls=[call])
    return ObservedSession(
        session_id=subagent_id,
        provider="stub",
        transcript_path=tmp_path / f"{subagent_id}.jsonl",
        transcript_source_id=subagent_id,
        session_kind="subagent",
        turns=[turn],
    )


def test_concurrent_subagents_attribute_to_distinct_reports(tmp_path: Path) -> None:
    """Two subagents on the same MCP server, two report rows, each
    Layer-1 stamp matches the firing subagent in its own transcript.
    """
    sub_a = _build_session("agent-A", "brief-1", tmp_path)
    sub_b = _build_session("agent-B", "brief-2", tmp_path)
    adapter = _StubAdapter([sub_a, sub_b])
    watcher = TranscriptWatcher(adapter, tmp_path, logger=MagicMock())

    rows = [
        {
            "id": "report-A",
            "payload": {"_attribution_layer": "1", "_subagent_session_id": "agent-A"},
            "subagent_session_id": "agent-A",
            "brief_id": "brief-1",
            "tool_id": "comm.write_report",
        },
        {
            "id": "report-B",
            "payload": {"_attribution_layer": "1", "_subagent_session_id": "agent-B"},
            "subagent_session_id": "agent-B",
            "brief_id": "brief-2",
            "tool_id": "comm.write_report",
        },
    ]
    findings = watcher.check_attribution_assumptions(rows, observed_sessions=[sub_a, sub_b])
    by_report = {f.report_id: f for f in findings}
    assert by_report["report-A"].status == "ok"
    assert by_report["report-A"].subagent_session_id_from_transcript == "agent-A"
    assert by_report["report-B"].status == "ok"
    assert by_report["report-B"].subagent_session_id_from_transcript == "agent-B"


def test_layer_1_stamp_disagreeing_with_transcript_flags_drift(tmp_path: Path) -> None:
    """A report row claims agent-A under Layer 1 but the transcript shows
    only agent-B fired the call → drift diagnostic.
    """
    sub_b = _build_session("agent-B", "brief-1", tmp_path)
    adapter = _StubAdapter([sub_b])
    watcher = TranscriptWatcher(adapter, tmp_path, logger=MagicMock())

    rows = [
        {
            "id": "report-mismatch",
            "payload": {"_attribution_layer": "1", "_subagent_session_id": "agent-A"},
            "subagent_session_id": "agent-A",
            "brief_id": "brief-1",
            "tool_id": "comm.write_report",
        },
    ]
    findings = watcher.check_attribution_assumptions(rows, observed_sessions=[sub_b])
    assert len(findings) == 1
    finding = findings[0]
    assert finding.status == "drift"
    assert finding.subagent_session_id_stamped == "agent-A"
    assert finding.subagent_session_id_from_transcript == "agent-B"
    assert finding.diagnostic is not None
    assert "Layer-1" in finding.diagnostic


def test_layer_1_check_filters_by_brief_id_not_just_subagent_presence(
    tmp_path: Path,
) -> None:
    """Regression: the Layer-1 check must validate the report row's
    specific call (matched by brief_id), not "any report.write the
    stamped subagent ever fired". Without brief_id filtering, a report
    stamped for subagent A on brief X would falsely look OK whenever
    subagent A fired a report.write for some other brief.
    """
    # Subagent A fired report.write for brief-OTHER. Subagent B fired
    # report.write for brief-X. The report row claims subagent A on
    # brief-X — this is a real drift case that must be flagged.
    other_call = ToolCallObservation(
        call_id="call-A-other",
        name="mcp__openphysics__comm_write_report",
        arguments='{"brief_id": "brief-OTHER", "subagent_session_id": "agent-A"}',
        parsed_arguments={"brief_id": "brief-OTHER", "subagent_session_id": "agent-A"},
        turn_id="turn-A",
    )
    sub_a_other = ObservedSession(
        session_id="agent-A",
        provider="stub",
        transcript_path=tmp_path / "agent-A.jsonl",
        transcript_source_id="agent-A",
        session_kind="subagent",
        turns=[ObservedTurn(turn_id="turn-A", tool_calls=[other_call])],
    )
    sub_b_x = _build_session("agent-B", "brief-X", tmp_path)
    adapter = _StubAdapter([sub_a_other, sub_b_x])
    watcher = TranscriptWatcher(adapter, tmp_path, logger=MagicMock())

    rows = [
        {
            "id": "report-stamped-A-but-actually-B",
            "payload": {"_attribution_layer": "1", "_subagent_session_id": "agent-A"},
            "subagent_session_id": "agent-A",
            "brief_id": "brief-X",
            "tool_id": "comm.write_report",
        },
    ]
    findings = watcher.check_attribution_assumptions(
        rows, observed_sessions=[sub_a_other, sub_b_x]
    )
    assert len(findings) == 1
    finding = findings[0]
    assert finding.status == "drift", (
        "Watcher must flag drift when the stamped subagent did not fire "
        "the report.write for THIS row's brief_id (regardless of what "
        "they fired for other briefs)."
    )
    assert finding.subagent_session_id_from_transcript == "agent-B"


def test_unobserved_report_returns_unobserved_status(tmp_path: Path) -> None:
    """A report row with no matching transcript call must not raise; the
    finding marks it ``unobserved`` so the audit log can surface it.
    """
    adapter = _StubAdapter([])
    watcher = TranscriptWatcher(adapter, tmp_path, logger=MagicMock())
    rows = [
        {
            "id": "report-orphan",
            "payload": {"_attribution_layer": "1", "_subagent_session_id": "agent-X"},
            "subagent_session_id": "agent-X",
            "tool_id": "comm.write_report",
        },
    ]
    findings = watcher.check_attribution_assumptions(rows, observed_sessions=[])
    assert len(findings) == 1
    assert findings[0].status == "unobserved"


def test_layer_1_matches_subagent_id_when_session_id_is_the_parent(tmp_path: Path) -> None:
    """A subagent transcript whose ``session_id`` is the parent thread's must
    still verify against the id the hook injected.

    Claude Code writes the *parent* thread into a subagent transcript's
    envelope ``sessionId`` and the subagent's own id into ``agentId``; the
    PreToolUse hook injects the latter. Comparing the stamp against
    ``session_id`` therefore reports drift on every correctly-attributed
    Layer-1 report on that harness.
    """
    call = _build_report_call("af1c7b407737ed64c", "brief-1")
    session = ObservedSession(
        session_id="eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",  # the parent thread
        provider="stub",
        transcript_path=tmp_path / "agent-af1c7b407737ed64c.jsonl",
        transcript_source_id="agent-af1c7b407737ed64c",
        session_kind="subagent",
        subagent_id="af1c7b407737ed64c",
        turns=[ObservedTurn(turn_id="turn-1", tool_calls=[call])],
    )
    adapter = _StubAdapter([session])
    watcher = TranscriptWatcher(adapter, tmp_path, logger=MagicMock())

    rows = [
        {
            "id": "report-1",
            "payload": {
                "_attribution_layer": "1",
                "_subagent_session_id": "af1c7b407737ed64c",
            },
            "subagent_session_id": "af1c7b407737ed64c",
            "brief_id": "brief-1",
            "tool_id": "comm.write_report",
        },
    ]
    findings = watcher.check_attribution_assumptions(rows, observed_sessions=[session])
    assert len(findings) == 1
    assert findings[0].status == "ok"
    assert findings[0].subagent_session_id_from_transcript == "af1c7b407737ed64c"


def test_layer_1_still_flags_drift_against_the_subagent_id(tmp_path: Path) -> None:
    """A genuine mismatch must still fire once the comparison keys on the
    per-subagent id rather than the session id."""
    call = _build_report_call("agent-actual", "brief-1")
    session = ObservedSession(
        session_id="parent-thread",
        provider="stub",
        transcript_path=tmp_path / "agent-actual.jsonl",
        transcript_source_id="agent-actual",
        session_kind="subagent",
        subagent_id="agent-actual",
        turns=[ObservedTurn(turn_id="turn-1", tool_calls=[call])],
    )
    adapter = _StubAdapter([session])
    watcher = TranscriptWatcher(adapter, tmp_path, logger=MagicMock())

    rows = [
        {
            "id": "report-1",
            "payload": {
                "_attribution_layer": "1",
                "_subagent_session_id": "agent-stamped-elsewhere",
            },
            "subagent_session_id": "agent-stamped-elsewhere",
            "brief_id": "brief-1",
            "tool_id": "comm.write_report",
        },
    ]
    findings = watcher.check_attribution_assumptions(rows, observed_sessions=[session])
    assert len(findings) == 1
    assert findings[0].status == "drift"
    assert findings[0].subagent_session_id_from_transcript == "agent-actual"


def test_layer_1_falls_back_to_session_id_without_a_subagent_id(tmp_path: Path) -> None:
    """A harness that gives each subagent its own session (Codex spawns a
    process per subagent) carries no separate ``subagent_id``; the session id
    is already the per-subagent identity."""
    session = _build_session("agent-solo", "brief-1", tmp_path)
    assert session.subagent_id is None
    adapter = _StubAdapter([session])
    watcher = TranscriptWatcher(adapter, tmp_path, logger=MagicMock())

    rows = [
        {
            "id": "report-1",
            "payload": {"_attribution_layer": "1", "_subagent_session_id": "agent-solo"},
            "subagent_session_id": "agent-solo",
            "brief_id": "brief-1",
            "tool_id": "comm.write_report",
        },
    ]
    findings = watcher.check_attribution_assumptions(rows, observed_sessions=[session])
    assert findings[0].status == "ok"
