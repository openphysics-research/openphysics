"""Judgment enrichment on the author-facing graph reads.

``format_prenode_queue`` renders unapproved latest verdicts as ``needs rework``
sub-lines and tags an approved handle ``[APPROVED]`` on its header (diffs stay
off the queue); ``format_prenode`` renders the full judgment, eliding the
diff block when the critic attached none; ``format_my_prenodes`` carries the
standing verdict on each row of the author's worklist.
"""

from __future__ import annotations

from openphysics.common import DraftHandleRecord
from openphysics.formatting import (
    format_my_prenodes,
    format_prenode,
    format_prenode_queue,
)
from openphysics.navigation import PrenodeQueueEntry


def _entry(handle: str) -> PrenodeQueueEntry:
    return PrenodeQueueEntry(
        draft_handle=handle,
        resolution_state="open",
        description="two-loop sunset integral",
        dependencies=[],
        dependency_state="ready",
        blocking_draft_dependencies=[],
        target_labels=[],
        created_at="2026-07-02T10:00:00Z",
        updated_at="2026-07-02T10:00:00Z",
        warnings=[],
        recommended_order=1,
        origin_label=handle,
    )


def _judgment(**overrides) -> dict:
    row = {
        "critic_role_set": "calculator-critic",
        "round": 1,
        "verdict": "SERIOUS",
        "feedback": "sign error in the s-channel pole",
        "suggested_diff": None,
        "approved": False,
        # The standing judgment counts: its hash still equals the prenode's. A
        # row that does not count renders as lapsed rather than as an objection.
        "counts": True,
    }
    row.update(overrides)
    return row


def test_queue_renders_unapproved_verdicts_and_marks_approved() -> None:
    rendered = format_prenode_queue(
        [_entry("draft:ALPHA"), _entry("draft:BETA")],
        judgments={
            "draft:ALPHA": [_judgment()],
            "draft:BETA": [_judgment(verdict="NOISSUE", approved=True)],
        },
    )
    lines = rendered.splitlines()
    # ALPHA unapproved: no header tag, gets a needs-rework line.
    alpha_header = next(line for line in lines if "draft:ALPHA [" in line)
    assert "[APPROVED]" not in alpha_header
    assert (
        "  needs rework (calculator-critic r1): SERIOUS — "
        "sign error in the s-channel pole" in rendered
    )
    # BETA approved: header tag, verdict body stays off the queue.
    beta_header = next(line for line in lines if "draft:BETA [" in line)
    assert "[APPROVED]" in beta_header
    assert "NOISSUE" not in rendered


def test_queue_without_judgments_renders_plain() -> None:
    rendered = format_prenode_queue([_entry("draft:ALPHA")])
    assert "needs rework" not in rendered
    assert "[APPROVED]" not in rendered


def _draft_record() -> DraftHandleRecord:
    return DraftHandleRecord(
        draft_handle="draft:ALPHA",
        resolution_state="open",
        resolution_note=None,
        created_at="2026-07-02T10:00:00Z",
        resolved_at=None,
        resolved_by=None,
        origin_label="draft:ALPHA",
    )


def test_prenode_read_renders_full_judgment_with_diff() -> None:
    rendered = format_prenode(
        _draft_record(),
        judgments=[_judgment(suggested_diff="- +1/eps\n+ -1/eps")],
    )
    assert "Latest critic verdict (calculator-critic, round 1): SERIOUS" in rendered
    assert "Feedback: sign error in the s-channel pole" in rendered
    assert "Suggested diff (independently verify it — do not paste):" in rendered
    assert "- +1/eps\n+ -1/eps" in rendered


def test_prenode_read_elides_diff_block_when_none() -> None:
    rendered = format_prenode(_draft_record(), judgments=[_judgment()])
    assert "Latest critic verdict (calculator-critic, round 1): SERIOUS" in rendered
    assert "Suggested diff" not in rendered


def _worklist_record(handle: str) -> DraftHandleRecord:
    return DraftHandleRecord(
        draft_handle=handle,
        resolution_state="open",
        resolution_note=None,
        created_at="2026-07-02T10:00:00Z",
        resolved_at=None,
        resolved_by=None,
        origin_label=handle,
        description="two-loop sunset integral",
    )


def test_worklist_carries_the_latest_verdict_per_prenode() -> None:
    rendered = format_my_prenodes(
        [_worklist_record("draft:ALPHA"), _worklist_record("draft:BETA")],
        judgments={"draft:ALPHA": [_judgment()]},
    )
    lines = rendered.splitlines()
    assert lines[0] == "My prenodes (2)"
    assert "- draft:ALPHA: two-loop sunset integral" in lines
    assert "  latest critic verdict (calculator-critic r1): SERIOUS" in lines
    # BETA carries no judgment, so it gets no verdict line.
    beta_index = lines.index("- draft:BETA: two-loop sunset integral")
    assert lines[beta_index:] == ["- draft:BETA: two-loop sunset integral"]


def test_worklist_without_judgments_renders_plain() -> None:
    rendered = format_my_prenodes([_worklist_record("draft:ALPHA")])
    assert "latest critic verdict" not in rendered
    # The empty worklist speaks for the target's open set, not one dispatch's.
    assert format_my_prenodes([]) == "No open prenodes remain on the queue."


def test_prenode_read_states_it_has_no_dependencies() -> None:
    assert "Dependencies: none" in format_prenode(_draft_record())


def test_prenode_read_without_its_origin_row_claims_no_dependencies() -> None:
    record = _draft_record()
    record.origin_label = None
    assert "Dependencies" not in format_prenode(record)


def _lapsed(changed: list[str] | None) -> dict:
    row = _judgment(verdict="NOISSUE", counts=False)
    if changed is not None:
        row["changed_since"] = changed
    return row


def _three_lines(judgment: dict) -> tuple[str, str, str]:
    """The lapse line of each of the three author reads, for one judgment."""
    prenode = format_prenode(_draft_record(), judgments=[judgment])
    queue = format_prenode_queue(
        [_entry("draft:ALPHA")], judgments={"draft:ALPHA": [judgment]}
    )
    mine = format_my_prenodes(
        [_worklist_record("draft:ALPHA")], judgments={"draft:ALPHA": [judgment]}
    )
    return (
        next(line for line in prenode.splitlines() if line.startswith("Latest critic verdict")),
        next(line for line in queue.splitlines() if line.startswith("  lapsed")),
        next(line for line in mine.splitlines() if line.startswith("  latest critic verdict")),
    )


def test_a_lapsed_verdict_names_what_changed_on_each_line() -> None:
    assert _three_lines(_lapsed(["content", "dependency draft:UPSTREAM"])) == (
        "Latest critic verdict (calculator-critic, round 1): NOISSUE — lapsed: "
        "changed since: content, dependency draft:UPSTREAM",
        "  lapsed (calculator-critic r1): NOISSUE — changed since: content, "
        "dependency draft:UPSTREAM; awaits a fresh verdict",
        "  latest critic verdict (calculator-critic r1): NOISSUE — lapsed: "
        "changed since: content, dependency draft:UPSTREAM",
    )


def test_the_list_takes_the_critics_cap() -> None:
    changed = [f"dependency draft:D{index}" for index in range(11)]
    named = ", ".join(changed[:8])
    for line in _three_lines(_lapsed(changed)):
        assert f"changed since: {named} (+3 more)" in line
    eight = [f"dependency draft:D{index}" for index in range(8)]
    for line in _three_lines(_lapsed(eight)):
        assert f"changed since: {', '.join(eight)}" in line
        assert "more)" not in line


def test_a_lapsed_verdict_the_store_names_nothing_for_reads_as_before() -> None:
    for changed in (None, []):
        assert _three_lines(_lapsed(changed)) == (
            "Latest critic verdict (calculator-critic, round 1): NOISSUE — lapsed: "
            "changed since",
            "  lapsed (calculator-critic r1): NOISSUE — changed since; awaits a "
            "fresh verdict",
            "  latest critic verdict (calculator-critic r1): NOISSUE — lapsed: "
            "changed since",
        )


def test_a_verdict_that_counts_shows_no_list_even_with_one_present() -> None:
    judgment = _judgment(verdict="NOISSUE", counts=True, changed_since=["content"])
    prenode = format_prenode(_draft_record(), judgments=[judgment])
    mine = format_my_prenodes(
        [_worklist_record("draft:ALPHA")], judgments={"draft:ALPHA": [judgment]}
    )
    assert (
        "Latest critic verdict (calculator-critic, round 1): NOISSUE"
        in prenode.splitlines()
    )
    assert "  latest critic verdict (calculator-critic r1): NOISSUE" in mine.splitlines()
    assert "content" not in prenode + mine
