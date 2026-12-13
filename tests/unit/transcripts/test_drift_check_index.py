"""The attribution drift check reads its calls through an index.

``TranscriptWatcher.check_attribution_assumptions`` compares each new report
with the transcript: a Layer-1 row with the calls of its tool on its brief, a
legacy row with the spans of ``comm.get_brief`` and ``comm.write_report`` on
its brief. It once walked every call of every session for each row, which a
backlog of reports over many sessions makes cost tens of seconds inside the
sync's lock. It now builds, once a check, an index of the calls by tool (told
by ``matches_tool_id``) and by brief, a tool when first asked.

A cure of cost, held by an equal answer and by a count of calls: over a
gallery of the spellings each provider gives the tool, briefs that are no text
or cannot be hashed, arguments that are no mapping, a row with no brief and a
row of another tool, the findings equal those of the walk the check made
before, kept here; and ``matches_tool_id`` is asked once a call for each tool
asked, however many rows there are.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from openphysics.providers.base import ObservedSession, ObservedTurn, ToolCallObservation
from openphysics.transcripts import AttributionAssumptionFinding, TranscriptWatcher, _LegacySpan

_BASE = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)

#: Each provider's spelling of ``comm.write_report`` and of ``comm.get_brief``,
#: a prefixed name whose suffix after ``__`` is the canonical id, and three
#: near names that are neither.
_REPORT_NAMES = [
    "comm.write_report",
    "mcp__openphysics__comm_write_report",
    "openphysics_comm_write_report",
    "x__comm.write_report",
    "extra__comm_write_report",
    "extra_comm_write_report",
    "comm.write_report_extra",
]
_BRIEF_NAMES = [
    "comm.get_brief",
    "mcp__openphysics__comm_get_brief",
    "openphysics_comm_get_brief",
    "extra__comm_get_brief",
]
#: What a call's arguments can hold: a brief by text, a brief that is no text,
#: one that cannot be hashed, no brief, and arguments that are no mapping.
_ARGUMENTS: list[Any] = [
    {"brief_id": "brief-1"},
    {"brief_id": "brief-2"},
    {"brief_id": 7},
    {"brief_id": ["brief-1"]},
    {"brief_id": {"id": "brief-1"}},
    {},
    ["brief-1"],
    "brief-1",
    None,
]


def _gallery(tmp_path: Path) -> list[ObservedSession]:
    """Sessions whose calls take every name with every argument, in an order
    that opens and closes spans across sessions, some calls with no time."""
    sessions: list[ObservedSession] = []
    second = 0
    for number in range(6):
        calls: list[ToolCallObservation] = []
        names = (_BRIEF_NAMES + _REPORT_NAMES) if number % 2 == 0 else (_REPORT_NAMES + _BRIEF_NAMES)
        for name_place, name in enumerate(names):
            for argument_place, arguments in enumerate(_ARGUMENTS):
                second += 1
                untimed = (number + name_place + argument_place) % 11 == 0
                calls.append(
                    ToolCallObservation(
                        call_id=f"c-{number}-{name_place}-{argument_place}",
                        name=name,
                        arguments=None,
                        parsed_arguments=arguments,
                        timestamp=None if untimed else _BASE + timedelta(seconds=second % 97),
                        turn_id=f"t-{number}",
                    )
                )
        sessions.append(
            ObservedSession(
                session_id=f"session-{number}",
                provider="stub",
                transcript_path=tmp_path / f"session-{number}.jsonl",
                transcript_source_id=f"session-{number}",
                subagent_id=f"agent-{number}" if number % 3 else None,
                turns=[ObservedTurn(turn_id=f"t-{number}", tool_calls=calls)],
            )
        )
    return sessions


def _rows() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for layer in ("1", "legacy"):
        for brief in ("brief-1", "brief-2", "brief-none", None, 7):
            for stamped in ("agent-1", "session-0", None):
                for tool in ("comm.write_report", "comm.get_brief", None):
                    payload: dict[str, Any] = {"_attribution_layer": layer}
                    if brief is not None:
                        payload["brief_id"] = brief
                    row: dict[str, Any] = {
                        "id": f"r-{len(rows)}",
                        "payload": payload,
                        "subagent_session_id": stamped,
                    }
                    if tool is not None:
                        row["tool_id"] = tool
                    rows.append(row)
    return rows


def _walked_findings(
    watcher: TranscriptWatcher, rows: list[dict[str, Any]], sessions: list[ObservedSession]
) -> list[AttributionAssumptionFinding]:
    """The check as it stood before the index: every call of every session
    walked for each row."""

    def legacy_spans(brief_id: str) -> list[_LegacySpan]:
        spans: list[_LegacySpan] = []
        for session in sessions:
            open_start: Any = None
            for call in session.all_tool_calls():
                parsed = call.parsed_arguments if isinstance(call.parsed_arguments, dict) else {}
                if parsed.get("brief_id") != brief_id:
                    continue
                if call.matches_tool_id("comm.get_brief"):
                    if open_start is not None:
                        spans.append(_LegacySpan(session.session_id, open_start, call.timestamp))
                    open_start = call.timestamp
                elif call.matches_tool_id("comm.write_report"):
                    if open_start is not None:
                        spans.append(_LegacySpan(session.session_id, open_start, call.timestamp))
                        open_start = None
            if open_start is not None:
                spans.append(_LegacySpan(session.session_id, open_start, None))
        return spans

    findings: list[AttributionAssumptionFinding] = []
    for row in rows:
        payload = row.get("payload") or {}
        layer = payload.get("_attribution_layer")
        stamped = row.get("subagent_session_id")
        if not isinstance(stamped, str):
            stamped = None
        report_id = str(row.get("id") or "")
        if layer == "1":
            tool_id = row.get("tool_id") or "comm.write_report"
            row_brief_id = payload.get("brief_id") or row.get("brief_id")
            if not isinstance(row_brief_id, str):
                row_brief_id = None
            calls = []
            for session in sessions:
                for call in session.all_tool_calls():
                    if not call.matches_tool_id(tool_id):
                        continue
                    if row_brief_id is not None:
                        args = call.parsed_arguments if isinstance(call.parsed_arguments, dict) else {}
                        if args.get("brief_id") != row_brief_id:
                            continue
                    calls.append((session, call))
            if not calls:
                findings.append(
                    AttributionAssumptionFinding(
                        report_id=report_id,
                        attribution_layer="1",
                        subagent_session_id_stamped=stamped,
                        subagent_session_id_from_transcript=None,
                        status="unobserved",
                        diagnostic=(
                            f"comm.write_report row {report_id!r} has _attribution_layer={layer!r} "
                            f"with brief_id={row_brief_id!r} but no matching transcript call was observed."
                        ),
                    )
                )
                continue
            findings.append(
                watcher._check_layer_1(
                    report_id=report_id, stamped_subagent=stamped, sessions_with_calls=calls
                )
            )
        else:
            brief_id = payload.get("brief_id") or row.get("brief_id")
            if not isinstance(brief_id, str):
                findings.append(
                    AttributionAssumptionFinding(
                        report_id=report_id,
                        attribution_layer="legacy",
                        subagent_session_id_stamped=stamped,
                        subagent_session_id_from_transcript=None,
                        status="ok",
                    )
                )
                continue
            spans = legacy_spans(brief_id)
            overlapping = watcher._find_overlapping_spans(spans)
            if not overlapping:
                findings.append(
                    AttributionAssumptionFinding(
                        report_id=report_id,
                        attribution_layer="legacy",
                        subagent_session_id_stamped=stamped,
                        subagent_session_id_from_transcript=spans[0].session_id if spans else None,
                        status="ok",
                    )
                )
                continue
            overlap_sessions = sorted({s for pair in overlapping for s in pair})
            findings.append(
                AttributionAssumptionFinding(
                    report_id=report_id,
                    attribution_layer="legacy",
                    subagent_session_id_stamped=stamped,
                    subagent_session_id_from_transcript=overlap_sessions[0],
                    status="drift",
                    diagnostic=(
                        f"comm.write_report row {report_id!r} (brief_id={brief_id!r}) under "
                        f"legacy-slot attribution but {len(overlap_sessions)} subagent "
                        f"sessions observed temporally-overlapping comm.get_brief → comm.write_report "
                        f"spans on the same brief_id "
                        f"({overlap_sessions!r}). The harness assumed sequential by the "
                        "capability matrix may now dispatch in parallel; update the matrix row "
                        "and consider promoting this harness to Layer 1."
                    ),
                )
            )
    return findings


@pytest.fixture()
def watcher(tmp_path: Path) -> TranscriptWatcher:
    return TranscriptWatcher(MagicMock(), tmp_path, logger=MagicMock())


def test_the_indexed_check_answers_as_the_walk_did(
    tmp_path: Path, watcher: TranscriptWatcher
) -> None:
    """A guard of the cure's answer: every finding equal, row by row."""
    sessions = _gallery(tmp_path)
    rows = _rows()

    findings = watcher.check_attribution_assumptions(rows, observed_sessions=sessions)

    assert findings == _walked_findings(watcher, rows, sessions)
    # The gallery reaches every outcome.
    assert {finding.status for finding in findings} == {"ok", "drift", "unobserved"}


def test_the_check_asks_each_call_once_for_each_tool_it_asks(
    tmp_path: Path, watcher: TranscriptWatcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guard of the cure's cost, by a count of calls: two tools are asked
    (``comm.write_report`` and ``comm.get_brief``, by the rows of both arms),
    so each call is asked twice however many rows there are, where the walk
    asked it once or twice for each row."""
    sessions = _gallery(tmp_path)
    rows = _rows()
    asked: list[str] = []
    original = ToolCallObservation.matches_tool_id

    def counted(self: ToolCallObservation, canonical_tool_id: str) -> bool:
        asked.append(canonical_tool_id)
        return original(self, canonical_tool_id)

    monkeypatch.setattr(ToolCallObservation, "matches_tool_id", counted)
    calls = sum(len(session.all_tool_calls()) for session in sessions)

    watcher.check_attribution_assumptions(rows, observed_sessions=sessions)

    assert sorted(set(asked)) == ["comm.get_brief", "comm.write_report"]
    assert len(asked) == 2 * calls
