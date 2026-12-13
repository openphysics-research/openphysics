"""Codex readiness consolidation.

The Codex adapter's ``readiness_checks`` exposes each surface separately: MCP
routing mode, root guidance, skill discovery, custom agents, and attribution-hook
registration. (The behavioral hook-approval / firing row is service-side — it
needs the store's binding telemetry — and is covered in
tests/unit/service/test_hook_firing.py.)
"""

from __future__ import annotations

from pathlib import Path

from openphysics.providers.codex import CodexAdapter


def test_readiness_exposes_each_surface(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    adapter = CodexAdapter(codex_home=tmp_path / "home")
    ids = {row.id for row in adapter.readiness_checks(project)}
    # Each Codex-native surface is its own row (routing rows vary by mode).
    for expected in {
        "root_guidance",
        "skill_discovery",
        "custom_agents",
        "hooks_registration",
        "advisory_hooks",
    }:
        assert expected in ids, f"missing readiness row: {expected}"
