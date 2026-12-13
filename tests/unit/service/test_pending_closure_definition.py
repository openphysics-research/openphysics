"""One `pending_closure` definition serves the dashboard and the frontier.

The contract defines pending closure as locally reviewed provisional nodes
still waiting on upstream trust closure. `navigation.get_frontier` implements
that test; the `review_blockers_summary` subscription and `/graph/statistics`
read the same frontier rather than recomputing a looser "every local_verified
provisional" count.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def _node(service: BackendService, label: str, dependencies: list[str]) -> None:
    service.store.store_node(
        label=label,
        description=label.lower(),
        content=rf"${label.lower()}$",
        dependencies=dependencies,
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
    )


def test_trusted_upstream_local_verified_node_is_not_pending_closure(
    project_root: Path,
) -> None:
    """A local_verified provisional whose only dependency is verified is not
    waiting on upstream trust, so no surface counts it."""
    service = _service(project_root)
    _node(service, "A", [])
    _node(service, "C", ["A"])
    # A has no dependencies: the review pass promotes it to verified.
    service.store.judge_node(label="A", verdict="NOISSUE", feedback="ok", actor="human")
    # C is direct-flagged, so an agent pass records the local review pass while
    # the flag blocks promotion — C stays provisional + local_verified with a
    # fully trusted upstream.
    service.store.flag_node(label="C", reason="needs work", actor="human")
    service.store.judge_node(label="C", verdict="NOISSUE", feedback="ok", actor="agent")

    assert service.navigation.get_frontier(kind="pending_closure") == []
    summary = service._subscription_review_blockers()
    assert summary["data"]["pending_closure"] == []
    assert summary["data"]["pending_closure_count"] == 0
    assert service.get_graph_statistics()["pending_closure_size"] == 0


def test_untrusted_upstream_local_verified_node_is_pending_closure(
    project_root: Path,
) -> None:
    """The positive case still reports on every surface."""
    service = _service(project_root)
    _node(service, "A", [])
    _node(service, "B", ["A"])
    # B's dependency A stays provisional/unreviewed, so B's pass leaves it
    # waiting on upstream trust closure.
    service.store.judge_node(label="B", verdict="NOISSUE", feedback="ok", actor="human")

    assert [
        entry.label for entry in service.navigation.get_frontier(kind="pending_closure")
    ] == ["B"]
    summary = service._subscription_review_blockers()
    assert summary["data"]["pending_closure"] == ["B"]
    assert summary["data"]["pending_closure_count"] == 1
    assert service.get_graph_statistics()["pending_closure_size"] == 1
