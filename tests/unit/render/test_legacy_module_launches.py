"""Recompose generated commands left by an install without safe-path launches."""

import copy
import json
import sys
import tomllib
from pathlib import Path

import pytest

from openphysics.adapters import regenerate
from openphysics.project import DEFAULT_CONFIG, ProjectPaths
from openphysics.providers import _harness_files, codex_hooks_settings, codex_toml
from openphysics.providers._regeneration_surface import regeneration_surface
from openphysics.providers.claude_code import ClaudeCodeAdapter
from openphysics.providers.codex import CodexAdapter
from openphysics.providers.opencode.adapter import OpenCodeAdapter
from openphysics.providers.opencode.v2.adapter import OpenCode2Adapter


def _compose(root: Path, provider: str) -> None:
    config = copy.deepcopy(DEFAULT_CONFIG)
    result = regenerate(
        root,
        staff=[member for member in config["staff"] if member.get("slot") == "main"],
        capabilities=config["capabilities"],
        harnesses=(provider,),
    )
    assert result.ok


def _legacy_args(root: Path) -> list[str]:
    return ["-m", "openphysics.mcp.server", "--project-root", str(root)]


def test_claude_compose_upgrades_the_existing_mcp_entry(tmp_path: Path) -> None:
    path = tmp_path / ".mcp.json"
    written = {
        "mcpServers": {
            "openphysics": {
                "command": sys.executable,
                "args": _legacy_args(tmp_path),
                "env": {"USER_VALUE": "kept"},
            },
            "other": {"command": "custom"},
        },
    }
    path.write_text(json.dumps(written), encoding="utf-8")
    adapter = ClaudeCodeAdapter()
    assert adapter._mcp_config_check(tmp_path).status == "warning"
    assert path in regeneration_surface(ProjectPaths(tmp_path), harnesses=("claude_code",)).paths

    _compose(tmp_path, "claude_code")

    written["mcpServers"]["openphysics"]["args"].insert(0, "-P")
    assert json.loads(path.read_text(encoding="utf-8")) == written
    assert adapter._mcp_config_check(tmp_path).status == "ready"
    updated = path.read_bytes()
    _compose(tmp_path, "claude_code")
    assert path.read_bytes() == updated


def test_claude_compose_exposes_a_legacy_mcp_entry_it_cannot_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / ".mcp.json"
    path.write_text(json.dumps({
        "mcpServers": {"openphysics": {"command": sys.executable, "args": _legacy_args(tmp_path)}},
    }), encoding="utf-8")
    old = path.read_bytes()
    replace = _harness_files.replace_bytes

    def deny_mcp_write(destination: Path, *args, **kwargs):
        if destination == path:
            raise PermissionError("locked for the test")
        return replace(destination, *args, **kwargs)

    monkeypatch.setattr(_harness_files, "replace_bytes", deny_mcp_write)
    _compose(tmp_path, "claude_code")
    assert path.read_bytes() == old
    row = ClaudeCodeAdapter()._mcp_config_check(tmp_path)
    assert row.status == "warning"
    assert row.setup_action_id == "claude_code.create_mcp_config"


@pytest.mark.parametrize("partial", [False, True])
def test_codex_compose_keeps_approved_old_hooks_for_explicit_upgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, partial: bool,
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    home = tmp_path / "codex"
    monkeypatch.setenv("CODEX_HOME", str(home))
    adapter = CodexAdapter(codex_home=home)
    path, _ = codex_hooks_settings.write_codex_hooks_settings(codex_home=home)
    text = (
        codex_toml.set_hook_tables("", codex_hooks_settings.openphysics_hooks()[:1])
        if partial else path.read_text(encoding="utf-8")
    )
    old = text.replace(" -P -m ", " -m ")
    approvals = []
    for event, groups in tomllib.loads(old)["hooks"].items():
        for i, group in enumerate(groups):
            for j, handler in enumerate(group["hooks"]):
                label = codex_hooks_settings._STATE_EVENT_LABELS[event]
                key = f"{path}:{label}:{i}:{j}"
                digest = codex_hooks_settings._handler_trust_hash(
                    event=event, matcher=group.get("matcher"), handler=handler,
                )
                approvals.append(f"\n[hooks.state.{json.dumps(key)}]\ntrusted_hash = {json.dumps(digest)}\n")
    path.write_text(old + "".join(approvals), encoding="utf-8")
    assert adapter.hooks_trust_state() == "trusted"

    row = adapter._hooks_registration_check()
    assert row.status == "warning"
    assert "approve" in row.remedy
    _compose(root, "codex")
    global_text = path.read_text(encoding="utf-8")
    assert " -P -m " not in global_text
    assert adapter.hooks_trust_state() == "trusted"

    project_config = root / ".codex" / "config.toml"
    project_config.write_text(
        project_config.read_text(encoding="utf-8").replace('"-P", "-m"', '"-m"')
        + "startup_timeout_sec = 41\n", encoding="utf-8",
    )
    assert adapter._routing_checks(root)[0].status == "warning"
    _compose(root, "codex")
    entry = tomllib.loads(project_config.read_text(encoding="utf-8"))["mcp_servers"]["openphysics"]
    assert entry["args"] == ["-P", *_legacy_args(root)]
    assert entry["startup_timeout_sec"] == 41

    result = adapter.run_setup_action(adapter.fix_mcp_routing_action_id, root)
    assert "Approve the updated OpenPhysics hooks in Codex." in result.message
    assert " -P -m " in path.read_text(encoding="utf-8")
    assert adapter.hooks_trust_state() == "untrusted"


@pytest.mark.parametrize("major", [1, 2])
def test_opencode_upgrades_the_command_and_keeps_user_fields_and_jsonc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, major: int,
) -> None:
    monkeypatch.setattr("openphysics.providers.opencode.probe.installed_major", lambda *args, **kwargs: major)
    adapter = (OpenCodeAdapter if major == 1 else OpenCode2Adapter)(probe_database=False)
    path = tmp_path / ".opencode" / "opencode.json"
    adapter._write_config(ProjectPaths(tmp_path), native_root=tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    servers = data["mcp"] if major == 1 else data["mcp"]["servers"]
    entry = servers["openphysics"]
    entry["command"] = [sys.executable, *_legacy_args(tmp_path)]
    entry["environment"] = {"USER_VALUE": "kept"}
    path.write_text(json.dumps(data), encoding="utf-8")
    sibling = path.with_suffix(".jsonc")
    override = {"mcp": data["mcp"]}
    sibling.write_text(json.dumps(override), encoding="utf-8")

    pending = next(row for row in adapter.readiness_checks(tmp_path) if row.id == "opencode_config")
    assert pending.status == "warning"
    assert "without Python's -P flag" in pending.message
    for _ in range(2):
        adapter._write_config(ProjectPaths(tmp_path), native_root=tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    servers = data["mcp"] if major == 1 else data["mcp"]["servers"]
    assert servers["openphysics"]["command"] == [sys.executable, "-P", *_legacy_args(tmp_path)]
    assert servers["openphysics"]["environment"] == {"USER_VALUE": "kept"}
    assert json.loads(sibling.read_text(encoding="utf-8")) == override
    check = next(row for row in adapter.readiness_checks(tmp_path) if row.id == "opencode_config_jsonc")
    assert check.status == "warning"
    assert "missing Python's -P flag" in check.message
