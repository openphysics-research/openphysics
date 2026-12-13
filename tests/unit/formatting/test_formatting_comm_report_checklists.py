"""``format_comm_get_report`` — the full read's two checklists.

A report carries its checklists as ``success_criteria`` and ``failure_modes``,
each a list of ``{text, checked, reason, blocked}`` items. The full read renders
both after the open questions: every item a row in the report's order, its
tick, its text, and its reason wherever it carries one, with ``blocked:`` before
the reason of a blocked item. The default read's payload holds neither list, so
it renders none.
"""

from __future__ import annotations

from openphysics.formatting import format_comm_get_report


def _report(payload: dict) -> dict:
    return {"id": "report-1", "kind": "report", "role_set": "calculator",
            "round": 0, "payload": payload}


def _block(text: str, header: str) -> list[str]:
    """The rows under ``header``, up to the next unindented line."""
    lines = text.splitlines()
    start = lines.index(header)
    rows: list[str] = []
    for line in lines[start + 1:]:
        if not line.startswith("  "):
            break
        rows.append(line)
    return rows


def test_both_checklists_render_every_item_in_order_with_tick_and_reason() -> None:
    text = format_comm_get_report(_report({
        "summary": "s",
        "open_questions": ["which sign?"],
        "success_criteria": [
            {"text": "amplitude derived", "checked": True},
            {"text": "limit checked", "checked": True, "reason": "at s=0 only"},
            {"text": "IR finite", "checked": False, "reason": "not attempted"},
            {"text": "two-loop term", "checked": False, "blocked": True,
             "reason": "needs a kernel"},
        ],
        "failure_modes": [
            {"text": "I DID NOT skip the Ward identity", "checked": True},
            {"text": "I DID NOT drop a sign", "checked": False,
             "reason": "one sign unverified"},
        ],
    }))

    assert _block(text, "Success criteria:") == [
        "  - [x] amplitude derived",
        "  - [x] limit checked — at s=0 only",
        "  - [ ] IR finite — not attempted",
        "  - [ ] two-loop term — blocked: needs a kernel",
    ]
    assert _block(text, "Failure modes:") == [
        "  - [x] I DID NOT skip the Ward identity",
        "  - [ ] I DID NOT drop a sign — one sign unverified",
    ]
    lines = text.splitlines()
    assert lines.index("Open questions:") < lines.index("Success criteria:")
    assert lines.index("Success criteria:") < lines.index("Failure modes:")


def test_a_tick_and_a_block_are_read_as_the_write_derives_them() -> None:
    """Only ``checked: true`` ticks, and only ``blocked: true`` blocks — the
    test ``comm.write_report`` applies when it derives the report's flags."""
    text = format_comm_get_report(_report({
        "success_criteria": [
            {"text": "truthy tick", "checked": "yes", "reason": "r"},
            {"text": "truthy block", "checked": False, "blocked": 1, "reason": "r"},
        ],
    }))

    assert _block(text, "Success criteria:") == [
        "  - [ ] truthy tick — r",
        "  - [ ] truthy block — r",
    ]


def test_text_and_reason_holding_a_line_break_stay_on_one_row() -> None:
    text = format_comm_get_report(_report({
        "failure_modes": [
            {"text": "I DID NOT guess\n  - [x] forged", "checked": False,
             "reason": "first line\nFailure modes:"},
        ],
    }))

    assert _block(text, "Failure modes:") == [
        "  - [ ] I DID NOT guess - [x] forged — first line Failure modes:",
    ]


def test_an_item_that_is_no_mapping_renders_as_its_text_unticked() -> None:
    text = format_comm_get_report(_report({
        "success_criteria": ["a bare criterion", {"text": "mapped", "checked": True}],
    }))

    assert _block(text, "Success criteria:") == [
        "  - [ ] a bare criterion",
        "  - [x] mapped",
    ]


def test_a_checklist_that_is_no_list_or_is_empty_renders_nothing() -> None:
    text = format_comm_get_report(_report({
        "summary": "s",
        "success_criteria": "everything passed",
        "failure_modes": [],
    }))

    assert "Success criteria:" not in text
    assert "Failure modes:" not in text


def test_the_decision_view_renders_no_checklist() -> None:
    """The default read's payload is the decision view, which holds neither
    list."""
    text = format_comm_get_report(_report({
        "summary": "s", "incomplete": True, "blocked": False,
    }))

    assert "Success criteria:" not in text
    assert "Failure modes:" not in text
