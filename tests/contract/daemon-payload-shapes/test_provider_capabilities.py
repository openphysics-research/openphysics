"""``GET /provider/capabilities`` carries the harness's prefix and version.

``capabilities`` is the serialized ``ProviderCapabilities``; beside the
compatibility surface it carries ``skill_command_prefix`` (the rendering
class's own, never empty for a registered harness), and ``harness_version``,
``harness_major`` and ``harness_version_verified`` — the probed version, the
implementation major and whether a banner backs it, on a harness that has one
(OpenCode), and ``""``, ``0`` and ``false`` on the others.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.providers.opencode import probe
from openphysics.service import BackendService


def _capabilities(project_root: Path, provider: str) -> dict:
    service = BackendService(project_root, process="daemon")
    service.initialize_project()
    if provider != "claude_code":
        service.update_provider_setting(provider)
    client = TestClient(create_app(str(project_root)))
    payload = client.get("/provider/capabilities").json()
    assert payload["provider"] == provider
    return payload["capabilities"]


@pytest.mark.parametrize(
    ("provider", "prefix"), [("claude_code", "/"), ("codex", "$")]
)
def test_a_single_implementation_harness_serves_its_prefix_and_no_version(
    tmp_path: Path, provider: str, prefix: str
) -> None:
    capabilities = _capabilities(tmp_path, provider)
    assert capabilities["skill_command_prefix"] == prefix
    assert capabilities["harness_version"] == ""
    assert capabilities["harness_major"] == 0
    assert capabilities["harness_version_verified"] is False


@pytest.mark.parametrize(
    ("version", "prefix", "major"),
    [((1, 18, 26), "/", 1), ((2, 1, 2), "@", 2)],
)
def test_opencode_serves_the_installed_major_s_prefix_and_version(
    tmp_path: Path, version: tuple[int, int, int], prefix: str, major: int
) -> None:
    probe.seed_version_memo(None, version)
    capabilities = _capabilities(tmp_path, "opencode")
    assert capabilities["skill_command_prefix"] == prefix
    assert capabilities["harness_version"] == ".".join(map(str, version))
    assert capabilities["harness_major"] == major
    assert capabilities["harness_version_verified"] is True


def test_an_unresolved_opencode_version_serves_the_default_major_unverified(
    tmp_path: Path,
) -> None:
    probe.reset_version_memo()
    capabilities = _capabilities(tmp_path, "opencode")
    assert capabilities["skill_command_prefix"] == "@"
    assert capabilities["harness_major"] == 2
    assert capabilities["harness_version"] == ""
    assert capabilities["harness_version_verified"] is False
