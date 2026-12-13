"""Present-but-broken executables screen out, per family (C92).

`find_executable` is `shutil.which` — a name-exists lookup that never runs the
binary — so a resolved-but-non-functional executable used to report `ready` and
then fail on first use. The families where running the tool is cheap and
deterministic (a version banner: a pure read, tens of milliseconds, the same
flag everywhere) now answer "and it runs"; the families where it is not cheap
are deliberately not probed and say so in `architecture.md` §Built-ins.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from openphysics.capabilities import base as capability_base
from openphysics.capabilities.base import (
    host_executable_check,
    probe_executable_usable,
    screen_availability,
)


@pytest.fixture(autouse=True)
def _clear_probe_cache():
    capability_base._usability_cache.clear()
    yield
    capability_base._usability_cache.clear()


# --- the shared probe ------------------------------------------------------


def _script(tmp_path: Path, name: str, body: str) -> str:
    path = tmp_path / name
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def test_a_working_executable_probes_usable(tmp_path: Path) -> None:
    exe = _script(tmp_path, "good", "echo 'tool 1.0'")
    assert probe_executable_usable(exe) is True


def test_a_present_but_failing_executable_probes_unusable(tmp_path: Path) -> None:
    """The macOS `/usr/bin/git` shim case in the general: the file is there,
    `which` finds it, and every invocation fails."""
    exe = _script(tmp_path, "shim", "echo 'no developer tools' >&2\nexit 1")
    assert probe_executable_usable(exe) is False


def test_silent_success_is_not_usable(tmp_path: Path) -> None:
    """Exit zero with no banner tells us nothing ran; treat it as broken rather
    than guess."""
    exe = _script(tmp_path, "silent", "exit 0")
    assert probe_executable_usable(exe) is False


def test_a_missing_executable_probes_unusable(tmp_path: Path) -> None:
    assert probe_executable_usable(str(tmp_path / "nope")) is False
    assert probe_executable_usable("") is False


def test_the_result_is_cached_against_the_exact_argv(tmp_path: Path) -> None:
    """Readiness refreshes on a cadence; one spawn per binary per window."""
    counter = tmp_path / "runs"
    exe = _script(tmp_path, "counting", f"echo x >> {counter}\necho 'tool 1.0'")
    assert probe_executable_usable(exe) is True
    assert probe_executable_usable(exe) is True
    assert counter.read_text().count("x") == 1
    # A different probe argv is a different question and re-spawns.
    assert probe_executable_usable(exe, args=("-V",)) is True
    assert counter.read_text().count("x") == 2


def test_an_expired_entry_re_probes(tmp_path: Path) -> None:
    counter = tmp_path / "runs"
    exe = _script(tmp_path, "counting", f"echo x >> {counter}\necho 'tool 1.0'")
    probe_executable_usable(exe, ttl=0.0)
    probe_executable_usable(exe, ttl=0.0)
    assert counter.read_text().count("x") == 2


# --- the screening verdict -------------------------------------------------


def test_present_but_broken_screens_out_like_absent() -> None:
    """Same unavailability: the capability would fail on first use either way.
    The message says which of the two happened."""
    broken = host_executable_check(
        check_id="capability_x_executable",
        label="X interpreter",
        name="xtool",
        resolved="/usr/bin/xtool",
        usable=False,
        install_hint="Install xtool.",
        unusable_remedy="Repair the xtool install.",
    )
    assert broken.status == "blocking"
    assert "/usr/bin/xtool" in broken.message
    assert "does not run" in broken.message
    assert broken.remedy == "Repair the xtool install."
    assert screen_availability([broken]) == (False, broken.message)


def test_an_unprobed_family_is_decided_by_resolution_alone() -> None:
    """`usable=None` is the skip: the check behaves exactly as before."""
    unprobed = host_executable_check(
        check_id="capability_x_executable",
        label="X interpreter",
        name="xtool",
        resolved="/usr/bin/xtool",
        usable=None,
        install_hint="Install xtool.",
    )
    assert unprobed.status == "ready"


def test_a_usable_executable_stays_ready() -> None:
    ok = host_executable_check(
        check_id="capability_x_executable",
        label="X interpreter",
        name="xtool",
        resolved="/usr/bin/xtool",
        usable=True,
        install_hint="Install xtool.",
    )
    assert ok.status == "ready"


def test_the_unusable_remedy_falls_back_to_the_install_hint() -> None:
    broken = host_executable_check(
        check_id="capability_x_executable",
        label="X interpreter",
        name="xtool",
        resolved="/usr/bin/xtool",
        usable=False,
        install_hint="Install xtool.",
    )
    assert broken.remedy == "Install xtool."


# --- per-family wiring -----------------------------------------------------


def test_python_screens_out_a_broken_interpreter_override(
    project_root: Path, monkeypatch
) -> None:
    """Only an override is a host dependency the user supplied, so only an
    override can screen the capability out. With none, the base is the backend's
    own managed build and the row is ready."""
    from openphysics.capabilities import python as python_capability
    from openphysics.capabilities.python import PythonCapability, PythonConfig
    from openphysics.project import ProjectPaths
    from openphysics.store import ensure_project

    ensure_project(project_root)
    monkeypatch.setattr(
        python_capability, "probe_executable_usable", lambda *a, **k: False
    )
    monkeypatch.setattr(
        python_capability, "find_executable", lambda *a, **k: "/opt/python3.12"
    )
    paths = ProjectPaths(project_root)

    cap = PythonCapability(paths, PythonConfig(interpreter="/opt/python3.12"))
    checks = cap.readiness_checks()
    executable = next(c for c in checks if c.id == "capability_python_executable")
    assert executable.status == "blocking"
    assert "does not run" in executable.message
    assert screen_availability(checks)[0] is False

    # No override: nothing on the host to be broken, and the missing venv is a
    # warning the daemon repairs rather than a screen-out.
    cap = PythonCapability(paths, PythonConfig())
    checks = cap.readiness_checks()
    assert screen_availability(checks)[0] is True
    assert [c.status for c in checks] == ["ready", "warning"]


def test_julia_screens_out_a_broken_interpreter(tmp_path: Path, monkeypatch) -> None:
    from openphysics.capabilities import julia as julia_capability
    from openphysics.capabilities.julia import JuliaCapability, JuliaConfig
    from openphysics.project import ProjectPaths

    suffix = ".exe" if sys.platform == "win32" else ""
    (tmp_path / f"juliaup{suffix}").mkdir()
    if not suffix:
        (tmp_path / "julialauncher").touch()
    julia = str(tmp_path / f"julia{suffix}")
    monkeypatch.setattr(julia_capability, "find_executable", lambda name: julia)
    monkeypatch.setattr(julia_capability, "probe_executable_usable", lambda path: False)
    cap = JuliaCapability(ProjectPaths(tmp_path), JuliaConfig(interpreter=julia))
    [executable] = cap.host_readiness_checks()
    assert executable.status == "blocking"
    assert "does not run" in executable.message


@pytest.mark.skipif(sys.platform == "win32", reason="the launcher is a POSIX shell script")
@pytest.mark.parametrize("layout", ["symlink", "hardlink", "copy", "linked-copy"])
@pytest.mark.parametrize("entry_point", ["readiness", "substitution"])
def test_juliaup_is_resolved_without_running_its_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layout: str, entry_point: str
) -> None:
    from openphysics.capabilities.julia import JuliaCapability, format_version_for_skill, get_version
    from openphysics.project import ProjectPaths

    bin_dir = tmp_path / ".juliaup" / "bin"
    bin_dir.mkdir(parents=True)
    body = 'echo "$1" > "$0.invoked"\necho "julia version 1.12.2"'
    julia = bin_dir / "julia"
    if layout == "symlink":
        launcher_dir = tmp_path / "launchers"
        launcher_dir.mkdir()
        julia.symlink_to(_script(launcher_dir, "julialauncher", body))
    elif layout == "linked-copy":
        launcher_dir = tmp_path / "launchers"
        launcher_dir.mkdir()
        _script(launcher_dir, "julialauncher", body)
        julia.symlink_to(_script(launcher_dir, "julia", body))
    elif layout == "hardlink":
        julia.hardlink_to(_script(bin_dir, "julialauncher", body))
    else:
        _script(bin_dir, "julia", body)
        _script(bin_dir, "julialauncher", body)
    marker = julia.with_suffix(".invoked")
    monkeypatch.setenv("PATH", str(bin_dir))

    if entry_point == "readiness":
        [row] = JuliaCapability(ProjectPaths(tmp_path)).host_readiness_checks()
        verdict = row.status
    else:
        verdict = format_version_for_skill(get_version())

    assert not marker.exists(), marker.read_text() if marker.exists() else ""
    expected = "ready" if entry_point == "readiness" else "juliaup (launcher version not checked)"
    assert verdict == expected


@pytest.mark.skipif(sys.platform == "win32", reason="the interpreter is a POSIX shell script")
@pytest.mark.parametrize("works", [True, False])
def test_standalone_julia_beside_unrelated_executables_is_probed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, works: bool
) -> None:
    from openphysics.capabilities.julia import JuliaCapability, format_version_for_skill, get_version
    from openphysics.project import ProjectPaths

    _script(tmp_path, "juliaup", "exit 0")
    _script(tmp_path, "julialauncher", "exit 0")
    _script(tmp_path, "julia", "echo 'julia version 1.12.2'" if works else "exit 1")
    monkeypatch.setenv("PATH", str(tmp_path))

    [row] = JuliaCapability(ProjectPaths(tmp_path)).host_readiness_checks()
    assert row.status == ("ready" if works else "blocking")
    assert format_version_for_skill(get_version()) == ("julia 1.12.2" if works else "unavailable")


def test_latex_screens_out_a_broken_engine(project_root: Path, monkeypatch) -> None:
    from openphysics.capabilities.latex import version as latex_version
    from openphysics.capabilities.latex.version import LatexCapability, LatexConfig
    from openphysics.project import ProjectPaths
    from openphysics.store import ensure_project

    ensure_project(project_root)
    monkeypatch.setattr(
        LatexCapability, "resolve_executable", lambda self: "/usr/bin/pdflatex"
    )
    monkeypatch.setattr(
        latex_version, "probe_executable_usable", lambda *a, **k: False
    )
    cap = LatexCapability(ProjectPaths(project_root), config=LatexConfig(enabled=True))
    executable = next(
        c for c in cap.readiness_checks() if c.id == "capability_latex_executable"
    )
    assert executable.status == "blocking"


def test_latex_does_not_probe_a_routing_command(project_root: Path, monkeypatch) -> None:
    """`compute-executable-override-design.md` §9: override mode reports ready
    when argv[0] resolves and probes no further — running the user's routing
    command would cost a round trip to whatever it fronts on every readiness
    poll. Respecting the override includes respecting where it stops."""
    from openphysics.capabilities.latex import version as latex_version
    from openphysics.capabilities.latex.version import LatexCapability, LatexConfig
    from openphysics.project import ProjectPaths
    from openphysics.store import ensure_project

    ensure_project(project_root)
    calls: list[tuple] = []
    monkeypatch.setattr(
        LatexCapability, "resolve_executable", lambda self: "/usr/local/bin/tex-remote"
    )
    monkeypatch.setattr(
        latex_version,
        "probe_executable_usable",
        lambda *a, **k: calls.append(a) or False,
    )
    cap = LatexCapability(
        ProjectPaths(project_root),
        config=LatexConfig(
            enabled=True,
            operating_mode="script",
            latex_command=["/usr/local/bin/tex-remote"],
        ),
    )
    executable = next(
        c for c in cap.readiness_checks() if c.id == "capability_latex_executable"
    )
    assert calls == []
    assert executable.status == "ready"


def test_latex_probes_what_a_binary_override_selected(
    project_root: Path, monkeypatch
) -> None:
    """The other half of override-respecting: in `binary` mode the probe runs
    against the override's binary, not an auto-detected one."""
    from openphysics.capabilities.latex import version as latex_version
    from openphysics.capabilities.latex.version import LatexCapability, LatexConfig
    from openphysics.project import ProjectPaths
    from openphysics.store import ensure_project

    ensure_project(project_root)
    probed: list[str] = []
    monkeypatch.setattr(
        latex_version,
        "probe_executable_usable",
        lambda executable, **k: probed.append(executable) or True,
    )
    monkeypatch.setattr(
        latex_version,
        "find_executable",
        lambda name, explicit_path=None, **k: explicit_path or "/usr/bin/pdflatex",
    )
    cap = LatexCapability(
        ProjectPaths(project_root),
        config=LatexConfig(
            enabled=True,
            operating_mode="binary",
            latex_path="/opt/texlive/bin/pdflatex",
        ),
    )
    cap.readiness_checks()
    assert probed == ["/opt/texlive/bin/pdflatex"]


def test_git_stays_filesystem_only(project_root: Path, monkeypatch) -> None:
    """Skipped family, and for a reason stronger than cost: running the macOS
    stub — `--version` included — is what raises the developer-tools install
    dialog, so git's shim detection is deliberately a `stat`, never a spawn."""
    from openphysics.capabilities import git as git_capability
    from openphysics.capabilities.git import GitCapability
    from openphysics.project import ProjectPaths
    from openphysics.store import ensure_project

    ensure_project(project_root)
    monkeypatch.setattr(
        git_capability, "find_executable", lambda *a, **k: "/usr/bin/git"
    )

    def _fail(*a, **k):  # pragma: no cover - the assertion is that it is unused
        raise AssertionError("git readiness must not spawn the candidate")

    monkeypatch.setattr(git_capability, "probe_executable_version", _fail, raising=False)
    cap = GitCapability(ProjectPaths(project_root))
    assert cap.readiness_checks()
