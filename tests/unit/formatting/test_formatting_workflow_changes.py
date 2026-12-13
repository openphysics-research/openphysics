"""``format_workflow_get_changes`` — the change-log drill-down render.

Pins the reply-bound guarantees the row list depends on: a filter warning
renders above the rows, where the tool-reply truncation cannot drop it; a
content edit renders the two bodies' sizes rather than two excerpts of a body
the row cannot quote usefully; and every other field's ``old → new`` motion
renders whole to the cap, with the elided size beyond it.
"""

from __future__ import annotations

from openphysics.formatting import format_workflow_get_changes
from openphysics.formatting import subscriptions as _subs
from openphysics.store.changelog import CONTENT_HEAD_CHARS, _bounded_body


def _row(**overrides) -> dict:
    row = {
        "change_id": 1,
        "created_at": "2026-08-21T10:00:00Z",
        "actor": "agent",
        "operation": "update",
        "target_label_snapshot": "NODE_A",
        "field": None,
        "attribution_status": "certain",
    }
    row.update(overrides)
    return row


def _body(length: int, tail: str = "") -> str:
    """A node body whose head is shared with every other body built here."""
    return ("The scalar sector Lagrangian reads L = (1/2)(d phi)^2 - V(phi). " * 200)[
        :length
    ] + tail


def test_filter_warning_renders_above_the_rows() -> None:
    text = format_workflow_get_changes(
        {
            "changes": [_row(operation="flag")],
            "warnings": ["Unmatched `operations` filter value(s): complete. "
                         "Stored operations: create, flag, update."],
        }
    )

    assert text.index("Warnings:") < text.index("flag NODE_A")
    assert "Stored operations: create, flag, update." in text


def test_bounded_content_edit_renders_sizes_not_two_heads() -> None:
    # An edit past the stored head leaves the store holding the same head on
    # both sides of the row, so the excerpt pair carries nothing the row does
    # not already say.
    old, new = _body(9000), _body(9000, tail=" Counterterm absorbs the pole.")
    stored_old, stored_new = _bounded_body(old), _bounded_body(new)
    assert stored_old[:CONTENT_HEAD_CHARS] == stored_new[:CONTENT_HEAD_CHARS]

    text = format_workflow_get_changes(
        {"changes": [_row(field="content", old_value=stored_old, new_value=stored_new)]}
    )

    assert f"[content: {len(old)} chars→{len(new)} chars]" in text
    # Neither the excerpt nor its elision marker reaches the render.
    assert stored_old[:CONTENT_HEAD_CHARS] not in text
    assert "chars)" not in text
    assert len(text) < 200


def test_content_create_names_the_absent_side() -> None:
    stored = _bounded_body(_body(9000))
    text = format_workflow_get_changes(
        {"changes": [_row(operation="create", field="content", new_value=stored)]}
    )

    assert "[content: unset→9000 chars]" in text


def test_short_content_edit_renders_the_bodies() -> None:
    # A body the store left whole is the edit itself, and costs the row nothing.
    text = format_workflow_get_changes(
        {"changes": [_row(field="content", old_value="$a$", new_value="$a + b$")]}
    )

    assert "[content: $a$→$a + b$]" in text


def test_unbounded_content_body_renders_its_size() -> None:
    # Rows written before the store bounded content carry whole bodies; the
    # render states their size rather than quoting a head of each.
    old, new = _body(9000), _body(8000)
    text = format_workflow_get_changes(
        {"changes": [_row(field="content", old_value=old, new_value=new)]}
    )

    assert "[content: 9000 chars→8000 chars]" in text
    assert len(text) < 200


def test_description_renders_whole_to_the_cap() -> None:
    description = "d" * 300
    text = format_workflow_get_changes(
        {"changes": [_row(field="description", old_value="short", new_value=description)]}
    )

    assert f"[description: short→{description}]" in text


def test_legacy_judgment_linkage_does_not_render_as_a_previous_verdict() -> None:
    text = format_workflow_get_changes(
        {"changes": [_row(operation="judge_node", field="verdict", old_value="judgment-old", new_value="NOISSUE")]}
    )
    assert "[verdict: unset→NOISSUE]" in text
    assert "judgment-old" not in text


def test_long_description_caps_with_the_elided_size(monkeypatch) -> None:
    """The per-value knob, turned down to 400 (the shipped value is held open):
    the excerpt plus the elided size."""
    monkeypatch.setattr(_subs, "_DELTA_VALUE_CHARS", 400)
    description = "e" * 500
    text = format_workflow_get_changes(
        {"changes": [_row(field="description", old_value="short", new_value=description)]}
    )

    assert description not in text
    assert "e" * 400 in text
    assert "… (+100 chars)" in text
