"""The retire pass every adapter's configure action runs first.

Per incoming harness, a workspace holding the other harnesses' OpenPhysics
artifacts and configuration entries — written by a moved install, beside the
user's own content and a user's own ``openphysics``-named entries that carry no
marker — comes back holding exactly the user's content and the incoming
harness's own; the containers our removal empties go and the files stay; a
JSONC ``opencode.json`` keeps its comments and layout around the entries
taken; a JSONC file the editor refuses is left untouched and said so; an
artifact reached through a link is taken where the link leads.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from openphysics.providers import _retire
from openphysics.providers.claude_code.hooks_settings import write_claude_hooks_settings
from openphysics.providers.claude_code.setup_actions import (
    _OPENPHYSICS_IMPORT_BLOCK_HEADER,
    ensure_claude_md_import,
)
from openphysics.providers.opencode.config import render_opencode_config
from openphysics.providers.root_guidance import (
    MANAGED_GUIDANCE_FOOTER,
    MANAGED_GUIDANCE_HEADER,
    managed_block_bodies,
)


#: A moved install: an interpreter and project root that are not this one's.
_MOVED_PYTHON = "/old/install/venv/bin/python"
_MOVED_ROOT = "/old/place/project"
_MOVED_SHIM = "/old/install/site-packages/openphysics/hooks/_shim/opencode/plugin.ts"
_MOVED_PLUGIN_DIR = "file:///old/install/site-packages/openphysics/hooks/_shim/opencode/v2"

_ALL = (_retire.CLAUDE_CODE, _retire.CODEX, _retire.OPENCODE_1, _retire.OPENCODE_2)


def _harness(incoming: str) -> str:
    return "opencode" if incoming.startswith("opencode") else incoming


# --- the workspace ----------------------------------------------------------


def _skill(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: {directory.name}\ndescription: a skill.\n---\n\nbody\n",
        encoding="utf-8",
    )
    return directory


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _block(body: str) -> str:
    return f"{MANAGED_GUIDANCE_HEADER}\n{body}\n{MANAGED_GUIDANCE_FOOTER}\n"


def _user_hook() -> dict:
    return {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}


def _user_mcp_json() -> dict:
    return {"mcpServers": {"user-server": {"command": "node", "args": ["server.js"]}}}


def _user_settings_local() -> dict:
    return {
        "enabledMcpjsonServers": ["user-server"],
        "permissions": {"allow": ["Bash(ls)"]},
        "theme": "dark",
    }


def _user_opencode_config() -> dict:
    return {
        "$schema": "https://opencode.ai/config.json",
        "mcp": {"user": {"type": "local", "command": ["node", "server.js"]}},
        "plugin": ["my-plugin"],
        "plugins": ["-other"],
    }


_USER_CODEX_CONFIG = '[profiles.mine]\nmodel = "o"\n\n[mcp_servers.user]\ncommand = "node"\n'


def _claude_code_artifacts(root: Path) -> None:
    _skill(root / ".claude" / "skills" / "openphysics-git")
    _skill(root / ".claude" / "skills" / "my-skill")
    _write(
        root / ".claude" / "agents" / "openphysics-analyst.md",
        "---\nname: openphysics-analyst\ndescription: |\n  x\n---\n\nbody\n",
    )
    # In the namespace but not naming itself: a Claude Code agent is verified by
    # its frontmatter name too, so this one is somebody else's.
    _write(
        root / ".claude" / "agents" / "openphysics-mine.md",
        "---\nname: something-else\n---\n\nmine\n",
    )
    _write(root / ".claude" / "agents" / "helper.md", "---\nname: helper\n---\n")
    _write(root / "CLAUDE.md", "# Claude rules\n\nAlways cite.\n")
    ensure_claude_md_import(root)
    config = _user_mcp_json()
    config["mcpServers"]["openphysics"] = {
        "command": _MOVED_PYTHON,
        "args": ["-m", "openphysics.mcp.server", "--project-root", _MOVED_ROOT],
        "alwaysLoad": True,
    }
    _write(root / ".mcp.json", json.dumps(config, indent=2) + "\n")
    write_claude_hooks_settings(root)
    settings_path = root / ".claude" / "settings.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    settings["model"] = "opus"
    settings["hooks"]["PreToolUse"].append(_user_hook())
    # A moved install's handler: another interpreter, the same module marker.
    settings["hooks"]["PostToolUse"][0]["hooks"][0]["command"] = (
        f"{_MOVED_PYTHON} -m openphysics.hooks.log_write --harness claude_code"
    )
    # An entry that is not an object is the user's, whatever it holds.
    settings["hooks"]["Stop"].append("stray")
    _write(settings_path, json.dumps(settings, indent=2, sort_keys=True) + "\n")
    local = _user_settings_local()
    local["enabledMcpjsonServers"].insert(0, "openphysics")
    local["permissions"]["allow"].insert(0, "mcp__openphysics")
    _write(root / ".claude" / "settings.local.json", json.dumps(local, indent=2) + "\n")


def _codex_artifacts(root: Path) -> None:
    _skill(root / ".codex" / "skills" / "openphysics-git")
    _skill(root / ".codex" / "skills" / "my-skill")
    _write(
        root / ".codex" / "agents" / "openphysics-analyst.toml",
        'name = "openphysics-analyst"\ndescription = "x"\n',
    )
    _write(root / ".codex" / "agents" / "helper.toml", 'name = "helper"\n')
    _write(
        root / ".codex" / "config.toml",
        '[profiles.mine]\nmodel = "o"\n\n'
        "[mcp_servers.openphysics]\n"
        f'command = "{_MOVED_PYTHON}"\n'
        f'args = ["-m", "openphysics.mcp.server", "--project-root", "{_MOVED_ROOT}"]\n\n'
        '[mcp_servers.user]\ncommand = "node"\n',
    )
    _write(root / ".openphysics" / "generated" / "codex" / "AGENTS.md", "codex guidance\n")


def _opencode_artifacts(root: Path) -> None:
    _skill(root / ".opencode" / "skill" / "openphysics-git")
    _skill(root / ".opencode" / "skills" / "openphysics-extra")
    _skill(root / ".opencode" / "skill" / "my-skill")
    _write(root / ".opencode" / "agent" / "openphysics-main.md", "---\nmode: primary\n---\n")
    _write(root / ".opencode" / "agent" / "helper.md", "---\nmode: subagent\n---\n")
    config = _user_opencode_config()
    entry = {"type": "local", "command": [_MOVED_PYTHON, "-m", "openphysics.mcp.server"]}
    config["mcp"]["openphysics"] = entry
    config["mcp"]["servers"] = {"openphysics": entry}
    config["plugin"].insert(0, _MOVED_SHIM)
    config["plugins"].insert(0, {"package": _MOVED_PLUGIN_DIR, "options": {}})
    _write(root / ".opencode" / "opencode.json", render_opencode_config(config))
    _write(
        root / ".openphysics" / "generated" / "opencode" / "root_guidance.md",
        "opencode guidance\n",
    )


def _workspace(tmp_path: Path) -> Path:
    """Every harness's OpenPhysics artifacts and config entries beside the
    user's own, and both root guidance files: Codex's block in ``AGENTS.md``,
    and in ``CLAUDE.md`` Claude Code's import block and the block an OpenCode 1
    compose left there before ``AGENTS.md`` existed."""
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    _claude_code_artifacts(root)
    _codex_artifacts(root)
    _opencode_artifacts(root)
    _write(root / "AGENTS.md", "# Agents rules\n\nPrefer SI units.\n\n" + _block("codex guidance"))
    claude_md = root / "CLAUDE.md"
    _write(claude_md, claude_md.read_text(encoding="utf-8") + "\n" + _block("opencode guidance"))
    return root


def _json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def _tree(root: Path, *parts: str) -> list[str]:
    directory = root.joinpath(*parts)
    return sorted(entry.name for entry in directory.iterdir()) if directory.is_dir() else []


# --- each incoming harness ----------------------------------------------------


@pytest.mark.parametrize("incoming", _ALL)
def test_the_other_harnesses_are_retired_to_exactly_the_users_content(
    tmp_path: Path, incoming: str
) -> None:
    root = _workspace(tmp_path)
    own = _harness(incoming)
    before = {
        path: path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and ".openphysics" not in path.parts
    }

    result = _retire.retire_previous_harness(root, incoming=incoming)

    assert result.metadata["failed"] == []
    assert "blocked" not in result.metadata
    assert result.metadata["unexamined"] == []
    assert result.metadata["user_entries"] == []

    def untouched(*relative: str) -> None:
        for name in relative:
            assert (root / name).read_bytes() == before[root / name], name

    if own == "claude_code":
        untouched(
            ".mcp.json",
            ".claude/settings.json",
            ".claude/settings.local.json",
            ".claude/agents/openphysics-analyst.md",
            ".claude/skills/openphysics-git/SKILL.md",
        )
    else:
        assert _tree(root, ".claude", "skills") == ["my-skill"]
        assert _tree(root, ".claude", "agents") == ["helper.md", "openphysics-mine.md"]
        mcp_json = root / ".mcp.json"
        assert _json(mcp_json) == _user_mcp_json()
        assert mcp_json.read_text(encoding="utf-8") == json.dumps(_user_mcp_json(), indent=2) + "\n"
        settings = _json(root / ".claude" / "settings.json")
        assert settings == {
            "hooks": {"PreToolUse": [_user_hook()], "Stop": ["stray"]},
            "model": "opus",
        }
        local = root / ".claude" / "settings.local.json"
        assert _json(local) == _user_settings_local()

    if own == "codex":
        untouched(
            ".codex/config.toml",
            ".codex/agents/openphysics-analyst.toml",
            ".codex/skills/openphysics-git/SKILL.md",
        )
    else:
        assert _tree(root, ".codex", "skills") == ["my-skill"]
        assert _tree(root, ".codex", "agents") == ["helper.toml"]
        assert (root / ".codex" / "config.toml").read_text(encoding="utf-8") == _USER_CODEX_CONFIG

    if own == "opencode":
        untouched(
            ".opencode/opencode.json",
            ".opencode/agent/openphysics-main.md",
            ".opencode/skill/openphysics-git/SKILL.md",
            ".opencode/skills/openphysics-extra/SKILL.md",
        )
    else:
        assert _tree(root, ".opencode", "skill") == ["my-skill"]
        assert _tree(root, ".opencode", "skills") == []
        assert _tree(root, ".opencode", "agent") == ["helper.md"]
        assert (root / ".opencode" / "opencode.json").read_text(
            encoding="utf-8"
        ) == render_opencode_config(_user_opencode_config())

    agents_md = (root / "AGENTS.md").read_text(encoding="utf-8")
    claude_md = (root / "CLAUDE.md").read_text(encoding="utf-8")
    assert "Prefer SI units." in agents_md
    assert "Always cite." in claude_md
    agents_blocks = managed_block_bodies(agents_md, MANAGED_GUIDANCE_HEADER, MANAGED_GUIDANCE_FOOTER)
    claude_blocks = managed_block_bodies(claude_md, MANAGED_GUIDANCE_HEADER, MANAGED_GUIDANCE_FOOTER)
    # The block the incoming harness's own adapter maintains stays; every other
    # one is a previous harness's. OpenCode 2 leaves the block an OpenCode 1
    # compose staged in CLAUDE.md for its own compose, which takes it once
    # AGENTS.md carries the guidance.
    expected = {
        _retire.CLAUDE_CODE: ([], [], True),
        _retire.CODEX: (["codex guidance"], [], False),
        _retire.OPENCODE_1: ([], [], False),
        _retire.OPENCODE_2: ([], ["opencode guidance"], False),
    }[incoming]
    assert (agents_blocks, claude_blocks, _OPENPHYSICS_IMPORT_BLOCK_HEADER in claude_md) == expected


@pytest.mark.parametrize("incoming", _ALL)
def test_the_preview_names_what_the_pass_takes_and_changes_nothing(
    tmp_path: Path, incoming: str
) -> None:
    root = _workspace(tmp_path)
    snapshot = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}

    preview = [artifact.describe(root) for artifact in _retire.retirable_artifacts(root, incoming=incoming)]
    assert {path: path.read_bytes() for path in root.rglob("*") if path.is_file()} == snapshot

    result = _retire.retire_previous_harness(root, incoming=incoming)

    def tallied(items: list[str]) -> list[tuple[str, list[str]]]:
        # A file carrying both marker pairs is tallied in marker order by the
        # scan and in file order by the rewrite; the blocks are the same.
        return [
            (name, sorted(what.rstrip(")").split(", ")))
            for name, _, what in (item.partition(" (") for item in items)
        ]

    assert tallied(result.metadata["artifacts"]) == tallied(preview)


def test_a_switch_away_from_claude_code_names_each_entry_it_took(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    result = _retire.retire_previous_harness(root, incoming=_retire.CODEX)
    taken = result.metadata["artifacts"]
    assert ".mcp.json (mcpServers.openphysics)" in taken
    assert (
        '.claude/settings.local.json (enabledMcpjsonServers "openphysics", '
        'permissions.allow "mcp__openphysics")'
    ) in taken
    assert any(item.startswith(".claude/settings.json (hooks.") for item in taken)
    assert ".opencode/opencode.json (" in " ".join(taken)
    assert {root / ".mcp.json", root / ".claude" / "settings.local.json"} <= set(
        result.changed_files
    )


def test_a_switch_away_from_codex_names_its_table(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    result = _retire.retire_previous_harness(root, incoming=_retire.CLAUDE_CODE)
    assert ".codex/config.toml ([mcp_servers.openphysics])" in result.metadata["artifacts"]


# --- emptied containers -------------------------------------------------------


def _only_our_mcp_json(root: Path) -> None:
    _write(
        root / ".mcp.json",
        json.dumps(
            {"mcpServers": {"openphysics": {"command": _MOVED_PYTHON, "args": ["-m", "openphysics.mcp.server"]}}},
            indent=2,
        )
        + "\n",
    )


def _only_our_local_strings(root: Path) -> None:
    # The strings go only with the server entry they enable.
    _only_our_mcp_json(root)
    _write(
        root / ".claude" / "settings.local.json",
        json.dumps(
            {"enabledMcpjsonServers": ["openphysics"], "permissions": {"allow": ["mcp__openphysics"]}},
            indent=2,
        )
        + "\n",
    )


def _only_our_opencode_entries(root: Path) -> None:
    _write(
        root / ".opencode" / "opencode.json",
        render_opencode_config(
            {
                "mcp": {"openphysics": {"type": "local", "command": ["python", "-m", "openphysics.mcp.server"]}},
                "plugin": [_MOVED_SHIM],
            }
        ),
    )


_ONLY_OURS = {
    ".mcp.json": _only_our_mcp_json,
    ".claude/settings.json": write_claude_hooks_settings,
    ".claude/settings.local.json": _only_our_local_strings,
    ".opencode/opencode.json": _only_our_opencode_entries,
}


@pytest.mark.parametrize("name", sorted(_ONLY_OURS))
def test_containers_our_removal_empties_go_and_the_file_stays(tmp_path: Path, name: str) -> None:
    """One file per case — the ``mcpServers``, ``hooks``, ``permissions`` and
    OpenCode containers — so each prune is pinned on its own."""
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    _ONLY_OURS[name](root)

    _retire.retire_previous_harness(root, incoming=_retire.CODEX)

    assert _json(root / name) == {}


def test_a_container_that_was_empty_before_survives(tmp_path: Path) -> None:
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    _write(
        root / ".claude" / "settings.local.json",
        json.dumps(
            {
                "enabledMcpjsonServers": ["openphysics"],
                "permissions": {"allow": ["mcp__openphysics"], "deny": []},
            },
            indent=2,
        )
        + "\n",
    )
    _write(
        root / ".mcp.json",
        json.dumps(
            {"mcpServers": {"openphysics": {"command": "python", "args": ["-m", "openphysics.mcp.server"]}}},
            indent=2,
        )
        + "\n",
    )

    _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_2)

    assert _json(root / ".claude" / "settings.local.json") == {"permissions": {"deny": []}}


def test_a_codex_config_holding_only_our_table_is_left_empty_not_removed(tmp_path: Path) -> None:
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    path = _write(
        root / ".codex" / "config.toml",
        '[mcp_servers.openphysics]\ncommand = "python"\nargs = ["-m", "openphysics.mcp.server"]\n',
    )
    _retire.retire_previous_harness(root, incoming=_retire.CLAUDE_CODE)
    assert path.is_file()
    assert path.read_text(encoding="utf-8") == ""


# --- the user's own entries ------------------------------------------------------


def test_an_openphysics_named_entry_without_the_marker_is_the_users(tmp_path: Path) -> None:
    """No marker, no ownership: each is named as the user's in the result and
    left, and the ``settings.local.json`` strings that enable a server named
    ``openphysics`` stay with it, since no marker-verified entry was taken."""
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    mcp_json = _write(
        root / ".mcp.json",
        json.dumps({"mcpServers": {"openphysics": {"command": "node", "args": ["mine.js"]}}}, indent=2)
        + "\n",
    )
    local = _write(
        root / ".claude" / "settings.local.json",
        json.dumps({"enabledMcpjsonServers": ["openphysics"], "permissions": {"allow": ["mcp__openphysics"]}})
        + "\n",
    )
    codex = _write(
        root / ".codex" / "config.toml",
        '[mcp_servers.openphysics]\nurl = "https://example.org/mcp"\n',
    )
    opencode = _write(
        root / ".opencode" / "opencode.json",
        render_opencode_config(
            {
                "mcp": {
                    "openphysics": {"type": "local", "command": ["node", "mine.js"]},
                    "servers": {"openphysics": {"type": "remote", "url": "https://example.org"}},
                }
            }
        ),
    )
    before = {path: path.read_bytes() for path in (mcp_json, local, codex, opencode)}

    for incoming in (_retire.CLAUDE_CODE, _retire.OPENCODE_1):
        result = _retire.retire_previous_harness(root, incoming=incoming)
        assert result.metadata["artifacts"] == []
        assert result.changed_files == []
        assert {path: path.read_bytes() for path in before} == before

    claude_result = _retire.retire_previous_harness(root, incoming=_retire.CLAUDE_CODE)
    assert claude_result.metadata["user_entries"] == [
        ".opencode/opencode.json (mcp.openphysics)",
        ".opencode/opencode.json (mcp.servers.openphysics)",
        ".codex/config.toml ([mcp_servers.openphysics])",
    ]
    assert claude_result.message == (
        "No marker-verified OpenPhysics artifacts of an earlier compose or configure are "
        "available to retire in this workspace. Left in place as yours, since they carry "
        "no OpenPhysics module marker: .opencode/opencode.json (mcp.openphysics), "
        ".opencode/opencode.json (mcp.servers.openphysics) and .codex/config.toml "
        "([mcp_servers.openphysics])."
    )
    opencode_result = _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)
    assert opencode_result.metadata["user_entries"] == [
        ".mcp.json (mcpServers.openphysics)",
        ".codex/config.toml ([mcp_servers.openphysics])",
    ]
    # Only the user's entries found: the configure result's clause still
    # carries the message, so the result says what was left as theirs.
    clause, metadata = _retire.retire_report(opencode_result)
    assert clause == f" {opencode_result.message}"
    assert clause.endswith(
        " Left in place as yours, since they carry no OpenPhysics module marker: "
        ".mcp.json (mcpServers.openphysics) and .codex/config.toml ([mcp_servers.openphysics])."
    )
    assert metadata["retire_user_entries"] == opencode_result.metadata["user_entries"]


def test_the_users_entries_are_named_after_what_the_pass_took(tmp_path: Path) -> None:
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    _write(
        root / ".mcp.json",
        json.dumps({"mcpServers": {"openphysics": {"command": "node", "args": ["mine.js"]}}}) + "\n",
    )
    _write(root / ".codex" / "agents" / "openphysics-a.toml", 'name = "openphysics-a"\n')

    result = _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_2)

    assert result.message == (
        "Retired 1 OpenPhysics artifact(s) an earlier compose or configure left: "
        '.codex/agents/openphysics-a.toml (TOML name = "openphysics-a"). User content '
        "around a managed block is untouched, and an unmarked file in those locations "
        "was left in place. Left in place as yours, since they carry no OpenPhysics "
        "module marker: .mcp.json (mcpServers.openphysics)."
    )


def test_a_user_hook_beside_ours_in_one_entry_stays(tmp_path: Path) -> None:
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    write_claude_hooks_settings(root)
    path = root / ".claude" / "settings.json"
    settings = json.loads(path.read_text(encoding="utf-8"))
    settings["hooks"]["Stop"][0]["hooks"].append({"type": "command", "command": "echo done"})
    _write(path, json.dumps(settings, indent=2, sort_keys=True) + "\n")
    matcher = settings["hooks"]["Stop"][0]["matcher"]

    _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_2)

    assert _json(path) == {
        "hooks": {"Stop": [{"matcher": matcher, "hooks": [{"type": "command", "command": "echo done"}]}]}
    }


# --- refusals -----------------------------------------------------------------


def test_a_jsonc_opencode_config_keeps_its_comments_around_the_entries_taken(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    text = (
        "{\n  // mine\n"
        '  "theme": "dark",\n'
        '  "mcp": {"openphysics": {"type": "local", "command": ["python", "-m", "openphysics.mcp.server"]}},\n'
        "}\n"
    )
    path = _write(root / ".opencode" / "opencode.json", text)

    result = _retire.retire_previous_harness(root, incoming=_retire.CLAUDE_CODE)

    assert path.read_text(encoding="utf-8") == '{\n  // mine\n  "theme": "dark",\n}\n'
    assert result.metadata["artifacts"] == [".opencode/opencode.json (mcp.openphysics)"]
    assert "blocked" not in result.metadata
    assert result.metadata["failed"] == []


def test_a_jsonc_opencode_config_the_editor_refuses_is_left_and_said_so(
    tmp_path: Path,
) -> None:
    """``mcp`` written twice is a duplicate key on the path the removal edits:
    the editor refuses it, the file is left as it stands, and the result names
    the entry it could not take; the pass does not raise."""
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    text = (
        "{\n  // mine\n"
        '  "mcp": {},\n'
        '  "mcp": {"openphysics": {"type": "local", "command": ["python", "-m", "openphysics.mcp.server"]}},\n'
        "}\n"
    )
    path = _write(root / ".opencode" / "opencode.json", text)

    result = _retire.retire_previous_harness(root, incoming=_retire.CLAUDE_CODE)

    assert path.read_text(encoding="utf-8") == text
    assert result.metadata["artifacts"] == []
    assert "blocked" not in result.metadata
    assert result.metadata["failed"] == [
        ".opencode/opencode.json (the entry could not be rewritten)"
    ]
    assert result.message == (
        "Nothing was retired: none of the marker-verified artifacts could be removed. "
        "Could not be removed: .opencode/opencode.json (the entry could not be rewritten)."
    )


def test_a_jsonc_opencode_config_that_cannot_be_replaced_is_left_and_said_so(
    tmp_path: Path, monkeypatch
) -> None:
    """A file another process holds (Windows refuses the replace): the removal
    writes through the writers' atomic helper, which refuses, and the pass
    names the entry rather than raising."""
    from openphysics.providers.opencode import config as opencode_config

    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    text = (
        "{\n  // mine\n"
        '  "mcp": {"openphysics": {"type": "local", "command": ["python", "-m", "openphysics.mcp.server"]}},\n'
        "}\n"
    )
    path = _write(root / ".opencode" / "opencode.json", text)

    def held(source, destination):
        raise PermissionError(13, "The process cannot access the file", str(destination))

    monkeypatch.setattr(opencode_config.os, "replace", held)
    result = _retire.retire_previous_harness(root, incoming=_retire.CLAUDE_CODE)

    assert path.read_text(encoding="utf-8") == text
    assert result.metadata["failed"] == [
        ".opencode/opencode.json (the entry could not be rewritten)"
    ]
    assert sorted(entry.name for entry in path.parent.iterdir()) == ["opencode.json"]


def test_an_unparseable_config_verifies_nothing_and_is_left(tmp_path: Path) -> None:
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    path = _write(root / ".mcp.json", '{"mcpServers": {"openphysics": ')

    result = _retire.retire_previous_harness(root, incoming=_retire.CODEX)

    assert path.read_text(encoding="utf-8") == '{"mcpServers": {"openphysics": '
    assert result.metadata["artifacts"] == [] and result.metadata["failed"] == []


@pytest.mark.skipif(os.name != "posix", reason="symlink semantics are POSIX here")
def test_a_config_file_symlinked_out_of_the_project_is_edited_where_it_leads(
    tmp_path: Path,
) -> None:
    """The ``.mcp.json`` entry is taken from the file the link leads to, the
    link stays, and the two strings in ``settings.local.json`` go with it."""
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    outside = _write(
        tmp_path / "dotfiles" / "mcp.json",
        json.dumps({"mcpServers": {"openphysics": {"command": "python", "args": ["-m", "openphysics.mcp.server"]}}})
        + "\n",
    )
    (root / ".mcp.json").symlink_to(outside)
    local = _write(
        root / ".claude" / "settings.local.json",
        json.dumps({"enabledMcpjsonServers": ["openphysics"], "theme": "dark"}) + "\n",
    )

    result = _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)

    assert result.metadata["failed"] == []
    assert result.metadata["artifacts"] == [
        '.claude/settings.local.json (enabledMcpjsonServers "openphysics")',
        ".mcp.json (mcpServers.openphysics)",
    ]
    assert (root / ".mcp.json").is_symlink()
    assert _json(outside) == {}
    assert _json(local) == {"theme": "dark"}


@pytest.mark.skipif(os.name != "posix", reason="symlink semantics are POSIX here")
def test_an_agents_tree_symlinked_out_of_the_project_is_taken_from_inside_it(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    library = tmp_path / "library"
    _write(library / "openphysics-main.md", "---\nmode: primary\n---\n")
    _write(library / "mine.md", "---\nmode: subagent\n---\n")
    (root / ".opencode").mkdir()
    (root / ".opencode" / "agent").symlink_to(library, target_is_directory=True)

    result = _retire.retire_previous_harness(root, incoming=_retire.CODEX)

    assert result.metadata["failed"] == []
    assert result.metadata["artifacts"] == [
        ".opencode/agent/openphysics-main.md (file stem: openphysics-main)"
    ]
    assert not (library / "openphysics-main.md").exists()
    assert (library / "mine.md").is_file()
    assert (root / ".opencode" / "agent").is_symlink()


# --- what the pass leaves --------------------------------------------------------


@pytest.mark.parametrize("incoming", _ALL)
def test_the_transcript_exports_and_the_generated_tree_stay(tmp_path: Path, incoming: str) -> None:
    root = _workspace(tmp_path)
    export = _write(
        root / ".openphysics" / "generated" / "opencode" / "transcripts" / "ses_1.json", "{}\n"
    )
    before = {
        path: path.read_bytes()
        for path in (root / ".openphysics").rglob("*")
        if path.is_file()
    }
    _retire.retire_previous_harness(root, incoming=incoming)
    assert export.is_file()
    assert {
        path: path.read_bytes() for path in (root / ".openphysics").rglob("*") if path.is_file()
    } == before


def test_a_codex_toml_is_ours_by_its_stem_and_a_claude_agent_also_by_its_name(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    toml = _write(root / ".codex" / "agents" / "openphysics-hand.toml", 'name = "other"\n')
    claude_ours = _write(
        root / ".claude" / "agents" / "openphysics-hand.md", "---\nname: openphysics-hand\n---\n"
    )
    claude_mine = _write(root / ".claude" / "agents" / "openphysics-mine.md", "no frontmatter\n")
    opencode = _write(root / ".opencode" / "agent" / "openphysics-hand.md", "anything\n")

    _retire.retire_previous_harness(root, incoming=_retire.CLAUDE_CODE)
    assert not toml.exists() and not opencode.exists()
    assert claude_ours.exists()

    _retire.retire_previous_harness(root, incoming=_retire.CODEX)
    assert not claude_ours.exists()
    assert claude_mine.exists()


# --- what the pass cannot take ---------------------------------------------------

_AS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0

_OUR_MCP_JSON = {
    "mcpServers": {"openphysics": {"command": _MOVED_PYTHON, "args": ["-m", "openphysics.mcp.server"]}}
}
_OUR_CODEX_TABLE = (
    "[mcp_servers.openphysics]\n"
    f'command = "{_MOVED_PYTHON}"\nargs = ["-m", "openphysics.mcp.server"]\n'
)


def _locked_guidance(root: Path, incoming: str) -> Path:
    """A root guidance file holding a block the pass takes into ``incoming``:
    a guidance block in ``AGENTS.md`` for Claude Code, which keeps none, and
    Claude Code's import block in ``CLAUDE.md`` for the others."""
    if incoming == _retire.CLAUDE_CODE:
        return _write(root / "AGENTS.md", "# Mine\n\n" + _block("stale guidance"))
    _write(root / "CLAUDE.md", "# Mine\n")
    ensure_claude_md_import(root)
    return root / "CLAUDE.md"


def _locked_config(root: Path, incoming: str) -> tuple[Path, str]:
    """A configuration file holding an entry the pass takes into ``incoming``."""
    if incoming == _retire.CLAUDE_CODE:
        return _write(root / ".codex" / "config.toml", _OUR_CODEX_TABLE), "[mcp_servers.openphysics]"
    return (
        _write(root / ".mcp.json", json.dumps(_OUR_MCP_JSON, indent=2) + "\n"),
        "mcpServers.openphysics",
    )


def _other_agent(root: Path, incoming: str) -> Path:
    """An agent file of a harness other than ``incoming``, which the pass takes."""
    if _harness(incoming) == "opencode":
        return _write(root / ".codex" / "agents" / "openphysics-a.toml", 'name = "openphysics-a"\n')
    return _write(root / ".opencode" / "agent" / "openphysics-a.md", "---\nmode: primary\n---\n")


@pytest.mark.skipif(os.name != "posix" or _AS_ROOT, reason="POSIX permissions")
@pytest.mark.parametrize("which", ["guidance", "config"])
@pytest.mark.parametrize("incoming", _ALL)
def test_a_read_only_file_is_named_as_not_removed_and_the_pass_goes_on(
    tmp_path: Path, incoming: str, which: str
) -> None:
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    agent = _other_agent(root, incoming)
    path = _locked_guidance(root, incoming) if which == "guidance" else _locked_config(root, incoming)[0]
    before = path.read_bytes()
    path.chmod(0o444)
    try:
        result = _retire.retire_previous_harness(root, incoming=incoming)
    finally:
        path.chmod(0o644)

    name = path.relative_to(root).as_posix()
    # The Codex TOML editor refuses a file it may not write before it writes
    # anything, and the pass reads that as a removal that failed.
    reason = (
        "the entry could not be rewritten"
        if name == ".codex/config.toml"
        else "Permission denied"
    )
    assert path.read_bytes() == before
    assert not agent.exists()
    assert result.metadata["failed"] == [f"{name} ({reason})"]
    assert f"Could not be removed: {name} ({reason})." in result.message
    assert path not in result.changed_files and agent in result.changed_files


# --- a Codex entry in each of its forms ---------------------------------------------

#: An entry of ours in each form TOML allows, and the file once it is taken:
#: the entry's own statements go, with a ``[mcp_servers]`` header left with
#: nothing under it, and every other byte stays.
_CODEX_ENTRY_FORMS = {
    "inline table": (
        '[profiles.mine]\nmodel = "o"\n\n[mcp_servers]\n'
        'openphysics = { command = "python", args = ["-m", "openphysics.mcp.server"] }\n',
        '[profiles.mine]\nmodel = "o"\n\n',
    ),
    "dotted keys": (
        'mcp_servers.openphysics.command = "python"\n'
        'mcp_servers.openphysics.args = ["-m", "openphysics.mcp.server"]\n',
        "",
    ),
    "quoted key": (
        '[mcp_servers."openphysics"]\ncommand = "python"\n'
        'args = ["-m", "openphysics.mcp.server"]\n\n\n',
        "",
    ),
    # A header-like line inside the user's own string, ahead of the real
    # table: the string is the user's and stays whole.
    "header-like line in a string": (
        'note = """\n[mcp_servers.openphysics]\nmine\n"""\n\n' + _OUR_CODEX_TABLE,
        'note = """\n[mcp_servers.openphysics]\nmine\n"""\n\n',
    ),
}


@pytest.mark.parametrize("form", sorted(_CODEX_ENTRY_FORMS))
def test_a_codex_entry_is_taken_in_every_form_and_the_rest_kept_byte_for_byte(
    tmp_path: Path, form: str
) -> None:
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    text, after = _CODEX_ENTRY_FORMS[form]
    path = _write(root / ".codex" / "config.toml", text)
    assert [a.describe(root) for a in _retire.retirable_artifacts(root, incoming=_retire.CLAUDE_CODE)] == [
        ".codex/config.toml ([mcp_servers.openphysics])"
    ]

    result = _retire.retire_previous_harness(root, incoming=_retire.CLAUDE_CODE)

    assert path.read_text(encoding="utf-8") == after
    assert result.metadata["artifacts"] == [".codex/config.toml ([mcp_servers.openphysics])"]
    assert result.metadata["failed"] == []
    assert result.changed_files == [path]


def test_a_codex_table_in_header_form_is_taken_and_the_rest_kept(tmp_path: Path) -> None:
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    path = _write(
        root / ".codex" / "config.toml",
        'note = """\nmine\n"""\n\n' + _OUR_CODEX_TABLE + '\n[mcp_servers.user]\ncommand = "node"\n',
    )

    result = _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_2)

    assert path.read_text(encoding="utf-8") == (
        'note = """\nmine\n"""\n\n[mcp_servers.user]\ncommand = "node"\n'
    )
    assert result.metadata["artifacts"] == [".codex/config.toml ([mcp_servers.openphysics])"]
    assert result.changed_files == [path]


def test_a_nan_in_a_users_table_does_not_refuse_the_codex_rewrite(tmp_path: Path) -> None:
    """A NaN never equals itself, so two parses of one file compare unequal
    unless the comparison treats NaN as NaN."""
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    path = _write(
        root / ".codex" / "config.toml",
        "[profiles.mine]\nx = nan\n\n" + _OUR_CODEX_TABLE + '\n[mcp_servers.user]\ncommand = "node"\n',
    )

    result = _retire.retire_previous_harness(root, incoming=_retire.CLAUDE_CODE)

    assert result.metadata["failed"] == []
    assert result.metadata["artifacts"] == [".codex/config.toml ([mcp_servers.openphysics])"]
    assert path.read_text(encoding="utf-8") == (
        '[profiles.mine]\nx = nan\n\n[mcp_servers.user]\ncommand = "node"\n'
    )


# --- the listing order ---------------------------------------------------------------


def test_configuration_entries_and_managed_blocks_lead_the_listing(tmp_path: Path) -> None:
    """The message names five items and counts the rest, so the rewrites of
    the user's own files come first, then the managed blocks, then agents and
    skills; the preview lists them the same way."""
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    for index in range(6):
        _skill(root / ".codex" / "skills" / f"openphysics-s{index}")
    _write(root / ".codex" / "agents" / "openphysics-a.toml", 'name = "openphysics-a"\n')
    _write(root / ".codex" / "config.toml", _OUR_CODEX_TABLE)
    _write(root / ".mcp.json", json.dumps(_OUR_MCP_JSON, indent=2) + "\n")
    _write(root / "CLAUDE.md", "# Mine\n")
    ensure_claude_md_import(root)

    preview = [a.describe(root) for a in _retire.retirable_artifacts(root, incoming=_retire.OPENCODE_1)]
    result = _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)

    expected = [
        ".mcp.json (mcpServers.openphysics)",
        ".codex/config.toml ([mcp_servers.openphysics])",
        "CLAUDE.md (OpenPhysics managed import block)",
        '.codex/agents/openphysics-a.toml (TOML name = "openphysics-a")',
        *(
            f".codex/skills/openphysics-s{index} (SKILL.md frontmatter name: openphysics-s{index})"
            for index in range(6)
        ),
    ]
    assert result.metadata["artifacts"] == expected
    assert preview == expected
    assert result.message.startswith(
        "Retired 10 OpenPhysics artifact(s) an earlier compose or configure left: "
        + ", ".join(expected[:5])
        + " and 5 more."
    )


# --- input the parsers give up on, and unreadable guidance ---------------------------


def test_a_config_the_parsers_give_up_on_verifies_nothing_and_does_not_raise(tmp_path: Path) -> None:
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    # Past the integer conversion limit (ValueError), and past the recursion
    # limit (RecursionError), in each parser the scan reads through.
    files = {
        ".opencode/opencode.json": '{"mcp": {"openphysics": ' + "9" * 5000 + "}}\n",
        ".codex/config.toml": "a = " + "[" * 3000 + "]" * 3000 + "\n",
        ".mcp.json": "[" * 200_000 + "]" * 200_000,
    }
    for name, text in files.items():
        _write(root / name, text)

    for incoming in (_retire.CLAUDE_CODE, _retire.CODEX):
        result = _retire.retire_previous_harness(root, incoming=incoming)
        assert result.metadata["artifacts"] == [] and result.metadata["failed"] == []
    for name, text in files.items():
        assert (root / name).read_text(encoding="utf-8") == text


@pytest.mark.skipif(os.name != "posix" or _AS_ROOT, reason="POSIX permissions")
@pytest.mark.parametrize("name", ["AGENTS.md", "CLAUDE.md"])
def test_an_unreadable_guidance_file_is_named_as_unexamined(tmp_path: Path, name: str) -> None:
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    path = _write(root / name, _block("stale guidance"))
    path.chmod(0)
    try:
        result = _retire.retire_previous_harness(root, incoming=_retire.CLAUDE_CODE)
        clause, _metadata = _retire.retire_report(result)
    finally:
        path.chmod(0o644)
    assert result.metadata["unexamined"] == [name]
    assert f"Could not be examined: {name} — no read permission." in result.message
    assert clause == f" {result.message}"


# --- the configure actions of Claude Code and Codex ---------------------------------


def _claude_code_adapter(tmp_path: Path):
    from openphysics.providers.claude_code import ClaudeCodeAdapter

    return ClaudeCodeAdapter(claude_home=tmp_path / "claude-home")


def _codex_adapter(tmp_path: Path):
    from openphysics.providers.codex import CodexAdapter

    return CodexAdapter(codex_home=tmp_path / "codex-home")


def _bare_project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    return root


def test_claude_codes_configure_result_carries_the_retire_report(tmp_path: Path) -> None:
    root = _bare_project(tmp_path)
    _codex_artifacts(root)
    _opencode_artifacts(root)
    # A guidance block an OpenCode 1 compose left in CLAUDE.md: the pass takes
    # it, and the import writer then changes the same file.
    _write(root / "CLAUDE.md", "# Mine\n\n" + _block("opencode guidance"))
    preview = [a.describe(root) for a in _retire.retirable_artifacts(root, incoming=_retire.CLAUDE_CODE)]
    taken = [a.path for a in _retire.retirable_artifacts(root, incoming=_retire.CLAUDE_CODE)]
    assert root / "CLAUDE.md" in taken

    result = _claude_code_adapter(tmp_path).run_setup_action("create_mcp_config", root)

    assert result.metadata["retired"] == preview
    assert result.metadata["retire_failed"] == []
    assert "retire_blocked" not in result.metadata
    assert result.metadata["unexamined"] == []
    assert result.metadata["retire_user_entries"] == []
    assert result.message.endswith(
        f" Retired {len(preview)} OpenPhysics artifact(s) an earlier compose or configure left: "
        + ", ".join(preview[:5])
        + f" and {len(preview) - 5} more. User content around a managed block is "
        "untouched, and an unmarked file in those locations was left in place."
    )
    own = [
        root / ".mcp.json",
        root / ".claude" / "settings.local.json",
        root / ".claude" / "settings.json",
    ]
    assert result.changed_files == [*taken, *own]
    assert result.changed_files.count(root / "CLAUDE.md") == 1


def test_codexs_configure_result_carries_the_retire_report(tmp_path: Path) -> None:
    root = _bare_project(tmp_path)
    _claude_code_artifacts(root)
    _opencode_artifacts(root)
    artifacts = _retire.retirable_artifacts(root, incoming=_retire.CODEX)
    preview = [a.describe(root) for a in artifacts]

    adapter = _codex_adapter(tmp_path)
    result = adapter.run_setup_action("fix_mcp_routing", root)

    assert result.metadata["retired"] == preview
    assert result.metadata["retire_failed"] == []
    assert "retire_blocked" not in result.metadata
    assert result.message.endswith(
        f" Retired {len(preview)} OpenPhysics artifact(s) an earlier compose or configure left: "
        + ", ".join(preview[:5])
        + f" and {len(preview) - 5} more. User content around a managed block is "
        "untouched, and an unmarked file in those locations was left in place."
    )
    assert result.changed_files == [
        *(a.path for a in artifacts),
        root.resolve() / ".codex" / "config.toml",
        adapter.codex_paths.config_path,
    ]


@pytest.mark.parametrize(
    "name", [".mcp.json", ".claude/settings.local.json", ".claude/settings.json"]
)
def test_a_file_claude_codes_writers_refuse_is_refused_before_the_pass_takes_anything(
    tmp_path: Path, name: str
) -> None:
    from openphysics.errors import OpenPhysicsError

    root = _bare_project(tmp_path)
    agent = _write(root / ".codex" / "agents" / "openphysics-a.toml", 'name = "openphysics-a"\n')
    garbled = _write(root / name, '{"x": 1,}')

    with pytest.raises(OpenPhysicsError) as raised:
        _claude_code_adapter(tmp_path).run_setup_action("create_mcp_config", root)

    assert str(raised.value) == (
        f"{name} isn't valid JSON, so OpenPhysics left it unchanged. "
        "Fix the file, then re-run Configure MCP."
    )
    assert agent.is_file()
    assert garbled.read_text(encoding="utf-8") == '{"x": 1,}'


def test_a_project_config_codexs_writer_cannot_read_is_refused_before_the_pass(
    tmp_path: Path,
) -> None:
    from openphysics.errors import OpenPhysicsError

    root = _bare_project(tmp_path)
    agent = _write(
        root / ".claude" / "agents" / "openphysics-a.md", "---\nname: openphysics-a\n---\n"
    )
    config = root / ".codex" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_bytes(b"\xff\xfe not utf-8\n")

    with pytest.raises(OpenPhysicsError) as raised:
        _codex_adapter(tmp_path).run_setup_action("fix_mcp_routing", root)

    assert str(raised.value) == (
        f"{config.resolve()} is not UTF-8 text. Repair {config.resolve()} (or move it "
        "aside), then run 'Fix MCP Routing'."
    )
    assert "Retired" not in str(raised.value)
    assert agent.is_file()
    assert config.read_bytes() == b"\xff\xfe not utf-8\n"


def test_a_claude_code_writer_failure_after_the_pass_says_what_it_took(
    tmp_path: Path, monkeypatch
) -> None:
    from openphysics.errors import OpenPhysicsError
    from openphysics.providers.claude_code import ClaudeCodeAdapter

    root = _bare_project(tmp_path)
    agent = _write(root / ".codex" / "agents" / "openphysics-a.toml", 'name = "openphysics-a"\n')

    def refuse(*_args, **_kwargs):
        raise OpenPhysicsError(".claude/settings.local.json could not be written.")

    monkeypatch.setattr(ClaudeCodeAdapter, "_write_claude_settings", staticmethod(refuse))
    with pytest.raises(OpenPhysicsError) as raised:
        _claude_code_adapter(tmp_path).run_setup_action("create_mcp_config", root)

    assert not agent.exists()
    assert str(raised.value) == (
        ".claude/settings.local.json could not be written. Retired 1 OpenPhysics "
        "artifact(s) an earlier compose or configure left: .codex/agents/openphysics-a.toml "
        '(TOML name = "openphysics-a"). User content around a managed block is '
        "untouched, and an unmarked file in those locations was left in place."
    )


def test_a_codex_writer_failure_after_the_pass_says_what_it_took(
    tmp_path: Path, monkeypatch
) -> None:
    from openphysics.providers import codex

    root = _bare_project(tmp_path)
    agent = _write(
        root / ".claude" / "agents" / "openphysics-a.md", "---\nname: openphysics-a\n---\n"
    )

    def refuse(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied", "/home/user/.codex/config.toml")

    monkeypatch.setattr(codex, "_register_codex_hooks", refuse)
    with pytest.raises(PermissionError) as raised:
        _codex_adapter(tmp_path).run_setup_action("fix_mcp_routing", root)

    assert not agent.exists()
    assert raised.value.errno == 13
    assert str(raised.value) == (
        "[Errno 13] Permission denied: '/home/user/.codex/config.toml' Retired 1 "
        "OpenPhysics artifact(s) an earlier compose or configure left: .claude/agents/openphysics-a.md "
        "(frontmatter name: openphysics-a). User content around a managed block is "
        "untouched, and an unmarked file in those locations was left in place."
    )


# --- the marker's edges --------------------------------------------------------------


@pytest.mark.parametrize(
    ("entry", "ours"),
    [
        # The module is a whole token of the command line, wherever it sits.
        ({"command": "uv", "args": ["run", "python", "-m", "openphysics.mcp.server"]}, True),
        ({"command": "python -m openphysics.mcp.server"}, True),
        # A longer token is another module, and a token that merely holds the
        # marker is a script of the user's.
        ({"command": "python", "args": ["-m", "openphysics.mcp.server_mine"]}, False),
        ({"command": "bash", "args": ["-c", "python -m openphysics.mcp.server"]}, False),
    ],
)
def test_the_mcp_marker_is_a_whole_token_of_the_command_line(
    tmp_path: Path, entry: dict, ours: bool
) -> None:
    root = _bare_project(tmp_path)
    path = _write(root / ".mcp.json", json.dumps({"mcpServers": {"openphysics": entry}}) + "\n")
    before = path.read_bytes()

    result = _retire.retire_previous_harness(root, incoming=_retire.CODEX)

    if ours:
        assert result.metadata["artifacts"] == [".mcp.json (mcpServers.openphysics)"]
        assert _json(path) == {}
    else:
        assert result.metadata["artifacts"] == []
        assert result.metadata["user_entries"] == [".mcp.json (mcpServers.openphysics)"]
        assert path.read_bytes() == before


def test_a_hook_that_names_the_hooks_package_without_running_it_is_the_users(
    tmp_path: Path,
) -> None:
    root = _bare_project(tmp_path)
    path = _write(
        root / ".claude" / "settings.json",
        json.dumps(
            {
                "hooks": {
                    "Stop": [
                        {
                            "matcher": "",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": "python -c 'import openphysics.hooks.turn_end'",
                                }
                            ],
                        }
                    ]
                }
            },
            indent=2,
        )
        + "\n",
    )
    before = path.read_bytes()

    assert _retire.retirable_artifacts(root, incoming=_retire.CODEX) == []
    _retire.retire_previous_harness(root, incoming=_retire.CODEX)
    assert path.read_bytes() == before


# --- the two settings.local.json strings ---------------------------------------------

_OUR_LOCAL_STRINGS = (
    json.dumps({"enabledMcpjsonServers": ["openphysics"], "permissions": {"allow": ["mcp__openphysics"]}})
    + "\n"
)


_LOCAL_STRINGS_ITEM = (
    '.claude/settings.local.json (enabledMcpjsonServers "openphysics", '
    'permissions.allow "mcp__openphysics")'
)


_KEPT_BACK_ITEM = (
    ".mcp.json (mcpServers.openphysics; kept until its enablement in "
    ".claude/settings.local.json can be read and removed)"
)


@pytest.mark.skipif(os.name != "posix" or _AS_ROOT, reason="POSIX permissions")
def test_the_strings_go_ahead_of_a_server_entry_that_could_not_be_taken(tmp_path: Path) -> None:
    """The strings go first, in a pass that found the entry to take; the entry
    a locked file kept stays retryable, and a later run takes it."""
    root = _bare_project(tmp_path)
    mcp_json = _write(root / ".mcp.json", json.dumps(_OUR_MCP_JSON) + "\n")
    local = _write(root / ".claude" / "settings.local.json", _OUR_LOCAL_STRINGS)
    before = mcp_json.read_bytes()
    mcp_json.chmod(0o444)
    try:
        result = _retire.retire_previous_harness(root, incoming=_retire.CODEX)
    finally:
        mcp_json.chmod(0o644)

    assert _json(local) == {}
    assert mcp_json.read_bytes() == before
    assert result.metadata["artifacts"] == [_LOCAL_STRINGS_ITEM]
    assert result.metadata["failed"] == [".mcp.json (Permission denied)"]

    again = _retire.retire_previous_harness(root, incoming=_retire.CODEX)

    assert again.metadata["artifacts"] == [".mcp.json (mcpServers.openphysics)"]
    assert _json(mcp_json) == {}


@pytest.mark.skipif(os.name != "posix" or _AS_ROOT, reason="POSIX permissions")
def test_the_entry_stays_while_the_strings_it_enables_could_not_be_taken(tmp_path: Path) -> None:
    """A locked ``settings.local.json`` keeps the entry too, so the next run
    still finds the entry and lists the strings again."""
    root = _bare_project(tmp_path)
    mcp_json = _write(root / ".mcp.json", json.dumps(_OUR_MCP_JSON) + "\n")
    local = _write(root / ".claude" / "settings.local.json", _OUR_LOCAL_STRINGS)
    before = mcp_json.read_bytes()
    local.chmod(0o444)
    try:
        result = _retire.retire_previous_harness(root, incoming=_retire.CODEX)
    finally:
        local.chmod(0o644)

    assert local.read_text(encoding="utf-8") == _OUR_LOCAL_STRINGS
    assert mcp_json.read_bytes() == before
    assert result.metadata["artifacts"] == []
    assert result.metadata["failed"] == [
        ".claude/settings.local.json (Permission denied)",
        _KEPT_BACK_ITEM,
    ]
    assert result.message == (
        "Nothing was retired: none of the marker-verified artifacts could be removed. "
        "Could not be removed: .claude/settings.local.json (Permission denied) and "
        f"{_KEPT_BACK_ITEM}."
    )

    again = _retire.retire_previous_harness(root, incoming=_retire.CODEX)

    assert again.metadata["artifacts"] == [_LOCAL_STRINGS_ITEM, ".mcp.json (mcpServers.openphysics)"]
    assert _json(local) == {} and _json(mcp_json) == {}


@pytest.mark.skipif(os.name != "posix" or _AS_ROOT, reason="POSIX permissions")
@pytest.mark.parametrize("locked", ["the file", "its directory"])
def test_the_entry_stays_while_the_strings_it_enables_could_not_be_read(
    tmp_path: Path, locked: str
) -> None:
    """A ``settings.local.json`` that cannot be read keeps the entry too, so
    the run after it is unlocked lists and takes both."""
    root = _bare_project(tmp_path)
    mcp_json = _write(root / ".mcp.json", json.dumps(_OUR_MCP_JSON) + "\n")
    local = _write(root / ".claude" / "settings.local.json", _OUR_LOCAL_STRINGS)
    before = mcp_json.read_bytes()
    target = local if locked == "the file" else local.parent
    mode = target.stat().st_mode
    target.chmod(0o000)
    try:
        preview = _retire.retirable_artifacts(root, incoming=_retire.CODEX)
        result = _retire.retire_previous_harness(root, incoming=_retire.CODEX)
    finally:
        target.chmod(mode)

    assert local.read_text(encoding="utf-8") == _OUR_LOCAL_STRINGS
    assert mcp_json.read_bytes() == before
    assert preview == []
    assert result.metadata["artifacts"] == []
    assert result.metadata["failed"] == [_KEPT_BACK_ITEM]
    assert ".claude/settings.local.json" in result.metadata["unexamined"]
    assert result.message == (
        "Nothing was retired: none of the marker-verified artifacts could be removed. "
        f"Could not be removed: {_KEPT_BACK_ITEM}. "
        f"Could not be examined: {_retire._join(result.metadata['unexamined'])} "
        "— no read permission."
    )

    again = _retire.retire_previous_harness(root, incoming=_retire.CODEX)

    assert again.metadata["artifacts"] == [_LOCAL_STRINGS_ITEM, ".mcp.json (mcpServers.openphysics)"]
    assert _json(local) == {} and _json(mcp_json) == {}


def test_the_strings_are_listed_and_taken_ahead_of_the_entry(tmp_path: Path) -> None:
    root = _bare_project(tmp_path)
    _write(root / ".mcp.json", json.dumps(_OUR_MCP_JSON) + "\n")
    _write(root / ".claude" / "settings.local.json", _OUR_LOCAL_STRINGS)

    preview = [a.describe(root) for a in _retire.retirable_artifacts(root, incoming=_retire.CODEX)]
    result = _retire.retire_previous_harness(root, incoming=_retire.CODEX)

    assert preview == [_LOCAL_STRINGS_ITEM, ".mcp.json (mcpServers.openphysics)"]
    assert result.metadata["artifacts"] == preview


def test_the_strings_without_a_server_entry_are_neither_listed_nor_taken(tmp_path: Path) -> None:
    root = _bare_project(tmp_path)
    local = _write(root / ".claude" / "settings.local.json", _OUR_LOCAL_STRINGS)

    assert _retire.retirable_artifacts(root, incoming=_retire.CODEX) == []
    result = _retire.retire_previous_harness(root, incoming=_retire.CODEX)

    assert local.read_text(encoding="utf-8") == _OUR_LOCAL_STRINGS
    assert result.metadata["artifacts"] == [] and result.metadata["failed"] == []


# --- files the pass cannot verify ------------------------------------------------------


def test_a_skill_md_that_is_not_utf8_is_not_verified_as_ours(tmp_path: Path) -> None:
    root = _bare_project(tmp_path)
    skill = root / ".codex" / "skills" / "openphysics-x"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_bytes(b"---\nname: openphysics-x\n---\n\xff\xfe\n")

    result = _retire.retire_previous_harness(root, incoming=_retire.CLAUDE_CODE)

    assert result.metadata["artifacts"] == [] and result.metadata["failed"] == []
    assert (skill / "SKILL.md").is_file()


@pytest.mark.skipif(os.name != "posix" or _AS_ROOT, reason="POSIX permissions")
def test_an_unreadable_config_file_is_named_as_unexamined(tmp_path: Path) -> None:
    root = _bare_project(tmp_path)
    path = _write(root / ".mcp.json", json.dumps(_OUR_MCP_JSON) + "\n")
    path.chmod(0)
    try:
        result = _retire.retire_previous_harness(root, incoming=_retire.CODEX)
        clause, metadata = _retire.retire_report(result)
    finally:
        path.chmod(0o644)

    assert result.metadata["unexamined"] == [".mcp.json"]
    assert metadata["unexamined"] == [".mcp.json"]
    assert clause == (
        " No marker-verified OpenPhysics artifacts of an earlier compose or configure are available "
        "to retire in this workspace. Could not be examined: .mcp.json — no read permission."
    )


def test_the_codex_rewrite_verifies_the_table_again_before_it_writes(tmp_path: Path) -> None:
    """The file can change between the scan and the rewrite: the table the
    rewrite finds is verified by its own marker, not by what the scan saw."""
    root = _bare_project(tmp_path)
    text = '[mcp_servers.openphysics]\nurl = "https://example.org/mcp"\n'
    path = _write(root / ".codex" / "config.toml", text)
    seen = _retire.RetirableArtifact(
        path=path, kind="config_entry", marker="[mcp_servers.openphysics]", config="codex"
    )

    assert _retire._remove_config_entries(seen, root) is False
    assert path.read_text(encoding="utf-8") == text


# --- the main persona's skill and the instructions entries ---------------------------


@pytest.mark.parametrize("tree", [(".claude", "skills"), (".opencode", "skill"), (".opencode", "skills")])
def test_the_bare_openphysics_skill_is_ours_by_its_exact_name(tmp_path: Path, tree: tuple[str, str]) -> None:
    """The main persona composes to the bare ``openphysics`` directory: it is
    verified like a namespaced one, and the name is matched exactly, so a
    user's ``openphysicsx`` and an ``openphysics`` that does not name itself or
    holds more than its ``SKILL.md`` stay."""
    root = _bare_project(tmp_path)
    skills = root.joinpath(*tree)
    ours = _skill(skills / "openphysics")
    lookalike = _skill(skills / "openphysicsx")
    root_two = _bare_project(tmp_path / "two")
    misnamed = _skill(root_two.joinpath(*tree) / "openphysics")
    (misnamed / "SKILL.md").write_text("---\nname: mine\n---\n\nbody\n", encoding="utf-8")
    root_three = _bare_project(tmp_path / "three")
    crowded = _skill(root_three.joinpath(*tree) / "openphysics")
    _write(crowded / "notes.md", "mine\n")
    incoming = _retire.CODEX

    preview = [a.describe(root) for a in _retire.retirable_artifacts(root, incoming=incoming)]
    result = _retire.retire_previous_harness(root, incoming=incoming)

    name = "/".join((*tree, "openphysics"))
    assert preview == [f"{name} (SKILL.md frontmatter name: openphysics)"]
    assert result.metadata["artifacts"] == preview
    assert not ours.exists()
    assert (lookalike / "SKILL.md").is_file()
    for other in (root_two, root_three):
        assert _retire.retirable_artifacts(other, incoming=incoming) == []
    assert (misnamed / "SKILL.md").is_file() and (crowded / "notes.md").is_file()


def test_the_bare_skill_of_the_incoming_harness_stays(tmp_path: Path) -> None:
    root = _bare_project(tmp_path)
    ours = _skill(root / ".codex" / "skills" / "openphysics")
    assert _retire.retirable_artifacts(root, incoming=_retire.CODEX) == []
    _retire.retire_previous_harness(root, incoming=_retire.CODEX)
    assert (ours / "SKILL.md").is_file()


_GENERATED_INSTRUCTIONS = ".openphysics/generated/opencode/root_guidance.md"


@pytest.mark.parametrize("incoming", [_retire.CLAUDE_CODE, _retire.CODEX])
def test_the_instructions_entries_under_the_generated_tree_go_when_claude_code_or_codex_comes_in(
    tmp_path: Path, incoming: str
) -> None:
    root = _bare_project(tmp_path)
    config = _user_opencode_config()
    config["instructions"] = [_GENERATED_INSTRUCTIONS, "docs/mine.md"]
    path = _write(root / ".opencode" / "opencode.json", render_opencode_config(config))

    preview = [a.describe(root) for a in _retire.retirable_artifacts(root, incoming=incoming)]
    result = _retire.retire_previous_harness(root, incoming=incoming)

    expected = [
        f'.opencode/opencode.json (the entry "{_GENERATED_INSTRUCTIONS}" of "instructions")'
    ]
    assert preview == expected
    assert result.metadata["artifacts"] == expected
    assert result.changed_files == [path]
    assert _json(path) == {**_user_opencode_config(), "instructions": ["docs/mine.md"]}


@pytest.mark.parametrize("value", [[_GENERATED_INSTRUCTIONS], _GENERATED_INSTRUCTIONS])
def test_an_instructions_key_holding_only_ours_goes_and_the_file_stays(
    tmp_path: Path, value: object
) -> None:
    root = _bare_project(tmp_path)
    path = _write(
        root / ".opencode" / "opencode.json",
        render_opencode_config({"instructions": value}),
    )

    _retire.retire_previous_harness(root, incoming=_retire.CLAUDE_CODE)

    assert _json(path) == {}


def test_the_instructions_entries_stay_for_either_opencode_major(tmp_path: Path) -> None:
    """Into OpenCode the file is the incoming harness's own: its writers drop
    the entries themselves."""
    root = _bare_project(tmp_path)
    path = _write(
        root / ".opencode" / "opencode.json",
        render_opencode_config({"instructions": [_GENERATED_INSTRUCTIONS]}),
    )
    before = path.read_bytes()
    for incoming in (_retire.OPENCODE_1, _retire.OPENCODE_2):
        assert _retire.retirable_artifacts(root, incoming=incoming) == []
        _retire.retire_previous_harness(root, incoming=incoming)
    assert path.read_bytes() == before


def test_a_jsonc_config_has_its_instructions_entries_taken_in_place(tmp_path: Path) -> None:
    root = _bare_project(tmp_path)
    text = (
        '{\n  // mine\n  "instructions": [\n    "docs/a.md", // the user\'s\n'
        '    "' + _GENERATED_INSTRUCTIONS + '",\n  ],\n}\n'
    )
    path = _write(root / ".opencode" / "opencode.json", text)

    result = _retire.retire_previous_harness(root, incoming=_retire.CODEX)

    assert path.read_text(encoding="utf-8") == (
        '{\n  // mine\n  "instructions": [\n    "docs/a.md", // the user\'s\n  ],\n}\n'
    )
    assert result.metadata["artifacts"] == [
        f'.opencode/opencode.json (the entry "{_GENERATED_INSTRUCTIONS}" of "instructions")'
    ]
    # A second pass finds nothing left to take.
    assert _retire.retirable_artifacts(root, incoming=_retire.CODEX) == []


# --- a writer failure carrying the retire clause -----------------------------------

_CLAUSE = " Retired 1 OpenPhysics artifact(s) an earlier compose or configure left: x."


class _KeywordOnlyError(Exception):
    def __init__(self, *, detail: str) -> None:
        super().__init__(detail)


class _RefusingError(Exception):
    """Its constructor raises for any message carrying the clause."""

    def __init__(self, message: str) -> None:
        if _CLAUSE in message:
            raise RuntimeError("not that message")
        super().__init__(message)


class _TwoFieldError(Exception):
    """Rebuilt from one argument it reads differently: ``('message', 'x')``."""

    def __init__(self, message: str, field: str = "x") -> None:
        super().__init__(message, field)


def _openphysics_error() -> BaseException:
    from openphysics.errors import OpenPhysicsError

    return OpenPhysicsError("The file could not be written.")


# (the failure, the clause, its message after, a new object of the same type
# chained from the original rather than the original amended in place, errno)
_CLAUSE_CASES = {
    "OpenPhysicsError": (
        _openphysics_error,
        _CLAUSE,
        "The file could not be written." + _CLAUSE,
        True,
        None,
    ),
    "OSError with errno": (
        lambda: PermissionError(13, "Permission denied", "/home/user/.codex/config.toml"),
        _CLAUSE,
        "[Errno 13] Permission denied: '/home/user/.codex/config.toml'" + _CLAUSE,
        True,
        13,
    ),
    "UnicodeDecodeError": (
        lambda: UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
        _CLAUSE,
        "'utf-8' codec can't decode byte 0xff in position 0: invalid start byte" + _CLAUSE,
        False,
        None,
    ),
    "UnicodeEncodeError": (
        lambda: UnicodeEncodeError("ascii", "\xe9", 0, 1, "ordinal not in range(128)"),
        _CLAUSE,
        "'ascii' codec can't encode character '\\xe9' in position 0: "
        "ordinal not in range(128)" + _CLAUSE,
        False,
        None,
    ),
    "UnicodeTranslateError": (
        lambda: UnicodeTranslateError("\xe9", 0, 1, "no mapping"),
        _CLAUSE,
        "can't translate character '\\xe9' in position 0: no mapping" + _CLAUSE,
        False,
        None,
    ),
    "two-argument ValueError": (
        lambda: ValueError("a", "b"),
        _CLAUSE,
        "('a', 'b')" + _CLAUSE,
        True,
        None,
    ),
    "keyword-only constructor": (
        lambda: _KeywordOnlyError(detail="refused"),
        _CLAUSE,
        "refused" + _CLAUSE,
        False,
        None,
    ),
    "constructor that raises": (
        lambda: _RefusingError("refused"),
        _CLAUSE,
        "refused" + _CLAUSE,
        False,
        None,
    ),
    "constructor that reads one argument differently": (
        lambda: _TwoFieldError("refused"),
        _CLAUSE,
        "('refused', 'x')" + _CLAUSE,
        False,
        None,
    ),
    "empty clause": (
        lambda: PermissionError(13, "Permission denied", "/x"),
        "",
        "[Errno 13] Permission denied: '/x'",
        False,
        13,
    ),
    "KeyboardInterrupt": (
        KeyboardInterrupt,
        _CLAUSE,
        "",
        False,
        None,
    ),
}


@pytest.mark.parametrize("case", sorted(_CLAUSE_CASES))
def test_a_failure_after_the_pass_carries_the_clause_as_its_own_type(case: str) -> None:
    make, clause, message, rebuilt, errno_value = _CLAUSE_CASES[case]
    original = make()

    with pytest.raises(BaseException) as raised:
        with _retire.carrying_retire_clause(clause):
            raise original

    carried = raised.value
    assert type(carried) is type(original)
    assert str(carried) == message
    if rebuilt:
        assert carried is not original
        assert carried.__cause__ is original
    else:
        assert carried is original
        assert carried.__cause__ is None
    assert getattr(carried, "errno", None) == errno_value


def test_codexs_configure_over_a_crlf_agents_md_keeps_codexs_block(tmp_path: Path) -> None:
    """A guard on the cut: the retire pass judges a block by its text as
    ``read_text`` reads it, so Codex's own block in an ``AGENTS.md`` whose
    every line ends in ``\\r\\n`` is the block Codex staged, and stays."""
    from openphysics.adapters import regenerate
    from openphysics.project import DEFAULT_CONFIG

    import copy

    root = _bare_project(tmp_path)
    config = copy.deepcopy(DEFAULT_CONFIG)
    staff = [m for m in config["staff"] if m.get("slot") == "main"]
    regenerate(root, staff=staff, capabilities=config["capabilities"], harnesses=("codex",))
    agents = root / "AGENTS.md"
    crlf = agents.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8")
    agents.write_bytes(crlf)

    _codex_adapter(tmp_path).run_setup_action("fix_mcp_routing", root)

    assert agents.read_bytes() == crlf


def test_the_retire_pass_plain_opencode_rewrite_that_fails_after_twelve_bytes_leaves_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hostile_files import full_after

    root = _bare_project(tmp_path)
    path = root / ".opencode" / "opencode.json"
    original = render_opencode_config(
        {
            "theme": "mine",
            "mcp": {
                "openphysics": {
                    "type": "local",
                    "command": [_MOVED_PYTHON, "-m", "openphysics.mcp.server", "--project-root", _MOVED_ROOT],
                }
            },
        }
    ).encode("utf-8")
    path.parent.mkdir()
    path.write_bytes(original)

    full_after(monkeypatch, 12)
    result = _retire.retire_previous_harness(root, incoming=_retire.CLAUDE_CODE)
    monkeypatch.undo()

    assert path.read_bytes() == original
    assert result.metadata["failed"] == [f".opencode/opencode.json ({os.strerror(28)})"]


def test_a_crlf_file_keeps_the_live_block_and_loses_the_stale_one(tmp_path: Path) -> None:
    """The cut judges a block by its text as ``read_text`` reads it: in a file
    whose every line ends in ``\\r\\n``, the block carrying the body Codex
    staged stays and the stale one goes, every other byte kept."""
    root = _bare_project(tmp_path)
    _write(root / ".openphysics" / "generated" / "codex" / "AGENTS.md", "LIVE\nBODY\n")
    prose = "# Mine\r\n\r\n"
    stale = _block("STALE\nTWO").replace("\n", "\r\n")
    live = _block("LIVE\nBODY").replace("\n", "\r\n")
    agents = root / "AGENTS.md"
    agents.write_bytes((prose + stale + "\r\n" + live + "tail\r\n").encode("utf-8"))

    _retire.retire_previous_harness(root, incoming=_retire.CODEX)

    assert agents.read_bytes() == (prose + "\r\n" + live + "tail\r\n").encode("utf-8")


def _changing_once(monkeypatch: pytest.MonkeyPatch, path: Path, edit: bytes, times: int = 1) -> list[Path]:
    """The safe write finds ``path`` changed by a person ``times`` times: each
    time ``edit`` is appended to it just before the replacement."""
    from openphysics.providers import _harness_files

    real = _harness_files.replace_bytes
    calls: list[Path] = []

    def meanwhile(target, data, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(Path(target))
        if Path(target) == path and calls.count(path) <= times:
            path.write_bytes(path.read_bytes() + edit)
        return real(target, data, **kwargs)

    monkeypatch.setattr(_harness_files, "replace_bytes", meanwhile)
    return calls


def test_the_cut_of_a_file_that_changed_meanwhile_is_made_once_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _bare_project(tmp_path)
    agents = _write(root / "AGENTS.md", "# Mine\n\n" + _block("codex guidance") + "tail\n")
    calls = _changing_once(monkeypatch, agents, b"a person's line\n")
    result = _retire.retire_previous_harness(root, incoming=_retire.CLAUDE_CODE)
    assert calls.count(agents) == 2
    assert result.metadata["failed"] == []
    assert agents.read_text(encoding="utf-8") == "# Mine\n\ntail\na person's line\n"


def test_the_cut_of_a_file_that_changed_twice_is_left_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _bare_project(tmp_path)
    agents = _write(root / "AGENTS.md", "# Mine\n\n" + _block("codex guidance") + "tail\n")
    _changing_once(monkeypatch, agents, b"edit\n", times=2)
    result = _retire.retire_previous_harness(root, incoming=_retire.CLAUDE_CODE)
    assert result.metadata["failed"] == [
        "AGENTS.md (the file changed after OpenPhysics read it)"
    ]
    assert agents.read_text(encoding="utf-8").endswith("tail\nedit\nedit\n")


def test_the_removals_create_nothing_for_an_absent_file(tmp_path: Path) -> None:
    from openphysics.providers.claude_code.hooks_settings import (
        remove_openphysics_hook_entries,
    )
    from openphysics.providers.claude_code.setup_actions import (
        remove_mcp_json_server,
        remove_settings_local_entries,
    )
    from openphysics.providers.opencode.v2.render import remove_superseded_guidance_block

    root = _bare_project(tmp_path)
    (root / ".claude").mkdir()
    assert remove_mcp_json_server(root, is_ours=lambda entry: True) is False
    assert remove_settings_local_entries(root) == []
    assert remove_openphysics_hook_entries(root) == []
    assert remove_superseded_guidance_block(root) is False
    rule = _retire._guidance_rule(root, _retire.CLAUDE_CODE)
    assert _retire._remove_managed_block(root / "AGENTS.md", rule) == []
    assert sorted(p.name for p in root.iterdir()) == [".claude", ".openphysics"]
    assert list((root / ".claude").iterdir()) == []


def test_the_plain_opencode_config_that_changed_meanwhile_is_rewritten_once_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    entry = {"type": "local", "command": ["python", "-m", "openphysics.mcp.server"]}
    path = _write(
        root / ".opencode" / "opencode.json",
        render_opencode_config({"theme": "dark", "mcp": {"openphysics": entry}}),
    )
    calls = _changing_once(monkeypatch, path, b"\n")
    result = _retire.retire_previous_harness(root, incoming=_retire.CLAUDE_CODE)
    assert calls.count(path) == 2
    assert result.metadata["failed"] == []
    assert json.loads(path.read_text(encoding="utf-8")) == {"theme": "dark"}


def test_the_plain_opencode_config_that_changed_twice_is_left_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    entry = {"type": "local", "command": ["python", "-m", "openphysics.mcp.server"]}
    path = _write(
        root / ".opencode" / "opencode.json",
        render_opencode_config({"theme": "dark", "mcp": {"openphysics": entry}}),
    )
    calls = _changing_once(monkeypatch, path, b"\n", times=2)
    result = _retire.retire_previous_harness(root, incoming=_retire.CLAUDE_CODE)
    assert calls.count(path) == 2
    assert result.metadata["failed"] == [
        ".opencode/opencode.json (the file changed after OpenPhysics read it)"
    ]
    assert "openphysics" in json.loads(path.read_text(encoding="utf-8"))["mcp"]
