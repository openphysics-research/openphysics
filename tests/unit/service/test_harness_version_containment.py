"""A harness version resolution that fails is contained.

The resolution runs on the compose path, behind the provider accessor and
before a setup action, so a binary whose banner is not text, or a lookup of the
binary that raises, must cost nothing but the answer: the memo's current
verdict stands and nothing raises.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openphysics.providers.opencode import probe
from openphysics.service import BackendService


def _undecodable_binary(tmp_path: Path) -> Path:
    """An executable whose ``--version`` prints bytes no text decoding reads."""
    binary = tmp_path / "bin" / "opencode"
    binary.parent.mkdir()
    binary.write_text("#!/bin/sh\nprintf '\\377\\376\\375\\n'\n", encoding="utf-8")
    binary.chmod(0o755)
    return binary


@pytest.fixture(params=["undecodable_banner", "raising_lookup"])
def failing_lookup(request, tmp_path: Path, monkeypatch) -> str:
    probe.reset_version_memo()
    if request.param == "undecodable_banner":
        monkeypatch.setenv("OPENPHYSICS_OPENCODE_PATH", str(_undecodable_binary(tmp_path)))
    else:

        def raising_lookup(**_kwargs):
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(probe, "find_opencode_executable", raising_lookup)
    return request.param


def _opencode_service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.update_provider_setting("opencode")
    return service


def test_the_provider_accessor_survives_it(project_root: Path, failing_lookup) -> None:
    service = _opencode_service(project_root)
    assert service.provider.harness_major == probe.DEFAULT_MAJOR
    assert service.provider.resolve_harness_version(project_root) == probe.DEFAULT_MAJOR
    assert service.provider is service.provider


def test_a_compose_survives_it(project_root: Path, failing_lookup) -> None:
    service = _opencode_service(project_root)
    response = service.compose_skills()
    assert response["ok"] is True
    assert response["manifest"]["composition"]["provider_snapshot"]["harness_major"] == 2
    written = json.loads((project_root / ".opencode" / "opencode.json").read_text())
    assert "plugins" in written


def test_a_setup_action_survives_it(project_root: Path, failing_lookup) -> None:
    service = _opencode_service(project_root)
    service.run_provider_setup_action(action_id="opencode.configure")
    written = json.loads((project_root / ".opencode" / "opencode.json").read_text())
    assert written["mcp"]["servers"]["openphysics"]["codemode"] is False


def test_a_raising_resolution_is_logged_once_and_the_memo_answers(
    tmp_path: Path, monkeypatch
) -> None:
    from openphysics.providers.opencode import OpenCodeAdapter

    warnings: list[tuple] = []

    class _Logger:
        def warning(self, *args, **kwargs):
            warnings.append(args)
            return True

    def boom(*args, **kwargs):
        raise RuntimeError("the resolver broke")

    monkeypatch.setattr(probe, "resolve_version", boom)
    adapter = OpenCodeAdapter(logger=_Logger())
    assert adapter.resolve_harness_version(tmp_path) == 1
    assert adapter.resolve_harness_version(tmp_path) == 1
    assert len(warnings) == 1
    assert warnings[0][1] == "harness_version_unresolved"
