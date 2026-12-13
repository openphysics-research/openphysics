"""The render of `graph.get_topology`, in each of its shapes.

A row is `N. LABEL [status] ← dependencies`, numbered by its place in the
whole listing; the heading states the count and, on a page short of the whole,
the span it shows; the last line points at the next call or ends the list.
"""

from __future__ import annotations

from openphysics.formatting import format_graph_get_topology
from openphysics.navigation import TopologyEntry


def _row(
    label: str,
    *dependencies: str,
    status: str = "provisional",
    reviewed: bool = False,
    flagged: bool = False,
    cycle: bool = False,
) -> TopologyEntry:
    return TopologyEntry(
        label=label,
        status=status,
        reviewed=reviewed,
        flagged=flagged,
        dependencies=list(dependencies),
        cycle=cycle,
    )


_PAGE = [
    _row("METRIC_ANSATZ", status="verified"),
    _row("EINSTEIN_EQS_REDUCED", "METRIC_ANSATZ", reviewed=True),
    _row("HORIZON_REGULARITY", "EINSTEIN_EQS_REDUCED", "METRIC_ANSATZ", flagged=True),
    _row("LOOP_A", "LOOP_B", cycle=True),
]


def test_a_page_of_the_whole_graph() -> None:
    rendered = format_graph_get_topology(_PAGE + [_row(f"N{i:02d}") for i in range(46)], total=253)
    lines = rendered.splitlines()
    assert lines[:5] == [
        "Topology: 253 stable nodes, showing 1–50 (dependency order)",
        "1. METRIC_ANSATZ [verified] ← (none)",
        "2. EINSTEIN_EQS_REDUCED [provisional, reviewed] ← METRIC_ANSATZ",
        "3. HORIZON_REGULARITY [provisional] [FLAGGED] ← EINSTEIN_EQS_REDUCED, METRIC_ANSATZ",
        "4. LOOP_A [provisional] [CYCLE] ← LOOP_B",
    ]
    assert lines[-1] == "Next page: graph.get_topology(offset=50)"
    assert len(lines) == 52


def test_a_graph_that_fits_one_page_has_no_span_and_no_last_line() -> None:
    rows = [_row(f"N{i:02d}") for i in range(12)]
    rendered = format_graph_get_topology(rows, total=12)
    lines = rendered.splitlines()
    assert lines[0] == "Topology: 12 stable nodes (dependency order)"
    assert lines[-1] == "12. N11 [provisional] ← (none)"
    assert len(lines) == 13


def test_one_stable_node() -> None:
    rendered = format_graph_get_topology([_row("ONLY")], total=1)
    assert rendered.splitlines()[0] == "Topology: 1 stable node (dependency order)"


def test_a_call_with_labels_names_them_and_counts_its_rows() -> None:
    rows = [_row("A"), _row("B", "A"), _row("C", "B"), _row("HORIZON_REGULARITY", "C")]
    rendered = format_graph_get_topology(rows, labels=["HORIZON_REGULARITY"], total=4)
    assert rendered.splitlines()[0] == (
        "Topology to reach HORIZON_REGULARITY: 4 nodes (dependency order)"
    )
    single = format_graph_get_topology([_row("X")], labels=["X"], total=1)
    assert single.splitlines()[0] == "Topology to reach X: 1 node (dependency order)"


def test_a_heading_names_three_labels_and_counts_the_rest() -> None:
    labels = ["E", "D", "C", "B", "A"]
    rows = [_row(label) for label in sorted(labels)]
    rendered = format_graph_get_topology(rows, labels=labels, total=5)
    assert rendered.splitlines()[0] == (
        "Topology to reach E, D, C (+2 more): 5 nodes (dependency order)"
    )
    three = format_graph_get_topology(rows[:3], labels=["C", "B", "A"], total=3)
    assert three.splitlines()[0] == "Topology to reach C, B, A: 3 nodes (dependency order)"


def test_the_next_call_carries_the_labels() -> None:
    rows = [_row(f"N{i:02d}") for i in range(50)]
    rendered = format_graph_get_topology(rows, labels=["HORIZON_REGULARITY"], total=120)
    assert rendered.splitlines()[0] == (
        "Topology to reach HORIZON_REGULARITY: 120 nodes, showing 1–50 (dependency order)"
    )
    assert rendered.endswith(
        "Next page: graph.get_topology(labels=['HORIZON_REGULARITY'], offset=50)"
    )
    several = format_graph_get_topology(rows, labels=["E", "D", "C", "B"], total=120)
    assert several.endswith(
        "Next page: graph.get_topology(labels=['E', 'D', 'C', 'B'], offset=50)"
    )


def test_a_second_page_counts_on_from_the_first() -> None:
    rows = [_row(f"N{i:03d}") for i in range(50, 100)]
    rendered = format_graph_get_topology(
        rows, labels=["HORIZON_REGULARITY"], total=120, offset=50
    )
    lines = rendered.splitlines()
    assert lines[0] == (
        "Topology to reach HORIZON_REGULARITY: 120 nodes, showing 51–100 (dependency order)"
    )
    assert lines[1] == "51. N050 [provisional] ← (none)"
    assert lines[-1] == (
        "Next page: graph.get_topology(labels=['HORIZON_REGULARITY'], offset=100)"
    )


def test_the_last_page_of_several_ends_the_list() -> None:
    rows = [_row(f"N{i:03d}") for i in range(100, 120)]
    rendered = format_graph_get_topology(rows, total=120, offset=100)
    lines = rendered.splitlines()
    assert lines[0] == "Topology: 120 stable nodes, showing 101–120 (dependency order)"
    assert lines[-1] == "End of list"
    assert "Next page" not in rendered


def test_an_offset_past_the_end_ends_the_list() -> None:
    assert format_graph_get_topology([], total=120, offset=200) == (
        "Topology: 120 stable nodes (dependency order)\nEnd of list"
    )
    assert format_graph_get_topology([], labels=["X"], total=3, offset=50) == (
        "Topology to reach X: 3 nodes (dependency order)\nEnd of list"
    )


def test_a_graph_with_no_stable_node() -> None:
    assert format_graph_get_topology([], total=0) == "Topology: no stable nodes."


def test_the_marks_of_a_row() -> None:
    rendered = format_graph_get_topology(
        [
            _row("HELD", status="locked"),
            _row("PASSED", reviewed=True),
            _row("TIP", flagged=True, cycle=True),
            _row("PLAIN"),
        ],
        total=4,
    )
    assert "1. HELD [locked] ← (none)" in rendered
    assert "2. PASSED [provisional, reviewed] ← (none)" in rendered
    assert "3. TIP [provisional] [FLAGGED] [CYCLE] ← (none)" in rendered
    assert "4. PLAIN [provisional] ← (none)" in rendered


def test_a_dependency_list_past_twelve_labels_counts_the_rest() -> None:
    twelve = [f"D{i:02d}" for i in range(12)]
    rendered = format_graph_get_topology(
        [_row("WIDE", *twelve, "D12", "D13", "D14"), _row("TWELVE", *twelve)], total=2
    )
    lines = rendered.splitlines()
    assert lines[1] == f"1. WIDE [provisional] ← {', '.join(twelve)} (+3 more)"
    assert lines[2] == f"2. TWELVE [provisional] ← {', '.join(twelve)}"
