"""The retire pass over harness files that are no regular file, are over the
harness-file module's bound, or sit in a directory that cannot be searched.

Through `retire_previous_harness` and `retirable_artifacts`, for each incoming
harness: the pass returns, raises nothing, takes nothing such a file holds,
leaves it where it stands, and names as unexamined only a path it had no
permission to read. A link loop, at which nothing can be reached, is an absent
file: nothing is taken through it, nothing is named, and the link is left.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hostile_files import (
    HOSTILE,
    link_into,
    locked,
    loop,
    needs_posix,
    needs_unsearchable,
    over_bound,
    returns_within,
    still_standing,
)
from openphysics.providers import _retire

_ALL = (_retire.CLAUDE_CODE, _retire.CODEX, _retire.OPENCODE_1, _retire.OPENCODE_2)

#: The root guidance files and the two staging copies.
_GUIDANCE = (
    "AGENTS.md",
    "CLAUDE.md",
    ".openphysics/generated/codex/AGENTS.md",
    ".openphysics/generated/opencode/root_guidance.md",
)

#: The project config files the pass reads.
_CONFIGS = (
    ".mcp.json",
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".opencode/opencode.json",
    ".codex/config.toml",
)

#: One skill file and one agent file of each harness.
_SKILLS_AND_AGENTS = (
    ".claude/skills/openphysics-git/SKILL.md",
    ".codex/skills/openphysics-git/SKILL.md",
    ".opencode/skill/openphysics-git/SKILL.md",
    ".claude/agents/openphysics-analyst.md",
    ".opencode/agent/openphysics-analyst.md",
)


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    return root


def _retire_within(root: Path, incoming: str):
    result = returns_within(
        10, lambda: _retire.retire_previous_harness(root, incoming=incoming)
    )
    artifacts = returns_within(
        10, lambda: _retire.retirable_artifacts(root, incoming=incoming)
    )
    return result, artifacts


@needs_posix
@pytest.mark.parametrize("incoming", _ALL)
@pytest.mark.parametrize("kind", sorted(HOSTILE))
def test_root_guidance_and_staging_copies_that_are_no_readable_file_retire_nothing(
    tmp_path: Path, incoming: str, kind: str
) -> None:
    root = _project(tmp_path)
    for name in _GUIDANCE:
        HOSTILE[kind](root / name)
    result, artifacts = _retire_within(root, incoming)
    assert result.metadata["artifacts"] == []
    assert result.metadata["failed"] == []
    assert result.metadata["unexamined"] == []
    assert artifacts == []
    for name in _GUIDANCE:
        assert still_standing(root / name, kind), name


@needs_posix
@pytest.mark.parametrize("incoming", _ALL)
@pytest.mark.parametrize("kind", sorted(HOSTILE))
def test_config_skill_and_agent_files_that_are_no_readable_file_retire_nothing(
    tmp_path: Path, incoming: str, kind: str
) -> None:
    root = _project(tmp_path)
    for name in (*_CONFIGS, *_SKILLS_AND_AGENTS):
        HOSTILE[kind](root / name)
    result, artifacts = _retire_within(root, incoming)
    taken = []
    if kind == "over_bound" and not incoming.startswith("opencode"):
        # An OpenCode agent file is ours by its stem alone, as it is for a
        # file of any size, and is taken unread.
        taken = [".opencode/agent/openphysics-analyst.md (file stem: openphysics-analyst)"]
    assert result.metadata["artifacts"] == taken
    assert result.metadata["unexamined"] == []
    assert [artifact.path for artifact in artifacts] == []
    for name in (*_CONFIGS, *_SKILLS_AND_AGENTS):
        if taken and name == ".opencode/agent/openphysics-analyst.md":
            continue
        assert still_standing(root / name, kind), name


@pytest.mark.parametrize("incoming", _ALL)
def test_a_staging_copy_and_root_guidance_over_the_bound_are_not_named_unreadable(
    tmp_path: Path, incoming: str
) -> None:
    root = _project(tmp_path)
    for name in _GUIDANCE:
        over_bound(root / name)
    result, artifacts = _retire_within(root, incoming)
    assert artifacts == []
    assert result.metadata["unexamined"] == []
    assert "no read permission" not in result.message


@needs_unsearchable
@pytest.mark.parametrize("incoming", _ALL)
def test_a_root_guidance_and_config_link_into_a_directory_that_cannot_be_searched(
    tmp_path: Path, incoming: str
) -> None:
    root = _project(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    names = ("AGENTS.md", "CLAUDE.md", *_CONFIGS)
    for index, name in enumerate(names):
        link_into(root / name, elsewhere / str(index))
    with locked(elsewhere):
        result, artifacts = _retire_within(root, incoming)
    assert result.metadata["artifacts"] == []
    assert artifacts == []
    # What could not be read is named, and nothing raised.
    assert result.metadata["unexamined"]
    assert "no read permission" in result.message


@needs_unsearchable
@pytest.mark.parametrize("incoming", _ALL)
@pytest.mark.parametrize("directory", [".claude", ".codex", ".opencode"])
def test_a_harness_directory_that_cannot_be_searched(
    tmp_path: Path, incoming: str, directory: str
) -> None:
    root = _project(tmp_path)
    (root / directory / "skills").mkdir(parents=True)
    with locked(root / directory):
        result, _artifacts = _retire_within(root, incoming)
    assert result.metadata["artifacts"] == []
    owner = {".claude": "claude_code", ".codex": "codex", ".opencode": "opencode"}[directory]
    if _retire._harness(incoming) != owner:  # type: ignore[arg-type]
        # Another harness's directory is scanned, and named as unexamined.
        assert result.metadata["unexamined"]


@needs_posix
@pytest.mark.parametrize("incoming", _ALL)
def test_a_skill_entry_that_is_a_loop_is_no_artifact_and_is_left(
    tmp_path: Path, incoming: str
) -> None:
    root = _project(tmp_path)
    entries = (
        ".claude/skills/openphysics-git",
        ".codex/skills/openphysics-git",
        ".opencode/skill/openphysics-git",
    )
    for name in entries:
        loop(root / name)
    result, artifacts = _retire_within(root, incoming)
    assert result.metadata["artifacts"] == []
    assert result.metadata["failed"] == []
    assert result.metadata["unexamined"] == []
    assert artifacts == []
    for name in entries:
        assert (root / name).is_symlink(), name
