"""User-global Codex config edits (project-root markers) and the
per-project MCP routing writer.

``project_root_markers`` lets Codex resolve the OpenPhysics project root when a
subdirectory is opened as the workspace; it must live in the user-global
``~/.codex/config.toml`` (project config is excluded when reading markers,
source map §1/§7) and must never overwrite or empty a user's existing set.
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

from openphysics.project import ProjectPaths
from openphysics.providers.codex import CodexAdapter
from openphysics.providers.codex_global_config import ensure_project_root_markers
from openphysics.providers.codex_paths import (
    project_codex_config_path,
    resolve_codex_paths,
)


def _config_text(codex_home: Path) -> str:
    return resolve_codex_paths(codex_home=codex_home).config_path.read_text(encoding="utf-8")


def test_marker_written_to_empty_home_at_top_level(tmp_path: Path) -> None:
    cfg, _ = ensure_project_root_markers(codex_home=tmp_path)
    parsed = tomllib.loads(cfg.read_text(encoding="utf-8"))
    assert parsed["project_root_markers"] == [".git", ".openphysics"]
    # Root-table key must precede any table header — it is the first line.
    assert cfg.read_text(encoding="utf-8").splitlines()[0].startswith("project_root_markers")


def test_marker_is_idempotent(tmp_path: Path) -> None:
    _, wrote_first = ensure_project_root_markers(codex_home=tmp_path)
    text_first = _config_text(tmp_path)
    _, wrote_second = ensure_project_root_markers(codex_home=tmp_path)
    assert (wrote_first, wrote_second) == (True, False)
    assert _config_text(tmp_path) == text_first


def test_marker_unions_into_existing_and_preserves_other_content(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        'project_root_markers = [".hg"]\n\n[some.table]\nx = 1\n', encoding="utf-8"
    )
    ensure_project_root_markers(codex_home=tmp_path)
    parsed = tomllib.loads(config_path.read_text(encoding="utf-8"))
    # User's marker is preserved; required markers are appended (never overwritten).
    assert parsed["project_root_markers"] == [".hg", ".git", ".openphysics"]
    assert parsed["some"]["table"]["x"] == 1


def test_marker_no_rewrite_when_already_satisfied(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        'project_root_markers = [".openphysics", ".git", ".svn"]\n', encoding="utf-8"
    )
    before = config_path.read_text(encoding="utf-8")
    ensure_project_root_markers(codex_home=tmp_path)
    # Both required markers already present → byte-for-byte no-op (no reordering).
    assert config_path.read_text(encoding="utf-8") == before


def test_marker_leaves_unparseable_config_untouched(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    garbled = "this is = = not valid toml [[[\n"
    config_path.write_text(garbled, encoding="utf-8")
    ensure_project_root_markers(codex_home=tmp_path)
    assert config_path.read_text(encoding="utf-8") == garbled


def test_project_mcp_entry_is_idempotent(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    adapter = CodexAdapter(codex_home=tmp_path / "home")
    path_first, hash_first = adapter._write_project_mcp_entry(project)
    text_first = path_first.read_text(encoding="utf-8")
    path_second, hash_second = adapter._write_project_mcp_entry(project)
    assert path_first == project_codex_config_path(project)
    assert hash_first == hash_second
    assert path_second.read_text(encoding="utf-8") == text_first
    entry = tomllib.loads(text_first)["mcp_servers"]["openphysics"]
    assert entry["args"][-1] == str(project.resolve())


def test_project_mcp_entry_preserves_foreign_tables(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    cfg = project_codex_config_path(project)
    cfg.parent.mkdir(parents=True)
    cfg.write_text('[mcp_servers.other]\ncommand = "x"\n', encoding="utf-8")
    adapter = CodexAdapter(codex_home=tmp_path / "home")
    adapter._write_project_mcp_entry(project)
    parsed = tomllib.loads(cfg.read_text(encoding="utf-8"))
    # A user's own MCP server entry survives the managed openphysics write.
    assert parsed["mcp_servers"]["other"]["command"] == "x"
    assert "openphysics" in parsed["mcp_servers"]


def _set_auto_whitelist(project: Path, value: bool) -> None:
    """Persist the project-scope ``integration.auto_whitelist_tools`` override
    (highest cascade layer, so it wins over install-default / user-global)."""
    paths = ProjectPaths(project)
    paths.config_path.parent.mkdir(parents=True, exist_ok=True)
    paths.config_path.write_text(
        json.dumps({"integration": {"auto_whitelist_tools": value}}),
        encoding="utf-8",
    )


def test_project_mcp_entry_pre_approves_tools_when_auto_whitelist_enabled(
    tmp_path: Path,
) -> None:
    # Codex mirror of the Claude Code per-project allow rule: with the consent on,
    # the project [mcp_servers.openphysics] entry carries an auto-approve mode so
    # the agent is not prompted per MCP tool call.
    project = tmp_path / "proj"
    project.mkdir()
    _set_auto_whitelist(project, True)
    adapter = CodexAdapter(codex_home=tmp_path / "home")
    path, _ = adapter._write_project_mcp_entry(project)
    entry = tomllib.loads(path.read_text(encoding="utf-8"))["mcp_servers"]["openphysics"]
    assert entry["default_tools_approval_mode"] == "approve"


def test_project_mcp_entry_omits_approval_when_auto_whitelist_declined(
    tmp_path: Path,
) -> None:
    # Consent declined: the transport entry is still written (OpenPhysics stays
    # reachable), but with no auto-approve mode, so tool calls follow the session
    # approval policy.
    project = tmp_path / "proj"
    project.mkdir()
    _set_auto_whitelist(project, False)
    adapter = CodexAdapter(codex_home=tmp_path / "home")
    path, _ = adapter._write_project_mcp_entry(project)
    parsed = tomllib.loads(path.read_text(encoding="utf-8"))
    assert "openphysics" in parsed["mcp_servers"]
    assert "default_tools_approval_mode" not in parsed["mcp_servers"]["openphysics"]
