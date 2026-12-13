from __future__ import annotations

import errno
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from openphysics.capabilities.mathematica_paths import (
    candidate_wolfram_user_library_dirs,
    discover_wolfram_kernel_candidates,
)
from openphysics.oscompat import executables as executables_module
from openphysics.oscompat import (
    FileLock,
    MemoryWatchState,
    ProcessTreeController,
    StandardDirs,
    detect_platform_profile,
    find_executable,
    is_executable,
    probe_executable_version,
)
from openphysics.oscompat import executables as oscompat_executables
from openphysics.providers.codex_paths import resolve_codex_paths


def test_detect_linux_profile_uses_xdg_roots() -> None:
    profile = detect_platform_profile(
        {
            "HOME": "/home/researcher",
            "XDG_CONFIG_HOME": "/tmp/config",
            "XDG_DATA_HOME": "/tmp/data",
            "XDG_CACHE_HOME": "/tmp/cache",
            "XDG_RUNTIME_DIR": "/tmp/runtime",
        },
        system="Linux",
    )

    assert profile.os_name == "linux"
    assert profile.home == Path("/home/researcher")
    assert profile.config_root == Path("/tmp/config")
    assert profile.data_root == Path("/tmp/data")
    assert profile.cache_root == Path("/tmp/cache")
    assert profile.runtime_root == Path("/tmp/runtime")
    assert profile.case_sensitive_paths is True

    dirs = StandardDirs(profile)
    assert dirs.app_config_dir("openphysics") == Path("/tmp/config/openphysics")
    assert dirs.app_data_dir("openphysics") == Path("/tmp/data/openphysics")
    assert dirs.app_cache_dir("openphysics") == Path("/tmp/cache/openphysics")
    assert dirs.app_runtime_dir("openphysics") == Path("/tmp/runtime/openphysics")


def test_detect_macos_profile_uses_library_roots() -> None:
    profile = detect_platform_profile({}, home="/Users/researcher", system="Darwin")

    assert profile.os_name == "macos"
    assert profile.config_root == Path("/Users/researcher/Library/Application Support")
    assert profile.data_root == Path("/Users/researcher/Library/Application Support")
    assert profile.cache_root == Path("/Users/researcher/Library/Caches")
    assert profile.runtime_root is None
    assert profile.case_sensitive_paths is False


def test_detect_windows_profile_uses_appdata_roots() -> None:
    profile = detect_platform_profile(
        {
            "USERPROFILE": "C:/Users/researcher",
            "APPDATA": "C:/Users/researcher/AppData/Roaming",
            "LOCALAPPDATA": "C:/Users/researcher/AppData/Local",
        },
        system="Windows",
    )

    assert profile.os_name == "windows"
    assert profile.home == Path("C:/Users/researcher")
    assert profile.config_root == Path("C:/Users/researcher/AppData/Roaming")
    assert profile.data_root == Path("C:/Users/researcher/AppData/Local")
    assert profile.cache_root == Path("C:/Users/researcher/AppData/Local")
    assert profile.case_sensitive_paths is False


def test_detect_windows_profile_passes_over_relative_environment_roots(tmp_path: Path) -> None:
    profile = detect_platform_profile(
        {
            "USERPROFILE": "relative/user",
            "HOME": str(tmp_path),
            "APPDATA": "relative/config",
            "LOCALAPPDATA": "relative/local",
        },
        system="Windows",
    )

    assert profile.home == tmp_path
    assert profile.config_root == tmp_path / "AppData" / "Roaming"
    assert profile.data_root == profile.cache_root == profile.config_root


def test_find_executable_precedence(tmp_path: Path) -> None:
    explicit = tmp_path / "explicit-tool"
    env_tool = tmp_path / "env-tool"
    path_dir = tmp_path / "bin"
    path_tool = path_dir / "path-tool"
    path_dir.mkdir()
    for path in (explicit, env_tool, path_tool):
        path.write_text("#!/bin/sh\n", encoding="utf-8")
        path.chmod(0o755)

    env = {"TOOL_PATH": str(env_tool), "PATH": str(path_dir)}

    assert find_executable(
        "path-tool", explicit_path=explicit, env_var="TOOL_PATH", env=env
    ) == str(explicit)
    assert find_executable("path-tool", env_var="TOOL_PATH", env=env) == str(env_tool)
    assert find_executable("path-tool", env=env) == str(path_tool)
    assert (
        find_executable("path-tool", explicit_path=tmp_path / "missing", env=env)
        is None
    )


def test_is_executable_posix_keys_on_exec_bit(tmp_path: Path) -> None:
    posix = detect_platform_profile({}, home="/home/r", system="Linux")
    plain = tmp_path / "plain.txt"
    plain.write_text("data", encoding="utf-8")
    runnable = tmp_path / "tool"
    runnable.write_text("#!/bin/sh\n", encoding="utf-8")
    os.chmod(runnable, 0o755)

    assert is_executable(plain, profile=posix) is False
    assert is_executable(runnable, profile=posix) is True
    assert is_executable(tmp_path / "missing", profile=posix) is False


def test_is_executable_windows_keys_on_pathext(tmp_path: Path) -> None:
    windows = detect_platform_profile(
        {"USERPROFILE": "C:\\Users\\r", "APPDATA": "C:\\Users\\r\\AppData\\Roaming"},
        system="Windows",
    )
    script = tmp_path / "wrapper.py"
    script.write_text("print(1)", encoding="utf-8")
    exe = tmp_path / "tool.EXE"
    exe.write_text("binary", encoding="utf-8")

    # No exec bit on Windows; extension membership in PATHEXT decides.
    assert is_executable(exe, profile=windows) is True
    assert is_executable(script, profile=windows) is False
    assert is_executable(script, profile=windows, env={"PATHEXT": ".PY;.EXE"}) is True


class _FakeCompleted:
    def __init__(self, *, returncode: int, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _stub_run(
    monkeypatch: pytest.MonkeyPatch,
    *,
    returncode: int = 0,
    stdout: str = "",
    stderr: str = "",
    raises: BaseException | None = None,
) -> dict[str, Any]:
    captured: dict[str, Any] = {}

    def fake_run(cmd: Any, **kwargs: Any) -> _FakeCompleted:
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        if raises is not None:
            raise raises
        return _FakeCompleted(returncode=returncode, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(oscompat_executables.subprocess, "run", fake_run)
    return captured


def test_probe_executable_version_returns_stripped_stdout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _stub_run(
        monkeypatch, returncode=0, stdout="  pdfTeX 3.14 (TeX Live 2024)\n  "
    )
    assert (
        probe_executable_version("/usr/bin/pdflatex") == "pdfTeX 3.14 (TeX Live 2024)"
    )
    assert captured["cmd"] == ["/usr/bin/pdflatex", "--version"]
    assert captured["kwargs"]["timeout"] == 5.0
    assert captured["kwargs"]["capture_output"] is True
    assert captured["kwargs"]["text"] is True
    assert captured["kwargs"]["check"] is False


def test_probe_executable_version_falls_back_to_stderr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_run(monkeypatch, returncode=0, stdout="", stderr="banner-on-stderr\n")
    assert probe_executable_version("/usr/bin/tool") == "banner-on-stderr"


def test_probe_executable_version_returns_none_on_nonzero_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_run(monkeypatch, returncode=1, stdout="not used")
    assert probe_executable_version("/usr/bin/tool") is None


def test_probe_executable_version_returns_none_on_empty_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_run(monkeypatch, returncode=0, stdout="   \n  ")
    assert probe_executable_version("/usr/bin/tool") is None


def test_probe_executable_version_returns_none_on_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_run(monkeypatch, raises=subprocess.TimeoutExpired(cmd="tool", timeout=5.0))
    assert probe_executable_version("/usr/bin/tool") is None


def test_probe_executable_version_returns_none_on_os_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_run(monkeypatch, raises=FileNotFoundError("no such binary"))
    assert probe_executable_version("/usr/bin/tool") is None


def test_probe_executable_version_returns_none_for_empty_executable() -> None:
    assert probe_executable_version("") is None


def test_probe_executable_version_passes_custom_args_and_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _stub_run(monkeypatch, returncode=0, stdout="ok")
    probe_executable_version(Path("/opt/tool"), args=("-V", "--quiet"), timeout=2.5)
    assert captured["cmd"] == ["/opt/tool", "-V", "--quiet"]
    assert captured["kwargs"]["timeout"] == 2.5


@pytest.mark.skipif(os.name == "nt", reason="Unix flock timeout behavior")
def test_file_lock_timeout_on_held_unix_lock(tmp_path: Path) -> None:
    import fcntl

    lock_path = tmp_path / "openphysics.lock"
    with lock_path.open("a+b") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(TimeoutError):
            with FileLock(lock_path, timeout_seconds=0.02).acquire():
                pass
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@pytest.mark.parametrize("platform,code", [("unix", errno.ENOLCK), ("windows", errno.EBADF)])
def test_file_lock_propagates_unexpected_native_errors_without_waiting(
    platform: str, code: int, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    original = OSError(code, os.strerror(code))
    attempts = []

    def fail(*_):
        attempts.append(True)
        raise original

    lock = FileLock(tmp_path / "lock", timeout_seconds=0.02)
    with pytest.raises(OSError) as exc_info:
        if platform == "windows":
            fake = SimpleNamespace(locking=fail, LK_NBLCK=1, LK_UNLCK=2)
            monkeypatch.setitem(sys.modules, "msvcrt", fake)
            with lock.path.open("a+b") as handle:
                next(lock._acquire_windows(handle))
        else:
            fcntl = pytest.importorskip("fcntl")
            monkeypatch.setattr(fcntl, "flock", fail)
            with lock.acquire():
                pytest.fail("the unexpected native error did not stop lock acquisition")

    assert exc_info.value is original
    assert attempts == [True]


class _FakeMemoryInfo:
    def __init__(self, rss: int) -> None:
        self.rss = rss


class _FakeProcess:
    def __init__(
        self, pid: int, rss: int, children: list["_FakeProcess"] | None = None
    ) -> None:
        self.pid = pid
        self._rss = rss
        self._children = children or []
        self.terminated = False
        self.killed = False

    def memory_info(self) -> _FakeMemoryInfo:
        return _FakeMemoryInfo(self._rss)

    def children(self, *, recursive: bool) -> list["_FakeProcess"]:
        return list(self._children)

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True

    def is_running(self) -> bool:
        return True

    def status(self) -> str:
        return "running"


class _FakePsutil:
    class NoSuchProcess(Exception):
        pass

    class ZombieProcess(Exception):
        pass

    class AccessDenied(Exception):
        pass

    def __init__(self, root: _FakeProcess) -> None:
        self.root = root

    def Process(self, pid: int) -> _FakeProcess:
        if pid != self.root.pid:
            raise self.NoSuchProcess(pid)
        return self.root


@pytest.mark.asyncio
async def test_process_tree_controller_collects_rss_and_watchdog_terminates_tree() -> (
    None
):
    child = _FakeProcess(pid=2, rss=40)
    root = _FakeProcess(pid=1, rss=80, children=[child])
    controller = ProcessTreeController(psutil_module=_FakePsutil(root))

    assert controller.collect_rss_bytes(1) == 120

    result = await controller.watch_rss_limit(
        1, 100, poll_interval=0.01, grace_seconds=0
    )

    assert result.exceeded is True
    assert result.limit_bytes == 100
    assert result.observed_bytes == 120
    assert root.terminated is True
    assert child.terminated is True
    assert root.killed is True
    assert child.killed is True


class _VerdictReadingProcess(_FakeProcess):
    """A process whose termination reads what the watch's state holds at that
    moment."""

    def __init__(self, pid: int, rss: int, state: MemoryWatchState) -> None:
        super().__init__(pid=pid, rss=rss)
        self.state = state
        self.verdicts_at_termination: list[object] = []

    def terminate(self) -> None:
        self.verdicts_at_termination.append(self.state.verdict)
        super().terminate()


@pytest.mark.asyncio
async def test_the_watch_stores_its_verdict_before_it_stops_the_tree() -> None:
    """Fails where the verdict reaches the state only with the watch's return,
    which comes after the tree's grace: a caller that has stopped waiting by
    then would read no verdict for a tree the watch stopped."""
    state = MemoryWatchState()
    root = _VerdictReadingProcess(pid=1, rss=120, state=state)
    controller = ProcessTreeController(psutil_module=_FakePsutil(root))

    result = await controller.watch_rss_limit(
        1, 100, poll_interval=0.01, grace_seconds=0, state=state
    )

    assert root.verdicts_at_termination == [result]
    assert result.exceeded is True and result.observed_bytes == 120
    assert state.verdict is result
    assert state.peak_bytes == 120


class _SequencedProcess(_FakeProcess):
    """A process whose RSS follows a script, one reading per poll."""

    def __init__(self, pid: int, samples: list[int]) -> None:
        super().__init__(pid=pid, rss=0)
        self.samples = samples

    def memory_info(self) -> _FakeMemoryInfo:
        return _FakeMemoryInfo(self.samples.pop(0))


class _VanishingPsutil(_FakePsutil):
    """The scripted process, and no process at all once the script runs out."""

    def Process(self, pid: int) -> _FakeProcess:
        if not self.root.samples:
            raise self.NoSuchProcess(pid)
        return super().Process(pid)


@pytest.mark.asyncio
async def test_the_watch_holds_the_largest_sample_it_took() -> None:
    """The caller reads the peak out of the state, so it has to be the maximum
    and it has to survive the process going away: the watch's own return value
    carries the last sample, which is zero by then, and the caller has usually
    stopped waiting for it. A watch that never passes its limit leaves no
    verdict."""
    root = _SequencedProcess(pid=1, samples=[10, 200, 500, 300, 50])
    controller = ProcessTreeController(psutil_module=_VanishingPsutil(root))
    state = MemoryWatchState()

    result = await controller.watch_rss_limit(
        1, 10_000, poll_interval=0.01, grace_seconds=0, state=state
    )

    assert state.peak_bytes == 500
    assert state.verdict is None
    assert result.exceeded is False
    assert result.observed_bytes == 0


def test_codex_locator_precedence_and_transcript_roots() -> None:
    profile = detect_platform_profile({}, home="/home/profile", system="Linux")

    explicit = resolve_codex_paths(
        codex_home="/tmp/codex", env={"CODEX_HOME": "/env/codex"}, profile=profile
    )
    assert explicit.home == Path("/tmp/codex")

    env_home = resolve_codex_paths(env={"CODEX_HOME": "/env/codex"}, profile=profile)
    assert env_home.home == Path("/env/codex")
    assert env_home.config_path == Path("/env/codex/config.toml")
    assert env_home.transcript_roots == (
        Path("/env/codex/sessions"),
        Path("/env/codex/archived_sessions"),
    )

    default = resolve_codex_paths(env={}, profile=profile)
    assert default.home == Path("/home/profile/.codex")


def test_wolfram_user_library_dirs_are_candidates_only() -> None:
    profile = detect_platform_profile({}, home="/Users/researcher", system="Darwin")

    assert candidate_wolfram_user_library_dirs(profile=profile) == [
        Path("/Users/researcher/Library/Wolfram/Applications"),
        Path("/Users/researcher/Library/Mathematica/Applications"),
    ]


def _make_wolfram_kernel(root: Path, profile: Any, *, name: str | None = None) -> Path:
    """Create the conventional direct-kernel layout for an injected platform."""

    if profile.os_name == "windows":
        kernel = root / (name or "WolframKernel.exe")
    elif profile.os_name == "macos":
        kernel = root / "Contents" / "MacOS" / (name or "WolframKernel")
    else:
        kernel = (
            root
            / "SystemFiles"
            / "Kernel"
            / "Binaries"
            / "Linux-x86-64"
            / (name or "WolframKernel")
        )
    kernel.parent.mkdir(parents=True)
    kernel.write_text("kernel", encoding="utf-8")
    return kernel


def test_discovers_linux_side_by_side_kernels_newest_first(tmp_path: Path) -> None:
    linux = detect_platform_profile({}, home=tmp_path / "home", system="Linux")
    vendor_root = tmp_path / "Wolfram"
    v14 = _make_wolfram_kernel(vendor_root / "Mathematica" / "14.2", linux)
    v15 = _make_wolfram_kernel(vendor_root / "Mathematica" / "15.0.1", linux)

    candidates = discover_wolfram_kernel_candidates(
        profile=linux, roots=(vendor_root,), existing_only=True
    )

    assert [
        (candidate.path, candidate.product, candidate.version_text, candidate.version)
        for candidate in candidates
    ] == [
        (v15.resolve(), "Mathematica", "15.0.1", (15, 0, 1)),
        (v14.resolve(), "Mathematica", "14.2", (14, 2)),
    ]


def test_discovers_macos_versioned_app_bundles(tmp_path: Path) -> None:
    macos = detect_platform_profile({}, home=tmp_path / "home", system="Darwin")
    applications = tmp_path / "Applications"
    v14 = _make_wolfram_kernel(applications / "Mathematica 14.0.app", macos)
    v15 = _make_wolfram_kernel(applications / "Mathematica 15.0.app", macos)

    candidates = discover_wolfram_kernel_candidates(
        profile=macos, roots=(applications,), existing_only=True
    )

    assert [candidate.path for candidate in candidates] == [
        v15.resolve(),
        v14.resolve(),
    ]
    assert [candidate.version_text for candidate in candidates] == ["15.0", "14.0"]


def test_discovers_current_wolfram_product_layout(tmp_path: Path) -> None:
    """Version 15 defaults to the renamed ``Wolfram`` product directory."""

    linux = detect_platform_profile({}, home=tmp_path / "home", system="Linux")
    vendor_root = tmp_path / "Wolfram"
    kernel = _make_wolfram_kernel(vendor_root / "Wolfram" / "15.0", linux)

    candidates = discover_wolfram_kernel_candidates(
        profile=linux, roots=(vendor_root,), existing_only=True
    )

    assert [
        (candidate.path, candidate.product, candidate.version_text)
        for candidate in candidates
    ] == [(kernel.resolve(), "Wolfram", "15.0")]


def test_discovers_linux_wolfram_engine_product_layout(tmp_path: Path) -> None:
    """Linux packages conventionally spell the product root ``WolframEngine``."""
    linux = detect_platform_profile({}, home=tmp_path / "home", system="Linux")
    vendor_root = tmp_path / "Wolfram"
    kernel = _make_wolfram_kernel(vendor_root / "WolframEngine" / "15.0", linux)

    candidates = discover_wolfram_kernel_candidates(
        profile=linux, roots=(vendor_root,), existing_only=True
    )

    assert [
        (candidate.path, candidate.product, candidate.version_text)
        for candidate in candidates
    ] == [(kernel.resolve(), "Wolfram Engine", "15.0")]


def test_linux_discovery_uses_native_binary_not_executables_wrapper(
    tmp_path: Path,
) -> None:
    linux = detect_platform_profile({}, home=tmp_path / "home", system="Linux")
    install_root = tmp_path / "Wolfram" / "Mathematica" / "15.0"
    native = _make_wolfram_kernel(install_root, linux)
    wrapper = install_root / "Executables" / "WolframKernel"
    wrapper.parent.mkdir(parents=True)
    wrapper.write_text("wrapper", encoding="utf-8")

    candidates = discover_wolfram_kernel_candidates(
        profile=linux, roots=(install_root,), existing_only=True
    )

    assert [candidate.path for candidate in candidates] == [native.resolve()]
    assert wrapper.resolve() not in [candidate.path for candidate in candidates]


def test_discovery_accepts_windows_case_variants_and_deduplicates_casefolded_roots(
    tmp_path: Path,
) -> None:
    windows = detect_platform_profile({}, home=tmp_path / "home", system="Windows")
    vendor_root = tmp_path / "Wolfram Research"
    kernel = _make_wolfram_kernel(
        vendor_root / "mathematica" / "15.0", windows, name="WOLFRAMKERNEL.EXE"
    )

    candidates = discover_wolfram_kernel_candidates(
        profile=windows,
        roots=(vendor_root, tmp_path / "WOLFRAM RESEARCH"),
        existing_only=True,
    )

    assert len(candidates) == 1
    assert candidates[0].path == kernel.resolve()
    assert candidates[0].version == (15, 0)


def test_discovery_filters_missing_kernel_only_when_requested(tmp_path: Path) -> None:
    linux = detect_platform_profile({}, home=tmp_path / "home", system="Linux")
    install_root = tmp_path / "Mathematica" / "15.0"
    expected = (
        install_root
        / "SystemFiles"
        / "Kernel"
        / "Binaries"
        / "Linux-x86-64"
        / "WolframKernel"
    )
    expected.parent.mkdir(parents=True)

    candidates = discover_wolfram_kernel_candidates(
        profile=linux, roots=(install_root,)
    )

    assert [candidate.path for candidate in candidates] == [expected.resolve()]
    assert (
        discover_wolfram_kernel_candidates(
            profile=linux, roots=(install_root,), existing_only=True
        )
        == []
    )


def test_discovery_deduplicates_symlinked_kernel_paths_when_supported(
    tmp_path: Path,
) -> None:
    linux = detect_platform_profile({}, home=tmp_path / "home", system="Linux")
    vendor_root = tmp_path / "Wolfram"
    kernel = _make_wolfram_kernel(vendor_root / "Mathematica" / "15.0", linux)
    alias = tmp_path / "wolfram-alias"
    try:
        alias.symlink_to(vendor_root, target_is_directory=True)
    except (NotImplementedError, OSError):
        pytest.skip("directory symlinks are unavailable on this filesystem")

    candidates = discover_wolfram_kernel_candidates(
        profile=linux, roots=(vendor_root, alias), existing_only=True
    )

    assert [candidate.path for candidate in candidates] == [kernel.resolve()]


def test_discovery_uses_environment_install_root_but_never_a_wolframscript_launcher(
    tmp_path: Path,
) -> None:
    linux = detect_platform_profile({}, home=tmp_path / "home", system="Linux")
    vendor_root = tmp_path / "Wolfram"
    install_root = vendor_root / "Mathematica" / "15.0"
    kernel = _make_wolfram_kernel(install_root, linux)
    launcher_only = vendor_root / "Mathematica" / "14.2" / "Executables"
    launcher_only.mkdir(parents=True)
    (launcher_only / "wolframscript").write_text("launcher", encoding="utf-8")

    candidates = discover_wolfram_kernel_candidates(
        profile=linux,
        env={"WOLFRAM_INSTALLATION_DIRECTORY": str(vendor_root)},
        existing_only=True,
    )

    paths = [candidate.path for candidate in candidates]
    assert kernel.resolve() in paths
    assert launcher_only / "wolframscript" not in paths


# --- macOS developer-tool shim detection ---------------------------------
#
# The probe must never execute the candidate: running an xcselect stub raises the
# developer-tools install dialog. These tests therefore assert on filesystem
# reads only, and inject the `xcode-select -p` result rather than shelling out.


def _macos() -> Any:
    return detect_platform_profile({}, home="/Users/researcher", system="Darwin")


def _linux() -> Any:
    return detect_platform_profile({}, home="/home/researcher", system="Linux")


def _present(*paths: str) -> Any:
    """Stub `is_executable` treating exactly `paths` as real binaries."""
    wanted = {Path(p) for p in paths}

    def _stub(path: Any, **_kwargs: Any) -> bool:
        return Path(path) in wanted

    return _stub


def test_shim_probe_ignores_non_macos_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(executables_module, "is_executable", _present())
    assert (
        executables_module.is_macos_developer_tool_shim(
            "/usr/bin/git", profile=_linux(), env={}
        )
        is False
    )


def test_shim_probe_ignores_tools_outside_usr_bin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Homebrew/MacPorts install is real regardless of developer-tools state."""
    monkeypatch.setattr(executables_module, "is_executable", _present())
    assert (
        executables_module.is_macos_developer_tool_shim(
            "/opt/homebrew/bin/git", profile=_macos(), env={}
        )
        is False
    )


def test_shim_probe_clears_when_command_line_tools_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        executables_module,
        "is_executable",
        _present("/Library/Developer/CommandLineTools/usr/bin/git"),
    )
    assert (
        executables_module.is_macos_developer_tool_shim(
            "/usr/bin/git",
            profile=_macos(),
            env={},
            developer_dir_probe=lambda: None,
        )
        is False
    )


def test_shim_probe_flags_the_confirmed_stub_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The measured affected host: /usr/bin/git exists, no developer dir does."""
    monkeypatch.setattr(executables_module, "is_executable", _present())
    assert (
        executables_module.is_macos_developer_tool_shim(
            "/usr/bin/git",
            profile=_macos(),
            env={},
            developer_dir_probe=lambda: None,
        )
        is True
    )


def test_shim_probe_honors_developer_dir_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        executables_module, "is_executable", _present("/opt/Xcode.app/usr/bin/git")
    )
    assert (
        executables_module.is_macos_developer_tool_shim(
            "/usr/bin/git",
            profile=_macos(),
            env={"DEVELOPER_DIR": "/opt/Xcode.app"},
            developer_dir_probe=lambda: None,
        )
        is False
    )


def test_shim_probe_falls_back_to_relocated_developer_dir(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`xcode-select -p` covers a full Xcode.app install (CLT path absent)."""
    monkeypatch.setattr(
        executables_module,
        "is_executable",
        _present("/Applications/Xcode.app/Contents/Developer/usr/bin/git"),
    )
    assert (
        executables_module.is_macos_developer_tool_shim(
            "/usr/bin/git",
            profile=_macos(),
            env={},
            developer_dir_probe=lambda: "/Applications/Xcode.app/Contents/Developer",
        )
        is False
    )


def test_shim_probe_treats_a_valid_but_incomplete_developer_dir_as_shim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exit-zero from xcode-select but no tool there: still a shim, not a pass."""
    monkeypatch.setattr(executables_module, "is_executable", _present())
    assert (
        executables_module.is_macos_developer_tool_shim(
            "/usr/bin/git",
            profile=_macos(),
            env={},
            developer_dir_probe=lambda: "/Applications/Xcode.app/Contents/Developer",
        )
        is True
    )


def test_shim_probe_swallows_a_raising_developer_dir_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A probe failure must never raise into readiness."""

    def _boom() -> str | None:
        raise OSError("xcode-select exploded")

    monkeypatch.setattr(executables_module, "is_executable", _present())
    assert (
        executables_module.is_macos_developer_tool_shim(
            "/usr/bin/git", profile=_macos(), env={}, developer_dir_probe=_boom
        )
        is True
    )


def test_shim_probe_returns_false_for_unresolved_input() -> None:
    assert executables_module.is_macos_developer_tool_shim(None) is False


def test_shim_probe_handles_an_absolute_configured_executable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`capabilities.git.executable` may be an absolute path.

    Joining an absolute `name` onto the developer root discards the root and
    yields the candidate itself — which exists, being the shim — so an unguarded
    join clears the very stub this probe exists to catch.
    """
    monkeypatch.setattr(executables_module, "is_executable", _present())
    assert (
        executables_module.is_macos_developer_tool_shim(
            "/usr/bin/git",
            name="/usr/bin/git",
            profile=_macos(),
            env={},
            developer_dir_probe=lambda: None,
        )
        is True
    )


def test_shim_probe_clears_an_absolute_name_when_real_tools_exist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        executables_module,
        "is_executable",
        _present("/Library/Developer/CommandLineTools/usr/bin/git"),
    )
    assert (
        executables_module.is_macos_developer_tool_shim(
            "/usr/bin/git",
            name="/usr/bin/git",
            profile=_macos(),
            env={},
            developer_dir_probe=lambda: None,
        )
        is False
    )


def test_standard_dirs_covers_every_contract_root() -> None:
    """``StandardDirs`` builds config/data/cache/runtime app paths.

    Without a ``data`` accessor, callers needing the data root reach past the
    seam into ``profile.data_root`` and the OS-specific decision leaks out of
    ``oscompat``.
    """
    for accessor in (
        "app_config_dir",
        "app_data_dir",
        "app_cache_dir",
        "app_runtime_dir",
    ):
        assert hasattr(StandardDirs, accessor), (
            f"StandardDirs is missing {accessor}; portability.md specifies "
            "config/data/cache/runtime."
        )


def test_default_backend_home_resolves_through_standard_dirs() -> None:
    """The app data root comes from the seam, not a raw ``profile.data_root``."""
    from openphysics.oscompat.apphome import default_backend_home

    resolved = default_backend_home(
        {"XDG_DATA_HOME": "/tmp/data"}, home="/home/researcher"
    )
    profile = detect_platform_profile(
        {"XDG_DATA_HOME": "/tmp/data"}, home="/home/researcher"
    )
    assert resolved == StandardDirs(profile).app_data_dir("openphysics")
    assert resolved == Path("/tmp/data/openphysics")
