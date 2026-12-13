"""An agent's `setting.set_config`: the settings that always stage, and a
group's value taken apart into its settings.

The eight `workflow` settings that hand the agents a decision of the user's,
open flagged verified nodes to them or set how much review the work gets, and
every setting under `integration`, stage for the user's accept whatever the
gate says and whatever value is in force. A mapping written to a group of
settings gives one outcome a setting, each applied, staged or rejected as the
same path written alone would be.
The user-global layer is isolated by the autouse fixture.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from openphysics.project import DEFAULT_CONFIG
from openphysics.service import BackendService

_WORKFLOW_ALWAYS_STAGED = (
    "workflow.auto_target",
    "workflow.auto_guidance",
    "workflow.auto_node_edits",
    "workflow.auto_flag_clearing",
    "workflow.full_auto",
    "workflow.flag_repair_mode",
    "workflow.max_rounds",
    "workflow.verdict_threshold",
)

#: The value an agent's write proposes, where it is no switch turned on.
_WORKFLOW_VALUES: dict[str, Any] = {
    "workflow.max_rounds": 0,
    "workflow.verdict_threshold": "MINOR",
}


def _changed(default: Any) -> Any:
    """A value other than ``default`` that the setting's validator accepts."""
    if isinstance(default, bool):
        return not default
    return "/bin/sh"


_ALWAYS_STAGED: dict[str, Any] = {
    **{path: _WORKFLOW_VALUES.get(path, True) for path in _WORKFLOW_ALWAYS_STAGED},
    **{
        f"integration.{key}": _changed(default)
        for key, default in DEFAULT_CONFIG["integration"].items()
    },
}


def _service(root: Path) -> BackendService:
    root.mkdir(parents=True, exist_ok=True)
    (root / ".git").mkdir(exist_ok=True)
    service = BackendService(root)
    service.initialize_project()
    return service


def _effective(service: BackendService, dotted: str) -> Any:
    cursor: Any = service.get_settings()
    for part in dotted.split("."):
        cursor = cursor[part]
    return cursor


def _outcomes(service: BackendService, values: dict[str, Any]) -> list[tuple]:
    return [
        (row["path"], row["status"])
        for row in service.set_config(values=values, actor="agent")["outcomes"]
    ]


def _pending(service: BackendService) -> dict[str, Any]:
    pending = service.get_pending_config_edit()
    return dict(pending["fields"]) if pending else {}


def _standing_clearable_flag(service: BackendService, label: str) -> None:
    service.store.store_node(
        label=label, description="d", content="c",
        variables_introduced=[], variables_used=[], assumptions=[], actor="human",
    )
    service.store.judge_node(verdict="WARNING", feedback="broken", label=label)
    service.store.judge_node(verdict="NOISSUE", feedback="fixed", label=label)
    with service.store._write_transaction() as conn:
        conn.execute(
            "UPDATE node_review_judgments SET created_at = "
            "strftime('%Y-%m-%dT%H:%M:%SZ', created_at, '+5 seconds')"
        )
    assert service.store.get_node(label).node.flagged


# --- the settings that always stage ------------------------------------------


def _settings(default: Any, prefix: str = "") -> list[str]:
    """Every setting of the defaults: a path whose default is no group."""
    paths: list[str] = []
    for key, value in default.items():
        dotted = f"{prefix}{key}"
        if isinstance(value, dict) and value:
            paths.extend(_settings(value, f"{dotted}."))
        else:
            paths.append(dotted)
    return paths


def test_the_set_is_the_eight_workflow_settings_and_every_integration_setting() -> None:
    assert BackendService._AGENT_ALWAYS_STAGES == frozenset(
        {*_WORKFLOW_ALWAYS_STAGED, "integration"}
    )
    assert {
        path
        for path in _settings(DEFAULT_CONFIG)
        if BackendService._agent_write_always_stages(path)
    } == set(_ALWAYS_STAGED)
    assert len(_ALWAYS_STAGED) == 14


@pytest.mark.parametrize(("path", "value"), sorted(_ALWAYS_STAGED.items()))
def test_an_agent_write_stages_on_a_fresh_project(project_root, path, value) -> None:
    service = _service(project_root)
    before = _effective(service, path)

    assert _outcomes(service, {path: value}) == [(path, "staged")]
    assert _effective(service, path) == before
    assert _pending(service) == {path: value}


@pytest.mark.parametrize("path", sorted(_ALWAYS_STAGED))
def test_a_write_at_the_value_in_force_stages(project_root, path) -> None:
    service = _service(project_root)
    in_force = _effective(service, path)
    assert _outcomes(service, {path: in_force}) == [(path, "staged")]


def test_a_write_that_lowers_one_a_person_raised_stages(project_root) -> None:
    """The person's decision is at user scope, which the gate does not read, so
    nothing but the rule stages the agent's write."""
    service = _service(project_root)
    service.patch_config_setting(path="workflow.full_auto", value=True, scope="user")
    assert service.store.config_update_gate("workflow.full_auto") == "apply"

    assert _outcomes(service, {"workflow.full_auto": False}) == [
        ("workflow.full_auto", "staged")
    ]
    assert _effective(service, "workflow.full_auto") is True


def test_a_second_write_overwrites_the_staged_value_and_the_item_stays(
    project_root,
) -> None:
    service = _service(project_root)
    service.set_config(values={"integration.uv_path": "/opt/a/uv"}, actor="agent")
    service.set_config(values={"integration.uv_path": "/opt/b/uv"}, actor="agent")

    assert _pending(service) == {"integration.uv_path": "/opt/b/uv"}
    assert any(
        item["type"] == "config_pending_edit" or "config_pending_edit" in item["id"]
        for item in service.get_attention()["items"]
    )
    assert _effective(service, "integration.uv_path") is None


def test_accepted_it_applies_under_the_users_name_and_sweeps(project_root) -> None:
    service = _service(project_root)
    _standing_clearable_flag(service, "SWEPT")

    assert _outcomes(service, {"workflow.auto_flag_clearing": True}) == [
        ("workflow.auto_flag_clearing", "staged")
    ]
    assert service.store.get_node("SWEPT").node.flagged is True

    assert service.resolve_pending_config_edit(accept=True)["ok"] is True
    assert _effective(service, "workflow.auto_flag_clearing") is True
    applied = [
        row.actor
        for row in service.store.get_change_log(limit=200, target_kinds=["config"])
        if row.target_id == "workflow.auto_flag_clearing" and row.operation == "update"
    ]
    assert applied == ["human"]
    assert service.store.get_node("SWEPT").node.flagged is False


@pytest.mark.parametrize("path", ["workflow.auto_flag_clearing", "workflow.full_auto"])
def test_an_accepted_raise_of_flag_clearing_answers_with_the_sweep(
    project_root, path
) -> None:
    service = _service(project_root)
    _standing_clearable_flag(service, "SWEPT")
    service.set_config(values={path: True}, actor="agent")

    answer = service.resolve_pending_config_edit(accept=True)

    assert answer["ok"] is True
    assert answer["agent_flag_clearing_sweep"] == {"cleared": ["SWEPT"]}
    assert service.store.get_node("SWEPT").node.flagged is False


@pytest.mark.parametrize(
    "staged",
    [
        {"workflow.auto_flag_clearing": True, "workflow.max_rounds": 6},
        {"digester.notes_enabled": False, "workflow.auto_flag_clearing": True},
    ],
    ids=["a field after the raise", "a field before the raise"],
)
def test_the_accept_keeps_the_sweep_beside_another_staged_field(
    project_root, staged
) -> None:
    service = _service(project_root)
    _standing_clearable_flag(service, "SWEPT")
    service.store.stage_config_edit(staged, actor="agent")

    answer = service.resolve_pending_config_edit(accept=True)

    assert answer["ok"] is True
    assert answer["agent_flag_clearing_sweep"] == {"cleared": ["SWEPT"]}
    assert service.store.get_node("SWEPT").node.flagged is False


def test_the_accept_route_answers_with_the_sweep(project_root) -> None:
    from fastapi.testclient import TestClient

    from openphysics.daemon import create_app

    service = _service(project_root)
    _standing_clearable_flag(service, "SWEPT")
    service.set_config(values={"workflow.full_auto": True}, actor="agent")
    client = TestClient(create_app(project_root=project_root))

    token = client.get("/settings/pending-edit").json()["pending_edit"]["edit_token"]
    response = client.post(
        "/settings/pending-edit", json={"accept": True, "edit_token": token}
    )

    assert response.status_code == 200
    assert response.json()["agent_flag_clearing_sweep"] == {"cleared": ["SWEPT"]}


@pytest.mark.parametrize(
    ("before", "staged"),
    [
        ({}, {"workflow.auto_node_edits": True}),
        ({"workflow.auto_flag_clearing": True}, {"workflow.full_auto": True}),
    ],
    ids=["another setting", "flag clearing already on"],
)
def test_an_accept_that_raises_no_flag_clearing_carries_no_sweep(
    project_root, before, staged
) -> None:
    service = _service(project_root)
    for path, value in before.items():
        service.patch_config_setting(path=path, value=value)
    service.set_config(values=staged, actor="agent")

    answer = service.resolve_pending_config_edit(accept=True)

    assert answer["ok"] is True
    assert "agent_flag_clearing_sweep" not in answer


def test_rejected_it_is_discarded(project_root) -> None:
    service = _service(project_root)
    service.set_config(values={"workflow.auto_node_edits": True}, actor="agent")
    assert service.resolve_pending_config_edit(accept=False)["ok"] is True
    assert service.get_pending_config_edit() is None
    assert _effective(service, "workflow.auto_node_edits") is False


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        ("workflow.full_auto", "yes", "workflow.full_auto expects a boolean."),
        ("integration.uv_path", 5, "integration.uv_path expects a string or null."),
    ],
)
def test_an_invalid_value_is_rejected_at_the_write(project_root, path, value, message) -> None:
    service = _service(project_root)
    [row] = service.set_config(values={path: value}, actor="agent")["outcomes"]
    assert (row["status"], row["message"]) == ("rejected", message)
    assert service.get_pending_config_edit() is None


def test_workflow_max_rounds_stages_and_the_value_in_force_stands(project_root) -> None:
    service = _service(project_root)
    assert _outcomes(service, {"workflow.max_rounds": 6}) == [
        ("workflow.max_rounds", "staged")
    ]
    assert _effective(service, "workflow.max_rounds") == 4
    assert _pending(service) == {"workflow.max_rounds": 6}


def test_workflow_labels_locked_applies_at_once(project_root) -> None:
    service = _service(project_root)
    assert _outcomes(service, {"workflow.labels_locked": False}) == [
        ("workflow.labels_locked", "applied")
    ]
    assert _effective(service, "workflow.labels_locked") is False


def test_an_agents_staged_settings_go_in_as_one_staging_call(
    project_root, monkeypatch
) -> None:
    service = _service(project_root)
    store = service.store
    calls: list[dict[str, Any]] = []
    original = store.stage_config_edit

    def counted(fields, **kwargs):
        calls.append(dict(fields))
        return original(fields, **kwargs)

    monkeypatch.setattr(store, "stage_config_edit", counted)
    revision = store.get_revision("settings")

    assert _outcomes(
        service,
        {
            "workflow": {"full_auto": True, "auto_target": True},
            "integration.uv_path": "/bin/sh",
        },
    ) == [
        ("workflow.full_auto", "staged"),
        ("workflow.auto_target", "staged"),
        ("integration.uv_path", "staged"),
    ]
    assert calls == [
        {
            "workflow.full_auto": True,
            "workflow.auto_target": True,
            "integration.uv_path": "/bin/sh",
        }
    ]
    assert store.get_revision("settings") == revision + 1


@pytest.mark.parametrize(("path", "value"), sorted(_ALWAYS_STAGED.items()))
def test_a_persons_write_applies_at_once(project_root, path, value) -> None:
    service = _service(project_root)
    service.patch_config_setting(path=path, value=value, actor="human")
    assert _effective(service, path) == value


@pytest.mark.parametrize(
    "path", ["workflow.autopilot", "workflow.allow_agent_flag_clearing", "workflow.repair_mode"]
)
def test_the_retired_names_stay_unknown(project_root, path) -> None:
    service = _service(project_root)
    [row] = service.set_config(values={path: True}, actor="agent")["outcomes"]
    assert row["status"] == "rejected"
    assert "unknown config path" in row["message"]


# --- spellings ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("values", "path"),
    [
        ({".workflow.full_auto": True}, "workflow.full_auto"),
        ({"workflow..full_auto.": True}, "workflow.full_auto"),
        ({"workflow.": {"full_auto": True}}, "workflow.full_auto"),
        ({"workflow": {"full_auto.": True}}, "workflow.full_auto"),
        ({"integration": {"uv_path": "/bin/sh"}}, "integration.uv_path"),
    ],
)
def test_every_spelling_stages(project_root, values, path) -> None:
    service = _service(project_root)
    assert _outcomes(service, values) == [(path, "staged")]
    assert list(_pending(service)) == [path]


def test_a_key_that_names_nothing_reaches_no_setting(project_root) -> None:
    service = _service(project_root)
    before = service.get_settings()
    [row] = service.set_config(
        values={"workflow": {"": {"auto_node_edits": True}}}, actor="agent"
    )["outcomes"]
    assert row["status"] == "rejected"
    assert "unknown config path" in row["message"]
    assert service.get_settings() == before
    assert service.get_pending_config_edit() is None


def test_an_unknown_key_in_a_group_is_an_unknown_path(project_root) -> None:
    service = _service(project_root)
    [row] = service.set_config(
        values={"workflow": {"autopilot": True}}, actor="agent"
    )["outcomes"]
    assert (row["path"], row["status"]) == ("workflow.autopilot", "rejected")
    assert row["message"] == "unknown config path: 'workflow.autopilot'."


# --- the agent's batch -------------------------------------------------------


def test_a_group_gives_a_row_a_setting_in_the_mappings_order(project_root) -> None:
    service = _service(project_root)
    assert _outcomes(service, {"workflow": {"labels_locked": False, "full_auto": True}}) == [
        ("workflow.labels_locked", "applied"),
        ("workflow.full_auto", "staged"),
    ]


@pytest.mark.parametrize(
    ("values", "row"),
    [
        (
            {"workflow": {"max_rounds": "banana"}},
            ("workflow.max_rounds", "rejected", "max_rounds must be an integer."),
        ),
        (
            {"workflow": {"autopilot": True}},
            ("workflow.autopilot", "rejected", "unknown config path: 'workflow.autopilot'."),
        ),
        (
            {"workflow": {}},
            ("workflow", "rejected", "workflow is a group of settings; the value names none."),
        ),
        ({"workflow": 5}, ("workflow", "rejected", "workflow expects an object.")),
        ({"capabilities": True}, ("capabilities", "rejected", "capabilities expects an object.")),
    ],
)
def test_each_case_gives_the_row_the_dotted_path_gives(project_root, values, row) -> None:
    service = _service(project_root)
    before = service.get_settings()
    [outcome] = service.set_config(values=values, actor="agent")["outcomes"]
    assert (outcome["path"], outcome["status"], outcome["message"]) == row
    assert service.get_settings() == before
    assert service.get_pending_config_edit() is None


def test_an_empty_group_inside_a_mapping_is_rejected_for_its_path_alone(project_root) -> None:
    service = _service(project_root)
    outcomes = service.set_config(
        values={"capabilities": {"python": {}, "literature": {"search_default_limit": 7}}},
        actor="agent",
    )["outcomes"]
    assert [(row["path"], row["status"]) for row in outcomes] == [
        ("capabilities.python", "rejected"),
        ("capabilities.literature.search_default_limit", "applied"),
    ]
    assert outcomes[0]["message"] == (
        "capabilities.python is a group of settings; the value names none."
    )
    assert _effective(service, "capabilities.literature.search_default_limit") == 7


def test_a_group_over_a_setting_the_user_decided_stages_that_setting(project_root) -> None:
    service = _service(project_root)
    service.patch_config_setting(
        path="workflow.review_threshold", value="SERIOUS", actor="human"
    )
    assert _outcomes(
        service,
        {"workflow": {"review_threshold": "MINOR", "knowledge_source_strictness": "graph-only"}},
    ) == [
        ("workflow.review_threshold", "staged"),
        ("workflow.knowledge_source_strictness", "applied"),
    ]
    assert _effective(service, "workflow.review_threshold") == "SERIOUS"
    assert _effective(service, "workflow.knowledge_source_strictness") == "graph-only"


def test_capabilities_and_one_capability_give_a_row_a_knob(project_root) -> None:
    service = _service(project_root)
    assert _outcomes(
        service,
        {
            "capabilities": {
                "literature": {"enabled": False, "user_agent": "agent-ua"},
                "cartography": {"suggest_when_unclustered_count_exceeds": 9},
            }
        },
    ) == [
        ("capabilities.literature.enabled", "applied"),
        ("capabilities.literature.user_agent", "staged"),
        ("capabilities.cartography.suggest_when_unclustered_count_exceeds", "applied"),
    ]
    assert _outcomes(
        service,
        {"capabilities.literature": {"search_default_limit": 3, "user_agent": "other-ua"}},
    ) == [
        ("capabilities.literature.search_default_limit", "applied"),
        ("capabilities.literature.user_agent", "staged"),
    ]
    assert _effective(service, "capabilities.literature.user_agent") is None
    assert _pending(service)["capabilities.literature.user_agent"] == "other-ua"


def test_the_kernel_pool_stages_a_knob_at_a_time(project_root) -> None:
    service = _service(project_root)
    assert _outcomes(
        service, {"capabilities.mathematica.kernel_pool": {"enabled": True, "count": 2}}
    ) == [
        ("capabilities.mathematica.kernel_pool.enabled", "staged"),
        ("capabilities.mathematica.kernel_pool.count", "staged"),
    ]
    assert _outcomes(service, {"capabilities.mathematica.kernel_pool.count": 3}) == [
        ("capabilities.mathematica.kernel_pool.count", "staged")
    ]
    assert _pending(service)["capabilities.mathematica.kernel_pool.count"] == 3


def test_a_mapping_three_groups_deep(project_root) -> None:
    service = _service(project_root)
    assert _outcomes(
        service,
        {
            "capabilities": {
                "mathematica": {"kernel_pool": {"count": 2}},
                "literature": {"include_abstracts": True},
            }
        },
    ) == [
        ("capabilities.mathematica.kernel_pool.count", "staged"),
        ("capabilities.literature.include_abstracts", "applied"),
    ]


def test_staff_and_search_weights_as_before(project_root) -> None:
    service = _service(project_root)
    assert _outcomes(
        service,
        {"staff": {"calculator": {"model": "haiku"}}, "search_weights": {"title": 2.0}},
    ) == [("staff", "staged"), ("search_weights", "applied")]
    assert service.get_settings()["search_weights"] == {"title": 2.0}


def test_a_batch_that_mixes_a_group_with_dotted_paths(project_root) -> None:
    service = _service(project_root)
    assert _outcomes(
        service,
        {
            "curator.poke_when_approved_prenodes_exceeds": 3,
            "summaries": {"flagged_display_cap": 2, "unclustered_display_cap": 5},
            "logging.max_file_mb": 4,
        },
    ) == [
        ("curator.poke_when_approved_prenodes_exceeds", "applied"),
        ("summaries.flagged_display_cap", "applied"),
        ("summaries.unclustered_display_cap", "applied"),
        ("logging.max_file_mb", "applied"),
    ]


def test_a_setting_named_twice_meets_the_gate_as_the_first_left_it(project_root) -> None:
    service = _service(project_root)
    path = "summaries.prenode_queue_display_cap"
    assert _outcomes(
        service, {"summaries": {"prenode_queue_display_cap": 3}, path: 5}
    ) == [(path, "applied"), (path, "staged")]
    assert _effective(service, path) == 3
    assert _pending(service) == {path: 5}


# --- a group and its dotted twin ---------------------------------------------


_TWINS = [
    (
        {"workflow": {"max_rounds": 3, "full_auto": True, "verdict_threshold": "MINOR"}},
        {"workflow.max_rounds": 3, "workflow.full_auto": True, "workflow.verdict_threshold": "MINOR"},
    ),
    (
        {"integration": {"uv_path": "/bin/sh", "serial_dispatch": True}},
        {"integration.uv_path": "/bin/sh", "integration.serial_dispatch": True},
    ),
    (
        {"capabilities": {"maple": {"enabled": False, "maple_command": ["m"]}, "literature": {"request_deadline_s": 5}}},
        {
            "capabilities.maple.enabled": False,
            "capabilities.maple.maple_command": ["m"],
            "capabilities.literature.request_deadline_s": 5,
        },
    ),
    (
        {"summaries": {"flagged_display_cap": 2}, "digester": {"notes_enabled": False}},
        {"summaries.flagged_display_cap": 2, "digester.notes_enabled": False},
    ),
]


def _audit(service: BackendService) -> list[tuple]:
    return [
        (row.target_id, row.operation, row.old_value, row.new_value, row.actor)
        for row in service.store.get_change_log(limit=500, target_kinds=["config"])
    ]


@pytest.mark.parametrize(("group", "dotted"), _TWINS)
def test_a_group_write_equals_its_dotted_twin(tmp_path, group, dotted) -> None:
    grouped = _service(tmp_path / "grouped")
    twin = _service(tmp_path / "twin")

    grouped_result = grouped.set_config(values=group, actor="agent")["outcomes"]
    twin_result = twin.set_config(values=dotted, actor="agent")["outcomes"]

    assert grouped_result == twin_result
    assert grouped.get_settings() == twin.get_settings()
    assert _pending(grouped) == _pending(twin)
    assert _audit(grouped) == _audit(twin)
