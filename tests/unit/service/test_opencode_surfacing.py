"""What the daemon and its clients see once the provider is OpenCode.

The adapter's own rows are covered in ``tests/unit/render/test_opencode_readiness.py``;
this pins the seams around them — that the readiness envelope carries them and
the actions they point at, that the two Codex-only gates stay shut for a harness
with no approval step, and that the project-local surfaces which enumerate
harness directories by name all know about ``.opencode``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.project import ProjectPaths
from openphysics.providers.opencode import OpenCodeAdapter
from openphysics.service import (
    BackendService,
    _restore_adapter_outputs,
    _snapshot_adapter_outputs,
)


#: The directory each registered harness discovers its own artifacts in. The
#: test is the pin: nothing derives it, so a fourth harness lands here by hand.
HARNESS_NATIVE_DIRS = {
    "claude_code": ".claude",
    "codex": ".codex",
    "opencode": ".opencode",
}


def _opencode_service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service._provider = OpenCodeAdapter()
    return service


# --- the readiness envelope -------------------------------------------------


def test_the_readiness_envelope_carries_the_opencode_rows_and_actions(
    project_root: Path, monkeypatch
) -> None:
    monkeypatch.setenv("PATH", "")
    service = _opencode_service(project_root)

    envelope = service.readiness()
    assert envelope["provider"] == "opencode"
    ids = {check["id"] for check in envelope["checks"]}
    assert {"opencode_config", "opencode_plugin", "opencode_agents"} <= ids
    action_ids = {action["id"] for action in envelope["setup_actions"]}
    assert "opencode.configure" in action_ids
    # Every row that names an action names one the envelope also offers.
    for check in envelope["checks"]:
        named = check.get("setup_action_id") or ""
        if named.startswith("opencode."):
            assert named in action_ids


def test_a_readiness_row_and_its_action_round_trip_through_the_service(
    project_root: Path, monkeypatch
) -> None:
    """The id a row carries is the id ``POST /provider/setup-action`` accepts."""
    monkeypatch.setenv("PATH", "")
    service = _opencode_service(project_root)

    result = service.run_provider_setup_action(action_id="opencode.configure")
    assert result["action_id"] == "configure"
    assert (project_root / ".opencode" / "opencode.json").is_file()

    refreshed = {
        check["id"]: check for check in service.readiness()["checks"]
    }
    assert refreshed["opencode_config"]["status"] == "ready"


# --- the two Codex-only gates ----------------------------------------------


def test_the_wizard_asks_for_no_hook_approval_on_opencode(project_root: Path) -> None:
    """OpenCode applies no approval gate to a plugin, so the wizard's approval
    step has nothing to ask for and the key is absent."""
    service = _opencode_service(project_root)
    assert "codex_hooks" not in service.get_wizard_state()


def test_turning_sequential_dispatch_off_is_not_gated_on_opencode(
    project_root: Path,
) -> None:
    """The gate exists for a harness that can silently skip its attribution
    hook; a registered OpenCode plugin is loaded."""
    service = _opencode_service(project_root)
    service.store.patch_config("integration.serial_dispatch", True, "user", actor="human")

    service.patch_config_setting(path="integration.serial_dispatch", value=False)
    assert service._serial_dispatch_enabled() is False


# --- the project-local surfaces that enumerate harness directories ----------


def test_the_upgrade_snapshot_covers_the_opencode_tree(project_root: Path) -> None:
    """``openphysics upgrade`` compares the adapter-output surface byte for byte
    and reverts it when a default-mode run is drift-blocked, so a harness tree
    missing from the roots would neither be compared nor restored."""
    paths = ProjectPaths(project_root)
    native = paths.provider_native_root
    config = native / ".opencode" / "opencode.json"
    config.parent.mkdir(parents=True)
    config.write_text('{"mcp": {}}\n', encoding="utf-8")

    snapshot = _snapshot_adapter_outputs(paths, harnesses=("opencode",))
    assert config in snapshot

    config.write_text("edited\n", encoding="utf-8")
    created = native / ".opencode" / "agent" / "openphysics-analyst.md"
    created.parent.mkdir(parents=True)
    created.write_text("regenerated\n", encoding="utf-8")

    _restore_adapter_outputs(paths, snapshot)
    assert config.read_text(encoding="utf-8") == '{"mcp": {}}\n'
    assert not created.exists()


def test_the_upgrade_snapshot_leaves_the_transcript_exports_alone(
    project_root: Path,
) -> None:
    """An existing project can hold session exports under its generated
    transcripts directory. Upgrade snapshot and restore skip that directory."""
    paths = ProjectPaths(project_root)
    exports = paths.generated_dir / "opencode" / "transcripts"
    exports.mkdir(parents=True)
    existing = exports / "ses_old.json"
    existing.write_text('{"cursor": 1}\n', encoding="utf-8")
    staging = paths.generated_dir / "opencode" / "root_guidance.md"
    staging.write_text("# guidance\n", encoding="utf-8")

    snapshot = _snapshot_adapter_outputs(paths, harnesses=("opencode",))
    assert existing not in snapshot
    assert staging in snapshot

    existing.write_text('{"cursor": 2}\n', encoding="utf-8")
    created = exports / "ses_new.json"
    created.write_text('{"cursor": 1}\n', encoding="utf-8")
    _restore_adapter_outputs(paths, snapshot)
    assert existing.read_text(encoding="utf-8") == '{"cursor": 2}\n'
    assert created.exists()


@pytest.mark.parametrize("native_dir", sorted(HARNESS_NATIVE_DIRS.values()))
def test_every_harness_tree_is_git_ignored(native_dir: str) -> None:
    """A harness-native tree is rendered output: it churns on every compose, so
    it is out of the commit surface."""
    from openphysics.capabilities.git import _GITIGNORE_TEMPLATE, _IGNORED_PREFIXES

    assert f"{native_dir}/" in _IGNORED_PREFIXES
    assert f"{native_dir}/" in _GITIGNORE_TEMPLATE.splitlines()


def test_the_harness_map_covers_every_registered_provider() -> None:
    from openphysics.providers.registry import provider_names

    assert set(HARNESS_NATIVE_DIRS) == set(provider_names())


def test_the_provider_suggestion_names_every_registered_harness() -> None:
    """The hint the Assistant reads when it has to ask the user which harness
    they run."""
    from openphysics.providers.registry import provider_names
    from openphysics.wizard.validators import suggestion_hints

    hint = next(h for h in suggestion_hints({}, step=1) if h.field == "provider")
    for name in provider_names():
        assert f"'{name}'" in hint.message
