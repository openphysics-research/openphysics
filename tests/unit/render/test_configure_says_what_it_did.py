"""What Claude Code's and Codex's configure actions say they did.

Each builds its message from what it wrote: a file it wrote keeps the clause
that says so, and a file the writer left as it was, already holding the
OpenPhysics entries, is said to hold them (OpenCode's configure is held in
``test_opencode_config_refusals.py``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from openphysics.project import ProjectPaths
from openphysics.providers.claude_code import ClaudeCodeAdapter
from openphysics.providers.codex import CodexAdapter
from openphysics.providers.codex_paths import project_codex_config_path

_MCP_WRITTEN = "Updated .mcp.json with the OpenPhysics MCP server configuration"
_MCP_HELD = ".mcp.json already holds the OpenPhysics MCP server configuration"
_LOCAL_WRITTEN = (
    "granted blanket permission for OpenPhysics MCP tools in .claude/settings.local.json"
)
_LOCAL_HELD = (
    ".claude/settings.local.json already grants blanket permission for OpenPhysics MCP tools"
)
_LOCAL_HELD_DECLINED = (
    ".claude/settings.local.json already enables the OpenPhysics MCP server "
    "(auto-whitelist declined)"
)
_HOOKS_WRITTEN = "registered OpenPhysics hooks in .claude/settings.json"
_HOOKS_HELD = ".claude/settings.json already registers the OpenPhysics hooks"


def _claude_project(tmp_path: Path) -> Path:
    root = tmp_path.resolve() / "project"
    (root / ".openphysics").mkdir(parents=True)
    return root


def _configure_claude(root: Path) -> Any:
    return ClaudeCodeAdapter().run_setup_action("create_mcp_config", root)


def test_a_first_claude_code_configure_says_what_it_says_today(tmp_path: Path) -> None:
    root = _claude_project(tmp_path)
    result = _configure_claude(root)
    assert result.message.startswith(
        f"{_MCP_WRITTEN}; {_LOCAL_WRITTEN}; {_HOOKS_WRITTEN}; added the OpenPhysics "
        "import line to CLAUDE.md."
    ), result.message


def test_a_second_claude_code_configure_says_each_file_already_holds_its_entries(
    tmp_path: Path,
) -> None:
    root = _claude_project(tmp_path)
    _configure_claude(root)
    result = _configure_claude(root)
    assert result.message.startswith(
        f"{_MCP_HELD}; {_LOCAL_HELD}; {_HOOKS_HELD}; CLAUDE.md already imports the "
        "generated OpenPhysics bundle."
    ), result.message
    assert result.changed_files == []


@pytest.mark.parametrize(
    ("removed", "expected"),
    [
        (".mcp.json", (_MCP_WRITTEN, _LOCAL_HELD, _HOOKS_HELD)),
        (".claude/settings.local.json", (_MCP_HELD, _LOCAL_WRITTEN, _HOOKS_HELD)),
        (".claude/settings.json", (_MCP_HELD, _LOCAL_HELD, _HOOKS_WRITTEN)),
    ],
)
def test_a_file_removed_between_two_configures_is_the_one_said_to_be_written(
    tmp_path: Path, removed: str, expected: tuple[str, str, str]
) -> None:
    root = _claude_project(tmp_path)
    _configure_claude(root)
    (root / removed).unlink()
    result = _configure_claude(root)
    assert result.message.startswith("; ".join(expected) + "; "), result.message
    assert result.changed_files == [root / removed]


def test_the_declined_form_over_a_file_that_still_holds_an_allow_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The writer tests only that the server is enabled, so the clause says
    only that."""
    root = _claude_project(tmp_path)
    _configure_claude(root)
    local = root / ".claude" / "settings.local.json"
    assert "mcp__openphysics" in local.read_text(encoding="utf-8")
    monkeypatch.setattr(
        ProjectPaths,
        "load_config",
        lambda self: {"integration": {"auto_whitelist_tools": False}},
    )
    result = _configure_claude(root)
    assert result.message.startswith(
        f"{_MCP_HELD}; {_LOCAL_HELD_DECLINED}; {_HOOKS_HELD}; "
    ), result.message
    assert "mcp__openphysics" in local.read_text(encoding="utf-8")


# --- Codex -------------------------------------------------------------------------

_RESTART = " Restart or reload Codex if it does not pick up the change immediately."
_NOTE = 'tools pre-approved (default_tools_approval_mode = "approve")'


class _Codex:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        base = tmp_path.resolve()
        self.project = base / "project"
        (self.project / ".openphysics").mkdir(parents=True)
        self.home = base / "codex-home"
        self.home.mkdir()
        monkeypatch.setenv("CODEX_HOME", str(self.home))
        self.global_config = self.home / "config.toml"
        self.project_config = project_codex_config_path(self.project)

    def configure(self) -> Any:
        return CodexAdapter(codex_home=self.home).run_setup_action(
            "fix_mcp_routing", self.project
        )

    def written_entry(self) -> str:
        return f"Wrote per-project Codex MCP routing to {self.project_config} ({_NOTE})"

    def held_entry(self) -> str:
        return (
            f"{self.project_config} already holds the per-project Codex MCP routing "
            f"({_NOTE})"
        )


def test_codex_entry_written_and_hooks_registered_says_what_it_says_today(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    codex = _Codex(tmp_path, monkeypatch)
    result = codex.configure()
    assert result.message == (
        f"{codex.written_entry()} and registered OpenPhysics attribution hooks in the "
        "global config." + _RESTART
    )


def test_codex_entry_and_hooks_both_left_says_both_are_held_and_no_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    codex = _Codex(tmp_path, monkeypatch)
    codex.configure()
    result = codex.configure()
    assert result.message == (
        f"{codex.held_entry()}; the global config already holds the OpenPhysics "
        "attribution hooks."
    )
    assert result.changed_files == []


def test_codex_entry_written_with_the_hooks_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    codex = _Codex(tmp_path, monkeypatch)
    codex.configure()
    codex.project_config.unlink()
    result = codex.configure()
    assert result.message == (
        f"{codex.written_entry()}; the global config already holds the OpenPhysics "
        "attribution hooks." + _RESTART
    )


def test_codex_entry_left_with_the_hooks_registered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    codex = _Codex(tmp_path, monkeypatch)
    codex.configure()
    codex.global_config.unlink()
    result = codex.configure()
    assert result.message == (
        f"{codex.held_entry()}; OpenPhysics attribution hooks were registered in the "
        "global config." + _RESTART
    )


def test_codex_markers_written_alone_keep_both_halves_held_and_ask_for_the_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hooks' half follows the hooks' own result; another write of the
    global file is still a write the restart sentence follows."""
    codex = _Codex(tmp_path, monkeypatch)
    codex.configure()
    text = codex.global_config.read_text(encoding="utf-8")
    lines = [line for line in text.splitlines(keepends=True) if not line.startswith("project_root_markers")]
    assert len(lines) < len(text.splitlines())
    codex.global_config.write_text("".join(lines), encoding="utf-8")
    result = codex.configure()
    assert result.message == (
        f"{codex.held_entry()}; the global config already holds the OpenPhysics "
        "attribution hooks." + _RESTART
    )
    assert result.changed_files == [codex.global_config]


def test_codex_stale_global_entry_removed_alone_keeps_both_halves_held_and_asks_for_the_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    codex = _Codex(tmp_path, monkeypatch)
    codex.configure()
    stale = (
        '\n[mcp_servers.openphysics]\ncommand = "python"\n'
        f'args = ["-m", "openphysics.mcp.server", "--project-root", "{codex.project}"]\n'
    )
    codex.global_config.write_text(
        codex.global_config.read_text(encoding="utf-8") + stale, encoding="utf-8"
    )
    result = codex.configure()
    assert "mcp_servers" not in codex.global_config.read_text(encoding="utf-8")
    assert result.message == (
        f"{codex.held_entry()}; the global config already holds the OpenPhysics "
        "attribution hooks." + _RESTART
    )
    assert result.changed_files == [codex.global_config]


# --- what each description names ----------------------------------------------------


def _description(actions: Any, action_id: str) -> str:
    [action] = [action for action in actions if action.id == action_id]
    return action.description


def _named(description: str, changed: list[Path], roots: dict[Path, str]) -> list[str]:
    """The files of ``changed`` the description does not name: each by its
    path below the root it lies under, and a file under a root other than the
    project by that root's name too."""
    missing: list[str] = []
    for path in changed:
        for root, root_name in roots.items():
            if path.is_relative_to(root):
                relative = path.relative_to(root).as_posix()
                if relative not in description or (root_name and root_name not in description):
                    missing.append(str(path))
                break
        else:
            missing.append(str(path))
    return missing


def test_claude_codes_description_names_every_file_a_first_configure_writes(
    tmp_path: Path,
) -> None:
    root = _claude_project(tmp_path)
    adapter = ClaudeCodeAdapter()
    result = adapter.run_setup_action("create_mcp_config", root)
    description = _description(adapter.setup_actions(), "claude_code.create_mcp_config")
    assert len(result.changed_files) == 4
    assert _named(description, result.changed_files, {root: ""}) == []


def test_codexs_description_names_every_file_a_first_configure_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    codex = _Codex(tmp_path, monkeypatch)
    adapter = CodexAdapter(codex_home=codex.home)
    result = adapter.run_setup_action("fix_mcp_routing", codex.project)
    description = _description(adapter.setup_actions(), "codex.fix_mcp_routing")
    assert set(result.changed_files) == {codex.project_config, codex.global_config}
    assert _named(
        description, result.changed_files, {codex.project: "", codex.home: "Codex home"}
    ) == []


@pytest.mark.parametrize("major", [1, 2])
def test_opencodes_description_names_every_file_a_first_configure_writes(
    tmp_path: Path, major: int
) -> None:
    from openphysics.providers.opencode import probe
    from openphysics.providers.opencode import readiness as v1_readiness
    from openphysics.providers.opencode.v2 import readiness as v2_readiness

    probe.reset_version_memo()
    probe.seed_version_memo(None, {1: (1, 18, 26), 2: (2, 1, 2)}[major])
    root = _claude_project(tmp_path)
    readiness = {1: v1_readiness, 2: v2_readiness}[major]
    result = readiness.run_setup_action("configure", root, provider_name="opencode")
    description = _description(
        readiness.setup_actions(provider_name="opencode"), "opencode.configure"
    )
    assert result.changed_files == [root / ".opencode" / "opencode.json"]
    assert _named(description, result.changed_files, {root: ""}) == []
