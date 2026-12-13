"""The installed harness version as a compose input.

The service resolves the version before it snapshots the provider's
capabilities for a compose, so the stale-check hash carries the resolved major
in the same pass; the hash moves when the major moves and stays put across a
patch upgrade, which must not rewrite every agent and skill file under a
running session.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.providers.opencode import OpenCodeAdapter, probe
from openphysics.service import BackendService


def _opencode_service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.update_provider_setting("opencode")
    return service


def _hash(service: BackendService) -> str:
    return service._compose_inputs().compose().manifest.stale_check_hash


def test_the_version_is_resolved_before_the_capabilities_snapshot(
    project_root: Path, opencode_stub, monkeypatch
) -> None:
    service = _opencode_service(project_root)
    probe.reset_version_memo()
    stub = opencode_stub(2, seed=False)
    seen: list[str] = []
    original = OpenCodeAdapter.capabilities

    def recording(self):
        seen.append(probe.installed_entry().evidence)
        return original(self)

    monkeypatch.setattr(OpenCodeAdapter, "capabilities", recording)
    inputs = service._compose_inputs()

    assert stub.calls[:1] == [probe.VERSION_ARGS]
    assert seen and seen[0] == probe.EVIDENCE_BANNER
    assert inputs.provider_capabilities.harness_major == 2
    assert inputs.provider_capabilities.harness_version == "2.1.2"
    assert inputs.compose_state.state["state.skill_prefix"] == "@"


def test_the_hash_moves_on_a_major_change_and_not_on_a_patch_upgrade(
    project_root: Path,
) -> None:
    probe.seed_version_memo(None, (2, 1, 2))
    service = _opencode_service(project_root)
    two_one_two = _hash(service)

    probe.seed_version_memo(None, (2, 1, 3))
    assert service.provider.capabilities().harness_version == "2.1.3"
    assert _hash(service) == two_one_two

    probe.seed_version_memo(None, (1, 18, 26))
    assert _hash(service) != two_one_two


def test_the_compose_state_prefix_is_the_active_instance_s(project_root: Path) -> None:
    service = _opencode_service(project_root)
    assert service.compose_state_snapshot().state["state.skill_prefix"] == "/"
    probe.seed_version_memo(None, (2, 1, 2))
    assert service.compose_state_snapshot().state["state.skill_prefix"] == "@"


@pytest.mark.parametrize("provider", ["claude_code", "codex"])
def test_other_providers_resolve_nothing(project_root: Path, provider: str, monkeypatch) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    if provider != "claude_code":
        service.update_provider_setting(provider)
    calls: list[object] = []
    monkeypatch.setattr(probe, "resolve_version", lambda *a, **k: calls.append(a))
    service._compose_inputs()
    assert calls == []
    assert service.provider.resolve_harness_version(project_root) == 0


def test_the_stored_manifest_hash_ignores_a_patch_upgrade(project_root: Path) -> None:
    """The provider-level hash the manifest records follows the stale-check
    snapshot, so a patch upgrade records the same manifest hash and a major
    change a different one."""
    probe.seed_version_memo(None, (2, 1, 2))
    service = _opencode_service(project_root)
    first = service.compose_skills()["manifest"]["stale_check_hash"]

    probe.seed_version_memo(None, (2, 1, 3))
    assert service.compose_skills()["manifest"]["stale_check_hash"] == first

    probe.seed_version_memo(None, (1, 18, 26))
    assert service.compose_skills()["manifest"]["stale_check_hash"] != first
