"""The compose's stale sweeps where a stale entry is a link.

A stale ``openphysics-*`` skill entry, and an agent file, that is itself a
link is removed as the link it is, dangling or not, and nothing in what it
leads to is listed or removed; a stale skill directory inside a linked skills
directory is removed as in a real one.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from harness_projects import HARNESSES, Project
from hostile_files import needs_posix

pytestmark = needs_posix

_SKILLS = {
    "claude_code": ".claude/skills",
    "codex": ".codex/skills",
    "opencode1": ".opencode/skill",
    "opencode2": ".opencode/skill",
}
_AGENTS = {
    "claude_code": (".claude/agents", ".md"),
    "codex": (".codex/agents", ".toml"),
    "opencode1": (".opencode/agent", ".md"),
    "opencode2": (".opencode/agent", ".md"),
}


@pytest.fixture(params=sorted(HARNESSES))
def project(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    project = Project(tmp_path, monkeypatch, HARNESSES[request.param])
    assert project.render().diagnostics == []
    return project


def _shared_skill(directory: Path) -> Path:
    """Another project's copy of a skill, with a file of the user's beside it."""
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: {directory.name}\ndescription: shared.\n---\n\nbody\n", encoding="utf-8"
    )
    (directory / "user-note.txt").write_text("mine\n", encoding="utf-8")
    return directory


def test_a_stale_skill_entry_that_is_a_link_is_unlinked_and_its_target_kept(
    project: Project,
) -> None:
    skills = project.root / _SKILLS[project.harness.name]
    shared = _shared_skill(project.base / "elsewhere" / "openphysics-stale")
    (skills / "openphysics-stale").symlink_to(shared)
    (skills / "openphysics-dangling").symlink_to(project.base / "nothing")

    assert project.render().diagnostics == []

    assert not os.path.lexists(skills / "openphysics-stale")
    assert not os.path.lexists(skills / "openphysics-dangling")
    assert sorted(entry.name for entry in shared.iterdir()) == ["SKILL.md", "user-note.txt"]


def test_a_stale_agent_file_that_is_a_link_is_unlinked_and_its_target_kept(
    project: Project,
) -> None:
    directory, suffix = _AGENTS[project.harness.name]
    agents = project.root / directory
    target = project.base / "elsewhere" / f"openphysics-stale{suffix}"
    target.parent.mkdir(parents=True)
    target.write_text("kept\n", encoding="utf-8")
    (agents / f"openphysics-stale{suffix}").symlink_to(target)
    (agents / f"openphysics-dangling{suffix}").symlink_to(project.base / "nothing")

    assert project.render().diagnostics == []

    assert not os.path.lexists(agents / f"openphysics-stale{suffix}")
    assert not os.path.lexists(agents / f"openphysics-dangling{suffix}")
    assert target.read_text(encoding="utf-8") == "kept\n"


def test_a_stale_skill_inside_a_linked_skills_directory_is_removed(project: Project) -> None:
    skills = project.root / _SKILLS[project.harness.name]
    elsewhere = project.base / "shared-skills"
    skills.rename(elsewhere)
    skills.symlink_to(elsewhere)
    stale = elsewhere / "openphysics-stale"
    stale.mkdir()
    (stale / "SKILL.md").write_text("---\nname: openphysics-stale\n---\n", encoding="utf-8")
    current = sorted(entry.name for entry in elsewhere.iterdir() if entry != stale)

    assert project.render().diagnostics == []

    assert skills.is_symlink()
    assert not stale.exists()
    assert sorted(entry.name for entry in elsewhere.iterdir()) == current


def _without_the_bare_stem(project: Project) -> None:
    """The project's composition with the bare ``openphysics`` stem taken out
    of the main bundle, so that an entry of that name is stale."""
    import dataclasses

    composition = project.composition[project.harness.harness]
    bundles = tuple(
        dataclasses.replace(
            bundle,
            main_skill_stems=tuple(
                (stem, text) for stem, text in bundle.main_skill_stems if stem != "openphysics"
            ),
        )
        if getattr(bundle, "main_skill_stems", ())
        else bundle
        for bundle in composition.bundles
    )
    project.composition = {
        **project.composition,
        project.harness.harness: dataclasses.replace(composition, bundles=bundles),
    }


def test_a_stale_bare_openphysics_entry_that_is_a_link_is_unlinked(project: Project) -> None:
    skills = project.root / _SKILLS[project.harness.name]
    shutil.rmtree(skills / "openphysics")
    _without_the_bare_stem(project)
    assert project.render().diagnostics == []
    assert not os.path.lexists(skills / "openphysics")
    shared = _shared_skill(project.base / "elsewhere" / "openphysics")
    (skills / "openphysics").symlink_to(shared)

    assert project.render().diagnostics == []

    assert not os.path.lexists(skills / "openphysics")
    assert sorted(entry.name for entry in shared.iterdir()) == ["SKILL.md", "user-note.txt"]


def test_a_current_skill_that_leads_to_a_stale_named_sibling_keeps_it(project: Project) -> None:
    """The current entry made a link to a stale-named directory beside it: the
    compose writes through the link and its sweep keeps what the link leads
    to, after a compose and after a second."""
    skills = project.root / _SKILLS[project.harness.name]
    current = next(
        entry for entry in sorted(skills.iterdir()) if entry.name.startswith("openphysics-")
    )
    sibling = skills / "openphysics-zzold"
    current.rename(sibling)
    current.symlink_to(sibling.name)

    for _ in range(2):
        assert project.render().diagnostics == []
        assert current.is_symlink()
        assert (current / "SKILL.md").is_file()
        assert (sibling / "SKILL.md").is_file()


def test_a_current_agent_file_that_leads_to_a_stale_named_sibling_keeps_it(
    project: Project,
) -> None:
    directory, suffix = _AGENTS[project.harness.name]
    agents = project.root / directory
    current = next(
        entry
        for entry in sorted(agents.iterdir())
        if entry.name.startswith("openphysics-") and entry.name.endswith(suffix)
    )
    sibling = agents / f"openphysics-zzold{suffix}"
    current.rename(sibling)
    current.symlink_to(sibling.name)

    for _ in range(2):
        assert project.render().diagnostics == []
        assert current.is_symlink()
        assert current.is_file()
        assert sibling.is_file()


def test_a_stale_agent_name_hard_linked_to_a_current_file_is_removed(project: Project) -> None:
    """A file hard-linked under two names is two entries: the stale name goes,
    and the current file stands."""
    directory, suffix = _AGENTS[project.harness.name]
    agents = project.root / directory
    current = next(
        entry
        for entry in sorted(agents.iterdir())
        if entry.name.startswith("openphysics-") and entry.name.endswith(suffix)
    )
    stale = agents / f"openphysics-oldname{suffix}"
    os.link(current, stale)

    assert project.render().diagnostics == []

    assert not os.path.lexists(stale)
    assert current.is_file() and not current.is_symlink()
