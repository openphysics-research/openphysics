"""``find_executable`` and ``is_executable`` over a path the process cannot
inspect: under a directory it may not search, or with a name too long. The
lookup names no executable, as for a path that is not there, and the check
answers false; neither raises, on any Python the package supports."""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.oscompat import find_executable, is_executable
from tests.unit.render.hostile_files import locked, needs_enforced_modes

_LONG = "n" * 300


def _tool(directory: Path) -> Path:
    tool = directory / "tool"
    directory.mkdir(parents=True, exist_ok=True)
    tool.write_text("#!/bin/sh\n")
    tool.chmod(0o755)
    return tool


@needs_enforced_modes
def test_an_override_under_a_directory_that_cannot_be_searched_names_no_executable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = _tool(tmp_path / "locked")
    monkeypatch.setenv("OPENPHYSICS_TEST_TOOL", str(tool))

    with locked(tmp_path / "locked"):
        explicit = find_executable("tool-not-on-path", explicit_path=str(tool))
        from_environment = find_executable(
            "tool-not-on-path", env_var="OPENPHYSICS_TEST_TOOL"
        )
        executable = is_executable(tool)

    assert explicit is None
    assert from_environment is None
    assert executable is False


def test_an_override_with_a_name_too_long_names_no_executable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = tmp_path / _LONG / "tool"
    monkeypatch.setenv("OPENPHYSICS_TEST_TOOL", str(tool))

    assert find_executable("tool-not-on-path", explicit_path=str(tool)) is None
    assert find_executable("tool-not-on-path", env_var="OPENPHYSICS_TEST_TOOL") is None
    assert is_executable(tool) is False
