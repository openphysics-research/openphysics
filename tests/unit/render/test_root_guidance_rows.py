"""The root guidance rows over a file the compose cannot write.

Four rows read the root guidance file — Codex's, OpenCode's on each major and
Claude Code's — and where the managed region or the import line is absent they
ask what the compose's write would meet: a file they cannot read, or the dry
run of the replacement. A read-only file, a directory at the path, a file over
the harness-file bound and a read-only directory with no file each give the row
that names the file and the reason, with the edit by hand as its remedy. A file
that holds the current region reads as before, whatever its mode; one whose
block differs from the generated bundle says, on Codex and OpenCode, that the
file cannot be written; a writable file in a read-only directory reads as one
the compose can write.
"""

from __future__ import annotations

import copy
import os
import stat
from pathlib import Path

import pytest

from hostile_files import ROOT, over_bound

from openphysics.adapters import regenerate
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.claude_code.setup_actions import OPENPHYSICS_CLAUDE_MD_IMPORT

pytestmark = pytest.mark.skipif(
    os.name != "posix" or ROOT, reason="needs file modes that bind"
)

_ROWS = [
    "codex",
    "opencode",
    pytest.param("opencode2", marks=pytest.mark.opencode_major(2)),
    "claude_code",
]
_INLINING = [
    "codex",
    "opencode",
    pytest.param("opencode2", marks=pytest.mark.opencode_major(2)),
]


def _file_name(harness: str) -> str:
    return "CLAUDE.md" if harness == "claude_code" else "AGENTS.md"


def _staging(project: Path, harness: str) -> Path:
    if harness == "codex":
        return project / ".openphysics" / "generated" / "codex" / "AGENTS.md"
    return project / ".openphysics" / "generated" / "opencode" / "root_guidance.md"


def _row(project: Path, harness: str, tmp_path: Path):
    if harness == "codex":
        from openphysics.providers.codex import CodexAdapter

        return CodexAdapter(codex_home=tmp_path / "codex-home")._root_guidance_check(project)
    if harness == "claude_code":
        from openphysics.providers.claude_code import ClaudeCodeAdapter

        return ClaudeCodeAdapter(claude_home=tmp_path / "claude-home")._root_guidance_check(
            project
        )
    if harness == "opencode":
        from openphysics.providers.opencode import readiness

        return readiness._root_guidance_check(project, env={})
    from openphysics.providers.opencode.v2 import readiness as v2_readiness

    return v2_readiness._root_guidance_check(project, env={})


def _compose(project: Path, harness: str) -> None:
    config = copy.deepcopy(DEFAULT_CONFIG)
    staff = [m for m in config["staff"] if m.get("slot") == "main"]
    regenerate(
        project,
        staff=staff,
        capabilities=config["capabilities"],
        harnesses=("opencode" if harness == "opencode2" else harness,),
    )


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    (project / ".openphysics").mkdir(parents=True)
    return project


def _expected(project: Path, harness: str, reason: str, *, differs: bool = False):
    path = project / _file_name(harness)
    if harness == "claude_code":
        return (
            f"OpenPhysics root guidance is not imported by {path}, and the file "
            f"cannot be written ({reason}).",
            f"Make {path} a file OpenPhysics can write and recompose, or add the "
            f"line `{OPENPHYSICS_CLAUDE_MD_IMPORT}` to it by hand.",
        )
    opening = (
        f"The OpenPhysics guidance block in {path} differs from the generated bundle"
        if differs
        else f"OpenPhysics root guidance is not installed in {path}"
    )
    return (
        f"{opening}, and the file cannot be written ({reason}).",
        f"Make {path} a file OpenPhysics can write and recompose, or install the "
        f"block by hand from {_staging(project, harness)}, between the OpenPhysics "
        "guidance markers.",
    )


def _read_only_file(project: Path, harness: str) -> None:
    path = project / _file_name(harness)
    path.write_text("# mine\n", encoding="utf-8")
    path.chmod(0o444)


def _directory(project: Path, harness: str) -> None:
    (project / _file_name(harness)).mkdir()


def _over_bound(project: Path, harness: str) -> None:
    over_bound(project / _file_name(harness))


def _read_only_directory(project: Path, harness: str) -> None:
    project.chmod(0o555)


_CASES = {
    "read_only_file": (_read_only_file, os.strerror(13)),
    "directory": (_directory, "not a regular file"),
    "over_bound": (_over_bound, "larger than 16 MiB"),
    "read_only_directory": (_read_only_directory, os.strerror(13)),
}


@pytest.mark.parametrize("harness", _ROWS)
@pytest.mark.parametrize("case", sorted(_CASES))
def test_a_file_the_compose_cannot_write_gives_the_row_that_says_so(
    tmp_path: Path, harness: str, case: str
) -> None:
    project = _project(tmp_path)
    make, reason = _CASES[case]
    make(project, harness)
    try:
        row = _row(project, harness, tmp_path)
    finally:
        project.chmod(stat.S_IRWXU)
        target = project / _file_name(harness)
        if target.is_file():
            target.chmod(stat.S_IRWXU)
    message, remedy = _expected(project, harness, reason)
    assert row.status == "warning"
    assert (row.message, row.remedy) == (message, remedy)


@pytest.mark.parametrize("harness", _ROWS)
def test_a_read_only_file_that_holds_the_region_gives_the_row_it_gave(
    tmp_path: Path, harness: str
) -> None:
    project = _project(tmp_path)
    _compose(project, harness)
    path = project / _file_name(harness)
    before = _row(project, harness, tmp_path)
    path.chmod(0o444)
    try:
        after = _row(project, harness, tmp_path)
    finally:
        path.chmod(stat.S_IRWXU)
    assert before.status == "ready"
    assert (after.status, after.message, after.remedy) == (
        before.status,
        before.message,
        before.remedy,
    )


@pytest.mark.parametrize("harness", _INLINING)
def test_a_read_only_file_whose_block_differs_gives_the_row_that_says_so(
    tmp_path: Path, harness: str
) -> None:
    project = _project(tmp_path)
    _compose(project, harness)
    _staging(project, harness).write_text("A LATER COMPOSITION\n", encoding="utf-8")
    path = project / _file_name(harness)
    writable = _row(project, harness, tmp_path)
    path.chmod(0o444)
    try:
        row = _row(project, harness, tmp_path)
    finally:
        path.chmod(stat.S_IRWXU)
    assert "recompose to realign it" in writable.message
    message, remedy = _expected(project, harness, os.strerror(13), differs=True)
    assert row.status == "warning"
    assert (row.message, row.remedy) == (message, remedy)


@pytest.mark.parametrize("harness", _ROWS)
def test_a_writable_file_in_a_read_only_directory_reads_as_writable_and_is_written(
    tmp_path: Path, harness: str
) -> None:
    project = _project(tmp_path)
    _compose(project, harness)
    path = project / _file_name(harness)
    path.write_text("# mine\n", encoding="utf-8")
    writable = _row(project, harness, tmp_path)
    project.chmod(0o555)
    try:
        row = _row(project, harness, tmp_path)
        _compose(project, harness)
        after = _row(project, harness, tmp_path)
    finally:
        project.chmod(stat.S_IRWXU)
    assert row.status == "warning"
    assert "cannot be written" not in row.message
    assert (row.message, row.remedy) == (writable.message, writable.remedy)
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# mine\n")
    assert after.status == "ready"


@pytest.mark.parametrize("harness", _INLINING)
def test_a_writable_file_whose_block_differs_in_a_read_only_directory_is_realigned(
    tmp_path: Path, harness: str
) -> None:
    project = _project(tmp_path)
    _compose(project, harness)
    path = project / _file_name(harness)
    staged = _staging(project, harness).read_text(encoding="utf-8")
    _staging(project, harness).write_text("A LATER COMPOSITION\n", encoding="utf-8")
    project.chmod(0o555)
    try:
        row = _row(project, harness, tmp_path)
        _staging(project, harness).write_text(staged, encoding="utf-8")
        path.write_text(
            path.read_text(encoding="utf-8").replace(staged.strip(), "AN EARLIER BODY"),
            encoding="utf-8",
        )
        _compose(project, harness)
        after = _row(project, harness, tmp_path)
    finally:
        project.chmod(stat.S_IRWXU)
    assert row.status == "warning"
    assert "recompose to realign it" in row.message
    assert "cannot be written" not in row.message
    assert "AN EARLIER BODY" not in path.read_text(encoding="utf-8")
    assert after.status == "ready"
