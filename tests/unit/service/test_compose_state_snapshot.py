"""``BackendService.compose_state_snapshot`` produces the ComposeState the
predicate evaluator consumes.

The snapshot carries the derived predicate keys — ``state.merged_main``
from the staffing shape, ``state.harness`` from the provider, and the
per-capability ``state.<id>_active`` axes — computed from observable
project state at compose time.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService
from openphysics.skills.compose_coordinator import ComposeOutcome


# --- state.merged_main derivation (split-AO / joint-AO is the staffing) ------


def _set_main_staff(service: BackendService, *members: dict) -> None:
    """Replace the staff with the given main members + one Calculator subagent."""
    config = service.store.load_config()
    config["staff"] = [
        {"uid": f"m-{i}", "slot": "main", "enabled": True, "model": None,
         "effort": None, **m}
        for i, m in enumerate(members)
    ] + [
        {"uid": "sub-c", "slot": "subagent", "enabled": True,
         "roles": ["calculator"], "model": None, "effort": None}
    ]
    service.store.save_config(config)


def test_default_staffing_derives_merged_main_true(project_root: Path) -> None:
    """The default roster seeds one merged main member → joint-AO → the derived
    ``state.merged_main`` is True and reaches the snapshot as a bool."""
    service = BackendService(project_root)
    service.initialize_project()
    snapshot = service.compose_state_snapshot()
    assert snapshot.state.get("state.merged_main") is True


def test_two_main_members_derive_merged_main_false(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    _set_main_staff(
        service, {"roles": ["assistant"]}, {"roles": ["orchestrator"]}
    )
    snapshot = service.compose_state_snapshot()
    assert snapshot.state.get("state.merged_main") is False


def test_one_merged_main_member_derives_merged_main_true(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    _set_main_staff(service, {"roles": ["assistant", "orchestrator"]})
    snapshot = service.compose_state_snapshot()
    assert snapshot.state.get("state.merged_main") is True


def test_main_with_one_must_be_main_role_is_not_merged(project_root: Path) -> None:
    """A main member carrying the Assistant plus a non-main role (``calculator``)
    is NOT joint-AO — joint requires one member with *both* the Orchestrator and
    the Assistant, and this one lacks the Orchestrator."""
    service = BackendService(project_root)
    service.initialize_project()
    _set_main_staff(service, {"roles": ["assistant", "calculator"]})
    snapshot = service.compose_state_snapshot()
    assert snapshot.state.get("state.merged_main") is False


def test_merged_main_is_known_predicate_key(project_root: Path) -> None:
    """``state.merged_main`` must be a recognized predicate key so fragments
    gating on it do not silently drop via ``applies_when_unknown_key``."""
    from openphysics.skills.composer.state_namespaces import validate_predicate_key

    assert validate_predicate_key("state.merged_main")


# --- state.<cap>_active derivation (enabled ∧ available) ---------------------


def test_python_derives_active_true(project_root: Path) -> None:
    """Python is always available — its interpreter resolution falls back to the
    daemon's own ``sys.executable`` — so an enabled Python derives ``active=True``
    on any host, reaching the snapshot as a bool."""
    service = BackendService(project_root)
    service.initialize_project()
    snapshot = service.compose_state_snapshot()
    assert snapshot.state.get("state.python_active") is True


def test_disabled_capability_derives_active_false(project_root: Path) -> None:
    """``active = enabled && available``, so turning a capability off in config
    forces ``state.<cap>_active`` False regardless of host availability."""
    service = BackendService(project_root)
    service.initialize_project()
    service.paths.update_config(
        lambda c: {
            **c,
            "capabilities": {
                **c["capabilities"],
                "python": {**c["capabilities"]["python"], "enabled": False},
            },
        }
    )
    active = service._derive_capability_active(service.get_settings())
    assert active["state.python_active"] is False


def test_absent_executable_derives_active_false(project_root: Path) -> None:
    """An enabled capability whose executable is not resolvable is confidently
    host-absent → ``active=False`` (the omission the compose gate keys on)."""
    service = BackendService(project_root)
    service.initialize_project()
    # Point Julia at a name that resolves nowhere on PATH.
    service.paths.update_config(
        lambda c: {
            **c,
            "capabilities": {
                **c["capabilities"],
                "julia": {**c["capabilities"]["julia"],
                          "interpreter": "definitely-not-a-real-julia-xyz"},
            },
        }
    )
    service.invalidate_runtime_state("capabilities")
    active = service._derive_capability_active(service.get_settings())
    assert active["state.julia_active"] is False


def test_cartography_derives_active_from_capabilities_config(
    project_root: Path,
) -> None:
    """Cartography rides the standard capability derivation:
    ``capabilities.cartography.enabled`` defaults off, so
    ``state.cartography_active`` is False on a fresh project; the capability
    is executable-less, so toggling the flag on drives it True on any host,
    and off again drives it False like any other capability."""
    service = BackendService(project_root)
    service.initialize_project()
    active = service._derive_capability_active(service.get_settings())
    assert active["state.cartography_active"] is False

    service.store.update_workflow_feature_settings(**{"cartography.enabled": True})
    service.invalidate_runtime_state("capabilities")
    active = service._derive_capability_active(service.get_settings())
    assert active["state.cartography_active"] is True

    service.store.update_workflow_feature_settings(**{"cartography.enabled": False})
    service.invalidate_runtime_state("capabilities")
    active = service._derive_capability_active(service.get_settings())
    assert active["state.cartography_active"] is False


def test_capability_active_keys_are_known_predicate_keys() -> None:
    """Every derived ``state.<cap>_active`` key must be a recognized predicate key
    so a fragment / pointer gating on it does not silently drop via
    ``applies_when_unknown_key`` (the static-enumeration decision)."""
    from openphysics.skills.composer.state_namespaces import (
        CAPABILITY_IDS,
        validate_predicate_key,
    )

    for cap in CAPABILITY_IDS:
        assert validate_predicate_key(f"state.{cap}_active"), cap


def test_capability_ids_match_registered_capabilities(project_root: Path) -> None:
    """``CAPABILITY_IDS`` (the statically-enumerated ``state.<cap>_active`` key set)
    must equal the live capability registry, so a capability added to the registry
    without registering its ``_active`` key fails loudly here rather than silently
    omitting the derived key / a compose gate. This is the guard the static
    enumeration trades the dynamic library-derive for."""
    from openphysics.skills.composer.state_namespaces import CAPABILITY_IDS

    service = BackendService(project_root)
    service.initialize_project()
    registered = {c.capability_id for c in service.capabilities.list()}
    assert set(CAPABILITY_IDS) == registered, (
        "CAPABILITY_IDS drifted from the capability registry: "
        f"code-only={sorted(set(CAPABILITY_IDS) - registered)}, "
        f"registry-only={sorted(registered - set(CAPABILITY_IDS))}"
    )


# --- Child capability availability derivation --------------------------------


def test_child_active_requires_parent_and_package(project_root: Path) -> None:
    """A child's state.<child>_active = enabled(child) && available(parent) &&
    package_present(child). Verified with a synthetic python-child join."""
    from unittest.mock import patch

    from openphysics.capabilities.base import PackagePresence

    service = BackendService(project_root)
    service.initialize_project()
    settings = service.get_settings()
    settings.setdefault("capabilities", {})["sympy"] = {"enabled": True}

    with patch.object(service, "_composed_children_info",
                      return_value={"sympy": {"parent_id": "python", "package_name": "sympy"}}):
        py = service.capabilities.get("python")
        # package present → child active (python is always available)
        with patch.object(type(py), "package_present", return_value=PackagePresence.PRESENT):
            active = service._derive_capability_active(settings)
        assert active["state.sympy_active"] is True

        # package confidently absent → child inactive
        with patch.object(type(py), "package_present", return_value=PackagePresence.ABSENT):
            active = service._derive_capability_active(settings)
        assert active["state.sympy_active"] is False

        # probe error → fail open → child active
        with patch.object(type(py), "package_present", return_value=PackagePresence.ERROR):
            active = service._derive_capability_active(settings)
        assert active["state.sympy_active"] is True

        # child disabled in config → inactive even when present
        settings["capabilities"]["sympy"] = {"enabled": False}
        with patch.object(type(py), "package_present", return_value=PackagePresence.PRESENT):
            active = service._derive_capability_active(settings)
        assert active["state.sympy_active"] is False


def test_child_inactive_when_parent_disabled(project_root: Path) -> None:
    """A child conjoins its parent's ``enabled``: ``state.<child>_active`` means
    "this content composes", and a disabled parent composes nothing — the key must
    not read true for a child whose guidance renders nowhere."""
    from unittest.mock import patch

    from openphysics.capabilities.base import PackagePresence

    service = BackendService(project_root)
    service.initialize_project()
    settings = service.get_settings()
    settings["capabilities"]["python"] = {
        **settings["capabilities"]["python"],
        "enabled": False,
    }
    py = service.capabilities.get("python")
    with patch.object(type(py), "package_present", return_value=PackagePresence.PRESENT), \
         patch.object(type(py), "venv_package_present", return_value=PackagePresence.PRESENT):
        active = service._derive_capability_active(settings)
    assert active["state.sympy_active"] is False
    assert active["state.python_active"] is False


def test_child_record_never_clobbers_a_plugin_record(project_root: Path) -> None:
    """Defensive guard: a plugin-backed capability declared as someone's child (a
    shape the loader hard-errors) must not overwrite the parent availability record
    the registry loop built — the runtime stays coherent even on an unvalidated
    library."""
    from unittest.mock import patch

    service = BackendService(project_root)
    service.initialize_project()
    with patch.object(
        service,
        "_composed_children_info",
        return_value={"julia": {"parent_id": "python", "package_name": "julia"}},
    ):
        avail = service._capability_availability(service.get_settings())
    assert avail["julia"]["is_child"] is False  # the plugin record survived


def test_child_inactive_when_parent_unavailable(project_root: Path) -> None:
    """The parent conjunct is the dependency guarantee: a child cannot be available
    under a missing parent interpreter, regardless of the package probe."""
    from unittest.mock import patch

    from openphysics.capabilities.base import PackagePresence

    service = BackendService(project_root)
    service.initialize_project()
    # Make julia's interpreter unresolvable → parent unavailable.
    service.paths.update_config(
        lambda c: {
            **c,
            "capabilities": {
                **c["capabilities"],
                "julia": {**c["capabilities"]["julia"], "interpreter": "no-such-julia-xyz"},
                "diffeq": {"enabled": True},
            },
        }
    )
    service.invalidate_runtime_state("capabilities")
    settings = service.get_settings()
    with patch.object(service, "_composed_children_info",
                      return_value={"diffeq": {"parent_id": "julia", "package_name": "DifferentialEquations"}}):
        jl = service.capabilities.get("julia")
        # Even if the probe claims PRESENT, an unavailable parent keeps the child off.
        with patch.object(type(jl), "package_present", return_value=PackagePresence.PRESENT):
            active = service._derive_capability_active(settings)
    assert active["state.diffeq_active"] is False


def test_child_capability_ids_match_source_library_children() -> None:
    """CHILD_CAPABILITY_IDS (the statically-enumerated child state.<child>_active keys)
    must equal the source-library composes_capabilities union, so a child .md added
    without registering its _active key fails loudly (the source-library-side
    guard, the child counterpart to the parent registry guard)."""
    from openphysics.skills import load_builtin_source_library
    from openphysics.skills.composer.state_namespaces import CHILD_CAPABILITY_IDS

    library = load_builtin_source_library()
    declared_children: set[str] = set()
    for cap in library.list_capability_metadata():
        declared_children.update(getattr(cap, "composes_capabilities", ()) or ())
    assert set(CHILD_CAPABILITY_IDS) == declared_children, (
        "CHILD_CAPABILITY_IDS drifted from the source-library composes_capabilities "
        f"union: code-only={sorted(set(CHILD_CAPABILITY_IDS) - declared_children)}, "
        f"library-only={sorted(declared_children - set(CHILD_CAPABILITY_IDS))}"
    )


# --- Venv availability axis (active = enabled && (available || venv_available)) ---


def test_child_active_via_venv_when_absent_in_system(project_root: Path) -> None:
    """A child absent from the system interpreter but present in the project ``.venv``
    is still active — the venv OR-term. Verified by patching the python plugin's
    two probes: system ABSENT, venv PRESENT."""
    from unittest.mock import patch

    from openphysics.capabilities.base import PackagePresence

    service = BackendService(project_root)
    service.initialize_project()
    py = service.capabilities.get("python")
    with patch.object(type(py), "package_present", return_value=PackagePresence.ABSENT), \
         patch.object(type(py), "venv_package_present", return_value=PackagePresence.PRESENT):
        active = service._derive_capability_active(service.get_settings())
    assert active["state.sympy_active"] is True


def test_child_inactive_when_absent_both_axes(project_root: Path) -> None:
    from unittest.mock import patch

    from openphysics.capabilities.base import PackagePresence

    service = BackendService(project_root)
    service.initialize_project()
    py = service.capabilities.get("python")
    with patch.object(type(py), "package_present", return_value=PackagePresence.ABSENT), \
         patch.object(type(py), "venv_package_present", return_value=PackagePresence.ABSENT):
        active = service._derive_capability_active(service.get_settings())
    assert active["state.sympy_active"] is False


def test_julia_child_has_no_venv_axis(project_root: Path) -> None:
    """Julia is a no-venv capability: its plugin exposes no venv probe, so the
    venv OR-term is absent and a Julia child depends solely on the system project-env
    probe. With the Julia parent available and the package present, the child is active;
    the venv branch contributes nothing (no ``venv_package_present`` on the plugin)."""
    from unittest.mock import patch

    from openphysics.capabilities.base import PackagePresence
    from openphysics.common import ReadyCheck

    service = BackendService(project_root)
    service.initialize_project()
    # On a host without julia the fresh-init screen disables it; this test
    # models a host where julia IS present (readiness mocked below), so
    # re-enable it the way a user who installed julia later would.
    service.patch_config_setting(
        path="capabilities.julia.enabled", value=True, actor="human"
    )
    jl = service.capabilities.get("julia")
    assert not hasattr(jl, "venv_package_present")  # no venv axis for Julia
    ready = [ReadyCheck(id="capability_julia_executable", label="Julia",
                        status="ready", message="")]
    with patch.object(type(jl), "host_readiness_checks", return_value=ready), \
         patch.object(type(jl), "package_present", return_value=PackagePresence.PRESENT):
        active = service._derive_capability_active(service.get_settings())
    assert active["state.symbolics_active"] is True


def test_python_venv_package_present_absent_without_venv(project_root: Path) -> None:
    """``venv_package_present`` returns ABSENT (a confident absent, not error) when the
    project has no ``.venv`` — so the venv axis is False, not fail-open.

    Initialization builds the environment, so a project without one is a
    project whose environment was removed or never built."""
    import shutil

    from openphysics.capabilities.base import PackagePresence

    service = BackendService(project_root)
    service.initialize_project()
    shutil.rmtree(project_root / ".venv")
    py = service.capabilities.get("python")
    assert py.resolve_venv_interpreter() is None
    assert py.venv_package_present("sympy") is PackagePresence.ABSENT


# --- P5c: package_name mapping, install action, dead-cell guard --------------


def test_child_package_name_mapping(project_root: Path) -> None:
    """Julia children carry a package_name (capability_id != Julia package name);
    Python children default to their id. The derivation probes with the package name."""
    from openphysics.skills import load_builtin_source_library

    by_id = {c.capability_id: c for c in load_builtin_source_library().list_capability_metadata()}
    assert by_id["symbolics"].resolved_package_name == "Symbolics"
    assert by_id["diffeq"].resolved_package_name == "DifferentialEquations"
    assert by_id["sympy"].resolved_package_name == "sympy"

    service = BackendService(project_root)
    service.initialize_project()
    info = service._composed_children_info()
    assert info["symbolics"]["package_name"] == "Symbolics"
    assert info["sympy"]["package_name"] == "sympy"


def test_install_non_installable_capability_rejected(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    # mathematica is an executable distribution, not pip/Pkg-installable.
    result = service.install_capability_package(capability_id="mathematica")
    assert result["ok"] is False
    result = service.install_capability_package(capability_id="nonesuch")
    assert result["ok"] is False


def test_install_python_child_fails_clear_without_uv(project_root: Path) -> None:
    """No uv → the Install action fails clear (no pip fallback in the action)."""
    from unittest.mock import patch

    service = BackendService(project_root)
    service.initialize_project()
    with patch("openphysics.service.resolve_uv", return_value=None):
        result = service.install_capability_package(capability_id="sympy")
    assert result["ok"] is False
    assert "uv" in result["message"].lower()


def test_install_julia_child_fails_when_no_interpreter(project_root: Path) -> None:
    from unittest.mock import patch

    service = BackendService(project_root)
    service.initialize_project()
    jl = service.capabilities.get("julia")
    with patch.object(type(jl), "resolve_interpreter", return_value=None):
        result = service.install_capability_package(capability_id="symbolics")
    assert result["ok"] is False


def test_install_family_resolution(project_root: Path) -> None:
    """Installable = a composed child of a package-provisioning parent (the plugin
    exposes install_package_commands). Parents themselves are not installable —
    python/julia are executable distributions on the install axis (there is no
    meaningful `pip install python`), like mathematica/latex."""
    service = BackendService(project_root)
    service.initialize_project()
    # python child → python plugin + package name
    fam = service._install_family("sympy")
    assert fam is not None and fam[1] == "sympy"
    # julia child → julia plugin + Julia package name
    fam = service._install_family("symbolics")
    assert fam is not None and fam[1] == "Symbolics"
    # parents + non-provisioning caps are not installable
    assert service._install_family("python") is None
    assert service._install_family("julia") is None
    assert service._install_family("latex") is None


def test_install_starts_worker_and_guards_reentry(project_root: Path) -> None:
    """A validated install returns started immediately (fire-and-notify) and
    a second click while the job runs is rejected (the in-flight guard)."""
    from unittest.mock import patch

    service = BackendService(project_root)
    service.initialize_project()
    with patch("openphysics.oscompat.resolve_uv", return_value="/usr/bin/uv"), \
         patch("openphysics.service.threading.Thread") as thread_cls:
        result = service.install_capability_package(capability_id="sympy")
    assert result["ok"] is True and result.get("started") is True
    assert thread_cls.call_args.kwargs["daemon"] is True
    thread_cls.return_value.start.assert_called_once()
    # The job map holds the running row; a second start is refused.
    assert service._install_jobs["sympy"]["state"] == "running"
    with patch("openphysics.oscompat.resolve_uv", return_value="/usr/bin/uv"):
        second = service.install_capability_package(capability_id="sympy")
    assert second["ok"] is False
    assert "already running" in second["message"]


def test_install_worker_success_records_and_recomposes(project_root: Path) -> None:
    """The worker runs the exact command sequence; on success it clears the job
    row, records the requirements.txt pin (python family), recomposes (the
    recompose-after-install contract), and bumps the settings revision so
    settings_changed fires."""
    import subprocess as subprocess_mod
    from unittest.mock import patch

    service = BackendService(project_root)
    service.initialize_project()
    service._install_jobs["sympy"] = {"state": "running", "message": ""}
    before = service.store.get_revision("settings")
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        return subprocess_mod.CompletedProcess(argv, 0, stdout="", stderr="")

    with patch("subprocess.run", side_effect=fake_run), \
         patch.object(
             BackendService,
             "request_compose",
             return_value=ComposeOutcome(
                 status="composed", result={"ok": True, "diagnostics": []}
             ),
         ) as compose, \
         patch.object(BackendService, "_record_python_requirement") as record:
        service._run_install_job(
            "sympy",
            "sympy",
            [["uv", "pip", "install", "--python", ".venv", "sympy"]],
            True,
        )
    assert calls == [["uv", "pip", "install", "--python", ".venv", "sympy"]]
    assert "sympy" not in service._install_jobs
    # The install boundary already invalidated readiness before recomposing;
    # folding that invalidation avoids an unconditional second host-report epoch.
    compose.assert_called_once_with(
        trigger="capability_install", _invalidate_readiness=False
    )
    record.assert_called_once_with("sympy")
    assert service.store.get_revision("settings") == before + 1


def test_install_worker_failure_parks_message_no_recompose(project_root: Path) -> None:
    """A failed command parks {state: failed, message} for the children report to
    surface; nothing recomposes (availability did not improve)."""
    import subprocess as subprocess_mod
    from unittest.mock import patch

    service = BackendService(project_root)
    service.initialize_project()
    service._install_jobs["sympy"] = {"state": "running", "message": ""}

    def fake_run(argv, **kwargs):
        return subprocess_mod.CompletedProcess(argv, 1, stdout="", stderr="boom: no such index")

    with patch("subprocess.run", side_effect=fake_run), \
         patch.object(BackendService, "request_compose") as compose:
        service._run_install_job("sympy", "sympy", [["uv", "pip", "install", "sympy"]], True)
    job = service._install_jobs["sympy"]
    assert job["state"] == "failed"
    assert "boom" in job["message"]
    compose.assert_not_called()


def test_children_report_carries_install_job_state(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service._install_jobs["sympy"] = {
        "state": "failed",
        "message": "Install failed (exit 1): boom",
    }
    children = service._capability_children_report()
    sympy = next(c for c in children["python"] if c["id"] == "sympy")
    assert sympy["install_state"] == "failed"
    assert "boom" in sympy["install_message"]
    mpmath = next(c for c in children["python"] if c["id"] == "mpmath")
    assert mpmath["install_state"] is None


def test_python_install_commands_only_install_into_the_venv(project_root: Path) -> None:
    """Creating the environment is `ensure_project_venv`'s job, on the one path
    initialization also uses — so Install never builds a venv on a different
    interpreter than the one the daemon would have chosen."""
    service = BackendService(project_root)
    service.initialize_project()
    py = service.capabilities.get("python")
    venv_dir = str(project_root / ".venv")
    for _ in range(2):
        assert py.install_package_commands("sympy", uv_path="/usr/bin/uv") == [
            ["/usr/bin/uv", "pip", "install", "--python", venv_dir, "sympy"]
        ]
        # Same command whether or not the environment is already there.
        venv_python = project_root / ".venv" / "bin" / "python"
        venv_python.parent.mkdir(parents=True, exist_ok=True)
        venv_python.write_text("#!/bin/sh\n")


def test_julia_install_command_uses_args_and_no_startup_file(project_root: Path) -> None:
    """The package name rides ARGS — never interpolated into Julia source — and
    the user's startup.jl stays out of the run."""
    from unittest.mock import patch

    service = BackendService(project_root)
    service.initialize_project()
    jl = service.capabilities.get("julia")
    with patch.object(type(jl), "resolve_interpreter", return_value="/usr/bin/julia"):
        commands = jl.install_package_commands("Symbolics")
    (argv,) = commands
    assert argv[0] == "/usr/bin/julia"
    assert "--startup-file=no" in argv
    assert argv[-1] == "Symbolics"
    expr = argv[argv.index("-e") + 1]
    assert "ARGS[1]" in expr
    assert "Symbolics" not in expr


def test_merge_requirement_line() -> None:
    from openphysics.service import merge_requirement_line

    # Appends to empty / existing content.
    assert merge_requirement_line("", "sympy==1.12") == "sympy==1.12\n"
    merged = merge_requirement_line("# pinned\nnumpy==2.1\n", "sympy==1.12")
    assert merged == "# pinned\nnumpy==2.1\nsympy==1.12\n"
    # Replaces an existing line for the same package (any specifier; PEP-503
    # name folding), leaving other lines untouched.
    merged = merge_requirement_line("Sympy>=1.0\nnumpy==2.1\n", "sympy==1.12")
    assert merged == "sympy==1.12\nnumpy==2.1\n"


def test_venv_dead_cell_flag(project_root: Path) -> None:
    """A resolvable venv interpreter whose probe errors every time is the dead cell:
    active fails open (venv_available True) but Install fails closed — flag it."""
    from unittest.mock import patch

    from openphysics.capabilities.base import PackagePresence, clear_package_presence_cache

    service = BackendService(project_root)
    service.initialize_project()
    py = service.capabilities.get("python")
    clear_package_presence_cache()
    with patch.object(type(py), "resolve_venv_interpreter", return_value="/broken/.venv/bin/python"), \
         patch.object(type(py), "venv_package_present", return_value=PackagePresence.ERROR):
        # The patches model a machine change, so ask the host again rather than
        # reading the snapshot init already took.
        service.invalidate_host_topology()
        avail = service._capability_availability(service.get_settings())
    assert avail["sympy"]["env_probe_error"] is True
    assert avail["sympy"]["venv_available"] is True  # fail open


def test_julia_env_probe_error_flags_dead_cell(project_root: Path) -> None:
    """The no-venv analog of the broken-venv dead cell: a malformed
    ``Project.toml`` errors the Julia project-env probe every time — active fails
    open while Install stays fail-closed hidden — so the same flag surfaces it."""
    (project_root / "Project.toml").write_text("[deps\nnot toml", encoding="utf-8")
    service = BackendService(project_root)
    service.initialize_project()
    avail = service._capability_availability(service.get_settings())
    assert avail["symbolics"]["env_probe_error"] is True


def test_no_dead_cell_without_venv(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    avail = service._capability_availability(service.get_settings())
    assert avail["sympy"]["env_probe_error"] is False
    # Julia children read Project.toml; an absent file is a confident absent
    # (Install creates it), never a dead cell.
    assert avail["symbolics"]["env_probe_error"] is False


def test_compose_state_carries_the_configured_harness(project_root: Path) -> None:
    """``state.harness`` is the provider id, derived at compose time so
    fragments can gate harness-specific instruction (e.g. Codex
    subagent-spawn rules)."""
    service = BackendService(project_root)
    service.initialize_project()
    snapshot = service.compose_state_snapshot()
    assert snapshot.state.get("state.harness") == "claude_code"


def test_harness_key_follows_the_settings_provider(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    settings = {**service.get_settings(), "provider": "codex"}
    snapshot = service.compose_state_snapshot(settings=settings)
    assert snapshot.state.get("state.harness") == "codex"
