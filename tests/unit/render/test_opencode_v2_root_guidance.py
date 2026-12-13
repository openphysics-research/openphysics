"""OpenCode 2 root guidance: ``AGENTS.md`` always.

OpenCode 2 reads ``AGENTS.md`` only and never falls back to ``CLAUDE.md``
(``instructions.mdx``), so the managed block goes into ``AGENTS.md``, created
when absent. Once the ``AGENTS.md`` write has succeeded, every OpenPhysics
guidance block in ``CLAUDE.md`` is taken out, whatever canon it carries, since
no other harness's adapter writes one there; the user's prose and Claude Code's
import block stay. Where ``CLAUDE.md`` is the file ``AGENTS.md`` is, under two
names, nothing is removed; a ``CLAUDE.md`` that is a link to another file has
the block taken out there.
"""

from __future__ import annotations

import copy
import os
from pathlib import Path

import pytest

from openphysics.adapters import regenerate
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.opencode import probe
from openphysics.providers.opencode.v2 import render as v2_render
from openphysics.providers.opencode.v2.render import (
    remove_superseded_guidance_block,
    root_guidance_target,
)
from openphysics.providers.claude_code.setup_actions import (
    OPENPHYSICS_CLAUDE_MD_IMPORT,
    _OPENPHYSICS_IMPORT_BLOCK_FOOTER,
    _OPENPHYSICS_IMPORT_BLOCK_HEADER,
)
from openphysics.providers.root_guidance import (
    MANAGED_GUIDANCE_FOOTER,
    MANAGED_GUIDANCE_HEADER,
    extract_managed_guidance,
    managed_block_bodies,
    render_managed_guidance,
)


pytestmark = pytest.mark.opencode_major(2)


def _staff() -> tuple[list[dict], dict]:
    config = copy.deepcopy(DEFAULT_CONFIG)
    staff = [m for m in config["staff"] if m.get("slot") == "main"]
    return staff, config["capabilities"]


def _compose(project: Path):
    staff, capabilities = _staff()
    return regenerate(
        project, staff=staff, capabilities=capabilities, harnesses=("opencode",)
    )


def _staged(project: Path) -> str:
    return (
        project / ".openphysics" / "generated" / "opencode" / "root_guidance.md"
    ).read_text(encoding="utf-8")


def _target(result) -> object:
    return next(
        t for t in result.per_harness["opencode"].targets
        if t.target_id == "opencode.root_guidance"
    )


def test_the_target_is_agents_md_whatever_exists(tmp_path: Path) -> None:
    (tmp_path / "CLAUDE.md").write_text("# theirs\n", encoding="utf-8")
    assert root_guidance_target(tmp_path) == tmp_path / "AGENTS.md"


def test_a_fresh_project_gets_an_agents_md(tmp_path: Path) -> None:
    result = _compose(tmp_path)
    text = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert extract_managed_guidance(text).strip() == _staged(tmp_path).strip()
    assert not (tmp_path / "CLAUDE.md").exists()
    target = _target(result)
    assert target.write_policy == "merge"
    assert target.compatibility_notes == [
        "OpenCode 2 reads AGENTS.md only, so the block goes there and an "
        "AGENTS.md is created when none exists.",
        "Root guidance is re-read before each model request on OpenCode 2, so "
        "regenerated guidance reaches a running session. User prose outside the "
        "managed block is preserved.",
    ]


def test_a_claude_md_of_the_user_s_own_is_left_and_agents_md_created(
    tmp_path: Path,
) -> None:
    (tmp_path / "CLAUDE.md").write_text("# theirs\n", encoding="utf-8")
    _compose(tmp_path)
    assert (tmp_path / "CLAUDE.md").read_text(encoding="utf-8") == "# theirs\n"
    assert MANAGED_GUIDANCE_HEADER in (tmp_path / "AGENTS.md").read_text(encoding="utf-8")


def test_an_opencode_1_compose_s_block_moves_out_of_claude_md(tmp_path: Path) -> None:
    (tmp_path / "CLAUDE.md").write_text("# theirs\n\nmore prose\n", encoding="utf-8")
    probe.seed_version_memo(None, (1, 18, 26))
    _compose(tmp_path)
    assert MANAGED_GUIDANCE_HEADER in (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")
    assert not (tmp_path / "AGENTS.md").exists()

    probe.seed_version_memo(None, (2, 1, 2))
    _compose(tmp_path)

    claude = (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")
    assert MANAGED_GUIDANCE_HEADER not in claude
    assert "# theirs" in claude and "more prose" in claude
    agents = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert extract_managed_guidance(agents).strip() == _staged(tmp_path).strip()


def test_a_block_with_another_body_goes_too(tmp_path: Path) -> None:
    """A guidance block in ``CLAUDE.md`` is an OpenCode 1 compose's whatever
    canon it carries, so one that is not the staged guidance goes as well."""
    _compose(tmp_path)
    foreign = render_managed_guidance("# theirs\n", "an earlier canon")
    (tmp_path / "CLAUDE.md").write_text(foreign, encoding="utf-8")
    _compose(tmp_path)
    assert (tmp_path / "CLAUDE.md").read_text(encoding="utf-8") == "# theirs\n\n"


def test_the_removal_takes_every_block_and_its_newline(tmp_path: Path) -> None:
    """Two blocks with different bodies both go, each with the one newline
    that terminates it; the prose around them stays."""
    first = f"{MANAGED_GUIDANCE_HEADER}\nstaged body\n{MANAGED_GUIDANCE_FOOTER}"
    second = f"{MANAGED_GUIDANCE_HEADER}\nother body\n{MANAGED_GUIDANCE_FOOTER}"
    (tmp_path / "CLAUDE.md").write_text(
        f"before\n\n{first}\n\n{second}\nafter\n", encoding="utf-8"
    )
    assert remove_superseded_guidance_block(tmp_path) is True
    assert (tmp_path / "CLAUDE.md").read_text(encoding="utf-8") == (
        "before\n\n\nafter\n"
    )
    assert remove_superseded_guidance_block(tmp_path) is False


def test_the_user_s_prose_and_the_import_block_stay(tmp_path: Path) -> None:
    """Claude Code's import block is not a guidance block, and an orphaned
    header is prose: both stay with the user's text."""
    import_block = (
        f"{_OPENPHYSICS_IMPORT_BLOCK_HEADER}\n{OPENPHYSICS_CLAUDE_MD_IMPORT}\n"
        f"{_OPENPHYSICS_IMPORT_BLOCK_FOOTER}\n"
    )
    guidance = f"{MANAGED_GUIDANCE_HEADER}\nsome canon\n{MANAGED_GUIDANCE_FOOTER}\n"
    orphan = f"{MANAGED_GUIDANCE_HEADER}\nhalf a block\n"
    (tmp_path / "CLAUDE.md").write_text(
        f"# my rules\n\n{import_block}\n{guidance}\nmore of mine\n{orphan}",
        encoding="utf-8",
    )
    assert remove_superseded_guidance_block(tmp_path) is True
    assert (tmp_path / "CLAUDE.md").read_text(encoding="utf-8") == (
        f"# my rules\n\n{import_block}\n\nmore of mine\n{orphan}"
    )


def test_no_claude_md_is_nothing_to_remove(tmp_path: Path) -> None:
    assert remove_superseded_guidance_block(tmp_path) is False
    assert not (tmp_path / "CLAUDE.md").exists()


@pytest.mark.skipif(os.name != "posix", reason="symlinks")
def test_a_claude_md_that_is_a_link_to_a_third_file_has_the_block_taken_out_there(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "dotfiles-CLAUDE.md"
    outside.write_text(
        render_managed_guidance("# theirs\n", "staged body"), encoding="utf-8"
    )
    (project / "CLAUDE.md").symlink_to(outside)
    assert remove_superseded_guidance_block(project) is True
    assert (project / "CLAUDE.md").is_symlink()
    assert outside.read_text(encoding="utf-8") == "# theirs\n\n"


def _one_file(project: Path, how: str) -> Path:
    """``AGENTS.md`` and ``CLAUDE.md`` as one file, made ``how``; the file
    holds the user's prose."""
    agents, claude = project / "AGENTS.md", project / "CLAUDE.md"
    real = claude if how in ("agents_link", "hard_link") else agents
    real.write_text("# theirs\n", encoding="utf-8")
    if how == "agents_link":
        agents.symlink_to("CLAUDE.md")
    elif how == "claude_link":
        claude.symlink_to("AGENTS.md")
    else:
        os.link(claude, agents)
    return real


@pytest.mark.skipif(os.name != "posix", reason="links")
@pytest.mark.parametrize("how", ["agents_link", "claude_link", "hard_link"])
def test_where_claude_md_is_the_file_agents_md_is_nothing_is_removed(
    tmp_path: Path, how: str
) -> None:
    """The block the compose wrote through one name is not taken out under the
    other, after a compose and after two."""
    real = _one_file(tmp_path, how)
    for _ in range(2):
        assert _target(_compose(tmp_path)).write_policy == "merge"
        text = real.read_text(encoding="utf-8")
        assert text.startswith("# theirs\n")
        assert extract_managed_guidance(text).strip() == _staged(tmp_path).strip()
    assert remove_superseded_guidance_block(tmp_path) is False


@pytest.mark.skipif(os.name != "posix", reason="links")
@pytest.mark.parametrize("how", ["agents_link", "claude_link", "hard_link"])
def test_an_opencode_1_block_in_the_one_file_is_replaced_in_place(
    tmp_path: Path, how: str
) -> None:
    """An OpenCode 1 compose put its block in the one file; the OpenCode 2
    compose replaces it in place and removes nothing."""
    real = _one_file(tmp_path, how)
    probe.seed_version_memo(None, (1, 18, 26))
    _compose(tmp_path)
    probe.seed_version_memo(None, (2, 1, 2))
    _compose(tmp_path)
    bodies = managed_block_bodies(
        real.read_text(encoding="utf-8"), MANAGED_GUIDANCE_HEADER, MANAGED_GUIDANCE_FOOTER
    )
    assert bodies == [_staged(tmp_path).strip("\n")]


def test_nothing_leaves_claude_md_when_agents_md_could_not_be_written(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "CLAUDE.md").write_text("# theirs\n", encoding="utf-8")
    probe.seed_version_memo(None, (1, 18, 26))
    _compose(project)
    claude_before = (project / "CLAUDE.md").read_text(encoding="utf-8")
    assert MANAGED_GUIDANCE_HEADER in claude_before

    # A directory where AGENTS.md is meant: a file the write cannot make.
    (project / "AGENTS.md").mkdir()
    probe.seed_version_memo(None, (2, 1, 2))
    result = _compose(project)

    assert _target(result).write_policy == "manual"
    assert (project / "CLAUDE.md").read_text(encoding="utf-8") == claude_before


def test_a_retry_after_a_write_that_failed_takes_the_earlier_canon_s_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An ``AGENTS.md`` write that fails moves the staging copy on to the new
    canon and leaves the OpenCode 1 block, with the earlier canon, in
    ``CLAUDE.md``; the successful retry takes that block, so the canon ends in
    ``AGENTS.md`` alone."""
    project = tmp_path / "project"
    project.mkdir()
    (project / "CLAUDE.md").write_text("# theirs\n\nmore prose\n", encoding="utf-8")
    probe.seed_version_memo(None, (1, 18, 26))
    _compose(project)
    earlier = _staged(project)
    assert managed_block_bodies(
        (project / "CLAUDE.md").read_text(encoding="utf-8"),
        MANAGED_GUIDANCE_HEADER,
        MANAGED_GUIDANCE_FOOTER,
    ) == [earlier.strip("\n")]

    original = v2_render.render_root_guidance
    monkeypatch.setattr(
        v2_render,
        "render_root_guidance",
        lambda canon_body: original(canon_body) + "A changed canon.\n",
    )
    (project / "AGENTS.md").mkdir()
    probe.seed_version_memo(None, (2, 1, 2))
    assert _target(_compose(project)).write_policy == "manual"
    changed = _staged(project)
    assert changed != earlier
    claude = (project / "CLAUDE.md").read_text(encoding="utf-8")
    assert managed_block_bodies(
        claude, MANAGED_GUIDANCE_HEADER, MANAGED_GUIDANCE_FOOTER
    ) == [earlier.strip("\n")]

    (project / "AGENTS.md").rmdir()
    assert _target(_compose(project)).write_policy == "merge"

    claude = (project / "CLAUDE.md").read_text(encoding="utf-8")
    assert MANAGED_GUIDANCE_HEADER not in claude
    assert claude == "# theirs\n\nmore prose\n\n"
    agents = (project / "AGENTS.md").read_text(encoding="utf-8")
    assert extract_managed_guidance(agents).strip() == changed.strip()


def test_a_latin_1_claude_md_does_not_stop_the_compose(tmp_path: Path) -> None:
    """A ``CLAUDE.md`` that does not decode is left as it is, and the compose
    goes on past the guidance write to its sweeps and the config write."""
    from openphysics.providers.opencode_paths import project_opencode_config_path

    probe.seed_version_memo(None, (1, 18, 26))
    (tmp_path / "CLAUDE.md").write_text("# theirs\n", encoding="utf-8")
    _compose(tmp_path)
    claude = "café ÿ\n".encode("latin-1") + (tmp_path / "CLAUDE.md").read_bytes()
    (tmp_path / "CLAUDE.md").write_bytes(claude)
    project_opencode_config_path(tmp_path).unlink()

    probe.seed_version_memo(None, (2, 1, 2))
    result = _compose(tmp_path)

    assert _target(result).write_policy == "merge"
    assert (tmp_path / "CLAUDE.md").read_bytes() == claude
    agents = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert extract_managed_guidance(agents).strip() == _staged(tmp_path).strip()
    written = project_opencode_config_path(tmp_path).read_text(encoding="utf-8")
    assert '"servers"' in written and '"plugins"' in written


@pytest.mark.parametrize(
    ("major", "target_name"),
    [(1, "AGENTS.md"), (2, "AGENTS.md"), (1, "CLAUDE.md")],
    ids=["opencode-1-agents-md", "opencode-2-agents-md", "opencode-1-claude-md"],
)
def test_a_latin_1_target_is_a_manual_target_and_left_as_it_is(
    tmp_path: Path, major: int, target_name: str
) -> None:
    """The root guidance file that does not decode as UTF-8 is not rewritten:
    its target is ``manual``, the note names the decode error, and the compose
    goes on to the config write."""
    from openphysics.providers.opencode_paths import project_opencode_config_path

    probe.seed_version_memo(None, {1: (1, 18, 26), 2: (2, 1, 2)}[major])
    target = tmp_path / target_name
    latin_1 = "café notes ÿ\n".encode("latin-1")
    target.write_bytes(latin_1)

    result = _compose(tmp_path)

    root_target = _target(result)
    assert root_target.write_policy == "manual"
    assert root_target.destination == str(target)
    assert "'utf-8' codec can't decode" in root_target.compatibility_notes[0]
    assert root_target.compatibility_notes[0].endswith(
        "so the managed guidance block is not installed."
    )
    assert target.read_bytes() == latin_1
    assert project_opencode_config_path(tmp_path).is_file()


@pytest.mark.parametrize(
    "ending", ["\r\n", "\r"], ids=["crlf", "lone_cr"]
)
def test_the_removal_keeps_every_other_byte_and_line_ending(tmp_path: Path, ending: str) -> None:
    block = f"{MANAGED_GUIDANCE_HEADER}\nOLD\nCANON\n{MANAGED_GUIDANCE_FOOTER}".replace("\n", ending)
    before = f"# Mine{ending}{ending}"
    after = f"{ending}more of mine{ending}"
    claude_md = tmp_path / "CLAUDE.md"
    claude_md.write_bytes((before + block + ending + after).encode("utf-8"))
    assert remove_superseded_guidance_block(tmp_path) is True
    assert claude_md.read_bytes() == (before + after).encode("utf-8")
