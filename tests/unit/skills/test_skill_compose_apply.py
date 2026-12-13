from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from openphysics.errors import ValidationError
from openphysics.service import BackendService


def _revision(project_root: Path, key: str) -> int:
    with sqlite3.connect(project_root / ".openphysics" / "graph.db") as conn:
        row = conn.execute(
            "SELECT revision FROM project_state_revisions WHERE revision_key = ?",
            (key,),
        ).fetchone()
    assert row is not None
    return int(row[0])


def test_compose_skills_renders_provider_targets_and_persists_manifest(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    # This file pins the *Codex* render surface; the provider is explicit so
    # the assertions cannot ride the ambient PROVIDER.default. Set through the
    # store, not `update_provider_setting`: this test wants the config value,
    # and a provider *switch* wires the incoming harness and composes, which
    # would put a second manifest under the one assertion below.
    service.store.update_provider_setting("codex")
    service.invalidate_runtime_state("provider")
    service.store.update_staff_setting(
        [
            {"uid": "main-1", "slot": "main", "enabled": True,
             "roles": ["orchestrator", "calculator"]},
        ]
    )

    before_revision = _revision(project_root, "adapter_bundle")
    result = service.compose_skills()

    assert result["ok"] is True
    assert result["stored_manifest"]["changed"] is True
    assert _revision(project_root, "adapter_bundle") == before_revision + 1

    targets = result["render_targets"]
    target_ids = {t["target_id"] for t in targets}
    # main = orchestrator+calculator merged into one staff bundle, delivered as
    # the persona skill named for its main role (codex.main_skill.*), never
    # under the bundle's own role-set key. Guides and the
    # host-*available* capabilities render as Codex-native skills under
    # <project>/.codex/skills/. The provider's live render also emits the
    # per-harness adapter-dir target, the per-project MCP routing entry, the
    # root-guidance AGENTS.md block (+ its staging copy), and registers the
    # OpenPhysics hooks — all on the live path so compose and the regen CLI share
    # one render contract.
    #
    # Which capability standalone files render is availability-gated: the
    # candidate set is {mathematica, maple, latex, python, julia, git, literature,
    # cartography} — calculator attaches mathematica/latex/python/julia/git, and
    # maple + literature + cartography ride in via render_when_unattached — but a
    # confidently host-absent capability is omitted, and so is one the config
    # leaves off. Literature ships enabled and is executable-less (always
    # available), so it renders; cartography ships off.
    # Compute the expected subset from the same availability the production gate
    # uses so this assertion is host-independent (the suite's stand-in julia
    # reads as present where it is in place; maple and the others are whatever
    # the host has).
    candidate_caps = {
        "mathematica", "maple", "latex", "python", "julia", "git",
        "literature", "cartography",
    }
    active = service._derive_capability_active(service.get_settings())
    available_caps = {
        cap for cap in candidate_caps if active.get(f"state.{cap}_active")
    }
    expected_capability_targets = {
        f"codex.skill.capability.{cap}" for cap in available_caps
    }
    host_independent_targets = {
        "codex.main_skill.openphysics-orchestrator",
        "codex.skill.guide.openphysics",
        "codex.skill.guide.wizard",
        "codex.skill.guide.resolve_flag",
        "codex.skill.guide.raise_flag",
        "codex.skill.guide.blocked_or_incomplete_target",
        "codex.skill.guide.config",
        "codex.skill.guide.dispatch_workflow",
        "codex.skill.guide.propose_target",
        "codex.skill.guide.relay",
        "codex.skill.guide.troubleshooting",
        "codex.skill.guide.help",
        "codex.skill.guide.auto_target",
        "codex.skill.guide.new_user",
        "codex.skill.guide.derivation_walkthrough",
        "codex.skill.guide.exploratory_computation",
        "codex.skill.guide.strategic_planning",
        "codex.skill.guide.performance",
        "codex.skill.guide.wl_package",
        "codex.skill.guide.amplitudes_toolchain",
        "codex.skill.guide.parallel_codes",
        "codex.skill.guide.pde_solvers",
        "codex.skill.guide.sharing",
        "codex.adapter_dir",
        "codex.project_mcp_routing",
        "codex.root_guidance.staging",
        "codex.root_guidance",
        "codex.hooks_settings",
    }
    assert target_ids == host_independent_targets | expected_capability_targets
    # Guard the gate did not over-strip: python is *always* available — its
    # interpreter resolution falls back to sys.executable (the daemon's own
    # interpreter), so `state.python_active` is host-independent and its standalone
    # must always render.
    assert "codex.skill.capability.python" in target_ids
    # The main bundle renders as the persona skill named for its main role,
    # never under the bundle's own role-set key.
    assert "codex.skill.staff.orchestrator--calculator" not in target_ids
    persona_dest = next(
        Path(t["destination"])
        for t in targets
        if t["target_id"] == "codex.main_skill.openphysics-orchestrator"
    )
    assert persona_dest == (
        project_root / ".codex" / "skills" / "openphysics-orchestrator" / "SKILL.md"
    )
    assert persona_dest.exists()
    assert not list(
        (project_root / ".openphysics" / "generated").glob("main_agent*.md")
    )
    root_guidance = (project_root / "AGENTS.md").read_text(encoding="utf-8")
    assert "## Code Mode" in root_guidance
    assert "applies_when" not in root_guidance

    # Capability/guide skills live where Codex discovers them: dir-per-skill
    # SKILL.md (YAML frontmatter) under <project>/.codex/skills/. Read through
    # python for the same reason it is asserted present above — it is the one
    # capability whose availability does not depend on the host's toolchain.
    cap_dest = next(
        Path(t["destination"])
        for t in targets
        if t["target_id"] == "codex.skill.capability.python"
    )
    assert cap_dest == project_root / ".codex" / "skills" / "openphysics-python" / "SKILL.md"
    assert cap_dest.exists()
    assert cap_dest.read_text(encoding="utf-8").startswith("---\n")

    manifests = service.list_skill_manifests()
    assert len(manifests) == 1
    assert manifests[0]["manifest_id"] == result["stored_manifest"]["manifest_id"]


def test_compose_skills_excludes_codex_canon_prose_for_claude(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()

    result = service.compose_skills()

    assert result["ok"] is True
    canon = (
        project_root / ".openphysics" / "generated" / "claude_code" / "CLAUDE.md"
    ).read_text(encoding="utf-8")
    assert "## Code Mode" not in canon
    assert "applies_when" not in canon


def test_recomposing_same_skills_does_not_bump_skill_bundle_revision(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()

    first = service.compose_skills()
    revision_after_first = _revision(project_root, "adapter_bundle")
    second = service.compose_skills()

    assert first["stored_manifest"]["changed"] is True
    assert second["stored_manifest"]["changed"] is False
    assert _revision(project_root, "adapter_bundle") == revision_after_first
    assert first["stored_manifest"]["stale_check_hash"] == second["stored_manifest"]["stale_check_hash"]


def test_skill_diagnostics_compositions_share_the_readiness_mathematica_cascade(
    project_root: Path, monkeypatch
) -> None:
    """Backend readiness and the version substitution read one store of routes.

    The endpoint composes the current project plus five diagnostic fixtures.
    The generic-to-local cascade the readiness prime ran before the endpoint
    call is the only one: all six substitutions read the route it resolved.
    """
    from openphysics.capabilities import mathematica as mathematica_module

    # The host's launcher and kernel are in place before the project is
    # initialized, whose host screen disables a capability it cannot locate.
    candidate = SimpleNamespace(
        path=Path("/kernels/15/WolframKernel"),
        product="Mathematica",
        version_text="15.0",
        version=(15, 0),
    )
    monkeypatch.setattr(
        mathematica_module,
        "resolve_wolframscript_path",
        lambda override: "/generic/wolframscript",
    )
    monkeypatch.setattr(
        mathematica_module,
        "_persistent_kernel_pin",
        lambda environment: (None, ("/no-config", None, None, False)),
    )
    monkeypatch.setattr(
        mathematica_module,
        "discover_wolfram_kernel_candidates",
        lambda **kwargs: [candidate],
    )

    initializer = BackendService(project_root)
    initializer.initialize_project()
    # The initialization's host screen resolved the route into the process's
    # store; this test's subject starts from an empty one.
    mathematica_module._reset_substitution_route_cache_for_tests()
    service = BackendService(project_root)
    service.store.update_staff_setting(
        [
            {
                "uid": "main-1",
                "slot": "main",
                "enabled": True,
                "roles": ["orchestrator", "calculator"],
            }
        ]
    )

    # Materialize the registry after the project exists but before any readiness
    # call, then count the backend's entry point and the store's.
    capability = service.capabilities.get("mathematica")
    entry_calls = {"backend": 0, "store": 0}
    original_backend_route = capability.backend._selected_route
    original_store_route = mathematica_module._resolve_substitution_route

    def backend_route():
        entry_calls["backend"] += 1
        return original_backend_route()

    def store_route(config):
        entry_calls["store"] += 1
        return original_store_route(config)

    monkeypatch.setattr(capability.backend, "_selected_route", backend_route)
    monkeypatch.setattr(mathematica_module, "_resolve_substitution_route", store_route)

    original_route_inputs = mathematica_module._route_inputs
    expected_signature = original_route_inputs(capability.config).signature
    signatures = []

    def route_inputs(config):
        inputs = original_route_inputs(config)
        signatures.append(inputs.signature)
        return inputs

    monkeypatch.setattr(mathematica_module, "_route_inputs", route_inputs)
    probes = []

    def probe(command, **kwargs):
        probes.append(command)
        if "-local" not in command:
            return None
        return {
            "raw": "Wolfram Language 15.0.1",
            "version_number": 15.0,
            "release_number": 1,
            "system_id": "Test-x86-64",
            "kernel_command_path": "/kernels/15/WolframKernel",
        }

    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)

    readiness = capability.readiness_checks()
    assert any(
        check.id == "capability_mathematica_kernel" and check.status == "ready"
        for check in readiness
    )
    assert entry_calls == {"backend": 1, "store": 1}
    expected_cascade = [
        ("/generic/wolframscript",),
        (
            "/generic/wolframscript",
            "-local",
            "/kernels/15/WolframKernel",
        ),
    ]
    assert probes == expected_cascade

    response = service.get_skill_diagnostics(include_fixture_matrix=True)

    assert set(response) == {
        "ok",
        "source_validation",
        "current",
        "fixture_matrix",
        "stale_summary",
        "latest_manifest",
        "generated_at",
    }
    assert response["ok"] is True
    assert set(response["current"]) == {
        "bundles",
        "diagnostics",
        "diagnostic_report",
        "composition_stale_check_hash",
    }
    assert response["current"]["bundles"]
    fixture_matrix = response["fixture_matrix"]
    assert [row["fixture_id"] for row in fixture_matrix] == [
        "calculator_on_main",
        "delegate_curator_and_reviewer",
        "curator_on_main",
        "reviewer_on_main",
        "all_on_main",
    ]
    assert all(
        set(row)
        == {
            "fixture_id",
            "ok",
            "bundle_ids",
            "bundle_word_counts",
            "diagnostics",
            "stale_check_hash",
        }
        and row["ok"] is True
        and row["bundle_ids"]
        for row in fixture_matrix
    )
    # The explicit readiness prime and the diagnostics-owned shared host
    # snapshot are the only backend-route entry points.  The current project
    # and all five fixtures reuse that snapshot instead of forcing independent
    # readiness cascades, and their six substitutions read the same entry.
    assert entry_calls == {"backend": 2, "store": 8}
    assert signatures == [expected_signature] * 8
    assert probes == expected_cascade
    assert list(mathematica_module._SUBSTITUTION_ROUTE_COMPLETED) == [
        expected_signature
    ]


def test_staff_change_changes_rendered_manifest_and_bumps_revision(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    first = service.compose_skills()
    revision_after_first = _revision(project_root, "adapter_bundle")

    service.update_staff_setting(
        [
            {"uid": "main-1", "slot": "main", "enabled": True, "roles": ["orchestrator"]},
            {"uid": "sub-cur", "slot": "subagent", "enabled": True, "roles": ["curator"]},
        ]
    )

    second = service.compose_skills()

    assert second["stored_manifest"]["changed"] is True
    assert _revision(project_root, "adapter_bundle") == revision_after_first + 1
    assert first["stored_manifest"]["stale_check_hash"] != second["stored_manifest"]["stale_check_hash"]
    bundle_ids = {t["bundle_id"] for t in second["render_targets"]}
    assert "staff.curator" in bundle_ids


def test_codex_compose_removes_stale_generated_skill_files(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    # This file pins the *Codex* render surface; the provider is explicit so
    # the assertions cannot ride the ambient PROVIDER.default.
    service.update_provider_setting("codex")
    service.store.update_staff_setting(
        [
            {"uid": "main-1", "slot": "main", "enabled": True,
             "roles": ["orchestrator", "calculator"]},
            {"uid": "sub-cur", "slot": "subagent", "enabled": True, "roles": ["curator"]},
        ]
    )
    service.compose_skills()

    # Subagent role bundles live under the canonical adapter dir
    # (portability.md §"Per-Harness Output Layout"); the main staff bundle is
    # delivered as the persona skills instead.
    agents_dir = project_root / ".openphysics" / "agents" / "codex"
    stale_target = agents_dir / "openphysics-curator.md"
    assert stale_target.exists()

    service.store.update_staff_setting(
        [
            {"uid": "main-1", "slot": "main", "enabled": True,
             "roles": ["orchestrator", "calculator"]},
        ]
    )
    service.compose_skills()

    assert not stale_target.exists()
    assert (
        project_root / ".codex" / "skills" / "openphysics-orchestrator" / "SKILL.md"
    ).exists()


def test_skill_source_block_endpoints_expose_authored_source(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()

    payload = service.list_skill_source_blocks()
    role_ids = {
        block["role_id"]
        for block in payload["skill_blocks"]
        if block["kind"] == "role"
    }
    calculator = service.get_skill_source_block("role.calculator")

    assert {"orchestrator", "calculator", "curator", "reviewer"} <= role_ids
    assert calculator["kind_class"] == "skill_block"
    assert calculator["metadata"]["role_id"] == "calculator"
    assert calculator["body"]
    assert calculator["raw_hash"]
    # Fragments appear as siblings, grouped by kind.
    assert "startup_step" in payload["fragments"]
    startup_steps = payload["fragments"]["startup_step"]
    assert any(
        f["fragment_id"] == "startup_step.call_comm_get_brief" for f in startup_steps
    )


def test_skill_diagnostics_are_dry_run_and_report_stale_state(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()

    diagnostics = service.get_skill_diagnostics()

    assert diagnostics["ok"] is True
    assert diagnostics["current"]["bundles"]
    assert diagnostics["stale_summary"]["latest_manifest_id"] is None
    assert service.list_skill_manifests() == []


def test_skill_diagnostics_compose_once_and_offer_the_fixtures_on_request(
    project_root: Path, monkeypatch
) -> None:
    """The report costs the one composition it describes.

    The fixture matrix is five more compositions over hard-coded staffing, each
    one library × roles, so it belongs to the caller that asks for it — the
    Workshop's fixture-matrix section — and not to every diagnostics read.
    """
    import openphysics.skills as skills
    import openphysics.skills.compositor as compositor

    service = BackendService(project_root)
    service.initialize_project()

    compositions: list[tuple[str, ...]] = []
    real_compose = compositor.compose_instruction_bundles

    def counting_compose(library, staff, capabilities, **kwargs):
        compositions.append(tuple(sorted(entry["uid"] for entry in staff)))
        return real_compose(library, staff, capabilities, **kwargs)

    # Both bindings: `ComposeInputs.compose` resolves the compositor module's
    # global, the fixture matrix imports the name from the package.
    monkeypatch.setattr(compositor, "compose_instruction_bundles", counting_compose)
    monkeypatch.setattr(skills, "compose_instruction_bundles", counting_compose)

    default = service.get_skill_diagnostics()

    assert len(compositions) == 1
    assert "fixture_matrix" not in default

    compositions.clear()
    requested = service.get_skill_diagnostics(include_fixture_matrix=True)

    assert len(compositions) == 6
    assert [row["fixture_id"] for row in requested["fixture_matrix"]] == [
        "calculator_on_main",
        "delegate_curator_and_reviewer",
        "curator_on_main",
        "reviewer_on_main",
        "all_on_main",
    ]
    # Only the matrix is added: the report the default call serves is the same
    # composition, described the same way.
    assert set(requested) - {"fixture_matrix"} == set(default)
    assert requested["current"] == default["current"]


def test_skill_artifact_preview_reads_generated_project_artifact(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    # This file pins the *Codex* render surface; the provider is explicit so
    # the assertions cannot ride the ambient PROVIDER.default.
    service.update_provider_setting("codex")
    service.store.update_staff_setting(
        [
            {"uid": "main-1", "slot": "main", "enabled": True,
             "roles": ["orchestrator", "calculator"]},
        ]
    )
    compose = service.compose_skills()

    # python: the capability that renders on every host (see the availability
    # note in the render-targets test), so the preview has an artifact to read.
    preview = service.get_skill_artifact_preview(
        manifest_id=compose["stored_manifest"]["manifest_id"],
        target_id="codex.skill.capability.python",
    )

    assert preview["bundle_id"] == "capability.python"
    assert preview["destination"].startswith(str(project_root))
    # Codex SKILL.md carries YAML frontmatter.
    assert preview["content"].startswith("---\n")
    assert "Python" in preview["content"]


def test_skill_artifact_preview_rejects_non_project_destination(project_root: Path, tmp_path: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    outside = tmp_path / "outside.md"
    outside.write_text("outside", encoding="utf-8")
    stored = service.store.record_provider_artifact_manifest(
        provider="codex",
        provider_adapter_version="codex:0.1",
        staffing_snapshot={},
        settings_snapshot={},
        capability_snapshot={},
        source_inputs_hash="source",
        provider_inputs_hash="provider",
        stale_check_hash="stale",
        diagnostics=[],
        manifest={
            "manifest_version": 2,
            "render_targets": [
                {
                    "target_id": "outside",
                    "destination": str(outside),
                    "artifact_kind": "skill_file",
                    "bundle_id": "role.calculator",
                }
            ],
        },
    )

    with pytest.raises(ValidationError, match="under the project root"):
        service.get_skill_artifact_preview(manifest_id=stored["manifest_id"], target_id="outside")


def test_skill_artifact_diff_reports_in_sync_after_compose(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    # This file pins the *Codex* render surface; the provider is explicit so
    # the assertions cannot ride the ambient PROVIDER.default.
    service.update_provider_setting("codex")
    service.store.update_staff_setting(
        [
            {"uid": "main-1", "slot": "main", "enabled": True,
             "roles": ["orchestrator", "calculator"]},
        ]
    )
    service.compose_skills()

    # python: the capability that renders on every host (see the availability
    # note in the render-targets test), so there is an artifact to diff.
    target_id = "codex.skill.capability.python"
    diff = service.get_skill_artifact_diff(target_id=target_id)

    assert diff["target_id"] == target_id
    assert diff["bundle_id"] == "capability.python"
    assert diff["in_sync"] is True
    assert diff["current_content"] == diff["persisted_content"]
    assert diff["current_hash"] == diff["persisted_hash"]
    assert any(t["target_id"] == target_id for t in diff["available_targets"])


def test_skill_artifact_diff_detects_disk_drift(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    # This file pins the *Codex* render surface; the provider is explicit so
    # the assertions cannot ride the ambient PROVIDER.default.
    service.update_provider_setting("codex")
    service.store.update_staff_setting(
        [
            {"uid": "main-1", "slot": "main", "enabled": True,
             "roles": ["orchestrator", "calculator"]},
        ]
    )
    service.compose_skills()

    # python: the capability that renders on every host (see the availability
    # note in the render-targets test), so there is an artifact on disk to tamper.
    target_path = (
        project_root / ".codex" / "skills" / "openphysics-python" / "SKILL.md"
    )
    target_path.write_text("tampered content\n", encoding="utf-8")

    target_id = "codex.skill.capability.python"
    diff = service.get_skill_artifact_diff(target_id=target_id)

    assert diff["target_id"] == target_id
    assert diff["in_sync"] is False
    assert diff["persisted_content"] == "tampered content\n"
    assert diff["current_content"] != diff["persisted_content"]
    assert "Python" in diff["current_content"]


def test_get_skill_source_block_resolves_fragment_ids(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()

    fragment = service.get_skill_source_block("startup_step.call_comm_get_brief")

    assert fragment["kind_class"] == "fragment"
    assert fragment["kind"] == "startup_step"
    assert fragment["display_name"] == "Call comm.get_brief"
    assert fragment["body"]


def test_list_skill_state_subscriptions_serves_introspection(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()

    docs = service.list_skill_state_subscriptions()
    by_id = {doc["fragment_id"]: doc for doc in docs}

    assert "state_subscription.target_state" in by_id
    target_state = by_id["state_subscription.target_state"]
    assert target_state["bare_name"] == "target_state"
    assert target_state["purpose"]
    assert target_state["producer"]


def test_list_skill_block_references_finds_users(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()

    refs = service.list_skill_block_references("state_subscription.target_state")

    role_refs = [ref for ref in refs if ref["kind"] == "role"]
    role_ids = {ref["role_id"] for ref in role_refs}
    # target_state is referenced by multiple roles in the bundled v2 source.
    assert {"calculator", "curator", "reviewer"} <= role_ids
    assert all(ref["field"] == "startup_state_subscription" for ref in role_refs)


def test_skill_diagnostics_surfaces_fragment_resolution_errors(project_root: Path, monkeypatch) -> None:
    """The diagnostics payload must surface unresolved fragment ids.

    The Problems-panel pipeline reads source_validation from this endpoint;
    if validate_source_library is called without the fragment registry,
    fragment-id typos are silently ignored — defeating the strict-for-authors
    posture in the most important UX surface. Lock in that the endpoint
    threads the registry.
    """
    from openphysics import skills as skills_pkg

    real_validate = skills_pkg.validate_source_library
    captured: dict[str, object] = {}

    def _spy(library, *args, **kwargs):
        captured["fragment_registry"] = kwargs.get("fragment_registry")
        return real_validate(library, *args, **kwargs)

    monkeypatch.setattr("openphysics.service.validate_source_library", _spy, raising=False)
    # The endpoint imports validate_source_library locally; patch the symbol
    # in the skills package as well so the local import sees the spy.
    monkeypatch.setattr(skills_pkg, "validate_source_library", _spy)

    service = BackendService(project_root)
    service.initialize_project()
    diagnostics = service.get_skill_diagnostics()

    registry = captured.get("fragment_registry")
    assert registry is not None, (
        "get_skill_diagnostics must thread the fragment registry into "
        "validate_source_library so fragment-id resolution errors surface."
    )
    assert hasattr(registry, "has")
    # Sanity: validation ran and surfaced no errors against the bundled v2 source.
    error_codes = [
        d["code"] for d in diagnostics["source_validation"] if d["severity"] == "error"
    ]
    assert error_codes == []


def test_skill_artifact_diff_requires_persisted_manifest(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()

    with pytest.raises(ValidationError, match="No persisted skill manifest"):
        service.get_skill_artifact_diff()


def test_codex_agent_tomls_subtract_non_reader_guides(project_root: Path) -> None:
    """Reader-set curation, harness-consistency half: each custom-agent TOML
    carries reduce-only [[skills.config]] disables for exactly our guides and
    persona skills outside the role's reader set — never an enable, never a
    foreign name."""
    service = BackendService(project_root)
    service.initialize_project()
    service.update_provider_setting("codex")
    service.compose_skills()

    coder_toml = (project_root / ".codex" / "agents" / "openphysics-coder.toml").read_text(
        encoding="utf-8"
    )
    import re

    disabled = set(
        re.findall(
            r'\[\[skills\.config\]\]\nname = "([^"]+)"\nenabled = false', coder_toml
        )
    )
    # The coder reads the five compute guides plus raise_flag; everything else
    # of ours is subtracted.
    assert "openphysics-performance" not in disabled
    assert "openphysics-raise-flag" not in disabled
    assert "openphysics-wizard" in disabled
    assert "openphysics-strategic-planning" in disabled
    # The main persona skills carry the main roles as their reader set, so the
    # coder is denied them exactly as it is denied a guide.
    assert "openphysics-assistant" in disabled
    assert "openphysics-orchestrator" in disabled
    assert "openphysics" in disabled
    # Reduce-only: no enable rows at all.
    assert "enabled = true" not in coder_toml
    # Only our namespace is ever named.
    assert all(
        stem == "openphysics" or stem.startswith("openphysics-") for stem in disabled
    )
    # One row per stem, whichever bundle contributed it.
    assert coder_toml.count('name = "openphysics"\n') == 1
