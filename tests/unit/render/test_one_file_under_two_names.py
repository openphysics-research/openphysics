"""A file or directory reached under two names is one, on every harness.

Where ``AGENTS.md`` and ``CLAUDE.md`` are one file — a link either way, or a
hard link — the active harness's region stands after a compose, after two and
after its configure action, and no row says that one name shadows the other.
Where one harness's skill directory is a link to another's, the incoming
harness's skills stand after its configure action, the configure action names
no failure, and the OpenCode rows count one directory once. A copy that is
another directory still collides, as it does today.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from harness_projects import HARNESSES, Project
from hostile_files import needs_posix
from openphysics.providers.opencode.v2.readiness import COLLISION_ID
from openphysics.providers.root_guidance import MANAGED_GUIDANCE_FOOTER, MANAGED_GUIDANCE_HEADER

pytestmark = needs_posix

_SHADOWED = "opencode_coexistence_shadowed_claude_md"


def _skill(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: {directory.name}\ndescription: a skill.\n---\n\nbody\n",
        encoding="utf-8",
    )
    return directory


def _one_file(root: Path, how: str) -> Path:
    """``AGENTS.md`` and ``CLAUDE.md`` as one file holding the user's prose."""
    agents, claude = root / "AGENTS.md", root / "CLAUDE.md"
    real = claude if how in ("agents_link", "hard_link") else agents
    real.write_text("# my own rules\n\nAlways cite.\n", encoding="utf-8")
    if how == "agents_link":
        agents.symlink_to("CLAUDE.md")
    elif how == "claude_link":
        claude.symlink_to("AGENTS.md")
    else:
        os.link(claude, agents)
    return real


def _collisions(rows: dict[str, Any]) -> list[str]:
    return sorted(
        row_id
        for row_id in rows
        if row_id == COLLISION_ID or row_id.startswith(f"{COLLISION_ID}:")
    )


@pytest.fixture(params=sorted(HARNESSES))
def project(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    return Project(tmp_path, monkeypatch, HARNESSES[request.param])


# --- one root guidance file under two names ----------------------------------------


@pytest.mark.parametrize("how", ["agents_link", "claude_link", "hard_link"])
def test_the_region_stands_through_two_composes_and_the_configure_action(
    project: Project, how: str
) -> None:
    real = _one_file(project.root, how)

    for _ in range(2):
        per = project.render()
        assert per.diagnostics == []
        assert project.written(per)
        assert project.harness.installed(real.read_text(encoding="utf-8"))
    outcome = project.action()

    assert not isinstance(outcome, BaseException), outcome
    retire_failed = outcome.metadata.get("retire_failed", [])
    assert retire_failed == []
    text = real.read_text(encoding="utf-8")
    assert text.startswith("# my own rules\n\nAlways cite.\n")
    assert project.harness.installed(text)
    if project.harness.harness != "claude_code":
        assert text.count(MANAGED_GUIDANCE_HEADER) == text.count(MANAGED_GUIDANCE_FOOTER) == 1
    rows = project.rows()
    assert rows[project.harness.row_id].status == "ready"
    assert _SHADOWED not in rows


@pytest.mark.parametrize("how", ["agents_link", "claude_link", "hard_link"])
@pytest.mark.parametrize("major", ["opencode1", "opencode2"])
def test_a_claude_md_that_is_agents_md_is_not_reported_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str, major: str
) -> None:
    project = Project(tmp_path, monkeypatch, HARNESSES[major])
    _one_file(project.root, how)
    assert _SHADOWED not in project.rows()


@pytest.mark.parametrize("major", ["opencode1", "opencode2"])
def test_a_claude_md_that_is_another_file_is_still_reported_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, major: str
) -> None:
    project = Project(tmp_path, monkeypatch, HARNESSES[major])
    (project.root / "AGENTS.md").write_text("# agents\n", encoding="utf-8")
    (project.root / "CLAUDE.md").write_text("# my own rules\n", encoding="utf-8")
    assert _SHADOWED in project.rows()


def test_an_override_that_is_agents_md_shadows_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = Project(tmp_path, monkeypatch, HARNESSES["codex"])
    project.render()
    (project.root / "AGENTS.override.md").symlink_to("AGENTS.md")
    row = project.row()
    assert row.status == "ready", row.message
    (project.root / "AGENTS.override.md").unlink()
    (project.root / "AGENTS.override.md").write_text("# override\n", encoding="utf-8")
    assert "shadows AGENTS.md" in project.row().message


# --- one skill directory under two names ----------------------------------------------


_TREES = {
    "claude_code": ".claude/skills",
    "codex": ".codex/skills",
    "opencode1": ".opencode/skill",
    "opencode2": ".opencode/skill",
}


@pytest.mark.parametrize(
    ("link", "leads_to"),
    [
        (".codex/skills", ".claude/skills"),
        (".claude/skills", ".codex/skills"),
        (".opencode/skill", ".claude/skills"),
        (".claude/skills", ".opencode/skill"),
    ],
)
def test_a_skill_tree_linked_to_another_harness_s_keeps_the_incoming_skills(
    project: Project, link: str, leads_to: str
) -> None:
    (project.root / leads_to).mkdir(parents=True)
    (project.root / link).parent.mkdir(parents=True, exist_ok=True)
    (project.root / link).symlink_to(project.root / leads_to)

    per = project.render()
    assert per.diagnostics == []
    own = project.root / _TREES[project.harness.name]
    rendered = sorted(entry.name for entry in own.iterdir())
    assert rendered
    outcome = project.action()

    assert not isinstance(outcome, BaseException), outcome
    assert outcome.metadata.get("retire_failed", []) == []
    assert sorted(entry.name for entry in own.iterdir()) == rendered
    for name in rendered:
        assert (own / name / "SKILL.md").is_file(), name
    assert _collisions(project.rows()) == []


@pytest.mark.parametrize("major", ["opencode1", "opencode2"])
@pytest.mark.parametrize("linked", ["the tree", "the entry"])
def test_one_skill_directory_under_two_names_collides_with_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, major: str, linked: str
) -> None:
    project = Project(tmp_path, monkeypatch, HARNESSES[major])
    claude = project.root / ".claude" / "skills"
    _skill(claude / "openphysics-git")
    native = project.root / ".opencode" / "skill"
    if linked == "the tree":
        native.parent.mkdir()
        native.symlink_to(claude)
    else:
        native.mkdir(parents=True)
        (native / "openphysics-git").symlink_to(claude / "openphysics-git")
    assert _collisions(project.rows()) == []
    # Another directory of the same name still collides.
    if linked == "the entry":
        (native / "openphysics-git").unlink()
        _skill(native / "openphysics-git")
        assert _collisions(project.rows()) != []


@pytest.mark.parametrize("major", ["opencode1", "opencode2"])
def test_a_skill_behind_a_skills_tree_linked_out_of_the_project_is_retired_by_configure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, major: str
) -> None:
    """``.claude/skills`` a link to a library outside the project holding a
    copy of one of ours, beside the project's own copy: the collision row is
    there before Configure and gone after it, and the link stays."""
    project = Project(tmp_path, monkeypatch, HARNESSES[major])
    per = project.render()
    assert per.diagnostics == []
    native = project.root / ".opencode" / "skill"
    stem = next(entry.name for entry in sorted(native.iterdir()) if entry.name.startswith("openphysics-"))
    library = project.base / "library"
    _skill(library / stem)
    (project.root / ".claude").mkdir()
    (project.root / ".claude" / "skills").symlink_to(library)
    assert _collisions(project.rows()) != []

    outcome = project.action()

    assert not isinstance(outcome, BaseException), outcome
    assert outcome.metadata["retire_failed"] == []
    assert _collisions(project.rows()) == []
    assert not (library / stem).exists()
    assert (project.root / ".claude" / "skills").is_symlink()
    assert (native / stem / "SKILL.md").is_file()


# --- the rows over one directory under two names, row by row -----------------------

_STALE = "opencode_coexistence_claude_openphysics_skills"


def _rows(root: Path, home: Path, major: str) -> dict[str, Any]:
    from openphysics.providers.opencode import probe
    from openphysics.providers.opencode import readiness as v1_readiness
    from openphysics.providers.opencode.v2 import readiness as v2_readiness

    probe.seed_version_memo(None, {"opencode1": (1, 18, 26), "opencode2": (2, 1, 2)}[major])
    module = v1_readiness if major == "opencode1" else v2_readiness
    checks = module.readiness_checks(
        root, provider_name="opencode", env={"HOME": str(home), "PATH": ""}
    )
    return {check.id: check for check in checks}


def _workspace(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path.resolve() / "project"
    home = tmp_path.resolve() / "home"
    (root / ".openphysics").mkdir(parents=True)
    home.mkdir()
    return root, home


@pytest.mark.parametrize("major", ["opencode1", "opencode2"])
@pytest.mark.parametrize("direction", ["claude_to_native", "native_to_claude"])
def test_a_previous_compose_s_skill_that_is_a_native_entry_is_not_reported(
    tmp_path: Path, major: str, direction: str
) -> None:
    """``.claude/skills/openphysics-other`` a link to an entry of
    ``.opencode/skill``, or an entry of ``.opencode/skill`` a link to
    ``.claude/skills/openphysics-b``: the entry is the project's own, which
    no retire pass takes, so the row for a previous compose's skills does not
    name it. A copy that is another directory is still named."""
    root, home = _workspace(tmp_path)
    claude = root / ".claude" / "skills"
    native = root / ".opencode" / "skill"
    claude.mkdir(parents=True)
    native.mkdir(parents=True)
    if direction == "claude_to_native":
        _skill(native / "openphysics-git")
        (claude / "openphysics-other").symlink_to(native / "openphysics-git")
    else:
        _skill(claude / "openphysics-b")
        (native / "openphysics-a").symlink_to(claude / "openphysics-b")
    assert _STALE not in _rows(root, home, major)
    _skill(claude / "openphysics-distinct")
    row = _rows(root, home, major)[_STALE]
    assert "openphysics-distinct" in row.message
    assert "openphysics-other" not in row.message and "openphysics-b" not in row.message


@pytest.mark.parametrize("major", ["opencode1", "opencode2"])
@pytest.mark.parametrize("linked", ["the tree", "the entry"])
def test_the_home_copy_collides_where_the_project_copy_is_the_native_one(
    tmp_path: Path, major: str, linked: str
) -> None:
    """The project's ``.claude/skills`` copy is the native directory under
    another name, and a copy under the home directory is another directory:
    the home pair collides, the project pair does not."""
    root, home = _workspace(tmp_path)
    claude = root / ".claude" / "skills"
    native = root / ".opencode" / "skill"
    _skill(claude / "openphysics-git")
    if linked == "the tree":
        native.parent.mkdir()
        native.symlink_to(claude)
    else:
        native.mkdir(parents=True)
        (native / "openphysics-git").symlink_to(claude / "openphysics-git")
    _skill(home / ".claude" / "skills" / "openphysics-git")

    rows = _rows(root, home, major)

    if major == "opencode1":
        row = rows[COLLISION_ID]
        assert str(home / ".claude" / "skills") in row.message
        assert ".claude/skills (" not in row.message.replace(str(home / ".claude" / "skills"), "")
        assert row.setup_action_id is None
    else:
        assert _collisions(rows) == []
        assert f"{COLLISION_ID}_home:openphysics-git" in rows


@pytest.mark.parametrize("major", ["opencode1", "opencode2"])
@pytest.mark.parametrize("linked", ["the home tree", "the home entry"])
def test_a_home_copy_that_is_the_native_one_collides_with_nothing(
    tmp_path: Path, major: str, linked: str
) -> None:
    """The copy under the home directory is the project's native directory
    under another name: no collision row, on either pair."""
    root, home = _workspace(tmp_path)
    native = root / ".opencode" / "skill"
    _skill(native / "openphysics-git")
    home_skills = home / ".claude" / "skills"
    if linked == "the home tree":
        home_skills.parent.mkdir()
        home_skills.symlink_to(native)
    else:
        home_skills.mkdir(parents=True)
        (home_skills / "openphysics-git").symlink_to(native / "openphysics-git")

    assert [
        row_id for row_id in _rows(root, home, major) if row_id.startswith(COLLISION_ID)
    ] == []


# --- Claude Code names one file once ---------------------------------------------------


@pytest.mark.parametrize("how", ["agents_link", "claude_link", "hard_link"])
def test_claude_code_names_one_file_once_among_the_files_it_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    project = Project(tmp_path, monkeypatch, HARNESSES["claude_code"])
    real = _one_file(project.root, how)
    real.write_text(
        real.read_text(encoding="utf-8")
        + f"\n{MANAGED_GUIDANCE_HEADER}\na previous canon\n{MANAGED_GUIDANCE_FOOTER}\n",
        encoding="utf-8",
    )

    outcome = project.action()

    assert not isinstance(outcome, BaseException), outcome
    assert outcome.metadata["retired"] == ["AGENTS.md (OpenPhysics managed guidance block)"]
    named = [path for path in outcome.changed_files if path.name in ("AGENTS.md", "CLAUDE.md")]
    assert named == [project.root / "AGENTS.md"]
