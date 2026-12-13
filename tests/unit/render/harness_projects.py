"""A project for one harness, composed, read and configured as the
daemon does, for the tests of what the adapters do through a link.

`Harness` names a harness's root guidance file, its root guidance row and its
configure action; `Project` renders the composition, reads the rows and runs
the action, each under a timeout of its own.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from hostile_files import returns_within
from openphysics.adapters import generate as gen
from openphysics.errors import OpenPhysicsError
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.claude_code.setup_actions import has_openphysics_import
from openphysics.providers.root_guidance import extract_managed_guidance

_VERSIONS = {"opencode1": (1, 18, 26), "opencode2": (2, 1, 2)}


@dataclass(frozen=True)
class Harness:
    name: str
    #: The adapter's harness name in the regeneration.
    harness: str
    #: The root guidance file the harness writes.
    own_file: str
    #: The root guidance file the harness does not write.
    other_file: str
    row_id: str
    action_id: str

    @property
    def target_id(self) -> str:
        return f"{self.harness}.root_guidance"

    def installed(self, text: str) -> bool:
        if self.harness == "claude_code":
            return has_openphysics_import(text)
        return extract_managed_guidance(text) is not None

    def not_written(self, path: Path, reason: str) -> str:
        region = (
            "the OpenPhysics import line"
            if self.harness == "claude_code"
            else "the managed guidance block"
        )
        return f"{path} could not be written ({reason}), so {region} is not installed."


HARNESSES = {
    "claude_code": Harness(
        "claude_code", "claude_code", "CLAUDE.md", "AGENTS.md", "root_guidance", "create_mcp_config"
    ),
    "codex": Harness("codex", "codex", "AGENTS.md", "CLAUDE.md", "root_guidance", "fix_mcp_routing"),
    "opencode1": Harness(
        "opencode1", "opencode", "AGENTS.md", "CLAUDE.md", "opencode_root_guidance", "configure"
    ),
    "opencode2": Harness(
        "opencode2", "opencode", "AGENTS.md", "CLAUDE.md", "opencode_root_guidance", "configure"
    ),
}


class Project:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: Harness) -> None:
        self.harness = harness
        base = tmp_path.resolve()
        self.base = base
        self.root = base / "project"
        (self.root / ".openphysics").mkdir(parents=True)
        home = base / "home"
        home.mkdir()
        monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))
        if harness.name in _VERSIONS:
            from openphysics.providers.opencode import probe

            probe.seed_version_memo(None, _VERSIONS[harness.name])
        if harness.harness == "claude_code":
            from openphysics.providers.claude_code import ClaudeCodeAdapter

            self.adapter: Any = ClaudeCodeAdapter(claude_home=home / ".claude")
        elif harness.harness == "codex":
            from openphysics.providers.codex import CodexAdapter

            (home / ".codex").mkdir()
            self.adapter = CodexAdapter(codex_home=home / ".codex")
        else:
            from openphysics.providers.opencode import OpenCodeAdapter

            self.adapter = OpenCodeAdapter()
        config = copy.deepcopy(DEFAULT_CONFIG)
        self.composition = gen._compose_for_harnesses(
            staff=config["staff"],
            capabilities=config["capabilities"],
            harnesses=(harness.harness,),
            compose_state=None,
            project_root=self.root,
        )

    @property
    def own(self) -> Path:
        return self.root / self.harness.own_file

    @property
    def other(self) -> Path:
        return self.root / self.harness.other_file

    def render(self) -> gen.HarnessAdapterResult:
        result = returns_within(
            30,
            lambda: gen._render_compositions(
                self.root, harnesses=(self.harness.harness,), compositions=self.composition
            ),
        )
        return result.per_harness[self.harness.harness]

    def target(self, per: gen.HarnessAdapterResult) -> Any:
        return next(
            (target for target in per.targets if target.target_id == self.harness.target_id),
            None,
        )

    def rows(self) -> dict[str, Any]:
        checks = returns_within(10, lambda: self.adapter.readiness_checks(self.root))
        return {check.id: check for check in checks}

    def row(self) -> Any:
        return self.rows()[self.harness.row_id]

    def action(self) -> Any:
        def run() -> Any:
            try:
                return self.adapter.run_setup_action(self.harness.action_id, self.root)
            except OpenPhysicsError as exc:
                return exc

        return returns_within(30, run)

    def written(self, per: gen.HarnessAdapterResult) -> bool:
        """Whether the compose wrote the root guidance region: a ``merge``
        target, or for Claude Code, which emits a target only for a write it
        could not make, none."""
        target = self.target(per)
        if self.harness.harness == "claude_code":
            return target is None
        return target is not None and target.write_policy == "merge"


__all__ = ["HARNESSES", "Harness", "Project"]
