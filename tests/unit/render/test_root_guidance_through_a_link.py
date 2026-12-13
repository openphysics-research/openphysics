"""A root guidance file that is a link is written through, on every harness.

The managed region lands in the file the link leads to, inside the project or
outside it, and the link stays; the readiness row reads it there. A link to a
file that is not there yet creates the file where its directory exists. A
link that leads where no file can be written — into a directory that does not
exist, round a loop, to a directory, a pipe or a device — is answered as a
file the write cannot make: the `manual` target with its "could not be
written" note. Where `AGENTS.md` and `CLAUDE.md` are one file, the harness's
region is written into that one file.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from harness_projects import HARNESSES
from harness_projects import Project as _Project
from hostile_files import loop, named_pipe, needs_posix

pytestmark = needs_posix


@pytest.fixture(params=sorted(HARNESSES))
def project(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Project:
    return _Project(tmp_path, monkeypatch, HARNESSES[request.param])


@pytest.mark.parametrize("where", ["inside", "outside"])
def test_a_root_guidance_link_is_written_through_and_stays(project: _Project, where: str) -> None:
    if where == "inside":
        target = project.root / "docs" / "guidance.md"
    else:
        target = project.base / "dotfiles" / "guidance.md"
    target.parent.mkdir(parents=True)
    target.write_text("# theirs\n", encoding="utf-8")
    project.own.symlink_to(target)

    per = project.render()

    assert per.diagnostics == []
    assert project.written(per)
    assert project.own.is_symlink()
    text = target.read_text(encoding="utf-8")
    assert "# theirs" in text and project.harness.installed(text)
    assert project.row().status == "ready"
    outcome = project.action()
    assert not isinstance(outcome, BaseException), outcome
    assert project.own.is_symlink()
    assert project.harness.installed(target.read_text(encoding="utf-8"))


@pytest.mark.parametrize("linked", ["own", "other"])
def test_agents_md_and_claude_md_as_one_file_carry_the_region(
    project: _Project, linked: str
) -> None:
    """``AGENTS.md`` a link to ``CLAUDE.md`` and the reverse: the region is
    written into the one file, and the link stays."""
    link, real = (project.own, project.other) if linked == "own" else (project.other, project.own)
    real.write_text("# theirs\n", encoding="utf-8")
    link.symlink_to(real.name)

    per = project.render()

    assert per.diagnostics == []
    assert project.written(per)
    assert link.is_symlink()
    text = real.read_text(encoding="utf-8")
    assert "# theirs" in text and project.harness.installed(text)
    assert project.row().status == "ready"


def test_a_link_to_a_file_that_is_not_there_yet_creates_it(project: _Project) -> None:
    made = project.root / "docs" / "guidance.md"
    made.parent.mkdir()
    project.own.symlink_to(made)

    per = project.render()

    assert project.written(per)
    assert project.own.is_symlink()
    assert project.harness.installed(made.read_text(encoding="utf-8"))
    assert project.row().status == "ready"


def test_a_link_into_a_directory_that_does_not_exist_is_a_file_it_cannot_write(
    project: _Project,
) -> None:
    project.own.symlink_to(project.root / "missing" / "guidance.md")

    per = project.render()

    assert per.diagnostics == []
    target = project.target(per)
    assert target.write_policy == "manual"
    assert target.compatibility_notes[0] == project.harness.not_written(
        project.own, os.strerror(errno.ENOENT)
    )
    assert project.own.is_symlink()
    assert not (project.root / "missing").exists()


@pytest.mark.parametrize("what", ["directory", "pipe", "device"])
def test_a_link_to_what_is_no_regular_file_is_a_file_it_cannot_write(
    project: _Project, what: str
) -> None:
    if what == "directory":
        leads_to = project.root / "docs"
        leads_to.mkdir()
    elif what == "pipe":
        leads_to = named_pipe(project.base / "pipe")
    else:
        leads_to = Path("/dev/zero")
    project.own.symlink_to(leads_to)

    per = project.render()

    assert per.diagnostics == []
    target = project.target(per)
    assert target.write_policy == "manual"
    assert target.compatibility_notes[0] == project.harness.not_written(
        project.own, "not a regular file"
    )
    assert project.own.is_symlink()
    assert project.row().status == "warning"


def test_a_link_loop_is_read_as_nothing_there_and_cannot_be_written(project: _Project) -> None:
    loop(project.own)

    per = project.render()

    assert per.diagnostics == []
    target = project.target(per)
    assert target.write_policy == "manual"
    assert target.compatibility_notes[0] == project.harness.not_written(
        project.own, os.strerror(errno.ELOOP)
    )
    row = project.row()
    assert row.status == "warning"
    assert project.own.name in row.message and "not" in row.message
    assert project.own.is_symlink()
