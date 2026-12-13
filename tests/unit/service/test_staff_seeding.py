"""Default staffing: an untouched roster takes the provider's default preset
once — at initialization and at daemon startup — and never again, so a later
choice to inherit everything stands. A provider switch staffs the incoming
harness on its own terms (``tests/unit/service/test_staff_memory.py``).
"""

from __future__ import annotations

from openphysics.providers.model_catalog import CATALOGS, CODEX_STAFFING_PRESETS
from openphysics.providers.staffing_presets import preset_patch
from openphysics.service import BackendService

BALANCED = next(p for p in CODEX_STAFFING_PRESETS if p["id"] == "balanced")


def _service(project_root, provider: str) -> BackendService:
    """A project initialized on ``provider``, the way the wizard does it: the
    provider is written before initialization."""
    service = BackendService(project_root)
    service.paths.update_config(lambda config: {**config, "provider": provider})
    service.invalidate_runtime_state("provider", "transcripts")
    service.initialize_project()
    return service


def _by_roles(service: BackendService) -> dict:
    return {tuple(m["roles"]): m for m in service.get_settings()["staff"]}


def _expected_balanced(service: BackendService) -> dict:
    return preset_patch(BALANCED, service.get_settings()["staff"], CATALOGS["codex"])


def test_a_new_codex_project_starts_on_balanced(project_root) -> None:
    service = _service(project_root, "codex")
    settings = service.get_settings()
    assert settings["staff_seeded_preset"] == "balanced"
    members = _by_roles(service)
    for key, fields in _expected_balanced(service).items():
        member = members[tuple(key.split("--"))]
        assert (member["model"], member["effort"]) == (fields["model"], fields["effort"]), key
    assert all(m["model"] is None for m in settings["staff"] if m["slot"] == "main")
    assert service.provider_capabilities()["staffing_preset_current"] == "balanced"


def test_a_new_claude_code_project_starts_on_balanced(project_root) -> None:
    """The cure for the inherit fan-out: every harness with a default preset
    seeds it, so no roster reaches the user still inheriting the main's model."""
    service = _service(project_root, "claude_code")
    settings = service.get_settings()
    assert settings["staff_seeded_preset"] == "balanced"
    members = _by_roles(service)
    assert (members[("calculator",)]["model"], members[("calculator",)]["effort"]) == (
        "opus",
        "xhigh",
    )
    assert all(m["model"] is None for m in settings["staff"] if m["slot"] == "main")
    assert service.provider_capabilities()["staffing_preset_current"] == "balanced"


def test_seeding_runs_once_so_a_reset_to_inherit_stands(project_root) -> None:
    service = _service(project_root, "codex")
    for key in _expected_balanced(service):
        service.patch_config_setting(path="staff", value={key: {"model": None, "effort": None}})
    assert all(m["model"] is None for m in service.get_settings()["staff"])
    assert service.seed_default_staffing(trigger="startup") is None
    assert all(m["model"] is None for m in service.get_settings()["staff"])
    assert service.get_settings()["staff_seeded_preset"] == "balanced"


def test_startup_seeds_a_project_that_predates_presets(project_root) -> None:
    """The upgrade path: the leaf is absent and the roster untouched."""
    service = _service(project_root, "codex")
    service.paths.update_config(lambda config: {
        **config,
        "staff_seeded_preset": None,
        "staff": [{**m, "model": None, "effort": None} for m in config["staff"]],
    })
    assert service.get_settings()["staff_seeded_preset"] is None
    result = service.seed_default_staffing(trigger="startup")
    assert result and result["preset"] == "balanced"
    assert _by_roles(service)[("calculator",)]["model"] == "gpt-6.3-astra"
    assert service.get_settings()["staff_seeded_preset"] == "balanced"


def test_startup_leaves_a_customized_pre_preset_roster_alone(project_root) -> None:
    service = _service(project_root, "codex")
    service.paths.update_config(lambda config: {
        **config,
        "staff_seeded_preset": None,
        "staff": [
            {**m, "model": "gpt-5.5" if m["roles"] == ["scout"] else None, "effort": None}
            for m in config["staff"]
        ],
    })
    assert service.seed_default_staffing(trigger="startup") is None
    members = _by_roles(service)
    assert members[("scout",)]["model"] == "gpt-5.5"
    assert members[("calculator",)]["model"] is None
    assert service.get_settings()["staff_seeded_preset"] == "custom"
    # Stamped: resetting the scout to inherit later never triggers a seed.
    service.patch_config_setting(path="staff", value={"scout": {"model": None}})
    assert service.seed_default_staffing(trigger="startup") is None
    assert _by_roles(service)[("calculator",)]["model"] is None


def test_a_first_switch_to_codex_applies_its_default_preset(project_root) -> None:
    """A switch does not consult ``staff_seeded_preset``: the roster it meets
    carries the outgoing harness's values, which mean nothing here. It records
    the preset it applied."""
    service = _service(project_root, "claude_code")
    service.patch_config_setting(path="staff", value={"scout": {"model": "haiku"}})
    service.update_provider_setting("codex")
    assert service.get_settings()["staff_seeded_preset"] == "balanced"
    assert _by_roles(service)[("calculator",)]["model"] == "gpt-6.3-astra"
    assert _by_roles(service)[("scout",)]["model"] == "gpt-6-luna"
