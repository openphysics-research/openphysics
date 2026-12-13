"""The two graph listing renders: the labels-only index and the paged
`graph.get_nodes_by_status` listing.

The index is an orientation surface — every stable node, one row each, so it
stays readable on a large graph. `graph.get_nodes_by_status` keeps the full
rows and hands them out a page at a time instead.
"""

from __future__ import annotations

from openphysics.formatting import (
    format_graph_get_nodes_by_status,
    format_graph_index,
)
from openphysics.navigation import GraphIndexEntry, GraphIndexResult, GraphStatistics


def _index(entries_by_status: dict[str, list[GraphIndexEntry]]) -> GraphIndexResult:
    total = sum(len(entries) for entries in entries_by_status.values())
    return GraphIndexResult(
        statistics=GraphStatistics(
            total_stable_nodes=total,
            per_status={
                status: len(entries_by_status.get(status, []))
                for status in ("locked", "verified", "provisional")
            },
            flagged_count=sum(
                1
                for entries in entries_by_status.values()
                for entry in entries
                if entry.flagged
            ),
            root_count=1,
            leaf_count=1,
            pending_prenode_count=0,
        ),
        entries_by_status=entries_by_status,
    )


def _row(label: str, status: str, *, review="unreviewed", flagged=False):
    return GraphIndexEntry(
        label=label, status=status, review_state=review, flagged=flagged
    )


def _node(label: str, *, status="provisional", flagged=False):
    return {
        "label": label,
        "status": status,
        "flagged": flagged,
        "flag_reason": "unverified" if flagged else None,
        "description": f"{label} description",
        "tags": ["phi4"],
        "created_at": "2026-07-03T09:00:00Z",
        "updated_at": "2026-07-05T14:00:00Z",
    }


# ── graph.get_index ──────────────────────────────────────────────────────────


def test_index_rows_carry_the_label_alone() -> None:
    rendered = format_graph_index(_index({"locked": [_row("DIMREG", "locked")]}))
    assert "- DIMREG" in rendered
    assert "DIMREG description" not in rendered
    assert "tags=" not in rendered


def test_index_markers_render_only_where_set() -> None:
    rendered = format_graph_index(
        _index(
            {
                "provisional": [
                    _row("PLAIN", "provisional"),
                    _row("FLAGGED_ONE", "provisional", flagged=True),
                    _row("REVIEWED_ONE", "provisional", review="local_verified"),
                    _row(
                        "BOTH_ONE",
                        "provisional",
                        review="local_verified",
                        flagged=True,
                    ),
                ]
            }
        )
    )
    assert "- PLAIN\n" in rendered + "\n"
    assert "- FLAGGED_ONE [flagged]" in rendered
    assert "- REVIEWED_ONE [reviewed]" in rendered
    assert "- BOTH_ONE [flagged] [reviewed]" in rendered


def test_index_keeps_the_counts_header_and_status_grouping() -> None:
    rendered = format_graph_index(
        _index(
            {
                "locked": [_row("A", "locked")],
                "verified": [],
                "provisional": [_row("B", "provisional", flagged=True)],
            }
        )
    )
    lines = rendered.splitlines()
    assert lines[0] == "Graph Index"
    assert lines[1] == "Stable nodes: 2 (locked=1, verified=0, provisional=1)"
    assert lines[2] == "Flagged: 1; roots: 1; leaves: 1; pending prenode: 0"
    assert "Locked:" in lines
    assert "Provisional:" in lines
    assert "Verified:" not in lines  # empty group elides; the header carries the 0


def test_index_of_a_large_graph_stays_compact() -> None:
    entries = [_row(f"NODE_{index:03d}", "provisional") for index in range(400)]
    rendered = format_graph_index(_index({"provisional": entries}))
    assert len(rendered.splitlines()) == 400 + 4  # header (3) + status heading
    assert len(rendered) < 8 * 1024


# ── graph.get_nodes_by_status ────────────────────────────────────────────────


def test_short_listing_renders_without_paging_clauses() -> None:
    nodes = [_node("A"), _node("B")]
    rendered = format_graph_get_nodes_by_status(
        nodes, status="provisional", total=2, offset=0
    )
    assert rendered.splitlines()[0] == "Nodes by Status (provisional)"
    assert "showing" not in rendered
    assert "Next page" not in rendered
    assert "End of list" not in rendered
    # Rows keep their full summary content.
    assert "A description" in rendered
    assert "tags=phi4" in rendered


def test_first_page_states_the_span_and_points_at_the_next_call() -> None:
    nodes = [_node(f"N{index}") for index in range(50)]
    rendered = format_graph_get_nodes_by_status(
        nodes, status="provisional", total=137, offset=0
    )
    assert rendered.splitlines()[0] == (
        "Nodes by Status (provisional): 137 total, showing 1–50 (label order)"
    )
    assert rendered.endswith(
        "Next page: graph.get_nodes_by_status(status='provisional', offset=50)"
    )


def test_second_page_counts_from_its_offset() -> None:
    nodes = [_node(f"N{index}") for index in range(50)]
    rendered = format_graph_get_nodes_by_status(
        nodes, status="provisional", total=137, offset=50
    )
    assert rendered.splitlines()[0] == (
        "Nodes by Status (provisional): 137 total, showing 51–100 (label order)"
    )
    assert rendered.endswith(
        "Next page: graph.get_nodes_by_status(status='provisional', offset=100)"
    )


def test_last_page_ends_the_walk() -> None:
    nodes = [_node(f"N{index}") for index in range(37)]
    rendered = format_graph_get_nodes_by_status(
        nodes, status="provisional", total=137, offset=100
    )
    assert rendered.splitlines()[0] == (
        "Nodes by Status (provisional): 137 total, showing 101–137 (label order)"
    )
    assert rendered.endswith("End of list")
    assert "Next page" not in rendered


def test_offset_past_the_end_reports_the_end() -> None:
    rendered = format_graph_get_nodes_by_status(
        [], status="provisional", total=137, offset=200
    )
    assert rendered == (
        "Nodes by Status (provisional): 137 total (label order)\nEnd of list"
    )


def test_flagged_filter_pages_identically() -> None:
    nodes = [_node(f"N{index}", flagged=True) for index in range(50)]
    rendered = format_graph_get_nodes_by_status(
        nodes, status="provisional", flagged=True, total=60, offset=0
    )
    assert rendered.splitlines()[0] == (
        "Nodes by Status (provisional, flagged): 60 total, showing 1–50 (label order)"
    )
    assert rendered.endswith(
        "Next page: graph.get_nodes_by_status(status='provisional', flagged=True, "
        "offset=50)"
    )


def test_unfiltered_listing_pages_without_a_status_argument() -> None:
    nodes = [_node(f"N{index}") for index in range(50)]
    rendered = format_graph_get_nodes_by_status(nodes, total=120, offset=0)
    assert rendered.splitlines()[0] == (
        "Nodes by Status: 120 total, showing 1–50 (label order)"
    )
    assert rendered.endswith("Next page: graph.get_nodes_by_status(offset=50)")


def test_empty_result_keeps_the_none_render() -> None:
    rendered = format_graph_get_nodes_by_status([], status="locked", total=0, offset=0)
    assert rendered == "Nodes by Status (locked): none."
