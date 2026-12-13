"""The time index changes what a scoring pass costs, not what it answers.

`CandidateIndex` narrows each row to the candidates inside its attribution
window before the scoring loop runs, instead of letting the loop walk every
call and skip the out-of-window ones one at a time. The window already excluded
those candidates, so the verdicts must be identical — including the tie-breaks,
which depend on the order candidates are visited in, since the scorers sort by
score and Python's sort is stable.

The brute-force reference is the same code with the index neutered: `in_window`
returning everything is exactly the loop as it stood. Randomized data, so the
equivalence is not pinned to one hand-picked field.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from openphysics.providers import _attribution
from openphysics.providers.base import (
    ObservedSession,
    ObservedTurn,
    ToolCallObservation,
)
from openphysics.providers.claude_code.adapter import ClaudeCodeAdapter
from openphysics.providers.codex import CodexAdapter
from openphysics.providers.opencode import transcripts as opencode_transcripts

_EPOCH = datetime(2026, 5, 1, tzinfo=UTC)
_LABELS = [f"NODE_{index}" for index in range(12)]


def _stamp(offset: int) -> str:
    return (_EPOCH + timedelta(seconds=offset)).isoformat().replace("+00:00", "Z")


def _sessions(rng: random.Random, wire_name: str, project_root: Path):
    sessions = []
    for index in range(4):
        calls = []
        for call_index in range(25):
            # A third of the calls sit hours away, which is what the window is
            # for; a tenth carry no timestamp at all.
            offset = rng.choice(
                [rng.randint(0, 600), rng.randint(0, 200_000), rng.randint(0, 20_000)]
            )
            has_time = rng.random() > 0.1
            calls.append(
                ToolCallObservation(
                    call_id=f"call-{index}-{call_index}",
                    name=wire_name,
                    arguments=None,
                    timestamp=(_EPOCH + timedelta(seconds=offset)) if has_time else None,
                    turn_id=f"turn-{index}-{call_index % 3}",
                    parsed_arguments={"label": rng.choice(_LABELS)},
                )
            )
        sessions.append(
            ObservedSession(
                session_id=f"session-{index}",
                provider="test",
                transcript_path=project_root / f"session-{index}.jsonl",
                transcript_source_id=f"session-{index}",
                membership_status="member",
                project_root=project_root,
                turns=[ObservedTurn(turn_id=f"turn-{index}", tool_calls=calls)],
            )
        )
    return sessions


def _change_rows(rng: random.Random):
    return [
        {
            "change_id": index,
            "node_label_snapshot": rng.choice(_LABELS),
            "operation": "create",
            "actor": "agent",
            "created_at": _stamp(rng.randint(0, 200_000)),
            "attribution_status": "unattributed",
        }
        for index in range(60)
    ]


@pytest.fixture
def brute_force(monkeypatch: pytest.MonkeyPatch):
    """Turn the index back into the loop it replaced."""

    def _enable() -> None:
        index = _attribution.CandidateIndex(
            [1, 2], timestamp=lambda _item: _EPOCH
        )
        narrowed = index.in_window(_EPOCH + timedelta(days=30))
        assert narrowed == [], (
            "the index must genuinely narrow, or the comparison below proves "
            "nothing"
        )
        monkeypatch.setattr(
            _attribution.CandidateIndex,
            "in_window",
            lambda self, change_time, **kwargs: list(self._all),
        )
        assert index.in_window(_EPOCH + timedelta(days=30)) == [1, 2]

    return _enable


def _verdicts(results):
    return [
        (
            item.change_id,
            item.status,
            item.session_id,
            item.turn_id,
            item.tool_call_id,
            tuple(item.matched_labels or ()),
            item.time_delta_seconds,
            item.explanation,
        )
        for item in results
    ]


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
def test_claude_code_scores_identically_with_and_without_the_index(
    seed: int, project_root: Path, brute_force, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = ClaudeCodeAdapter()
    rng = random.Random(seed)
    sessions = _sessions(rng, "mcp__openphysics__graph_store_node", project_root)
    rows = _change_rows(rng)

    indexed = _verdicts(adapter.match_change_attribution(rows, sessions))
    brute_force()
    assert _verdicts(adapter.match_change_attribution(rows, sessions)) == indexed


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
def test_codex_scores_identically_with_and_without_the_index(
    seed: int, project_root: Path, brute_force, tmp_path: Path
) -> None:
    adapter = CodexAdapter(codex_home=tmp_path / "codex")
    rng = random.Random(seed)
    sessions = _sessions(rng, "mcp__openphysics__graph_store_node", project_root)
    rows = _change_rows(rng)

    indexed = _verdicts(adapter.match_change_attribution(rows, sessions))
    brute_force()
    assert _verdicts(adapter.match_change_attribution(rows, sessions)) == indexed


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
def test_opencode_scores_identically_with_and_without_the_index(
    seed: int, project_root: Path, brute_force
) -> None:
    rng = random.Random(seed)
    sessions = _sessions(rng, "openphysics_graph_store_node", project_root)
    rows = _change_rows(rng)

    indexed = _verdicts(
        opencode_transcripts.match_change_attribution(rows, sessions)
    )
    brute_force()
    assert (
        _verdicts(opencode_transcripts.match_change_attribution(rows, sessions))
        == indexed
    )


@pytest.mark.parametrize("adapter_name", ["claude_code", "codex", "opencode"])
def test_every_scorer_stops_a_pass_the_flag_interrupts(
    adapter_name: str, project_root: Path, tmp_path: Path
) -> None:
    """`should_stop` is read between rows, so a shutdown ends the pass with
    what it has rather than the whole queue.

    All three adapters carry the identical guard, so all three are pinned:
    identical-in-appearance is not the same as tested.
    """
    rng = random.Random(11)
    if adapter_name == "opencode":
        scorer = opencode_transcripts.match_change_attribution
        wire = "openphysics_graph_store_node"
    else:
        adapter = (
            ClaudeCodeAdapter()
            if adapter_name == "claude_code"
            else CodexAdapter(codex_home=tmp_path / "codex")
        )
        scorer = adapter.match_change_attribution
        wire = "mcp__openphysics__graph_store_node"
    sessions = _sessions(rng, wire, project_root)
    rows = _change_rows(rng)
    assert len(rows) > 5
    seen = 0

    def _stop() -> bool:
        nonlocal seen
        seen += 1
        return seen > 5

    assert len(scorer(rows, sessions, should_stop=_stop)) == 5
    # The control: a flag that never turns leaves the pass whole.
    assert len(scorer(rows, sessions, should_stop=lambda: False)) == len(rows)
