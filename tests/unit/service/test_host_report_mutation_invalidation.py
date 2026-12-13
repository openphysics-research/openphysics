"""Mutation-local report-cache invalidation policy.

These tests intentionally inspect cache epochs instead of using timing.  They
cover the service seams which mutate a readiness/capabilities input in-process;
daemon revision observation covers cross-process and skill-source invalidation.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import openphysics.capabilities.git as git_module
import openphysics.service as service_module
import openphysics.skills as skills_module
import openphysics.skills.compositor as compositor_module
from openphysics.service import (
    BackendService,
    get_scoped_backend,
    scoped_host_report_backends_snapshot,
)
from openphysics.skills.compose_coordinator import ComposeOutcome


class _Store:
    """Small mutable store double for mutation-boundary tests."""

    def __init__(self) -> None:
        self.config: dict[str, Any] = {
            "provider": "codex",
            "capabilities": {
                "git": {"enabled": False},
                "python": {"enabled": True},
            },
            "staff": [],
            "workflow": {
                "auto_flag_clearing": False,
                "labels_locked": True,
                "knowledge_source_strictness": "balanced",
                "flag_repair_mode": False,
            },
            "integration": {"allow_adhoc_dependencies": True},
            "digester": {"notes_enabled": True, "emit_prenodes": True},
        }
        self.state: dict[str, Any] = {}

    def load_config(self) -> dict[str, Any]:
        return self.config

    def _set(self, path: str, value: Any) -> None:
        parts = [part for part in path.split(".") if part]
        current = self.config
        for part in parts[:-1]:
            current = current.setdefault(part, {})
        current[parts[-1]] = value

    def update_provider_setting(self, provider: str, *, prepare=None) -> dict[str, Any]:
        config = deepcopy(self.config)
        if prepare is not None:
            prepare(config)
        config["provider"] = provider
        self.config = config
        return self.config

    def update_staff_roster(self, mutator: Any, *, validate: Any = None) -> dict[str, Any]:
        roster = mutator(list(self.config.get("staff") or []))
        if validate is not None:
            validate(roster)
        self.config["staff"] = roster
        return self.config

    def update_staff_setting(self, staff: list[Any]) -> dict[str, Any]:
        return self.update_staff_roster(lambda _roster: list(staff))

    def update_flag_repair_mode(self, enabled: bool) -> dict[str, Any]:
        self._set("workflow.flag_repair_mode", enabled)
        return self.config

    def update_agent_flag_clearing(self, enabled: bool) -> dict[str, Any]:
        self._set("workflow.auto_flag_clearing", enabled)
        return self.config

    def update_labels_locked(self, enabled: bool) -> dict[str, Any]:
        self._set("workflow.labels_locked", enabled)
        return self.config

    def sweep_agent_clearable_flags(self) -> dict[str, Any]:
        return {"cleared": []}

    def patch_config(
        self,
        path: str,
        value: Any,
        scope: str = "project",
        *,
        actor: str = "human",
        daemon_owned_write: bool = False,
    ) -> dict[str, Any]:
        del scope, actor, daemon_owned_write
        self._set(path, value)
        return self.config

    def reset_config(self, path: str, scope: str = "project") -> dict[str, Any]:
        del scope
        self._set(path, None)
        return self.config

    def config_update_gate(self, path: str) -> str:
        del path
        return "apply"

    def update_workflow_settings(self, **fields: Any) -> dict[str, Any]:
        for field, value in fields.items():
            self._set(f"workflow.{field}", value)
        return self.config

    def update_workflow_feature_settings(self, **fields: Any) -> dict[str, Any]:
        for field, value in fields.items():
            path = (
                f"capabilities.{field}" if field.startswith("cartography.") else field
            )
            self._set(path, value)
        return self.config

    def set_state_value(self, key: str, value: Any, **_: Any) -> None:
        self.state[key] = value

    def get_state_value(self, key: str) -> Any:
        return self.state.get(key)

    def bump_settings_revision(self) -> None:
        pass

    def record_provider_artifact_manifest(self, **_: Any) -> dict[str, Any]:
        return {"manifest_id": "test"}


def _service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> BackendService:
    service = BackendService(tmp_path / "project")
    store = _Store()
    service._store = store
    monkeypatch.setattr(service, "get_settings_resolved", lambda: store.config)
    monkeypatch.setattr(service, "_validate_main_staffing", lambda staff: None)
    return service


def _composed_outcome() -> ComposeOutcome:
    """What the compose seam returns for a pass that ran and succeeded."""
    return ComposeOutcome(status="composed", result={"ok": True, "diagnostics": []})


def _epochs(service: BackendService) -> tuple[int, int, int]:
    with service._host_reports_lock:
        return (
            service._host_snapshot_state.epoch,
            service._readiness_report_state.epoch,
            service._capabilities_report_state.epoch,
        )


def _delta(
    before: tuple[int, int, int], after: tuple[int, int, int]
) -> tuple[int, int, int]:
    return tuple(new - old for old, new in zip(before, after, strict=True))


@pytest.mark.parametrize(
    ("component", "invalidate"),
    [
        (
            "provider",
            lambda service: service.invalidate_runtime_state("provider"),
        ),
        (
            "search",
            lambda service: service.invalidate_external_settings_revision(),
        ),
    ],
)
def test_runtime_component_build_crossing_invalidation_cannot_publish_stale_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    component: str,
    invalidate: Any,
) -> None:
    service = _service(tmp_path, monkeypatch)
    stale = object()
    current = object()
    first_build_started = threading.Event()
    release_first_build = threading.Event()
    builds: list[object] = []
    lock_was_free: list[bool] = []

    def build(requested: str) -> object:
        assert requested == component
        acquired = service._runtime_components_lock.acquire(blocking=False)
        lock_was_free.append(acquired)
        if acquired:
            service._runtime_components_lock.release()
        candidate = stale if not builds else current
        builds.append(candidate)
        if candidate is stale:
            first_build_started.set()
            assert release_first_build.wait(timeout=5)
        return candidate

    monkeypatch.setattr(service, "_build_component", build)
    with ThreadPoolExecutor(max_workers=1) as executor:
        result_future = executor.submit(lambda: getattr(service, component))
        try:
            assert first_build_started.wait(timeout=5)
            invalidate(service)
        finally:
            release_first_build.set()
        result = result_future.result(timeout=5)

    assert result is current
    assert getattr(service, f"_{component}") is current
    assert builds == [stale, current]
    assert lock_was_free == [True, True]


def test_git_identity_probe_crossing_invalidation_cannot_publish_late_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path, monkeypatch)
    first_probe_started = threading.Event()
    release_first_probe = threading.Event()
    probed_names: list[str] = []
    lock_was_free: list[bool] = []

    monkeypatch.setattr(service, "_git_enabled", lambda: True)
    monkeypatch.setattr(
        git_module.GitConfig,
        "from_project",
        staticmethod(lambda paths: object()),
    )

    def current_identity(paths: Any, *, config: Any) -> tuple[str, str]:
        del paths, config
        acquired = service._runtime_components_lock.acquire(blocking=False)
        lock_was_free.append(acquired)
        if acquired:
            service._runtime_components_lock.release()
        name = "stale" if not probed_names else "current"
        probed_names.append(name)
        if name == "stale":
            first_probe_started.set()
            assert release_first_probe.wait(timeout=5)
        return name, f"{name}@example.test"

    monkeypatch.setattr(git_module, "current_committer_identity", current_identity)
    monkeypatch.setattr(
        git_module,
        "inheritable_identity_present",
        lambda paths, *, config: True,
    )
    monkeypatch.setattr(
        git_module,
        "identity_write_scope",
        lambda paths, *, config: "project",
    )

    with ThreadPoolExecutor(max_workers=1) as executor:
        report_future = executor.submit(service._git_identity_report)
        try:
            assert first_probe_started.wait(timeout=5)
            service.invalidate_external_settings_revision()
        finally:
            release_first_probe.set()
        report = report_future.result(timeout=5)

    assert report["effective_name"] == "current"
    assert service._git_identity_cache is not None
    assert service._git_identity_cache["effective_name"] == "current"
    assert probed_names == ["stale", "current"]
    assert lock_was_free == [True, True]


def test_scoped_backend_lookup_and_snapshot_share_one_registry_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ambient = BackendService(tmp_path / "ambient", process="daemon")
    scoped_root = ambient.paths.root / "child"
    scoped_root.mkdir(parents=True)
    monkeypatch.setattr(service_module, "_SCOPED_BACKENDS", {})

    constructor_started = threading.Event()
    snapshot_started = threading.Event()
    release_constructor = threading.Event()
    constructed: list[Any] = []

    def construct(project_root: Path, *, process: str) -> Any:
        backend = SimpleNamespace(
            paths=SimpleNamespace(root=Path(project_root).resolve()),
            process=process,
        )
        constructed.append(backend)
        constructor_started.set()
        assert release_constructor.wait(timeout=5)
        return backend

    monkeypatch.setattr(service_module, "BackendService", construct)
    callers = 8
    with ThreadPoolExecutor(max_workers=callers + 1) as executor:
        lookups = [
            executor.submit(get_scoped_backend, ambient, str(scoped_root))
            for _ in range(callers)
        ]
        assert constructor_started.wait(timeout=5)

        def take_snapshot() -> tuple[Any, ...]:
            snapshot_started.set()
            return scoped_host_report_backends_snapshot(ambient)

        snapshot_future = executor.submit(take_snapshot)
        try:
            assert snapshot_started.wait(timeout=5)
        finally:
            release_constructor.set()
        results = [future.result(timeout=5) for future in lookups]
        snapshot = snapshot_future.result(timeout=5)

    assert len(constructed) == 1
    assert all(result is constructed[0] for result in results)
    assert snapshot == (ambient, constructed[0])

    # Embedders may alias the ambient backend into the scoped registry. The
    # daemon-facing snapshot remains identity-unique and keeps ambient first.
    with service_module._SCOPED_BACKENDS_LOCK:
        service_module._SCOPED_BACKENDS[ambient.paths.root] = ambient
    assert scoped_host_report_backends_snapshot(ambient) == (
        ambient,
        constructed[0],
    )


@pytest.mark.parametrize(
    ("label", "mutate", "expected"),
    [
        (
            "runtime provider replacement",
            lambda service: service.invalidate_runtime_state("provider"),
            (0, 1, 1),
        ),
        (
            "runtime capability replacement",
            lambda service: service.invalidate_runtime_state("capabilities"),
            (0, 1, 1),
        ),
        (
            "provider setter",
            lambda service: service.update_provider_setting("claude_code"),
            (0, 1, 1),
        ),
        (
            "staff setter",
            lambda service: service.update_staff_setting([]),
            (0, 1, 0),
        ),
        (
            "staff members save",
            lambda service: service.save_staff_members(
                staff=[
                    {"uid": "main", "slot": "main", "enabled": True,
                     "roles": ["orchestrator", "assistant"]}
                ]
            ),
            (0, 1, 0),
        ),
        (
            "special flag-clearing setter",
            lambda service: service.update_agent_flag_clearing(True),
            (0, 1, 0),
        ),
        (
            "special labels setter",
            lambda service: service.update_labels_locked(False),
            (0, 1, 0),
        ),
        (
            "generic patch capability path",
            lambda service: service.patch_config_setting(
                path="capabilities.python.enabled", value=False
            ),
            (0, 1, 1),
        ),
        (
            "generic patch capability executable path",
            lambda service: service.patch_config_setting(
                path="capabilities.mathematica.executable",
                value="/opt/wolframscript",
            ),
            (1, 2, 2),
        ),
        (
            # A group's value is the writing of its settings, and what follows
            # the write runs once for all of them: one setting naming an
            # executable re-asks the host once, and the registry is rebuilt once.
            "generic patch capability group carrying an executable",
            lambda service: service.patch_config_setting(
                path="capabilities.mathematica",
                value={"enabled": True, "wolframscript_path": "/opt/wolframscript"},
            ),
            (1, 2, 2),
        ),
        (
            "generic patch capability group of toggles",
            lambda service: service.patch_config_setting(
                path="capabilities",
                value={"python": {"enabled": False}, "git": {"enabled": False}},
            ),
            (0, 1, 1),
        ),
        (
            "generic patch compose-state path",
            lambda service: service.patch_config_setting(
                path="integration.allow_adhoc_dependencies", value=False
            ),
            (0, 1, 0),
        ),
        (
            # The umbrella has no dedicated setter, so the generic patch route
            # is its only write path. It raises the same effective values the
            # leaves do, so it lands in the same scope they do.
            "generic patch autonomy umbrella path",
            lambda service: service.patch_config_setting(
                path="workflow.full_auto", value=True
            ),
            (0, 1, 0),
        ),
        (
            "generic reset compose-state path",
            lambda service: service.reset_config_setting(path="workflow.labels_locked"),
            (0, 1, 0),
        ),
        (
            "generic set-config capability path",
            lambda service: service.set_config(
                values={"capabilities.python.enabled": False}, actor="human"
            ),
            (0, 1, 1),
        ),
        (
            "store workflow wrapper",
            lambda service: service.update_workflow_settings(
                knowledge_source_strictness="graph-only"
            ),
            (0, 1, 0),
        ),
        (
            "store workflow-feature digester wrapper",
            lambda service: service.update_workflow_feature_settings(
                **{"digester.emit_prenodes": False}
            ),
            (0, 1, 0),
        ),
        (
            "store workflow-feature cartography wrapper",
            lambda service: service.update_workflow_feature_settings(
                **{"cartography.enabled": True}
            ),
            (0, 1, 1),
        ),
        (
            "store workflow-feature cartography threshold",
            lambda service: service.update_workflow_feature_settings(
                **{"cartography.suggest_when_unclustered_count_exceeds": 12}
            ),
            (1, 2, 2),
        ),
        (
            "flag-repair-mode remains ambient",
            lambda service: service.update_flag_repair_mode(True),
            (0, 0, 0),
        ),
        (
            "ordinary workflow knobs remain ambient",
            lambda service: service.update_workflow_settings(max_rounds=7),
            (0, 0, 0),
        ),
        (
            "graph extension state remains ambient",
            lambda service: service.save_graph_fold_state({"lanes": []}),
            (0, 0, 0),
        ),
    ],
)
def test_mutation_matrix_advances_only_affected_epochs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    label: str,
    mutate: Any,
    expected: tuple[int, int, int],
) -> None:
    service = _service(tmp_path, monkeypatch)
    before = _epochs(service)

    mutate(service)

    assert _delta(before, _epochs(service)) == expected, label


def test_explicit_rescans_reask_the_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``readiness()`` and ``capabilities_report()`` are the documented
    explicit-rescan entry points: unlike a config write, they re-take the
    machine facts rather than reassembling against the retained snapshot."""
    service = _service(tmp_path, monkeypatch)
    monkeypatch.setattr(
        service,
        "_capability_host_snapshot_uncached",
        lambda: {"capabilities": {}, "availability": {}},
    )
    monkeypatch.setattr(
        service,
        "_readiness_uncached",
        lambda host: {
            "project_root": str(service.paths.root),
            "provider": "test",
            "overall_status": "ready",
            "checks": [],
            "setup_actions": [],
        },
    )
    monkeypatch.setattr(service, "_capabilities_report_uncached", lambda host: [])

    before = _epochs(service)
    service.readiness()
    assert _delta(before, _epochs(service)) == (1, 1, 1)

    before = _epochs(service)
    service.capabilities_report()
    assert _delta(before, _epochs(service)) == (1, 1, 1)


def test_initialization_invalidates_preinit_result_before_next_read(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = BackendService(project_root)
    seen_epochs: list[int] = []
    monkeypatch.setattr(
        service,
        "_capability_host_snapshot_uncached",
        lambda: {"capabilities": {}, "availability": {}},
    )

    def assemble(_: Any) -> dict[str, Any]:
        epoch = service.readiness_epoch()
        seen_epochs.append(epoch)
        return {
            "project_root": str(service.paths.root),
            "provider": "test",
            "overall_status": "unknown",
            "checks": [{"epoch": epoch}],
            "setup_actions": [],
        }

    monkeypatch.setattr(service, "_readiness_uncached", assemble)
    monkeypatch.setattr(service, "_disable_absent_capabilities", lambda: [])
    service._provider = SimpleNamespace(
        setup_actions=lambda: (),
        initial_setup_action_ids=lambda: (),
        # Initialization seeds the provider's default staffing preset off the
        # capabilities; this stub offers none.
        capabilities=lambda: SimpleNamespace(staffing_presets=[]),
    )

    assert service.readiness_for_ui()["checks"] == [{"epoch": 0}]
    service.initialize_project()
    # Readiness changes when the folder becomes a project, when it gains a
    # Python environment, and when setup completes and composition can begin.
    assert service.readiness_for_ui()["checks"] == [{"epoch": 3}]
    assert seen_epochs == [0, 3]


def test_cartography_workflow_feature_rebuilds_the_capability_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path, monkeypatch)
    service._capabilities = object()

    before = _epochs(service)
    service.update_workflow_feature_settings(**{"cartography.enabled": True})

    assert service._capabilities is None
    assert _delta(before, _epochs(service)) == (0, 1, 1)


def test_handshake_composition_and_setup_are_readiness_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path, monkeypatch)

    before = _epochs(service)
    service.record_mcp_handshake(started_at="t", tools=["graph.get_node"])
    assert _delta(before, _epochs(service)) == (0, 1, 0)

    @dataclass
    class _Manifest:
        manifest_version: int = 1
        source_inputs_hash: str = "source"
        stale_check_hash: str = "stale"

    composed = SimpleNamespace(
        ok=True,
        diagnostics=[],
        bundles=[],
        manifest=_Manifest(),
        role_summaries=SimpleNamespace(summaries={}, delegation_summaries={}),
        # `compose_skills` passes this through to `render_skill_artifacts`; the
        # real result carries it as a plain `str` (compositor.py `canon_body`).
        canon_body="",
    )
    library = SimpleNamespace(canon_body=lambda: "")
    service._provider = SimpleNamespace(
        provider_name="test",
        setup_actions=lambda: (SimpleNamespace(id="test.repair"),),
        capabilities=lambda: {},
        render_skill_artifacts=lambda *args, **kwargs: [],
        resolve_model_effort=lambda staff: {},
        resolve_instruction_visibility=lambda request: {},
        run_setup_action=lambda action, root: SimpleNamespace(
            changed_files=["settings"], metadata={}
        ),
    )
    monkeypatch.setattr(skills_module, "load_builtin_source_library", lambda: library)
    monkeypatch.setattr(
        compositor_module,
        "compose_instruction_bundles",
        lambda *args, **kwargs: composed,
    )
    monkeypatch.setattr(
        service, "_capability_host_snapshot_for_ui", lambda: {"capabilities": {}}
    )
    monkeypatch.setattr(service, "compose_state_snapshot", lambda **kwargs: {})
    service._logger = SimpleNamespace(
        info=lambda *args, **kwargs: None, error=lambda *args, **kwargs: None
    )

    before = _epochs(service)
    assert service.compose_skills()["ok"] is True
    assert _delta(before, _epochs(service)) == (0, 1, 0)

    before = _epochs(service)
    service.run_provider_setup_action(action_id="test.repair")
    assert _delta(before, _epochs(service)) == (0, 1, 0)


def test_wizard_completion_uses_the_shared_config_write_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path, monkeypatch)
    workspace_calls: list[bool] = []
    monkeypatch.setattr(
        service, "_ensure_git_workspace", lambda: workspace_calls.append(True)
    )

    before = _epochs(service)
    assert service.commit_wizard_step2() == {"ok": True}

    assert _delta(before, _epochs(service)) == (0, 1, 1)
    assert workspace_calls == [True]


def test_install_transitions_invalidate_outside_job_lock_and_publish_running_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path, monkeypatch)
    plugin = SimpleNamespace(
        install_package_commands=lambda package: [["install", package]]
    )
    monkeypatch.setattr(
        service, "_install_family", lambda capability_id: (plugin, "sympy")
    )
    monkeypatch.setattr(service, "_has_venv_axis", lambda parent: False)
    monkeypatch.setattr(
        service,
        "_capability_host_snapshot_uncached",
        lambda: {"capabilities": {}, "availability": {}},
    )
    monkeypatch.setattr(
        service,
        "_capabilities_report_uncached",
        lambda host: [
            {"install_state": (service._install_jobs.get("sympy") or {}).get("state")}
        ],
    )

    started: list[bool] = []

    class _Thread:
        def __init__(self, **_: Any) -> None:
            pass

        def start(self) -> None:
            started.append(True)

    monkeypatch.setattr("openphysics.service.threading.Thread", _Thread)
    lock_free: list[bool] = []

    def checked(name: str) -> Any:
        original = getattr(service, name)

        def invalidate() -> tuple[int, int]:
            acquired = service._install_jobs_lock.acquire(blocking=False)
            lock_free.append(acquired)
            if acquired:
                service._install_jobs_lock.release()
            return original()

        return invalidate

    # The start overlay is report state; only the terminal transition installed
    # something and re-asks the host. Both must publish outside the job lock.
    monkeypatch.setattr(service, "invalidate_reports", checked("invalidate_reports"))
    monkeypatch.setattr(
        service, "invalidate_host_topology", checked("invalidate_host_topology")
    )

    before = _epochs(service)
    assert service.install_capability_package(capability_id="sympy")["started"] is True
    assert _delta(before, _epochs(service)) == (0, 1, 1)
    assert started == [True]
    assert service.capabilities_for_ui() == [{"install_state": "running"}]

    before = _epochs(service)
    service._finish_install_job("sympy", error="failed")
    assert _delta(before, _epochs(service)) == (1, 1, 1)
    assert service.capabilities_for_ui() == [{"install_state": "failed"}]

    # A retry makes the running state visible again; successful completion clears
    # it, refreshes the host topology, and recomposes only after invalidation.
    assert service.install_capability_package(capability_id="sympy")["started"] is True
    composed: list[bool] = []
    monkeypatch.setattr(
        service,
        "request_compose",
        lambda **kwargs: composed.append(True) or _composed_outcome(),
    )
    before = _epochs(service)
    service._finish_install_job("sympy", error=None)
    assert _delta(before, _epochs(service)) == (1, 1, 1)
    assert service.capabilities_for_ui() == [{"install_state": None}]
    assert composed == [True]
    assert lock_free == [True, True, True, True]


@pytest.mark.parametrize("failure_phase", ["construct", "start"])
def test_install_worker_start_failure_transitions_to_retryable_failed_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_phase: str,
) -> None:
    service = _service(tmp_path, monkeypatch)
    plugin = SimpleNamespace(
        install_package_commands=lambda package: [["install", package]]
    )
    monkeypatch.setattr(
        service, "_install_family", lambda capability_id: (plugin, "sympy")
    )
    monkeypatch.setattr(service, "_has_venv_axis", lambda parent: False)
    settings_bumps: list[bool] = []
    monkeypatch.setattr(
        service.store,
        "bump_settings_revision",
        lambda: settings_bumps.append(True),
    )
    fail = {"enabled": True}
    started: list[bool] = []

    class _Thread:
        def __init__(self, **_: Any) -> None:
            if fail["enabled"] and failure_phase == "construct":
                raise RuntimeError("thread construction failed")

        def start(self) -> None:
            if fail["enabled"] and failure_phase == "start":
                raise RuntimeError("thread start failed")
            started.append(True)

    monkeypatch.setattr("openphysics.service.threading.Thread", _Thread)

    before = _epochs(service)
    result = service.install_capability_package(capability_id="sympy")

    assert result["ok"] is False
    assert result["started"] is False
    assert "Could not start" in result["message"]
    assert service._install_jobs["sympy"] == {
        "state": "failed",
        "message": result["message"],
    }
    # Running became visible, then the synchronous terminal failure replaced it.
    assert _delta(before, _epochs(service)) == (1, 2, 2)
    assert settings_bumps == [True]

    fail["enabled"] = False
    before_retry = _epochs(service)
    retry = service.install_capability_package(capability_id="sympy")

    assert retry["ok"] is True
    assert retry["started"] is True
    assert service._install_jobs["sympy"]["state"] == "running"
    assert _delta(before_retry, _epochs(service)) == (0, 1, 1)
    assert settings_bumps == [True]
    assert started == [True]


def test_successful_install_real_compose_folds_manifest_readiness_invalidation(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service._install_jobs["sympy"] = {"state": "running", "message": ""}
    monkeypatch.setattr(
        service,
        "_capability_host_snapshot_for_ui",
        lambda: {"capabilities": {}, "availability": {}},
    )
    compose_calls: list[dict[str, Any]] = []
    original_compose = service.compose_skills

    def compose(**kwargs: Any) -> dict[str, Any]:
        compose_calls.append(dict(kwargs))
        return original_compose(**kwargs)

    monkeypatch.setattr(service, "compose_skills", compose)

    before = _epochs(service)
    service._finish_install_job("sympy", error=None)

    assert _delta(before, _epochs(service)) == (1, 1, 1)
    assert compose_calls == [{"_invalidate_readiness": False}]
    assert service.list_skill_manifests(limit=1)


def test_install_compose_fence_does_not_bump_for_old_epoch_flight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path, monkeypatch)
    with service._host_reports_lock:
        service._readiness_report_state.epoch = 2
        service._readiness_report_state.flight = SimpleNamespace(epoch=1)

    assert service._refresh_readiness_if_epoch_was_consumed(1) is False
    assert service.readiness_epoch() == 2


@pytest.mark.parametrize(
    ("independent_invalidation", "expected_readiness_delta"),
    [(False, 2), (True, 3)],
)
def test_successful_install_refreshes_readiness_consumed_during_real_compose(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    independent_invalidation: bool,
    expected_readiness_delta: int,
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service._install_jobs["sympy"] = {"state": "running", "message": ""}
    monkeypatch.setattr(
        service,
        "_capability_host_snapshot_uncached",
        lambda: {"capabilities": {}, "availability": {}},
    )
    compose_calls: list[dict[str, Any]] = []
    original_compose = service.compose_skills

    def compose(**kwargs: Any) -> dict[str, Any]:
        compose_calls.append(dict(kwargs))
        return original_compose(**kwargs)

    monkeypatch.setattr(service, "compose_skills", compose)
    record_entered = threading.Event()
    release_record = threading.Event()
    manifest_written = threading.Event()
    original_record = service.store.record_provider_artifact_manifest

    def record_manifest(**kwargs: Any) -> dict[str, Any]:
        record_entered.set()
        assert release_record.wait(timeout=10)
        result = original_record(**kwargs)
        manifest_written.set()
        return result

    monkeypatch.setattr(
        service.store,
        "record_provider_artifact_manifest",
        record_manifest,
    )
    refresh_assembled = threading.Event()

    def assemble(_host_snapshot: Any) -> dict[str, Any]:
        tag = "current" if manifest_written.is_set() else "stale"
        if tag == "current":
            refresh_assembled.set()
        return {
            "project_root": str(project_root),
            "provider": "test",
            "overall_status": "ready",
            "checks": [{"id": "manifest", "status": "ready", "tag": tag}],
            "setup_actions": [],
        }

    monkeypatch.setattr(service, "_readiness_uncached", assemble)

    before = _epochs(service)
    with ThreadPoolExecutor(max_workers=1) as executor:
        finish = executor.submit(service._finish_install_job, "sympy", error=None)
        try:
            assert record_entered.wait(timeout=10)
            if independent_invalidation:
                # Advance beyond the terminal epoch while composition is still
                # blocked. This current-epoch completion is also pre-manifest and
                # must be fenced; the terminal epoch equality check used to miss it.
                service.invalidate_readiness_report()
            stale = service.readiness_for_ui()
            assert stale["checks"][0]["tag"] == "stale"
            assert service.readiness_for_agent()["checks"][0]["tag"] == "stale"
        finally:
            release_record.set()
        finish.result(timeout=10)

    assert refresh_assembled.wait(timeout=10)
    fresh = service.readiness_for_ui()
    assert fresh["checks"][0]["tag"] == "current"
    assert service.readiness_for_agent()["checks"][0]["tag"] == "current"
    assert service._readiness_cache_epoch == service.readiness_epoch()
    assert _delta(before, _epochs(service)) == (
        1,
        expected_readiness_delta,
        1,
    )
    assert compose_calls == [{"_invalidate_readiness": False}]


def test_install_terminal_transition_acknowledges_worker_local_settings_write_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path, monkeypatch)
    service._install_jobs["sympy"] = {"state": "running", "message": ""}
    events: list[Any] = []
    ticket = object()

    class _Observer:
        def begin_local_settings_write(self, backend: BackendService) -> object:
            assert backend is service
            events.append("begin")
            return ticket

        def complete_local_settings_write(
            self, backend: BackendService, observed_ticket: object
        ) -> None:
            assert backend is service
            assert observed_ticket is ticket
            events.append("complete")

    service._daemon_host_report_revision_observer = _Observer()
    monkeypatch.setattr(
        "openphysics.capabilities.base.clear_package_presence_cache",
        lambda: events.append("clear_presence"),
    )
    original_invalidate = service.invalidate_host_topology

    def invalidate() -> tuple[int, int]:
        assert "sympy" not in service._install_jobs
        events.append("invalidate")
        return original_invalidate()

    monkeypatch.setattr(service, "invalidate_host_topology", invalidate)
    monkeypatch.setattr(
        service,
        "request_compose",
        lambda **kwargs: events.append(("compose", kwargs["trigger"]))
        or _composed_outcome(),
    )

    def bump_settings_revision() -> None:
        events.append("bump")
        raise RuntimeError("signal failure is swallowed")

    monkeypatch.setattr(service.store, "bump_settings_revision", bump_settings_revision)

    before = _epochs(service)
    service._finish_install_job("sympy", error=None)

    assert _delta(before, _epochs(service)) == (1, 1, 1)
    assert events == [
        "begin",
        "clear_presence",
        "invalidate",
        ("compose", "capability_install"),
        "bump",
        "complete",
    ]


@pytest.mark.parametrize(
    ("acknowledged", "expected_compose_providers", "expected_epoch_delta"),
    [
        (True, ["codex"], (1, 1, 1)),
        (False, ["codex", "claude_code"], (1, 2, 2)),
    ],
)
def test_install_recomposes_current_provider_only_after_ambiguous_observer_result(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    acknowledged: bool,
    expected_compose_providers: list[str],
    expected_epoch_delta: tuple[int, int, int],
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    # The provider is put in place, not switched: a switch composes, and this
    # test is about the compose the install completion drives.
    service.store.update_provider_setting("codex")
    service.invalidate_runtime_state("provider")
    service._install_jobs["sympy"] = {"state": "running", "message": ""}
    monkeypatch.setattr(
        service,
        "_capability_host_snapshot_for_ui",
        lambda: {"capabilities": {}, "availability": {}},
    )
    compose_providers: list[str] = []
    original_compose = service.compose_skills

    def compose(**kwargs: Any) -> dict[str, Any]:
        compose_providers.append(str(service.get_settings().get("provider")))
        return original_compose(**kwargs)

    monkeypatch.setattr(service, "compose_skills", compose)
    ticket = object()

    class _Observer:
        def begin_local_settings_write(self, backend: BackendService) -> object:
            assert backend is service
            return ticket

        def complete_local_settings_write(
            self, backend: BackendService, observed_ticket: object
        ) -> bool:
            assert backend is service
            assert observed_ticket is ticket
            if not acknowledged:
                # Model an external writer landing after the worker's ticket.
                # The daemon observer has already classified the completion as
                # ambiguous and conservatively invalidates current components.
                service.store.update_provider_setting("claude_code")
                service.invalidate_external_settings_revision()
            return acknowledged

    service._daemon_host_report_revision_observer = _Observer()

    before = _epochs(service)
    service._finish_install_job("sympy", error=None)

    assert compose_providers == expected_compose_providers
    assert _delta(before, _epochs(service)) == expected_epoch_delta
    latest = service.list_skill_manifests(limit=1)[0]
    assert latest["provider"] == expected_compose_providers[-1]


@pytest.mark.parametrize(
    ("throw_at", "expected_observer_events"),
    [
        ("begin", ["begin"]),
        ("complete", ["begin", "complete"]),
    ],
)
def test_install_terminal_transition_ignores_throwing_revision_observer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    throw_at: str,
    expected_observer_events: list[str],
) -> None:
    service = _service(tmp_path, monkeypatch)
    service._install_jobs["sympy"] = {"state": "running", "message": ""}
    observer_events: list[str] = []
    settings_bumps: list[bool] = []
    ticket = object()

    class _ThrowingObserver:
        def begin_local_settings_write(self, backend: BackendService) -> object:
            assert backend is service
            observer_events.append("begin")
            if throw_at == "begin":
                raise RuntimeError("begin failed")
            return ticket

        def complete_local_settings_write(
            self, backend: BackendService, observed_ticket: object
        ) -> None:
            assert backend is service
            assert observed_ticket is ticket
            observer_events.append("complete")
            if throw_at == "complete":
                raise RuntimeError("complete failed")

    service._daemon_host_report_revision_observer = _ThrowingObserver()
    monkeypatch.setattr(
        "openphysics.capabilities.base.clear_package_presence_cache",
        lambda: None,
    )
    monkeypatch.setattr(
        service.store,
        "bump_settings_revision",
        lambda: settings_bumps.append(True),
    )

    before = _epochs(service)
    service._finish_install_job("sympy", error="install failed")

    assert service._install_jobs["sympy"] == {
        "state": "failed",
        "message": "install failed",
    }
    assert _delta(before, _epochs(service)) == (1, 1, 1)
    assert settings_bumps == [True]
    assert observer_events == expected_observer_events


def test_git_workspace_write_through_invalidates_capabilities_immediately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path, monkeypatch)
    service._git_identity_cache = {"name": "stale"}
    monkeypatch.setattr(
        git_module,
        "ensure_git_workspace_and_initial_commit",
        lambda paths, logger: {"status": "initialized"},
    )

    before = _epochs(service)
    service._ensure_git_workspace()

    assert _delta(before, _epochs(service)) == (0, 0, 1)
    assert service._git_identity_cache is None

    service._logger = SimpleNamespace(warning=lambda *args, **kwargs: None)
    monkeypatch.setattr(service, "_git_enabled", lambda: True)
    monkeypatch.setattr(
        git_module,
        "apply_committer_identity",
        lambda paths, logger: {"status": "written"},
    )
    before = _epochs(service)
    assert service.reconcile_git_identity() == {"status": "written"}
    assert _delta(before, _epochs(service)) == (0, 0, 1)
