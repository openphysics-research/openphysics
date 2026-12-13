"""'Fix MCP Routing' through ``POST /provider/setup-action`` when the Codex
TOML editor refuses an edit.

The action asks the editor for the project entry before the retire pass: a
project file it refuses stops the pass and both steps on the entry. The
markers and the hooks are written in every case. A refused edit is kept and
the action goes on; once the hooks are written the refusals are raised as one
error, which the route answers with 400: each refusal's message, a full stop
and its remedy, a repeated one left out, then the retire clause. The
readiness report is dropped either way, so ``GET /readiness`` answers from the
files as they now stand.
"""

from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.providers.codex import CodexAdapter
from openphysics.providers.codex_hooks_settings import hooks_edit
from openphysics.providers import codex_toml
from openphysics.service import BackendService

_AS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0
_ACTION = {"action_id": "codex.fix_mcp_routing"}


class _Route:
    def __init__(self, project_root: Path, tmp_path: Path) -> None:
        self.service = BackendService(project_root)
        # Initialized under the default provider: its artifacts are what the
        # retire pass of the Codex action takes.
        self.service.initialize_project()
        self.root = self.service.paths.root.resolve()
        self.home = (tmp_path / "codex-home-route").resolve()
        self.home.mkdir()
        self.global_config = self.home / "config.toml"
        self.project_config = self.root / ".codex" / "config.toml"
        self.service._provider = CodexAdapter(codex_home=self.home)
        self.service.invalidate_readiness_report()
        self.client = TestClient(create_app(service=self.service))

    def run(self):
        return self.client.post("/provider/setup-action", json=_ACTION)

    def rows(self) -> dict[str, dict]:
        response = self.client.get("/readiness")
        assert response.status_code == 200, response.text
        return {row["id"]: row for row in response.json()["checks"]}

    def entry(self, root: Path) -> str:
        return (
            "[mcp_servers.openphysics]\n"
            f'command = "{sys.executable}"\n'
            f'args = ["-m", "openphysics.mcp.server", "--project-root", "{root}"]\n'
        )


@pytest.fixture
def route(project_root: Path, tmp_path: Path) -> _Route:
    return _Route(project_root, tmp_path)


def _claude_artifact(route: _Route) -> Path:
    """A Claude Code agent file of OpenPhysics's, which the retire pass of the
    Codex action takes."""
    path = route.root / ".claude" / "agents" / "openphysics-a.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\nname: openphysics-a\n---\n", encoding="utf-8")
    return path


def test_a_project_config_the_editor_refuses_stops_the_pass_and_the_entry_steps(
    route: _Route,
) -> None:
    route.project_config.parent.mkdir(parents=True, exist_ok=True)
    route.project_config.write_text("[mcp_servers.openphysics\n", encoding="utf-8")
    route.global_config.write_text(route.entry(route.root), encoding="utf-8")
    claude = _claude_artifact(route)
    assert route.rows()["hooks_registration"]["status"] == "blocking"

    response = route.run()

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail.startswith(f"{route.project_config} is not valid TOML (")
    assert detail.endswith(
        f"). Repair {route.project_config} (or move it aside), then run 'Fix MCP Routing'."
    )
    assert "Retired" not in detail
    # Nothing retired, neither entry touched; the markers and hooks written.
    assert claude.is_file()
    assert route.project_config.read_text(encoding="utf-8") == "[mcp_servers.openphysics\n"
    parsed = tomllib.loads(route.global_config.read_text(encoding="utf-8"))
    assert parsed["mcp_servers"]["openphysics"]["args"][-1] == str(route.root)
    assert parsed["project_root_markers"] == [".git", ".openphysics"]
    assert codex_toml.can_apply(route.global_config, hooks_edit()) is None
    assert route.global_config.read_text(encoding="utf-8").startswith(
        'project_root_markers = [".git", ".openphysics"]\n' + route.entry(route.root)
    )

    rows = route.rows()
    assert rows["hooks_registration"]["status"] == "ready"
    assert rows["project_root_markers"]["status"] == "ready"
    assert rows["mcp_routing"]["message"].startswith(
        f"Codex MCP routing could not be read: {route.project_config} is not valid TOML"
    )


def test_a_global_file_that_refuses_only_the_entrys_removal(route: _Route) -> None:
    shared = (
        'mcp_servers = { openphysics = { command = "python", args = ["-m", '
        '"openphysics.mcp.server", "--project-root", "/elsewhere"] }, '
        'other = { command = "node" } }\n'
    )
    route.global_config.write_text(shared, encoding="utf-8")
    claude = _claude_artifact(route)
    assert route.rows()["hooks_registration"]["status"] == "blocking"

    response = route.run()

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail.startswith(
        f"{route.global_config} holds the mcp_servers.openphysics entry inside a value it "
        "shares with other entries. OpenPhysics could not update its own entries in "
        f"{route.global_config}. Remove the mcp_servers.openphysics entry. Then start a "
        "new Codex session. Retired "
    )
    assert not claude.exists()
    project = tomllib.loads(route.project_config.read_text(encoding="utf-8"))
    assert project["mcp_servers"]["openphysics"]["args"][-1] == str(route.root)
    assert route.global_config.read_text(encoding="utf-8").startswith(
        'project_root_markers = [".git", ".openphysics"]\n' + shared
    )
    assert codex_toml.can_apply(route.global_config, hooks_edit()) is None

    rows = route.rows()
    assert rows["hooks_registration"]["status"] == "ready"
    assert rows["mcp_routing"]["status"] == "ready"


def test_a_global_file_that_is_not_valid_toml_is_one_refusal_not_two(
    route: _Route,
) -> None:
    route.global_config.write_text("[hooks\n", encoding="utf-8")

    response = route.run()

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail.count("is not valid TOML") == 1
    assert detail.startswith(f"{route.global_config} is not valid TOML (")
    assert f"). Repair {route.global_config}, then run 'Fix MCP Routing'. Retired " in detail
    assert route.global_config.read_text(encoding="utf-8") == "[hooks\n"
    assert route.project_config.is_file()
    rows = route.rows()
    # The project entry now serves; the hook rows read the global file.
    assert rows["mcp_routing"]["status"] == "ready"
    assert rows["hooks_registration"]["status"] == "blocking"
    assert f"{route.global_config} is not valid TOML" in rows["hooks_registration"]["message"]
    assert rows["hooks_registration"]["remedy"] == (
        f"Repair {route.global_config}, then run 'Fix MCP Routing'."
    )


@pytest.mark.skipif(os.name != "posix" or _AS_ROOT, reason="POSIX permissions")
def test_a_read_only_global_file_gives_both_refusals_with_their_hand_edits(
    route: _Route,
) -> None:
    route.global_config.write_text("# mine\n", encoding="utf-8")
    route.global_config.chmod(0o444)
    try:
        markers = codex_toml.can_apply(
            route.global_config,
            codex_toml.bind(codex_toml.set_project_root_markers, [".git", ".openphysics"]),
        )
        hooks = codex_toml.can_apply(route.global_config, hooks_edit())
        response = route.run()
        rows = route.rows()
    finally:
        route.global_config.chmod(0o644)

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert markers is not None and hooks is not None
    assert detail.startswith(
        f"{route.global_config} is not writable. OpenPhysics could not update its own "
        f"entries in {route.global_config}. {markers.hand_edit} Then start a new Codex "
        f"session. {route.global_config} is not writable. OpenPhysics could not update "
        f"its own entries in {route.global_config}.\n{hooks.hand_edit}\nThen start a new "
        "Codex session. Retired "
    )
    assert route.global_config.read_text(encoding="utf-8") == "# mine\n"
    assert rows["hooks_registration"]["status"] == "blocking"
    assert rows["hooks_registration"]["setup_action_id"] is None
    assert rows["mcp_routing"]["status"] == "ready"


def test_changed_files_names_only_what_the_action_wrote(route: _Route) -> None:
    first = route.run()
    assert first.status_code == 200, first.text
    first_changed = first.json()["changed_files"]
    assert str(route.project_config) in first_changed
    assert first_changed.count(str(route.global_config)) == 1

    second = route.run()
    assert second.status_code == 200, second.text
    assert second.json()["changed_files"] == []


class _ApplySpy:
    """``codex_toml.apply`` recorded, refusing at the write for one path."""

    def __init__(self, monkeypatch, refuse: Path | None = None) -> None:
        self.calls: list[Path] = []
        self._real = codex_toml.apply
        self._refuse = refuse
        monkeypatch.setattr(codex_toml, "apply", self)

    def __call__(self, path, operation):
        self.calls.append(Path(path))
        if self._refuse is not None and Path(path) == self._refuse:
            raise codex_toml.CodexTomlRefused(
                f"{path} could not be replaced: [Errno 16] Device or resource busy",
                reason="not_replaced",
                path=Path(path),
                hand_edit="Replace the mcp_servers.openphysics entry with: …",
            )
        return self._real(path, operation)


def test_a_project_write_refused_at_the_write_leaves_the_global_entry(
    route: _Route, monkeypatch
) -> None:
    """The dry run passes and the write itself is refused: the global entry,
    removable only because the project entry overrides it, stays."""
    stale = route.entry(Path("/elsewhere"))
    route.global_config.write_text(stale, encoding="utf-8")
    spy = _ApplySpy(monkeypatch, refuse=route.project_config)

    response = route.run()

    assert response.status_code == 400
    assert response.json()["detail"].startswith(
        f"{route.project_config} could not be replaced: [Errno 16] Device or resource busy. "
        f"OpenPhysics could not update its own entries in {route.project_config}. "
    )
    assert route.project_config in spy.calls
    assert route.global_config.read_text(encoding="utf-8").startswith(
        'project_root_markers = [".git", ".openphysics"]\n' + stale
    )
    parsed = tomllib.loads(route.global_config.read_text(encoding="utf-8"))
    assert parsed["mcp_servers"]["openphysics"]["args"][-1] == "/elsewhere"


def test_the_project_entry_is_written_before_the_global_entry_goes(
    route: _Route, monkeypatch
) -> None:
    route.global_config.write_text(route.entry(Path("/elsewhere")), encoding="utf-8")
    spy = _ApplySpy(monkeypatch)

    response = route.run()

    assert response.status_code == 200, response.text
    assert spy.calls[:2] == [route.project_config, route.global_config]
    assert "mcp_servers" not in tomllib.loads(route.global_config.read_text(encoding="utf-8"))


def test_a_refused_action_drops_the_attention_cache(route: _Route) -> None:
    route.global_config.write_text("hooks = 5\n", encoding="utf-8")
    route.service._attention_cache = {"key": "stale", "items": []}

    response = route.run()

    assert response.status_code == 400
    assert route.service._attention_cache is None
