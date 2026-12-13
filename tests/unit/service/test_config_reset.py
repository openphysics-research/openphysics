"""`POST /settings/reset` (`reset_config_setting`) follows the rules a write does.

A reset clears a path at its scope, a group with every key under it. The
sequential-dispatch and git-identity gates judge, for each setting whose value
in force the reset changes, the value in force after it, and one refusal
refuses the reset. A group's reset logs a row for each setting it cleared,
under the setting's own path. A reset that raises the effective flag clearing
runs the flag sweep, as a write does. The user-global layer is isolated by the
autouse fixture.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import openphysics.capabilities.git as git_module
from openphysics import global_config
from openphysics.errors import ValidationError
from openphysics.providers.codex import CodexAdapter
from openphysics.providers.codex_hooks_settings import write_codex_hooks_settings
from openphysics.service import BackendService


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def _codex_service(project_root: Path, codex_home: Path) -> BackendService:
    service = _service(project_root)
    write_codex_hooks_settings(codex_home=codex_home)
    service._provider = CodexAdapter(codex_home=codex_home)
    return service


def _set_trust(monkeypatch, verdict: str, *, approved: int, total: int = 6) -> None:
    monkeypatch.setattr(
        CodexAdapter,
        "hooks_trust_breakdown",
        lambda self: {
            "registered": total > 0,
            "approved": approved,
            "total": total,
            "verdict": verdict,
        },
    )


def _rows(service: BackendService, prefix: str = "") -> list:
    return [
        row
        for row in service.store.get_change_log(limit=500, target_kinds=["config"])
        if row.operation in ("update", "update_user_scope")
        and str(row.target_id).startswith(prefix)
    ]


def _mark(service: BackendService) -> int:
    return max((row.change_id for row in _rows(service)), default=0)


def _since(service: BackendService, mark: int) -> list[tuple]:
    """The settings rows logged after ``mark``, oldest first."""
    return [
        (row.target_id, row.operation, row.actor, row.old_value, row.new_value)
        for row in reversed(_rows(service))
        if row.change_id > mark
    ]


def _layers(service: BackendService) -> tuple[dict, dict]:
    return service.paths._read_project_overrides(), global_config.load_global_config()


def _calls(monkeypatch, module, name: str) -> list:
    seen: list = []

    def record(*args, **kwargs):
        seen.append((args, kwargs))
        return {"status": "recorded"}

    monkeypatch.setattr(module, name, record)
    return seen


# --- the gates judge the value in force after the reset ----------------------


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("path", ["integration.serial_dispatch", "integration"])
def test_a_reset_that_turns_sequential_dispatch_off_is_refused_while_untrusted(
    project_root: Path, tmp_path: Path, monkeypatch, scope: str, path: str
) -> None:
    """The setting falls back to off, which the gate refuses on Codex while the
    hooks are unapproved; the refusal is the gate's own, and nothing moves."""
    service = _codex_service(project_root, tmp_path / "codex_home")
    service.store.patch_config("integration.serial_dispatch", True, scope, actor="human")
    service.store.patch_config("integration.transcript_reading", False, scope, actor="human")
    _set_trust(monkeypatch, "untrusted", approved=4)
    with pytest.raises(ValidationError) as written:
        service.patch_config_setting(path="integration.serial_dispatch", value=False)
    layers = _layers(service)
    rows = len(_rows(service))

    with pytest.raises(ValidationError) as reset:
        service.reset_config_setting(path=path, scope=scope)

    assert str(reset.value) == str(written.value)
    assert _layers(service) == layers
    assert len(_rows(service)) == rows
    integration = service.get_settings()["integration"]
    assert (integration["serial_dispatch"], integration["transcript_reading"]) == (True, False)


def test_the_reset_route_answers_400_with_the_gates_refusal(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    from fastapi.testclient import TestClient

    from openphysics.daemon import create_app

    service = _codex_service(project_root, tmp_path / "codex_home")
    service.store.patch_config("integration.serial_dispatch", True, actor="human")
    _set_trust(monkeypatch, "untrusted", approved=4)
    client = TestClient(create_app(service=service))

    response = client.post(
        "/settings/reset", json={"path": "integration", "scope": "project"}
    )

    assert response.status_code == 400
    assert "integration.serial_dispatch cannot be turned off" in response.text
    assert service.get_settings()["integration"]["serial_dispatch"] is True


@pytest.mark.parametrize("path", ["integration.serial_dispatch", "integration"])
def test_a_reset_that_turns_sequential_dispatch_off_applies_when_trusted(
    project_root: Path, tmp_path: Path, monkeypatch, path: str
) -> None:
    service = _codex_service(project_root, tmp_path / "codex_home")
    service.store.patch_config("integration.serial_dispatch", True, actor="human")
    _set_trust(monkeypatch, "trusted", approved=6)

    service.reset_config_setting(path=path)

    assert service.get_settings()["integration"]["serial_dispatch"] is False


def test_a_reset_that_leaves_sequential_dispatch_in_force_is_not_gated(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """At user scope the value in force after the reset is the project's own,
    so clearing the user's switch changes nothing the gate guards."""
    service = _codex_service(project_root, tmp_path / "codex_home")
    service.store.patch_config("integration.serial_dispatch", True, "project", actor="human")
    service.store.patch_config("integration.serial_dispatch", True, "user", actor="human")
    assert service.paths._read_project_overrides()["integration"]["serial_dispatch"] is True
    _set_trust(monkeypatch, "untrusted", approved=4)

    service.reset_config_setting(path="integration", scope="user")

    assert "integration" not in global_config.load_global_config()
    assert service.get_settings()["integration"]["serial_dispatch"] is True


@pytest.mark.parametrize("path", ["integration.serial_dispatch", "integration"])
def test_a_reset_that_leaves_sequential_dispatch_off_is_not_gated(
    project_root: Path, tmp_path: Path, monkeypatch, path: str
) -> None:
    """Both layers hold the switch off, so clearing the project's value leaves
    it off: the reset turns nothing off, and the unapproved hooks refuse
    nothing. The writers keep both layers sparse, so the layers are written
    as files."""
    service = _codex_service(project_root, tmp_path / "codex_home")
    user_file = global_config.global_config_path()
    user_file.parent.mkdir(parents=True, exist_ok=True)
    user_file.write_text(
        json.dumps({"integration": {"serial_dispatch": False}}), encoding="utf-8"
    )
    config = json.loads(service.paths.config_path.read_text(encoding="utf-8"))
    config["integration"] = {"serial_dispatch": False}
    service.paths.config_path.write_text(json.dumps(config), encoding="utf-8")
    _set_trust(monkeypatch, "untrusted", approved=4)

    service.reset_config_setting(path=path)

    assert "integration" not in service.paths._read_project_overrides()
    assert global_config.load_global_config() == {"integration": {"serial_dispatch": False}}
    assert service.get_settings()["integration"]["serial_dispatch"] is False


def test_a_refused_setting_after_an_unchanged_one_refuses_the_groups_reset(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """The user's layer holds two settings of `integration`; clearing the first
    leaves the project's value in force, clearing the second turns sequential
    dispatch off. The gate is asked about every setting the reset changes, not
    only the first."""
    service = _codex_service(project_root, tmp_path / "codex_home")
    user_file = global_config.global_config_path()
    user_file.parent.mkdir(parents=True, exist_ok=True)
    user_file.write_text(
        json.dumps(
            {"integration": {"allow_adhoc_dependencies": False, "serial_dispatch": True}}
        ),
        encoding="utf-8",
    )
    config = json.loads(service.paths.config_path.read_text(encoding="utf-8"))
    config["integration"] = {"allow_adhoc_dependencies": False}
    service.paths.config_path.write_text(json.dumps(config), encoding="utf-8")
    _set_trust(monkeypatch, "untrusted", approved=4)
    layers = _layers(service)

    with pytest.raises(ValidationError, match="cannot be turned off"):
        service.reset_config_setting(path="integration", scope="user")

    assert _layers(service) == layers


@pytest.mark.parametrize("path", ["integration.serial_dispatch", "integration"])
def test_a_project_reset_that_falls_back_to_the_users_sequential_dispatch_is_not_gated(
    project_root: Path, tmp_path: Path, monkeypatch, path: str
) -> None:
    """Both layers hold the switch on, so clearing the project's value leaves
    the user's in force: nothing is turned off."""
    service = _codex_service(project_root, tmp_path / "codex_home")
    service.store.patch_config("integration.serial_dispatch", True, "project", actor="human")
    service.store.patch_config("integration.serial_dispatch", True, "user", actor="human")
    _set_trust(monkeypatch, "untrusted", approved=4)

    service.reset_config_setting(path=path)

    assert "integration" not in service.paths._read_project_overrides()
    assert service.get_settings()["integration"]["serial_dispatch"] is True


@pytest.mark.parametrize("path", ["capabilities.git.use_global_identity", "capabilities.git"])
def test_a_project_reset_that_falls_back_to_the_users_identity_choice_is_not_gated(
    project_root: Path, monkeypatch, path: str
) -> None:
    """Both layers hold the global identity off, so clearing the project's
    value leaves it off: nothing is turned on."""
    service = _service(project_root)
    _calls(monkeypatch, git_module, "apply_committer_identity")
    monkeypatch.setattr(
        git_module, "inheritable_identity_present", lambda paths, **_: False
    )
    service.store.patch_config(
        "capabilities.git.use_global_identity", False, "project", actor="human"
    )
    service.store.patch_config(
        "capabilities.git.use_global_identity", False, "user", actor="human"
    )

    service.reset_config_setting(path=path)

    assert "git" not in service.paths._read_project_overrides().get("capabilities", {})
    assert service.get_settings()["capabilities"]["git"]["use_global_identity"] is False


@pytest.mark.parametrize("path", ["capabilities.git.use_global_identity", "capabilities.git"])
def test_a_reset_that_turns_the_global_identity_on_is_refused_with_no_host_identity(
    project_root: Path, monkeypatch, path: str
) -> None:
    service = _service(project_root)
    identity = _calls(monkeypatch, git_module, "apply_committer_identity")
    monkeypatch.setattr(
        git_module, "inheritable_identity_present", lambda paths, **_: False
    )
    service.patch_config_setting(path="capabilities.git.use_global_identity", value=False)
    service.patch_config_setting(path="capabilities.git.user_name", value="Jane")
    identity.clear()
    layers = _layers(service)

    with pytest.raises(ValidationError) as reset:
        service.reset_config_setting(path=path)

    assert str(reset.value) == (
        "capabilities.git.use_global_identity cannot be turned on: this "
        "machine has no git identity for the project to inherit. Set "
        "capabilities.git.user_name and capabilities.git.user_email instead."
    )
    assert _layers(service) == layers
    assert identity == []
    git = service.get_settings()["capabilities"]["git"]
    assert (git["use_global_identity"], git["user_name"]) == (False, "Jane")


def test_a_reset_of_the_bare_capabilities_meets_the_git_identity_gate(
    project_root: Path, monkeypatch
) -> None:
    """The bare `capabilities` is a group like any other on the reset: the gate
    is met for its setting, and none of the other capabilities' settings is
    cleared."""
    service = _service(project_root)
    _calls(monkeypatch, git_module, "apply_committer_identity")
    monkeypatch.setattr(
        git_module, "inheritable_identity_present", lambda paths, **_: False
    )
    service.patch_config_setting(
        path="capabilities",
        value={
            "git": {"use_global_identity": False},
            "literature": {"search_default_limit": 7},
        },
    )
    layers = _layers(service)

    with pytest.raises(ValidationError, match="no git identity"):
        service.reset_config_setting(path="capabilities")

    assert _layers(service) == layers
    assert service.get_settings()["capabilities"]["literature"]["search_default_limit"] == 7


# --- what a reset clears and logs -------------------------------------------


@pytest.mark.parametrize(
    ("scope", "operation"),
    [("project", "update"), ("user", "update_user_scope")],
)
def test_a_groups_reset_logs_a_row_a_setting_it_cleared(
    project_root: Path, scope: str, operation: str
) -> None:
    service = _service(project_root)
    service.store.patch_config("workflow.max_rounds", 7, scope, actor="agent")
    service.store.patch_config("workflow.verdict_threshold", "MINOR", scope, actor="agent")
    mark = _mark(service)

    service.reset_config_setting(path="workflow", scope=scope)

    assert _since(service, mark) == [
        ("workflow.max_rounds", operation, "human", "7", "4"),
        ("workflow.verdict_threshold", operation, "human", "MINOR", "WARNING"),
    ]
    workflow = service.get_settings()["workflow"]
    assert (workflow["max_rounds"], workflow["verdict_threshold"]) == (4, "WARNING")


def test_a_groups_reset_logs_a_setting_it_cleared_whose_value_in_force_stands(
    project_root: Path,
) -> None:
    """At user scope the project's own value stays in force; the setting the
    reset cleared still gets its row."""
    service = _service(project_root)
    service.store.patch_config("workflow.max_rounds", 7, "project", actor="human")
    service.store.patch_config("workflow.max_rounds", 7, "user", actor="human")
    mark = _mark(service)

    service.reset_config_setting(path="workflow", scope="user")

    assert _since(service, mark) == [
        ("workflow.max_rounds", "update_user_scope", "human", "7", "7"),
    ]
    assert "workflow" not in global_config.load_global_config()


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_reset_of_a_group_the_layer_holds_nothing_under_logs_nothing(
    project_root: Path, scope: str
) -> None:
    service = _service(project_root)
    mark = _mark(service)

    service.reset_config_setting(path="digester", scope=scope)

    assert _since(service, mark) == []


@pytest.mark.parametrize(
    ("path", "written"),
    [
        ("workflow", {"max_rounds": 7, "verdict_threshold": "MINOR"}),
        ("workflow.max_rounds", {"max_rounds": 7}),
    ],
)
def test_a_reset_moves_the_settings_revision_once(
    project_root: Path, path: str, written: dict
) -> None:
    service = _service(project_root)
    service.store.patch_config("workflow", written, actor="human")
    revision = service.store.get_revision("settings")

    service.reset_config_setting(path=path)

    assert service.store.get_revision("settings") == revision + 1


def test_a_refused_reset_leaves_the_settings_revision(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    service = _codex_service(project_root, tmp_path / "codex_home")
    service.store.patch_config("integration.serial_dispatch", True, actor="human")
    _set_trust(monkeypatch, "untrusted", approved=4)
    revision = service.store.get_revision("settings")

    with pytest.raises(ValidationError):
        service.reset_config_setting(path="integration")

    assert service.store.get_revision("settings") == revision


def _epochs(service: BackendService) -> tuple[int, int, int]:
    with service._host_reports_lock:
        return (
            service._host_snapshot_state.epoch,
            service._readiness_report_state.epoch,
            service._capabilities_report_state.epoch,
        )


@pytest.mark.parametrize(
    ("path", "written", "moved"),
    [
        # A toggle reaches the reports alone.
        ("capabilities.sympy", {"sympy": {"enabled": False}}, (0, 1, 1)),
        # Two settings that may repoint a probe re-ask the host once.
        (
            "capabilities.literature",
            {"literature": {"search_default_limit": 7, "include_abstracts": True}},
            (1, 2, 2),
        ),
    ],
)
def test_a_groups_reset_invalidates_once_over_the_settings_it_cleared(
    project_root: Path, path: str, written: dict, moved: tuple
) -> None:
    service = _service(project_root)
    service.patch_config_setting(path="capabilities", value=written)
    before = _epochs(service)

    service.reset_config_setting(path=path)

    after = _epochs(service)
    assert tuple(new - old for old, new in zip(before, after)) == moved


@pytest.mark.parametrize("path", ["capabilities.git.enabled", "capabilities.git"])
def test_a_reset_that_turns_git_on_sets_up_the_workspace(
    project_root: Path, monkeypatch, path: str
) -> None:
    service = _service(project_root)
    service.patch_config_setting(path="capabilities.git.enabled", value=False)
    setups = _calls(monkeypatch, service, "_ensure_git_workspace")

    service.reset_config_setting(path=path)

    assert service.get_settings()["capabilities"]["git"]["enabled"] is True
    assert len(setups) == 1


def test_a_failure_between_the_clear_and_the_audit_rows(
    project_root: Path, monkeypatch
) -> None:
    """The clear lands first: a failure logging the rows leaves the group
    cleared, no row and the revision where it was."""
    service = _service(project_root)
    service.store.patch_config(
        "workflow", {"max_rounds": 7, "verdict_threshold": "MINOR"}, actor="human"
    )
    revision = service.store.get_revision("settings")
    rows = len(_rows(service))
    original = service.store._log_config_change
    logged: list[str] = []

    def failing(conn, **kwargs):
        logged.append(kwargs["path"])
        if len(logged) == 2:
            raise RuntimeError("injected")
        return original(conn, **kwargs)

    monkeypatch.setattr(service.store, "_log_config_change", failing)

    with pytest.raises(RuntimeError, match="injected"):
        service.reset_config_setting(path="workflow")

    assert "workflow" not in service.paths._read_project_overrides()
    assert len(_rows(service)) == rows
    assert service.store.get_revision("settings") == revision


def test_an_agents_write_after_a_groups_reset_stages(project_root: Path) -> None:
    """The reset is the user's decision on each setting it cleared, and the
    staging gate finds it under the setting's own path."""
    service = _service(project_root)
    service.store.patch_config("workflow.max_rounds", 7, actor="agent")

    service.reset_config_setting(path="workflow")
    assert "workflow" not in service.paths._read_project_overrides()

    outcome = service.set_config(values={"workflow.max_rounds": 9}, actor="agent")
    assert outcome["outcomes"] == [{"path": "workflow.max_rounds", "status": "staged"}]
    assert service.get_settings()["workflow"]["max_rounds"] == 4


def test_a_groups_reset_clears_the_keys_the_defaults_do_not_hold(project_root: Path) -> None:
    service = _service(project_root)
    config = json.loads(service.paths.config_path.read_text(encoding="utf-8"))
    config["workflow"] = {"max_rounds": "banana", "nonsense_key": 1}
    service.paths.config_path.write_text(json.dumps(config), encoding="utf-8")
    mark = _mark(service)

    service.reset_config_setting(path="workflow")

    assert "workflow" not in service.paths._read_project_overrides()
    assert service.get_settings()["workflow"]["max_rounds"] == 4
    assert [(row[0], row[3], row[4]) for row in _since(service, mark)] == [
        ("workflow.max_rounds", "banana", "4"),
        ("workflow.nonsense_key", "1", None),
    ]


def test_a_reset_of_the_bare_capabilities_clears_each_capabilitys_project_settings(
    project_root: Path,
) -> None:
    service = _service(project_root)
    service.patch_config_setting(
        path="capabilities",
        value={
            "literature": {"search_default_limit": 7},
            "mathematica": {"timeout_seconds": 30},
        },
    )
    held = service.paths._read_project_overrides()["capabilities"]
    mark = _mark(service)

    service.reset_config_setting(path="capabilities")

    assert "capabilities" not in service.paths._read_project_overrides()
    capabilities = service.get_settings()["capabilities"]
    assert capabilities["literature"]["search_default_limit"] == 20
    assert capabilities["mathematica"]["timeout_seconds"] == 300
    rows = _since(service, mark)
    assert sorted(row[0] for row in rows) == sorted(
        f"capabilities.{capability}.{knob}"
        for capability, knobs in held.items()
        for knob in knobs
    )
    assert ("capabilities.literature.search_default_limit", "7", "20") in [
        (row[0], row[3], row[4]) for row in rows
    ]


def test_a_reset_of_capabilities_git_writes_the_identity_through_once(
    project_root: Path, monkeypatch
) -> None:
    service = _service(project_root)
    identity = _calls(monkeypatch, git_module, "apply_committer_identity")
    service.patch_config_setting(
        path="capabilities.git", value={"user_name": "Jane", "user_email": "j@x.org"}
    )
    identity.clear()

    service.reset_config_setting(path="capabilities.git")

    assert len(identity) == 1
    git = service.get_settings()["capabilities"]["git"]
    assert (git["user_name"], git["user_email"]) == (None, None)

    service.patch_config_setting(path="capabilities.git.executable", value="/usr/bin/git")
    identity.clear()
    service.reset_config_setting(path="capabilities.git")
    assert identity == []


def test_a_reset_of_one_setting_reads_writes_and_logs_as_before(project_root: Path) -> None:
    """One row under the setting's path, whether or not the scope held a value."""
    service = _service(project_root)
    service.patch_config_setting(path="workflow.max_rounds", value=7)
    mark = _mark(service)

    service.reset_config_setting(path="workflow.max_rounds")
    service.reset_config_setting(path="workflow.max_rounds")

    assert service.get_settings()["workflow"]["max_rounds"] == 4
    assert "workflow" not in service.paths._read_project_overrides()
    assert _since(service, mark) == [
        ("workflow.max_rounds", "update", "human", "7", "4"),
        ("workflow.max_rounds", "update", "human", "4", "4"),
    ]


# --- the flag sweep ----------------------------------------------------------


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


def _counted_sweeps(service: BackendService, monkeypatch) -> list[int]:
    sweeps: list[int] = []
    original = service.store.sweep_agent_clearable_flags

    def counted():
        sweeps.append(1)
        return original()

    monkeypatch.setattr(service.store, "sweep_agent_clearable_flags", counted)
    return sweeps


@pytest.mark.parametrize(
    ("leaves", "path"),
    [
        (["auto_flag_clearing"], "workflow.auto_flag_clearing"),
        (["auto_flag_clearing"], "workflow"),
        (["full_auto"], "workflow.full_auto"),
        (["full_auto"], "workflow"),
        (["auto_flag_clearing", "full_auto"], "workflow"),
    ],
)
def test_a_reset_that_raises_flag_clearing_sweeps_once_and_answers_with_it(
    project_root: Path, monkeypatch, leaves: list, path: str
) -> None:
    """The user's layer holds the leaf or the umbrella on and the project's
    holds it off; clearing the project's value raises the effective flag
    clearing, and the reset sweeps as a write reaching the same state does."""
    service = _service(project_root)
    _standing_clearable_flag(service, "SWEPT")
    for leaf in leaves:
        service.store.patch_config(f"workflow.{leaf}", True, "user", actor="human")
    for leaf in leaves:
        service.store.patch_config(f"workflow.{leaf}", False, "project", actor="human")
    sweeps = _counted_sweeps(service, monkeypatch)

    answer = service.reset_config_setting(path=path)

    assert answer["agent_flag_clearing_sweep"] == {"cleared": ["SWEPT"]}
    assert len(sweeps) == 1
    assert service.store.get_node("SWEPT").node.flagged is False


@pytest.mark.parametrize(
    ("layers", "path", "scope"),
    [
        # Clearing the user's raised leaf lowers it.
        ({"user": {"auto_flag_clearing": True}}, "workflow.auto_flag_clearing", "user"),
        ({"user": {"full_auto": True}}, "workflow", "user"),
        # The project's value stays in force over the user's.
        (
            {"user": {"full_auto": True}, "project": {"full_auto": True}},
            "workflow.full_auto",
            "user",
        ),
        # Flag clearing is on before the reset and after it.
        (
            {"user": {"auto_flag_clearing": True}, "project": {"full_auto": True}},
            "workflow.full_auto",
            "project",
        ),
        # The reset reaches no autonomy setting.
        (
            {"user": {"full_auto": True}, "project": {"full_auto": False, "max_rounds": 7}},
            "workflow.max_rounds",
            "project",
        ),
    ],
)
def test_a_reset_that_raises_no_flag_clearing_sweeps_nothing(
    project_root: Path, monkeypatch, layers: dict, path: str, scope: str
) -> None:
    """The writers keep both layers sparse, so the layers are written as files."""
    service = _service(project_root)
    _standing_clearable_flag(service, "STANDING")
    user_file = global_config.global_config_path()
    user_file.parent.mkdir(parents=True, exist_ok=True)
    user_file.write_text(json.dumps({"workflow": layers["user"]}), encoding="utf-8")
    if "project" in layers:
        config = json.loads(service.paths.config_path.read_text(encoding="utf-8"))
        config["workflow"] = layers["project"]
        service.paths.config_path.write_text(json.dumps(config), encoding="utf-8")
    sweeps = _counted_sweeps(service, monkeypatch)

    answer = service.reset_config_setting(path=path, scope=scope)

    assert "agent_flag_clearing_sweep" not in answer
    assert sweeps == []
    assert service.store.get_node("STANDING").node.flagged is True


def test_the_reset_route_answers_with_the_sweep(project_root: Path) -> None:
    from fastapi.testclient import TestClient

    from openphysics.daemon import create_app

    service = _service(project_root)
    _standing_clearable_flag(service, "SWEPT")
    service.store.patch_config("workflow.full_auto", True, "user", actor="human")
    service.store.patch_config("workflow.full_auto", False, "project", actor="human")
    client = TestClient(create_app(service=service))

    response = client.post("/settings/reset", json={"path": "workflow", "scope": "project"})

    assert response.status_code == 200
    assert response.json()["agent_flag_clearing_sweep"] == {"cleared": ["SWEPT"]}


def test_a_reset_validates_nothing(project_root: Path) -> None:
    """The research question's default is the empty string, which its own
    validator refuses; a reset falls back to it all the same."""
    service = _service(project_root)
    service.patch_config_setting(path="research_question", value="What is a monopole?")
    with pytest.raises(ValidationError):
        service.patch_config_setting(path="research_question", value="")

    service.reset_config_setting(path="research_question")

    assert service.get_settings()["research_question"] == ""
