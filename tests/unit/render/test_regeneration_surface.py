"""The paths a regeneration can write or remove
(``providers/_regeneration_surface.py``), which ``openphysics upgrade``
snapshots, restores and copies under ``--backup``.

The surface is held against the adapters themselves: a project composed for
each harness, every destination edited, the config and root guidance files
emptied, and every sweep of every harness given something to remove,
regenerated for that harness; every file and link of the whole project tree
that appeared, changed or vanished lies in that harness's surface. OpenCode 1
is held over a project whose root guidance is in ``CLAUDE.md`` alone too, and
OpenCode 2 over a ``CLAUDE.md`` that holds a superseded block.
"""

from __future__ import annotations

import copy
import os
from pathlib import Path

import pytest

from openphysics.adapters import regenerate
from openphysics.project import DEFAULT_CONFIG, ProjectPaths
from openphysics.providers._regeneration_surface import HARNESSES, regeneration_surface
from openphysics.providers.root_guidance import MANAGED_GUIDANCE_FOOTER, MANAGED_GUIDANCE_HEADER

_POSIX = os.name == "posix"
_ROOT = _POSIX and os.geteuid() == 0


def _write(path: Path, text: str = "x\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _names(root: Path, harnesses: tuple[str, ...] = HARNESSES) -> set[str]:
    surface = regeneration_surface(ProjectPaths(root), harnesses=harnesses)
    return {path.relative_to(root).as_posix() for path in surface.paths}


_INSIDE = [
    ".openphysics/generated/claude_code/CLAUDE.md",
    ".openphysics/generated/codex/skills/openphysics-a.md",
    ".openphysics/generated/opencode/root_guidance.md",
    ".openphysics/generated/opencode/deeper/still/walked.md",
    ".openphysics/generated/main_agent.md",
    ".openphysics/generated/main_agent_orchestrator.md",
    ".openphysics/agents/claude_code/openphysics-a.md",
    ".openphysics/agents/codex/analyst.md",
    ".claude/skills/openphysics-a/SKILL.md",
    ".claude/skills/openphysics-a/notes.md",
    ".claude/skills/openphysics/SKILL.md",
    ".claude/skills/openphysics-flat.md",
    ".codex/skills/openphysics-b/SKILL.md",
    ".codex/skills/openphysics-flat.md",
    ".opencode/skill/openphysics-c/SKILL.md",
    ".claude/agents/openphysics-a.md",
    ".codex/agents/openphysics-a.toml",
    ".opencode/agent/openphysics-a.md",
    ".mcp.json",
    ".claude/settings.json",
    ".codex/config.toml",
    ".opencode/opencode.json",
    "CLAUDE.md",
    "AGENTS.md",
]

_OUTSIDE = [
    ".openphysics/generated/opencode/transcripts/ses_1.json",
    ".openphysics/generated/project_guidance.md",
    ".openphysics/generated/cluster_graphs/graph.json",
    ".openphysics/config.json",
    ".openphysics/agents/mine.md",
    ".claude/skills/openphysics-a/refs/deep.md",
    ".claude/skills/mine/SKILL.md",
    ".claude/skills/openphysicsx/SKILL.md",
    ".claude/skills/openphysics-notes.txt",
    ".opencode/skill/openphysics-flat.md",
    ".opencode/skills/openphysics-d/SKILL.md",
    ".claude/agents/mine.md",
    ".codex/agents/openphysics-a.md",
    ".opencode/agent/openphysics-a.toml",
    ".claude/settings.local.json",
    ".claude/foreign.json",
    ".mcp.json",
    ".opencode/opencode.jsonc",
    "notes.md",
]


def test_the_surface_is_what_a_regeneration_writes_or_removes_and_nothing_else(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    for name in (*_INSIDE, *_OUTSIDE):
        _write(root / name)
    assert _names(root) == set(_INSIDE)


#: Where each harness's adapter writes, as the names of ``_INSIDE`` begin.
_OWN = {
    "claude_code": (".openphysics/generated/claude_code/", ".openphysics/agents/claude_code/", ".claude/", ".mcp.json"),
    "codex": (".openphysics/generated/codex/", ".openphysics/agents/codex/", ".codex/"),
    "opencode": (".openphysics/generated/opencode/", ".openphysics/agents/opencode/", ".opencode/"),
}
_EVERY_HARNESS = {
    ".openphysics/generated/main_agent.md",
    ".openphysics/generated/main_agent_orchestrator.md",
}
#: The root guidance files each harness's compose writes.
_ROOT_GUIDANCE = {
    "claude_code": {"CLAUDE.md"},
    "codex": {"AGENTS.md"},
    "opencode": {"CLAUDE.md", "AGENTS.md"},
}


@pytest.mark.parametrize("harness", HARNESSES)
def test_the_surface_is_that_of_the_harnesses_regenerated(tmp_path: Path, harness: str) -> None:
    root = tmp_path / "project"
    for name in (*_INSIDE, *_OUTSIDE):
        _write(root / name)
    own = {name for name in _INSIDE if name.startswith(_OWN[harness])}
    assert own
    assert _names(root, (harness,)) == own | _EVERY_HARNESS | _ROOT_GUIDANCE[harness]


def test_an_item_of_the_harnesses_that_cannot_be_hashed_contributes_nothing(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    for name in (*_INSIDE, *_OUTSIDE):
        _write(root / name)
    surface = regeneration_surface(
        ProjectPaths(root), harnesses=[["claude_code"], {"codex": 1}, "codex"]
    )
    assert {path.relative_to(root).as_posix() for path in surface.paths} == _names(
        root, ("codex",)
    )


def test_what_a_regeneration_only_removes_is_marked_so(tmp_path: Path) -> None:
    root = tmp_path / "project"
    for name in (*_INSIDE, *_OUTSIDE):
        _write(root / name)
    surface = regeneration_surface(ProjectPaths(root), harnesses=HARNESSES)
    removed_only = {path.relative_to(root).as_posix() for path in surface.removed_only}
    assert removed_only == {
        ".claude/skills/openphysics-a/notes.md",
        ".claude/skills/openphysics-flat.md",
        ".codex/skills/openphysics-flat.md",
    }


@pytest.mark.skipif(not _POSIX, reason="links are POSIX here")
def test_a_linked_location_is_read_through_and_every_name_is_listed(tmp_path: Path) -> None:
    root = tmp_path / "project"
    _write(root / ".claude" / "skills" / "openphysics-a" / "SKILL.md")
    _write(root / ".claude" / "skills" / "mine" / "SKILL.md")
    (root / ".codex").mkdir()
    (root / ".codex" / "skills").symlink_to(Path("..") / ".claude" / "skills")
    assert _names(root) >= {
        ".claude/skills/openphysics-a/SKILL.md",
        ".codex/skills/openphysics-a/SKILL.md",
    }
    assert ".codex/skills/mine/SKILL.md" not in _names(root)


@pytest.mark.skipif(not _POSIX, reason="links are POSIX here")
def test_a_skill_entry_that_is_a_link_contributes_itself_and_its_skill_file_alone(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    _write(root / ".openphysics" / "graph.db")
    _write(root / ".openphysics" / "generated" / "codex" / "x.md")
    elsewhere = tmp_path / "elsewhere"
    _write(elsewhere / "SKILL.md")
    _write(elsewhere / "other.md")
    skills = root / ".claude" / "skills"
    skills.mkdir(parents=True)
    (skills / "openphysics-root").symlink_to(root)
    (skills / "openphysics-state").symlink_to(root / ".openphysics")
    (skills / "openphysics-linked").symlink_to(elsewhere)
    (skills / "openphysics-dangling").symlink_to(tmp_path / "nowhere")
    names = _names(root)
    under = {name for name in names if name.startswith(".claude/skills/")}
    assert under == {
        ".claude/skills/openphysics-root",
        ".claude/skills/openphysics-state",
        ".claude/skills/openphysics-linked",
        ".claude/skills/openphysics-linked/SKILL.md",
        ".claude/skills/openphysics-dangling",
    }


@pytest.mark.skipif(not _POSIX, reason="links are POSIX here")
def test_linked_harness_roots_and_their_files_are_listed_by_each_name(tmp_path: Path) -> None:
    root = tmp_path / "project"
    elsewhere = tmp_path / "elsewhere"
    _write(elsewhere / "a.md")
    generated = root / ".openphysics" / "generated"
    generated.mkdir(parents=True)
    agents = root / ".openphysics" / "agents"
    agents.mkdir()
    (generated / "codex").symlink_to(elsewhere)
    (agents / "codex").symlink_to(elsewhere)
    _write(elsewhere / "transcripts" / "export.json")
    (elsewhere / "nested-link").symlink_to(root)
    _write(generated / "claude_code" / "linked").unlink()
    (generated / "claude_code" / "linked").symlink_to(elsewhere / "a.md")
    names = _names(root)
    assert names == {
        ".openphysics/generated/codex",
        ".openphysics/generated/codex/a.md",
        ".openphysics/generated/codex/nested-link",
        ".openphysics/generated/claude_code/linked",
        ".openphysics/agents/codex",
        ".openphysics/agents/codex/a.md",
        ".openphysics/agents/codex/nested-link",
        ".openphysics/agents/codex/transcripts/export.json",
    }


@pytest.mark.skipif(not _POSIX, reason="links are POSIX here")
def test_guard_a_dangling_or_looped_harness_root_is_listed_as_a_link(tmp_path: Path) -> None:
    generated = tmp_path / ".openphysics" / "generated"
    generated.mkdir(parents=True)
    (generated / "codex").symlink_to("missing")
    (generated / "claude_code").symlink_to("claude_code")

    surface = regeneration_surface(ProjectPaths(tmp_path), harnesses=HARNESSES)

    assert set(surface.paths) == {generated / "claude_code", generated / "codex"}
    assert not surface.unlisted


@pytest.mark.skipif(not _POSIX, reason="links are POSIX here")
def test_guard_a_link_to_a_directory_in_a_walked_directory_is_listed_and_not_walked(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    elsewhere = tmp_path / "elsewhere"
    _write(elsewhere / "deep" / "persons-file.md")
    walked = root / ".openphysics" / "generated" / "claude_code"
    _write(walked / "CLAUDE.md")
    (walked / "linked-dir").symlink_to(elsewhere)
    (walked / "to-root").symlink_to(root)
    assert _names(root, ("claude_code",)) == {
        ".openphysics/generated/claude_code/CLAUDE.md",
        ".openphysics/generated/claude_code/linked-dir",
        ".openphysics/generated/claude_code/to-root",
    }


@pytest.mark.skipif(not _POSIX or _ROOT, reason="needs a directory the user cannot list")
def test_a_directory_that_cannot_be_listed_is_named_as_such(tmp_path: Path) -> None:
    root = tmp_path / "project"
    locked = _write(root / ".claude" / "skills" / "openphysics-a" / "SKILL.md").parent
    locked.chmod(0o300)
    try:
        surface = regeneration_surface(ProjectPaths(root), harnesses=HARNESSES)
    finally:
        locked.chmod(0o755)
    assert set(surface.unlisted) == {locked}
    assert locked in surface.directories
    assert surface.paths == []


# --- the surface held against the adapters ------------------------------------


def _tree(root: Path) -> dict[str, tuple[str, object]]:
    """Every file and link of the project tree, by name: a link by what it
    holds, a file by its bytes."""
    found: dict[str, tuple[str, object]] = {}
    for directory, subdirectories, files in os.walk(root, followlinks=False):
        for name in [*files, *subdirectories]:
            path = Path(directory) / name
            relative = path.relative_to(root).as_posix()
            if path.is_symlink():
                found[relative] = ("link", os.readlink(path))
            elif name in files:
                found[relative] = ("file", path.read_bytes())
    return found


def _changed(before: dict[str, tuple[str, object]], after: dict[str, tuple[str, object]]) -> set[str]:
    return {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}


#: The config file each harness's compose edits, and the root guidance file
#: it writes, by case.
_SHARED = {
    "claude_code": (".claude/settings.json", "CLAUDE.md"),
    "codex": (".codex/config.toml", "AGENTS.md"),
    "opencode1": (".opencode/opencode.json", "AGENTS.md"),
    "opencode1-claude-md-alone": (".opencode/opencode.json", "CLAUDE.md"),
    "opencode2": (".opencode/opencode.json", "AGENTS.md"),
    "opencode2-superseded-block": (".opencode/opencode.json", "AGENTS.md"),
}

#: A ``CLAUDE.md`` whose guidance block an OpenCode 1 compose left there.
_SUPERSEDED = (
    f"# the person's rules\n\n{MANAGED_GUIDANCE_HEADER}\nan earlier canon\n"
    f"{MANAGED_GUIDANCE_FOOTER}\n"
)


def _empty(path: Path) -> None:
    """Leave the file as a person could, with nothing of OpenPhysics's in it,
    so that the next compose writes it again."""
    path.write_text("{}\n" if path.suffix == ".json" else "", encoding="utf-8")


def _edit(path: Path) -> None:
    """Edit a destination the way a person would, keeping a config file one
    its writer still reads."""
    if path.suffix == ".json":
        path.write_text(path.read_text(encoding="utf-8").replace("{", '{"x-edited": 1,', 1), encoding="utf-8")
    elif path.suffix == ".toml":
        path.write_text(path.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")
    else:
        path.write_text(path.read_text(encoding="utf-8") + "\n<!-- edited -->\n", encoding="utf-8")


def _stale(root: Path, elsewhere: Path) -> None:
    """Something for every sweep of every adapter to remove."""
    _write(elsewhere / "agent.md", "---\nname: openphysics-linked-stale\n---\n")
    _write(elsewhere / "skill" / "SKILL.md")
    generated = root / ".openphysics" / "generated"
    _write(generated / "main_agent_old.md")
    for harness in ("claude_code", "codex", "opencode"):
        _write(root / ".openphysics" / "agents" / harness / "openphysics-stale.md")
    _write(generated / "codex" / "skills" / "openphysics-stale.md")
    _write(generated / "opencode" / "skills" / "openphysics-stale.md")
    _write(generated / "opencode" / "stale.md")
    for location in (".claude/skills", ".codex/skills", ".opencode/skill"):
        _write(root / location / "openphysics-stale" / "SKILL.md")
        _write(root / location / "openphysics-flat.md")
        link = root / location / "openphysics-stale-link"
        if not link.is_symlink():
            link.symlink_to(elsewhere / "skill")
    for location, suffix in ((".claude/agents", ".md"), (".codex/agents", ".toml"), (".opencode/agent", ".md")):
        _write(root / location / f"openphysics-stale{suffix}", "---\nname: openphysics-stale\n---\n")
        link = root / location / f"openphysics-stale-link{suffix}"
        if not link.is_symlink():
            link.symlink_to(elsewhere / "agent.md")


@pytest.mark.skipif(not _POSIX, reason="links are POSIX here")
@pytest.mark.parametrize(
    ("harness", "case"),
    [
        ("claude_code", "claude_code"),
        ("codex", "codex"),
        pytest.param("opencode", "opencode1", id="opencode1"),
        pytest.param("opencode", "opencode1-claude-md-alone", id="opencode1-claude-md-alone"),
        pytest.param(
            "opencode", "opencode2", id="opencode2", marks=pytest.mark.opencode_major(2)
        ),
        pytest.param(
            "opencode",
            "opencode2-superseded-block",
            id="opencode2-superseded-block",
            marks=pytest.mark.opencode_major(2),
        ),
    ],
)
def test_every_path_a_regeneration_changes_lies_in_the_surface(
    tmp_path: Path, harness: str, case: str
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / ".git").mkdir()
    if case == "opencode1-claude-md-alone":
        # OpenCode 1 reads CLAUDE.md where there is no AGENTS.md, and writes there.
        _write(root / "CLAUDE.md", "# the person's rules\n")
    config = copy.deepcopy(DEFAULT_CONFIG)

    def compose():  # type: ignore[no-untyped-def]
        result = regenerate(
            root,
            staff=config["staff"],
            capabilities=config["capabilities"],
            harnesses=(harness,),
        )
        assert result.ok, result.per_harness
        return result

    first = compose()
    for destination in first.per_harness[harness].written_files:
        path = Path(destination)
        if root in path.parents:
            _edit(path)
    for name in _SHARED[case]:
        _empty(root / name)
    shared = set(_SHARED[case])
    if case == "opencode2-superseded-block":
        # OpenCode 2 takes the block out of CLAUDE.md once AGENTS.md carries it.
        _write(root / "CLAUDE.md", _SUPERSEDED)
        shared.add("CLAUDE.md")
    _stale(root, tmp_path / "elsewhere")
    surface_before = _names(root, (harness,))
    before = _tree(root)

    compose()

    changed = _changed(before, _tree(root))
    surface = surface_before | _names(root, (harness,))
    assert len(changed) > 10
    assert shared <= changed
    assert changed <= surface, sorted(changed - surface)
