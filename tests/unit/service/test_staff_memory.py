"""Per-harness staffing memory across a provider switch.

The flat ``staff[].model`` / ``effort`` values are always the active
provider's; ``staff_memory`` holds the harnesses the project is not on. A
switch saves the outgoing harness's roster under its key and staffs the
incoming one from its own memory, else its default preset, else inherit.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.service import BackendService


def _service(project_root: Path, provider: str) -> BackendService:
    service = BackendService(project_root)
    service.paths.update_config(lambda config: {**config, "provider": provider})
    service.invalidate_runtime_state("provider", "transcripts")
    service.initialize_project()
    return service


def _subagents(service: BackendService) -> dict[str, tuple]:
    return {
        "--".join(member["roles"]): (member["model"], member["effort"])
        for member in service.get_settings()["staff"]
        if member["slot"] == "subagent"
    }


def test_a_round_trip_restores_the_first_harnesss_hand_edits(project_root) -> None:
    service = _service(project_root, "claude_code")
    service.patch_config_setting(
        path="staff", value={"scout": {"model": "haiku", "effort": "low"}}
    )
    before = _subagents(service)

    service.update_provider_setting("codex")
    assert _subagents(service)["scout"] != ("haiku", "low")

    service.update_provider_setting("claude_code")
    assert _subagents(service) == before


def test_a_member_removed_since_the_snapshot_is_dropped(project_root) -> None:
    """A key naming a member the roster no longer holds would make
    ``patch_staff_setting`` refuse the whole patch, so it is left out."""
    service = _service(project_root, "claude_code")
    service.patch_config_setting(
        path="staff", value={"scout": {"model": "haiku", "effort": "low"}}
    )
    service.update_provider_setting("codex")
    assert "claude_code" in service.get_settings()["staff_memory"]

    roster = [
        member
        for member in service.get_settings()["staff"]
        if member["roles"] != ["scout"]
    ]
    service.update_staff_setting(roster)

    service.update_provider_setting("claude_code")
    restored = _subagents(service)
    assert "scout" not in restored
    assert restored["calculator"] == ("opus", "xhigh")


def test_a_first_switch_applies_the_incoming_default_preset(project_root) -> None:
    service = _service(project_root, "claude_code")
    service.update_provider_setting("codex")
    assert _subagents(service)["calculator"] == ("gpt-6.3-astra", "high")
    assert service.get_settings()["staff_seeded_preset"] == "balanced"


def test_a_first_switch_without_a_default_preset_inherits(project_root) -> None:
    service = _service(project_root, "claude_code")
    assert _subagents(service)["calculator"] == ("opus", "xhigh")
    service.update_provider_setting("opencode")
    assert set(_subagents(service).values()) == {(None, None)}


def test_the_flat_values_are_the_active_providers_memory(project_root) -> None:
    service = _service(project_root, "claude_code")
    for provider in ("codex", "opencode", "claude_code", "codex"):
        service.update_provider_setting(provider)
        memory = service.get_settings()["staff_memory"]
        active = _subagents(service)
        for key, (model, effort) in active.items():
            saved = memory.get(provider, {}).get(key)
            if saved is not None:
                assert (saved["model"], saved["effort"]) == (model, effort), key
        # The harness just left is remembered exactly as it stood.
        assert set(memory) <= {"claude_code", "codex", "opencode"}


def test_the_memory_leaf_is_refused_on_both_write_surfaces(project_root) -> None:
    service = _service(project_root, "claude_code")
    with pytest.raises(ValidationError):
        service.patch_config_setting(path="staff_memory", value={"codex": {}})
    outcomes = service.set_config(values={"staff_memory": {"codex": {}}})["outcomes"]
    assert [o["status"] for o in outcomes] == ["rejected"]
    assert service.get_settings()["staff_memory"] == {}


def test_the_daemons_own_write_reaches_the_leaf(project_root) -> None:
    service = _service(project_root, "claude_code")
    service.store.update_staff_memory("codex", {"scout": {"model": "gpt-5.5", "effort": None}})
    assert service.get_settings()["staff_memory"]["codex"]["scout"] == {
        "model": "gpt-5.5",
        "effort": None,
    }
