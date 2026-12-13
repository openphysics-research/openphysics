"""The executable's readiness row over a path the person named that could not
be inspected.

Where the capability's lookup found no executable and the value it was handed
is a path that could not be inspected, the row is ``blocking`` and says so,
with the system's reason and no remedy. A value with no directory part, a path
that is absent, one through a loop of links, and no value at all give the row
of a missing executable, as before; a lookup that found the executable gives
the ready row whatever was named.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from openphysics.capabilities.base import (
    NamedExecutable,
    host_executable_check,
    screen_availability,
)
from openphysics.capabilities.git import GitCapability, GitConfig
from openphysics.capabilities.julia import JuliaCapability, JuliaConfig
from openphysics.capabilities.latex import LatexCapability, LatexConfig
from openphysics.capabilities.python import PythonCapability, PythonConfig
from openphysics.project import ProjectPaths
from tests.unit.render.hostile_files import (
    failing_stat,
    locked,
    loop,
    needs_enforced_modes,
)

_LONG = "n" * 300


def _row(named: NamedExecutable | None, resolved: str | None = None, usable: bool | None = None):
    return host_executable_check(
        check_id="capability_x_executable",
        label="X interpreter",
        name="xtool",
        resolved=resolved,
        install_hint="Install xtool.",
        usable=usable,
        named=named,
    )


def test_a_named_path_that_could_not_be_inspected_is_blocking_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = tmp_path / "bin" / "xtool"
    failing_stat(monkeypatch, tool)

    row = _row(NamedExecutable(str(tool)))

    assert row.status == "blocking"
    assert row.message == f"X interpreter: {tool} could not be accessed (Input/output error)."
    assert row.remedy is None
    assert screen_availability([row]) == (False, row.message)


def test_a_value_from_the_environment_names_its_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = tmp_path / "bin" / "xtool"
    failing_stat(monkeypatch, tool)

    row = _row(NamedExecutable(str(tool), expanded=True, variable="XTOOL_PATH"))

    assert row.status == "blocking"
    assert row.message == (
        f"X interpreter: {tool}, from the environment variable XTOOL_PATH, "
        "could not be accessed (Input/output error)."
    )


def test_a_name_too_long_is_told_with_the_systems_reason(tmp_path: Path) -> None:
    tool = tmp_path / _LONG / "xtool"

    row = _row(NamedExecutable(str(tool)))

    assert row.message == f"X interpreter: {tool} could not be accessed (File name too long)."


@pytest.mark.parametrize("kind", ["bare name", "absent", "loop", "nothing named"])
def test_other_values_give_the_row_of_a_missing_executable(tmp_path: Path, kind: str) -> None:
    if kind == "bare name":
        named = NamedExecutable("xtool-not-on-path")
    elif kind == "absent":
        named = NamedExecutable(str(tmp_path / "absent" / "xtool"))
    elif kind == "loop":
        named = NamedExecutable(str(loop(tmp_path / "xtool")))
    else:
        named = None

    row = _row(named)

    assert row.status == "blocking"
    assert row.message == "X interpreter (xtool) is not detected on your system."
    assert row.remedy == "Install xtool."


def test_a_lookup_that_found_the_executable_is_ready_whatever_was_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = tmp_path / "bin" / "xtool"
    failing_stat(monkeypatch, tool)

    assert _row(NamedExecutable(str(tool)), resolved="/usr/bin/xtool").status == "ready"
    broken = _row(NamedExecutable(str(tool)), resolved="/usr/bin/xtool", usable=False)
    assert broken.status == "blocking"
    assert "does not run" in broken.message


def test_a_leading_tilde_is_inspected_as_the_lookup_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    failing_stat(monkeypatch, tmp_path / "bin" / "xtool")

    expanded = _row(NamedExecutable("~/bin/xtool", expanded=True))
    as_written = _row(NamedExecutable("~/bin/xtool"))

    assert expanded.message == "X interpreter: ~/bin/xtool could not be accessed (Input/output error)."
    assert as_written.message == "X interpreter (xtool) is not detected on your system."


# --------------------------------------------------------------------------- #
# The capabilities' rows                                                      #
# --------------------------------------------------------------------------- #


def _latex(paths: ProjectPaths, **config) -> list:
    return LatexCapability(paths, LatexConfig(enabled=True, **config)).readiness_checks()


@needs_enforced_modes
def test_latex_names_a_binary_path_it_could_not_inspect(
    project_paths: ProjectPaths, tmp_path: Path
) -> None:
    engine = tmp_path / "tex" / "bin" / "pdflatex"
    engine.parent.mkdir(parents=True)
    engine.write_text("#!/bin/sh\n")
    with locked(tmp_path / "tex"):
        checks = _latex(project_paths, operating_mode="binary", latex_path=str(engine))

    row = checks[0]
    assert row.id == "capability_latex_executable"
    assert row.status == "blocking"
    assert row.message == f"LaTeX engine: {engine} could not be accessed (Permission denied)."
    assert row.remedy is None


def test_latex_names_a_routing_command_it_could_not_inspect(
    project_paths: ProjectPaths, tmp_path: Path
) -> None:
    command = str(tmp_path / _LONG / "route")

    row = _latex(project_paths, operating_mode="script", latex_command=[command, "x"])[0]

    assert row.status == "blocking"
    assert row.message == f"LaTeX engine: {command} could not be accessed (File name too long)."


@pytest.mark.parametrize("mode", ["auto", "script"])
def test_latex_a_path_setting_not_in_force_is_not_named(
    project_paths: ProjectPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    from openphysics.capabilities.latex import version as latex_module

    engine = tmp_path / "tex" / "pdflatex"
    failing_stat(monkeypatch, engine)
    monkeypatch.setattr(latex_module, "find_executable", lambda *a, **k: None)
    command = ["route-not-on-path"] if mode == "script" else None

    row = _latex(
        project_paths, operating_mode=mode, latex_path=str(engine), latex_command=command
    )[0]

    assert row.status == "blocking"
    assert "is not detected on your system." in row.message


def test_latex_a_binary_path_through_a_loop_is_missing(
    project_paths: ProjectPaths, tmp_path: Path
) -> None:
    engine = loop(tmp_path / "pdflatex")

    row = _latex(project_paths, operating_mode="binary", latex_path=str(engine))[0]

    assert row.message == "LaTeX engine (pdflatex) is not detected on your system."


def test_python_names_an_interpreter_it_could_not_inspect(
    project_paths: ProjectPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    interpreter = tmp_path / "py" / "bin" / "python3"
    failing_stat(monkeypatch, interpreter)
    capability = PythonCapability(
        project_paths, PythonConfig(enabled=True, interpreter=str(interpreter))
    )

    row = capability._base_interpreter_check()

    assert row.status == "blocking"
    assert row.message == (
        f"Python interpreter: {interpreter} could not be accessed (Input/output error)."
    )


def test_julia_names_an_interpreter_it_could_not_inspect(
    project_paths: ProjectPaths, tmp_path: Path
) -> None:
    interpreter = tmp_path / _LONG / "julia"
    capability = JuliaCapability(
        project_paths, JuliaConfig(enabled=True, interpreter=str(interpreter))
    )

    row = capability.host_readiness_checks()[0]

    assert row.status == "blocking"
    assert row.message == (
        f"Julia interpreter: {interpreter} could not be accessed (File name too long)."
    )


def test_git_names_an_executable_it_could_not_inspect(
    project_paths: ProjectPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "git" / "bin" / "git"
    failing_stat(monkeypatch, executable)
    capability = GitCapability(project_paths, GitConfig(executable=str(executable)))

    row = capability.host_readiness_checks()[0]

    assert row.status == "blocking"
    assert row.message == f"Git: {executable} could not be accessed (Input/output error)."


def test_git_inspects_the_expanded_executable_path(
    project_paths: ProjectPaths, tilde_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    failing_stat(monkeypatch, tilde_home / "bin" / "git")
    capability = GitCapability(project_paths, GitConfig(executable="~/bin/git"))

    row = capability.host_readiness_checks()[0]

    assert row.message == "Git: ~/bin/git could not be accessed (Input/output error)."


@pytest.mark.skipif(os.name != "posix", reason="POSIX test executables")
def test_git_readiness_and_identity_use_the_project_path(
    project_paths: ProjectPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openphysics.capabilities.git import current_committer_identity

    setting = "tools/git-fixture"
    daemon = tmp_path / "daemon"
    for folder, sentinel in ((daemon, "daemon"), (project_paths.root, "project")):
        executable = folder / setting
        executable.parent.mkdir(parents=True)
        executable.write_text(
            "#!/bin/sh\n"
            "case \"$1\" in\n"
            "rev-parse) echo true ;;\n"
            f"config) echo {sentinel} ;;\n"
            "esac\n"
        )
        executable.chmod(0o755)
    monkeypatch.chdir(daemon)
    config = GitConfig(executable=setting)
    row = GitCapability(project_paths, config).host_readiness_checks()[0]

    assert str(project_paths.root / setting) in row.message
    assert current_committer_identity(project_paths, config=config) == ("project", "project")


@pytest.mark.skipif(os.name != "posix", reason="POSIX test executables")
def test_julia_readiness_install_and_skill_use_the_project_path(
    project_paths: ProjectPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openphysics.capabilities.julia import get_version

    setting = "tools/julia-fixture"
    daemon = tmp_path / "daemon"
    for folder, version in ((daemon, "1.10.0"), (project_paths.root, "1.11.0")):
        executable = folder / setting
        executable.parent.mkdir(parents=True)
        executable.write_text(f"#!/bin/sh\necho 'julia version {version}'\n")
        executable.chmod(0o755)
    monkeypatch.chdir(daemon)
    expected = str(project_paths.root / setting)
    capability = JuliaCapability(project_paths, JuliaConfig(interpreter=setting))
    context = SimpleNamespace(
        paths=project_paths, capabilities={"julia": {"interpreter": setting}},
    )

    assert expected in capability.host_readiness_checks()[0].message
    assert capability.install_package_commands("Symbolics")[0][0] == expected
    assert get_version(context) == {
        "interpreter": expected, "version": "1.11.0", "raw": "julia version 1.11.0",
    }


@pytest.fixture()
def tilde_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The home in a temporary directory, which is also the working directory,
    so that a ``~`` the lookup leaves as written names nothing there."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_latex_inspects_a_binary_path_with_a_tilde_as_its_lookup_expands_it(
    project_paths: ProjectPaths, tilde_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    failing_stat(monkeypatch, tilde_home / "tex" / "pdflatex")

    row = _latex(project_paths, operating_mode="binary", latex_path="~/tex/pdflatex")[0]

    assert row.status == "blocking"
    assert row.message == "LaTeX engine: ~/tex/pdflatex could not be accessed (Input/output error)."


def test_latex_inspects_the_expanded_routing_command(
    project_paths: ProjectPaths, tilde_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    failing_stat(monkeypatch, tilde_home / "route" / "latex-route")

    row = _latex(
        project_paths, operating_mode="script", latex_command=["~/route/latex-route", "x"]
    )[0]

    assert row.status == "blocking"
    assert row.message == (
        "LaTeX engine: ~/route/latex-route could not be accessed (Input/output error)."
    )


def test_python_inspects_the_expanded_interpreter_path(
    project_paths: ProjectPaths, tilde_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    failing_stat(monkeypatch, tilde_home / "py" / "python3")
    capability = PythonCapability(
        project_paths, PythonConfig(enabled=True, interpreter="~/py/python3")
    )

    row = capability._base_interpreter_check()

    assert row.status == "blocking"
    assert row.message == (
        "Python interpreter: ~/py/python3 could not be accessed (Input/output error)."
    )


def test_julia_inspects_the_expanded_interpreter_path(
    project_paths: ProjectPaths, tilde_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    failing_stat(monkeypatch, tilde_home / "jl" / "julia")
    capability = JuliaCapability(
        project_paths, JuliaConfig(enabled=True, interpreter="~/jl/julia")
    )

    row = capability.host_readiness_checks()[0]

    assert row.status == "blocking"
    assert row.message == (
        "Julia interpreter: ~/jl/julia could not be accessed (Input/output error)."
    )


@pytest.mark.parametrize("expanded", [False, True], ids=["as-written", "expanded"])
def test_a_named_value_with_no_directory_part_is_not_inspected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, expanded: bool
) -> None:
    """A bare name is the lookup's to find; the file of that name in the
    working directory is not what was named, whatever its ``stat`` answers."""
    monkeypatch.chdir(tmp_path)
    failing_stat(monkeypatch, Path("xtool"))

    row = _row(NamedExecutable("xtool", expanded=expanded))

    assert row.status == "blocking"
    assert row.message == "X interpreter (xtool) is not detected on your system."
    assert row.remedy == "Install xtool."

