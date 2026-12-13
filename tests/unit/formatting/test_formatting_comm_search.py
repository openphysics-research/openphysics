"""``format_comm_search`` — a row carries the head of its summary.

A search hit's full summary is one ``comm.get_report`` away, so the row carries
the first 200 characters of it, the cut marked with how much it leaves out; a
narrow search over long reports then stays inside a harness's inline budget.
The header and the row count are unchanged, and the tool's description names
the same head.
"""

from __future__ import annotations

from openphysics.formatting import format_comm_search
from openphysics.formatting.comm import SEARCH_SUMMARY_HEAD_CHARS
from openphysics.mcp import comm_tools
from openphysics.mcp.registry import collect_registry


def _row(ident: str, summary: str) -> dict:
    return {"id": ident, "kind": "report", "role_set": "scout", "summary": summary}


def test_the_head_is_two_hundred_characters() -> None:
    assert SEARCH_SUMMARY_HEAD_CHARS == 200


def test_the_search_description_names_the_head_the_render_cuts_at() -> None:
    description = collect_registry([comm_tools])["comm.search"][0].description
    assert (
        f"the first {SEARCH_SUMMARY_HEAD_CHARS} characters of the summary, a cut "
        "marked with what it leaves out" in description
    )


def test_a_summary_of_two_hundred_characters_renders_whole() -> None:
    summary = "a" * 200
    text = format_comm_search({"count": 1, "results": [_row("c1", summary)]})

    assert text.splitlines() == ["Communications (1)", f"- c1 scout [report]: {summary}"]


def test_a_longer_summary_is_cut_with_the_remainder_named() -> None:
    text = format_comm_search({
        "count": 2,
        "results": [_row("c1", "b" * 201), _row("c2", "c" * 5000)],
    })

    assert text.splitlines() == [
        "Communications (2)",
        f"- c1 scout [report]: {'b' * 200}… (+1 chars)",
        f"- c2 scout [report]: {'c' * 200}… (+4800 chars)",
    ]


def test_the_header_still_names_the_true_total_when_truncated() -> None:
    text = format_comm_search({
        "count": 1,
        "total": 3,
        "truncated": True,
        "results": [_row("c1", "d" * 300)],
    })

    assert text.splitlines()[0] == "Communications (showing 1 of 3)"
    assert len(text.splitlines()) == 2
