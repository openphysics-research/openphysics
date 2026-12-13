"""The Python capability's config knob and its two readiness rows.

One row per question. `capability_python_executable` is the host screen — the
base interpreter the environment is *built from*, which is a host dependency
only when the user set an override. `capability_python_venv` is the environment
itself, which the daemon owns, so it is never blocking however wrong it is.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.capabilities import python as python_capability
from openphysics.capabilities.base import screen_availability
from openphysics.capabilities.python import (
    PythonCapability,
    PythonConfig,
    record_venv_create_failure,
)
from openphysics.project import DEFAULT_CONFIG, ProjectPaths


def _rows(paths: ProjectPaths, config: PythonConfig) -> dict[str, object]:
    return {c.id: c for c in PythonCapability(paths, config).readiness_checks()}


def test_the_interpreter_knob_defaults_to_null_and_survives_it() -> None:
    """The install default is null — the backend's own managed build — and an
    unset knob must not become the string `"None"`."""
    assert DEFAULT_CONFIG["capabilities"]["python"]["interpreter"] is None
    assert PythonConfig().interpreter is None
    assert PythonConfig.from_capabilities({}).interpreter is None
    assert PythonConfig.from_capabilities({"python": {}}).interpreter is None
    assert (
        PythonConfig.from_capabilities({"python": {"interpreter": None}}).interpreter
        is None
    )
    assert (
        PythonConfig.from_capabilities(
            {"python": {"interpreter": "/opt/py/bin/python3"}}
        ).interpreter
        == "/opt/py/bin/python3"
    )


def test_with_no_override_the_host_screen_is_ready_and_blocks_nothing(
    tmp_path: Path,
) -> None:
    rows = _rows(ProjectPaths(tmp_path), PythonConfig())
    assert rows["capability_python_executable"].status == "ready"
    assert rows["capability_python_executable"].message == (
        "Python runs on the OpenPhysics runtime's own build for this machine."
    )


def test_a_missing_environment_warns_and_never_screens_the_capability_out(
    tmp_path: Path,
) -> None:
    """The daemon creates the environment, so its absence is work outstanding —
    and screening the capability out over it would remove the Install button
    that repairs it."""
    record_venv_create_failure(tmp_path, None)
    checks = PythonCapability(ProjectPaths(tmp_path), PythonConfig()).readiness_checks()
    venv = next(c for c in checks if c.id == "capability_python_venv")
    assert venv.status == "warning"
    assert venv.message == (
        "The project's Python environment has not been created yet; enable the "
        "Python capability or press Install under Settings → Capabilities."
    )
    assert screen_availability(checks)[0] is True


def test_an_environment_whose_interpreter_no_longer_resolves_warns_with_the_repair(
    tmp_path: Path,
) -> None:
    """`distribution.md` §Uninstall documents this state: removing the backend
    leaves the project venv's interpreter a dangling symlink. It is an
    environment that is there and does not answer, not one that was never
    created, so the row carries the remedy that names `.venv`."""
    interpreter = tmp_path / ".venv" / "bin" / "python"
    interpreter.parent.mkdir(parents=True)
    interpreter.symlink_to("/nonexistent/backend/python")
    assert interpreter.is_symlink() and not interpreter.exists()

    checks = PythonCapability(ProjectPaths(tmp_path), PythonConfig()).readiness_checks()
    venv = next(c for c in checks if c.id == "capability_python_venv")
    assert venv.status == "warning"
    assert venv.message.startswith("The project's Python environment no longer runs.")
    assert screen_availability(checks)[0] is True


def test_an_environment_that_does_not_run_warns_with_the_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    interpreter = tmp_path / ".venv" / "bin" / "python"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("#!/bin/sh\nexit 1\n")
    monkeypatch.setattr(
        python_capability, "probe_executable_usable", lambda *a, **k: False
    )

    checks = PythonCapability(ProjectPaths(tmp_path), PythonConfig()).readiness_checks()
    venv = next(c for c in checks if c.id == "capability_python_venv")
    assert venv.status == "warning"
    assert venv.message == (
        "The project's Python environment no longer runs. Reinstalling "
        "OpenPhysics restores it with its packages; otherwise delete `.venv` "
        "and re-enable the Python capability, or point the interpreter "
        "override at a working Python in Settings → Capabilities."
    )
    assert screen_availability(checks)[0] is True


def test_a_working_environment_reads_ready_and_names_its_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    interpreter = tmp_path / ".venv" / "bin" / "python"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("#!/bin/sh\n")
    monkeypatch.setattr(
        python_capability, "probe_executable_usable", lambda *a, **k: True
    )

    rows = _rows(ProjectPaths(tmp_path), PythonConfig())
    assert rows["capability_python_venv"].status == "ready"
    assert str(interpreter) in rows["capability_python_venv"].message
