"""A mapping written to a group of settings on a person's surfaces.

`patch_config_setting` (`POST /settings/patch`, the command line's
`settings patch`) and the accept of a staged edit take a group's value apart:
each setting is validated and gated as if written alone, the write is whole or
nothing, and what follows a write runs once. The user-global layer is isolated
by the autouse fixture.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import openphysics.capabilities.git as git_module
from openphysics.errors import ValidationError
from openphysics.service import BackendService


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def _rows(service: BackendService, prefix: str = "") -> list:
    return [
        row
        for row in service.store.get_change_log(limit=500, target_kinds=["config"])
        if row.operation in ("update", "update_user_scope")
        and str(row.target_id).startswith(prefix)
    ]


def _calls(monkeypatch, module, name: str) -> list:
    seen: list = []

    def record(*args, **kwargs):
        seen.append((args, kwargs))
        return {"status": "recorded"}

    monkeypatch.setattr(module, name, record)
    return seen


# --- a person's group --------------------------------------------------------


def test_a_group_with_an_invalid_setting_writes_nothing_and_names_it(project_root) -> None:
    service = _service(project_root)
    before = service.get_settings()

    with pytest.raises(ValidationError) as one:
        service.patch_config_setting(
            path="workflow", value={"auto_target": True, "max_rounds": "banana"}
        )
    assert str(one.value) == "workflow.max_rounds: max_rounds must be an integer."

    with pytest.raises(ValidationError) as two:
        service.patch_config_setting(
            path="workflow", value={"max_rounds": "banana", "full_auto": "yes"}
        )
    assert str(two.value).splitlines() == [
        "workflow.max_rounds: max_rounds must be an integer.",
        "workflow.full_auto expects a boolean.",
    ]
    assert service.get_settings() == before


def test_a_valid_group_is_one_write_with_a_row_a_setting_and_one_commit(
    project_root, monkeypatch
) -> None:
    service = _service(project_root)
    service.patch_config_setting(path="summaries.flagged_display_cap", value=3)
    revision = service.store.get_revision("settings")
    commits = _calls(monkeypatch, git_module, "git_commit_paths")

    service.patch_config_setting(
        path="summaries",
        value={"prenode_queue_display_cap": 5, "unclustered_display_cap": 6},
    )

    summaries = service.get_settings()["summaries"]
    assert summaries["prenode_queue_display_cap"] == 5
    assert summaries["unclustered_display_cap"] == 6
    # The group's other project value stands.
    assert summaries["flagged_display_cap"] == 3
    assert sorted(row.target_id for row in _rows(service, "summaries.")) == [
        "summaries.flagged_display_cap",
        "summaries.prenode_queue_display_cap",
        "summaries.unclustered_display_cap",
    ]
    assert service.store.get_revision("settings") == revision + 1
    assert len(commits) == 1


def test_a_user_scope_group_logs_a_row_a_setting(project_root) -> None:
    service = _service(project_root)
    service.patch_config_setting(
        path="logging", value={"max_file_mb": 4, "keep_archives": 2}, scope="user"
    )
    resolved = service.get_settings_resolved()
    assert resolved["provenance"]["logging.max_file_mb"] == "user"
    assert resolved["provenance"]["logging.keep_archives"] == "user"
    assert sorted((row.target_id, row.operation) for row in _rows(service, "logging.")) == [
        ("logging.keep_archives", "update_user_scope"),
        ("logging.max_file_mb", "update_user_scope"),
    ]


def test_an_empty_mapping_refuses_the_whole_write_naming_its_path(project_root) -> None:
    service = _service(project_root)
    with pytest.raises(ValidationError) as top:
        service.patch_config_setting(path="workflow", value={})
    assert str(top.value) == "workflow is a group of settings; the value names none."

    with pytest.raises(ValidationError) as nested:
        service.patch_config_setting(
            path="capabilities",
            value={"python": {}, "literature": {"search_default_limit": 7}},
        )
    assert str(nested.value) == (
        "capabilities.python is a group of settings; the value names none."
    )
    assert service.get_settings()["capabilities"]["literature"]["search_default_limit"] == 20


@pytest.mark.parametrize(
    "value",
    [
        {"auto_flag_clearing": True, "max_rounds": 9},
        {"max_rounds": 9, "auto_flag_clearing": True},
    ],
)
def test_a_group_that_raises_flag_clearing_answers_with_the_sweep(
    project_root, value
) -> None:
    service = _service(project_root)
    result = service.patch_config_setting(path="workflow", value=value)
    assert "agent_flag_clearing_sweep" in result
    assert service.get_settings()["workflow"]["max_rounds"] == 9


def test_a_mapping_for_the_bare_capabilities_writes_each_setting(project_root) -> None:
    service = _service(project_root)
    service.patch_config_setting(
        path="capabilities",
        value={
            "literature": {"search_default_limit": 7},
            "cartography": {"suggest_when_unclustered_count_exceeds": 12},
        },
    )
    capabilities = service.get_settings()["capabilities"]
    assert capabilities["literature"]["search_default_limit"] == 7
    assert capabilities["literature"]["enabled"] is True
    assert capabilities["cartography"]["suggest_when_unclustered_count_exceeds"] == 12

    with pytest.raises(ValidationError) as refusal:
        service.patch_config_setting(
            path="capabilities", value={"no_such_capability": {"enabled": True}}
        )
    assert str(refusal.value) == "unknown config path: 'capabilities.no_such_capability'."


def test_the_settings_route_answers_400_naming_each_failing_setting(project_root) -> None:
    from fastapi.testclient import TestClient

    from openphysics.daemon import create_app

    service = _service(project_root)
    client = TestClient(create_app(project_root=project_root))
    response = client.post(
        "/settings/patch",
        json={
            "path": "workflow",
            "value": {"max_rounds": "banana", "full_auto": "yes"},
            "scope": "project",
        },
    )
    assert response.status_code == 400
    body = response.text
    assert "max_rounds must be an integer" in body
    assert "workflow.full_auto expects a boolean" in body
    assert service.get_settings()["workflow"]["max_rounds"] == 4


def test_capabilities_have_no_route_of_their_own(project_root) -> None:
    """A mapping for `capabilities` is written through `POST /settings/patch`;
    `POST /settings/capabilities` answers as an unknown route, and the command
    line's coverage table holds no entry for it."""
    from fastapi.testclient import TestClient

    from openphysics import cli_coverage
    from openphysics.daemon import create_app

    service = _service(project_root)
    client = TestClient(create_app(project_root=project_root))
    before = service.get_settings()["capabilities"]

    response = client.post(
        "/settings/capabilities",
        json={"capabilities": {"mathematica": {"enabled": False}}},
    )
    assert response.status_code == 404
    assert service.get_settings()["capabilities"] == before
    assert "/settings/capabilities" not in cli_coverage.classified_routes()

    response = client.post(
        "/settings/patch",
        json={
            "path": "capabilities",
            "value": {"mathematica": {"enabled": False}},
            "scope": "project",
        },
    )
    assert response.status_code == 200
    capabilities = service.get_settings()["capabilities"]
    assert capabilities["mathematica"]["enabled"] is False
    assert capabilities["maple"] == before["maple"]


# --- what follows a group's write runs once ----------------------------------


def test_a_git_group_with_an_identity_setting_writes_the_identity_through_once(
    project_root, monkeypatch
) -> None:
    service = _service(project_root)
    identity = _calls(monkeypatch, git_module, "apply_committer_identity")

    service.patch_config_setting(
        path="capabilities.git",
        value={"use_global_identity": False, "user_name": "Jane", "user_email": "j@x.org"},
    )
    assert len(identity) == 1
    git = service.get_settings()["capabilities"]["git"]
    assert (git["use_global_identity"], git["user_name"], git["executable"]) == (
        False,
        "Jane",
        "git",
    )

    service.patch_config_setting(path="capabilities.git", value={"enabled": True})
    assert len(identity) == 1


def test_a_group_that_turns_python_on_reconciles_its_environment_once(
    project_root, monkeypatch
) -> None:
    service = _service(project_root)
    service.patch_config_setting(path="capabilities.python.enabled", value=False)
    created: list[str] = []
    monkeypatch.setattr(
        service, "ensure_project_venv", lambda *, trigger: created.append(trigger)
    )

    service.patch_config_setting(
        path="capabilities",
        value={"python": {"enabled": True, "interpreter": None}, "sympy": {"enabled": True}},
    )
    assert created == ["capability_enabled"]


# --- the git-identity gate judges a change -----------------------------------


def test_a_restated_global_identity_is_written_and_a_change_to_it_refused(
    project_root, monkeypatch
) -> None:
    service = _service(project_root)
    _calls(monkeypatch, git_module, "apply_committer_identity")
    monkeypatch.setattr(
        git_module, "inheritable_identity_present", lambda paths, **_: False
    )

    service.patch_config_setting(path="capabilities.git.use_global_identity", value=True)
    service.patch_config_setting(
        path="capabilities.git",
        value={"use_global_identity": True, "user_name": "Jane"},
    )
    assert service.get_settings()["capabilities"]["git"]["user_name"] == "Jane"

    service.patch_config_setting(path="capabilities.git.use_global_identity", value=False)
    with pytest.raises(ValidationError, match="no git identity"):
        service.patch_config_setting(
            path="capabilities.git.use_global_identity", value=True
        )
    with pytest.raises(ValidationError, match="no git identity"):
        service.patch_config_setting(
            path="capabilities.git",
            value={"use_global_identity": True, "user_name": "Bob"},
        )
    git = service.get_settings()["capabilities"]["git"]
    assert (git["use_global_identity"], git["user_name"]) == (False, "Jane")


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize(
    "value",
    [
        {"use_global_identity": True},
        {"use_global_identity": True, "user_name": "Bob"},
    ],
    ids=["one setting", "two settings"],
)
def test_a_persons_group_turning_the_global_identity_on_meets_the_gate(
    project_root, monkeypatch, scope, value
) -> None:
    """A group that names one setting is a group like any other: the gate is
    met at either scope, and nothing is written."""
    service = _service(project_root)
    _calls(monkeypatch, git_module, "apply_committer_identity")
    monkeypatch.setattr(
        git_module, "inheritable_identity_present", lambda paths, **_: False
    )
    service.patch_config_setting(
        path="capabilities.git.use_global_identity", value=False, scope=scope
    )

    with pytest.raises(ValidationError, match="no git identity"):
        service.patch_config_setting(path="capabilities.git", value=value, scope=scope)
    git = service.get_settings()["capabilities"]["git"]
    assert (git["use_global_identity"], git["user_name"]) == (False, None)


# --- the accept of a staged edit ---------------------------------------------


def test_a_staged_group_is_applied_setting_by_setting(project_root) -> None:
    service = _service(project_root)
    service.patch_config_setting(path="workflow.verdict_threshold", value="MINOR")
    service.store.stage_config_edit({"workflow": {"max_rounds": 6}}, actor="agent")

    result = service.resolve_pending_config_edit(accept=True)

    assert result["ok"] is True
    workflow = service.get_settings()["workflow"]
    assert workflow["max_rounds"] == 6
    assert workflow["verdict_threshold"] == "MINOR"
    accepted = [row for row in _rows(service, "workflow.") if row.target_id == "workflow.max_rounds"]
    assert [(row.new_value, row.actor) for row in accepted] == [("6", "human")]


def test_a_staged_group_with_an_invalid_setting_is_refused_whole(project_root) -> None:
    service = _service(project_root)
    service.store.stage_config_edit(
        {"digester.notes_enabled": False, "workflow": {"max_rounds": "banana"}},
        actor="agent",
    )

    result = service.resolve_pending_config_edit(accept=True)

    assert result["ok"] is False
    assert result["errors"] == ["workflow.max_rounds: max_rounds must be an integer."]
    assert service.get_settings()["digester"]["notes_enabled"] is True
    assert service.get_settings()["workflow"]["max_rounds"] == 4
    assert service.get_pending_config_edit() is not None


def test_a_staged_group_beside_a_later_staged_setting_of_its_own(project_root) -> None:
    service = _service(project_root)
    service.patch_config_setting(path="workflow.verdict_threshold", value="MINOR")
    service.store.stage_config_edit({"workflow": {"max_rounds": 6}}, actor="agent")
    service.store.stage_config_edit({"workflow.max_rounds": 8}, actor="agent")

    assert service.resolve_pending_config_edit(accept=True)["ok"] is True

    workflow = service.get_settings()["workflow"]
    assert (workflow["max_rounds"], workflow["verdict_threshold"]) == (8, "MINOR")
    accepted = [
        row.new_value
        for row in reversed(_rows(service, "workflow."))
        if row.target_id == "workflow.max_rounds"
    ]
    assert accepted[-2:] == ["6", "8"]
