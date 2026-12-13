"""The retire pass where a link stands at a harness location.

A link is the file or directory it leads to: an artifact inside a linked
directory, and a block or an entry in a linked file, is taken as it is in
place, and the link stays. A skill directory or agent file that is itself a
link is taken by removing the link, and what it leads to is left byte for
byte; the preview and the result name it as a link. A file or directory
reached under two names is one: what the incoming harness keeps under one name
is not taken, counted or named under another, and two names of one artifact
are one artifact, taken once and failed under neither.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from hostile_files import ROOT, needs_posix
from openphysics.providers import _retire
from openphysics.providers.claude_code.setup_actions import (
    _OPENPHYSICS_IMPORT_BLOCK_HEADER,
    ensure_claude_md_import,
)
from openphysics.providers.root_guidance import (
    MANAGED_GUIDANCE_FOOTER,
    MANAGED_GUIDANCE_HEADER,
    extract_managed_guidance,
)

pytestmark = needs_posix

_ALL = (_retire.CLAUDE_CODE, _retire.CODEX, _retire.OPENCODE_1, _retire.OPENCODE_2)

#: Each harness's skill tree and agent directory, with an agent file of ours.
_SKILLS = {"claude_code": ".claude/skills", "codex": ".codex/skills", "opencode": ".opencode/skill"}
_AGENTS = {
    "claude_code": (".claude/agents", "openphysics-analyst.md", "---\nname: openphysics-analyst\n---\n\nbody\n"),
    "codex": (".codex/agents", "openphysics-analyst.toml", 'name = "openphysics-analyst"\n'),
    "opencode": (".opencode/agent", "openphysics-analyst.md", "---\nmode: subagent\n---\n\nbody\n"),
}


def _harness(incoming: str) -> str:
    return "opencode" if incoming.startswith("opencode") else incoming


def _previous(incoming: str) -> str:
    """A harness other than ``incoming`` whose artifacts the pass takes."""
    return "codex" if _harness(incoming) == "claude_code" else "claude_code"


def _skill(directory: Path, name: str | None = None) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: {name or directory.name}\ndescription: a skill.\n---\n\nbody\n",
        encoding="utf-8",
    )
    return directory


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _block(body: str) -> str:
    return f"{MANAGED_GUIDANCE_HEADER}\n{body}\n{MANAGED_GUIDANCE_FOOTER}\n"


def _project(tmp_path: Path) -> Path:
    root = tmp_path.resolve() / "project"
    (root / ".openphysics").mkdir(parents=True)
    return root


def _bytes(directory: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(directory)): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def _retire_and_preview(root: Path, incoming: str) -> tuple[list[str], object]:
    preview = [a.describe(root) for a in _retire.retirable_artifacts(root, incoming=incoming)]
    result = _retire.retire_previous_harness(root, incoming=incoming)
    assert result.metadata["failed"] == []
    assert result.metadata["artifacts"] == preview
    return preview, result


# --- inside a link ----------------------------------------------------------------


@pytest.mark.parametrize("incoming", _ALL)
@pytest.mark.parametrize("linked", ["tree", "harness directory"])
def test_an_artifact_inside_a_linked_directory_is_taken_and_the_link_stays(
    tmp_path: Path, incoming: str, linked: str
) -> None:
    root = _project(tmp_path)
    previous = _previous(incoming)
    elsewhere = tmp_path.resolve() / "elsewhere"
    skills = _SKILLS[previous]
    agents, agent_name, agent_text = _AGENTS[previous]
    harness_dir = skills.split("/")[0]
    if linked == "tree":
        _skill(elsewhere / "openphysics-git")
        _skill(elsewhere / "my-skill")
        (root / harness_dir).mkdir()
        (root / skills).symlink_to(elsewhere)
        _write(root / agents / agent_name, agent_text)
    else:
        _skill(elsewhere / skills.split("/")[1] / "openphysics-git")
        _skill(elsewhere / skills.split("/")[1] / "my-skill")
        _write(elsewhere / agents.split("/")[1] / agent_name, agent_text)
        (root / harness_dir).symlink_to(elsewhere)

    preview, _result = _retire_and_preview(root, incoming)

    assert f"{skills}/openphysics-git (SKILL.md frontmatter name: openphysics-git)" in preview
    assert not (root / skills / "openphysics-git").exists()
    assert (root / skills / "my-skill" / "SKILL.md").is_file()
    assert not (root / agents / agent_name).exists()
    assert (root / (skills if linked == "tree" else harness_dir)).is_symlink()


@pytest.mark.parametrize("incoming", _ALL)
def test_a_block_and_an_entry_in_a_linked_file_are_taken_and_the_link_stays(
    tmp_path: Path, incoming: str
) -> None:
    root = _project(tmp_path)
    dotfiles = tmp_path.resolve() / "dotfiles"
    if incoming == _retire.CLAUDE_CODE:
        linked_guidance = root / "AGENTS.md"
        linked_config = root / ".codex" / "config.toml"
        config_text = (
            '[profiles.mine]\nmodel = "o"\n\n[mcp_servers.openphysics]\ncommand = "python"\n'
            'args = ["-m", "openphysics.mcp.server"]\n'
        )
        config_kept = '[profiles.mine]\nmodel = "o"\n'
    else:
        # The incoming harness's own file is a real AGENTS.md; the linked one
        # is CLAUDE.md, whose guidance block is a previous compose's.
        _write(root / "AGENTS.md", "# agents\n")
        linked_guidance = root / "CLAUDE.md"
        if _harness(incoming) == "codex":
            linked_config = root / ".opencode" / "opencode.json"
            config_text = json.dumps(
                {"theme": "dark", "mcp": {"openphysics": {"type": "local", "command": ["python", "-m", "openphysics.mcp.server"]}}}
            ) + "\n"
            config_kept = None
        else:
            linked_config = root / ".codex" / "config.toml"
            config_text = (
                '[profiles.mine]\nmodel = "o"\n\n[mcp_servers.openphysics]\ncommand = "python"\n'
                'args = ["-m", "openphysics.mcp.server"]\n'
            )
            config_kept = '[profiles.mine]\nmodel = "o"\n'
    guidance_target = _write(dotfiles / "guidance.md", "# theirs\n\n" + _block("an earlier canon"))
    linked_guidance.symlink_to(guidance_target)
    config_target = _write(dotfiles / linked_config.name, config_text)
    linked_config.parent.mkdir(parents=True, exist_ok=True)
    linked_config.symlink_to(config_target)

    _preview, result = _retire_and_preview(root, incoming)

    assert len(result.metadata["artifacts"]) == 2
    assert linked_guidance.is_symlink() and linked_config.is_symlink()
    assert guidance_target.read_text(encoding="utf-8") == "# theirs\n\n"
    if config_kept is not None:
        assert config_target.read_text(encoding="utf-8").rstrip("\n") == config_kept.rstrip("\n")
    else:
        assert json.loads(config_target.read_text(encoding="utf-8")) == {"theme": "dark"}


# --- a link that is itself an artifact -----------------------------------------------


@pytest.mark.parametrize("incoming", _ALL)
def test_a_link_that_is_itself_an_artifact_is_removed_and_its_target_kept(
    tmp_path: Path, incoming: str
) -> None:
    root = _project(tmp_path)
    previous = _previous(incoming)
    library = tmp_path.resolve() / "library"
    skill_target = _skill(library / "openphysics-git")
    agents, agent_name, agent_text = _AGENTS[previous]
    agent_target = _write(library / "agents" / agent_name, agent_text)
    before = _bytes(library)
    skill_link = root / _SKILLS[previous] / "openphysics-git"
    skill_link.parent.mkdir(parents=True)
    skill_link.symlink_to(skill_target)
    agent_link = root / agents / agent_name
    agent_link.parent.mkdir(parents=True)
    agent_link.symlink_to(agent_target)

    preview, _result = _retire_and_preview(root, incoming)

    assert sorted(preview) == sorted(
        [
            f"{_SKILLS[previous]}/openphysics-git (a symlink; its target is left)",
            f"{agents}/{agent_name} (a symlink; its target is left)",
        ]
    )
    assert not os.path.lexists(skill_link) and not os.path.lexists(agent_link)
    assert _bytes(library) == before


@pytest.mark.parametrize("link_in", ["the first tree", "the last tree"])
def test_a_link_to_another_previous_harness_s_artifact_goes_with_it(
    tmp_path: Path, link_in: str
) -> None:
    """``.claude/skills`` is scanned before ``.codex/skills``: the link and the
    entry it leads to are two entries, both taken, in either order."""
    root = _project(tmp_path)
    first, last = root / ".claude/skills/openphysics-git", root / ".codex/skills/openphysics-git"
    link, real = (first, last) if link_in == "the first tree" else (last, first)
    _skill(real)
    link.parent.mkdir(parents=True)
    link.symlink_to(real)

    preview, _result = _retire_and_preview(root, _retire.OPENCODE_1)

    assert len(preview) == 2
    assert not os.path.lexists(link) and not real.exists()


@pytest.mark.skipif(ROOT, reason="needs a directory the user cannot write")
def test_a_link_that_cannot_be_removed_is_named_as_one_not_removed(tmp_path: Path) -> None:
    root = _project(tmp_path)
    target = _skill(tmp_path.resolve() / "library" / "openphysics-git")
    tree = root / ".claude" / "skills"
    tree.mkdir(parents=True)
    (tree / "openphysics-git").symlink_to(target)
    tree.chmod(0o555)
    try:
        result = _retire.retire_previous_harness(root, incoming=_retire.CODEX)
    finally:
        tree.chmod(0o755)
    assert result.metadata["artifacts"] == []
    assert result.metadata["failed"] == [
        ".claude/skills/openphysics-git (Permission denied)"
    ]
    assert (tree / "openphysics-git").is_symlink()
    assert (target / "SKILL.md").is_file()


# --- one entry under two names --------------------------------------------------------


def test_a_previous_harness_s_link_to_the_incoming_harness_s_entry_is_left(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path)
    own = _skill(root / ".codex" / "skills" / "openphysics-git")
    link = root / ".claude" / "skills" / "openphysics-git"
    link.parent.mkdir(parents=True)
    link.symlink_to(own)

    result = _retire.retire_previous_harness(root, incoming=_retire.CODEX)

    assert result.metadata["artifacts"] == [] and result.metadata["failed"] == []
    assert _retire.retirable_artifacts(root, incoming=_retire.CODEX) == []
    assert link.is_symlink() and (own / "SKILL.md").is_file()


def test_a_link_inside_a_tree_that_is_the_incoming_harness_s_own_is_left(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path)
    library = _skill(tmp_path.resolve() / "library" / "openphysics-git")
    (root / ".claude" / "skills").mkdir(parents=True)
    (root / ".claude" / "skills" / "openphysics-git").symlink_to(library)
    (root / ".codex").mkdir()
    (root / ".codex" / "skills").symlink_to(root / ".claude" / "skills")

    result = _retire.retire_previous_harness(root, incoming=_retire.CODEX)

    assert result.metadata["artifacts"] == [] and result.metadata["failed"] == []
    assert (root / ".claude" / "skills" / "openphysics-git").is_symlink()
    assert (library / "SKILL.md").is_file()


def test_an_incoming_entry_that_is_a_link_to_a_previous_entry_of_another_name_keeps_it(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path)
    real = _skill(root / ".claude" / "skills" / "openphysics-b")
    own = root / ".codex" / "skills" / "openphysics-a"
    own.parent.mkdir(parents=True)
    own.symlink_to(real)

    result = _retire.retire_previous_harness(root, incoming=_retire.CODEX)

    assert result.metadata["artifacts"] == [] and result.metadata["failed"] == []
    assert (real / "SKILL.md").is_file() and own.is_symlink()


@pytest.mark.parametrize(
    ("link", "leads_to", "incoming"),
    [
        (".opencode/skill", ".claude/skills", _retire.CODEX),
        (".opencode/skills", ".opencode/skill", _retire.CLAUDE_CODE),
        (".codex/skills", ".claude/skills", _retire.OPENCODE_1),
    ],
)
@pytest.mark.parametrize("skill", ["real", "a link"])
def test_one_directory_under_two_previous_harnesses_names_is_taken_once(
    tmp_path: Path, link: str, leads_to: str, incoming: str, skill: str
) -> None:
    root = _project(tmp_path)
    library = _skill(tmp_path.resolve() / "library" / "openphysics-git")
    entry = root / leads_to / "openphysics-git"
    if skill == "real":
        _skill(entry)
    else:
        entry.parent.mkdir(parents=True)
        entry.symlink_to(library)
    (root / link).parent.mkdir(parents=True, exist_ok=True)
    (root / link).symlink_to(root / leads_to)

    preview, _result = _retire_and_preview(root, incoming)

    assert len(preview) == 1 and preview[0].startswith(f"{leads_to}/openphysics-git (")
    assert not os.path.lexists(entry)
    assert (library / "SKILL.md").is_file()


@pytest.mark.parametrize("incoming", [_retire.CODEX, _retire.CLAUDE_CODE])
def test_an_agent_file_hard_linked_under_two_previous_names(tmp_path: Path, incoming: str) -> None:
    """Two names in two directories are two entries, each taken; where one of
    them is the incoming harness's own, the file is that entry and stays."""
    root = _project(tmp_path)
    opencode = _write(
        root / ".opencode" / "agent" / "openphysics-analyst.md",
        "---\nname: openphysics-analyst\nmode: subagent\n---\n\nbody\n",
    )
    claude = root / ".claude" / "agents" / "openphysics-analyst.md"
    claude.parent.mkdir(parents=True)
    os.link(opencode, claude)

    _preview, result = _retire_and_preview(root, incoming)

    if incoming == _retire.CODEX:
        assert len(result.metadata["artifacts"]) == 2
        assert not opencode.exists() and not claude.exists()
    else:
        assert result.metadata["artifacts"] == []
        assert opencode.is_file() and claude.is_file()


# --- one root guidance file under two names --------------------------------------------


def _one_file(root: Path, how: str) -> Path:
    agents, claude = root / "AGENTS.md", root / "CLAUDE.md"
    real = claude if how in ("agents_link", "hard_link") else agents
    _write(real, "# theirs\n")
    if how == "agents_link":
        agents.symlink_to("CLAUDE.md")
    elif how == "claude_link":
        claude.symlink_to("AGENTS.md")
    else:
        os.link(claude, agents)
    return real


def _staging(root: Path, incoming: str) -> Path | None:
    generated = root / ".openphysics" / "generated"
    if incoming == _retire.CODEX:
        return generated / "codex" / "AGENTS.md"
    if incoming in (_retire.OPENCODE_1, _retire.OPENCODE_2):
        return generated / "opencode" / "root_guidance.md"
    return None


@pytest.mark.parametrize("how", ["agents_link", "claude_link", "hard_link"])
@pytest.mark.parametrize("incoming", _ALL)
def test_a_root_guidance_file_under_two_names_is_one_artifact(
    tmp_path: Path, incoming: str, how: str
) -> None:
    """The incoming harness's region stands, and a previous harness's block in
    the same file is taken once, under the first name, with no failure."""
    root = _project(tmp_path)
    real = _one_file(root, how)
    staging = _staging(root, incoming)
    if incoming == _retire.CLAUDE_CODE:
        ensure_claude_md_import(root)
        _write(real, real.read_text(encoding="utf-8") + "\n" + _block("a previous canon"))
    else:
        _write(staging, "the live canon\n")
        _write(real, real.read_text(encoding="utf-8") + "\n" + _block("the live canon"))
        ensure_claude_md_import(root)

    preview, _result = _retire_and_preview(root, incoming)

    assert len(preview) == 1 and preview[0].startswith("AGENTS.md (")
    text = real.read_text(encoding="utf-8")
    assert text.startswith("# theirs\n")
    if incoming == _retire.CLAUDE_CODE:
        assert preview == ["AGENTS.md (OpenPhysics managed guidance block)"]
        assert MANAGED_GUIDANCE_HEADER not in text
        assert _OPENPHYSICS_IMPORT_BLOCK_HEADER in text
    else:
        assert preview == ["AGENTS.md (OpenPhysics managed import block)"]
        assert extract_managed_guidance(text) == "the live canon"
        assert _OPENPHYSICS_IMPORT_BLOCK_HEADER not in text
    assert _retire.retirable_artifacts(root, incoming=incoming) == []


def test_a_file_s_blocks_are_named_in_one_order_in_the_preview_and_the_result(
    tmp_path: Path,
) -> None:
    """The import block before the guidance block in one file: the result
    names them as the preview does."""
    root = _project(tmp_path)
    ensure_claude_md_import(root)
    claude = root / "CLAUDE.md"
    _write(claude, claude.read_text(encoding="utf-8") + "\n" + _block("an earlier canon"))
    assert claude.read_text(encoding="utf-8").index(_OPENPHYSICS_IMPORT_BLOCK_HEADER) < (
        claude.read_text(encoding="utf-8").index(MANAGED_GUIDANCE_HEADER)
    )

    preview, _result = _retire_and_preview(root, _retire.CODEX)

    assert preview == [
        "CLAUDE.md (OpenPhysics managed guidance block, OpenPhysics managed import block)"
    ]


@pytest.mark.parametrize(
    ("link", "leads_to", "incoming"),
    [
        (".opencode/agent", ".claude/agents", _retire.CODEX),
        (".claude/agents", ".opencode/agent", _retire.CODEX),
        (".codex/agents", ".claude/agents", _retire.OPENCODE_2),
    ],
)
def test_one_agent_directory_under_two_previous_harnesses_names_is_taken_once(
    tmp_path: Path, link: str, leads_to: str, incoming: str
) -> None:
    root = _project(tmp_path)
    suffix = ".toml" if leads_to.startswith(".codex") or link.startswith(".codex") else ".md"
    agent = _write(
        root / leads_to / f"openphysics-analyst{suffix}",
        'name = "openphysics-analyst"\n'
        if suffix == ".toml"
        else "---\nname: openphysics-analyst\nmode: subagent\n---\n\nbody\n",
    )
    (root / link).parent.mkdir(parents=True, exist_ok=True)
    (root / link).symlink_to(root / leads_to)

    preview, _result = _retire_and_preview(root, incoming)

    assert len(preview) == 1
    assert not agent.exists()


@pytest.mark.parametrize(
    ("harness_dir", "config", "text", "incoming"),
    [
        (
            ".codex",
            "config.toml",
            '[mcp_servers.openphysics]\ncommand = "python"\nargs = ["-m", "openphysics.mcp.server"]\n',
            _retire.CLAUDE_CODE,
        ),
        (
            ".opencode",
            "opencode.json",
            json.dumps({"mcp": {"openphysics": {"type": "local", "command": ["python", "-m", "openphysics.mcp.server"]}}})
            + "\n",
            _retire.CODEX,
        ),
        (
            ".claude",
            "settings.local.json",
            json.dumps({"enabledMcpjsonServers": ["openphysics"]}) + "\n",
            _retire.OPENCODE_1,
        ),
    ],
)
def test_a_config_file_inside_a_linked_harness_directory_is_taken_and_the_link_stays(
    tmp_path: Path, harness_dir: str, config: str, text: str, incoming: str
) -> None:
    root = _project(tmp_path)
    elsewhere = tmp_path.resolve() / "elsewhere"
    target = _write(elsewhere / config, text)
    (root / harness_dir).symlink_to(elsewhere)
    if config == "settings.local.json":
        _write(
            root / ".mcp.json",
            json.dumps({"mcpServers": {"openphysics": {"command": "python", "args": ["-m", "openphysics.mcp.server"]}}})
            + "\n",
        )

    preview, _result = _retire_and_preview(root, incoming)

    assert any(name.startswith(f"{harness_dir}/{config} (") for name in preview)
    assert (root / harness_dir).is_symlink()
    assert "openphysics" not in target.read_text(encoding="utf-8")


@pytest.mark.parametrize("incoming", _ALL)
def test_a_project_root_that_is_itself_a_link(tmp_path: Path, incoming: str) -> None:
    """The pass run on a root reached through a link takes what it takes on the
    real root: a skill, a link artifact as a link, a previous harness's block
    once from one root guidance file under two names, and a config entry; and
    nothing the incoming harness keeps."""
    real = _project(tmp_path)
    previous = _previous(incoming)
    library = _skill(tmp_path.resolve() / "library" / "openphysics-linked")
    tree = real / _SKILLS[previous]
    _skill(tree / "openphysics-git")
    (tree / "openphysics-linked").symlink_to(library)
    own_tree = real / _SKILLS[_harness(incoming)]
    own_tree.parent.mkdir(parents=True, exist_ok=True)
    if not own_tree.exists():
        own_tree.mkdir()
    _skill(own_tree / "openphysics-own")
    (real / "AGENTS.md").write_text("# mine\n", encoding="utf-8")
    (real / "CLAUDE.md").symlink_to("AGENTS.md")
    if incoming == _retire.CLAUDE_CODE:
        # A Codex compose's block, and the Codex project entry.
        _write(real / "AGENTS.md", "# mine\n\n" + _block("a previous canon"))
        _write(
            real / ".codex" / "config.toml",
            '[mcp_servers.openphysics]\ncommand = "python"\nargs = ["-m", "openphysics.mcp.server"]\n',
        )
        taken = [
            "AGENTS.md (OpenPhysics managed guidance block)",
            ".codex/config.toml ([mcp_servers.openphysics])",
        ]
    else:
        # Claude Code's import block, and its .mcp.json entry.
        ensure_claude_md_import(real)
        _write(
            real / ".mcp.json",
            json.dumps({"mcpServers": {"openphysics": {"command": "python", "args": ["-m", "openphysics.mcp.server"]}}})
            + "\n",
        )
        taken = [
            "AGENTS.md (OpenPhysics managed import block)",
            ".mcp.json (mcpServers.openphysics)",
        ]
    root = tmp_path.resolve() / "linked-project"
    root.symlink_to(real)

    preview, _result = _retire_and_preview(root, incoming)

    assert sorted(preview) == sorted(
        [
            f"{_SKILLS[previous]}/openphysics-git (SKILL.md frontmatter name: openphysics-git)",
            f"{_SKILLS[previous]}/openphysics-linked (a symlink; its target is left)",
            *taken,
        ]
    )
    text = (real / "AGENTS.md").read_text(encoding="utf-8")
    assert text.startswith("# mine\n")
    assert MANAGED_GUIDANCE_HEADER not in text and _OPENPHYSICS_IMPORT_BLOCK_HEADER not in text
    assert (real / "CLAUDE.md").is_symlink()
    assert "openphysics.mcp.server" not in (
        real / (".codex/config.toml" if incoming == _retire.CLAUDE_CODE else ".mcp.json")
    ).read_text(encoding="utf-8")
    assert not os.path.lexists(tree / "openphysics-git")
    assert not os.path.lexists(tree / "openphysics-linked")
    assert (library / "SKILL.md").is_file()
    assert (own_tree / "openphysics-own" / "SKILL.md").is_file()
