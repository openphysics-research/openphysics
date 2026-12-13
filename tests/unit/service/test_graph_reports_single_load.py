"""The shadowing and assumption reports read the graph once.

Both reports ask a per-node context question of every node. They build one
:class:`~openphysics.navigation.ContextIndex` and query it, where they used to
call ``navigation.get_context`` — a whole-graph read each — per node. These
tests pin the answers against that per-node loop and pin the load count at one.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from openphysics.service import BackendService


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    store = service.store
    # A chain with re-introduced variables (shadowing) and assumptions that
    # accumulate downstream, plus a prenode both reports must skip.
    store.store_node(
        label="AXIOM",
        description="axiom",
        content="a",
        variables_introduced=["g", "x"],
        variables_used=[],
        assumptions=["weak coupling"],
    )
    store.store_node(
        label="LEMMA",
        description="lemma",
        content="l",
        dependencies=["AXIOM"],
        variables_introduced=["x", "y"],
        variables_used=["g"],
        assumptions=["flat space"],
    )
    store.store_node(
        label="THEOREM",
        description="theorem",
        content="t",
        dependencies=["LEMMA"],
        variables_introduced=["g", "z"],
        variables_used=["y"],
        assumptions=["weak coupling", "large N"],
    )
    store.store_node(
        label="ASIDE",
        description="aside",
        content="s",
        variables_introduced=["w"],
        variables_used=[],
        assumptions=[],
    )
    store.store_prenode(
        label_stem="candidate",
        description="prenode",
        content="S1) sketch",
        dependencies=["AXIOM"],
    )
    return service


def _shadowing_per_node(service: BackendService) -> list[dict[str, Any]]:
    """The report as a ``get_context``-per-node loop produced it."""
    rows = []
    for node in service.store.list_nodes():
        if node.status == "prenode":
            continue
        for warning in service.navigation.get_context(node.label).shadowing_warnings:
            rows.append(
                {
                    "shadowing_node": warning.introduced_here,
                    "original_definition_nodes": warning.upstream_sources,
                    "variable": warning.variable,
                }
            )
    return rows


def _assumptions_per_node(service: BackendService) -> list[dict[str, Any]]:
    """The report as a ``get_context``-per-node loop produced it."""
    report: dict[str, dict[str, Any]] = {}
    for node in service.store.list_nodes():
        if node.status == "prenode":
            continue
        for assumption in node.assumptions:
            report.setdefault(assumption, {"introduced_by": [], "used_by": []})
            report[assumption]["introduced_by"].append(node.label)
        for assumption in service.navigation.get_context(node.label).cumulative_assumptions:
            report.setdefault(assumption, {"introduced_by": [], "used_by": []})
            report[assumption]["used_by"].append(node.label)
    return [
        {
            "assumption": assumption,
            "introduced_by": sorted(set(values["introduced_by"])),
            "used_by": sorted(set(values["used_by"])),
        }
        for assumption, values in sorted(report.items())
    ]


def _count_loads(service: BackendService, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls = [0]
    real = service.store.list_nodes

    def counted():
        calls[0] += 1
        return real()

    monkeypatch.setattr(service.store, "list_nodes", counted)
    return calls


def test_shadowing_report_matches_the_per_node_loop(project_root: Path) -> None:
    service = _service(project_root)
    expected = _shadowing_per_node(service)
    assert service.get_shadowing_report() == expected
    # The fixture does surface shadowing, so the equality is not vacuous.
    assert {row["variable"] for row in expected} == {"x", "g"}


def test_assumption_report_matches_the_per_node_loop(project_root: Path) -> None:
    service = _service(project_root)
    expected = _assumptions_per_node(service)
    assert service.get_assumption_report() == expected
    assert [row["assumption"] for row in expected] == [
        "flat space",
        "large N",
        "weak coupling",
    ]


def test_reports_load_the_graph_once(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    calls = _count_loads(service, monkeypatch)

    service.get_shadowing_report()
    assert calls[0] == 1

    calls[0] = 0
    service.get_assumption_report()
    assert calls[0] == 1

    # The retired shape: one load for the node list plus one per stable node.
    calls[0] = 0
    _shadowing_per_node(service)
    assert calls[0] == 5


def test_context_index_answers_as_get_context_does(project_root: Path) -> None:
    service = _service(project_root)
    index = service.navigation.build_context_index()
    for label in ("AXIOM", "LEMMA", "THEOREM", "ASIDE"):
        assert index.get_context(label) == service.navigation.get_context(label)
