"""The session's stand-in ``julia`` (``tests/conftest.py``, ``julia_stand_in``).

It is first on ``PATH`` before any module fixture runs, the Julia capability
reads it as a working interpreter, it refuses everything but ``--version``, and
a child process started with the test's environment finds it. Where the
fixture is not in place it yields ``None`` and these tests skip, quoting
``julia_stand_in_absence``.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from openphysics.capabilities import base as capability_base
from openphysics.capabilities import julia as julia_capability
from openphysics.capabilities.julia import JuliaCapability, JuliaConfig
from openphysics.oscompat import find_executable
from openphysics.project import ProjectPaths
from openphysics.store import ensure_project

_CHILD_BOUND_S = 60.0


@pytest.fixture(scope="module")
def _julia_at_module_scope() -> str | None:
    """What ``julia`` resolves to while this module's fixtures are set up."""
    return shutil.which("julia")


@pytest.fixture
def julia_in_place(
    julia_stand_in: Path | None, julia_stand_in_absence: str | None
) -> Path:
    if julia_stand_in is None:
        pytest.skip(f"the stand-in julia is not in place: {julia_stand_in_absence}")
    return julia_stand_in


def test_a_module_fixture_already_resolves_the_stand_in(
    julia_in_place: Path, _julia_at_module_scope: str | None
) -> None:
    assert _julia_at_module_scope == str(julia_in_place)


def test_the_executable_lookup_resolves_the_stand_in(julia_in_place: Path) -> None:
    assert find_executable("julia") == str(julia_in_place)


def test_the_capability_reads_its_version_and_a_ready_interpreter(
    julia_in_place: Path, julia_stand_in_banner: str, project_root: Path
) -> None:
    payload = julia_capability.get_version()
    assert payload is not None
    assert payload["version"] == julia_stand_in_banner.rsplit(" ", 1)[1]

    for key in [key for key in capability_base._usability_cache if key[0] == str(julia_in_place)]:
        del capability_base._usability_cache[key]
    ensure_project(project_root)
    capability = JuliaCapability(ProjectPaths(project_root), config=JuliaConfig(enabled=True))
    (row,) = [
        check
        for check in capability.readiness_checks()
        if check.id == "capability_julia_executable"
    ]
    assert row.status == "ready", row.message


def test_the_stand_in_refuses_anything_but_its_version(julia_in_place: Path) -> None:
    completed = subprocess.run(
        [str(julia_in_place), "-e", "1"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_CHILD_BOUND_S,
        check=False,
    )
    assert completed.returncode == 1


def test_a_child_process_resolves_the_stand_in(julia_in_place: Path) -> None:
    completed = subprocess.run(
        [sys.executable, "-c", "import shutil; print(shutil.which('julia'))"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_CHILD_BOUND_S,
        check=True,
    )
    assert completed.stdout.strip() == str(julia_in_place)
