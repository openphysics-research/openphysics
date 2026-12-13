"""Mathematica and Maple over a path the person configured or the agent passed
that the process cannot inspect.

Such a path is not used. Where a person reads what became of it (the
executable's row, the trusted libraries' row, a script), the row or the error
says that it could not be inspected, with the system's reason; a path through
a loop of links, and one that is absent, read as missing, as before. No kernel
is started: every launcher here is absent or cannot be inspected.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from openphysics.capabilities.maple import MapleCapability, MapleConfig, MapleKernelBackend
from openphysics.capabilities.mathematica import (
    MathematicaCapability,
    MathematicaConfig,
    WolframScriptBackend,
)
from tests.unit.render.hostile_files import failing_stat, locked, loop, needs_enforced_modes

_LONG = "n" * 300


def _mathematica(project_paths, **config) -> MathematicaCapability:
    config.setdefault("operating_mode", "binary")
    config.setdefault("wolframscript_path", "/missing/wolframscript")
    config.setdefault("sandbox_enabled", False)
    config.setdefault("restricted_symbols", ["Run"])
    config.setdefault("ram_limit_mb", 0)
    return MathematicaCapability(project_paths, MathematicaConfig(enabled=True, **config))


def _maple(project_paths, **config) -> MapleCapability:
    config.setdefault("operating_mode", "binary")
    config.setdefault("maple_path", "/missing/maple")
    config.setdefault("sandbox_enabled", False)
    config.setdefault("ram_limit_mb", 0)
    return MapleCapability(project_paths, MapleConfig(enabled=True, **config))


def _rows(capability) -> dict:
    return {check.id: check for check in capability.readiness_checks()}


# --------------------------------------------------------------------------- #
# The trusted libraries' row                                                  #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("make", [_mathematica, _maple])
def test_a_trusted_directory_that_could_not_be_inspected_is_told_alone(
    project_paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make
) -> None:
    libraries = tmp_path / "libs"
    libraries.mkdir()
    capability = make(project_paths, trusted_library_dirs=[str(libraries)])
    failing_stat(monkeypatch, libraries)

    row = next(check for key, check in _rows(capability).items() if key.endswith("_libraries"))

    assert row.status == "warning"
    assert row.message == (
        "Trusted library directories that could not be accessed: "
        f"{libraries} (Input/output error)"
    )


@pytest.mark.parametrize("make", [_mathematica, _maple])
def test_a_missing_directory_beside_one_that_could_not_be_inspected_gives_both(
    project_paths, tmp_path: Path, make
) -> None:
    unreadable = str(tmp_path / _LONG / "libs")
    missing = str(tmp_path / "missing")
    capability = make(project_paths, trusted_library_dirs=[unreadable, missing])

    row = next(check for key, check in _rows(capability).items() if key.endswith("_libraries"))

    assert row.status == "warning"
    assert row.message == (
        f"Missing trusted library directories: {missing}. "
        f"Trusted library directories that could not be accessed: {unreadable} "
        "(File name too long)"
    )


# --------------------------------------------------------------------------- #
# run_script                                                                  #
# --------------------------------------------------------------------------- #


def _wolfram_backend(project_paths) -> WolframScriptBackend:
    return WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            operating_mode="binary",
            wolframscript_path="/missing/wolframscript",
            sandbox_enabled=True,
            restricted_symbols=["Run"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )


def _maple_backend(project_paths) -> MapleKernelBackend:
    return MapleKernelBackend(
        project_paths,
        MapleConfig(
            operating_mode="binary",
            maple_path="/missing/maple",
            sandbox_enabled=False,
            ram_limit_mb=0,
            timeout_seconds=0,
        ),
    )


_BACKENDS = [(_wolfram_backend, "input.wl"), (_maple_backend, "input.mpl")]


@pytest.mark.asyncio
@pytest.mark.parametrize(("make", "name"), _BACKENDS)
async def test_a_script_that_can_be_inspected_but_not_read(
    project_paths, chmod, make, name: str,
) -> None:
    script = project_paths.root / name
    script.write_text("1 + 1\n")
    chmod(script, 0)
    assert script.is_file()

    result = await make(project_paths).run_script(name)

    assert result.success is False
    assert result.error == f"Script {name} could not be accessed (Permission denied)."


@pytest.mark.parametrize("mode", ["binary", "auto"])
def test_maple_reports_a_kernel_directory_it_cannot_search(
    project_paths, tmp_path: Path, chmod, monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    root = tmp_path / "install"
    bindir = root / "bin.X86_64_LINUX"
    bindir.mkdir(parents=True)
    (bindir / "cmaple").touch()
    chmod(bindir, 0)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("MAPLE", str(root))
    capability = _maple(project_paths, operating_mode=mode, maple_path=str(root))

    row = _rows(capability)["capability_maple_executable"]

    assert row.status == "blocking"
    assert row.message == (
        f"Maple kernel directory {bindir} could not be accessed (Permission denied)."
    )


@pytest.mark.parametrize("direct", [True, False])
def test_maple_reports_a_kernel_without_execute_permission(
    project_paths, tmp_path: Path, chmod, direct: bool,
) -> None:
    install = tmp_path / "install"
    kernel = install / "bin.X86_64_LINUX" / "cmaple"
    kernel.parent.mkdir(parents=True)
    kernel.touch()
    chmod(kernel, 0)
    capability = _maple(project_paths, maple_path=str(kernel if direct else install))

    row = _rows(capability)["capability_maple_executable"]

    assert row.status == "blocking"
    assert row.message == f"Maple kernel {kernel} is not executable (no execute permission)."


@pytest.mark.asyncio
@pytest.mark.parametrize(("make", "name"), _BACKENDS)
async def test_a_script_that_could_not_be_inspected_is_told(
    project_paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make, name: str
) -> None:
    script = tmp_path / "scripts" / name
    script.parent.mkdir()
    script.write_text("1 + 1\n")
    backend = make(project_paths)
    failing_stat(monkeypatch, script)

    result = await backend.run_script(str(script))

    assert result.success is False
    assert result.error == f"Script {script} could not be accessed (Input/output error)."


@needs_enforced_modes
@pytest.mark.asyncio
@pytest.mark.parametrize(("make", "name"), _BACKENDS)
async def test_a_script_under_a_directory_that_cannot_be_searched_is_told(
    project_paths, tmp_path: Path, make, name: str
) -> None:
    script = tmp_path / "locked" / name
    script.parent.mkdir()
    script.write_text("1 + 1\n")
    backend = make(project_paths)

    with locked(tmp_path / "locked"):
        result = await backend.run_script(str(script))

    assert result.success is False
    assert result.error == f"Script {script} could not be accessed (Permission denied)."


# --------------------------------------------------------------------------- #
# The executable's row                                                        #
# --------------------------------------------------------------------------- #


def test_mathematica_names_a_routing_command_it_could_not_inspect_in_both_places(
    project_paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    command = tmp_path / "route" / "wolframscript-route"
    failing_stat(monkeypatch, command)
    capability = _mathematica(
        project_paths, operating_mode="script", wolframscript_command=[str(command), "-x"]
    )
    message = (
        f"Mathematica executable: {command} could not be accessed (Input/output error)."
    )

    screened = capability.host_screening_checks()[0]
    row = _rows(capability)["capability_mathematica_executable"]

    for check in (screened, row):
        assert check.status == "blocking"
        assert check.message == message
        assert check.remedy is None


def test_maple_names_a_routing_command_it_could_not_inspect(
    project_paths, tmp_path: Path
) -> None:
    command = str(tmp_path / _LONG / "maple-route")
    capability = _maple(project_paths, operating_mode="script", maple_command=[command, "-x"])

    row = _rows(capability)["capability_maple_executable"]

    assert row.status == "blocking"
    assert row.message == f"Maple executable: {command} could not be accessed (File name too long)."


# --------------------------------------------------------------------------- #
# A configured path under a directory that cannot be searched                 #
# --------------------------------------------------------------------------- #


@pytest.fixture()
def no_launchers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Nothing on PATH, and no environment override set."""
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    for name in ("WOLFRAMSCRIPT_PATH", "WOLFRAMSCRIPT", "MAPLE"):
        monkeypatch.delenv(name, raising=False)


@needs_enforced_modes
@pytest.mark.asyncio
async def test_mathematica_over_a_launcher_and_libraries_it_cannot_inspect(
    project_paths, tmp_path: Path, no_launchers: None
) -> None:
    from openphysics.capabilities.mathematica import get_version

    launcher = tmp_path / "locked" / "wolframscript"
    libraries = tmp_path / "locked" / "libs"
    libraries.mkdir(parents=True)
    launcher.write_text("#!/bin/sh\nexit 97\n")
    capability = _mathematica(
        project_paths, wolframscript_path=str(launcher), trusted_library_dirs=[str(libraries)]
    )
    config = capability.config

    with locked(tmp_path / "locked"):
        effective = config.effective_library_dirs()
        screened = capability.host_screening_checks()[0]
        rows = _rows(capability)
        version = get_version(config=config)
        result = await capability.evaluate("1 + 1")

    told = f"Mathematica executable: {launcher} could not be accessed (Permission denied)."
    assert effective == []
    assert screened.status == "blocking" and screened.message == told
    assert rows["capability_mathematica_executable"].message == told
    assert rows["capability_mathematica_executable"].status == "blocking"
    assert rows["capability_mathematica_libraries"].message == (
        f"Trusted library directories that could not be accessed: {libraries} "
        "(Permission denied)"
    )
    assert version is None
    assert result.success is False
    assert result.error == "wolframscript executable not found"


def test_mathematica_over_a_launcher_it_could_not_access_is_unavailable_and_offers_no_tools(
    project_paths, tmp_path: Path, no_launchers: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A launcher the process cannot access is one it cannot run: the
    capability is screened out, as over a launcher that is missing."""
    launcher = tmp_path / "tools" / "wolframscript"
    failing_stat(monkeypatch, launcher)
    capability = _mathematica(project_paths, wolframscript_path=str(launcher))
    declared = tuple(
        tool for tool in capability.definition.tool_surface if tool.surface == "mcp"
    )

    assert declared
    assert capability.available() is False
    assert capability.mcp_tools() == ()


@needs_enforced_modes
@pytest.mark.parametrize("variable", ["WOLFRAMSCRIPT_PATH", "WOLFRAMSCRIPT"])
def test_mathematica_names_an_environment_override_it_cannot_inspect(
    project_paths, tmp_path: Path, no_launchers: None, monkeypatch: pytest.MonkeyPatch,
    variable: str,
) -> None:
    launcher = tmp_path / "locked" / "wolframscript"
    launcher.parent.mkdir()
    monkeypatch.setenv(variable, str(launcher))
    capability = _mathematica(project_paths, operating_mode="auto", wolframscript_path=None)

    with locked(tmp_path / "locked"):
        screened = capability.host_screening_checks()[0]

    assert screened.status == "blocking"
    assert screened.message == (
        f"Mathematica executable: {launcher}, from the environment variable {variable}, "
        "could not be accessed (Permission denied)."
    )


def test_mathematica_names_only_the_environment_override_its_lookup_reads(
    project_paths, tmp_path: Path, no_launchers: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = tmp_path / "absent" / "wolframscript"
    second = tmp_path / _LONG / "wolframscript"
    monkeypatch.setenv("WOLFRAMSCRIPT_PATH", str(first))
    monkeypatch.setenv("WOLFRAMSCRIPT", str(second))
    capability = _mathematica(project_paths, operating_mode="auto", wolframscript_path=None)

    screened = capability.host_screening_checks()[0]

    assert screened.message == "Mathematica executable (wolframscript) is not detected on your system."


@pytest.mark.parametrize("mode", ["auto", "script"])
def test_mathematica_does_not_name_a_path_setting_not_in_force(
    project_paths, tmp_path: Path, no_launchers: None, mode: str
) -> None:
    launcher = str(tmp_path / _LONG / "wolframscript")
    command = ["route-not-on-path"] if mode == "script" else None
    capability = _mathematica(
        project_paths,
        operating_mode=mode,
        wolframscript_path=launcher,
        wolframscript_command=command,
    )

    screened = capability.host_screening_checks()[0]

    assert screened.message == "Mathematica executable (wolframscript) is not detected on your system."


def test_mathematica_inspects_a_tilde_as_its_lookup_expands_it(
    project_paths, tmp_path: Path, no_launchers: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    failing_stat(monkeypatch, tmp_path / "tools" / "wolframscript")
    capability = _mathematica(project_paths, wolframscript_path="~/tools/wolframscript")

    screened = capability.host_screening_checks()[0]

    assert screened.message == (
        "Mathematica executable: ~/tools/wolframscript could not be accessed "
        "(Input/output error)."
    )


@pytest.fixture()
def tilde_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The home in a temporary directory, which is also the working directory,
    so that a ``~`` the lookup leaves as written names nothing there."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_mathematica_inspects_the_expanded_routing_command(
    project_paths, tilde_home: Path, no_launchers: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    failing_stat(monkeypatch, tilde_home / "route" / "wolframscript-route")
    capability = _mathematica(
        project_paths,
        operating_mode="script",
        wolframscript_command=["~/route/wolframscript-route", "-x"],
    )

    screened = capability.host_screening_checks()[0]

    assert screened.status == "blocking"
    assert screened.message == (
        "Mathematica executable: ~/route/wolframscript-route could not be accessed "
        "(Input/output error)."
    )


@pytest.mark.skipif(os.name != "posix", reason="POSIX test executables")
@pytest.mark.parametrize("mode", ["script", "binary"])
def test_mathematica_screens_and_resolves_paths_from_the_project(
    project_paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    setting = "tools/wolfram-fixture"
    daemon = tmp_path / "daemon"
    for folder in (daemon, project_paths.root):
        executable = folder / setting
        executable.parent.mkdir(parents=True)
        executable.touch()
        executable.chmod(0o755)
    monkeypatch.chdir(daemon)
    capability = _mathematica(
        project_paths, operating_mode=mode, wolframscript_path=setting,
        wolframscript_command=[setting, "argument"],
    )
    expected = str(project_paths.root / setting)

    assert expected in capability.host_screening_checks()[0].message
    assert capability.backend.resolve_executable() == expected


@pytest.mark.parametrize("variable", ["WOLFRAMSCRIPT_PATH", "WOLFRAMSCRIPT"])
def test_mathematica_inspects_an_environment_override_with_a_tilde_as_its_lookup_expands_it(
    project_paths, tilde_home: Path, no_launchers: None, monkeypatch: pytest.MonkeyPatch,
    variable: str,
) -> None:
    failing_stat(monkeypatch, tilde_home / "tools" / "wolframscript")
    monkeypatch.setenv(variable, "~/tools/wolframscript")
    capability = _mathematica(project_paths, operating_mode="auto", wolframscript_path=None)

    screened = capability.host_screening_checks()[0]

    assert screened.status == "blocking"
    assert screened.message == (
        f"Mathematica executable: ~/tools/wolframscript, from the environment variable "
        f"{variable}, could not be accessed (Input/output error)."
    )


def test_maple_inspects_a_kernel_path_with_a_tilde_as_its_lookup_expands_it(
    project_paths, tilde_home: Path, no_launchers: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    failing_stat(monkeypatch, tilde_home / "maple" / "cmaple")
    capability = _maple(project_paths, maple_path="~/maple/cmaple")

    row = _rows(capability)["capability_maple_executable"]

    assert row.status == "blocking"
    assert row.message == (
        "Maple executable: ~/maple/cmaple could not be accessed (Input/output error)."
    )


def test_maple_inspects_maple_with_a_tilde_as_its_lookup_expands_it(
    project_paths, tilde_home: Path, no_launchers: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    failing_stat(monkeypatch, tilde_home / "maple2026")
    monkeypatch.setenv("MAPLE", "~/maple2026")
    capability = _maple(project_paths, operating_mode="auto", maple_path=None)

    row = _rows(capability)["capability_maple_executable"]

    assert row.status == "blocking"
    assert row.message == (
        "Maple executable: ~/maple2026, from the environment variable MAPLE, could not "
        "be accessed (Input/output error)."
    )


def test_maple_inspects_the_expanded_routing_command(
    project_paths, tilde_home: Path, no_launchers: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    failing_stat(monkeypatch, tilde_home / "route" / "maple-route")
    capability = _maple(
        project_paths, operating_mode="script", maple_command=["~/route/maple-route", "-x"]
    )

    row = _rows(capability)["capability_maple_executable"]

    assert row.status == "blocking"
    assert row.message == (
        "Maple executable: ~/route/maple-route could not be accessed (Input/output error)."
    )


@pytest.mark.parametrize("make", [_mathematica, _maple])
def test_the_libraries_row_names_the_directories_it_could_not_inspect_in_order(
    project_paths, tmp_path: Path, make
) -> None:
    first = str(tmp_path / _LONG / "a-libs")
    second = str(tmp_path / _LONG / "b-libs")
    capability = make(project_paths, trusted_library_dirs=[second, first])

    row = next(check for key, check in _rows(capability).items() if key.endswith("_libraries"))

    assert row.message == (
        "Trusted library directories that could not be accessed: "
        f"{first} (File name too long), {second} (File name too long)"
    )


@needs_enforced_modes
def test_maple_over_a_kernel_path_and_libraries_it_cannot_inspect(
    project_paths, tmp_path: Path, no_launchers: None
) -> None:
    from openphysics.capabilities.maple_paths import resolve_maple_kernel

    install = tmp_path / "locked" / "maple2026"
    kernel = install / "bin.X86_64_LINUX" / "cmaple"
    kernel.parent.mkdir(parents=True)
    kernel.write_text("#!/bin/sh\nexit 97\n")
    libraries = tmp_path / "locked" / "libs"
    libraries.mkdir()
    capability = _maple(
        project_paths, maple_path=str(kernel), trusted_library_dirs=[str(libraries)]
    )

    with locked(tmp_path / "locked"):
        resolved = resolve_maple_kernel(str(kernel))
        effective = capability.config.effective_library_dirs()
        rows = _rows(capability)

    assert resolved is None
    assert effective == []
    assert rows["capability_maple_executable"].status == "blocking"
    assert rows["capability_maple_executable"].message == (
        f"Maple executable: {kernel} could not be accessed (Permission denied)."
    )
    assert rows["capability_maple_libraries"].message == (
        f"Trusted library directories that could not be accessed: {libraries} "
        "(Permission denied)"
    )


@needs_enforced_modes
def test_maple_names_a_maple_root_it_cannot_inspect(
    project_paths, tmp_path: Path, no_launchers: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openphysics.capabilities.maple_paths import resolve_maple_kernel

    install = tmp_path / "locked" / "maple2026"
    (install / "bin.X86_64_LINUX").mkdir(parents=True)
    (install / "bin.X86_64_LINUX" / "cmaple").write_text("#!/bin/sh\nexit 97\n")
    monkeypatch.setenv("MAPLE", str(install))
    capability = _maple(project_paths, operating_mode="auto", maple_path=None)

    with locked(tmp_path / "locked"):
        resolved = resolve_maple_kernel(None)
        row = _rows(capability)["capability_maple_executable"]

    assert resolved is None
    assert row.status == "blocking"
    assert row.message == (
        f"Maple executable: {install}, from the environment variable MAPLE, could not "
        "be accessed (Permission denied)."
    )


@needs_enforced_modes
def test_a_kernel_under_a_macos_install_root_that_cannot_be_searched_is_no_candidate(
    tmp_path: Path,
) -> None:
    from openphysics.capabilities.mathematica_paths import discover_wolfram_kernel_candidates
    from openphysics.oscompat import detect_platform_profile

    profile = detect_platform_profile({}, home=tmp_path / "home", system="Darwin")
    bundle = tmp_path / "Applications" / "Mathematica.app"
    kernel = bundle / "Contents" / "MacOS" / "WolframKernel"
    kernel.parent.mkdir(parents=True)
    kernel.write_text("#!/bin/sh\nexit 97\n")

    with locked(bundle):
        candidates = discover_wolfram_kernel_candidates(
            profile=profile, roots=(tmp_path / "Applications",), existing_only=True
        )

    assert candidates == []


# --------------------------------------------------------------------------- #
# A loop of links                                                             #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("make", [_mathematica, _maple])
def test_a_trusted_directory_through_a_loop_of_links_is_missing(
    project_paths, tmp_path: Path, make
) -> None:
    looping = str(loop(tmp_path / "libs"))
    capability = make(project_paths, trusted_library_dirs=[looping])

    row = next(check for key, check in _rows(capability).items() if key.endswith("_libraries"))

    assert row.message == f"Missing trusted library directories: {looping}"
    assert capability.config.effective_library_dirs() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("make", "name"), _BACKENDS)
async def test_a_script_through_a_loop_of_links_or_absent_is_not_found(
    project_paths, tmp_path: Path, make, name: str
) -> None:
    backend = make(project_paths)
    looping = str(loop(tmp_path / name))
    absent = str(tmp_path / "absent" / name)

    through_loop = await backend.run_script(looping)
    missing = await backend.run_script(absent)

    assert through_loop.error == f"Script not found: {looping}"
    assert missing.error == f"Script not found: {absent}"


@pytest.mark.asyncio
@pytest.mark.parametrize(("make", "name"), _BACKENDS)
async def test_a_script_path_that_is_a_directory_is_not_found(
    project_paths, tmp_path: Path, no_launchers: None, make, name: str
) -> None:
    folder = tmp_path / "scripts" / name
    folder.mkdir(parents=True)
    backend = make(project_paths)

    result = await backend.run_script(str(folder))

    assert result.success is False
    assert result.error == f"Script not found: {folder}"


def test_a_maple_path_through_a_loop_of_links_names_no_kernel(
    project_paths, tmp_path: Path, no_launchers: None
) -> None:
    from openphysics.capabilities.maple_paths import resolve_maple_kernel

    looping = str(loop(tmp_path / "maple"))
    capability = _maple(project_paths, maple_path=looping)

    assert resolve_maple_kernel(looping) is None
    assert _rows(capability)["capability_maple_executable"].message == (
        "Maple executable (cmaple) is not detected on your system."
    )


# --------------------------------------------------------------------------- #
# A trusted directory that cannot be listed (Mathematica's discovery)         #
# --------------------------------------------------------------------------- #


def _library(folder: Path) -> Path:
    """A library at ``folder``: a folder with its own ``<name>.m``."""
    folder.mkdir(parents=True)
    (folder / f"{folder.name}.m").write_text(f'BeginPackage["{folder.name}`"]\nEndPackage[]\n')
    return folder


def _names(libraries) -> list[str]:
    return [library.name for library in libraries]


@needs_enforced_modes
@pytest.mark.asyncio
async def test_a_trusted_directory_that_cannot_be_listed_holds_no_library_until_it_can(
    project_paths, tmp_path: Path
) -> None:
    root = tmp_path / "libs"
    _library(root / "Foo")
    backend = _mathematica(project_paths, trusted_library_dirs=[str(root)]).backend

    with locked(root, 0o311):
        while_unlistable = await backend.list_libraries()
    afterwards = await backend.list_libraries()

    assert while_unlistable == []
    assert _names(afterwards) == ["Foo"]


@needs_enforced_modes
@pytest.mark.asyncio
async def test_a_trusted_directory_that_is_itself_a_library_is_found_unlisted(
    project_paths, tmp_path: Path
) -> None:
    root = _library(tmp_path / "selflib")
    backend = _mathematica(project_paths, trusted_library_dirs=[str(root)]).backend

    with locked(root, 0o311):
        found = await backend.list_libraries()

    assert _names(found) == ["selflib"]


@needs_enforced_modes
@pytest.mark.asyncio
async def test_a_folder_that_cannot_be_listed_is_passed_over_beside_a_library(
    project_paths, tmp_path: Path
) -> None:
    root = tmp_path / "libs"
    _library(root / "Good")
    _library(root / "Shut" / "Inner")
    _library(root / "Closed" / "Inner")
    backend = _mathematica(project_paths, trusted_library_dirs=[str(root)]).backend

    with locked(root / "Shut", 0o311), locked(root / "Closed"):
        found = await backend.list_libraries()

    assert _names(found) == ["Good"]


@needs_enforced_modes
@pytest.mark.asyncio
async def test_a_collection_that_cannot_be_listed_is_found_once_it_can(
    project_paths, tmp_path: Path
) -> None:
    """A discovery that passed over a folder inside the trusted directory is
    not kept either: the next call lists that folder again."""
    root = tmp_path / "libs"
    _library(root / "Good")
    _library(root / "Coll" / "Inner")
    backend = _mathematica(project_paths, trusted_library_dirs=[str(root)]).backend

    with locked(root / "Coll", 0o311):
        while_unlistable = await backend.list_libraries()
    afterwards = await backend.list_libraries()

    assert _names(while_unlistable) == ["Good"]
    assert _names(afterwards) == ["Coll", "Good"]


@needs_enforced_modes
@pytest.mark.asyncio
async def test_an_evaluation_over_a_directory_that_cannot_be_listed_reaches_the_launcher(
    project_paths, tmp_path: Path
) -> None:
    root = tmp_path / "libs"
    _library(root / "Foo")
    marker = tmp_path / "launched"
    launcher = tmp_path / "bin" / "wolframscript"
    launcher.parent.mkdir()
    launcher.write_text(f"#!/bin/sh\necho launched > '{marker}'\nexit 3\n")
    launcher.chmod(0o755)
    capability = _mathematica(
        project_paths, wolframscript_path=str(launcher), trusted_library_dirs=[str(root)]
    )

    with locked(root, 0o311):
        result = await capability.evaluate("1 + 1")

    assert result.success is False
    assert marker.read_text().strip() == "launched"


# --------------------------------------------------------------------------- #
# A trusted directory that cannot be listed (Maple's discovery, both rows)    #
# --------------------------------------------------------------------------- #


def _archive(path: Path) -> Path:
    """A Maple archive at ``path``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"archive")
    return path


def _maple_backend_over(project_paths, root: Path) -> MapleKernelBackend:
    return _maple(project_paths, trusted_library_dirs=[str(root)]).backend


@needs_enforced_modes
@pytest.mark.asyncio
async def test_a_maple_trusted_directory_that_cannot_be_listed_holds_no_library_until_it_can(
    project_paths, tmp_path: Path
) -> None:
    root = tmp_path / "libs"
    _archive(root / "foo.mla")
    backend = _maple_backend_over(project_paths, root)

    with locked(root, 0o311):
        while_unlistable = await backend.list_libraries()
    afterwards = await backend.list_libraries()

    assert while_unlistable == []
    assert _names(afterwards) == ["foo"]


@needs_enforced_modes
@pytest.mark.asyncio
async def test_a_maple_archive_in_a_folder_that_cannot_be_listed_is_found_once_it_can(
    project_paths, tmp_path: Path
) -> None:
    root = tmp_path / "libs"
    _archive(root / "top.mla")
    _archive(root / "nested" / "inner.mla")
    backend = _maple_backend_over(project_paths, root)

    with locked(root / "nested", 0o311):
        while_unlistable = await backend.list_libraries()
    afterwards = await backend.list_libraries()

    assert _names(while_unlistable) == ["top"]
    assert _names(afterwards) == ["inner", "top"]


def _failing_listing(
    monkeypatch: pytest.MonkeyPatch, directory: Path, error: int = errno.EIO
) -> None:
    """Listing ``directory`` alone fails with ``error``, as a network file
    system's can; every other directory is listed as it is."""
    target = os.path.realpath(directory)
    for name in ("listdir", "scandir"):
        real = getattr(os, name)

        def listing(path=".", *, _real=real):
            if not isinstance(path, int) and os.path.realpath(path) == target:
                raise OSError(error, os.strerror(error), target)
            return _real(path)

        monkeypatch.setattr(os, name, listing)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("make", "library", "found"),
    [
        (_mathematica, lambda root: _library(root / "Foo"), ["Foo"]),
        (_maple, lambda root: _archive(root / "foo.mla"), ["foo"]),
    ],
    ids=["mathematica", "maple"],
)
async def test_a_listing_that_fails_with_another_error_passes_the_directory_over(
    project_paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make, library, found
) -> None:
    root = tmp_path / "libs"
    library(root)
    capability = make(project_paths, trusted_library_dirs=[str(root)])

    with monkeypatch.context() as patched:
        _failing_listing(patched, root)
        while_failing = await capability.backend.list_libraries()
        row = next(
            check for key, check in _rows(capability).items() if key.endswith("_libraries")
        )
    afterwards = await capability.backend.list_libraries()

    assert while_failing == []
    assert row.status == "warning"
    assert row.message == (
        f"Trusted library directories that could not be accessed: {root} "
        "(Input/output error)"
    )
    assert _names(afterwards) == found


@needs_enforced_modes
@pytest.mark.parametrize("make", [_mathematica, _maple])
def test_the_libraries_row_names_a_trusted_directory_that_cannot_be_listed(
    project_paths, tmp_path: Path, make
) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    missing = str(tmp_path / "missing")
    capability = make(project_paths, trusted_library_dirs=[str(root), missing])

    with locked(root, 0o311):
        row = next(
            check for key, check in _rows(capability).items() if key.endswith("_libraries")
        )

    assert row.status == "warning"
    assert row.message == (
        f"Missing trusted library directories: {missing}. "
        f"Trusted library directories that could not be accessed: {root} "
        "(Permission denied)"
    )


@needs_enforced_modes
@pytest.mark.parametrize("make", [_mathematica, _maple])
def test_the_libraries_row_lists_nothing_below_a_trusted_directory(
    project_paths, tmp_path: Path, make
) -> None:
    root = tmp_path / "libs"
    (root / "shut").mkdir(parents=True)
    capability = make(project_paths, trusted_library_dirs=[str(root)])

    with locked(root / "shut"):
        row = next(
            check for key, check in _rows(capability).items() if key.endswith("_libraries")
        )

    assert row.status == "ready"
    assert row.message == "Trusted library directories are available."


@needs_enforced_modes
def test_the_mathematica_row_does_not_list_a_trusted_directory_that_is_itself_a_library(
    project_paths, tmp_path: Path
) -> None:
    root = _library(tmp_path / "selflib")
    capability = _mathematica(project_paths, trusted_library_dirs=[str(root)])

    with locked(root, 0o311):
        row = _rows(capability)["capability_mathematica_libraries"]

    assert row.status == "ready"
    assert row.message == "Trusted library directories are available."
