"""A configuration write moves the revisions of what it changed, and nothing
else (`sharing.md` § Preview validity: "Only a write that changes a published
value moves a key").

The store's `update_config` moves `settings` where the project file's bytes
changed and `staffing` where the roster changed; every dedicated settings
writer passes it. `patch_config` and `reset_config` keep every audit row they
write, a setting written again at its value among them, and move `settings`
where the layer they wrote changed. The user-global layer is redirected to a
scratch file by the autouse ``_isolate_global_config`` fixture.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from openphysics.project import DEFAULT_CONFIG
from openphysics.service import BackendService
from openphysics.store import OpenPhysicsStore


@pytest.fixture()
def backend(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def _moves(store: OpenPhysicsStore, call: Callable[[], Any]) -> dict[str, int]:
    """How far ``call`` moved the `settings` and `staffing` revisions."""
    before = store.get_revision_snapshot()
    call()
    after = store.get_revision_snapshot()
    return {key: after[key] - before[key] for key in ("settings", "staffing")}


def _audit_rows(store: OpenPhysicsStore, path: str) -> int:
    return sum(
        1
        for row in store.get_change_log(limit=500, target_kinds=["config"])
        if row.target_id == path and row.operation in ("update", "update_user_scope")
    )


def _roster_with_a_model(store: OpenPhysicsStore) -> list[dict[str, Any]]:
    roster = [dict(member) for member in store.load_config()["staff"]]
    subagent = next(member for member in roster if member["slot"] == "subagent")
    subagent["model"] = "opus"
    return roster


_SETTINGS = {"settings": 1, "staffing": 0}
_ROSTER = {"settings": 1, "staffing": 1}
_NOTHING = {"settings": 0, "staffing": 0}

_WRITERS: dict[str, tuple[Callable[[OpenPhysicsStore], Any], dict[str, int]]] = {
    "provider": (lambda store: store.update_provider_setting("codex"), _SETTINGS),
    "roster": (
        lambda store: store.update_staff_roster(
            lambda roster: [
                {**member, "model": "opus"} if member["slot"] == "subagent" else member
                for member in roster
            ]
        ),
        _ROSTER,
    ),
    "flag repair mode": (lambda store: store.update_flag_repair_mode(True), _SETTINGS),
    "agent flag clearing": (lambda store: store.update_agent_flag_clearing(True), _SETTINGS),
    "labels locked": (lambda store: store.update_labels_locked(False), _SETTINGS),
    "workflow": (lambda store: store.update_workflow_settings(max_rounds=7), _SETTINGS),
    "workflow features": (
        lambda store: store.update_workflow_feature_settings(**{"digester.notes_enabled": False}),
        _SETTINGS,
    ),
    "patch, project scope": (
        lambda store: store.patch_config("workflow.max_rounds", 7, "project"),
        _SETTINGS,
    ),
    "patch, user scope": (
        lambda store: store.patch_config("workflow.max_rounds", 7, "user"),
        _SETTINGS,
    ),
}


@pytest.mark.parametrize("name", list(_WRITERS))
def test_a_writer_called_again_with_its_value_moves_nothing(
    backend: BackendService, name: str
) -> None:
    store = backend.store
    write, first = _WRITERS[name]

    assert _moves(store, lambda: write(store)) == first
    assert _moves(store, lambda: write(store)) == _NOTHING


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_patch_written_again_at_its_value_keeps_its_audit_row(
    backend: BackendService, scope: str
) -> None:
    store = backend.store
    store.patch_config("workflow.max_rounds", 7, scope)
    rows = _audit_rows(store, "workflow.max_rounds")

    assert _moves(store, lambda: store.patch_config("workflow.max_rounds", 7, scope)) == _NOTHING
    assert _audit_rows(store, "workflow.max_rounds") == rows + 1


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_reset_made_again_moves_nothing_and_keeps_its_audit_row(
    backend: BackendService, scope: str
) -> None:
    store = backend.store
    store.patch_config("workflow.max_rounds", 7, scope)
    assert _moves(store, lambda: store.reset_config("workflow.max_rounds", scope)) == _SETTINGS
    rows = _audit_rows(store, "workflow.max_rounds")

    assert _moves(store, lambda: store.reset_config("workflow.max_rounds", scope)) == _NOTHING
    assert _audit_rows(store, "workflow.max_rounds") == rows + 1


def test_a_user_scope_write_a_project_value_shadows_still_moves_settings(
    backend: BackendService,
) -> None:
    """A guard: it holds before the change too. The user-global file is what
    the write changed, so it moves though the value in force does not."""
    store = backend.store
    store.patch_config("workflow.max_rounds", 6, "project")

    assert _moves(store, lambda: store.patch_config("workflow.max_rounds", 9, "user")) == _SETTINGS
    assert store.load_config()["workflow"]["max_rounds"] == 6


def test_a_member_edited_in_place_moves_staffing(backend: BackendService) -> None:
    store = backend.store

    def edit_in_place(config: dict[str, Any]) -> None:
        next(member for member in config["staff"] if member["slot"] == "subagent")["model"] = "opus"

    assert _moves(store, lambda: store.update_config(edit_in_place)) == _ROSTER


def test_an_equal_roster_with_its_keys_in_another_order_moves_nothing(
    backend: BackendService,
) -> None:
    store = backend.store
    store.update_staff_roster(lambda _roster: _roster_with_a_model(store))
    reordered = [dict(reversed(list(member.items()))) for member in _roster_with_a_model(store)]

    assert _moves(store, lambda: store.update_staff_roster(lambda _roster: reordered)) == _NOTHING


def test_a_write_that_changes_nothing_over_a_reformatted_file_moves_settings_once(
    backend: BackendService,
) -> None:
    """The file is rewritten in its own form, so `settings` moves once."""
    store = backend.store
    path = backend.paths.config_path
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8"))), encoding="utf-8")

    assert _moves(store, lambda: store.update_flag_repair_mode(False)) == _SETTINGS
    assert _moves(store, lambda: store.update_flag_repair_mode(False)) == _NOTHING


def test_a_roster_the_file_states_redundantly_moves_settings_once_and_staffing_not(
    backend: BackendService,
) -> None:
    store = backend.store
    path = backend.paths.config_path
    stated = json.loads(path.read_text(encoding="utf-8"))
    # The install default's roster, which the layer below already holds.
    stated["staff"] = [dict(member) for member in DEFAULT_CONFIG["staff"]]
    path.write_text(json.dumps(stated, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    roster = store.load_config()["staff"]
    assert roster == DEFAULT_CONFIG["staff"]

    assert _moves(store, lambda: store.update_staff_roster(lambda _roster: list(roster))) == _SETTINGS
    assert "staff" not in json.loads(path.read_text(encoding="utf-8"))


def test_a_write_through_the_project_paths_moves_the_revisions(
    backend: BackendService,
) -> None:
    """`ProjectPaths.update_config` sends a project with a database to the
    store's write, which moves what it changed."""
    paths = backend.paths
    store = backend.store

    assert _moves(store, lambda: paths.update_config(lambda config: {**config, "research_question": "Q"})) == _SETTINGS
    assert _moves(store, lambda: paths.update_config(lambda config: {**config, "research_question": "Q"})) == _NOTHING


def test_an_agents_outright_write_records_the_agent_as_the_revisions_actor(
    backend: BackendService,
) -> None:
    """A guard: it holds before the change too, where the patch moved the
    revision itself."""
    outcome = backend.set_config(values={"summaries.flagged_display_cap": 12}, actor="agent")

    assert outcome["outcomes"] == [{"path": "summaries.flagged_display_cap", "status": "applied"}]
    assert backend.store.get_project_state_revision_snapshot()["settings"]["updated_by"] == "agent"


def test_the_staging_gate_still_stages_after_a_human_write_of_a_default(
    backend: BackendService,
) -> None:
    """A guard: the audit row of a write that changed nothing is the gate's
    second signal, and it is kept."""
    default = backend.store.load_config()["summaries"]["flagged_display_cap"]
    backend.patch_config_setting(path="summaries.flagged_display_cap", value=default, actor="human")
    assert "flagged_display_cap" not in json.loads(
        backend.paths.config_path.read_text(encoding="utf-8")
    ).get("summaries", {})

    outcome = backend.set_config(values={"summaries.flagged_display_cap": default + 3}, actor="agent")

    assert outcome["outcomes"] == [{"path": "summaries.flagged_display_cap", "status": "staged"}]


@pytest.mark.parametrize("write", ["a reset of a path never set", "a patch of the default"])
def test_a_user_scope_write_that_leaves_the_layer_empty_moves_nothing_where_no_file_stood(
    backend: BackendService, write: str
) -> None:
    """A user-global file that is not there is an empty layer: a write that
    leaves the layer empty creates the file and changes nothing."""
    from openphysics import global_config

    store = backend.store
    path = global_config.global_config_path()
    assert not path.exists()
    default = store.load_config()["workflow"]["max_rounds"]

    if write == "a reset of a path never set":
        moved = _moves(store, lambda: store.reset_config("workflow.max_rounds", "user"))
    else:
        moved = _moves(store, lambda: store.patch_config("workflow.max_rounds", default, "user"))

    assert moved == _NOTHING
    assert json.loads(path.read_text(encoding="utf-8")) == {}
