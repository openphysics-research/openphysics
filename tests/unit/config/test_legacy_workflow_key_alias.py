"""The renamed ``workflow.*`` autonomy leaves survive the upgrade.

``autopilot`` became ``auto_target``, ``allow_agent_flag_clearing`` became
``auto_flag_clearing``, and ``repair_mode`` became ``flag_repair_mode``. A
project (or a user-global store) written before the
rename carries the old spelling; the cascade aliases it per **raw layer**, so
the stored value keeps applying, and the scope writers strip it, so the first
write after the upgrade retires it from disk.
"""

from __future__ import annotations

import json

import pytest

from openphysics.config_cascade import (
    alias_legacy_workflow_keys,
    strip_legacy_workflow_keys,
)
from openphysics.global_config import (
    global_config_path,
    load_global_config,
    save_global_config,
)
from openphysics.project import invalidate_config_layer_cache


def test_alias_moves_the_old_leaf_to_its_current_name():
    layer = {"workflow": {"autopilot": True, "allow_agent_flag_clearing": True}}
    aliased = alias_legacy_workflow_keys(layer, "probe")
    assert aliased["workflow"] == {"auto_target": True, "auto_flag_clearing": True}


def test_alias_lets_the_current_name_win_within_a_layer():
    """A layer carrying both spellings has been written since the rename, so
    the current name is the later decision; the old key still drops."""
    layer = {"workflow": {"autopilot": True, "auto_target": False}}
    aliased = alias_legacy_workflow_keys(layer, "probe")
    assert aliased["workflow"] == {"auto_target": False}


def test_alias_leaves_an_untouched_layer_alone():
    layer = {"workflow": {"max_rounds": 9}, "provider": "codex"}
    assert alias_legacy_workflow_keys(layer, "probe") == layer


def test_strip_drops_the_old_spelling():
    layer = {"workflow": {"autopilot": True, "auto_target": True, "max_rounds": 9}}
    assert strip_legacy_workflow_keys(layer)["workflow"] == {
        "auto_target": True,
        "max_rounds": 9,
    }


def test_project_layer_old_key_is_honored_then_dropped_on_write(project_paths):
    project_paths.ensure_dirs()
    project_paths.config_path.write_text(
        json.dumps({"workflow": {"autopilot": True, "allow_agent_flag_clearing": True}}),
        encoding="utf-8",
    )
    invalidate_config_layer_cache()

    workflow = project_paths.load_config()["workflow"]
    assert workflow["auto_target"] is True
    assert workflow["auto_flag_clearing"] is True
    assert "autopilot" not in workflow
    assert "allow_agent_flag_clearing" not in workflow

    project_paths.save_config(project_paths.load_config())
    raw = json.loads(project_paths.config_path.read_text(encoding="utf-8"))
    assert raw == {"workflow": {"auto_flag_clearing": True, "auto_target": True}}


def test_user_global_old_key_is_honored_then_dropped_on_write(project_paths):
    """The alias must run on the **raw** user-global layer. Aliased after the
    merge instead, this value would land beside ``DEFAULT_CONFIG``'s
    current-named leaf rather than over it, and the user's setting would be
    silently lost."""
    project_paths.ensure_dirs()
    path = global_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"workflow": {"autopilot": True}}), encoding="utf-8")
    invalidate_config_layer_cache()

    assert load_global_config()["workflow"] == {"auto_target": True}
    assert project_paths.load_config()["workflow"]["auto_target"] is True

    save_global_config(load_global_config())
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "workflow": {"auto_target": True}
    }


def test_project_layer_wins_over_an_aliased_user_global_value(project_paths):
    project_paths.ensure_dirs()
    path = global_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"workflow": {"autopilot": True}}), encoding="utf-8")
    project_paths.config_path.write_text(
        json.dumps({"workflow": {"auto_target": False}}), encoding="utf-8"
    )
    invalidate_config_layer_cache()

    assert project_paths.load_config()["workflow"]["auto_target"] is False


def test_repair_mode_reads_as_flag_repair_mode_and_retires_on_the_first_write(
    project_paths,
):
    """The rename stage 9a lands. Leaving the old spelling in place would be
    worse than a stale name: within a layer the current spelling wins
    (``alias_legacy_workflow_keys``' ``if new not in updated``), so once the
    project layer carries ``flag_repair_mode`` a write to ``repair_mode`` in
    that same layer is popped and discarded."""
    project_paths.ensure_dirs()
    project_paths.config_path.write_text(
        json.dumps({"workflow": {"repair_mode": True}}), encoding="utf-8"
    )
    invalidate_config_layer_cache()

    workflow = project_paths.load_config()["workflow"]
    assert workflow["flag_repair_mode"] is True
    assert "repair_mode" not in workflow

    project_paths.save_config(project_paths.load_config())
    raw = json.loads(project_paths.config_path.read_text(encoding="utf-8"))
    assert raw == {"workflow": {"flag_repair_mode": True}}


def test_the_renamed_leaf_does_not_inherit_the_umbrella(project_paths):
    """A project upgraded from ``repair_mode`` keeps its value, and that value
    is now read outside ``workflow.full_auto``. The store gate is what proves
    it: an unflagged verified node stays closed while the leaf alone is on."""
    from openphysics.errors import ConflictError
    from openphysics.store import ensure_project

    project_paths.ensure_dirs()
    project_paths.config_path.write_text(
        json.dumps({"workflow": {"repair_mode": True}}), encoding="utf-8"
    )
    invalidate_config_layer_cache()

    store = ensure_project(project_paths)
    store.store_node(
        label="SUSPECT",
        description="SUSPECT description",
        content=r"\gamma",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        dependencies=[],
    )
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="SUSPECT")
    assert store.get_node("SUSPECT").node.status == "verified"

    with pytest.raises(ConflictError):
        store.store_node(
            label="SUSPECT", content=r"\gamma_1", actor="agent", may_update=True
        )

    store.flag_node(label="SUSPECT", reason="Needs repair")
    repaired = store.store_node(
        label="SUSPECT", content=r"\gamma_1", actor="agent", may_update=True
    )
    assert repaired.node.status == "provisional"
