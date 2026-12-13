"""The OpenCode adapter, on both majors, over harness files that are no regular
file, are over the harness-file module's bound, or sit in a directory that
cannot be searched.

A named pipe and a link to `/dev/zero` at the root guidance file, the staging
copy, the project config and its `.jsonc` sibling, a skill file and an agent
file, through the compose (the regeneration, with its idempotence check), the
readiness pass, Configure and the attention derivation's reads: each returns
and answers as for a file it cannot read or write. A root guidance file the
system refuses to read is not an absent one: its prose is kept. A path that
cannot be inspected is a file there that cannot be read; a link loop, at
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
from openphysics.providers.opencode import OpenCodeAdapter, probe
from openphysics.providers.opencode import config as opencode_config
from openphysics.providers.opencode.render import root_guidance_target
from openphysics.providers.opencode.v2.render import remove_superseded_guidance_block
from openphysics.providers.root_guidance import (
    MANAGED_GUIDANCE_FOOTER,
    MANAGED_GUIDANCE_HEADER,
    read_previous_staged_body,
)

needs_unwritable = pytest.mark.skipif(
    os.name != "posix" or ROOT, reason="needs a file the user cannot read or write"
)

_VERSIONS = {1: (1, 18, 26), 2: (2, 1, 2)}


def _staff() -> tuple[list[dict], dict]:
    config = copy.deepcopy(DEFAULT_CONFIG)
    return [m for m in config["staff"] if m.get("slot") == "main"], config["capabilities"]


class _Project:
    def __init__(self, tmp_path: Path, major: int) -> None:
        probe.seed_version_memo(None, _VERSIONS[major])
        self.major = major
        self.root = tmp_path.resolve() / "project"
        (self.root / ".openphysics").mkdir(parents=True)
        self.adapter = OpenCodeAdapter()
        staff, capabilities = _staff()
        self.composition = gen._compose_for_harnesses(
            staff=staff,
            capabilities=capabilities,
            harnesses=("opencode",),
            compose_state=None,
            project_root=self.root,
        )

    def render(self) -> gen.HarnessAdapterResult:
        result = returns_within(
            30,
            lambda: gen._render_compositions(
                self.root, harnesses=("opencode",), compositions=self.composition
            ),
        )
        return result.per_harness["opencode"]

    def rows(self) -> dict[str, Any]:
        checks = returns_within(10, lambda: self.adapter.readiness_checks(self.root))
        return {row.id: row for row in checks}

    def action(self) -> Any:
        def run() -> Any:
            try:
                return self.adapter.run_setup_action("configure", self.root)
            except OpenPhysicsError as exc:
                return exc

        return returns_within(10, run)

    def attention_reads(self) -> None:
        returns_within(
            10,
            lambda: (
                self.adapter.hook_firing_surface(self.root),
                self.adapter.attention_config_paths(self.root),
            ),
        )


def _targets(per: gen.HarnessAdapterResult) -> dict[str, Any]:
    return {target.target_id: target for target in per.targets}


@needs_posix
@pytest.mark.parametrize("major", [1, 2])
@pytest.mark.parametrize("kind", ["fifo", "over_bound"])
def test_a_root_guidance_file_that_cannot_be_read_degrades_its_target(
    tmp_path: Path, major: int, kind: str
) -> None:
    project = _Project(tmp_path, major)
    agents_md = HOSTILE[kind](project.root / "AGENTS.md")
    per = project.render()
    # The regeneration reports no failed harness.
    assert per.diagnostics == []
    target = _targets(per)["opencode.root_guidance"]
    assert target.write_policy == "manual"
    reason = "not a regular file" if kind == "fifo" else "larger than 16 MiB"
    assert target.compatibility_notes[0] == (
        f"{agents_md} could not be written ({reason}), so the managed guidance "
        "block is not installed."
    )
    rows = project.rows()
    assert rows["opencode_root_guidance"].status == "warning"
    project.action()
    project.attention_reads()
    assert still_standing(agents_md, kind)


@needs_posix
@pytest.mark.parametrize("major", [1, 2])
def test_the_idempotence_check_passes_over_a_root_guidance_file_that_cannot_be_read(
    tmp_path: Path, major: int
) -> None:
    project = _Project(tmp_path, major)
    HOSTILE["fifo"](project.root / "AGENTS.md")
    staff, capabilities = _staff()
    returns_within(
        60,
        lambda: gen.check_idempotent(
            project.root, staff=staff, capabilities=capabilities, harnesses=("opencode",)
        ),
    )


@needs_posix
@pytest.mark.parametrize("major", [1, 2])
@pytest.mark.parametrize("kind", ["fifo", "fifo_link", "zero_link"])
def test_a_staging_copy_that_is_no_regular_file_fails_the_render_and_is_read_as_absent(
    tmp_path: Path, major: int, kind: str
) -> None:
    project = _Project(tmp_path, major)
    staging = HOSTILE[kind](
        project.root / ".openphysics" / "generated" / "opencode" / "root_guidance.md"
    )
    per = project.render()
    # The staging copy's write raises the OSError of a file it cannot write.
    assert per.diagnostics and "not a regular file" in per.diagnostics[0]
    # Read as absent: no body the last compose staged, and the row says of an
    # installed block what it says where no staging copy is there.
    assert returns_within(5, lambda: read_previous_staged_body(staging)) is None
    (project.root / "AGENTS.md").write_text(
        f"{MANAGED_GUIDANCE_HEADER}\nan installed body\n{MANAGED_GUIDANCE_FOOTER}\n",
        encoding="utf-8",
    )
    row = project.rows()["opencode_root_guidance"]
    assert row.status == "unknown"
    assert row.message == (
        f"A guidance block is installed in AGENTS.md, but {staging} is not there, "
        "so nothing here can say whether the block matches this composition."
    )
    project.action()
    assert still_standing(staging, kind)


@needs_posix
@pytest.mark.parametrize("major", [1, 2])
@pytest.mark.parametrize("kind", ["fifo", "fifo_link", "zero_link"])
@pytest.mark.parametrize("which", ["skill", "agent"])
def test_a_skill_or_agent_file_that_is_no_regular_file_fails_the_render(
    tmp_path: Path, major: int, kind: str, which: str
) -> None:
    project = _Project(tmp_path, major)
    assert project.render().diagnostics == []
    directory = project.root / ".opencode" / ("skill" if which == "skill" else "agent")
    pattern = "*/SKILL.md" if which == "skill" else "openphysics-*.md"
    path = next(iter(sorted(directory.glob(pattern))))
    path.unlink()
    HOSTILE[kind](path)
    per = project.render()
    assert per.diagnostics and "not a regular file" in per.diagnostics[0]
    project.rows()
    assert still_standing(path, kind)


@needs_posix
@pytest.mark.parametrize("major", [1, 2])
@pytest.mark.parametrize("kind", ["fifo", "zero_link", "over_bound"])
def test_a_project_config_that_cannot_be_read_is_left_and_said_so(
    tmp_path: Path, major: int, kind: str
) -> None:
    project = _Project(tmp_path, major)
    config = HOSTILE[kind](project.root / ".opencode" / "opencode.json")
    per = project.render()
    rows = project.rows()
    outcome = project.action()
    project.attention_reads()
    reason = "not a regular file" if kind != "over_bound" else "larger than 16 MiB"
    sentence = f"{config} could not be read: {reason}"
    target = _targets(per)["opencode.project_config"]
    assert target.write_policy == "manual"
    assert target.compatibility_notes[0].startswith(sentence)
    assert any(sentence in row.message for row in rows.values())
    # Configure refuses it.
    assert outcome.message.startswith("OpenCode configuration was left untouched: ")
    assert still_standing(config, kind)


@needs_posix
@pytest.mark.parametrize("major", [1, 2])
@pytest.mark.parametrize("kind", ["fifo", "zero_link"])
def test_a_jsonc_sibling_that_is_no_regular_file_is_not_read(
    tmp_path: Path, major: int, kind: str
) -> None:
    project = _Project(tmp_path, major)
    sibling = HOSTILE[kind](project.root / ".opencode" / "opencode.jsonc")
    project.render()
    project.rows()
    project.action()
    assert still_standing(sibling, kind)


@pytest.mark.parametrize("major", [1, 2])
def test_a_root_guidance_file_over_the_bound_reports_no_failed_harness(
    tmp_path: Path, major: int
) -> None:
    project = _Project(tmp_path, major)
    over_bound(project.root / "AGENTS.md")
    per = project.render()
    assert per.diagnostics == []
    assert _targets(per)["opencode.root_guidance"].write_policy == "manual"


@needs_unsearchable
@pytest.mark.parametrize("major", [1, 2])
def test_a_root_guidance_and_config_link_into_a_directory_that_cannot_be_searched(
    tmp_path: Path, major: int
) -> None:
    project = _Project(tmp_path, major)
    elsewhere = tmp_path / "elsewhere"
    link_into(project.root / "AGENTS.md", elsewhere / "a")
    link_into(project.root / ".opencode" / "opencode.json", elsewhere / "b")
    with locked(elsewhere):
        per = project.render()
        rows = project.rows()
        outcome = project.action()
    targets = _targets(per)
    # The root guidance link is written through, and the write is refused.
    assert targets["opencode.root_guidance"].write_policy == "manual"
    assert targets["opencode.root_guidance"].compatibility_notes[0] == (
        f"{project.root / 'AGENTS.md'} could not be written (Permission denied), so the "
        "managed guidance block is not installed."
    )
    assert targets["opencode.project_config"].write_policy == "manual"
    assert rows["opencode_root_guidance"].status == "warning"
    # Configure answers with its refusal, as for a config it cannot read.
    assert outcome.message.startswith("OpenCode configuration was left untouched: ")


@needs_unsearchable
@pytest.mark.parametrize("major", [1, 2])
def test_an_opencode_directory_that_cannot_be_searched_answers_every_row(
    tmp_path: Path, major: int
) -> None:
    project = _Project(tmp_path, major)
    (project.root / ".opencode" / "skill").mkdir(parents=True)
    with locked(project.root / ".opencode"):
        rows = project.rows()
        project.attention_reads()
    assert "opencode_root_guidance" in rows
    assert any("could not be read" in row.message for row in rows.values())


@needs_unsearchable
@pytest.mark.parametrize("major", [1, 2])
def test_the_compose_and_configure_at_an_opencode_directory_that_cannot_be_searched(
    tmp_path: Path, major: int
) -> None:
    project = _Project(tmp_path, major)
    (project.root / ".opencode").mkdir()
    with locked(project.root / ".opencode"):
        per = project.render()
        outcome = project.action()
    # The writes raise the OSError of their own writes, and the regeneration
    # reports the harness as failed; Configure answers with its refusal.
    assert per.diagnostics and "Permission denied" in per.diagnostics[0]
    assert outcome.message.startswith("OpenCode configuration was left untouched: ")


def _not_written(path: Path, reason: str) -> str:
    return (
        f"{path} could not be written ({reason}), so the managed guidance block "
        "is not installed."
    )


@needs_unwritable
@pytest.mark.parametrize("major", [1, 2])
@pytest.mark.parametrize("mode", [0o200, 0o444], ids=["unreadable", "read_only"])
def test_a_root_guidance_file_that_cannot_be_read_or_written_keeps_its_prose(
    tmp_path: Path, major: int, mode: int
) -> None:
    project = _Project(tmp_path, major)
    agents_md = project.root / "AGENTS.md"
    agents_md.write_bytes(b"# my own prose\n")
    agents_md.chmod(mode)
    try:
        per = project.render()
    finally:
        agents_md.chmod(0o644)
    assert per.diagnostics == []
    target = _targets(per)["opencode.root_guidance"]
    assert target.write_policy == "manual"
    assert target.compatibility_notes[0] == _not_written(agents_md, "Permission denied")
    assert agents_md.read_bytes() == b"# my own prose\n"


@needs_unwritable
@pytest.mark.parametrize("major", [1, 2])
def test_a_project_config_the_system_refuses_to_read_is_said_so_with_its_error(
    tmp_path: Path, major: int
) -> None:
    project = _Project(tmp_path, major)
    config = project.root / ".opencode" / "opencode.json"
    config.parent.mkdir()
    config.write_text("{}\n", encoding="utf-8")
    config.chmod(0)
    try:
        per = project.render()
        rows = project.rows()
    finally:
        config.chmod(0o644)
    sentence = f"{config} could not be read: [Errno 13] Permission denied: '{config}'"
    target = _targets(per)["opencode.project_config"]
    assert target.write_policy == "manual"
    assert target.compatibility_notes[0].startswith(sentence)
    assert any(row.message.startswith(sentence) for row in rows.values())
    assert per.diagnostics == []


def _sibling_row(path: Path, problem: str) -> str:
    return (
        f"{path} exists but could not be read ({problem}), so whether it redefines "
        "a key the adapter wrote is unverified. It merges after opencode.json, so "
        "its scalars win."
    )


@needs_unwritable
@pytest.mark.parametrize("major", [1, 2])
def test_a_jsonc_sibling_the_system_refuses_to_read_has_its_row(
    tmp_path: Path, major: int
) -> None:
    project = _Project(tmp_path, major)
    sibling = project.root / ".opencode" / "opencode.jsonc"
    sibling.parent.mkdir()
    sibling.write_text("{}\n", encoding="utf-8")
    sibling.chmod(0)
    try:
        row = project.rows()["opencode_config_jsonc"]
    finally:
        sibling.chmod(0o644)
    assert row.status == "unknown"
    assert row.message == _sibling_row(sibling, f"[Errno 13] Permission denied: '{sibling}'")


@needs_unsearchable
@pytest.mark.parametrize("major", [1, 2])
def test_a_jsonc_sibling_that_cannot_be_inspected_is_a_file_that_cannot_be_read(
    tmp_path: Path, major: int
) -> None:
    project = _Project(tmp_path, major)
    sibling = link_into(project.root / ".opencode" / "opencode.jsonc", tmp_path / "elsewhere")
    with locked(tmp_path / "elsewhere"):
        read = opencode_config.read_jsonc_sibling(sibling)
        row = project.rows()["opencode_config_jsonc"]
    problem = f"[Errno 13] Permission denied: '{sibling}'"
    assert read.present is True and read.problem == problem
    assert row.status == "unknown"
    assert row.message == _sibling_row(sibling, problem)


@needs_unsearchable
@pytest.mark.parametrize("major", [1, 2])
def test_a_project_config_that_cannot_be_inspected_raises_its_error_to_its_callers(
    tmp_path: Path, major: int
) -> None:
    project = _Project(tmp_path, major)
    config = link_into(project.root / ".opencode" / "opencode.json", tmp_path / "elsewhere")
    with locked(tmp_path / "elsewhere"):
        with pytest.raises(PermissionError):
            opencode_config.read_opencode_config_source(config)
        per = project.render()
        rows = project.rows()
    target = _targets(per)["opencode.project_config"]
    assert target.write_policy == "manual"
    assert target.compatibility_notes[0].startswith(
        f"[Errno 13] Permission denied: '{config}' "
    )
    assert per.diagnostics == []
    # The configuration row names the path the write cannot resolve; no row
    # reads the file as one without a plugin entry.
    assert rows["opencode_config"].status == "blocking"
    assert "opencode_plugin" not in rows


@needs_unsearchable
def test_a_root_guidance_candidate_that_cannot_be_inspected_is_the_target(
    tmp_path: Path,
) -> None:
    project = _Project(tmp_path, 1)
    agents_md = link_into(project.root / "AGENTS.md", tmp_path / "elsewhere")
    (project.root / "CLAUDE.md").write_text("# mine\n", encoding="utf-8")
    with locked(tmp_path / "elsewhere"):
        assert root_guidance_target(project.root) == agents_md
        per = project.render()
    target = _targets(per)["opencode.root_guidance"]
    assert target.destination == str(agents_md)
    assert target.write_policy == "manual"
    assert (project.root / "CLAUDE.md").read_text(encoding="utf-8") == "# mine\n"


@needs_unwritable
def test_a_superseded_block_whose_removal_cannot_be_written_is_not_removed(
    tmp_path: Path,
) -> None:
    claude_md = tmp_path / "CLAUDE.md"
    text = f"# mine\n{MANAGED_GUIDANCE_HEADER}\nold canon\n{MANAGED_GUIDANCE_FOOTER}\n"
    claude_md.write_text(text, encoding="utf-8")
    claude_md.chmod(0o444)
    try:
        assert remove_superseded_guidance_block(tmp_path) is False
    finally:
        claude_md.chmod(0o644)
    assert claude_md.read_text(encoding="utf-8") == text


def _make(path: Path, kind: str) -> Path:
    if kind == "unreadable":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n", encoding="utf-8")
        path.chmod(0)
    elif kind == "loop":
        loop(path)
    elif kind == "directory":
        path.mkdir(parents=True)
    else:
        HOSTILE["fifo"](path)
    return path


@needs_unsearchable
@pytest.mark.parametrize("major", [1, 2])
@pytest.mark.parametrize("kind", ["unreadable", "loop", "directory", "fifo"])
@pytest.mark.parametrize(
    ("name", "target_id"),
    [("AGENTS.md", "opencode.root_guidance"), (".opencode/opencode.json", "opencode.project_config")],
)
def test_a_manual_target_over_a_file_it_cannot_write_fails_no_harness(
    tmp_path: Path, major: int, kind: str, name: str, target_id: str
) -> None:
    project = _Project(tmp_path, major)
    path = _make(project.root / name, kind)
    staff, capabilities = _staff()
    try:
        per = project.render()
        returns_within(
            60,
            lambda: gen.check_idempotent(
                project.root, staff=staff, capabilities=capabilities, harnesses=("opencode",)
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
@pytest.mark.parametrize("major", [1, 2])
def test_a_project_config_that_is_a_loop_is_an_absent_config(tmp_path: Path, major: int) -> None:
    project = _Project(tmp_path, major)
    config = loop(project.root / ".opencode" / "opencode.json")
    assert opencode_config.read_opencode_config_source(config).data == {}
    per = project.render()
    rows = project.rows()
    outcome = project.action()
    project.attention_reads()
    # The write through the loop fails as the system fails it.
    target = _targets(per)["opencode.project_config"]
    assert target.write_policy == "manual"
    assert target.compatibility_notes[0].startswith(
        f"[Errno {errno.ELOOP}] {os.strerror(errno.ELOOP)}: '{config}' "
    )
    assert per.diagnostics == []
    # The plugin row reads the config as one without a plugin entry.
    assert rows["opencode_plugin"].status == "blocking"
    assert outcome.message.startswith("OpenCode configuration was left untouched: ")
    assert config.is_symlink()


@needs_posix
@pytest.mark.parametrize("major", [1, 2])
def test_a_jsonc_sibling_that_is_a_loop_is_not_there(tmp_path: Path, major: int) -> None:
    project = _Project(tmp_path, major)
    sibling = loop(project.root / ".opencode" / "opencode.jsonc")
    assert opencode_config.read_jsonc_sibling(sibling).present is False
    project.render()
    rows = project.rows()
    assert "opencode_config_jsonc" not in rows
    assert "opencode_unreadable_paths" not in rows
    assert sibling.is_symlink()


@needs_posix
def test_an_agents_md_that_is_a_loop_is_passed_over_for_claude_md(tmp_path: Path) -> None:
    """OpenCode 1 reads the first of AGENTS.md and CLAUDE.md it finds: the
    block goes into CLAUDE.md, and Configure's retire pass keeps it."""
    project = _Project(tmp_path, 1)
    agents_md = loop(project.root / "AGENTS.md")
    claude_md = project.root / "CLAUDE.md"
    claude_md.write_text("# mine\n", encoding="utf-8")
    assert root_guidance_target(project.root) == claude_md
    per = project.render()
    target = _targets(per)["opencode.root_guidance"]
    assert (target.destination, target.write_policy) == (str(claude_md), "merge")
    installed = claude_md.read_text(encoding="utf-8")
    assert installed.startswith("# mine\n") and MANAGED_GUIDANCE_HEADER in installed
    project.action()
    assert claude_md.read_text(encoding="utf-8") == installed
    assert agents_md.is_symlink()


@needs_posix
def test_a_claude_md_that_is_a_loop_is_passed_over_and_agents_md_created(
    tmp_path: Path,
) -> None:
    project = _Project(tmp_path, 1)
    claude_md = loop(project.root / "CLAUDE.md")
    agents_md = project.root / "AGENTS.md"
    assert root_guidance_target(project.root) == agents_md
    per = project.render()
    target = _targets(per)["opencode.root_guidance"]
    assert (target.destination, target.write_policy) == (str(agents_md), "merge")
    assert MANAGED_GUIDANCE_HEADER in agents_md.read_text(encoding="utf-8")
    assert claude_md.is_symlink()


@needs_posix
def test_a_root_guidance_file_that_is_a_loop_cannot_be_written_on_opencode_2(
    tmp_path: Path,
) -> None:
    project = _Project(tmp_path, 2)
    agents_md = loop(project.root / "AGENTS.md")
    per = project.render()
    staff, capabilities = _staff()
    returns_within(
        60,
        lambda: gen.check_idempotent(
            project.root, staff=staff, capabilities=capabilities, harnesses=("opencode",)
        ),
    )
    rows = project.rows()
    project.action()
    assert per.diagnostics == []
    target = _targets(per)["opencode.root_guidance"]
    assert target.write_policy == "manual"
    # The read finds nothing there, and the write through the loop fails.
    assert target.compatibility_notes[0] == (
        f"{agents_md} could not be written ({os.strerror(errno.ELOOP)}), so the managed "
        "guidance block is not installed."
    )
    assert rows["opencode_root_guidance"].status == "warning"
    assert agents_md.is_symlink()
