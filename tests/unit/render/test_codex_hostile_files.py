"""The Codex adapter over harness files that are no regular file, are over
the harness-file module's bound, or sit in a directory that cannot be searched.

A named pipe and a link to `/dev/zero` at the root guidance file, the staging
copy, the project and global config, a skill file and an agent file, through
the compose (the regeneration, with its idempotence check), the readiness pass,
'Fix MCP Routing' and the attention derivation's reads: each returns and
answers as for a file it cannot read or write. A root guidance file the system
refuses to read is not an absent one: its prose is kept. A link loop, at
which nothing can be reached, is an absent file. A `manual` target fails no
harness, whatever stands at its destination.
"""

from __future__ import annotations

import copy
import errno
import os
from pathlib import Path
from typing import Any

import pytest

from hostile_files import (
    HOSTILE,
    ROOT,
    fifo,
    link_into,
    locked,
    loop,
    needs_posix,
    needs_unsearchable,
    over_bound,
    returns_within,
    still_standing,
)
from openphysics.adapters import generate as gen
from openphysics.errors import OpenPhysicsError
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.codex import CodexAdapter
from openphysics.providers.root_guidance import (
    MANAGED_GUIDANCE_FOOTER,
    MANAGED_GUIDANCE_HEADER,
    read_previous_staged_body,
)

needs_unwritable = pytest.mark.skipif(
    os.name != "posix" or ROOT, reason="needs a file the user cannot read or write"
)


@pytest.fixture(scope="module")
def composition() -> dict[str, Any]:
    config = copy.deepcopy(DEFAULT_CONFIG)
    return gen._compose_for_harnesses(
        staff=config["staff"],
        capabilities=config["capabilities"],
        harnesses=("codex",),
        compose_state=None,
    )


class _Project:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        base = tmp_path.resolve()
        self.root = base / "project"
        (self.root / ".openphysics").mkdir(parents=True)
        self.home = base / "codex-home"
        self.home.mkdir()
        monkeypatch.setenv("CODEX_HOME", str(self.home))
        self.adapter = CodexAdapter(codex_home=self.home)

    def render(self, composition: dict[str, Any]) -> gen.HarnessAdapterResult:
        result = returns_within(
            30,
            lambda: gen._render_compositions(
                self.root, harnesses=("codex",), compositions=composition
            ),
        )
        return result.per_harness["codex"]

    def rows(self) -> dict[str, Any]:
        checks = returns_within(10, lambda: self.adapter.readiness_checks(self.root))
        return {row.id: row for row in checks}

    def action(self) -> Any:
        def run() -> Any:
            try:
                return self.adapter.run_setup_action("fix_mcp_routing", self.root)
            except OpenPhysicsError as exc:
                return exc

        return returns_within(10, run)

    def attention_reads(self) -> None:
        returns_within(
            10,
            lambda: (
                self.adapter.pre_call_hook_registered(),
                self.adapter.hooks_trust_state(),
                self.adapter.hook_firing_surface(self.root),
                self.adapter.attention_config_paths(self.root),
            ),
        )


def _targets(per: gen.HarnessAdapterResult) -> dict[str, Any]:
    return {target.target_id: target for target in per.targets}


def _skill_and_agent(project: _Project, composition: dict[str, Any]) -> tuple[Path, Path]:
    """One skill file and one agent file a clean compose writes."""
    per = project.render(composition)
    assert not per.diagnostics, per.diagnostics
    skill = next(iter(sorted((project.root / ".codex" / "skills").glob("openphysics-*/SKILL.md"))))
    agent = next(iter(sorted((project.root / ".codex" / "agents").glob("openphysics-*.toml"))))
    return skill, agent


@needs_posix
@pytest.mark.parametrize("kind", ["fifo", "over_bound"])
def test_a_root_guidance_file_that_cannot_be_read_degrades_its_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, composition: dict[str, Any], kind: str
) -> None:
    project = _Project(tmp_path, monkeypatch)
    agents_md = HOSTILE[kind](project.root / "AGENTS.md")
    per = project.render(composition)
    # The regeneration reports no failed harness.
    assert per.diagnostics == []
    target = _targets(per)["codex.root_guidance"]
    assert target.write_policy == "manual"
    reason = "not a regular file" if kind == "fifo" else "larger than 16 MiB"
    assert target.compatibility_notes[0] == (
        f"{agents_md} could not be written ({reason}), so the managed guidance "
        "block is not installed."
    )
    rows = project.rows()
    assert rows["root_guidance"].status == "warning"
    assert "is not installed" in rows["root_guidance"].message
    project.action()
    project.attention_reads()
    assert still_standing(agents_md, kind)


@needs_posix
def test_the_idempotence_check_passes_over_a_root_guidance_file_that_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _Project(tmp_path, monkeypatch)
    fifo(project.root / "AGENTS.md")
    config = copy.deepcopy(DEFAULT_CONFIG)
    staff = [m for m in config["staff"] if m.get("slot") == "main"]
    returns_within(
        60,
        lambda: gen.check_idempotent(
            project.root, staff=staff, capabilities=config["capabilities"], harnesses=("codex",)
        ),
    )


@needs_posix
@pytest.mark.parametrize("kind", ["fifo", "fifo_link", "zero_link"])
def test_a_staging_copy_that_is_no_regular_file_fails_the_render_and_is_read_as_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, composition: dict[str, Any], kind: str
) -> None:
    project = _Project(tmp_path, monkeypatch)
    staging = HOSTILE[kind](project.root / ".openphysics" / "generated" / "codex" / "AGENTS.md")
    per = project.render(composition)
    # The staging copy's write raises the OSError of a file it cannot write.
    assert per.diagnostics and "not a regular file" in per.diagnostics[0]
    # Read as absent: no body the last compose staged, and no staleness for
    # the row to compare an installed block against.
    assert returns_within(5, lambda: read_previous_staged_body(staging)) is None
    (project.root / "AGENTS.md").write_text(
        f"{MANAGED_GUIDANCE_HEADER}\nan installed body\n{MANAGED_GUIDANCE_FOOTER}\n",
        encoding="utf-8",
    )
    rows = project.rows()
    assert rows["root_guidance"].status == "ready"
    project.action()
    assert still_standing(staging, kind)


@needs_posix
@pytest.mark.parametrize("kind", ["fifo", "fifo_link", "zero_link"])
@pytest.mark.parametrize("which", ["skill", "agent"])
def test_a_skill_or_agent_file_that_is_no_regular_file_fails_the_render(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    composition: dict[str, Any],
    kind: str,
    which: str,
) -> None:
    project = _Project(tmp_path, monkeypatch)
    skill, agent = _skill_and_agent(project, composition)
    path = skill if which == "skill" else agent
    path.unlink()
    HOSTILE[kind](path)
    per = project.render(composition)
    assert per.diagnostics and "not a regular file" in per.diagnostics[0]
    rows = project.rows()
    assert rows["skill_discovery"].status in {"ready", "warning"}
    assert rows["custom_agents"].status in {"ready", "warning"}
    assert still_standing(path, kind)


@needs_posix
@pytest.mark.parametrize("kind", ["fifo", "zero_link", "over_bound"])
@pytest.mark.parametrize("which", ["project", "global"])
def test_a_config_that_cannot_be_read_is_refused_as_unreadable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    composition: dict[str, Any],
    kind: str,
    which: str,
) -> None:
    project = _Project(tmp_path, monkeypatch)
    path = (
        project.root / ".codex" / "config.toml" if which == "project" else project.home / "config.toml"
    )
    HOSTILE[kind](path)
    per = project.render(composition)
    rows = project.rows()
    outcome = project.action()
    project.attention_reads()
    assert still_standing(path, kind)
    if kind == "over_bound":
        return
    reason = f"{path} could not be read (not a regular file)"
    if which == "project":
        target = _targets(per)["codex.project_mcp_routing"]
        assert target.write_policy == "manual"
        assert any(reason in note for note in target.compatibility_notes)
        assert rows["mcp_routing"].message.startswith(f"Codex MCP routing could not be read: {reason}")
        assert isinstance(outcome, OpenPhysicsError) and reason in str(outcome)
    else:
        assert reason in rows["project_root_markers"].message


@needs_unsearchable
def test_a_codex_directory_that_cannot_be_searched_answers_every_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _Project(tmp_path, monkeypatch)
    (project.root / ".codex" / "skills").mkdir(parents=True)
    with locked(project.root / ".codex"):
        rows = project.rows()
        retired = returns_within(
            10,
            lambda: __import__(
                "openphysics.providers._retire", fromlist=["x"]
            ).retire_previous_harness(project.root, incoming="claude_code"),
        )
    codex_dir = project.root / ".codex"
    assert rows["skill_discovery"].status == "unknown"
    assert rows["skill_discovery"].message == (
        f"{codex_dir / 'skills'} could not be inspected (Permission denied)."
    )
    assert rows["custom_agents"].status == "unknown"
    assert rows["custom_agents"].message == (
        f"{codex_dir / 'agents'} could not be inspected (Permission denied)."
    )
    assert {"mcp_routing", "root_guidance", "hooks_registration"} <= set(rows)
    assert retired.metadata["unexamined"]


@needs_unsearchable
def test_a_root_guidance_and_config_link_into_a_directory_that_cannot_be_searched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, composition: dict[str, Any]
) -> None:
    project = _Project(tmp_path, monkeypatch)
    elsewhere = tmp_path / "elsewhere"
    link_into(project.root / "AGENTS.md", elsewhere / "a")
    link_into(project.root / "AGENTS.override.md", elsewhere / "b")
    link_into(project.root / ".codex" / "config.toml", elsewhere / "c")
    with locked(elsewhere):
        per = project.render(composition)
        rows = project.rows()
        outcome = project.action()
    targets = _targets(per)
    assert targets["codex.root_guidance"].write_policy == "manual"
    assert targets["codex.project_mcp_routing"].write_policy == "manual"
    assert rows["root_guidance"].status == "warning"
    assert rows["mcp_routing"].status == "blocking"
    # 'Fix MCP Routing' fails with its refusals, as for a config it cannot read.
    assert isinstance(outcome, OpenPhysicsError)


@needs_unsearchable
def test_an_override_that_cannot_be_inspected_is_said_so(tmp_path: Path, monkeypatch) -> None:
    project = _Project(tmp_path, monkeypatch)
    (project.root / "AGENTS.md").write_text(
        "<!-- openphysics: managed guidance (do not edit this block) -->\nbody\n"
        "<!-- openphysics: end managed guidance -->\n",
        encoding="utf-8",
    )
    override = link_into(project.root / "AGENTS.override.md", tmp_path / "elsewhere")
    with locked(tmp_path / "elsewhere"):
        row = project.rows()["root_guidance"]
    assert row.status == "unknown"
    assert row.message == f"{override} could not be inspected (Permission denied)."


def test_a_root_guidance_file_over_the_bound_reports_no_failed_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, composition: dict[str, Any]
) -> None:
    project = _Project(tmp_path, monkeypatch)
    over_bound(project.root / "AGENTS.md")
    per = project.render(composition)
    assert per.diagnostics == []
    assert _targets(per)["codex.root_guidance"].write_policy == "manual"


@needs_unsearchable
def test_the_compose_and_the_action_at_a_codex_directory_that_cannot_be_searched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, composition: dict[str, Any]
) -> None:
    project = _Project(tmp_path, monkeypatch)
    (project.root / ".codex").mkdir()
    with locked(project.root / ".codex"):
        per = project.render(composition)
        outcome = project.action()
    # The skill and agent writes raise the OSError of their own writes, and
    # the regeneration reports the harness as failed; the action fails with
    # its refusals.
    assert per.diagnostics and "Permission denied" in per.diagnostics[0]
    assert isinstance(outcome, OpenPhysicsError)


def _not_written(path: Path, reason: str) -> str:
    return (
        f"{path} could not be written ({reason}), so the managed guidance block "
        "is not installed."
    )


@needs_unwritable
@pytest.mark.parametrize("mode", [0o200, 0o444], ids=["unreadable", "read_only"])
def test_a_root_guidance_file_that_cannot_be_read_or_written_keeps_its_prose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, composition: dict[str, Any], mode: int
) -> None:
    project = _Project(tmp_path, monkeypatch)
    agents_md = project.root / "AGENTS.md"
    agents_md.write_bytes(b"# my own prose\n")
    agents_md.chmod(mode)
    try:
        per = project.render(composition)
    finally:
        agents_md.chmod(0o644)
    assert per.diagnostics == []
    target = _targets(per)["codex.root_guidance"]
    assert target.write_policy == "manual"
    assert target.compatibility_notes[0] == _not_written(agents_md, "Permission denied")
    assert agents_md.read_bytes() == b"# my own prose\n"


def _make(path: Path, kind: str) -> Path:
    if kind == "unreadable":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# mine\n", encoding="utf-8")
        path.chmod(0)
    elif kind == "loop":
        loop(path)
    elif kind == "directory":
        path.mkdir(parents=True)
    else:
        HOSTILE["fifo"](path)
    return path


@needs_unsearchable
@pytest.mark.parametrize("kind", ["unreadable", "loop", "directory", "fifo"])
@pytest.mark.parametrize(
    ("name", "target_id"),
    [("AGENTS.md", "codex.root_guidance"), (".codex/config.toml", "codex.project_mcp_routing")],
)
def test_a_manual_target_over_a_file_it_cannot_write_fails_no_harness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    composition: dict[str, Any],
    kind: str,
    name: str,
    target_id: str,
) -> None:
    project = _Project(tmp_path, monkeypatch)
    path = _make(project.root / name, kind)
    config = copy.deepcopy(DEFAULT_CONFIG)
    staff = [m for m in config["staff"] if m.get("slot") == "main"]
    try:
        per = project.render(composition)
        returns_within(
            60,
            lambda: gen.check_idempotent(
                project.root, staff=staff, capabilities=config["capabilities"], harnesses=("codex",)
            ),
        )
    finally:
        if kind == "unreadable":
            path.chmod(0o644)
    assert per.diagnostics == []
    assert _targets(per)[target_id].write_policy == "manual"
    assert str(path) not in per.written_files


# --- a link loop is an absent file -------------------------------------------


@needs_posix
def test_an_override_that_is_a_loop_shadows_nothing(tmp_path: Path, monkeypatch) -> None:
    project = _Project(tmp_path, monkeypatch)
    (project.root / "AGENTS.md").write_text(
        f"{MANAGED_GUIDANCE_HEADER}\nbody\n{MANAGED_GUIDANCE_FOOTER}\n", encoding="utf-8"
    )
    override = loop(project.root / "AGENTS.override.md")
    row = project.rows()["root_guidance"]
    assert row.status == "ready"
    assert override.is_symlink()


@needs_posix
def test_a_root_guidance_file_that_is_a_loop_is_nothing_there_and_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, composition: dict[str, Any]
) -> None:
    project = _Project(tmp_path, monkeypatch)
    agents_md = loop(project.root / "AGENTS.md")
    per = project.render(composition)
    rows = project.rows()
    project.action()
    project.attention_reads()
    assert per.diagnostics == []
    target = _targets(per)["codex.root_guidance"]
    assert target.write_policy == "manual"
    # The read finds nothing there, and the write through the loop fails.
    assert target.compatibility_notes[0] == _not_written(agents_md, os.strerror(errno.ELOOP))
    assert rows["root_guidance"].status == "warning"
    assert agents_md.is_symlink()
