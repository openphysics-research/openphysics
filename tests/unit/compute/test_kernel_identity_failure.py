"""The Mathematica kernel identity probe says what failed.

The probe returns the identity or ``None``, as every caller and every
replacement of it in the suite expects. When the real probe fails it also
records the kind of failure for the route resolver, on the resolver's thread: a
timeout with its bound, a non-zero exit with its code, output it cannot read, or
a launcher that cannot be started. The kernel readiness row names that kind,
without a path; the project log carries one warning per kind with the head of
the probe's output, the licensing block's serial number and license path taken
out and the rest cut at 200 characters; and a later identification, by a probe
or by an evaluation through the route, logs the recovery with how it was taken.
A ``None`` without a record keeps the row's general text. The log rows are
written for an enabled capability in a project that exists. The process's
store keeps the route a probe resolved, and with it the failure, until an
evaluation through the route, or in the engine an MCP server's record,
supplies the kernel's identity; a route from which no version was read is
resolved again once a capability object is built, and every route once the
host is rescanned.

Every launcher here is a stand-in named through the capability's configuration,
or, in ``auto`` mode, the one launcher on a ``PATH`` of the test's own.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil
import pytest

from openphysics.capabilities import _compute_children, mathematica as mathematica_module
from openphysics.capabilities.base import screen_availability
from openphysics.capabilities.mathematica import MathematicaCapability, MathematicaConfig
from openphysics.capabilities.mathematica_paths import WolframKernelCandidate
from openphysics.logging import ProjectLogger, read_log_records
from openphysics.project import ProjectPaths

#: The real compute probe runner, taken before the suite's hermetic
#: fixture replaces it, so the stand-in launchers below are what runs.
_REAL_RUN = _compute_children.run

_KERNEL = "capability_mathematica_kernel"

_GENERAL = (
    "WolframScript is available, but OpenPhysics could not identify its active "
    "kernel during the bounded readiness probe. The selected route remains "
    "available; calls will report their native result."
)

_IDENTITY_LINE = mathematica_module._KERNEL_IDENTITY_MARKER + json.dumps(
    {
        "version": "14.0.0 for Linux x86 (64-bit)",
        "version_number": 14.0,
        "release_number": 0,
        "system_id": "Linux-x86-64",
        "kernel_command_path": "/mock/WolframKernel",
    }
)

_ANSWERING = f"printf '%s\\n' '{_IDENTITY_LINE}'\n"


def _specific(reason: str) -> str:
    return (
        "WolframScript is available, but OpenPhysics could not identify its "
        f"active kernel: {reason}. The selected route remains available; calls "
        "will report their native result."
    )


def _real_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Use the real runner with no hermetic identity."""
    monkeypatch.setattr(_compute_children, "run", _REAL_RUN)
    monkeypatch.delenv("OPENPHYSICS_TEST_HERMETIC", raising=False)


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectPaths:
    """A project that exists, with the real runner and the
    probe's own bound."""
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    (root / ".openphysics" / "graph.db").touch()
    (root / ".openphysics" / "config.json").write_text("{}", encoding="utf-8")
    _real_probe(monkeypatch)
    project = ProjectPaths(root)
    assert project.exists()
    return project


def _launcher(directory: Path, body: str, *, mode: int = 0o755) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "wolframscript"
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(mode)
    return path


def _capability(
    paths: ProjectPaths,
    launcher: Path,
    logger: ProjectLogger | None = None,
    *,
    enabled: bool = True,
) -> MathematicaCapability:
    return MathematicaCapability(
        paths,
        MathematicaConfig(
            enabled=enabled, operating_mode="binary", wolframscript_path=str(launcher)
        ),
        logger=logger,
    )


def _rows(capability: MathematicaCapability) -> dict:
    return {check.id: check for check in capability.host_readiness_checks()}


def _records(paths: ProjectPaths, event: str) -> list[dict]:
    return [record for record in read_log_records(paths) if record["event"] == event]


@pytest.mark.parametrize(
    ("body", "mode", "bound", "kind", "reason", "head"),
    [
        ("echo starting >&2\nexec sleep 30\n", 0o755, 1.0, "timeout",
         "the readiness probe did not finish within 1 s", "starting"),
        ("echo starting >&2\nexec sleep 30\n", 0o755, 0.5, "timeout",
         "the readiness probe did not finish within 0.5 s", None),
        ("echo 'kernel refused to start' >&2\nexit 3\n", 0o755, None, "exit",
         "the readiness probe exited with code 3", "kernel refused to start"),
        ("echo 'Wolfram Language 14.0 banner, no identity'\n", 0o755, None, "output",
         "the readiness probe's output could not be read",
         "Wolfram Language 14.0 banner, no identity"),
        ("exit 0\n", 0o644, None, "spawn",
         "the readiness probe could not be started (Permission denied)", None),
    ],
    ids=["timeout-whole-bound", "timeout-fractional-bound", "exit", "output", "spawn"],
)
def test_each_kind_of_failure_is_named_in_the_row_and_logged(
    paths: ProjectPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    body: str,
    mode: int,
    bound: float | None,
    kind: str,
    reason: str,
    head: str | None,
) -> None:
    """A timeout runs under a bound of its own; every other kind under the
    probe's, which a stand-in that answers at once keeps on a loaded host. The
    timeout's output is read as bytes."""
    if bound is not None:
        monkeypatch.setattr(mathematica_module, "_KERNEL_IDENTITY_TIMEOUT_S", bound)
    launcher = _launcher(tmp_path / "bin", body, mode=mode)
    capability = _capability(paths, launcher)

    rows = _rows(capability)

    kernel = rows[_KERNEL]
    assert kernel.status == "warning"
    assert kernel.message == _specific(reason)
    assert str(tmp_path) not in kernel.message
    assert rows["capability_mathematica_executable"].status == "ready"
    assert screen_availability(list(rows.values())) == (True, "")

    [failed] = _records(paths, "capability_probe_failed")
    assert failed["level"] == "warning"
    assert failed["message"] == "The Mathematica kernel identity probe failed."
    assert failed["context"]["kind"] == kind
    [record] = failed["context"]["records"]
    assert record["kind"] == kind
    assert record["command"] == [str(launcher)]
    if head is not None:
        assert record["head"] == head
    if kind == "timeout":
        assert record["timeout_s"] == bound
    if kind == "exit":
        assert record["exit_code"] == 3
    if kind == "spawn":
        assert "Permission denied" in record["error"]

    _rows(capability)
    assert len(_records(paths, "capability_probe_failed")) == 1


def test_the_licensing_blocks_identifiers_stay_out_of_the_log(
    paths: ProjectPaths, tmp_path: Path
) -> None:
    launcher = _launcher(
        tmp_path / "bin",
        "echo 'Wolfram Language is not activated.' >&2\n"
        "echo 'SN=1234-5678-ABCDEF' >&2\n"
        "echo 'License path:  /opt/wolfram/Licensing/mathpass' >&2\n"
        "exit 3\n",
    )

    _rows(_capability(paths, launcher))

    [failed] = _records(paths, "capability_probe_failed")
    [record] = failed["context"]["records"]
    assert record["head"] == "Wolfram Language is not activated."
    log_text = paths.log_path.read_text(encoding="utf-8")
    assert "1234-5678-ABCDEF" not in log_text
    assert "mathpass" not in log_text


@pytest.mark.skipif(sys.platform == "win32", reason="the launcher is a POSIX shell script")
@pytest.mark.parametrize("launcher_end", ["wait", "exit 0"], ids=["live", "exited"])
def test_a_timed_out_identity_probe_stops_its_launcher_and_kernel(
    paths: ProjectPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, launcher_end: str
) -> None:
    pids = tmp_path / "pids"
    launcher = _launcher(
        tmp_path / "bin",
        "trap '' TERM\n"
        "sleep 30 &\n"
        f'printf "%s %s\\n" "$$" "$!" > {shlex.quote(str(pids))}\n'
        "echo starting >&2\n"
        f"{launcher_end}\n",
    )
    monkeypatch.setattr(mathematica_module, "_KERNEL_IDENTITY_TIMEOUT_S", 1.0)
    registry = _compute_children._Registry()
    monkeypatch.setattr(_compute_children, "_REGISTRY", registry)
    registered_at_stop = []
    stop = _compute_children.stop_trees

    def record_stop(handles, grace):
        registered_at_stop.extend(handle.pid for handle in registry.children)
        stop(handles, grace)

    monkeypatch.setattr(_compute_children, "stop_trees", record_stop)
    try:
        rows = _rows(_capability(paths, launcher))

        assert rows[_KERNEL].message == _specific(
            "the readiness probe did not finish within 1 s"
        )
        [failed] = _records(paths, "capability_probe_failed")
        assert failed["context"]["records"][0]["head"] == "starting"
        launcher_pid, child_pid = map(int, pids.read_text().split())
        assert registered_at_stop == [launcher_pid]
        assert not psutil.pid_exists(launcher_pid)
        try:
            child = psutil.Process(child_pid)
            deadline = time.monotonic() + 1.0
            while child.status() != psutil.STATUS_ZOMBIE:
                assert time.monotonic() < deadline, child.status()
                time.sleep(0.01)
        except psutil.NoSuchProcess:
            pass
    finally:
        if pids.exists():
            for pid in map(int, pids.read_text().split()):
                try:
                    child = psutil.Process(pid)
                    if child.status() != psutil.STATUS_ZOMBIE:
                        child.kill()
                except psutil.NoSuchProcess:
                    pass


@pytest.mark.skipif(sys.platform == "win32", reason="the launcher is a POSIX shell script")
def test_a_probe_landing_after_shutdown_stops_its_orphaned_child(
    paths: ProjectPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    child_file = tmp_path / "child"
    launcher = _launcher(
        tmp_path / "bin", f'/bin/sleep 30 &\nprintf "%s\\n" "$!" > {shlex.quote(str(child_file))}\n'
    )
    registry = _compute_children._Registry()
    monkeypatch.setattr(_compute_children, "_REGISTRY", registry)
    real_popen = subprocess.Popen
    closer = threading.Thread(target=_compute_children.stop_all)

    def finish_launcher_during_shutdown(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        assert process.wait(timeout=2) == 0
        closer.start()
        deadline = time.monotonic() + 1.0
        while not registry.closing:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        return process

    # Model the registry having closed while the launcher was being created.
    monkeypatch.setattr(subprocess, "Popen", finish_launcher_during_shutdown)
    try:
        assert mathematica_module._probe_kernel_identity((str(launcher),), timeout_s=0.25) is None
        closer.join(timeout=2)
        assert not closer.is_alive()
        assert registry.in_flight == 0
        try:
            child = psutil.Process(int(child_file.read_text()))
            deadline = time.monotonic() + 1.0
            while child.status() != psutil.STATUS_ZOMBIE:
                assert time.monotonic() < deadline, child.status()
                time.sleep(0.01)
        except psutil.NoSuchProcess:
            pass
    finally:
        mathematica_module._take_kernel_probe_failure()
        if child_file.exists():
            try:
                child = psutil.Process(int(child_file.read_text()))
                if child.status() != psutil.STATUS_ZOMBIE:
                    child.kill()
            except psutil.NoSuchProcess:
                pass


@pytest.mark.skipif(sys.platform == "win32", reason="the launcher is a POSIX shell script")
def test_a_probe_that_times_out_after_closing_its_pipes_keeps_the_log_head(
    paths: ProjectPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = _launcher(
        tmp_path / "bin", "echo early head >&2\nexec >&- 2>&-\nexec /bin/sleep 30\n"
    )
    monkeypatch.setattr(mathematica_module, "_KERNEL_IDENTITY_TIMEOUT_S", 0.3)

    assert _rows(_capability(paths, launcher))[_KERNEL].status == "warning"
    [failed] = _records(paths, "capability_probe_failed")
    [record] = failed["context"]["records"]
    assert (record["kind"], record.get("head")) == ("timeout", "early head")


def test_the_head_is_cut_at_200_characters_once_the_identifiers_are_out(
    paths: ProjectPaths, tmp_path: Path
) -> None:
    launcher = _launcher(
        tmp_path / "bin",
        "echo 'SN=1234-5678-ABCDEF' >&2\n" f"echo '{'x' * 500}' >&2\n" "exit 3\n",
    )

    _rows(_capability(paths, launcher))

    [failed] = _records(paths, "capability_probe_failed")
    [record] = failed["context"]["records"]
    assert record["head"] == "x" * 200


def test_a_failure_without_a_record_keeps_the_general_message(
    paths: ProjectPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = _launcher(tmp_path / "bin", "exit 0\n")
    monkeypatch.setattr(
        mathematica_module, "_probe_kernel_identity", lambda command, **kwargs: None
    )

    rows = _rows(_capability(paths, launcher))

    assert rows[_KERNEL].message == _GENERAL
    assert _records(paths, "capability_probe_failed") == []


def test_a_record_an_earlier_probe_left_is_cleared_before_the_next(
    paths: ProjectPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = _launcher(tmp_path / "bin", "exit 0\n")
    mathematica_module._record_kernel_probe_failure(
        mathematica_module._KernelProbeFailure(
            kind="exit", command=("earlier",), exit_code=9
        )
    )
    monkeypatch.setattr(
        mathematica_module, "_probe_kernel_identity", lambda command, **kwargs: None
    )
    try:
        rows = _rows(_capability(paths, launcher))
    finally:
        mathematica_module._take_kernel_probe_failure()

    assert rows[_KERNEL].message == _GENERAL
    assert _records(paths, "capability_probe_failed") == []


def test_a_record_is_read_on_the_thread_that_left_it_only() -> None:
    failure = mathematica_module._KernelProbeFailure(
        kind="exit", command=("launcher",), exit_code=3
    )
    mathematica_module._take_kernel_probe_failure()
    read_there: list[object] = []

    def probe_thread() -> None:
        mathematica_module._record_kernel_probe_failure(failure)
        read_there.append(mathematica_module._take_kernel_probe_failure())
        mathematica_module._record_kernel_probe_failure(failure)

    worker = threading.Thread(target=probe_thread)
    worker.start()
    worker.join(timeout=10)

    assert read_there == [failure]
    assert mathematica_module._take_kernel_probe_failure() is None


def test_a_folder_that_is_not_a_project_gets_no_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _real_probe(monkeypatch)
    root = tmp_path / "folder"
    root.mkdir()
    launcher = _launcher(tmp_path / "bin", "echo 'not yet' >&2\nexit 3\n")

    rows = _rows(_capability(ProjectPaths(root), launcher))

    assert rows[_KERNEL].message == _specific("the readiness probe exited with code 3")
    assert not (root / ".openphysics").exists()


def test_a_disabled_capability_logs_no_probe_failure(
    paths: ProjectPaths, tmp_path: Path
) -> None:
    """The host snapshot takes a disabled capability's host checks too; its rows
    name the failure, and nothing is logged."""
    launcher = _launcher(tmp_path / "bin", "echo 'not yet' >&2\nexit 3\n")

    rows = _rows(_capability(paths, launcher, enabled=False))

    assert rows[_KERNEL].message == _specific("the readiness probe exited with code 3")
    assert _records(paths, "capability_probe_failed") == []


def test_a_disabled_capability_logs_no_recovery(
    paths: ProjectPaths, tmp_path: Path
) -> None:
    logger = ProjectLogger(paths, process="mcp")
    failing = _launcher(tmp_path / "failing", "echo 'not yet' >&2\nexit 3\n")
    _rows(_capability(paths, failing, logger))
    assert len(_records(paths, "capability_probe_failed")) == 1

    answering = _launcher(tmp_path / "answering", _ANSWERING)
    rows = _rows(_capability(paths, answering, logger, enabled=False))

    assert rows[_KERNEL].status == "ready"
    assert _records(paths, "capability_probe_recovered") == []


def test_a_probe_that_then_succeeds_logs_the_recovery(
    paths: ProjectPaths, tmp_path: Path
) -> None:
    """The recovery is read by a rebuilt capability, on a launcher that answers:
    a failed identification stands until a capability object is built (the
    test after this one) or an evaluation through the route supplies the
    kernel's identity."""
    logger = ProjectLogger(paths, process="mcp")
    failing = _launcher(tmp_path / "failing", "echo 'not yet' >&2\nexit 3\n")
    _rows(_capability(paths, failing, logger))
    assert len(_records(paths, "capability_probe_failed")) == 1
    assert _records(paths, "capability_probe_recovered") == []

    answering = _launcher(tmp_path / "answering", _ANSWERING)
    rows = _rows(_capability(paths, answering, logger))

    kernel = rows[_KERNEL]
    assert kernel.status == "ready"
    assert kernel.message == "Using Wolfram kernel 14.0.0."
    [recovered] = _records(paths, "capability_probe_recovered")
    assert recovered["message"] == "The Mathematica kernel is identified again."
    assert recovered["context"]["kind"] == "exit"
    assert recovered["context"]["source"] == "probe"


def test_the_first_failure_stands_until_the_capability_is_rebuilt(
    paths: ProjectPaths, tmp_path: Path
) -> None:
    """One capability object: a probe that fails, then a launcher that would
    answer. The store keeps the route the probe resolved, so the row names the
    first failure and no recovery is logged; a rebuilt capability probes
    again."""
    logger = ProjectLogger(paths, process="mcp")
    launcher = _launcher(tmp_path / "bin", "echo 'not yet' >&2\nexit 3\n")
    capability = _capability(paths, launcher, logger)
    first = _rows(capability)[_KERNEL]
    assert first.message == _specific("the readiness probe exited with code 3")

    _launcher(tmp_path / "bin", _ANSWERING)

    assert _rows(capability)[_KERNEL] == first
    assert len(_records(paths, "capability_probe_failed")) == 1
    assert _records(paths, "capability_probe_recovered") == []

    rebuilt = _rows(_capability(paths, launcher, logger))[_KERNEL]
    assert rebuilt.status == "ready"
    assert len(_records(paths, "capability_probe_recovered")) == 1


def _auto_capability(
    paths: ProjectPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    second_candidate: str,
) -> tuple[MathematicaCapability, Path, list[Path]]:
    """``auto`` mode, the stand-in launcher alone on ``PATH``, and two local
    kernel candidates. The launcher exits 3 on its own route and 4 through the
    first candidate; through the second it runs ``second_candidate``."""
    kernels = []
    for name in ("first", "second"):
        kernel = tmp_path / "kernels" / name / "WolframKernel"
        kernel.parent.mkdir(parents=True)
        kernel.write_text("", encoding="utf-8")
        kernels.append(kernel)
    candidates = [
        WolframKernelCandidate(
            path=kernel, product="Mathematica", version_text=text, version=version
        )
        for kernel, text, version in zip(kernels, ("14.1", "14.0"), ((14, 1), (14, 0)))
    ]
    monkeypatch.setattr(
        mathematica_module,
        "discover_wolfram_kernel_candidates",
        lambda **kwargs: list(candidates),
    )
    launcher = _launcher(
        tmp_path / "bin",
        'case "$*" in\n'
        f'  *"-local {kernels[0]}"*) echo first refused >&2; exit 4 ;;\n'
        f'  *"-local {kernels[1]}"*) {second_candidate} ;;\n'
        "  *) echo launcher refused >&2; exit 3 ;;\n"
        "esac\n",
    )
    monkeypatch.setenv("PATH", str(launcher.parent))
    for name in ("WOLFRAMSCRIPT_PATH", "WOLFRAMSCRIPT", "WOLFRAMSCRIPT_KERNELPATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(
        "WOLFRAMSCRIPT_CONFIGURATIONPATH", str(tmp_path / "no-wolframscript.conf")
    )
    capability = MathematicaCapability(
        paths, MathematicaConfig(enabled=True, operating_mode="auto")
    )
    return capability, launcher, kernels


def test_auto_mode_keeps_the_record_of_every_route_it_tried(
    paths: ProjectPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capability, launcher, kernels = _auto_capability(
        paths, tmp_path, monkeypatch, second_candidate=_ANSWERING.strip()
    )

    rows = _rows(capability)

    route = capability.backend._selected_route()
    assert route.fallback_used
    assert route.command == (str(launcher), "-local", str(kernels[1]))
    assert [(failure.kind, failure.exit_code) for failure in route.probe_failures] == [
        ("exit", 3),
        ("exit", 4),
    ]
    assert route.probe_failure.exit_code == 3
    assert rows[_KERNEL].status == "ready"
    assert rows[_KERNEL].message == (
        "Using Wolfram kernel 14.0.0 through automatic local-kernel fallback."
    )
    assert _records(paths, "capability_probe_failed") == []


@pytest.mark.skipif(sys.platform == "win32", reason="the launcher is a POSIX shell script")
def test_auto_mode_leaves_time_for_a_fallback_after_stopping_a_probe(
    paths: ProjectPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capability, launcher, kernels = _auto_capability(
        paths, tmp_path, monkeypatch, second_candidate=_ANSWERING.strip()
    )
    _launcher(
        launcher.parent,
        f'if [ "$1" = "-local" ]; then {_ANSWERING.strip()}; exit 0; fi\n'
        "trap '' TERM\nexec /bin/sleep 30\n",
    )
    monkeypatch.setattr(mathematica_module, "_KERNEL_IDENTITY_TIMEOUT_S", 0.22)
    monkeypatch.setattr(mathematica_module, "_KERNEL_ROUTE_SELECTION_TIMEOUT_S", 0.58)

    started = time.monotonic()
    rows = _rows(capability)
    assert time.monotonic() - started < 0.68
    route = capability.backend._selected_route()
    assert route.command == (str(launcher), "-local", str(kernels[0]))
    assert route.probe_failure.kind == "timeout"
    assert rows[_KERNEL].status == "ready"


def test_auto_mode_names_the_launchers_failure_and_logs_every_route(
    paths: ProjectPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capability, launcher, kernels = _auto_capability(
        paths, tmp_path, monkeypatch, second_candidate="echo second refused >&2; exit 5"
    )

    rows = _rows(capability)

    assert rows[_KERNEL].message == _specific("the readiness probe exited with code 3")
    [failed] = _records(paths, "capability_probe_failed")
    assert [
        (record["command"], record["exit_code"], record["head"])
        for record in failed["context"]["records"]
    ] == [
        ([str(launcher)], 3, "launcher refused"),
        ([str(launcher), "-local", str(kernels[0])], 4, "first refused"),
        ([str(launcher), "-local", str(kernels[1])], 5, "second refused"),
    ]
