"""``BackendService.ensure_project_venv``: the project's Python environment.

The daemon builds ``<project>/.venv`` from the backend's managed CPython, under
the same containment the bootstrap uses, with an interpreter named by explicit
hardware architecture. Left to uv's ordinary discovery the venv would take
whatever Python the host offers at whatever architecture — and that is the
interpreter the capability then advertises to agents.

Every test here drives the real creation path against a recorded fake uv, so
each carries the ``creates_project_venv`` marker that lifts the suite's no-op
stub (``tests/conftest.py``).
"""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from openphysics.capabilities.python import venv_create_failure
from openphysics.service import BackendService

pytestmark = pytest.mark.creates_project_venv

#: A `uv` that records every invocation's argv, cwd and environment, then makes
#: the venv interpreter the resolver looks for.
_RECORDING_UV = """#!/usr/bin/env python3
import json, os, sys, time, pathlib
log = pathlib.Path(os.environ["OP_UV_LOG"])
runs = json.loads(log.read_text()) if log.exists() else []
runs.append({"argv": sys.argv[1:], "cwd": os.getcwd(), "env": dict(os.environ)})
# Written beside the log and renamed over it, so a reader meets the whole log.
partial = log.with_name("%s.%d.part" % (log.name, os.getpid()))
partial.write_text(json.dumps(runs))
os.replace(partial, log)
if os.environ.get("OP_UV_FAIL"):
    sys.stderr.write("uv: no interpreter matched the request\\n")
    sys.exit(2)
if sys.argv[1:2] == ["venv"]:
    # A real `uv venv` may spend minutes downloading a CPython build.
    time.sleep(float(os.environ.get("OP_UV_VENV_SLEEP_S") or 0))
    if os.environ.get("OP_UV_VENV_FAIL"):
        # Creation alone fails: a rebuild gets past the freeze, empties the
        # environment, and then cannot put one back.
        sys.stderr.write("uv: no interpreter matched the request\\n")
        sys.exit(2)
    target = pathlib.Path(sys.argv[2])
    if target.exists() and any(target.iterdir()):
        # uv refuses a non-empty target — the state this fake exists to pin.
        sys.stderr.write("uv: a directory already exists at: %s\\n" % target)
        sys.exit(2)
    interpreter = target / "bin" / "python"
    interpreter.parent.mkdir(parents=True, exist_ok=True)
    interpreter.write_text("#!/bin/sh\\necho 'Python 3.12.0'\\n")
    interpreter.chmod(0o755)
    sys.exit(0)


def venv_of(value):
    # `--python` takes the interpreter on freeze and the venv directory on
    # install; both name the same environment.
    path = pathlib.Path(value)
    return path.parents[1] if path.name == "python" else path


def installed_path(value):
    return venv_of(value) / "installed.json"


def installed(value):
    marker = installed_path(value)
    return json.loads(marker.read_text()) if marker.exists() else []


# The package set lives inside the venv, so removing the directory really does
# empty it — which is the whole hazard the rebuild sequence is built around.
if sys.argv[1:3] == ["pip", "freeze"]:
    if os.environ.get("OP_UV_FREEZE_FAIL"):
        sys.stderr.write("uv: could not read the environment\\n")
        sys.exit(2)
    target = sys.argv[sys.argv.index("--python") + 1]
    sys.stdout.write("".join(pin + "\\n" for pin in installed(target)))
    sys.exit(0)

if sys.argv[1:3] == ["pip", "install"]:
    # A real `uv pip install` resolves and downloads; the Install action's own
    # write into `.venv/lib/.../site-packages` is this step, not the creation.
    time.sleep(float(os.environ.get("OP_UV_PIP_INSTALL_SLEEP_S") or 0))
    target = sys.argv[sys.argv.index("--python") + 1]
    bad = [p for p in (os.environ.get("OP_UV_BAD_PINS") or "").split(",") if p]
    if "-r" in sys.argv:
        pins = [
            line.strip()
            for line in pathlib.Path(sys.argv[sys.argv.index("-r") + 1])
            .read_text()
            .splitlines()
            if line.strip()
        ]
        # `-r` resolves the whole file as one graph before installing anything,
        # so one unresolvable pin leaves zero packages.
        if any(pin in bad for pin in pins):
            sys.stderr.write("uv: no solution found when resolving dependencies\\n")
            sys.exit(1)
    else:
        pins = [sys.argv[-1]]
        if pins[0] in bad:
            sys.stderr.write("uv: %s was not found in the registry\\n" % pins[0])
            sys.exit(1)
    marker = installed_path(target)
    marker.write_text(json.dumps(sorted(set(installed(target)) | set(pins))))
    sys.exit(0)
"""


def _install(project_root: Path, *pins: str) -> None:
    """Put ``pins`` in the fake environment, the way the fake uv records them."""
    marker = project_root / ".venv" / "installed.json"
    marker.write_text(json.dumps(sorted(pins)), encoding="utf-8")


def _installed(project_root: Path) -> list[str]:
    """What the fake environment holds. An environment nothing was installed
    into carries no marker at all, which is the same nothing."""
    marker = project_root / ".venv" / "installed.json"
    return json.loads(marker.read_text(encoding="utf-8")) if marker.exists() else []


@pytest.fixture
def recorded_uv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install a recording fake uv as the one every resolution finds."""
    uv = tmp_path / "fake-uv"
    uv.write_text(_RECORDING_UV, encoding="utf-8")
    uv.chmod(0o755)
    log = tmp_path / "uv-runs.json"
    monkeypatch.setenv("OP_UV_LOG", str(log))
    monkeypatch.setattr("openphysics.service.resolve_uv", lambda **_kwargs: str(uv))
    return log


def _runs(log: Path) -> list[dict]:
    return json.loads(log.read_text()) if log.exists() else []


def _initialized(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def test_initialization_builds_the_environment_from_the_pinned_request(
    project_root: Path, recorded_uv: Path
) -> None:
    """One `uv venv`, at the project root, with the request naming a build for
    this machine and the pin written where the project carries it."""
    from openphysics.oscompat.arch import python_request

    service = _initialized(project_root)

    runs = _runs(recorded_uv)
    assert len(runs) == 1, runs
    minor = f"{sys.version_info.major}.{sys.version_info.minor}"
    assert runs[0]["argv"] == [
        "venv",
        str(project_root / ".venv"),
        "--python",
        python_request(minor),
    ]
    assert runs[0]["cwd"] == str(project_root)
    assert (project_root / ".python-version").read_text(encoding="utf-8") == f"{minor}\n"
    assert service.capabilities.get("python").resolve_venv_interpreter() is not None


def test_the_environment_is_built_under_the_bootstraps_containment(
    project_root: Path, recorded_uv: Path, tmp_path: Path, monkeypatch
) -> None:
    """The same environment the backend's own venv was built under: uv state
    inside the backend home, user uv config shut out, the managed interpreter
    set, and no shim linked into the user's bin directory."""
    home = tmp_path / "backend-home"
    home.mkdir()
    (home / "state.json").write_text(json.dumps({"schema": 1}), encoding="utf-8")
    monkeypatch.setenv("OPENPHYSICS_BACKEND_HOME", str(home))

    _initialized(project_root)

    env = _runs(recorded_uv)[0]["env"]
    assert env["UV_PYTHON_INSTALL_DIR"] == str(home / "python")
    assert env["UV_CACHE_DIR"] == str(home / "cache")
    assert env["UV_NO_CONFIG"] == "1"
    assert env["UV_PYTHON_PREFERENCE"] == "only-managed"
    assert env["UV_PYTHON_INSTALL_BIN"] == "0"


def test_an_existing_pin_is_honored_over_the_daemons_own_minor(
    project_root: Path, recorded_uv: Path
) -> None:
    """The project's `.python-version` is the pin, so a project written on
    another machine keeps its minor here."""
    (project_root / ".python-version").write_text("3.11\n", encoding="utf-8")

    _initialized(project_root)

    assert "--python" in _runs(recorded_uv)[0]["argv"]
    assert _runs(recorded_uv)[0]["argv"][-1].startswith("cpython-3.11-")
    # An honored pin is left exactly as written.
    assert (project_root / ".python-version").read_text(encoding="utf-8") == "3.11\n"


@pytest.mark.parametrize("use_tilde", [
    False,
    pytest.param(True, marks=pytest.mark.skipif(os.name != "posix", reason="POSIX symlink")),
])
def test_the_interpreter_override_is_passed_as_a_path(
    project_root: Path, recorded_uv: Path, monkeypatch: pytest.MonkeyPatch,
    use_tilde: bool, tmp_path: Path,
) -> None:
    expected = sys.executable
    override = expected
    if use_tilde:
        home = tmp_path / "home"
        home.mkdir()
        executable = home / "python-base"
        executable.symlink_to(expected)
        monkeypatch.setenv("HOME", str(home))
        expected = str(executable)
        override = f"~/{executable.name}"
    service = BackendService(project_root)
    service.paths.ensure_dirs()
    config = service.paths.load_config()
    config.setdefault("capabilities", {}).setdefault("python", {})[
        "interpreter"
    ] = override
    service.paths.save_config(config)

    service.initialize_project()

    assert _runs(recorded_uv)[0]["argv"][-1] == expected
    # It is the venv's build input only: the row says so, and the interpreter
    # the capability advertises is still the venv's.
    row = next(
        c
        for c in service.capabilities.get("python").readiness_checks()
        if c.id == "capability_python_executable"
    )
    assert row.status == "ready"
    assert row.message == (
        f"Using the interpreter override at {expected} as the base for "
        "the project's Python environment; a change takes effect when "
        "`.venv` is rebuilt."
    )
    assert service.capabilities.get("python").resolve_interpreter() == str(
        project_root / ".venv" / "bin" / "python"
    )


def test_an_existing_environment_is_left_exactly_as_it_is(
    project_root: Path, recorded_uv: Path
) -> None:
    """Never `--clear`, which would wipe every installed package; and never a
    second `uv venv`, which modern uv errors on."""
    venv_python = project_root / ".venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("#!/bin/sh\n")

    service = _initialized(project_root)
    assert _runs(recorded_uv) == []
    assert service.ensure_project_venv(trigger="startup")["reason"] == "exists"
    assert _runs(recorded_uv) == []


def test_a_disabled_capability_builds_nothing(
    project_root: Path, recorded_uv: Path
) -> None:
    service = _initialized(project_root)
    log_runs = len(_runs(recorded_uv))

    service.patch_config_setting(path="capabilities.python.enabled", value=False)
    (project_root / ".venv" / "bin" / "python").unlink()
    assert service.ensure_project_venv(trigger="startup") == {
        "status": "skipped",
        "reason": "disabled",
    }
    assert len(_runs(recorded_uv)) == log_runs


def test_authoring_mode_and_an_uninitialized_folder_build_nothing(
    tmp_path: Path, recorded_uv: Path
) -> None:
    """The install repo is not a research project, and a folder with no project
    in it has nowhere to put one."""
    from openphysics.authoring_mode import (
        MARKER_DIR_NAME,
        MARKER_FILENAME,
        MARKER_KIND,
    )

    plain = tmp_path / "plain"
    plain.mkdir()
    assert BackendService(plain).ensure_project_venv(trigger="startup") == {
        "status": "skipped",
        "reason": "uninitialized",
    }

    repo = tmp_path / "install-repo"
    (repo / MARKER_DIR_NAME).mkdir(parents=True)
    (repo / MARKER_DIR_NAME / MARKER_FILENAME).write_text(
        json.dumps({"kind": MARKER_KIND, "marker_version": 1}), encoding="utf-8"
    )
    assert BackendService(repo).ensure_project_venv(trigger="startup") == {
        "status": "skipped",
        "reason": "authoring_mode",
    }
    assert _runs(recorded_uv) == []


def test_the_resolution_never_leaves_the_project_environment(
    project_root: Path, recorded_uv: Path, monkeypatch
) -> None:
    """No override, no PATH, no `sys.executable`. With the daemon's own
    interpreter as a fallback a project with no venv would read as ready and the
    skill text would point the agent at OpenPhysics's runtime environment."""
    import shutil

    from openphysics.capabilities.base import PackagePresence

    service = _initialized(project_root)
    python = service.capabilities.get("python")
    venv_interpreter = str(project_root / ".venv" / "bin" / "python")
    assert python.resolve_interpreter() == venv_interpreter
    assert python.resolve_venv_interpreter() == venv_interpreter

    shutil.rmtree(project_root / ".venv")
    monkeypatch.setattr("shutil.which", lambda *a, **k: "/usr/bin/python3")
    service.patch_config_setting(
        path="capabilities.python.interpreter", value=sys.executable
    )
    python = service.capabilities.get("python")
    assert python.resolve_interpreter() is None
    assert python.resolve_venv_interpreter() is None
    # A missing environment is a known state, so the package probe answers a
    # confident absent rather than failing open into content about a package
    # that cannot be there.
    assert python.package_present("sympy") is PackagePresence.ABSENT
    assert python.venv_package_present("sympy") is PackagePresence.ABSENT


def test_enabling_the_capability_builds_the_environment(
    project_root: Path, recorded_uv: Path
) -> None:
    """The later-enable path: a project whose Python was off gets its
    environment on the write that turns it on."""
    service = _initialized(project_root)
    service.patch_config_setting(path="capabilities.python.enabled", value=False)
    import shutil

    shutil.rmtree(project_root / ".venv")
    baseline = len(_runs(recorded_uv))

    service.patch_config_setting(path="capabilities.python.enabled", value=True)

    assert len(_runs(recorded_uv)) == baseline + 1
    assert _runs(recorded_uv)[-1]["argv"][0] == "venv"


def test_the_startup_trigger_builds_one_for_a_project_that_predates_it(
    project_root: Path, recorded_uv: Path
) -> None:
    """A project initialized before the daemon built environments gets one on
    its next engine start — which is what lets the compose behind it name the
    right interpreter."""
    service = _initialized(project_root)
    import shutil

    shutil.rmtree(project_root / ".venv")
    baseline = len(_runs(recorded_uv))

    assert service.ensure_project_venv(trigger="startup")["status"] == "created"
    assert len(_runs(recorded_uv)) == baseline + 1


def test_a_failed_creation_is_a_warning_row_and_never_a_refused_init(
    project_root: Path, recorded_uv: Path, monkeypatch
) -> None:
    """Best-effort: a project must initialize on a machine where this cannot
    run. The failure is logged, parked for the readiness row, and never
    blocking — the daemon owns the environment, so its absence is work
    outstanding, not a host dependency the user has to supply."""
    from openphysics.capabilities.base import screen_availability
    from openphysics.logging import read_log_records

    monkeypatch.setenv("OP_UV_FAIL", "1")

    service = _initialized(project_root)

    assert service.capabilities.get("python").resolve_venv_interpreter() is None
    detail = venv_create_failure(project_root)
    assert detail is not None and "no interpreter matched the request" in detail

    checks = service.capabilities.get("python").readiness_checks()
    venv_row = next(c for c in checks if c.id == "capability_python_venv")
    assert venv_row.status == "warning"
    assert venv_row.remedy == detail
    assert screen_availability(checks)[0] is True

    failures = [
        record
        for record in read_log_records(service.paths)
        if record["event"] == "project_venv_create_failed"
    ]
    assert failures and failures[0]["context"]["trigger"] == "initialize_project"


def test_the_install_action_runs_under_the_same_containment_from_the_project_root(
    project_root: Path, recorded_uv: Path, tmp_path: Path, monkeypatch
) -> None:
    """An install is the same uv, on the same interpreter set, with the same
    cache as the environment it installs into."""
    home = tmp_path / "backend-home"
    home.mkdir()
    (home / "state.json").write_text(json.dumps({"schema": 1}), encoding="utf-8")
    monkeypatch.setenv("OPENPHYSICS_BACKEND_HOME", str(home))
    service = _initialized(project_root)

    recorded: list[dict] = []

    def _record(command, **kwargs):
        recorded.append({"command": command, **kwargs})
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _record)
    service._run_install_job("sympy", "sympy", [["/usr/bin/uv", "pip", "install"]], True)

    assert recorded[0]["cwd"] == str(project_root)
    assert recorded[0]["env"]["UV_CACHE_DIR"] == str(home / "cache")
    assert recorded[0]["env"]["UV_PYTHON_INSTALL_BIN"] == "0"
    assert recorded[0]["env"]["PATH"] == os.environ["PATH"]


# --- a half-written environment, and one whose base build is gone -----------
#
# `uv venv` refuses a non-empty target for good ("a directory already exists
# at: .venv", "use --clear"), so a run killed mid-write — a force-quit or a
# timeout while a CPython build downloads — would otherwise leave the project
# stuck, with the readiness row pointing at an Install button that fails the
# same way. What is at the target decides: a directory with no interpreter in
# it is a half-written one and goes; an interpreter that no longer resolves is
# an environment whose base build was removed, which a backend reinstall
# restores, so it stays.


@pytest.mark.parametrize(
    ("leftover", "what"),
    [
        (("stray",), "a directory a killed run left behind"),
        (("pyvenv.cfg",), "a venv whose interpreter was never written"),
        (("bin", "activate"), "a bin/ with no python in it"),
    ],
)
def test_a_half_written_environment_is_replaced_not_refused_forever(
    project_root: Path, recorded_uv: Path, leftover: tuple[str, ...], what: str
) -> None:
    service = _initialized(project_root)
    import shutil

    shutil.rmtree(project_root / ".venv")
    stray = project_root.joinpath(".venv", *leftover)
    stray.parent.mkdir(parents=True)
    stray.write_text("left behind", encoding="utf-8")

    assert service.ensure_project_venv(trigger="startup")["status"] == "created", what
    assert service.capabilities.get("python").resolve_venv_interpreter() is not None
    assert not stray.exists(), "the half-written directory went, rather than blocking"


def test_a_working_environment_and_its_packages_are_never_touched(
    project_root: Path, recorded_uv: Path
) -> None:
    """The early exit is what protects an installed package set: nothing on the
    creation path may reach a venv whose interpreter resolves."""
    service = _initialized(project_root)
    installed = project_root / ".venv" / "lib" / "site-packages" / "sympy" / "__init__.py"
    installed.parent.mkdir(parents=True)
    installed.write_text("# installed", encoding="utf-8")
    baseline = len(_runs(recorded_uv))

    for trigger in ("startup", "capability_install", "initialize_project"):
        assert service.ensure_project_venv(trigger=trigger)["reason"] == "exists"

    assert installed.read_text(encoding="utf-8") == "# installed"
    assert len(_runs(recorded_uv)) == baseline


@pytest.mark.skipif(os.name != "posix", reason="POSIX test executables")
def test_readiness_and_uv_use_the_same_project_relative_base(
    project_root: Path, recorded_uv: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    setting = "tools/python-base"
    daemon = tmp_path / "daemon"
    for root in (project_root, daemon):
        executable = root / setting
        executable.parent.mkdir(parents=True)
        executable.write_text("#!/bin/sh\necho 'Python 3.12.0'\n")
        executable.chmod(0o755)
    monkeypatch.chdir(daemon)
    service = BackendService(project_root)
    service.paths.ensure_dirs()
    config = service.paths.load_config()
    config["capabilities"]["python"]["interpreter"] = setting
    service.paths.save_config(config)
    service.initialize_project()

    row = service.capabilities.get("python").host_readiness_checks()[0]
    assert row.status == "ready"
    assert str(project_root / setting) in row.message
    assert _runs(recorded_uv)[0]["argv"][-1] == str(project_root / setting)


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory search permissions")
def test_creation_leaves_an_environment_whose_interpreter_cannot_be_inspected(
    project_root: Path, recorded_uv: Path,
) -> None:
    from openphysics.oscompat import project_venv_interpreter_path

    service = _initialized(project_root)
    interpreter = project_venv_interpreter_path(project_root)
    installed = project_root / ".venv" / "installed.json"
    installed.write_text('["sympy==1.14.0"]')
    invocations = _runs(recorded_uv)
    interpreter.parent.chmod(0)
    try:
        if os.access(interpreter.parent, os.X_OK):
            pytest.skip("directory search permission is not enforced")
        result = service.ensure_project_venv(trigger="startup")

        assert result["status"] == "failed"
        reason = os.strerror(errno.EACCES)
        assert result["detail"] == f"{interpreter} could not be accessed ({reason})."
        assert service.rebuild_project_venv() == {"ok": False, "message": result["detail"]}
        row = next(
            check for check in service.capabilities.get("python").host_readiness_checks()
            if check.id == "capability_python_venv"
        )
        assert row.status == "warning"
        assert row.message == result["detail"]
    finally:
        interpreter.parent.chmod(0o755)

    assert _runs(recorded_uv) == invocations
    assert interpreter.is_file()
    assert installed.read_text() == '["sympy==1.14.0"]'


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory search permissions")
def test_resumed_rebuild_rechecks_access_before_deleting(
    project_root: Path, recorded_uv: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    from openphysics.oscompat import project_venv_interpreter_path

    service = _initialized(project_root)
    interpreter = project_venv_interpreter_path(project_root)
    installed = project_root / ".venv" / "installed.json"
    installed.write_text('["sympy==1.14.0"]')
    snapshot = service.project_venv_snapshot_path()
    snapshot.write_text("sympy==1.14.0\n")
    service.store.record_venv_rebuild_snapshot(str(snapshot))
    invocations = _runs(recorded_uv)
    monkeypatch.setattr(service, "request_compose", lambda **_: None)

    with service._project_venv_lock:
        interpreter.parent.chmod(0)
        accessible = os.access(interpreter.parent, os.X_OK)
        interpreter.parent.chmod(0o755)
        if accessible:
            pytest.skip("directory search permission is not enforced")
        assert service.rebuild_project_venv()["started"]
        interpreter.parent.chmod(0)
    try:
        deadline = time.monotonic() + 10
        while service.project_venv_rebuild_in_flight() and time.monotonic() < deadline:
            time.sleep(0.02)
        reason = os.strerror(errno.EACCES)
        assert service.project_venv_rebuild_status() == {
            "rebuild_state": "failed",
            "rebuild_message": f"{interpreter} could not be accessed ({reason}).",
        }
        assert installed.read_text() == '["sympy==1.14.0"]'
        assert _runs(recorded_uv) == invocations
    finally:
        interpreter.parent.chmod(0o755)


def test_an_environment_whose_base_build_was_removed_is_left_for_the_user(
    project_root: Path, recorded_uv: Path
) -> None:
    """`distribution.md` §Uninstall: removing the backend breaks the project
    environments built on it "until a reinstall of the same minor version
    restores the build they link to". Rebuilding here would throw away the
    packages that reinstall gives back."""
    service = _initialized(project_root)
    interpreter = project_root / ".venv" / "bin" / "python"
    interpreter.unlink()
    interpreter.symlink_to("/nonexistent/backend/python")
    baseline = len(_runs(recorded_uv))

    assert service.ensure_project_venv(trigger="startup") == {
        "status": "skipped",
        "reason": "unresolved_interpreter",
    }
    assert len(_runs(recorded_uv)) == baseline
    assert interpreter.is_symlink(), "the environment is still there to be repaired"
    # And the row leads with the remedy this preservation exists for: the
    # packages come back with the build, so a reinstall beats a rebuild.
    row = next(
        c
        for c in service.capabilities.get("python").readiness_checks()
        if c.id == "capability_python_venv"
    )
    assert row.status == "warning"
    assert "Reinstalling OpenPhysics restores it with its packages" in row.message
    assert "delete `.venv`" in row.message


def test_only_one_caller_at_a_time_builds_the_environment(
    project_root: Path, recorded_uv: Path
) -> None:
    """The daemon's startup task, an Install worker and a settings write run on
    different threads. A second caller has nothing to wait for — the first is
    already building the environment it would have built.

    The lock is reentrant, so the holder must be another thread for this to say
    anything: a rebuild holds it across its own call to ``ensure_project_venv``,
    which must not read its own hold as somebody else's build.
    """
    import shutil
    import threading

    service = _initialized(project_root)
    shutil.rmtree(project_root / ".venv")
    baseline = len(_runs(recorded_uv))

    held = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with service._project_venv_lock:
            held.set()
            release.wait(timeout=10)

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    try:
        assert held.wait(timeout=10)
        assert service.ensure_project_venv(trigger="startup") == {
            "status": "skipped",
            "reason": "in_flight",
        }
        assert len(_runs(recorded_uv)) == baseline
    finally:
        release.set()
        holder.join(timeout=10)

    assert service.ensure_project_venv(trigger="startup")["status"] == "created"


def test_the_holder_of_the_lock_can_still_reach_the_creation(
    project_root: Path, recorded_uv: Path
) -> None:
    """The rebuild's own reentrancy, on its own: the sequence holds the lock
    from the freeze to the last reinstall, and step three is
    ``ensure_project_venv``."""
    import shutil

    service = _initialized(project_root)
    shutil.rmtree(project_root / ".venv")

    with service._project_venv_lock:
        assert service.ensure_project_venv(trigger="venv_rebuild")["status"] == "created"


def test_resetting_the_enabled_override_builds_the_environment(
    project_root: Path, recorded_uv: Path
) -> None:
    """Clearing a project-scope `capabilities.python.enabled: false` inherits
    the install default, which is on — the second of the two writes through
    which the toggle can flip, beside its git counterpart."""
    import shutil

    service = _initialized(project_root)
    service.patch_config_setting(path="capabilities.python.enabled", value=False)
    shutil.rmtree(project_root / ".venv")
    baseline = len(_runs(recorded_uv))

    service.reset_config_setting(path="capabilities.python.enabled")

    assert len(_runs(recorded_uv)) == baseline + 1
    assert service.capabilities.get("python").resolve_venv_interpreter() is not None


def test_the_install_action_answers_before_it_builds_the_environment(
    project_root: Path, recorded_uv: Path, monkeypatch
) -> None:
    """`POST /capabilities/install` is fire-and-notify: pre-flight failures come
    back synchronously and the work runs on a daemon worker. Creating the
    environment is part of the work — it can take as long as a CPython
    download — so it must not sit in the part that answers."""
    import shutil
    import time

    service = _initialized(project_root)
    shutil.rmtree(project_root / ".venv")
    baseline = len(_runs(recorded_uv))
    monkeypatch.setenv("OP_UV_VENV_SLEEP_S", "2")

    started = time.monotonic()
    result = service.install_capability_package(capability_id="sympy")
    answered_in = time.monotonic() - started

    assert result["ok"] is True and result["started"] is True
    assert answered_in < 1.0, f"the endpoint blocked for {answered_in:.2f}s"

    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        with service._install_jobs_lock:
            running = service._install_jobs.get("sympy", {}).get("state") == "running"
        if not running:
            break
        time.sleep(0.05)
    assert service.capabilities.get("python").resolve_venv_interpreter() is not None
    # And the install ran into the environment the worker had just created.
    argvs = [run["argv"] for run in _runs(recorded_uv)[baseline:]]
    assert argvs[0][0] == "venv"
    assert argvs[-1][:3] == ["pip", "install", "--python"]
    # This is the nesting case: the creation enters the write count inside the
    # count the Install job already holds. A count under its own mutex, so the
    # inner entry returns it to the outer level rather than to zero, and the
    # worker's own exit is what clears it. The job record clears a moment
    # earlier — it is the narrower of the two, which is why the shutdown wait
    # reads the counter — so this waits the worker out rather than the record.
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and service._venv_writers:
        time.sleep(0.01)
    assert service._venv_writers == 0
    assert service.project_venv_write_in_flight() is False


# --- rebuilding an environment without losing its packages -------------------


def _rebuild(service: BackendService) -> dict:
    """Start a rebuild and wait for its worker."""
    import time as _time

    started = service.rebuild_project_venv()
    if not started.get("ok"):
        return started
    deadline = _time.monotonic() + 30
    while service.project_venv_rebuild_in_flight() and _time.monotonic() < deadline:
        _time.sleep(0.01)
    assert not service.project_venv_rebuild_in_flight(), "the rebuild never finished"
    return started


def test_a_clean_rebuild_reinstalls_the_package_set_and_reports_the_count(
    project_root: Path, recorded_uv: Path
) -> None:
    service = _initialized(project_root)
    _install(project_root, "sympy==1.13.0", "mpmath==1.3.0")

    assert _rebuild(service)["started"] is True

    status = service.project_venv_rebuild_status()
    assert status["rebuild_state"] == "done"
    assert status["rebuild_message"] == (
        "Rebuilt the project's Python environment; 2 package(s) reinstalled."
    )
    assert _installed(project_root) == [
        "mpmath==1.3.0",
        "sympy==1.13.0",
    ]
    # The snapshot is kept after a clean rebuild is discarded, and the record
    # that would make the next readiness pass report an unfinished one is gone.
    assert service.project_venv_snapshot_path().read_text(encoding="utf-8") == (
        "mpmath==1.3.0\nsympy==1.13.0\n"
    )
    assert service.store.venv_rebuild_snapshot() is None


def test_a_freeze_failure_aborts_with_the_environment_untouched(
    project_root: Path, recorded_uv: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Step two: if the package list cannot be read, nothing has been touched."""
    service = _initialized(project_root)
    _install(project_root, "sympy==1.13.0")
    interpreter = project_root / ".venv" / "bin" / "python"
    before = interpreter.read_text(encoding="utf-8")
    monkeypatch.setenv("OP_UV_FREEZE_FAIL", "1")

    assert _rebuild(service)["started"] is True

    assert service.project_venv_rebuild_status() == {
        "rebuild_state": "failed",
        "rebuild_message": (
            "Could not read the current package list, so the environment was "
            "left as it is."
        ),
    }
    assert interpreter.read_text(encoding="utf-8") == before
    assert _installed(project_root) == [
        "sympy==1.13.0"
    ]
    assert not service.project_venv_snapshot_path().exists()
    assert service.store.venv_rebuild_snapshot() is None


def test_one_unresolvable_pin_costs_only_itself(
    project_root: Path, recorded_uv: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The case the bulk call alone cannot produce.

    ``uv pip install -r`` resolves the whole file before installing anything, so
    one bad pin leaves **zero** packages. The per-package salvage pass is what
    makes the rebuilt environment hold everything else — assert the resulting
    package set, not only the message.
    """
    service = _initialized(project_root)
    _install(project_root, "sympy==1.13.0", "nowheel==2.0.0", "mpmath==1.3.0")
    monkeypatch.setenv("OP_UV_BAD_PINS", "nowheel==2.0.0")

    assert _rebuild(service)["started"] is True

    snapshot = service.project_venv_snapshot_path()
    assert service.project_venv_rebuild_status() == {
        "rebuild_state": "failed",
        "rebuild_message": (
            "Rebuilt the project's Python environment. 1 package(s) could not "
            f"be reinstalled: nowheel==2.0.0. The recorded list is at {snapshot}."
        ),
    }
    assert _installed(project_root) == [
        "mpmath==1.3.0",
        "sympy==1.13.0",
    ]
    # Kept after a failure, since the message names its path.
    assert snapshot.read_text(encoding="utf-8") == (
        "mpmath==1.3.0\nnowheel==2.0.0\nsympy==1.13.0\n"
    )


def test_an_interrupted_rebuild_is_reported_rather_than_reading_as_ready(
    project_root: Path, recorded_uv: Path
) -> None:
    """The window past the recreation: the environment resolves, runs, and holds
    nothing. Nothing else in the envelope would ever mention it."""
    service = _initialized(project_root)
    snapshot = service.project_venv_snapshot_path()
    snapshot.write_text("sympy==1.13.0\n", encoding="utf-8")
    # What a daemon killed between the recreation and the reinstall leaves: the
    # durable record, and no rebuild in flight in this process.
    service.store.record_venv_rebuild_snapshot(str(snapshot))

    row = next(
        c
        for c in service.capabilities.get("python").readiness_checks()
        if c.id == "capability_python_venv"
    )
    assert row.status == "warning"
    assert row.message == (
        "A rebuild of the project's Python environment did not finish, so its "
        f"packages have not been reinstalled. The recorded list is at {snapshot}; "
        "rebuilding again reinstalls from it."
    )


def test_a_rebuild_in_flight_is_not_reported_as_an_unfinished_one(
    project_root: Path, recorded_uv: Path
) -> None:
    """The same record stands while a rebuild is running; the in-process flag is
    what tells the two apart."""
    from openphysics.capabilities.python import set_venv_rebuild_in_flight

    service = _initialized(project_root)
    snapshot = service.project_venv_snapshot_path()
    snapshot.write_text("sympy==1.13.0\n", encoding="utf-8")
    service.store.record_venv_rebuild_snapshot(str(snapshot))
    set_venv_rebuild_in_flight(project_root, True)
    try:
        row = next(
            c
            for c in service.capabilities.get("python").readiness_checks()
            if c.id == "capability_python_venv"
        )
        assert row.status == "ready"
    finally:
        set_venv_rebuild_in_flight(project_root, False)


def test_the_lock_is_held_for_the_whole_sequence_not_only_the_creation(
    project_root: Path, recorded_uv: Path
) -> None:
    """Two rebuilds must not interleave, one recreating the directory while the
    other installs into it. The request refuses a second synchronously, and the
    worker holds the project-environment lock from the freeze to the last
    reinstall."""
    import threading

    service = _initialized(project_root)
    _install(project_root, "sympy==1.13.0")

    reached = threading.Event()
    release = threading.Event()
    original = service._reinstall_project_venv

    def blocking_reinstall(uv_path, pins, snapshot):
        reached.set()
        release.wait(timeout=10)
        return original(uv_path, pins, snapshot)

    service._reinstall_project_venv = blocking_reinstall  # type: ignore[assignment]
    assert service.rebuild_project_venv()["ok"] is True
    try:
        assert reached.wait(timeout=10)
        # Mid-sequence, past the recreation: a second request is refused …
        second = service.rebuild_project_venv()
        assert second["ok"] is False
        assert "already running" in second["message"]
        # … and the environment lock is not free for another creation either.
        holder = {"got": None}

        def probe() -> None:
            holder["got"] = service._project_venv_lock.acquire(blocking=False)
            if holder["got"]:
                service._project_venv_lock.release()

        thread = threading.Thread(target=probe)
        thread.start()
        thread.join(timeout=10)
        assert holder["got"] is False
    finally:
        release.set()
    deadline = __import__("time").monotonic() + 30
    while service.project_venv_rebuild_in_flight() and __import__("time").monotonic() < deadline:
        __import__("time").sleep(0.01)
    assert service.project_venv_rebuild_status()["rebuild_state"] == "done"


def test_a_project_with_no_environment_is_told_to_install_instead(
    project_root: Path, recorded_uv: Path
) -> None:
    """Rebuild is never the control for an environment that is not there — and
    it is never a branch of Install, whose early return is what protects a
    working environment's packages."""
    import shutil

    service = _initialized(project_root)
    shutil.rmtree(project_root / ".venv")

    result = service.rebuild_project_venv()
    assert result["ok"] is False
    assert "Install" in result["message"]


def test_a_retry_rebuilds_from_the_recorded_list_not_the_emptied_environment(
    project_root: Path, recorded_uv: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sequential retry, which is the remedy the readiness row names.

    A rebuild that fails after the recreation leaves an environment that
    resolves, runs and holds nothing, plus the record naming the list. Freezing
    *that* on the retry would overwrite the only copy of the set with nothing
    and report a clean rebuild of zero packages — the remedy destroying the
    thing it promised to restore.
    """
    service = _initialized(project_root)
    _install(project_root, "sympy==1.13.0", "mpmath==1.3.0")
    snapshot = service.project_venv_snapshot_path()

    # Every pin fails, so the bulk call and the salvage pass both come back
    # empty: a working, correctly-built, empty environment.
    monkeypatch.setenv("OP_UV_BAD_PINS", "sympy==1.13.0,mpmath==1.3.0")
    assert _rebuild(service)["started"] is True
    assert service.project_venv_rebuild_status()["rebuild_state"] == "failed"
    assert _installed(project_root) == []
    assert service.store.venv_rebuild_snapshot() == str(snapshot)

    # The retry, with whatever made the pins unresolvable now resolved.
    monkeypatch.delenv("OP_UV_BAD_PINS")
    assert _rebuild(service)["started"] is True

    assert service.project_venv_rebuild_status() == {
        "rebuild_state": "done",
        "rebuild_message": (
            "Rebuilt the project's Python environment; 2 package(s) reinstalled."
        ),
    }
    assert _installed(project_root) == [
        "mpmath==1.3.0",
        "sympy==1.13.0",
    ]
    # The list was never re-frozen from the emptied environment.
    assert snapshot.read_text(encoding="utf-8") == "mpmath==1.3.0\nsympy==1.13.0\n"
    assert service.store.venv_rebuild_snapshot() is None


def test_an_empty_recorded_list_falls_through_to_the_live_environment(
    project_root: Path, recorded_uv: Path
) -> None:
    """A record that outlived its file, or one whose file holds nothing, is not
    a list: the rebuild freezes the live environment as it would with no record
    at all, which is also how a record written before this rule self-heals."""
    service = _initialized(project_root)
    _install(project_root, "sympy==1.13.0")
    snapshot = service.project_venv_snapshot_path()
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    snapshot.write_text("", encoding="utf-8")
    service.store.record_venv_rebuild_snapshot(str(snapshot))

    assert _rebuild(service)["started"] is True

    assert service.project_venv_rebuild_status()["rebuild_message"] == (
        "Rebuilt the project's Python environment; 1 package(s) reinstalled."
    )
    assert _installed(project_root) == [
        "sympy==1.13.0"
    ]
    assert snapshot.read_text(encoding="utf-8") == "sympy==1.13.0\n"


def test_a_missing_recorded_file_falls_through_too(
    project_root: Path, recorded_uv: Path
) -> None:
    service = _initialized(project_root)
    _install(project_root, "sympy==1.13.0")
    service.store.record_venv_rebuild_snapshot(
        str(project_root / ".openphysics" / "gone.txt")
    )

    assert _rebuild(service)["started"] is True

    assert service.project_venv_rebuild_status()["rebuild_state"] == "done"
    assert _installed(project_root) == [
        "sympy==1.13.0"
    ]


# --- an environment built at the wrong architecture --------------------------


@pytest.mark.parametrize(
    ("system", "phrase"),
    [
        ("Darwin", "Intel (x86_64) Python, so it runs through Rosetta translation"),
        ("Windows", "x64 Python, so it runs through emulation"),
    ],
)
def test_a_translated_environment_is_a_warning_naming_the_rebuild(
    project_root: Path,
    recorded_uv: Path,
    monkeypatch: pytest.MonkeyPatch,
    system: str,
    phrase: str,
) -> None:
    """A `.venv` an earlier install built against a foreign-architecture CPython
    keeps working and runs translated.

    A macOS and Windows affordance in practice: `hardware_architecture` reads
    true hardware on both from inside a translated process, while on Linux it
    falls through to this process's own `platform.machine()` and a
    foreign-architecture venv fails to exec, which the does-not-run branch
    catches first.
    """
    from openphysics.capabilities import python as python_capability

    service = _initialized(project_root)
    monkeypatch.setattr(
        python_capability, "venv_architecture", lambda _interpreter: "x86_64"
    )
    monkeypatch.setattr(
        "openphysics.oscompat.arch.hardware_architecture", lambda **_k: "aarch64"
    )
    # The module reference in python.py's own namespace, not `platform.system`
    # itself: patching the real one would move the venv interpreter's path too
    # (`oscompat/venv.py` reads it) and the row would report a broken
    # environment instead.
    monkeypatch.setattr(
        python_capability, "platform_module", SimpleNamespace(system=lambda: system)
    )

    row = next(
        c
        for c in service.capabilities.get("python").readiness_checks()
        if c.id == "capability_python_venv"
    )
    assert row.status == "warning"
    assert phrase in row.message
    assert row.message.endswith(
        "Rebuild it on the native build under Settings → Capabilities."
    )
    assert "`.venv`" in row.message, "2.1 and 2.2 say the same of the backend's own"


def test_a_matching_architecture_is_no_warning(
    project_root: Path, recorded_uv: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openphysics.capabilities import python as python_capability

    service = _initialized(project_root)
    monkeypatch.setattr(
        python_capability, "venv_architecture", lambda _interpreter: "aarch64"
    )
    monkeypatch.setattr(
        "openphysics.oscompat.arch.hardware_architecture", lambda **_k: "aarch64"
    )
    monkeypatch.setattr(
        python_capability, "platform_module", SimpleNamespace(system=lambda: "Darwin")
    )

    row = next(
        c
        for c in service.capabilities.get("python").readiness_checks()
        if c.id == "capability_python_venv"
    )
    assert row.status == "ready"


def test_a_broken_environment_outranks_its_architecture(
    project_root: Path, recorded_uv: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The architecture branch is ordered last: a broken environment's
    architecture is not the user's problem, and a warning that displaced the
    repair instruction would be a regression."""
    from openphysics.capabilities import python as python_capability

    service = _initialized(project_root)
    interpreter = project_root / ".venv" / "bin" / "python"
    interpreter.unlink()
    interpreter.symlink_to("/nonexistent/backend/python")
    monkeypatch.setattr(
        python_capability, "venv_architecture", lambda _interpreter: "x86_64"
    )
    monkeypatch.setattr(
        "openphysics.oscompat.arch.hardware_architecture", lambda **_k: "aarch64"
    )
    monkeypatch.setattr(
        python_capability, "platform_module", SimpleNamespace(system=lambda: "Darwin")
    )

    row = next(
        c
        for c in service.capabilities.get("python").readiness_checks()
        if c.id == "capability_python_venv"
    )
    assert row.status == "warning"
    assert "no longer runs" in row.message


def test_an_unfinished_rebuild_outranks_the_architecture_warning(
    project_root: Path, recorded_uv: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both are warnings on an environment that works; the one with a recovery
    to hand comes first."""
    from openphysics.capabilities import python as python_capability

    service = _initialized(project_root)
    snapshot = service.project_venv_snapshot_path()
    snapshot.write_text("sympy==1.13.0\n", encoding="utf-8")
    service.store.record_venv_rebuild_snapshot(str(snapshot))
    monkeypatch.setattr(
        python_capability, "venv_architecture", lambda _interpreter: "x86_64"
    )
    monkeypatch.setattr(
        "openphysics.oscompat.arch.hardware_architecture", lambda **_k: "aarch64"
    )
    monkeypatch.setattr(
        python_capability, "platform_module", SimpleNamespace(system=lambda: "Darwin")
    )

    row = next(
        c
        for c in service.capabilities.get("python").readiness_checks()
        if c.id == "capability_python_venv"
    )
    assert row.status == "warning"
    assert "did not finish" in row.message


# --- what counts as a write to the project environment -----------------------


def test_a_creation_in_flight_reads_as_a_project_environment_write(
    project_root: Path, recorded_uv: Path, monkeypatch
) -> None:
    """The case the rebuild job record cannot see.

    A creation started anywhere but a rebuild — the daemon's startup
    derivations, a capability-enable transition, the Install action — writes
    into ``.venv`` for as long as ``uv venv`` runs, and
    ``project_venv_rebuild_in_flight`` reads a job record only
    ``rebuild_project_venv`` writes. The write-lock counter is what makes the
    one reader answer for all of them.
    """
    import shutil
    import threading
    import time

    service = _initialized(project_root)
    shutil.rmtree(project_root / ".venv")
    assert service.project_venv_write_in_flight() is False
    monkeypatch.setenv("OP_UV_VENV_SLEEP_S", "2")

    worker = threading.Thread(
        target=service.ensure_project_venv, kwargs={"trigger": "startup"}
    )
    worker.start()
    try:
        deadline = time.monotonic() + 10
        while (
            time.monotonic() < deadline and not service.project_venv_write_in_flight()
        ):
            time.sleep(0.01)
        assert service.project_venv_write_in_flight() is True
        assert service.project_venv_rebuild_in_flight() is False, (
            "the rebuild record is exactly what misses a plain creation"
        )
    finally:
        worker.join(30)
    assert service.project_venv_write_in_flight() is False
    assert service.capabilities.get("python").resolve_venv_interpreter() is not None


def test_a_rebuild_reads_as_a_write_before_its_worker_reaches_the_lock(
    project_root: Path, recorded_uv: Path, monkeypatch
) -> None:
    """The hand-off window the counter cannot see.

    ``rebuild_project_venv`` records the job synchronously and then starts a
    worker; between those the environment is about to be written and no lock is
    held yet. With the worker body replaced by a no-op the counter never rises,
    so this passes only because the job record is read too.
    """
    service = _initialized(project_root)
    monkeypatch.setattr(service, "_run_project_venv_rebuild", lambda *_a, **_k: None)

    assert service.rebuild_project_venv()["started"] is True
    assert service.project_venv_write_in_flight() is True


def test_an_install_into_an_existing_environment_reads_as_a_write(
    project_root: Path, recorded_uv: Path, monkeypatch
) -> None:
    """The commonest writer of all, and the one the lock never sees.

    ``ensure_project_venv`` returns at its ``"exists"`` early-out one line above
    the acquisition, so for every project that initialization already built an
    environment for — which is every project — the Install action takes no lock
    and the whole write is the ``uv pip install`` that follows. Reading the lock
    alone answers ``False`` on every poll while that subprocess runs.
    """
    import threading
    import time

    from openphysics import service as service_module

    service = _initialized(project_root)
    python = service.capabilities.get("python")
    assert python.resolve_venv_interpreter() is not None, (
        "initialization builds the environment: this is the `exists` path"
    )
    assert service.project_venv_write_in_flight() is False

    monkeypatch.setenv("OP_UV_PIP_INSTALL_SLEEP_S", "2")
    commands = python.install_package_commands("sympy", uv_path=service_module.resolve_uv())

    def _pip_install_started() -> bool:
        return any(run["argv"][:2] == ["pip", "install"] for run in _runs(recorded_uv))

    worker = threading.Thread(
        target=service._run_install_job, args=("sympy", "sympy", commands, True)
    )
    worker.start()
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not _pip_install_started():
            time.sleep(0.01)
        assert _pip_install_started(), "the fake uv never reached pip install"
        samples: list[bool] = []
        window = time.monotonic() + 1.0
        while time.monotonic() < window:
            samples.append(service.project_venv_write_in_flight())
            time.sleep(0.02)
    finally:
        worker.join(30)

    assert samples and all(samples), (
        "the package install writes into `.venv` for its whole duration: "
        f"{samples.count(False)} of {len(samples)} polls read it as idle"
    )
    assert service.project_venv_rebuild_in_flight() is False, (
        "the rebuild record is not what covers an Install"
    )
    assert service.project_venv_write_in_flight() is False
    assert _installed(project_root) == ["sympy"]


# --- the rebuild's own recompose ---------------------------------------------
#
# The rebuild used to end at `bump_settings_revision()`, leaving the recompose
# to the reconcile loop's next 2 s tick. Nothing pokes that loop, so the tick
# lands after the worker has dropped the write counter — and the shutdown wait,
# which reads that counter, returns within one 50 ms poll. A pass that starts
# then writes the harness's agent files after the daemon reported itself
# stopped. The rebuild now composes inline, on the thread still holding the
# counter open, so there is nothing left for the reconciler to react to.


def _compose_spy(service: BackendService) -> list[dict]:
    """Record each ``request_compose``: which thread, and what it still holds."""
    import threading

    seen: list[dict] = []
    real = service.request_compose

    def _spy(*args, **kwargs):
        seen.append(
            {
                "trigger": kwargs.get("trigger"),
                "thread": threading.current_thread().name,
                "venv_writers": service._venv_writers,
                # `RLock.acquire(blocking=False)` succeeds for the thread that
                # already holds it, so this reads "held by me" without blocking.
                "holds_venv_lock": _holds_venv_lock(service),
            }
        )
        return real(*args, **kwargs)

    service.request_compose = _spy  # type: ignore[method-assign]
    return seen


def _holds_venv_lock(service: BackendService) -> bool:
    if service._project_venv_lock.acquire(blocking=False):
        service._project_venv_lock.release()
        # Reentrant, so success means either "free" or "mine". A writer is
        # counted exactly when it holds it, which separates the two.
        return service._venv_writers > 0
    return False


def test_the_rebuild_composes_inline_while_it_still_holds_the_write_counter(
    project_root: Path, recorded_uv: Path
) -> None:
    """The recompose must land inside the window the shutdown wait watches.

    Not merely "a compose happens eventually": the reconcile loop would give
    that, two seconds later, after the wait has returned. What closes the hole
    is that the pass runs on the worker thread before it drops the counter.
    """
    service = _initialized(project_root)
    _install(project_root, "sympy==1.13.0")
    seen = _compose_spy(service)

    assert _rebuild(service)["started"] is True

    assert seen, (
        "the rebuild finished without requesting a compose: the recompose is "
        "left to the reconcile loop, which ticks after the write counter drops"
    )
    assert all(row["venv_writers"] > 0 for row in seen), (
        "a compose requested after the counter dropped is one the shutdown "
        f"wait cannot see: {seen}"
    )
    assert all(row["holds_venv_lock"] for row in seen), seen
    assert all("rebuild" in (row["trigger"] or "") for row in seen), seen
    # And it ran on the worker, not handed to some other thread.
    assert all(row["thread"].startswith("openphysics-venv-rebuild") for row in seen), seen


def test_the_untouched_rebuild_arm_does_not_compose(
    project_root: Path, recorded_uv: Path, monkeypatch
) -> None:
    """Step two's early return is the one arm that changed nothing.

    It returns before the snapshot record and before the tree is removed, so
    the environment is byte-for-byte what it was. Every other arm — including
    the failures — has either emptied `.venv` or refilled it, and composes.
    """
    service = _initialized(project_root)
    _install(project_root, "sympy==1.13.0")
    monkeypatch.setenv("OP_UV_FREEZE_FAIL", "1")
    seen = _compose_spy(service)

    assert _rebuild(service)["started"] is True

    assert service.project_venv_rebuild_status()["rebuild_state"] == "failed"
    assert seen == [], f"nothing was touched, so nothing needs recomposing: {seen}"


def test_a_rebuild_that_could_not_recreate_still_composes(
    project_root: Path, recorded_uv: Path, monkeypatch
) -> None:
    """The arm that matters most: `.venv` is gone and could not be rebuilt.

    Gating the recompose on success would skip it exactly where the environment
    changed most — the capability's availability just fell away.
    """
    service = _initialized(project_root)
    _install(project_root, "sympy==1.13.0")
    seen = _compose_spy(service)
    monkeypatch.setenv("OP_UV_VENV_FAIL", "1")

    assert _rebuild(service)["started"] is True

    assert service.project_venv_rebuild_status()["rebuild_message"].startswith(
        "The project's Python environment could not be recreated."
    )
    assert seen, "the environment was emptied and never recomposed"
    assert all(row["venv_writers"] > 0 for row in seen), seen


# --- the other package environment -------------------------------------------
#
# The write counter was entered only for venv-shaped installs, on the reasoning
# that a Julia install writes no `.venv`. True of the directory, false of the
# project: `Pkg.add` runs under `--project=<project_root>` and records the add
# in the project's own `Project.toml`/`Manifest.toml`, for up to
# `INSTALL_COMMAND_TIMEOUT_S` (1800 s). The stage's promise is about the project
# tree, so every install's command loop is counted, whatever provisions it.


def test_a_no_venv_install_still_counts_as_writing_the_project(
    project_root: Path, recorded_uv: Path
) -> None:
    """A Julia-shaped install: `uses_venv` false, and still a project writer.

    Driven against a stand-in subprocess rather than a real interpreter — no
    test machine is assumed to have Julia — but through the real
    ``_run_install_job``, which is where the gate was.
    """
    import threading
    import time

    from openphysics import daemon

    service = _initialized(project_root)
    assert service.project_venv_write_in_flight() is False

    # Stands in for `julia --project=<root> -e 'using Pkg; Pkg.add(...)'`: a
    # child that holds the project open for a while and writes nothing we care
    # about here.
    command = [sys.executable, "-c", "import time; time.sleep(2)"]

    worker = threading.Thread(
        target=service._run_install_job,
        args=("symbolics", "Symbolics", [command], False),
    )
    worker.start()
    try:
        deadline = time.monotonic() + 10
        while (
            time.monotonic() < deadline and not service.project_venv_write_in_flight()
        ):
            time.sleep(0.01)
        samples = []
        window = time.monotonic() + 1.0
        while time.monotonic() < window:
            samples.append(
                (
                    service.project_venv_write_in_flight(),
                    daemon._work_still_in_flight(service),
                )
            )
            time.sleep(0.02)
    finally:
        worker.join(30)

    assert samples, "the install finished before it could be sampled"
    unseen = [pair for pair in samples if not all(pair)]
    assert not unseen, (
        "a Julia install writes the project's Project.toml/Manifest.toml for as "
        "long as Pkg.add runs, and the shutdown wait could not see it: "
        f"{len(unseen)} of {len(samples)} samples read idle"
    )
    assert service.project_venv_write_in_flight() is False


def test_the_venv_only_work_is_still_gated_on_the_family(
    project_root: Path, recorded_uv: Path
) -> None:
    """Dropping the counter's gate must not drop the one `uses_venv` still owns.

    A no-venv install writes no `requirements.txt` pin and runs no environment
    creation; only the counter's coverage became universal.
    """
    import shutil

    service = _initialized(project_root)
    shutil.rmtree(project_root / ".venv")
    baseline = len(_runs(recorded_uv))

    service._run_install_job("symbolics", "Symbolics", [["/bin/true"]], False)

    assert _runs(recorded_uv)[baseline:] == [], "a no-venv install built a venv"
    assert not (project_root / "requirements.txt").exists()
