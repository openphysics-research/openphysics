"""Unit tests for conversation normalization and Markdown rendering."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openphysics.chat_import import (
    ShareFetchError,
    normalize_conversation,
    normalize_math_delimiters,
    render_markdown,
    slug_for_title,
)
from openphysics.chat_import.turbo_stream import extract_conversation

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "chat_import"


@pytest.fixture(scope="module")
def chatgpt_payload() -> dict:
    html = (FIXTURES / "chatgpt_share_page.html").read_text(encoding="utf-8")
    return extract_conversation(html)


@pytest.fixture(scope="module")
def claude_payload() -> dict:
    return json.loads(
        (FIXTURES / "claude_share_snapshot.json").read_text(encoding="utf-8")
    )


# ---- ChatGPT over the real fixture ----------------------------------------


def test_chatgpt_normalization_yields_alternating_visible_turns(
    chatgpt_payload: dict,
) -> None:
    document = normalize_conversation(
        source="chatgpt",
        share_url="https://chatgpt.com/share/x",
        title="Smoke test capabilities",
        payload=chatgpt_payload,
    )
    assert document.turns, "expected visible turns from the real conversation"
    assert document.turns[0].role == "user"
    roles = {turn.role for turn in document.turns}
    assert roles == {"user", "assistant"}
    for first, second in zip(document.turns, document.turns[1:]):
        assert first.role != second.role, "same-role turns must merge"
    # The smoke-test conversation exercises tools, so cleanup must drop traffic.
    assert document.omitted_count > 0
    for turn in document.turns:
        assert not turn.text.lstrip().startswith("{"), "tool JSON leaked into turns"
        assert not any(0xE000 <= ord(c) <= 0xF8FF for c in turn.text), (
            "private-use citation markers leaked into turns"
        )


def test_chatgpt_private_use_citation_spans_strip() -> None:
    marked = (
        "Weather looks fine.\n\n"
        "\ue200forecast\ue202turn670338forecast0\ue201\n\n"
        "Cited claim.\ue200cite\ue202turn1search3\ue201 Done."
    )
    payload = {
        "title": "t",
        "current_node": "n1",
        "mapping": {
            "n0": _node("n0", None, ["n1"], _msg("user", "q")),
            "n1": _node("n1", "n0", [], _msg("assistant", marked)),
        },
    }
    document = normalize_conversation(
        source="chatgpt", share_url="u", title="t", payload=payload
    )
    assert document.turns[-1].text == "Weather looks fine.\n\nCited claim. Done."


def test_chatgpt_attachment_placeholder_survives_cleanup(
    chatgpt_payload: dict,
) -> None:
    document = normalize_conversation(
        source="chatgpt",
        share_url="https://chatgpt.com/share/x",
        title="t",
        payload=chatgpt_payload,
    )
    combined = "\n".join(turn.text for turn in document.turns)
    assert "[Attached: " in combined, "the uploaded example file should be noted"


# ---- ChatGPT synthetic edge cases ------------------------------------------


def _node(node_id, parent, children, message):
    return {"id": node_id, "parent": parent, "children": children, "message": message}


def _msg(role, text, **extra):
    message = {
        "author": {"role": role},
        "content": {"content_type": "text", "parts": [text]},
        "recipient": "all",
        "metadata": {},
    }
    message.update(extra)
    return message


def test_chatgpt_current_node_selects_branch() -> None:
    # root -> a -> b1 (stale edit) and root -> a -> b2 (current answer)
    payload = {
        "title": "branchy",
        "current_node": "b2",
        "mapping": {
            "root": _node("root", None, ["a"], None),
            "a": _node("a", "root", ["b1", "b2"], _msg("user", "question?")),
            "b1": _node("b1", "a", [], _msg("assistant", "old answer")),
            "b2": _node("b2", "a", [], _msg("assistant", "new answer")),
        },
    }
    document = normalize_conversation(
        source="chatgpt", share_url="u", title="branchy", payload=payload
    )
    texts = [turn.text for turn in document.turns]
    assert texts == ["question?", "new answer"]


def test_chatgpt_traces_hidden_and_tool_messages_drop() -> None:
    thoughts = _msg("assistant", "")
    thoughts["content"] = {"content_type": "thoughts", "thoughts": [{"summary": "s"}]}
    hidden = _msg("system", "ctx")
    hidden["metadata"] = {"is_visually_hidden_from_conversation": True}
    payload = {
        "title": "t",
        "current_node": "n4",
        "mapping": {
            "n0": _node("n0", None, ["n1"], hidden),
            "n1": _node("n1", "n0", ["n2"], _msg("user", "hi")),
            "n2": _node("n2", "n1", ["n3"], thoughts),
            "n3": _node("n3", "n2", ["n4"], _msg("tool", "tool output")),
            "n4": _node("n4", "n3", [], _msg("assistant", "answer")),
        },
    }
    document = normalize_conversation(
        source="chatgpt", share_url="u", title="t", payload=payload
    )
    assert [turn.text for turn in document.turns] == ["hi", "answer"]
    assert document.omitted_count == 2  # thoughts + tool; hidden system is silent


def test_chatgpt_deep_research_report_inlines_as_assistant_turn() -> None:
    report_holder = _msg("tool", "status stub", recipient="all")
    report_holder["metadata"] = {
        "chatgpt_sdk": {
            "widget_state": json.dumps(
                {
                    "report_message": {
                        "content": {
                            "content_type": "text",
                            "parts": ["Full research report body."],
                        },
                        "metadata": {
                            "content_references": [
                                {
                                    "items": [
                                        {
                                            "title": "A source",
                                            "url": "https://example.org/a",
                                        }
                                    ]
                                }
                            ]
                        },
                    }
                }
            )
        }
    }
    payload = {
        "title": "t",
        "current_node": "n2",
        "mapping": {
            "n0": _node("n0", None, ["n1"], _msg("user", "research this")),
            "n1": _node("n1", "n0", ["n2"], report_holder),
            "n2": _node("n2", "n1", [], _msg("assistant", "done, see report")),
        },
    }
    document = normalize_conversation(
        source="chatgpt", share_url="u", title="t", payload=payload
    )
    combined = "\n".join(t.text for t in document.turns if t.role == "assistant")
    assert "Full research report body." in combined
    assert "[A source](https://example.org/a)" in combined


def test_chatgpt_missing_mapping_is_an_error() -> None:
    with pytest.raises(ShareFetchError):
        normalize_conversation(
            source="chatgpt", share_url="u", title="t", payload={"title": "t"}
        )


# ---- Claude over the real fixture ------------------------------------------


def test_claude_normalization_yields_visible_turns(claude_payload: dict) -> None:
    document = normalize_conversation(
        source="claude",
        share_url="https://claude.ai/share/x",
        title=claude_payload.get("snapshot_name", ""),
        payload=claude_payload,
    )
    assert document.turns
    assert document.turns[0].role == "user"
    assert {turn.role for turn in document.turns} == {"user", "assistant"}
    assert document.created_at


def test_claude_content_blocks_and_attachments() -> None:
    payload = {
        "snapshot_name": "s",
        "chat_messages": [
            {
                "sender": "human",
                "index": 0,
                "text": "look at this",
                "attachments": [{"file_name": "notes.pdf"}],
                "content": None,
            },
            {
                "sender": "assistant",
                "index": 1,
                "text": "",
                "content": [
                    {"type": "thinking", "thinking": "…"},
                    {"type": "text", "text": "block one"},
                    {"type": "tool_use", "name": "calc"},
                    {"type": "text", "text": "block two"},
                ],
            },
        ],
    }
    document = normalize_conversation(
        source="claude", share_url="u", title="s", payload=payload
    )
    assert document.turns[0].text == "look at this\n\n*[Attached: notes.pdf]*"
    assert document.turns[1].text == "block one\n\nblock two"
    assert document.omitted_count == 2


# ---- Rendering --------------------------------------------------------------


def test_render_markdown_header_and_sections() -> None:
    payload = {
        "snapshot_name": "s",
        "created_at": "2026-07-02T10:00:00Z",
        "chat_messages": [
            {"sender": "human", "index": 0, "text": r"Evaluate \(\int x\,dx\)."},
            {"sender": "assistant", "index": 1, "text": r"\[ \frac{x^2}{2} \]"},
        ],
    }
    document = normalize_conversation(
        source="claude", share_url="https://claude.ai/share/x", title="Integrals", payload=payload
    )
    rendered = render_markdown(document, fetched_at="2026-07-02T12:00:00Z")
    assert rendered.startswith("# Integrals\n")
    assert "> Imported Claude chat transcript." in rendered
    assert "> Source: https://claude.ai/share/x" in rendered
    assert "## User" in rendered and "## Assistant" in rendered
    assert "$\\int x\\,dx$" in rendered
    assert "$$ \\frac{x^2}{2} $$" in rendered


def test_math_normalization_leaves_code_fences_alone() -> None:
    text = "Inline \\(a\\) and\n```tex\n\\(kept\\)\n```\nand \\[b\\]"
    normalized = normalize_math_delimiters(text)
    assert normalized.startswith("Inline $a$")
    assert "\\(kept\\)" in normalized
    assert normalized.endswith("$$b$$")


def test_slug_for_title() -> None:
    assert slug_for_title("Smoke test: capabilities!") == "smoke-test-capabilities"
    assert slug_for_title("") == "chat"
    assert len(slug_for_title("x" * 200)) <= 60
