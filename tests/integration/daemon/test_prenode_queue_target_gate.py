"""One prenode queue, and its target gate reaches every consumer.

The queue had two implementations — `store.get_prenode_queue` and the
derivation in `navigation.py` — and only navigation's reached a caller who read
the warnings, so a signal added to the store's copy was written, tested, and
delivered to nobody. The
store's copy is gone; the target gate it carried is now navigation's, and this
pins it on all three consumers: the MCP tool, the HTTP route, and the
`prenode_queue*` state subscriptions.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.mcp import graph_tools
from openphysics.service import BackendService

WARNING = "Target is ready; curation runs once it completes."


def _seeded(project_root: Path) -> tuple[BackendService, str]:
    """One open prenode under a live target, and one under a concluded loop."""
    service = BackendService(project_root)
    service.initialize_project()
    target = service.store.target_create(
        label="Live loop", deliverables=["a node"], state="ready", actor="human"
    )
    concluded = service.store.target_create(
        label="Concluded loop", deliverables=["a node"], state="completed", actor="human"
    )
    service.store.store_prenode(
        label_stem="under target",
        description="emitted by the loop",
        content="sketch",
        target=target["id"],
    )
    service.store.store_prenode(
        label_stem="loose",
        description="its loop has concluded",
        content="sketch",
        target=concluded["id"],
    )
    return service, target["id"]


def _by_handle(entries) -> dict:
    return {entry.draft_handle: entry for entry in entries}


def test_the_gate_blocks_the_entry_and_says_why(project_root: Path) -> None:
    service, _ = _seeded(project_root)

    entries = _by_handle(service.navigation.get_prenode_queue())

    gated = entries["draft:UNDER_TARGET"]
    assert gated.dependency_state == "blocked"
    assert WARNING in gated.warnings
    # A prenode whose loop has concluded is not waiting on anything.
    loose = entries["draft:LOOSE"]
    assert loose.dependency_state == "ready"
    assert loose.warnings == []


def test_a_completed_target_releases_the_entry(project_root: Path) -> None:
    """Curation runs once the loop concludes, which is what the warning says."""
    service, target_id = _seeded(project_root)
    service.store.target_update(target_id, actor="human", label="Live loop")
    from openphysics.workflow.transitions import (
        queued_to_inflight,
        ready_to_queued,
        inflight_to_completed,
    )

    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")
    inflight_to_completed.apply(service.store, target_id, actor="system")

    entry = _by_handle(service.navigation.get_prenode_queue())["draft:UNDER_TARGET"]
    assert entry.dependency_state == "ready"
    assert entry.warnings == []


def test_the_gate_reaches_the_mcp_tool(project_root: Path) -> None:
    service, _ = _seeded(project_root)

    rendered = graph_tools.graph_get_prenode_queue(service)

    assert WARNING in rendered


def test_the_gate_reaches_the_http_route(project_root: Path) -> None:
    service, _ = _seeded(project_root)
    client = TestClient(create_app(service=service))

    payload = client.get("/prenode-queue").json()

    gated = next(
        row for row in payload if row["draft_handle"] == "draft:UNDER_TARGET"
    )
    assert gated["dependency_state"] == "blocked"
    assert WARNING in gated["warnings"]


def test_the_gate_reaches_the_subscription_whose_fields_are_unchanged(
    project_root: Path,
) -> None:
    service, _ = _seeded(project_root)
    # The subscription is role-declared, so it resolves against a composed
    # bundle: the seed roster's merged main carries the Orchestrator's set.
    service.compose_skills()

    status = service.get_workflow_status(role_set="orchestrator--assistant")
    block = status["subscriptions"]["prenode_queue_summary"]
    data = block["data"]

    assert set(data) == {"counts", "ready", "blocked"}
    assert set(data["counts"]) == {"open", "ready", "blocked", "resolved", "abandoned"}
    assert data["counts"]["open"] == 2
    assert data["counts"]["ready"] == 1
    assert data["counts"]["blocked"] == 1
    assert [row["draft_handle"] for row in data["ready"]] == ["draft:LOOSE"]
    assert data["ready"][0].keys() == {"draft_handle", "description"}
    assert [row["draft_handle"] for row in data["blocked"]] == ["draft:UNDER_TARGET"]
    assert data["blocked"][0].keys() == {
        "draft_handle",
        "blocking_draft_dependencies",
    }
