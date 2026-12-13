"""The guidance block's lines in the ``workflow.get_status`` render."""

from __future__ import annotations

from openphysics.formatting import format_workflow_get_status


def _status(data: dict, status: str = "available") -> str:
    return format_workflow_get_status(
        {
            "serve": {"mode": "full", "first_serve": True},
            "subscriptions": {
                "project_guidance": {
                    "subscription_id": "project_guidance",
                    "status": status,
                    "summary": "Inlined project guidance.",
                    "data": data,
                    "warnings": [],
                }
            },
        }
    )


def test_the_lessons_render_whole_with_titles_and_without() -> None:
    text = _status(
        {
            "entries": [
                {
                    "title": "Epsilon expansion",
                    "content": "Never expand in epsilon before the integral.\n"
                    "Expand after it, to the order the target names.",
                },
                {"title": "Costly dispatches", "content": "Ask before dispatching anything expensive."},
                {"title": None, "content": "Quote every result with its node label."},
            ]
        }
    )
    assert (
        "Project guidance: 3 lessons.\n"
        "  Epsilon expansion\n"
        "    Never expand in epsilon before the integral.\n"
        "    Expand after it, to the order the target names.\n"
        "  Costly dispatches\n"
        "    Ask before dispatching anything expensive.\n"
        "  Quote every result with its node label."
    ) in text


def test_one_lesson_an_empty_line_and_an_untitled_lesson_of_several_lines() -> None:
    text = _status(
        {
            "entries": [
                {"title": "Signs", "content": "First line.\n\nAfter an empty line."},
            ]
        }
    )
    assert (
        "Project guidance: 1 lesson.\n"
        "  Signs\n"
        "    First line.\n"
        "\n"
        "    After an empty line."
    ) in text
    untitled = _status({"entries": [{"title": "", "content": "Opening line.\nA further line."}]})
    assert "  Opening line.\n    A further line." in untitled


def test_a_title_renders_on_one_line() -> None:
    text = _status({"entries": [{"title": "Two\nlines", "content": "Body."}]})
    assert "  Two lines\n    Body." in text


def test_a_replacing_list_and_a_withdrawal_read_as_such() -> None:
    replacing = _status(
        {"entries": [{"title": "Kept", "content": "Still here."}], "replaces_earlier": True}
    )
    assert "Project guidance, replacing the earlier list: 1 lesson." in replacing
    withdrawn = _status({"entries": [], "withdrawn": True})
    assert "Project guidance: none in effect now." in withdrawn


def test_no_entry_renders_no_line() -> None:
    assert "Project guidance" not in _status({"entries": []}, status="empty")
    assert "Project guidance" not in _status({"entries": []})
