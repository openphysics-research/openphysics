"""Standing dependency cycles on the two serve-time surfaces.

The daemon tripwire logs a cycle for the owner; these are the surfaces an agent
and a user read. Both derive from ``navigation.find_dependency_cycles`` over the
whole adjacency at serve time — no cycle state is persisted, so a repaired edge
empties both on the next serve without anything having to retract a record.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def _node(service: BackendService, label: str, dependencies: list[str]) -> None:
    """Mint or rewrite one node — `_three_cycle` closes its cycle by rewriting
    the node it minted first, so this fixture writes on both paths."""
    service.store.store_node(
        label=label,
        description="d",
        content="c",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        dependencies=dependencies,
        may_update=True,
    )


def _three_cycle(service: BackendService) -> None:
    """A -> B -> C -> A, closed the only way the write path allows: the closing
    node is minted first and rewritten last."""
    _node(service, "C", [])
    _node(service, "B", ["C"])
    _node(service, "A", ["B"])
    _node(service, "C", ["A"])


def _subscription(service: BackendService) -> dict:
    return service._produce_subscription(
        "dependency_cycles",
        role="orchestrator",
        targets=[],
        scope=None,
    )


def _serve_state(service: BackendService) -> dict:
    state, _details = service._derive_serve_state(
        config=service.store.load_config(),
        role_set_key="orchestrator",
        session_id=None,
    )
    return state


def _cycle_items(service: BackendService) -> list[dict]:
    return [
        item
        for item in service.get_attention()["items"]
        if item["type"] == "dependency_cycle"
    ]


def test_a_three_node_cycle_reaches_the_subscription(project_root: Path) -> None:
    service = _service(project_root)
    _three_cycle(service)

    block = _subscription(service)

    assert block["status"] == "available"
    assert block["data"]["cycles"] == [{"path": ["A", "B", "C", "A"]}]


def test_a_three_node_cycle_raises_the_serve_state_flag(project_root: Path) -> None:
    service = _service(project_root)
    _three_cycle(service)

    assert _serve_state(service)["state.dependency_cycle_active"] is True


def test_a_three_node_cycle_raises_one_attention_item(project_root: Path) -> None:
    service = _service(project_root)
    _three_cycle(service)

    items = _cycle_items(service)

    assert len(items) == 1
    item = items[0]
    assert item["title"] == "Dependency cycle: A → B → C → A"
    assert item["body"] == (
        "Nodes on a cycle indicate logical inconsistency. The Curator repairs "
        "it by re-emitting the node whose dependency is wrong."
    )
    # Not dismissible: it leaves the list when the cycle clears, not when the
    # user waves it away.
    assert item["ackable"] is False
    assert item["tier"] == 1
    assert item["id"] == "dependency_cycle:A -> B -> C -> A"


def test_the_rendered_line_states_the_path(project_root: Path) -> None:
    from openphysics.formatting.status_assembly import assemble_status_render
    from openphysics.formatting.subscriptions import render_subscription

    service = _service(project_root)
    _three_cycle(service)
    block = _subscription(service)

    # Full form nests the row under the block heading; the row itself is the
    # same string the styled status render emits.
    assert [line.strip() for line in render_subscription(block)] == [
        "- dependency_cycles: 1 standing dependency cycle(s).",
        "- Dependency cycle: A -> B -> C -> A",
    ]
    rendered = assemble_status_render({"subscriptions": {"dependency_cycles": block}})
    assert "- Dependency cycle: A -> B -> C -> A" in rendered
    # act-now: the row groups under the render's "Act now:" header.
    assert "Act now:" in rendered


def test_repairing_the_edge_empties_both_surfaces(project_root: Path) -> None:
    service = _service(project_root)
    _three_cycle(service)
    assert _cycle_items(service)

    # Re-emit the node whose dependency is wrong, with the edge removed.
    _node(service, "C", [])

    block = _subscription(service)
    assert block["status"] == "empty"
    assert block["data"]["cycles"] == []
    assert _serve_state(service)["state.dependency_cycle_active"] is False
    assert _cycle_items(service) == []


def test_an_acyclic_graph_yields_nothing(project_root: Path) -> None:
    service = _service(project_root)
    _node(service, "C", [])
    _node(service, "B", ["C"])
    _node(service, "A", ["B"])

    block = _subscription(service)
    assert block["status"] == "empty"
    assert block["data"]["cycles"] == []
    assert block["summary"] == "No standing dependency cycles."
    assert _serve_state(service)["state.dependency_cycle_active"] is False
    assert _cycle_items(service) == []


def test_two_cycles_are_two_items_and_two_rows(project_root: Path) -> None:
    """One path per back edge, on both surfaces: repairing one edge leaves the
    other cycle standing, so each has to be nameable on its own."""
    service = _service(project_root)
    _three_cycle(service)
    _node(service, "E", [])
    _node(service, "D", ["E"])
    _node(service, "E", ["D"])

    paths = [entry["path"] for entry in _subscription(service)["data"]["cycles"]]
    assert paths == [["A", "B", "C", "A"], ["D", "E", "D"]]
    assert [item["title"] for item in _cycle_items(service)] == [
        "Dependency cycle: A → B → C → A",
        "Dependency cycle: D → E → D",
    ]
