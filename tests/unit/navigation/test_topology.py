"""The dependency-order read behind ``graph.get_topology``.

Every stable node comes after all of its dependencies; among the components
whose dependencies are all listed, the one holding the smallest label comes
next; the nodes of a cycle come together where the cycle falls, marked. With
labels, the rows are those nodes and every untrusted node upstream of them, in
the same order.
"""

from __future__ import annotations

import random

import pytest

from openphysics.common import NodeRecord
from openphysics.errors import NotFoundError
from openphysics.navigation import NavigationEngine, get_topology


def _node(
    label: str,
    *dependencies: str,
    status: str = "provisional",
    review_state: str = "unreviewed",
    flagged: bool = False,
) -> NodeRecord:
    return NodeRecord(
        label=label,
        description=f"{label} description",
        content=f"${label}$",
        status=status,
        review_state=review_state,
        reviewed_at=None,
        reviewed_by=None,
        flagged=flagged,
        flag_reason="flagged" if flagged else None,
        created_at="2026-11-17T10:00:00Z",
        updated_at="2026-11-17T10:00:00Z",
        status_changed_at="2026-11-17T10:00:00Z",
        status_changed_by="agent",
        dependencies=list(dependencies),
        tags=[],
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
    )


class _Store:
    def __init__(self, nodes: list[NodeRecord]) -> None:
        self.nodes = nodes

    def list_nodes(self) -> list[NodeRecord]:
        return list(self.nodes)

    def get_node(self, label: str) -> NodeRecord | None:
        return next((node for node in self.nodes if node.label == label), None)

    def list_drafts(self, include_resolved: bool = False) -> list:
        return []

    def get_provenance_count(self, label: str) -> int:
        return 0


def _labels(store: _Store, labels: list[str] | None = None) -> list[str]:
    return [row.label for row in get_topology(store, labels)]


def _random_dag(rng: random.Random, size: int) -> list[NodeRecord]:
    """A DAG whose labels do not follow its edges: node ``i`` depends only on
    nodes of higher index, and the labels are a shuffled name per index."""
    names = [f"N{value:03d}" for value in rng.sample(range(1000), size)]
    nodes = []
    for index, name in enumerate(names):
        later = names[index + 1 :]
        dependencies = rng.sample(later, min(len(later), rng.randint(0, 3)))
        nodes.append(_node(name, *dependencies))
    return nodes


# ── the whole graph ──────────────────────────────────────────────────────────


def test_every_node_follows_each_of_its_dependencies() -> None:
    rng = random.Random(20261117)
    for _ in range(20):
        nodes = _random_dag(rng, 40)
        order = _labels(_Store(nodes))
        position = {label: index for index, label in enumerate(order)}
        assert sorted(order) == sorted(node.label for node in nodes)
        for node in nodes:
            for dependency in node.dependencies:
                assert position[dependency] < position[node.label]


def test_the_ready_component_with_the_smallest_label_comes_next() -> None:
    # M and Z are roots, B depends on M. Once M is listed, B is ready and comes
    # before Z; an order by depth would list both roots first.
    store = _Store([_node("Z"), _node("M"), _node("B", "M")])
    assert _labels(store) == ["M", "B", "Z"]


def test_a_root_with_a_smaller_label_comes_before_a_chain_it_is_not_on() -> None:
    # A depends on Z, and B is a root. B holds a smaller label than Z, so it
    # comes first; an order by the search's own finishing lists Z, A, B.
    store = _Store([_node("A", "Z"), _node("B"), _node("Z")])
    assert _labels(store) == ["B", "Z", "A"]


def test_a_cycle_is_ranked_by_its_smallest_label() -> None:
    # B1 and Z9 depend on each other, B1 also on A. Once A is listed, the cycle
    # and the root M5 are ready; the cycle holds B1, smaller than M5, so it
    # comes next. Ranked by its largest label, Z9, it would follow M5.
    store = _Store([_node("A"), _node("M5"), _node("B1", "Z9", "A"), _node("Z9", "B1")])
    assert _labels(store) == ["A", "B1", "Z9", "M5"]


def _rule(nodes: list[NodeRecord]) -> list[tuple[str, bool]]:
    """The order read plainly from its rule, with each label's cycle mark.

    A component is a label with every label it reaches and that reaches it
    back. Among the components whose dependencies are all listed, the one
    holding the smallest label comes next, its labels in label order; it is a
    cycle when it holds several labels or one that depends on itself.
    """
    present = {node.label for node in nodes}
    upstream = {
        node.label: {dependency for dependency in node.dependencies if dependency in present}
        for node in nodes
    }

    def reached_from(label: str) -> set[str]:
        reached: set[str] = set()
        pending = list(upstream[label])
        while pending:
            current = pending.pop()
            if current not in reached:
                reached.add(current)
                pending.extend(upstream[current])
        return reached

    reaches = {label: reached_from(label) for label in upstream}
    components = {
        frozenset({label} | {other for other in reaches[label] if label in reaches[other]})
        for label in upstream
    }
    listed: set[str] = set()
    order: list[tuple[str, bool]] = []
    while components:
        ready = [
            component
            for component in components
            if all(
                dependency in listed or dependency in component
                for member in component
                for dependency in upstream[member]
            )
        ]
        chosen = min(ready, key=min)
        cycle = len(chosen) > 1 or any(member in upstream[member] for member in chosen)
        order.extend((label, cycle) for label in sorted(chosen))
        listed |= chosen
        components.remove(chosen)
    return order


def test_the_order_is_the_rules_on_generated_graphs() -> None:
    # Small graphs with cycles, nodes that depend on themselves and
    # dependencies that are no stable node; labels drawn apart from the edges.
    rng = random.Random(20261117)
    for _ in range(300):
        size = rng.randint(1, 9)
        names = rng.sample([f"{letter}{digit}" for letter in "ABMQZ" for digit in range(10)], size)
        nodes = [
            _node(
                name,
                *(other for other in names if rng.random() < 0.25),
                *(["GONE"] if rng.random() < 0.1 else []),
            )
            for name in names
        ]
        rows = get_topology(_Store(nodes))
        assert [(row.label, row.cycle) for row in rows] == _rule(nodes)


def test_the_order_is_a_function_of_the_graph() -> None:
    rng = random.Random(7)
    nodes = _random_dag(rng, 60)
    expected = _labels(_Store(nodes))
    assert _labels(_Store(nodes)) == expected
    for _ in range(5):
        shuffled = list(nodes)
        rng.shuffle(shuffled)
        assert _labels(_Store(shuffled)) == expected


def test_prenodes_are_no_part_of_the_order() -> None:
    store = _Store(
        [
            _node("ROOT"),
            _node("draft:SKETCH", "ROOT", status="prenode"),
            _node("LEAF", "ROOT", "draft:SKETCH"),
        ]
    )
    rows = get_topology(store)
    assert [row.label for row in rows] == ["ROOT", "LEAF"]
    assert rows[1].dependencies == ["ROOT"]


def test_a_cycle_is_listed_together_at_its_place_and_marked() -> None:
    store = _Store(
        [
            _node("A"),
            _node("Q"),
            _node("Z"),
            _node("B", "Q"),
            _node("C1", "Q", "C2"),
            _node("C2", "C1"),
            _node("D", "C2"),
        ]
    )
    rows = get_topology(store)
    assert [row.label for row in rows] == ["A", "Q", "B", "C1", "C2", "D", "Z"]
    assert [row.label for row in rows if row.cycle] == ["C1", "C2"]


def test_a_node_downstream_of_a_cycle_follows_it_unmarked() -> None:
    store = _Store([_node("LOOP_A", "LOOP_B"), _node("LOOP_B", "LOOP_A"), _node("AFTER", "LOOP_A")])
    rows = get_topology(store)
    assert [row.label for row in rows] == ["LOOP_A", "LOOP_B", "AFTER"]
    assert [row.cycle for row in rows] == [True, True, False]
    assert rows[2].dependencies == ["LOOP_A"]


def test_a_node_that_depends_on_itself_is_a_cycle() -> None:
    rows = get_topology(_Store([_node("BASE"), _node("SELF", "SELF", "BASE")]))
    assert [(row.label, row.cycle) for row in rows] == [("BASE", False), ("SELF", True)]
    assert rows[1].dependencies == ["BASE", "SELF"]


def test_a_chain_of_two_thousand_nodes() -> None:
    # Deeper than the interpreter's recursion limit: the component search and
    # the walk of a label's upstream are iterative, as the module's other walks
    # are.
    size = 2000
    nodes = [
        _node(f"N{index:04d}", *([f"N{index + 1:04d}"] if index + 1 < size else []))
        for index in range(size)
    ]
    expected = [f"N{index:04d}" for index in reversed(range(size))]
    assert _labels(_Store(nodes)) == expected
    assert _labels(_Store(nodes), ["N0000"]) == expected


def test_a_provisional_node_with_no_review_pass_is_not_marked_reviewed() -> None:
    store = _Store(
        [
            _node("OPEN"),
            _node("PASSED", "OPEN", review_state="local_verified"),
        ]
    )
    rows = {row.label: row for row in get_topology(store)}
    assert (rows["OPEN"].status, rows["OPEN"].reviewed) == ("provisional", False)
    assert rows["PASSED"].reviewed is True


def test_a_row_carries_structure_only() -> None:
    store = _Store(
        [
            _node("ROOT", status="verified", review_state="local_verified"),
            _node("PASSED", "ROOT", review_state="local_verified"),
            _node("TIP", "ROOT", "PASSED", "PASSED", "GONE", flagged=True),
            _node("HELD", "ROOT", status="locked"),
        ]
    )
    rows = {row.label: row for row in get_topology(store)}
    assert (rows["ROOT"].status, rows["ROOT"].reviewed) == ("verified", False)
    assert (rows["PASSED"].status, rows["PASSED"].reviewed) == ("provisional", True)
    assert rows["TIP"].flagged is True
    assert rows["TIP"].dependencies == ["PASSED", "ROOT"]
    assert rows["ROOT"].dependencies == []
    assert rows["HELD"].status == "locked"


# ── with labels ──────────────────────────────────────────────────────────────


def _chain() -> _Store:
    """TOP → MID → BASE → GROUND, with MID trusted and BASE not."""
    return _Store(
        [
            _node("GROUND", status="verified"),
            _node("BASE", "GROUND"),
            _node("MID", "BASE", status="verified"),
            _node("TOP", "MID"),
        ]
    )


def test_an_untrusted_node_above_a_trusted_one_is_listed() -> None:
    assert _labels(_chain(), ["TOP"]) == ["BASE", "TOP"]


def test_a_trusted_upstream_node_is_not_listed() -> None:
    labels = _labels(_chain(), ["TOP"])
    assert "MID" not in labels
    assert "GROUND" not in labels


def test_a_label_that_is_itself_trusted_is_listed() -> None:
    assert _labels(_chain(), ["MID"]) == ["BASE", "MID"]


def test_trust_is_verified_or_locked_and_unflagged() -> None:
    store = _Store(
        [
            _node("V", status="verified"),
            _node("L", status="locked"),
            _node("VF", status="verified", flagged=True),
            _node("LF", status="locked", flagged=True),
            _node("PR", review_state="local_verified"),
            _node("P"),
            _node("GOAL", "V", "L", "VF", "LF", "PR", "P"),
        ]
    )
    assert _labels(store, ["GOAL"]) == ["LF", "P", "PR", "VF", "GOAL"]


def test_a_named_node_on_a_cycle_is_listed_with_its_cycle_marked() -> None:
    store = _Store(
        [
            _node("GROUND", status="verified"),
            _node("C1", "C2", "GROUND"),
            _node("C2", "C1"),
            _node("TOP", "C1"),
        ]
    )
    rows = get_topology(store, ["C1"])
    assert [(row.label, row.cycle) for row in rows] == [("C1", True), ("C2", True)]


def test_two_labels_share_their_upstream_once() -> None:
    store = _Store([_node("BASE"), _node("X", "BASE"), _node("Y", "BASE")])
    assert _labels(store, ["Y", "X", "Y"]) == ["BASE", "X", "Y"]


def test_a_scoped_listing_is_the_whole_order_restricted_to_its_rows() -> None:
    rng = random.Random(11)
    for _ in range(10):
        nodes = _random_dag(rng, 50)
        for node in nodes:
            if rng.random() < 0.4:
                node.status = "verified"
        whole = _labels(_Store(nodes))
        chosen = rng.sample([node.label for node in nodes], 3)
        scoped = _labels(_Store(nodes), chosen)
        assert scoped == [label for label in whole if label in set(scoped)]
        assert set(chosen) <= set(scoped)


def test_an_empty_label_list_is_the_whole_graph() -> None:
    assert _labels(_chain(), []) == _labels(_chain())


def test_an_unknown_label_is_the_missing_label_error() -> None:
    with pytest.raises(NotFoundError, match="'NOPE' not found"):
        get_topology(_chain(), ["TOP", "NOPE"])
    store = _Store([_node("ROOT"), _node("draft:SKETCH", status="prenode")])
    with pytest.raises(NotFoundError, match="'draft:SKETCH' not found"):
        get_topology(store, ["draft:SKETCH"])


def test_the_engine_serves_the_read() -> None:
    engine = NavigationEngine(_chain())
    assert [row.label for row in engine.get_topology(["TOP"])] == ["BASE", "TOP"]
    assert [row.label for row in engine.get_topology()] == ["GROUND", "BASE", "MID", "TOP"]
