"""Verify ``POST /settings/workflow`` and ``POST /settings/workflow-features``.

Both endpoints were declared in ``daemon-api-contract.md`` §"Settings
And Guidance" but not implemented until later (the
dashboard's round-budget knob and workflow-feature toggles drive them). Both
must:

- Validate each accepted field through the shared wizard validator
  surface.
- Persist accepted fields to ``config.json``.
- Bump the ``settings`` revision so the SSE generator emits
  ``settings_changed``.
- Reject unknown fields with a 400.

``/settings/workflow`` accepts the v0.1 contract field set:
``max_rounds``, ``verdict_threshold``, ``knowledge_source_strictness``,
``make_plan_if_none_present`` — all under ``workflow``.
``plan_granularity`` / ``parallelism_budget`` / ``workflow_modules`` are
reserved for later phases. The split-AO / joint-AO choice is a staffing
edit via ``POST /settings/assistant-orchestrator``, not a workflow field.

``/settings/workflow-features`` accepts ``digester.notes_enabled``,
``digester.emit_prenodes``, ``cartography.enabled``, and
``cartography.suggest_when_unclustered_count_exceeds`` per
``daemon-api-contract.md`` §`POST /settings/workflow-features`. All four
keys feed compose-state predicates per `skill-authoring.md` §11.3.
Unknown keys are rejected.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService, settings_revision


def _initialized_client(project_root):
    backend = BackendService(project_root)
    backend.initialize_project()
    return TestClient(create_app(service=backend)), backend


def test_workflow_endpoint_persists_max_rounds(project_root) -> None:
    client, backend = _initialized_client(project_root)
    before = settings_revision(backend)
    response = client.post("/settings/workflow", json={"max_rounds": 7})
    assert response.status_code == 200, response.text
    assert backend.store.load_config()["workflow"]["max_rounds"] == 7
    assert settings_revision(backend) > before


def test_workflow_endpoint_persists_multiple_fields(project_root) -> None:
    client, backend = _initialized_client(project_root)
    response = client.post(
        "/settings/workflow",
        json={
            "max_rounds": 5,
            "verdict_threshold": "SERIOUS",
            "make_plan_if_none_present": False,
            "knowledge_source_strictness": "graph-only",
        },
    )
    assert response.status_code == 200, response.text
    workflow = backend.store.load_config()["workflow"]
    assert workflow["max_rounds"] == 5
    assert workflow["verdict_threshold"] == "SERIOUS"
    assert workflow["make_plan_if_none_present"] is False
    assert workflow["knowledge_source_strictness"] == "graph-only"


def test_workflow_endpoint_rejects_unknown_field(project_root) -> None:
    client, _ = _initialized_client(project_root)
    response = client.post("/settings/workflow", json={"unrelated": 1})
    assert response.status_code == 400
    assert "unknown" in response.json()["detail"].lower()


def test_workflow_endpoint_rejects_out_of_range_value(project_root) -> None:
    client, _ = _initialized_client(project_root)
    response = client.post("/settings/workflow", json={"max_rounds": -1})
    assert response.status_code == 400


def test_workflow_endpoint_and_a_persons_patch_write_a_zero_budget(project_root) -> None:
    """0 is the round budget that switches Critic review off; both of a
    person's surfaces write it."""
    client, backend = _initialized_client(project_root)
    response = client.post("/settings/workflow", json={"max_rounds": 0})
    assert response.status_code == 200, response.text
    assert backend.store.load_config()["workflow"]["max_rounds"] == 0

    client.post("/settings/workflow", json={"max_rounds": 4})
    response = client.post(
        "/settings/patch",
        json={"path": "workflow.max_rounds", "value": 0, "scope": "project"},
    )
    assert response.status_code == 200, response.text
    assert backend.store.load_config()["workflow"]["max_rounds"] == 0


def test_workflow_endpoint_empty_payload_is_noop(project_root) -> None:
    client, backend = _initialized_client(project_root)
    before = settings_revision(backend)
    response = client.post("/settings/workflow", json={})
    assert response.status_code == 200, response.text
    # Empty payload writes nothing and does not bump the revision.
    assert settings_revision(backend) == before


def test_workflow_endpoint_rejects_mode(project_root) -> None:
    """``mode`` is retired — the split-AO / joint-AO choice is a staffing edit,
    not a workflow setting. The workflow endpoint rejects it as unknown."""
    client, backend = _initialized_client(project_root)
    response = client.post("/settings/workflow", json={"mode": "joint-AO"})
    assert response.status_code == 400, response.text


def _main_role_sets(config) -> set[frozenset]:
    return {
        frozenset(m.get("roles") or ())
        for m in config.get("staff", [])
        if m.get("slot") == "main"
    }


def test_assistant_orchestrator_endpoint_flips_main_staffing(project_root) -> None:
    client, backend = _initialized_client(project_root)
    before = settings_revision(backend)

    # Default is joint-AO: one merged main member.
    assert _main_role_sets(backend.store.load_config()) == {
        frozenset({"assistant", "orchestrator"})
    }

    split = client.post("/settings/assistant-orchestrator", json={"value": "split"})
    assert split.status_code == 200, split.text
    assert _main_role_sets(backend.store.load_config()) == {
        frozenset({"assistant"}),
        frozenset({"orchestrator"}),
    }
    assert settings_revision(backend) > before

    joint = client.post("/settings/assistant-orchestrator", json={"value": "joint"})
    assert joint.status_code == 200, joint.text
    assert _main_role_sets(backend.store.load_config()) == {
        frozenset({"assistant", "orchestrator"})
    }

    bad = client.post("/settings/assistant-orchestrator", json={"value": "nonsense"})
    assert bad.status_code == 400, bad.text

    missing = client.post("/settings/assistant-orchestrator", json={})
    assert missing.status_code == 400, missing.text


def test_assistant_orchestrator_override_demotes_custom_main_role(project_root) -> None:
    """A non-AO role riding a main member (a custom config) is demoted to its own
    subagent on a flip — never silently unstaffed."""
    client, backend = _initialized_client(project_root)
    # Stage a custom main: the Orchestrator wears an extra Calculator role.
    config = backend.store.load_config()
    config["staff"] = [
        {"uid": "m", "slot": "main", "enabled": True,
         "roles": ["orchestrator", "calculator"], "model": None, "effort": None},
        {"uid": "a", "slot": "main", "enabled": True,
         "roles": ["assistant"], "model": None, "effort": None},
    ]
    backend.store.save_config(config)
    assert backend.assistant_orchestrator_shape() == "custom"

    resp = client.post("/settings/assistant-orchestrator", json={"value": "split"})
    assert resp.status_code == 200, resp.text
    after = backend.store.load_config()
    assert _main_role_sets(after) == {
        frozenset({"assistant"}),
        frozenset({"orchestrator"}),
    }
    # Calculator survived as its own subagent.
    assert any(
        m.get("slot") == "subagent" and m.get("roles") == ["calculator"]
        for m in after["staff"]
    )
    assert backend.assistant_orchestrator_shape() == "split"


def test_workflow_endpoint_rejects_reserved_field(project_root) -> None:
    """``plan_granularity`` / ``parallelism_budget`` / ``workflow_modules``
    are reserved by the contract for later phases (no consumer at v0.1).
    The endpoint must reject them rather than silently storing keys
    nothing will ever read."""
    client, _ = _initialized_client(project_root)
    for reserved in ("plan_granularity", "parallelism_budget", "workflow_modules"):
        response = client.post("/settings/workflow", json={reserved: "x"})
        assert response.status_code == 400, (
            f"workflow endpoint accepted reserved field {reserved} prematurely"
        )


def test_workflow_features_endpoint_persists_digester_notes_enabled(project_root) -> None:
    client, backend = _initialized_client(project_root)
    before = settings_revision(backend)
    response = client.post(
        "/settings/workflow-features", json={"digester.notes_enabled": False}
    )
    assert response.status_code == 200, response.text
    assert backend.store.load_config()["digester"]["notes_enabled"] is False
    assert settings_revision(backend) > before
    # Saved again at its value, the setting changes nothing and moves nothing.
    moved = settings_revision(backend)
    response = client.post(
        "/settings/workflow-features", json={"digester.notes_enabled": False}
    )
    assert response.status_code == 200, response.text
    assert settings_revision(backend) == moved


def test_workflow_features_endpoint_persists_digester_emit_prenodes(project_root) -> None:
    """``digester.emit_prenodes`` is named in the contract alongside
    ``notes_enabled``. The compose-state predicate consumer wired in
    The pipeline reads the value via `state.digester_emit_prenodes`."""
    client, backend = _initialized_client(project_root)
    before = settings_revision(backend)
    response = client.post(
        "/settings/workflow-features", json={"digester.emit_prenodes": False}
    )
    assert response.status_code == 200, response.text
    assert backend.store.load_config()["digester"]["emit_prenodes"] is False
    assert settings_revision(backend) > before
    # Saved again at its value, the setting changes nothing and moves nothing.
    moved = settings_revision(backend)
    response = client.post(
        "/settings/workflow-features", json={"digester.emit_prenodes": False}
    )
    assert response.status_code == 200, response.text
    assert settings_revision(backend) == moved


def test_workflow_features_endpoint_accepts_cartography_keys(project_root) -> None:
    """Enabling the Cartographer pipeline; ``cartography.enabled``
    (bool) and ``cartography.suggest_when_unclustered_count_exceeds``
    (int) are accepted workflow-feature keys per ``daemon-api-contract.md``
    §`POST /settings/workflow-features`."""
    client, backend = _initialized_client(project_root)

    response = client.post(
        "/settings/workflow-features", json={"cartography.enabled": False}
    )
    assert response.status_code == 200, response.text
    # The workflow-feature key keeps its short form; the value lives with the other
    # capability knobs at ``capabilities.cartography.*``.
    config = backend.store.load_config()
    assert config["capabilities"]["cartography"]["enabled"] is False

    response = client.post(
        "/settings/workflow-features",
        json={"cartography.suggest_when_unclustered_count_exceeds": 42},
    )
    assert response.status_code == 200, response.text
    config = backend.store.load_config()
    assert (
        config["capabilities"]["cartography"]["suggest_when_unclustered_count_exceeds"]
        == 42
    )


def test_workflow_features_endpoint_rejects_unknown_cartography_keys(project_root) -> None:
    """Unknown ``cartography.*`` keys are rejected so the dashboard cannot
    silently write knobs that have no compose-state consumer."""
    client, _ = _initialized_client(project_root)
    response = client.post(
        "/settings/workflow-features", json={"cartography.unknown_knob": True}
    )
    assert response.status_code == 400


def test_workflow_features_endpoint_rejects_non_boolean(project_root) -> None:
    client, _ = _initialized_client(project_root)
    response = client.post(
        "/settings/workflow-features", json={"digester.notes_enabled": "yes"}
    )
    assert response.status_code == 400
