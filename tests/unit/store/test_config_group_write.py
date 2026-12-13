"""A mapping written to a group of settings is the writing of its settings.

`_config_write_settings` takes a write apart; `store.patch_config`, the store's
one writer of a setting, validates each setting as it does one written alone
and writes all of them at once or none. The user-global layer is redirected to
a scratch file by the autouse ``_isolate_global_config`` fixture.
"""

from __future__ import annotations

import json

import pytest

from openphysics import global_config
from openphysics.errors import ValidationError
from openphysics.project import DEFAULT_CONFIG, ProjectPaths
from openphysics.service import BackendService
from openphysics.store.project_state import (
    ConfigSetting,
    _config_write_settings,
    _validate_config_value,
)


def _store(project_root):
    service = BackendService(project_root)
    service.initialize_project()
    return service.store


def _config_rows(store) -> list:
    return [
        row
        for row in store.get_change_log(limit=500, target_kinds=["config"])
        if row.operation in ("update", "update_user_scope")
    ]


def _paths(settings: list[ConfigSetting]) -> list[str]:
    return [setting.path for setting in settings]


# --- taking a write apart ----------------------------------------------------


def test_a_group_is_taken_apart_in_the_mappings_order_and_again_inside_a_group() -> None:
    settings = _config_write_settings(
        "capabilities",
        {
            "mathematica": {"kernel_pool": {"count": 2}, "enabled": False},
            "literature": {"search_default_limit": 7},
        },
    )
    assert _paths(settings) == [
        "capabilities.mathematica.kernel_pool.count",
        "capabilities.mathematica.enabled",
        "capabilities.literature.search_default_limit",
    ]
    assert [setting.value for setting in settings] == [2, False, 7]
    assert all(setting.exists for setting in settings)
    assert settings[0].default == 4


def test_a_joined_path_is_normalized_as_a_written_path_is() -> None:
    assert _config_write_settings("workflow.", {"full_auto.": True}) == [
        ConfigSetting("workflow.full_auto", True, True, False)
    ]
    assert _paths(_config_write_settings("capabilities", {"python.enabled": False})) == [
        "capabilities.python.enabled"
    ]


def test_a_key_that_normalizes_to_no_segment_names_no_setting() -> None:
    settings = _config_write_settings(
        "workflow", {"": {"auto_node_edits": True}, "max_rounds": 3}
    )
    assert settings == [
        ConfigSetting("workflow.", {"auto_node_edits": True}, False, None),
        ConfigSetting("workflow.max_rounds", 3, True, 4),
    ]


def test_where_one_mapping_names_a_setting_twice_the_later_value_holds() -> None:
    assert _config_write_settings("workflow", {"max_rounds": 3, "max_rounds.": 5}) == [
        ConfigSetting("workflow.max_rounds", 5, True, 4)
    ]


@pytest.mark.parametrize(
    ("path", "value", "exists"),
    [
        ("workflow", {}, True),
        ("workflow", 5, True),
        ("search_weights", {"title": 2.0}, True),
        ("workflow.max_rounds", 3, True),
        ("workflow.autopilot", {"x": 1}, False),
    ],
)
def test_anything_else_is_the_written_path_itself(path, value, exists) -> None:
    [setting] = _config_write_settings(path, value)
    assert (setting.path, setting.value, setting.exists) == (path, value, exists)


@pytest.mark.parametrize("key", ["x", ""])
def test_a_deeply_nested_value_is_one_setting(key: str) -> None:
    value: dict = {}
    for _ in range(3000):
        value = {key: value}
    settings = _config_write_settings("workflow", value)
    assert len(settings) == 1
    assert settings[0].exists is False


def test_the_validator_refuses_a_group_its_settings_mapping() -> None:
    """A caller that hands the validator a group's mapping skipped the taking
    apart; it must not pass as a value that merely is an object."""
    with pytest.raises(TypeError):
        _validate_config_value("workflow", DEFAULT_CONFIG["workflow"], {"max_rounds": 3})


# --- the store's write -------------------------------------------------------


def test_an_empty_mapping_for_a_group_is_refused_for_that_path(project_root) -> None:
    store = _store(project_root)
    with pytest.raises(ValidationError) as top:
        store.patch_config("workflow", {})
    assert str(top.value) == "workflow is a group of settings; the value names none."

    before = store.load_config()
    with pytest.raises(ValidationError) as nested:
        store.patch_config(
            "capabilities",
            {"python": {}, "literature": {"search_default_limit": 7}},
        )
    assert str(nested.value) == (
        "capabilities.python is a group of settings; the value names none."
    )
    assert store.load_config() == before


def test_a_group_with_an_invalid_setting_writes_nothing_and_names_it(project_root) -> None:
    store = _store(project_root)
    before = store.load_config()
    revision = store.get_revision("settings")
    rows = len(_config_rows(store))

    with pytest.raises(ValidationError) as refusal:
        store.patch_config("workflow", {"full_auto": True, "max_rounds": "banana"})

    assert str(refusal.value) == "workflow.max_rounds: max_rounds must be an integer."
    assert store.load_config() == before
    assert store.get_revision("settings") == revision
    assert len(_config_rows(store)) == rows


def test_two_failing_settings_are_named_a_line_each_in_order(project_root) -> None:
    store = _store(project_root)
    with pytest.raises(ValidationError) as refusal:
        store.patch_config(
            "workflow", {"auto_target": "yes", "full_auto": True, "autopilot": True}
        )
    assert str(refusal.value).splitlines() == [
        "workflow.auto_target expects a boolean.",
        "unknown config path: 'workflow.autopilot'.",
    ]
    assert store.load_config()["workflow"]["full_auto"] is False


def test_a_group_with_an_unknown_key_is_refused_and_keeps_nothing(project_root) -> None:
    store = _store(project_root)
    with pytest.raises(ValidationError, match="unknown config path"):
        store.patch_config("workflow", {"autopilot": True})
    raw = json.loads(store.paths.config_path.read_text(encoding="utf-8"))
    assert "autopilot" not in raw.get("workflow", {})


def test_a_valid_group_is_one_write_with_a_row_a_setting(project_root, monkeypatch) -> None:
    store = _store(project_root)
    store.patch_config("workflow.max_rounds", 7)
    revision = store.get_revision("settings")
    writes: list[int] = []
    original = ProjectPaths._write_config_unlocked

    def counted(self, config):
        writes.append(1)
        return original(self, config)

    monkeypatch.setattr(ProjectPaths, "_write_config_unlocked", counted)

    store.patch_config(
        "workflow", {"verdict_threshold": "minor", "auto_guidance": True}
    )

    workflow = store.load_config()["workflow"]
    assert workflow["verdict_threshold"] == "MINOR"
    assert workflow["auto_guidance"] is True
    # A setting the mapping does not name keeps its value.
    assert workflow["max_rounds"] == 7
    assert len(writes) == 1
    assert store.get_revision("settings") == revision + 1
    rows = [
        row
        for row in _config_rows(store)
        if row.target_id in ("workflow.auto_guidance", "workflow.verdict_threshold")
    ]
    assert sorted(
        (row.target_id, row.old_value, row.new_value, row.actor) for row in rows
    ) == [
        ("workflow.auto_guidance", "False", "True", "human"),
        ("workflow.verdict_threshold", "WARNING", "MINOR", "human"),
    ]


def test_a_groups_values_are_stored_as_the_dotted_writes_store_them(project_root) -> None:
    store = _store(project_root)
    store.patch_config("capabilities", {"literature": {"request_deadline_s": 5}})
    stored = store.load_config()["capabilities"]["literature"]["request_deadline_s"]
    assert stored == 5.0 and isinstance(stored, float)


def test_two_spellings_of_one_setting_write_it_once(project_root) -> None:
    store = _store(project_root)
    store.patch_config("workflow", {"max_rounds": 3, "max_rounds.": 5})
    assert store.load_config()["workflow"]["max_rounds"] == 5
    rows = [row for row in _config_rows(store) if row.target_id == "workflow.max_rounds"]
    assert [(row.old_value, row.new_value) for row in rows] == [("4", "5")]


def test_a_user_scope_group_logs_a_row_a_setting(project_root) -> None:
    store = _store(project_root)
    store.patch_config(
        "summaries",
        {"flagged_display_cap": 3, "unclustered_display_cap": 9},
        "user",
    )
    layer = global_config.load_global_config()
    assert layer["summaries"] == {"flagged_display_cap": 3, "unclustered_display_cap": 9}
    rows = [row for row in _config_rows(store) if row.target_id.startswith("summaries.")]
    assert sorted((row.target_id, row.operation) for row in rows) == [
        ("summaries.flagged_display_cap", "update_user_scope"),
        ("summaries.unclustered_display_cap", "update_user_scope"),
    ]


def test_a_user_scope_group_keeps_the_users_layer_sparse(project_root) -> None:
    store = _store(project_root)
    store.patch_config("summaries.unclustered_display_cap", 9, "user")
    store.patch_config(
        "summaries",
        {
            "flagged_display_cap": 3,
            "unclustered_display_cap": DEFAULT_CONFIG["summaries"]["unclustered_display_cap"],
        },
        "user",
    )
    assert global_config.load_global_config()["summaries"] == {"flagged_display_cap": 3}


def test_a_failure_between_the_files_write_and_the_audit_rows(
    project_root, monkeypatch
) -> None:
    """The file is written first: a failure logging the rows leaves every value
    of the group written, no row and the revision where it was."""
    store = _store(project_root)
    revision = store.get_revision("settings")
    rows = len(_config_rows(store))
    original = store._log_config_change
    logged: list[str] = []

    def failing(conn, **kwargs):
        logged.append(kwargs["path"])
        if len(logged) == 2:
            raise RuntimeError("injected")
        return original(conn, **kwargs)

    monkeypatch.setattr(store, "_log_config_change", failing)
    written = {
        "flagged_display_cap": 3,
        "unclustered_display_cap": 9,
        "pending_closure_display_cap": 4,
    }

    with pytest.raises(RuntimeError, match="injected"):
        store.patch_config("summaries", written)

    summaries = store.load_config()["summaries"]
    assert {key: summaries[key] for key in written} == written
    assert len(_config_rows(store)) == rows
    assert store.get_revision("settings") == revision


def test_capabilities_is_a_group_on_a_write_and_the_roster_stays_refused(
    project_root,
) -> None:
    store = _store(project_root)
    store.patch_config(
        "capabilities", {"python": {"enabled": False}, "sympy": {"enabled": False}}
    )
    capabilities = store.load_config()["capabilities"]
    assert capabilities["python"]["enabled"] is False
    assert capabilities["sympy"]["enabled"] is False
    assert capabilities["mathematica"]["enabled"] is True

    with pytest.raises(ValidationError, match="capabilities expects an object"):
        store.patch_config("capabilities", True)
    with pytest.raises(ValidationError, match="unknown config path"):
        store.patch_config("capabilities", {"no_such_capability": {"enabled": True}})
    with pytest.raises(ValidationError, match="Use POST /settings/staff to add, change or remove members"):
        store.patch_config("staff", [])
