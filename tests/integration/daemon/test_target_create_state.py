"""``POST /target/create`` writes a draft, and a `ready` payload owes deliverables.

The endpoint used to write `state=ready` with no deliverables check, so a target
the panels could not produce — ready with nothing to produce — was one CLI call
away. The default is now `draft`, and
a payload that asks for `ready` outright faces the rule the `draft → ready` edge
applies, from one definition.

A new target's `make_plan_if_none_present` follows the project setting on both
creation paths — this route and the agent's `target.propose`.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.mcp import target_tools
from openphysics.service import BackendService


def _client(project_root: Path) -> tuple[BackendService, TestClient]:
    service = BackendService(project_root)
    service.initialize_project()
    return service, TestClient(create_app(service=service))


def test_create_writes_a_draft(project_root: Path) -> None:
    service, client = _client(project_root)

    response = client.post("/target/create", json={"label": "Warm-up"})

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["target"]["state"] == "draft"
    assert service.store.target_get(body["target"]["id"])["state"] == "draft"


def test_a_ready_payload_with_deliverables_is_written_ready(project_root: Path) -> None:
    service, client = _client(project_root)

    response = client.post(
        "/target/create",
        json={"label": "Warm-up", "state": "ready", "deliverables": ["a node"]},
    )

    assert response.json()["target"]["state"] == "ready"


def test_a_ready_payload_without_deliverables_is_refused(project_root: Path) -> None:
    """The same refusal `draft → ready` raises, and no row is written."""
    service, client = _client(project_root)

    response = client.post(
        "/target/create", json={"label": "Warm-up", "state": "ready"}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert body["errors"][0]["message"] == (
        "Cannot ready target 'Warm-up': it has no deliverables. "
        "Add at least one deliverable before readying it for dispatch."
    )
    assert service.store.list_targets() == []


def test_blank_deliverables_do_not_satisfy_the_gate(project_root: Path) -> None:
    """The store normalizes the list (trim / drop-empty), so a whitespace entry
    would be dropped after the check had already passed on it."""
    _, client = _client(project_root)

    response = client.post(
        "/target/create",
        json={"label": "Warm-up", "state": "ready", "deliverables": ["  "]},
    )

    assert response.json()["ok"] is False


def test_a_bare_string_deliverable_reads_as_one_item(project_root: Path) -> None:
    """The route reads emptiness through the store's own normalizer, so a bare
    string is the one item the insert will store, not nothing."""
    service, client = _client(project_root)

    response = client.post(
        "/target/create",
        json={"label": "Warm-up", "state": "ready", "deliverables": "a node"},
    )

    body = response.json()
    assert body["ok"] is True
    assert body["target"]["state"] == "ready"
    assert service.store.target_get(body["target"]["id"])["deliverables"] == ["a node"]


def test_a_new_target_inherits_the_project_make_plan_setting(project_root: Path) -> None:
    """The project setting is the default for new targets; each target then
    carries its own copy."""
    service, client = _client(project_root)
    assert client.post("/target/create", json={"label": "On"}).json()["target"][
        "make_plan_if_none_present"
    ] is True

    service.patch_config_setting(
        path="workflow.make_plan_if_none_present", value=False, actor="human"
    )

    off = client.post("/target/create", json={"label": "Off"}).json()["target"]
    assert off["make_plan_if_none_present"] is False
    # An explicit value still wins over the project default.
    named = client.post(
        "/target/create",
        json={"label": "Named", "make_plan_if_none_present": True},
    ).json()["target"]
    assert named["make_plan_if_none_present"] is True


def test_a_proposed_target_inherits_the_project_make_plan_setting(
    project_root: Path,
) -> None:
    """`target.propose` is the agent's only creation path, so the project
    setting has to reach it too: the tool names no default of its own and the
    store resolves it."""
    service, _ = _client(project_root)
    service.patch_config_setting(
        path="workflow.make_plan_if_none_present", value=False, actor="human"
    )

    target_tools.target_propose(service, label="Proposed")
    proposed = service.store.target_get(service.resolve_target("Proposed"))
    assert proposed["make_plan_if_none_present"] is False

    # An explicit value still wins over the project default.
    target_tools.target_propose(service, label="Named", make_plan_if_none_present=True)
    named = service.store.target_get(service.resolve_target("Named"))
    assert named["make_plan_if_none_present"] is True
