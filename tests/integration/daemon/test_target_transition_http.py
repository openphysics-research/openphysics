"""``POST /target/{id}/transition`` drives the target lifecycle (DF4-1).

The per-transition modules were implemented but had no caller, so targets
born ``ready``/``draft`` could never advance. This route is the single surface
for the agent/human-requestable edges (draft↔ready, re-dispatch, reopen). The
dispatch-flow edges (``ready → queued`` / ``queued → inflight``) and the terminal
verdicts (``inflight → completed | blocked``) are daemon-derived and refused here.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService
from openphysics.workflow.transitions import (
    inflight_to_completed,
    queued_to_inflight,
    ready_to_queued,
)


def _client(project_root: Path) -> tuple[BackendService, TestClient, str]:
    service = BackendService(project_root)
    service.initialize_project()
    target = service.store.target_create(label="X", state="ready", actor="human")
    return service, TestClient(create_app(service=service)), target["id"]


def test_transition_advances_requestable_edge(project_root: Path) -> None:
    # ready → draft (demote for editing) is an agent-requestable edge.
    service, client, target_id = _client(project_root)
    response = client.post(
        f"/target/{target_id}/transition", json={"to_state": "draft"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["target"]["state"] == "draft"
    assert service.store.target_get(target_id)["state"] == "draft"


def test_transition_refuses_daemon_owned_dispatch(project_root: Path) -> None:
    # ready → queued is daemon-derived (the get_status snapshot), not requestable.
    service, client, target_id = _client(project_root)
    response = client.post(
        f"/target/{target_id}/transition", json={"to_state": "queued"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert any("daemon-owned" in err["message"] for err in body["errors"])
    assert service.store.target_get(target_id)["state"] == "ready"


def test_transition_refuses_daemon_owned_verdict(project_root: Path) -> None:
    # Drive to inflight via the daemon-side modules, then verify the HTTP surface
    # refuses the inflight → completed verdict (decided on POST /subagent/stop).
    service, client, target_id = _client(project_root)
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")

    response = client.post(
        f"/target/{target_id}/transition", json={"to_state": "completed"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert any("daemon-owned" in err["message"] for err in body["errors"])
    assert service.store.target_get(target_id)["state"] == "inflight"


def test_transition_rejects_edge_absent_from_graph(project_root: Path) -> None:
    _, client, target_id = _client(project_root)
    # ready → completed is not an edge in the transition graph.
    response = client.post(
        f"/target/{target_id}/transition", json={"to_state": "completed"}
    )
    assert response.status_code == 200
    assert response.json()["ok"] is False


def test_transition_requires_to_state(project_root: Path) -> None:
    _, client, target_id = _client(project_root)
    response = client.post(f"/target/{target_id}/transition", json={})
    assert response.status_code == 400


def test_a_bumping_edit_carries_a_revision_warning_with_the_stranded_inventory(
    project_root: Path,
) -> None:
    # A bumping content edit supersedes the current revision's work. The
    # warning's payload is the inventory of what is now stranded — the half a
    # deliberate editor still does not know. No transition bumps, so the edit is
    # the only site that can carry this.
    service, client, target_id = _client(project_root)
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")
    service.store.upsert_communication(
        kind="brief",
        role_set="scout",
        target_id=target_id,
        revision=0,
        round=1,
        payload={"objective": "o", "shared_directory": "/w/shared-1"},
    )
    service.store.upsert_communication(
        kind="report",
        role_set="scout",
        target_id=target_id,
        revision=0,
        round=1,
        payload={"summary": "worked"},
    )
    # The dispatch is stopped first: an edit is refused while one is in motion.
    client.post(f"/target/{target_id}/transition", json={"to_state": "ready"})

    response = client.post(
        f"/target/{target_id}/update", json={"deliverables": ["reworked"]}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    warning = body["target"]["revision_warning"]
    assert "revision 1" in warning
    # The inventory, not merely the fact of the bump.
    assert "1 brief" in warning
    assert "1 report" in warning
    assert "1 working directory" in warning


def test_the_failed_dispatch_revert_bumps_nothing_and_says_nothing(
    project_root: Path,
) -> None:
    # The revert resets a dead dispatch; it supersedes nothing, so the revision
    # holds and there is no warning to carry.
    service, client, target_id = _client(project_root)
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")

    body = client.post(
        f"/target/{target_id}/transition", json={"to_state": "ready"}
    ).json()
    assert body["target"]["revision"] == 0
    assert "revision_warning" not in body["target"]


def test_the_retired_reopen_edges_return_the_error_envelope(
    project_root: Path,
) -> None:
    # `blocked → ready` and `completed → ready` are reached only through resume
    # or the re-ready of a bumping edit, so a raw request must refuse cleanly
    # rather than 500.
    service, client, target_id = _client(project_root)
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")
    inflight_to_completed.apply(service.store, target_id, actor="system")

    response = client.post(
        f"/target/{target_id}/transition", json={"to_state": "ready"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False
    assert "not an available edge" in str(body["errors"])
    assert service.store.target_get(target_id)["state"] == "completed"


def test_a_demote_transition_carries_no_revision_warning(
    project_root: Path,
) -> None:
    # ready → draft does not bump the revision, so it must stay silent —
    # otherwise the notice becomes noise the reader learns to ignore.
    _, client, target_id = _client(project_root)
    body = client.post(
        f"/target/{target_id}/transition", json={"to_state": "draft"}
    ).json()
    assert body["ok"] is True
    assert "revision_warning" not in body["target"]
