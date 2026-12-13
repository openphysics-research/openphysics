"""Staffing presets: the rule that turns a preset into a member patch, and
the service path that applies one.

The tables live in the catalog; ``providers/staffing_presets.py`` is the one
implementation of how a preset meets a roster. The service applies the patch
through the member-patch setter the panel and the agent's staged writes use,
and reports the preset the roster currently matches beside the capabilities.
"""

from __future__ import annotations

import pytest

from openphysics.errors import ValidationError
from openphysics.providers.model_catalog import (
    CATALOGS,
    CLAUDE_CODE_STAFFING_PRESETS,
    CODEX_STAFFING_PRESETS,
)
from openphysics.providers.staffing_presets import (
    matching_preset,
    preset_assignment,
    preset_patch,
)
from openphysics.service import BackendService

CODEX = CATALOGS["codex"]
BY_ID = {p["id"]: p for p in CODEX_STAFFING_PRESETS}


def _sub(uid: str, roles: list[str], model=None, effort=None) -> dict:
    return {"uid": uid, "slot": "subagent", "enabled": True, "roles": roles, "model": model, "effort": effort}


MAIN = {"uid": "main-1", "slot": "main", "enabled": True, "roles": ["orchestrator", "assistant"], "model": None, "effort": None}


def test_single_role_member_takes_its_assignment() -> None:
    assert preset_assignment(BY_ID["economy"], ["scout"], CODEX) == {"model": "gpt-6-luna", "effort": "xhigh"}


def test_multi_role_member_takes_the_strongest_assignment() -> None:
    """Model strength is the catalog order, then the model's effort order."""
    economy = BY_ID["economy"]
    assert preset_assignment(economy, ["scout", "calculator"], CODEX) == {"model": "gpt-6.2-sol", "effort": "high"}
    # The upstream picker recommends Sol first, but Astra remains the stronger
    # assignment when a member combines planning and derivation roles.
    assert preset_assignment(BY_ID["balanced"], ["analyst", "calculator"], CODEX) == {
        "model": "gpt-6.3-astra", "effort": "high",
    }
    # Same model, different efforts: the higher level wins.
    preset = {"id": "p", "assignments": {
        "a": {"model": "gpt-6.2-sol", "effort": "low"},
        "b": {"model": "gpt-6.2-sol", "effort": "xhigh"},
    }}
    assert preset_assignment(preset, ["a", "b"], CODEX) == {"model": "gpt-6.2-sol", "effort": "xhigh"}


def test_unassigned_roles_yield_no_assignment() -> None:
    assert preset_assignment(BY_ID["economy"], ["orchestrator"], CODEX) is None
    assert preset_assignment(BY_ID["economy"], [], CODEX) is None


def test_patch_names_assigned_subagents_only() -> None:
    staff = [MAIN, _sub("s1", ["calculator"]), _sub("s2", ["scout", "analyst"]), _sub("s3", ["mystery"])]
    patch = preset_patch(BY_ID["balanced"], staff, CODEX)
    assert patch == {
        "calculator": {"model": "gpt-6.3-astra", "effort": "high"},
        "scout--analyst": {"model": "gpt-6.2-sol", "effort": "high"},
    }


def test_matching_is_exact_and_ignores_unassigned_members() -> None:
    staff = [MAIN, _sub("s1", ["calculator"], "gpt-6.2-sol", "high"), _sub("s2", ["scout"], "gpt-6-luna", "xhigh"),
             _sub("s3", ["mystery"], "whatever", "low")]
    assert matching_preset(CODEX_STAFFING_PRESETS, staff, CODEX) == "economy"
    staff[1]["effort"] = "medium"  # a hand edit departs from every preset
    assert matching_preset(CODEX_STAFFING_PRESETS, staff, CODEX) is None
    seeded = [MAIN, _sub("s1", ["calculator"]), _sub("s2", ["scout"])]
    assert matching_preset(CODEX_STAFFING_PRESETS, seeded, CODEX) is None


def _codex_service(project_root) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.update_provider_setting("codex")
    return service


def _by_roles(service: BackendService) -> dict:
    return {tuple(m["roles"]): m for m in service.get_settings()["staff"]}


def test_service_applies_a_preset_and_reports_the_match(project_root) -> None:
    service = _codex_service(project_root)
    # The switch to Codex seeded the untouched roster with the default preset.
    assert service.provider_capabilities()["staffing_preset_current"] == "balanced"
    result = service.apply_staffing_preset("economy")
    members = _by_roles(service)
    assert members[("calculator",)]["model"] == "gpt-6.2-sol"
    assert members[("calculator",)]["effort"] == "high"
    assert members[("scout",)]["model"] == "gpt-6-luna"
    assert members[("scout",)]["effort"] == "xhigh"
    assert all(m["model"] is None for m in service.get_settings()["staff"] if m["slot"] == "main")
    assert result["preset"] == "economy" and result["patch"]["calculator"]["model"] == "gpt-6.2-sol"
    assert service.provider_capabilities()["staffing_preset_current"] == "economy"
    # A later hand edit reads as custom.
    service.patch_config_setting(path="staff", value={"scout": {"effort": "low"}})
    assert service.provider_capabilities()["staffing_preset_current"] is None


def test_service_refuses_an_unknown_preset(project_root) -> None:
    service = _codex_service(project_root)
    with pytest.raises(ValidationError, match="unknown staffing preset"):
        service.apply_staffing_preset("lavish")


def test_capabilities_carry_each_harnesss_own_presets(project_root) -> None:
    service = _codex_service(project_root)
    caps = service.provider_capabilities()["capabilities"]
    assert [p["id"] for p in caps["staffing_presets"]] == [p["id"] for p in CODEX_STAFFING_PRESETS]
    assert caps["staffing_presets"][0]["assignments"]["calculator"]["model"] == "gpt-6.2-sol"
    service.update_provider_setting("claude_code")
    claude = service.provider_capabilities()["capabilities"]["staffing_presets"]
    assert [p["id"] for p in claude] == [p["id"] for p in CLAUDE_CODE_STAFFING_PRESETS]
    assert claude[0]["assignments"]["calculator"]["model"] == "sonnet"
    service.update_provider_setting("opencode")
    assert service.provider_capabilities()["capabilities"]["staffing_presets"] == []
