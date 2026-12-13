"""The queue's ``[REVIEW OFF]`` tag.

``format_prenode_queue`` tags the handles it is handed as curated while Critic
review is off where an approved one carries ``[APPROVED]``, and under such an
entry a lapsed verdict's line ends at what changed. The basis is the store's;
the formatter reads the set it is handed and derives nothing.
"""

from __future__ import annotations

from openphysics.formatting import format_prenode_queue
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


def _lapsed() -> dict:
    return {
        "critic_role_set": "calculator-critic",
        "round": 0,
        "verdict": "NOISSUE",
        "feedback": "fine",
        "suggested_diff": None,
        "approved": False,
        "counts": False,
        "changed_since": ["content"],
    }


def test_a_review_off_entry_is_tagged_and_its_lapsed_line_awaits_nothing() -> None:
    rendered = format_prenode_queue(
        [_entry("draft:ALPHA"), _entry("draft:BETA")],
        judgments={"draft:ALPHA": [_lapsed()], "draft:BETA": [_lapsed()]},
        review_off={"draft:ALPHA"},
    )
    lines = rendered.splitlines()
    assert "- draft:ALPHA [open] [REVIEW OFF]" in lines
    assert "- draft:BETA [open]" in lines
    assert (
        "  lapsed (calculator-critic r0): NOISSUE — changed since: content" in lines
    )
    assert (
        "  lapsed (calculator-critic r0): NOISSUE — changed since: content; "
        "awaits a fresh verdict" in lines
    )


def test_an_approved_entry_reads_approved_whatever_the_set() -> None:
    approved = {**_lapsed(), "approved": True, "counts": True}
    rendered = format_prenode_queue(
        [_entry("draft:ALPHA")],
        judgments={"draft:ALPHA": [approved]},
        review_off={"draft:ALPHA"},
    )
    assert "- draft:ALPHA [open] [APPROVED]" in rendered.splitlines()
    assert "[REVIEW OFF]" not in rendered


def test_without_the_set_the_queue_renders_as_before() -> None:
    rendered = format_prenode_queue(
        [_entry("draft:ALPHA")], judgments={"draft:ALPHA": [_lapsed()]}
    )
    assert "[REVIEW OFF]" not in rendered
    assert "awaits a fresh verdict" in rendered
