"""Unit tests for the :func:`build_compose_state` helper."""

from __future__ import annotations

from openphysics.skills.composer import build_compose_state


def test_workflow_toggles_map_to_state_namespace() -> None:
    settings = {
        "workflow": {
            "flag_repair_mode": True,
            "auto_node_edits": True,
            "auto_flag_clearing": False,
            "labels_locked": True,
        },
    }
    state = build_compose_state(settings, None)
    assert state.state["state.auto_flag_clearing"] is False
    assert state.state["state.labels_locked"] is True
    # Neither node-edit permission is a compose input: both are served at
    # get_status time, and the bundled text states the permission conditionally
    # ("unless the project allows agent node edits"), so it is true whichever
    # way either leaf is set. Composing one would buy no accuracy and cost a
    # stale bundle on every live thread until something forced a recompose.
    assert "state.flag_repair_mode" not in state.state
    assert "state.auto_node_edits" not in state.state


def test_top_level_state_block_namespaces_into_state_keys() -> None:
    settings = {"state": {"custom_flag": True}}
    state = build_compose_state(settings, None)
    assert state.state["state.custom_flag"] is True


def test_project_state_values_override_config() -> None:
    settings = {"workflow": {"labels_locked": False}}
    project_state = {
        "state.labels_locked": {"value": True, "source": "wizard", "updated_at": "t"},
    }
    state = build_compose_state(settings, project_state)
    assert state.state["state.labels_locked"] is True


def test_project_state_values_accepts_bare_values() -> None:
    """`get_state_value`-style raw payloads are accepted too."""
    state = build_compose_state({}, {"state.custom_flag": "on"})
    assert state.state["state.custom_flag"] == "on"


def test_staffing_derives_assignment_from_staff_entries() -> None:
    settings = {
        "staff": [
            {
                "uid": "main-1",
                "slot": "main",
                "enabled": True,
                "roles": ["assistant", "orchestrator"],
                "model": "opus",
            },
            {
                "uid": "sub-c",
                "slot": "subagent",
                "enabled": True,
                "roles": ["calculator"],
                "model": "sonnet",
            },
            {
                "uid": "sub-disabled",
                "slot": "subagent",
                "enabled": False,
                "roles": ["digester"],
            },
        ],
    }
    state = build_compose_state(settings, None)

    assert state.staffing["staffing.assistant.assignment"] == "main"
    assert state.staffing["staffing.orchestrator.assignment"] == "main"
    assert state.staffing["staffing.calculator.assignment"] == "subagent"
    # Disabled subagent: no row.
    assert "staffing.digester.assignment" not in state.staffing
    # No `staffing.<role>.mode` keys — the AO shape is the staffing, not a mode.
    assert not any(k.endswith(".mode") for k in state.staffing)
    # Model surfaces too.
    assert state.staffing["staffing.assistant.model"] == "opus"
    assert state.staffing["staffing.calculator.model"] == "sonnet"


def test_induced_critics_reach_staffing_keys() -> None:
    # #62: staffing keys derive from the post-induction staff plan, so a
    # user-staffed author surfaces its induced Critic's `staffing.<critic>.*`
    # key — not only the author's. Authors-only valid staffing (a main + two
    # subagent authors) induces calculator-critic + coder-critic.
    settings = {
        "staff": [
            {"uid": "main-1", "slot": "main", "enabled": True, "roles": ["orchestrator"]},
            {"uid": "main-2", "slot": "main", "enabled": True, "roles": ["assistant"]},
            {"uid": "sub-c", "slot": "subagent", "enabled": True, "roles": ["calculator"]},
            {"uid": "sub-cd", "slot": "subagent", "enabled": True, "roles": ["coder"]},
        ],
    }
    state = build_compose_state(settings, None)

    # Authors present (unchanged behavior).
    assert state.staffing["staffing.calculator.assignment"] == "subagent"
    assert state.staffing["staffing.coder.assignment"] == "subagent"
    # Induced critics now reach the predicate namespace.
    assert state.staffing["staffing.calculator-critic.assignment"] == "subagent"
    assert state.staffing["staffing.coder-critic.assignment"] == "subagent"


def test_kebab_case_role_ids_are_preserved_in_staffing_keys() -> None:
    # A user-staffed critic is a blocking staff-plan error (`build_staff_plan`
    # returns None), so build_compose_state falls back to raw-config key
    # formation. The fallback yields exactly the pre-induction author keys, so
    # a kebab-case role id like `calculator-critic` still reaches compose state.
    settings = {
        "staff": [
            {
                "uid": "sub-cc",
                "slot": "subagent",
                "enabled": True,
                "roles": ["calculator-critic"],
            }
        ],
    }
    state = build_compose_state(settings, None)
    assert state.staffing["staffing.calculator-critic.assignment"] == "subagent"


def test_empty_settings_yields_empty_compose_state() -> None:
    state = build_compose_state(None, None)
    assert state.state == {}
    assert state.staffing == {}
    assert state.brief == {}
    assert not state.startup_brief_has
