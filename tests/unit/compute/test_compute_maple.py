from __future__ import annotations

import asyncio
import base64
import contextlib
import os
import signal
import subprocess
import sys
import time

import pytest

from openphysics.capabilities.base import (
    CapabilityRegistry,
    normalize_operating_mode,
    screen_availability,
)
from openphysics.capabilities.maple import (
    _CAPTURE_END_MARKER,
    _CAPTURE_START_MARKER,
    _LICENSE_VERDICT_TTL_S,
    _POOL_EARLY_EXIT_LIMIT,
    _WALL_TIMEOUT_BUFFER_S,
    KernelPoolConfig,
    LicenseVerdict,
    MapleCapability,
    MapleConfig,
    MapleKernelBackend,
    _classify_license_text,
    _parse_maple_version,
    _redact_license_identifiers,
    _read_installed_version,
    format_libraries_for_skill,
    format_version_for_skill,
    get_version,
)
from openphysics.capabilities.maple_paths import MapleKernel
from openphysics.logging import read_log_records
from openphysics.oscompat import MemoryWatchResult, MemoryWatchState
from openphysics.project import DEFAULT_CONFIG, ProjectPaths


def _fake_kernel() -> MapleKernel:
    return MapleKernel(
        cmaple="/opt/maple/bin.X86_64_LINUX/cmaple",
        root="/opt/maple",
        bindir="/opt/maple/bin.X86_64_LINUX",
    )


def _maple_capture_stdout(
    *, output: str = "", result: str = "", warnings: str = "", error: str = ""
) -> str:
    def enc(value: str) -> str:
        return base64.b64encode(value.encode("utf-8")).decode("ascii")

    lines: list[str] = []
    if output:
        lines.append(output)
    lines += [
        _CAPTURE_START_MARKER,
        f"result:{enc(result)}",
        f"warnings:{enc(warnings)}",
        f"error:{enc(error)}",
        _CAPTURE_END_MARKER,
    ]
    return "\n".join(lines)


class _FakeStream:
    """Reader half of a fake child pipe.

    Hands out its chunks in order, then signals EOF — or, when ``hang``, blocks
    instead, which is how a child that never finishes behaves. The backend reads
    these streams incrementally, so a hanging stream still leaves the chunks it
    already yielded in the collector's buffer: exactly the partial output a
    timed-out run has to preserve.
    """

    def __init__(
        self,
        chunks: list[bytes],
        *,
        hang: bool = False,
        on_first_read=None,
    ) -> None:
        self._chunks = [chunk for chunk in chunks if chunk]
        self._hang = hang
        # A pooled kernel runs its wrapper and exits once the call starts
        # collecting from it; this hook is where the fake does the same.
        self._on_first_read = on_first_read

    async def read(self, _size: int = -1) -> bytes:
        await asyncio.sleep(0)
        if self._on_first_read is not None:
            hook, self._on_first_read = self._on_first_read, None
            hook()
        if self._chunks:
            return self._chunks.pop(0)
        if self._hang:
            await asyncio.sleep(3600)
        return b""


class _FakeStdin:
    """Writer half: records the wrapper the backend delivered."""

    def __init__(self, process: "_FakeProcess") -> None:
        self._process = process

    def write(self, payload: bytes) -> None:
        self._process.stdin_input = payload

    async def drain(self) -> None:
        await asyncio.sleep(0)

    def close(self) -> None:
        return None


class _FakeProcess:
    def __init__(
        self,
        *,
        stdout: str = "",
        stderr: str = "",
        returncode: int = 0,
        pid: int = 1234,
        hang: bool = False,
    ) -> None:
        self._stdout = stdout.encode("utf-8")
        self._stderr = stderr.encode("utf-8")
        self.returncode = returncode
        self.pid = pid
        self.killed = False
        self.stdin_input: bytes | None = None
        self.stdout = _FakeStream([self._stdout], hang=hang)
        self.stderr = _FakeStream([self._stderr], hang=hang)
        self.stdin = _FakeStdin(self)

    @property
    def stdin_text(self) -> str:
        """The capture wrapper the backend delivered on stdin, decoded."""
        return self.stdin_input.decode("utf-8") if self.stdin_input else ""

    async def wait(self) -> int | None:
        await asyncio.sleep(0)
        return self.returncode

    async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
        if input is not None:
            self.stdin_input = input
        await asyncio.sleep(0)
        return self._stdout, self._stderr

    def kill(self) -> None:
        self.killed = True


class _TimeoutProcess(_FakeProcess):
    """A child that emits ``partial`` and then never finishes."""

    def __init__(self, partial: str = "") -> None:
        super().__init__(stdout=partial, stderr="", returncode=None, hang=True)  # type: ignore[arg-type]
        self.communicate_calls = 0

    async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
        if input is not None:
            self.stdin_input = input
        self.communicate_calls += 1
        return b"", b""


class _ReapHangProcess(_FakeProcess):
    """The run exceeds the wall timeout; the post-kill reap then never returns
    on its own (an orphan holds the pipe). The bounded ``reap_after_kill`` must
    keep the already-timed-out call from wedging."""

    def __init__(self) -> None:
        super().__init__(stdout="", stderr="", returncode=None, hang=True)  # type: ignore[arg-type]
        self.communicate_calls = 0

    async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
        if input is not None:
            self.stdin_input = input
        self.communicate_calls += 1
        await asyncio.sleep(3600)  # the reap blocks until cancelled
        return b"", b""


class _FakeProcessController:
    def __init__(self, result: MemoryWatchResult | None = None) -> None:
        self.result = result
        self.watch_calls: list[tuple[int, int]] = []
        self.terminated: list[tuple[int, float]] = []

    async def watch_rss_limit(
        self,
        pid: int,
        limit_bytes: int,
        *,
        poll_interval: float = 0.25,
        grace_seconds: float = 0.5,
        state: MemoryWatchState | None = None,
    ) -> MemoryWatchResult:
        self.watch_calls.append((pid, limit_bytes))
        if state is not None and self.result is not None and self.result.exceeded:
            state.verdict = self.result
        return self.result or MemoryWatchResult(
            exceeded=False, limit_bytes=limit_bytes, observed_bytes=0
        )

    def terminate_tree(self, pid: int, grace_seconds: float = 0.5) -> None:
        self.terminated.append((pid, grace_seconds))


def _backend(project_paths, **config_kwargs) -> MapleKernelBackend:
    config_kwargs.setdefault("sandbox_enabled", False)
    config_kwargs.setdefault("ram_limit_mb", 0)
    config_kwargs.setdefault("timeout_seconds", 0)
    return MapleKernelBackend(project_paths, MapleConfig(**config_kwargs))


# --------------------------------------------------------------------------- #
# Registry / readiness                                                        #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_registry_exposes_enabled_capability_and_readiness(project_paths, monkeypatch) -> None:
    capability = MapleCapability(project_paths, MapleConfig(enabled=True, trusted_library_dirs=[]))
    monkeypatch.setattr(capability.backend, "resolve_executable", lambda **_kwargs: "/opt/maple/bin.X/cmaple")

    registry = CapabilityRegistry()
    registry.register(capability)

    assert registry.get("maple") is capability
    assert capability in registry.enabled()
    checks = registry.readiness_checks()
    ids = [check.id for check in checks if check.id.startswith("capability_maple_")]
    assert ids == [
        "capability_maple_executable",
        "capability_maple_libraries",
        "capability_maple_sandbox",
    ]


@pytest.mark.asyncio
async def test_disabled_capability_short_circuits_readiness(project_paths) -> None:
    capability = MapleCapability(project_paths, MapleConfig(enabled=False))
    checks = capability.readiness_checks()
    assert [check.id for check in checks] == ["capability_maple_disabled"]
    assert checks[0].status == "ready"


@pytest.mark.asyncio
async def test_missing_executable_is_blocking(project_paths, monkeypatch) -> None:
    capability = MapleCapability(project_paths, MapleConfig(enabled=True))
    monkeypatch.setattr(capability.backend, "resolve_executable", lambda **_kwargs: None)
    checks = {check.id: check for check in capability.readiness_checks()}
    assert checks["capability_maple_executable"].status == "blocking"


@pytest.mark.asyncio
async def test_missing_executable_remedy_names_macos_framework_dir(
    project_paths, monkeypatch
) -> None:
    """Candidate 4: a ``blocking`` Maple check on darwin names the framework
    directory to point ``maple_path`` at, rather than the generic hint —
    the reporter in maple-not-discovered-on-macos.md reached for a symlink
    instead because the generic remedy did not say this was an option."""
    monkeypatch.setattr(sys, "platform", "darwin")
    capability = MapleCapability(project_paths, MapleConfig(enabled=True))
    monkeypatch.setattr(capability.backend, "resolve_executable", lambda **_kwargs: None)
    checks = {check.id: check for check in capability.readiness_checks()}
    check = checks["capability_maple_executable"]
    assert check.status == "blocking"
    assert check.remedy == (
        "On macOS, set the binary path in Settings → Capabilities to your "
        "Maple.framework/Versions/<version> directory under /Library/Frameworks "
        "(or ~/Library/Frameworks), or install Maple."
    )


@pytest.mark.asyncio
async def test_missing_executable_remedy_is_generic_off_macos(
    project_paths, monkeypatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    capability = MapleCapability(project_paths, MapleConfig(enabled=True))
    monkeypatch.setattr(capability.backend, "resolve_executable", lambda **_kwargs: None)
    checks = {check.id: check for check in capability.readiness_checks()}
    check = checks["capability_maple_executable"]
    assert check.status == "blocking"
    assert check.remedy == (
        "Set a binary path or routing command in Settings → Capabilities, or install Maple."
    )


@pytest.mark.asyncio
async def test_sandbox_disabled_warns(project_paths, monkeypatch) -> None:
    capability = MapleCapability(project_paths, MapleConfig(enabled=True, sandbox_enabled=False))
    monkeypatch.setattr(capability.backend, "resolve_executable", lambda **_kwargs: "/opt/maple/cmaple")
    checks = {check.id: check for check in capability.readiness_checks()}
    assert checks["capability_maple_sandbox"].status == "warning"


# --------------------------------------------------------------------------- #
# Operating mode + override-aware availability                                 #
# --------------------------------------------------------------------------- #


def test_normalize_operating_mode_coerces_unknown_to_auto() -> None:
    assert normalize_operating_mode("script") == "script"
    assert normalize_operating_mode("BINARY") == "binary"
    assert normalize_operating_mode("nonsense") == "auto"
    assert normalize_operating_mode(None) == "auto"


def test_effective_mode_degrades_when_backing_field_empty() -> None:
    script_empty = MapleConfig(operating_mode="script", maple_command=[]).effective_mode()
    assert script_empty[0] == "auto" and script_empty[1] is not None
    binary_empty = MapleConfig(operating_mode="binary", maple_path=None).effective_mode()
    assert binary_empty[0] == "auto" and binary_empty[1] is not None
    assert MapleConfig(operating_mode="script", maple_command=["/bin/sh"]).effective_mode() == (
        "script",
        None,
    )
    assert MapleConfig(operating_mode="auto").effective_mode() == ("auto", None)


def test_resolve_executable_script_mode_uses_command_argv0(project_paths) -> None:
    backend = _backend(project_paths, operating_mode="script", maple_command=["/bin/sh"])
    assert backend.resolve_executable() == "/bin/sh"
    # script mode derives no install kernel/env.
    assert backend.resolve_kernel() is None


def test_resolve_executable_script_mode_unresolvable_is_none(project_paths) -> None:
    backend = _backend(
        project_paths, operating_mode="script", maple_command=["/no/such/cmd-xyz"]
    )
    assert backend.resolve_executable() is None


def test_tilde_routing_command_uses_the_same_path_for_lookup_and_launch(
    project_paths, tmp_path, monkeypatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    launcher = tmp_path / "route-maple.exe"
    launcher.touch()
    launcher.chmod(0o755)
    backend = _backend(
        project_paths,
        operating_mode="script",
        maple_command=["~/route-maple.exe", "argument"],
    )

    assert backend.resolve_executable() == str(launcher)
    invocation = backend._kernel_invocation(sandboxed=False, secure_read_paths=[])
    assert invocation is not None
    assert invocation[0][:2] == [str(launcher), "argument"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX relative PATH")
def test_bare_routing_command_uses_the_resolved_path(
    project_paths, tmp_path, monkeypatch,
) -> None:
    launcher = tmp_path / "relative-bin" / "maple-route"
    launcher.parent.mkdir()
    launcher.touch()
    launcher.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", "relative-bin")
    backend = _backend(
        project_paths, operating_mode="script", maple_command=["maple-route", "argument"],
    )

    assert backend.resolve_executable() == str(launcher)
    invocation = backend._kernel_invocation(sandboxed=False, secure_read_paths=[])
    assert invocation is not None
    assert invocation[0][:2] == [str(launcher), "argument"]


def test_script_override_flips_availability_and_delegates_sandbox(project_paths) -> None:
    capability = MapleCapability(
        project_paths,
        MapleConfig(
            enabled=True,
            operating_mode="script",
            maple_command=["/bin/sh"],
            sandbox_enabled=True,
        ),
    )
    checks = {c.id: c for c in capability.readiness_checks()}
    assert checks["capability_maple_executable"].status == "ready"
    assert checks["capability_maple_sandbox"].status == "warning"  # enforcement delegated
    available, _ = screen_availability(capability.readiness_checks())
    assert available is True


def test_script_override_unresolvable_command_blocks(project_paths) -> None:
    capability = MapleCapability(
        project_paths,
        MapleConfig(enabled=True, operating_mode="script", maple_command=["/no/such/cmd-xyz"]),
    )
    checks = {c.id: c for c in capability.readiness_checks()}
    assert checks["capability_maple_executable"].status == "blocking"
    available, _ = screen_availability(capability.readiness_checks())
    assert available is False


def test_binary_override_unresolvable_path_blocks(project_paths, tmp_path, monkeypatch) -> None:
    """``binary`` mode must fail closed, matching Mathematica and LaTeX. Falling
    back to ``$MAPLE`` / ``PATH`` would report ``ready`` against an install the
    user never chose, hiding a typo'd path behind a silently different kernel."""
    other = tmp_path / "some-other-maple" / "bin.X86_64_LINUX"
    other.mkdir(parents=True)
    (other / "cmaple").write_text("", encoding="utf-8")
    monkeypatch.setenv("MAPLE", str(other.parent))

    capability = MapleCapability(
        project_paths,
        MapleConfig(
            enabled=True, operating_mode="binary", maple_path=str(tmp_path / "no" / "maple")
        ),
    )
    checks = {c.id: c for c in capability.readiness_checks()}
    assert checks["capability_maple_executable"].status == "blocking"
    available, _ = screen_availability(capability.readiness_checks())
    assert available is False


def test_empty_mode_field_emits_operating_mode_warning(project_paths) -> None:
    capability = MapleCapability(
        project_paths,
        MapleConfig(enabled=True, operating_mode="script", maple_command=[]),
    )
    checks = {c.id: c for c in capability.readiness_checks()}
    assert checks["capability_maple_operating_mode"].status == "warning"


# --------------------------------------------------------------------------- #
# evaluate — wrapper construction + capture                                   #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_evaluate_plain_uses_sprintf_and_captures_result(project_paths, monkeypatch) -> None:
    backend = _backend(project_paths)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    recorded: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        recorded["command"] = command
        recorded["env"] = env
        proc = _FakeProcess(stdout=_maple_capture_stdout(result="1/3*x^3"))
        recorded["proc"] = proc
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("int(x^2, x)", output_form="plain")

    command = recorded["command"]
    assert command[:2] == ("/opt/maple/bin.X86_64_LINUX/cmaple", "-q")
    wrapper = recorded["proc"].stdin_text
    assert "( int(x^2, x) )" in wrapper
    assert 'sprintf("%a", eval(__op_it))' in wrapper
    assert recorded["env"]["MAPLE"] == "/opt/maple"  # type: ignore[index]
    assert result.output == "1/3*x^3"
    assert result.output_form == "plain"
    assert result.backend == "maple"
    assert result.success is True


@pytest.mark.asyncio
async def test_evaluate_tex_uses_latex(project_paths, monkeypatch) -> None:
    backend = _backend(project_paths)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    recorded: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        proc = _FakeProcess(stdout=_maple_capture_stdout(result=r"\frac{x^{3}}{3}"))
        recorded["proc"] = proc
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("int(x^2, x)", output_form="tex")

    assert "latex(eval(__op_it), output=string)" in recorded["proc"].stdin_text
    assert result.output == r"\frac{x^{3}}{3}"
    assert result.output_form == "tex"


@pytest.mark.asyncio
async def test_evaluate_strips_trailing_terminator(project_paths, monkeypatch) -> None:
    backend = _backend(project_paths)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    recorded: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        proc = _FakeProcess(stdout=_maple_capture_stdout(result="3"))
        recorded["proc"] = proc
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    await backend.evaluate("1 + 2;")
    wrapper = recorded["proc"].stdin_text
    assert "( 1 + 2 )" in wrapper
    assert "( 1 + 2; )" not in wrapper


@pytest.mark.asyncio
async def test_unknown_output_form_is_rejected(project_paths, monkeypatch) -> None:
    backend = _backend(project_paths)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    result = await backend.evaluate("int(x^2, x)", output_form="bogus")
    assert result.success is False
    assert "Unknown output_form" in (result.error or "")


@pytest.mark.asyncio
async def test_resource_flags_use_T_with_cpu_and_data(project_paths, monkeypatch) -> None:
    backend = _backend(project_paths, timeout_seconds=2, ram_limit_mb=1)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    recorded: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        recorded["command"] = command
        return _FakeProcess(stdout=_maple_capture_stdout(result="ok"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
    # ram_limit_mb=1 starts the RSS watch; the fake controller reports no breach.
    backend.process_controller = _FakeProcessController()

    await backend.evaluate("1")
    command = recorded["command"]
    assert "-T" in command
    assert "2,1024,0,0" in command  # cpu=2s, data=1 MiB -> 1024 kB


# --------------------------------------------------------------------------- #
# error / warning routing                                                     #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_caught_error_field_is_failure(project_paths, monkeypatch) -> None:
    backend = _backend(project_paths)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return _FakeProcess(stdout=_maple_capture_stdout(error='"my error", "boom"'))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("foo()")
    assert result.success is False
    assert "boom" in (result.error or "")


@pytest.mark.asyncio
async def test_uncaught_error_line_in_output_is_failure(project_paths, monkeypatch) -> None:
    backend = _backend(project_paths)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return _FakeProcess(
            stdout=_maple_capture_stdout(
                output="Error, numeric exception: division by zero",
            )
        )

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("1/0")
    assert result.success is False
    assert "division by zero" in (result.error or "")


@pytest.mark.asyncio
async def test_warning_lines_are_separated_from_output(project_paths, monkeypatch) -> None:
    backend = _backend(project_paths)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return _FakeProcess(
            stdout=_maple_capture_stdout(
                output="Warning, computation may be slow\nhello",
                result="42",
            )
        )

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("something")
    assert result.success is True
    assert any("computation may be slow" in w for w in result.warnings)
    assert "Warning," not in result.output
    assert "hello" in result.output
    assert "42" in result.output


@pytest.mark.asyncio
async def test_missing_capture_payload_is_failure(project_paths, monkeypatch) -> None:
    backend = _backend(project_paths)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return _FakeProcess(stdout="Execution stopped: CPU time limit reached.")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("expensive()")
    assert result.success is False
    assert "CPU time limit reached" in (result.error or "")


@pytest.mark.asyncio
async def test_missing_kernel_is_failure(project_paths, monkeypatch) -> None:
    backend = _backend(project_paths)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: None)
    result = await backend.evaluate("int(x^2, x)")
    assert result.success is False
    assert "cmaple" in (result.error or "")


# --------------------------------------------------------------------------- #
# resource backstops                                                          #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_wall_timeout_terminates_tree(project_paths, monkeypatch) -> None:
    controller = _FakeProcessController()
    backend = MapleKernelBackend(
        project_paths,
        MapleConfig(sandbox_enabled=False, ram_limit_mb=0, timeout_seconds=0),
        process_controller=controller,
    )
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    monkeypatch.setattr(backend, "_wall_timeout", lambda _timeout_s: 0.01)

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return _TimeoutProcess()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("loop()")
    assert result.success is False
    assert "timed out" in (result.error or "")
    assert controller.terminated  # tree-kill backstop fired


@pytest.mark.asyncio
async def test_wall_timeout_reap_is_bounded(project_paths, monkeypatch) -> None:
    """An already-timed-out call whose post-kill reap can never drain must still
    return — regression guard for the bounded ``reap_after_kill`` wiring."""
    import openphysics.capabilities.base as base_mod

    monkeypatch.setattr(base_mod, "REAP_AFTER_KILL_TIMEOUT_S", 0.01)

    controller = _FakeProcessController()
    backend = MapleKernelBackend(
        project_paths,
        MapleConfig(sandbox_enabled=False, ram_limit_mb=0, timeout_seconds=0),
        process_controller=controller,
    )
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    monkeypatch.setattr(backend, "_wall_timeout", lambda _timeout_s: 0.01)

    process = _ReapHangProcess()

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    # An unbounded reap would hang here; the outer guard turns a regression into a
    # failure rather than a wedged suite.
    result = await asyncio.wait_for(backend.evaluate("loop()"), timeout=5)
    assert result.success is False
    assert "timed out" in (result.error or "")
    assert process.communicate_calls == 1  # the bounded reap (the run streamed)


_RAM_ERROR_64_MIB = (
    "RAM limit exceeded: configured 64 MiB, observed 999.0 MiB RSS across process tree."
)


def _ram_verdict() -> MemoryWatchResult:
    return MemoryWatchResult(
        exceeded=True, limit_bytes=64 * 1024 * 1024, observed_bytes=999 * 1024 * 1024
    )


class _VerdictThenSilenceController:
    """A watch that finds the tree over its limit, stores its verdict in the
    caller's state, and then never returns: the shape of a watch still waiting
    out the tree's grace when the child's streams close, which the caller
    cancels."""

    def __init__(self, verdict: MemoryWatchResult) -> None:
        self.verdict = verdict
        self.watch_calls: list[tuple[int, int]] = []
        self.terminated: list[tuple[int, float]] = []

    async def watch_rss_limit(
        self,
        pid: int,
        limit_bytes: int,
        *,
        poll_interval: float = 0.25,
        grace_seconds: float = 0.5,
        state: MemoryWatchState | None = None,
    ) -> MemoryWatchResult:
        self.watch_calls.append((pid, limit_bytes))
        if state is not None:
            state.peak_bytes = self.verdict.observed_bytes
            state.verdict = self.verdict
        await asyncio.sleep(3600)
        raise AssertionError("the watch is cancelled long before this")

    def terminate_tree(self, pid: int, grace_seconds: float = 0.5) -> None:
        self.terminated.append((pid, grace_seconds))


def _ram_backend(project_paths, monkeypatch, controller, process) -> MapleKernelBackend:
    backend = MapleKernelBackend(
        project_paths,
        MapleConfig(sandbox_enabled=False, ram_limit_mb=64, timeout_seconds=0),
        process_controller=controller,
    )
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
    return backend


def _ram_rows(project_paths) -> list[dict]:
    return [
        row
        for row in read_log_records(project_paths)
        if row["event"] == "capability_ram_limit_exceeded"
    ]


@pytest.mark.asyncio
async def test_rss_limit_breach_is_failure(project_paths, monkeypatch) -> None:
    """A run the watch stopped after it had written its payload: the exit code
    is not 0, so the run failed and the verdict claims it."""
    controller = _FakeProcessController(_ram_verdict())
    backend = _ram_backend(
        project_paths,
        monkeypatch,
        controller,
        _FakeProcess(stdout=_maple_capture_stdout(result="ok"), returncode=-9),
    )

    result = await backend.evaluate("hog()")

    assert result.success is False
    assert result.error == _RAM_ERROR_64_MIB
    assert controller.watch_calls  # the RSS watch was started


@pytest.mark.asyncio
async def test_a_ram_stop_with_no_payload_is_the_ram_failure_once(
    project_paths, monkeypatch
) -> None:
    """Fails where the verdict is read from the watch's return, which the
    caller cancels before it comes: the stop then reads as a bare exit."""
    backend = _ram_backend(
        project_paths,
        monkeypatch,
        _VerdictThenSilenceController(_ram_verdict()),
        _FakeProcess(stdout="partial line", returncode=-9),
    )

    result = await backend.evaluate("hog()")

    assert result.success is False
    assert result.error == _RAM_ERROR_64_MIB
    assert result.warnings == [_RAM_ERROR_64_MIB]
    assert result.output == "partial line"
    assert len(_ram_rows(project_paths)) == 1


@pytest.mark.asyncio
async def test_a_run_that_wrote_its_payload_and_exited_0_succeeds_whatever_the_watch_saw(
    project_paths, monkeypatch
) -> None:
    """Fails where the verdict alone claims the call."""
    backend = _ram_backend(
        project_paths,
        monkeypatch,
        _FakeProcessController(_ram_verdict()),
        _FakeProcess(stdout=_maple_capture_stdout(result="ok")),
    )

    result = await backend.evaluate("hog()")

    assert result.success is True
    assert result.output == "ok"
    assert result.warnings == []
    assert _ram_rows(project_paths) == []


@pytest.mark.asyncio
async def test_an_allocation_error_the_wrapper_caught_is_reported_under_a_verdict(
    project_paths, monkeypatch
) -> None:
    """A run that caught its own allocation error and wrote its payload reports
    that error, not the RSS message."""
    backend = _ram_backend(
        project_paths,
        monkeypatch,
        _FakeProcessController(_ram_verdict()),
        _FakeProcess(
            stdout=_maple_capture_stdout(error="Error, (in hog) unable to allocate enough memory")
        ),
    )

    result = await backend.evaluate("hog()")

    assert result.success is False
    assert result.error == "Error, (in hog) unable to allocate enough memory"
    assert _ram_rows(project_paths) == []


@pytest.mark.asyncio
async def test_a_payload_and_a_non_zero_exit_under_a_verdict_is_the_ram_failure(
    project_paths, monkeypatch
) -> None:
    backend = _ram_backend(
        project_paths,
        monkeypatch,
        _VerdictThenSilenceController(_ram_verdict()),
        _FakeProcess(stdout=_maple_capture_stdout(result="ok"), returncode=1),
    )

    result = await backend.evaluate("hog()")

    assert result.success is False
    assert result.error == _RAM_ERROR_64_MIB
    assert len(_ram_rows(project_paths)) == 1


@pytest.mark.asyncio
async def test_a_ram_stop_with_license_text_is_no_license_failure(
    project_paths, monkeypatch
) -> None:
    """A kernel the watch stopped during start-up, with the licensing block on
    its output: the verdict is read before the classifier, and no license
    verdict is recorded."""
    backend = _ram_backend(
        project_paths,
        monkeypatch,
        _VerdictThenSilenceController(_ram_verdict()),
        _FakeProcess(stdout=_EXPIRED_LICENSE_STDOUT, returncode=-9),
    )

    result = await backend.evaluate("hog()")

    assert result.success is False
    assert result.error == _RAM_ERROR_64_MIB
    assert backend.license_health()["status"] == "unknown"


class _RunningWatchController:
    """A watch that never decides anything and notes its cancellation."""

    def __init__(self) -> None:
        self.cancelled = False

    async def watch_rss_limit(self, pid, limit_bytes, *, poll_interval=0.25, grace_seconds=0.5, state=None):
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        raise AssertionError("the watch is cancelled long before this")

    def terminate_tree(self, pid: int, grace_seconds: float = 0.5) -> None:
        raise AssertionError("no tree is stopped")


class _FailingWatchController:
    """A watch that fails at its first sample."""

    async def watch_rss_limit(self, pid, limit_bytes, *, poll_interval=0.25, grace_seconds=0.5, state=None):
        raise RuntimeError("the first sample failed")

    def terminate_tree(self, pid: int, grace_seconds: float = 0.5) -> None:
        raise AssertionError("no tree is stopped")


@pytest.mark.asyncio
async def test_the_backend_cancels_a_watch_still_running_after_the_collector(
    project_paths, monkeypatch
) -> None:
    """Fails where the call returns and leaves its watch running."""
    controller = _RunningWatchController()
    backend = _ram_backend(
        project_paths,
        monkeypatch,
        controller,
        _FakeProcess(stdout=_maple_capture_stdout(result="ok")),
    )

    result = await backend.evaluate("1+1")

    assert result.success is True
    assert controller.cancelled is True


@pytest.mark.asyncio
async def test_a_watch_that_failed_is_read_and_logged_once_and_the_call_goes_on(
    project_paths, monkeypatch
) -> None:
    """Fails where a watch that ended with an exception is read by nobody: the
    call loses its RAM limit with nothing said, and the loop reports the
    exception as never retrieved."""
    import gc

    loop = asyncio.get_running_loop()
    unhandled: list[dict] = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: unhandled.append(context))
    try:
        backend = MapleKernelBackend(
            project_paths,
            MapleConfig(sandbox_enabled=False, ram_limit_mb=64, timeout_seconds=0),
            process_controller=_FailingWatchController(),
        )
        _install_maple_spawn(
            monkeypatch,
            backend,
            [_FakeProcess(stdout=_maple_capture_stdout(result="ok")) for _ in range(2)],
        )

        results = [await backend.evaluate("1+1") for _ in range(2)]
        gc.collect()
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(previous)

    assert [(result.success, result.output) for result in results] == [(True, "ok")] * 2
    rows = [
        row
        for row in read_log_records(project_paths)
        if row["context"].get("failure_kind") == "memory_watch"
    ]
    assert len(rows) == 1
    assert rows[0]["level"] == "warning"
    assert rows[0]["event"] == "capability_execution_failed"
    assert rows[0]["message"] == (
        "The memory watch of a compute call failed; the call ran without its RAM limit."
    )
    assert rows[0]["context"]["exception_type"] == "RuntimeError"
    assert unhandled == []


@pytest.mark.asyncio
async def test_a_verdict_with_no_payload_and_exit_0_is_the_ram_failure(
    project_paths, monkeypatch
) -> None:
    """Fails where the verdict claims only a run that exited with a non-zero
    code: a run that wrote no payload has failed whatever its exit code."""
    backend = _ram_backend(
        project_paths,
        monkeypatch,
        _VerdictThenSilenceController(_ram_verdict()),
        _FakeProcess(stdout="partial line", returncode=0),
    )

    result = await backend.evaluate("hog()")

    assert result.success is False
    assert result.error == _RAM_ERROR_64_MIB
    assert result.warnings == [_RAM_ERROR_64_MIB]
    assert result.output == "partial line"
    assert len(_ram_rows(project_paths)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stdout", "output"),
    [
        (_maple_capture_stdout(output="partial sums", result="42"), "partial sums\n42"),
        (
            f"partial sums\n{_CAPTURE_START_MARKER}\nresult:"
            + base64.b64encode(b"423").decode("ascii")[:4],
            "partial sums",
        ),
        (f"partial sums\n{_CAPTURE_START_MARKER[:13]}", "partial sums"),
        (f"debug {_CAPTURE_START_MARKER} in a print\nlast print", f"debug {_CAPTURE_START_MARKER} in a print\nlast print"),
    ],
    ids=["after-the-payload", "inside-the-payload", "torn-marker", "quoted-marker"],
)
async def test_a_ram_failures_output_holds_no_capture_marker_and_no_payload_line(
    project_paths, monkeypatch, stdout: str, output: str
) -> None:
    """Fails where the RAM failure hands over the kernel's raw output: the
    capture markers and the payload's base64. With the payload, the output is
    what the run printed and its result; stopped inside it, what was printed
    before it."""
    backend = _ram_backend(
        project_paths,
        monkeypatch,
        _VerdictThenSilenceController(_ram_verdict()),
        _FakeProcess(stdout=stdout, returncode=-9),
    )

    result = await backend.evaluate("hog()")

    assert result.error == _RAM_ERROR_64_MIB
    assert result.output == output


@pytest.mark.asyncio
async def test_a_ram_failures_output_carries_no_license_identifier(
    project_paths, monkeypatch
) -> None:
    """Fails where the RAM failure of a kernel stopped during start-up hands
    over the licensing block with the install's serial number and license-file
    path in it."""
    backend = _ram_backend(
        project_paths,
        monkeypatch,
        _VerdictThenSilenceController(_ram_verdict()),
        _FakeProcess(stdout=_EXPIRED_LICENSE_STDOUT, returncode=-9),
    )

    result = await backend.evaluate("hog()")

    assert result.error == _RAM_ERROR_64_MIB
    assert "SN=" not in result.output
    assert "License path" not in result.output
    assert result.output.startswith(_LICENSE_SUMMARY_LINE)


# --------------------------------------------------------------------------- #
# run_script — path resolution + ditto capture                                #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_run_script_resolves_relative_path_and_reads_via_ditto(
    project_paths, monkeypatch
) -> None:
    source = project_paths.root / "scripts" / "input.mpl"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("p0a := 3:\np0a^2;\n", encoding="utf-8")
    backend = _backend(project_paths)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    recorded: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        recorded["command"] = command
        proc = _FakeProcess(stdout=_maple_capture_stdout(result="9"))
        recorded["proc"] = proc
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.run_script("scripts/input.mpl")

    command = recorded["command"]
    assert command[:2] == ("/opt/maple/bin.X86_64_LINUX/cmaple", "-q")
    # The script wrapper — with the user file pulled in via `read` — rides stdin;
    # no scratch file is written to disk.
    wrapper = recorded["proc"].stdin_text
    assert f'read "{source.resolve()}"' in wrapper
    assert "__op_val := %:" in wrapper
    assert result.output == "9"
    assert result.source_kind == "script"
    assert result.source_path == str(source.resolve())


@pytest.mark.asyncio
async def test_run_script_rejects_missing_file(project_paths, monkeypatch) -> None:
    backend = _backend(project_paths)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    result = await backend.run_script("does/not/exist.mpl")
    assert result.success is False
    assert "Script not found" in (result.error or "")


def _unknown_user_path(rest: str) -> str:
    """``~<user>/<rest>`` for a user this host does not know."""
    name = "openphysics-no-such-user"
    if sys.platform != "win32":
        import pwd

        for suffix in range(1000):
            candidate = f"{name}-{suffix}"
            try:
                pwd.getpwnam(candidate)
            except KeyError:
                name = candidate
                break
        else:
            raise AssertionError("every candidate name is a user of this host")
    return f"~{name}/{rest}"


@pytest.mark.asyncio
async def test_a_script_under_an_unknown_users_tilde_is_not_found(
    project_paths, monkeypatch
) -> None:
    backend = _backend(project_paths)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    script = _unknown_user_path("scripts/input.mpl")

    result = await backend.run_script(script)

    assert result.success is False
    assert result.error == f"Script not found: {script}"


def test_paths_under_an_unknown_users_tilde_are_missing_and_name_no_kernel(
    project_paths, monkeypatch
) -> None:
    monkeypatch.setenv("MAPLE", _unknown_user_path("maple"))
    libraries = _unknown_user_path("maple-libs")
    config = MapleConfig(
        enabled=True,
        operating_mode="binary",
        maple_path=_unknown_user_path("maple/bin/maple"),
        trusted_library_dirs=[libraries],
    )
    capability = MapleCapability(project_paths, config)

    checks = {check.id: check for check in capability.readiness_checks()}

    assert config.effective_library_dirs() == []
    assert checks["capability_maple_executable"].status == "blocking"
    assert checks["capability_maple_libraries"].status == "warning"
    assert checks["capability_maple_libraries"].message == (
        f"Missing trusted library directories: {libraries}"
    )


#: Paths that hold a null character: relative, absolute, and in a user's name.
_NULL_CHARACTER_PATHS = ["a\x00b", "/a\x00b", "~no\x00body"]


@pytest.mark.asyncio
@pytest.mark.parametrize("written", _NULL_CHARACTER_PATHS)
async def test_a_script_whose_path_holds_a_null_character_is_not_found(
    project_paths, monkeypatch, written: str
) -> None:
    backend = _backend(project_paths)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    script = f"{written}/input.mpl"

    result = await backend.run_script(script)

    assert result.success is False
    assert result.error == f"Script not found: {script}"


@pytest.mark.parametrize("written", _NULL_CHARACTER_PATHS)
def test_paths_that_hold_a_null_character_are_missing_and_name_no_kernel(
    project_paths, monkeypatch, written: str
) -> None:
    monkeypatch.delenv("MAPLE", raising=False)
    libraries = f"{written}/maple-libs"
    config = MapleConfig(
        enabled=True,
        operating_mode="binary",
        maple_path=f"{written}/maple/bin/maple",
        trusted_library_dirs=[libraries],
    )
    capability = MapleCapability(project_paths, config)

    checks = {check.id: check for check in capability.readiness_checks()}

    assert config.effective_library_dirs() == []
    assert checks["capability_maple_executable"].status == "blocking"
    assert checks["capability_maple_libraries"].status == "warning"
    assert checks["capability_maple_libraries"].message == (
        f"Missing trusted library directories: {libraries}"
    )


@pytest.mark.asyncio
async def test_run_script_rejects_wrong_extension(project_paths, monkeypatch) -> None:
    bad = project_paths.root / "thing.txt"
    bad.write_text("1+1;\n", encoding="utf-8")
    backend = _backend(project_paths)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    result = await backend.run_script(str(bad))
    assert result.success is False
    assert ".mpl extension" in (result.error or "")


# --------------------------------------------------------------------------- #
# command override (script operating mode)                                    #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_script_mode_prepends_command_program_on_stdin_allowlisted_env(
    project_paths, monkeypatch
) -> None:
    launcher = project_paths.root / "route-maple.exe"
    launcher.touch()
    launcher.chmod(0o755)
    backend = _backend(
        project_paths,
        operating_mode="script",
        maple_command=[str(launcher), "--cluster", "hpc1"],
    )

    recorded: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        recorded["command"] = command
        recorded["env"] = env
        proc = _FakeProcess(stdout=_maple_capture_stdout(result="42"))
        recorded["proc"] = proc
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("6*7")

    command = recorded["command"]
    # The routing command is prepended verbatim; the kernel flags follow. With
    # the bare _backend defaults (no sandbox/limits) only `-q` is appended.
    assert command == (str(launcher), "--cluster", "hpc1", "-q")
    # No MAPLE/lib injection — there is no local install to derive those from —
    # but the routing command still gets the allowlisted environment rather than
    # the parent's, so ambient credentials never reach it.
    from openphysics.capabilities.child_env import ALLOWED_CHILD_ENV_NAMES

    assert recorded["env"] is not None
    assert set(recorded["env"]) <= {
        name for name in os.environ if name.upper() in ALLOWED_CHILD_ENV_NAMES
    }
    # The program (capture wrapper) rides stdin, not a file argument.
    assert "( 6*7 )" in recorded["proc"].stdin_text
    assert not any(str(arg).endswith(".mpl") for arg in command)
    assert result.output == "42"


@pytest.mark.asyncio
async def test_script_mode_forwards_sandbox_flags(project_paths, monkeypatch) -> None:
    launcher = project_paths.root / "route-maple.exe"
    launcher.touch()
    launcher.chmod(0o755)
    backend = MapleKernelBackend(
        project_paths,
        MapleConfig(
            operating_mode="script",
            maple_command=[str(launcher)],
            sandbox_enabled=True,
            ram_limit_mb=0,
            timeout_seconds=0,
            restricted_symbols=[],
        ),
    )

    recorded: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        recorded["command"] = command
        proc = _FakeProcess(stdout=_maple_capture_stdout(result="1"))
        recorded["proc"] = proc
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
    await backend.evaluate("1")

    # The sandbox flags are forwarded to the routing command so a faithful
    # command can preserve the sandbox on the far side; enforcement is delegated.
    assert "-z" in recorded["command"]
    assert "-s" in recorded["command"]


# --------------------------------------------------------------------------- #
# sandbox: secure flags, --secure-read allowlist, pre-scan                     #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_sandbox_on_adds_secure_flags(project_paths, monkeypatch) -> None:
    backend = MapleKernelBackend(
        project_paths,
        MapleConfig(sandbox_enabled=True, ram_limit_mb=0, timeout_seconds=0, restricted_symbols=[]),
    )
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    recorded: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        recorded["command"] = command
        return _FakeProcess(stdout=_maple_capture_stdout(result="ok"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("int(x^2, x)")
    command = recorded["command"]
    assert "-z" in command
    assert "-s" in command
    # evaluate has no library or script to read from disk, so the only allowlist
    # entries are the project working trees (read and write), nothing else.
    working_trees = backend._working_tree_globs()
    assert [arg for arg in command if str(arg).startswith("--secure-read=")] == [
        f"--secure-read={tree}" for tree in working_trees
    ]
    assert [arg for arg in command if str(arg).startswith("--secure-write=")] == [
        f"--secure-write={tree}" for tree in working_trees
    ]
    assert result.success is True


@pytest.mark.asyncio
async def test_sandbox_off_omits_secure_flags(project_paths, monkeypatch) -> None:
    backend = _backend(project_paths)  # sandbox_enabled=False
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    recorded: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        recorded["command"] = command
        return _FakeProcess(stdout=_maple_capture_stdout(result="ok"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    await backend.evaluate("int(x^2, x)")
    assert "-z" not in recorded["command"]


@pytest.mark.asyncio
async def test_run_script_sandbox_allowlists_the_script_path(project_paths, monkeypatch) -> None:
    source = project_paths.root / "s.mpl"
    source.write_text("6 * 7;\n", encoding="utf-8")
    backend = MapleKernelBackend(
        project_paths,
        MapleConfig(sandbox_enabled=True, ram_limit_mb=0, timeout_seconds=0, restricted_symbols=[]),
    )
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    recorded: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        recorded["command"] = command
        return _FakeProcess(stdout=_maple_capture_stdout(result="42"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    await backend.run_script(str(source))
    command = recorded["command"]
    assert "-z" in command
    assert f"--secure-read={source.resolve()}" in command


@pytest.mark.asyncio
async def test_prescan_blocks_restricted_token_before_launch(project_paths, monkeypatch) -> None:
    project_paths.ensure_dirs()
    backend = MapleKernelBackend(
        project_paths,
        MapleConfig(sandbox_enabled=True, restricted_symbols=["system", "fopen"]),
    )
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    spawned = {"called": False}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        spawned["called"] = True
        return _FakeProcess(stdout=_maple_capture_stdout(result="ok"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate('system("rm -rf /tmp/x")')
    assert result.success is False
    assert "pre-scan" in (result.error or "")
    assert "system" in (result.error or "")
    assert spawned["called"] is False  # blocked before the kernel was ever launched
    # The deny is auditable, not silent (parity with the in-kernel block path).
    events = [r["event"] for r in read_log_records(project_paths)]
    assert "capability_sandbox_blocked" in events


@pytest.mark.asyncio
async def test_prescan_matches_whole_identifier_only(project_paths, monkeypatch) -> None:
    backend = MapleKernelBackend(
        project_paths,
        MapleConfig(sandbox_enabled=True, ram_limit_mb=0, timeout_seconds=0, restricted_symbols=["system"]),
    )
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return _FakeProcess(stdout=_maple_capture_stdout(result="ok"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    # "systematic" must NOT trip the "system" token.
    result = await backend.evaluate("systematic")
    assert result.success is True


@pytest.mark.asyncio
async def test_prescan_inactive_when_sandbox_off(project_paths, monkeypatch) -> None:
    backend = MapleKernelBackend(
        project_paths,
        MapleConfig(sandbox_enabled=False, restricted_symbols=["system"]),
    )
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    spawned = {"called": False}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        spawned["called"] = True
        return _FakeProcess(stdout=_maple_capture_stdout(result="ok"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate('system("echo hi")')
    assert spawned["called"] is True  # no pre-scan gate when sandbox is off
    assert "pre-scan" not in (result.error or "")


# --------------------------------------------------------------------------- #
# trusted libraries (.mla discovery + libname preload)                        #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_list_libraries_discovers_mla_by_stem(project_paths, tmp_path) -> None:
    libs = tmp_path / "libs"
    libs.mkdir()
    (libs / "foo.mla").touch()
    (libs / "bar.mla").touch()
    (libs / "notalib.txt").touch()
    backend = _backend(project_paths, trusted_library_dirs=[str(libs)])
    records = await backend.list_libraries()
    assert sorted(r.name for r in records) == ["bar", "foo"]
    assert all(r.kind == "library" for r in records)
    assert all(r.context == r.name for r in records)


@pytest.mark.asyncio
async def test_list_libraries_dedups_by_name_across_roots(project_paths, tmp_path) -> None:
    a = tmp_path / "a"
    a.mkdir()
    (a / "dup.mla").touch()
    b = tmp_path / "b"
    b.mkdir()
    (b / "dup.mla").touch()
    backend = _backend(project_paths, trusted_library_dirs=[str(a), str(b)])
    records = await backend.list_libraries()
    assert [r.name for r in records] == ["dup"]


@pytest.mark.asyncio
async def test_evaluate_with_library_builds_libname_preamble_and_allowlist(
    project_paths, tmp_path, monkeypatch
) -> None:
    libs = tmp_path / "libs"
    libs.mkdir()
    mla = libs / "mylib.mla"
    mla.touch()
    backend = MapleKernelBackend(
        project_paths,
        MapleConfig(
            sandbox_enabled=True,
            ram_limit_mb=0,
            timeout_seconds=0,
            restricted_symbols=[],
            trusted_library_dirs=[str(libs)],
        ),
    )
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    recorded: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        recorded["command"] = command
        proc = _FakeProcess(stdout=_maple_capture_stdout(result='"hello from mylib"'))
        recorded["proc"] = proc
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("greet()", libraries=["mylib"])
    wrapper = recorded["proc"].stdin_text
    assert f'libname := "{mla.resolve()}"' in wrapper
    assert ", libname:" in wrapper
    assert f"--secure-read={libs.resolve()}/*" in recorded["command"]
    assert result.success is True
    assert [lib.name for lib in result.libraries] == ["mylib"]


@pytest.mark.asyncio
async def test_evaluate_unknown_library_rejected_before_launch(
    project_paths, tmp_path, monkeypatch
) -> None:
    libs = tmp_path / "libs"
    libs.mkdir()
    (libs / "mylib.mla").touch()
    backend = _backend(project_paths, trusted_library_dirs=[str(libs)])
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    spawned = {"called": False}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        spawned["called"] = True
        return _FakeProcess(stdout=_maple_capture_stdout(result="x"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("nope()", libraries=["does_not_exist"])
    assert result.success is False
    assert "Unknown library" in (result.error or "")
    assert spawned["called"] is False


@pytest.mark.asyncio
async def test_trusted_roots_allowlisted_when_sandboxed(project_paths, tmp_path, monkeypatch) -> None:
    libs = tmp_path / "libs"
    libs.mkdir()
    backend = MapleKernelBackend(
        project_paths,
        MapleConfig(
            sandbox_enabled=True,
            ram_limit_mb=0,
            timeout_seconds=0,
            restricted_symbols=[],
            trusted_library_dirs=[str(libs)],
        ),
    )
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    recorded: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        recorded["command"] = command
        return _FakeProcess(stdout=_maple_capture_stdout(result="2"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    await backend.evaluate("1 + 1")  # no library requested; roots still allowlisted
    assert f"--secure-read={libs.resolve()}/*" in recorded["command"]


# --------------------------------------------------------------------------- #
# store payload + substitution helpers                                        #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_list_libraries_empty_when_no_existing_dirs(project_paths) -> None:
    backend = _backend(project_paths, trusted_library_dirs=["/nope"])
    assert await backend.list_libraries() == []


def test_parse_maple_version_strips_backticks() -> None:
    raw = "`Maple 2026.1, X86 64 LINUX, Jun 04 2026, Build ID 2018217`"
    assert _parse_maple_version(raw) == "2026.1"
    assert _parse_maple_version("no digits here") is None


def test_read_installed_version_reads_first_line(tmp_path) -> None:
    root = tmp_path / "maple"
    (root / "license").mkdir(parents=True)
    (root / "license" / "version.txt").write_text(
        "Maple 2026.1\nFri Jun  5 01:08:35 EDT 2026\n2018217\n", encoding="utf-8"
    )
    kernel = MapleKernel(
        cmaple=str(root / "bin.X86_64_LINUX" / "cmaple"),
        root=str(root),
        bindir=str(root / "bin.X86_64_LINUX"),
    )
    assert _read_installed_version(kernel) == "Maple 2026.1"


def test_read_installed_version_missing_file_returns_none(tmp_path) -> None:
    kernel = MapleKernel(
        cmaple=str(tmp_path / "bin" / "cmaple"),
        root=str(tmp_path),
        bindir=str(tmp_path / "bin"),
    )
    assert _read_installed_version(kernel) is None


def test_get_version_reads_from_install_tree(tmp_path, monkeypatch) -> None:
    root = tmp_path / "maple"
    (root / "license").mkdir(parents=True)
    (root / "license" / "version.txt").write_text("Maple 2026.1\n", encoding="utf-8")
    kernel = MapleKernel(
        cmaple=str(root / "bin.X86_64_LINUX" / "cmaple"),
        root=str(root),
        bindir=str(root / "bin.X86_64_LINUX"),
    )
    monkeypatch.setattr(
        "openphysics.capabilities.maple.resolve_maple_kernel", lambda *a, **k: kernel
    )
    assert get_version() == {"version": "2026.1", "raw": "Maple 2026.1"}


def test_get_version_none_when_kernel_unresolved(monkeypatch) -> None:
    monkeypatch.setattr(
        "openphysics.capabilities.maple.resolve_maple_kernel", lambda *a, **k: None
    )
    assert get_version() is None


def test_format_version_for_skill() -> None:
    assert format_version_for_skill({"version": "2026.1"}) == "2026.1"
    assert format_version_for_skill(None) == "(version unknown)"
    assert format_version_for_skill({}) == "(version unknown)"
    assert format_version_for_skill({"version": ""}) == "(version unknown)"


def test_format_libraries_for_skill_empty() -> None:
    assert "No trusted Maple libraries" in format_libraries_for_skill([])


def _maple_capture_stdout_prov(
    *,
    output: str = "",
    result: str = "",
    warnings: str = "",
    error: str = "",
    seed_before: str = "",
    seed_after: str = "",
) -> str:
    def enc(value: str) -> str:
        return base64.b64encode(value.encode("utf-8")).decode("ascii")

    lines: list[str] = []
    if output:
        lines.append(output)
    lines += [
        _CAPTURE_START_MARKER,
        f"result:{enc(result)}",
        f"warnings:{enc(warnings)}",
        f"error:{enc(error)}",
        f"seed_before:{enc(seed_before)}",
        f"seed_after:{enc(seed_after)}",
        _CAPTURE_END_MARKER,
    ]
    return "\n".join(lines)


def test_capture_wrapper_injects_seed_only_when_seed_given(project_paths) -> None:
    backend = _backend(project_paths)

    with_seed = backend._capture_wrapper("  __op_res := 1:", seed=98765)
    assert "OpenPhysicsSeed := 98765:" in with_seed
    assert "__op_seed_before" in with_seed
    assert "__op_seed_after" in with_seed
    assert '"seed_before:' in with_seed

    without_seed = backend._capture_wrapper("  __op_res := 1:")
    assert "OpenPhysicsSeed" not in without_seed
    assert "seed_before" not in without_seed


@pytest.mark.asyncio
async def test_evaluate_wrapper_does_not_inject_seed(project_paths, monkeypatch) -> None:
    # Seed injection is scoped to script runs; expression evaluation stays transient.
    backend = _backend(project_paths)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    recorded: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        proc = _FakeProcess(stdout=_maple_capture_stdout(result="4"))
        recorded["proc"] = proc
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    await backend.evaluate("2 + 2")
    assert "OpenPhysicsSeed" not in recorded["proc"].stdin_text  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_run_script_writes_sidecar_and_captures_provenance(
    project_paths, monkeypatch
) -> None:
    source = project_paths.root / "scripts" / "calc.mpl"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("randomize(OpenPhysicsSeed):\n1 + 1;\n", encoding="utf-8")
    backend = _backend(project_paths)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    monkeypatch.setattr(
        "openphysics.capabilities.maple._read_installed_version",
        lambda kernel: "Maple 2026.1",
    )

    recorded: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        proc = _FakeProcess(
            stdout=_maple_capture_stdout_prov(
                result="2", seed_before="98765", seed_after="98765"
            )
        )
        recorded["proc"] = proc
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.run_script("scripts/calc.mpl")

    assert "OpenPhysicsSeed := " in recorded["proc"].stdin_text  # type: ignore[union-attr]
    assert result.provenance == {
        "version": "Maple 2026.1",
        "seed_initial": "98765",
        "seed_final": "98765",
    }
    files = list((source.parent / "outputs").glob("calc-*.txt"))
    assert len(files) == 1
    text = files[0].read_text(encoding="utf-8")
    assert "tool: Maple" in text
    assert "version: Maple 2026.1" in text
    assert "seed_final: 98765" in text
    assert "2" in text


# --------------------------------------------------------------------------- #
# License / activation classification                                          #
# --------------------------------------------------------------------------- #

#: Captured verbatim from an expired Maple 2026 install: cmaple writes this to
#: **stdout** (stderr stays empty), exits 1, and does so in ~0.02s.
_EXPIRED_LICENSE_STDOUT = (
    "Maple initialization error, Feature has expired.\n"
    "Feature:       Maple2026\n"
    "Expire date:   11-jul-2026\n"
    "License path:  /home/u/maple2026/license/license.dat:\n"
    "FlexNet Licensing error:-10,32\n"
    "For further information, refer to the FlexNet Licensing documentation,\n"
    'available at "www.flexerasoftware.com".\n'
    "SN=H34QJ2WJ8M56R9RR\n"
)

_LICENSE_SUMMARY_LINE = "Maple initialization error, Feature has expired."


def _install_maple_spawn(monkeypatch, backend, processes) -> list[tuple]:
    """Serve ``processes`` in order to successive spawns; record each command."""
    recorded: list[tuple] = []
    queue = list(processes)

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        recorded.append(command)
        return queue.pop(0)

    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
    return recorded


def test_classifier_accepts_the_captured_expired_license_output() -> None:
    assert _classify_license_text(_EXPIRED_LICENSE_STDOUT) == _LICENSE_SUMMARY_LINE
    # The summary line alone keeps the serial number and license path out of the
    # verdict.
    assert "SN=" not in _LICENSE_SUMMARY_LINE
    assert "license.dat" not in _LICENSE_SUMMARY_LINE


#: The captured block reworded past the two things the classifier keys on (the
#: initialization banner and the ``License path:`` line), keeping the serial
#: number the install trails it with. An unrecognised start-up failure is
#: surfaced as the kernel's own output, which is the path that would hand an
#: agent the serial.
_UNCLASSIFIED_LICENSE_STDOUT = (
    "Maple: cannot start.\n"
    "Feature:       Maple2026\n"
    "Expire date:   11-jul-2026\n"
    "SN=H34QJ2WJ8M56R9RR\n"
)


def test_redaction_drops_only_the_installation_identifier_lines() -> None:
    redacted = _redact_license_identifiers(_EXPIRED_LICENSE_STDOUT)
    assert "SN=" not in redacted
    assert "License path:" not in redacted
    assert "license.dat" not in redacted
    # Everything that describes the fault survives verbatim.
    assert "Maple initialization error, Feature has expired." in redacted
    assert "Feature:       Maple2026" in redacted
    assert "Expire date:   11-jul-2026" in redacted
    assert "FlexNet Licensing error:-10,32" in redacted


#: Maple prints an uncaught error as ``Error, <message>``, and the message is
#: whatever the evaluated program passed to ``error`` — including words the
#: licensing subsystem also uses. Neither the redaction nor the classifier may
#: read a line like this as the licensing subsystem speaking.
_ORDINARY_OUTPUT_CARRYING_LICENSE_WORDS = (
    "SN = 5\n"
    "SN := 3\n"
    "Error, (in f) SN=x is not a licence\n"
    "Error, no license path: given"
)


def test_redaction_leaves_ordinary_kernel_output_alone() -> None:
    """Conservative by shape: a whole-line ``SN=<serial>`` and a line opening
    ``License path:`` go, and nothing else. Maple output that merely mentions
    either — an equation in a variable named SN, a message naming a path — is
    kept."""
    text = _ORDINARY_OUTPUT_CARRYING_LICENSE_WORDS
    assert _redact_license_identifiers(text) == text
    assert _redact_license_identifiers("") == ""


def test_license_detail_skips_an_identifier_line_it_leads_with() -> None:
    """The summary line is taken past the identifier lines wherever they sit in
    the block, so the verdict never becomes the serial number."""
    assert (
        _classify_license_text(
            "SN=H34QJ2WJ8M56R9RR\nMaple initialization error, Feature has expired.\n"
        )
        == _LICENSE_SUMMARY_LINE
    )


@pytest.mark.asyncio
async def test_unclassified_license_output_is_redacted_before_the_agent_sees_it(
    project_paths, monkeypatch
) -> None:
    """The pre-classification branch surfaces the kernel's own output; a
    licensing block that does not classify must still reach the caller without
    the install's serial number or license-file path."""
    backend = _backend(project_paths)
    _install_maple_spawn(
        monkeypatch,
        backend,
        [_FakeProcess(stdout=_UNCLASSIFIED_LICENSE_STDOUT, returncode=1)],
    )

    result = await backend.evaluate("1+1")

    assert result.success is False
    assert backend.license_health()["status"] == "unknown"  # genuinely unclassified
    assert "SN=" not in result.error
    assert "H34QJ2WJ8M56R9RR" not in result.error
    # The diagnosis itself still reaches the agent.
    assert "Maple: cannot start." in result.error
    assert "Expire date:   11-jul-2026" in result.error


@pytest.mark.asyncio
async def test_classified_license_failure_carries_no_install_identifiers(
    project_paths, monkeypatch
) -> None:
    backend = _backend(project_paths)
    _install_maple_spawn(
        monkeypatch,
        backend,
        [_FakeProcess(stdout=_EXPIRED_LICENSE_STDOUT, returncode=1)],
    )

    result = await backend.evaluate("1+1")
    health = backend.license_health()

    # The verdict was reached and reported — so the absences below are the
    # redaction at work, not a call that produced nothing to redact.
    assert result.success is False
    assert health["status"] == "license_error"
    assert health["checked_at"]
    for surface in (result.error, health["detail"]):
        assert _LICENSE_SUMMARY_LINE in surface
        assert "SN=" not in surface
        assert "H34QJ2WJ8M56R9RR" not in surface
        assert "License path:" not in surface
        assert "license.dat" not in surface


@pytest.mark.asyncio
async def test_unclassified_license_output_is_redacted_in_the_log_too(
    project_paths, monkeypatch
) -> None:
    """The failure log carries the same redacted text: the identifiers stay
    inside the process, not in a file the dashboard and agents can read."""
    backend = _backend(project_paths)
    _install_maple_spawn(
        monkeypatch,
        backend,
        [_FakeProcess(stdout=_UNCLASSIFIED_LICENSE_STDOUT, returncode=1)],
    )

    await backend.evaluate("1+1")

    records = [
        record
        for record in read_log_records(project_paths)
        if record["event"] == "capability_execution_failed"
    ]
    assert records
    logged = records[-1]["context"]["error"]
    assert "SN=" not in logged
    assert "H34QJ2WJ8M56R9RR" not in logged
    assert "Maple: cannot start." in logged


def test_classifier_rejects_ordinary_kernel_output() -> None:
    assert _classify_license_text("") is None
    assert _classify_license_text("Error, (in int) invalid input") is None
    assert _classify_license_text("Error, `;` unexpected") is None
    # An identifier named `license` is not the licensing subsystem speaking.
    assert _classify_license_text("Error, (in license) invalid input") is None
    assert _classify_license_text("license := 3; Error, `;` unexpected") is None
    # A start-up failure that is not about licensing stays unclassified.
    assert _classify_license_text("Maple initialization error, cannot load kernel") is None


def test_licensing_vocabulary_alone_is_not_the_licensing_subsystem() -> None:
    """The same block the redaction leaves alone, read by the classifier.

    ``Error, <message>`` is how Maple prints an uncaught error, and the message
    is the evaluated program's — ``error "no license path: given"`` produces that
    line exactly. Classifying it would cache a ``license_error`` verdict that
    fast-fails every later call for ten minutes and raises an inbox item, over a
    fault in the agent's own code.
    """
    assert _classify_license_text(_ORDINARY_OUTPUT_CARRYING_LICENSE_WORDS) is None
    assert _classify_license_text("Error, (in f) the license file is unreadable") is None
    assert _classify_license_text("Error, invalid input: license server expected") is None


#: The older phrasing of the same licensing block, from a Maple install whose
#: license file cannot be used. It opens on its own banner rather than the
#: initialization one, and closes on FLEXlm's error line.
_INVALID_LICENSE_FILE_STDOUT = (
    "Invalid or missing license file\n"
    "System clock has been set back\n"
    "Feature:       Maple2026\n"
    "License path:  /home/u/maple2026/license/license.dat:\n"
    "FLEXlm error: -88,309\n"
)


def test_classifier_accepts_the_invalid_license_file_block() -> None:
    assert (
        _classify_license_text(_INVALID_LICENSE_FILE_STDOUT)
        == "Invalid or missing license file"
    )
    # The license-server variant, which arrives under the initialization banner.
    assert _classify_license_text(
        "Maple initialization error, Cannot connect to license server system.\n"
        "FLEXnet Licensing error:-15,570\n"
    ) == "Maple initialization error, Cannot connect to license server system."


def test_classifier_needs_a_licensing_word_beside_the_init_banner() -> None:
    assert (
        _classify_license_text("Maple initialization error, Feature has expired.")
        == "Maple initialization error, Feature has expired."
    )


@pytest.mark.asyncio
async def test_expired_license_is_classified_and_named_in_the_error(
    project_paths, monkeypatch
) -> None:
    backend = _backend(project_paths)
    _install_maple_spawn(
        monkeypatch,
        backend,
        [_FakeProcess(stdout=_EXPIRED_LICENSE_STDOUT, returncode=1)],
    )

    result = await backend.evaluate("1+1")

    assert result.success is False
    assert "not licensed" in result.error
    assert "retrying does not help" in result.error
    assert _LICENSE_SUMMARY_LINE in result.error
    health = backend.license_health()
    assert health["status"] == "license_error"
    assert health["detail"] == _LICENSE_SUMMARY_LINE
    assert health["checked_at"]


@pytest.mark.asyncio
async def test_cached_license_verdict_fast_fails_without_spawning(
    project_paths, monkeypatch
) -> None:
    backend = _backend(project_paths)
    recorded = _install_maple_spawn(
        monkeypatch,
        backend,
        [_FakeProcess(stdout=_EXPIRED_LICENSE_STDOUT, returncode=1)],
    )

    await backend.evaluate("1+1")
    assert len(recorded) == 1

    second = await backend.evaluate("2+2")

    assert len(recorded) == 1  # no second kernel launched
    assert second.success is False
    assert second.duration_ms == 0
    assert "not licensed" in second.error
    assert "retrying does not help" in second.error


@pytest.mark.asyncio
async def test_license_verdict_expiry_lets_the_next_call_run(
    project_paths, monkeypatch
) -> None:
    backend = _backend(project_paths)
    recorded = _install_maple_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(stdout=_EXPIRED_LICENSE_STDOUT, returncode=1),
            _FakeProcess(stdout=_maple_capture_stdout(result="4")),
        ],
    )

    await backend.evaluate("1+1")
    stale = backend._license_verdict
    backend._license_verdict = LicenseVerdict(
        status=stale.status,
        detail=stale.detail,
        checked_at=stale.checked_at,
        recorded_monotonic=stale.recorded_monotonic - _LICENSE_VERDICT_TTL_S - 1,
    )
    assert backend.license_health()["status"] == "unknown"

    result = await backend.evaluate("2+2")

    assert len(recorded) == 2
    assert result.success is True
    assert backend.license_health()["status"] == "ok"


@pytest.mark.asyncio
async def test_a_run_that_produced_a_payload_clears_the_verdict(
    project_paths, monkeypatch
) -> None:
    """A capture payload means the kernel started, so it clears the verdict even
    when the payload carries an evaluation error."""
    backend = _backend(project_paths)
    _install_maple_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(stdout=_EXPIRED_LICENSE_STDOUT, returncode=1),
            _FakeProcess(stdout=_maple_capture_stdout(error="Error, (in int) invalid input")),
        ],
    )
    await backend.evaluate("1+1")
    assert backend.license_health()["status"] == "license_error"

    backend._license_verdict = None  # as an expiry would
    result = await backend.evaluate("int(bad)")

    assert result.success is False
    assert result.error == "Error, (in int) invalid input"
    assert backend.license_health()["status"] == "ok"


@pytest.mark.asyncio
async def test_evaluation_error_mentioning_a_license_is_not_classified(
    project_paths, monkeypatch
) -> None:
    """A payload-carrying error is the evaluated code's, whatever it says."""
    backend = _backend(project_paths)
    _install_maple_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(
                stdout=_maple_capture_stdout(
                    error="Error, (in f) FlexNet Licensing error:-10,32"
                )
            )
        ],
    )

    result = await backend.evaluate("f(x)")

    assert result.success is False
    assert "not licensed" not in result.error
    assert backend.license_health()["status"] == "ok"


@pytest.mark.asyncio
async def test_payloadless_non_license_failure_is_not_classified(
    project_paths, monkeypatch
) -> None:
    backend = _backend(project_paths)
    recorded = _install_maple_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(stdout="Error, `;` unexpected", returncode=1),
            _FakeProcess(stdout=_maple_capture_stdout(result="4")),
        ],
    )

    result = await backend.evaluate("1+;")

    assert result.success is False
    assert result.error == "Error, `;` unexpected"
    assert backend.license_health()["status"] == "unknown"

    assert (await backend.evaluate("2+2")).success is True
    assert len(recorded) == 2  # the next call still ran


def test_license_verdict_expiry_is_ttl_bounded() -> None:
    verdict = LicenseVerdict(
        status="license_error",
        detail="x",
        checked_at="2026-01-01T00:00:00Z",
        recorded_monotonic=100.0,
    )
    assert verdict.expired(now=100.0 + _LICENSE_VERDICT_TTL_S - 1) is False
    assert verdict.expired(now=100.0 + _LICENSE_VERDICT_TTL_S) is True


def test_license_verdict_ttl_is_one_minute() -> None:
    """The window a cached ``license_error`` fast-fails every call for, the same
    one the Mathematica capability keeps, and the same one the daemon reads the
    persisted copy of that verdict under. Named as a literal here because every
    other test spends the constant symbolically, so a drift in the value alone
    moves no assertion.

    All three are one constant in ``capabilities/base.py``: writer and readers
    cannot drift into disagreeing about whether a verdict still stands."""
    from openphysics.capabilities.base import LICENSE_VERDICT_TTL_S as _SHARED_TTL_S
    from openphysics.capabilities.mathematica import (
        _LICENSE_VERDICT_TTL_S as _MATHEMATICA_TTL_S,
    )

    assert _LICENSE_VERDICT_TTL_S == 60.0
    assert _MATHEMATICA_TTL_S == 60.0
    assert _LICENSE_VERDICT_TTL_S is _SHARED_TTL_S


@pytest.mark.asyncio
async def test_capability_exposes_license_health(project_paths, monkeypatch) -> None:
    capability = MapleCapability(
        project_paths, MapleConfig(sandbox_enabled=False, ram_limit_mb=0, timeout_seconds=0)
    )
    assert capability.license_health() == {
        "status": "unknown",
        "detail": None,
        "checked_at": None,
    }
    _install_maple_spawn(
        monkeypatch,
        capability.backend,
        [_FakeProcess(stdout=_EXPIRED_LICENSE_STDOUT, returncode=1)],
    )

    await capability.evaluate("1+1")

    assert capability.license_health()["status"] == "license_error"
    assert capability.license_health()["detail"] == _LICENSE_SUMMARY_LINE


# --------------------------------------------------------------------------- #
# Per-call config memo / concurrency ceiling                                   #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_evaluate_reads_the_project_config_once_per_call(
    project_paths, monkeypatch
) -> None:
    backend = MapleKernelBackend(  # no injected config -> reads config.json
        project_paths, process_controller=_FakeProcessController()
    )
    reads = {"count": 0}
    original = ProjectPaths.load_config

    def counting(self, *args, **kwargs):
        reads["count"] += 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(ProjectPaths, "load_config", counting)
    _install_maple_spawn(
        monkeypatch,
        backend,
        [_FakeProcess(stdout=_maple_capture_stdout(result="2")) for _ in range(2)],
    )

    assert (await backend.evaluate("1+1")).success is True
    assert reads["count"] == 1

    assert (await backend.evaluate("1+1")).success is True
    assert reads["count"] == 2  # the memo does not outlive one call


def test_max_concurrent_config_value_is_read_and_validated(project_paths) -> None:
    def _set(value):
        def _update(cfg):
            cfg.setdefault("capabilities", {}).setdefault("maple", {})["max_concurrent"] = value
            return cfg

        project_paths.update_config(_update)

    assert MapleConfig().max_concurrent == 4  # default
    _set(2)
    assert MapleConfig.from_project(project_paths).max_concurrent == 2
    _set(0)
    assert MapleConfig.from_project(project_paths).max_concurrent == 1  # floored
    _set(-7)
    assert MapleConfig.from_project(project_paths).max_concurrent == 1
    _set("not-a-number")
    assert MapleConfig.from_project(project_paths).max_concurrent == 4  # default


class _ConcurrencyTracker:
    def __init__(self) -> None:
        self.active = 0
        self.peak = 0

    def enter(self) -> None:
        self.active += 1
        self.peak = max(self.peak, self.active)

    def leave(self) -> None:
        self.active -= 1


class _GatedStream:
    """A stdout stream that stays open until the shared gate opens.

    The backend drains its child's streams rather than calling ``communicate``,
    so this is where a call is held mid-flight while the concurrency cap is
    observed."""

    def __init__(self, process: "_GatedProcess") -> None:
        self._process = process
        self._done = False

    async def read(self, _size: int = -1) -> bytes:
        if self._done:
            return b""
        self._done = True
        await self._process._await_gate()
        return self._process._stdout


class _GatedProcess(_FakeProcess):
    """Holds its stdout stream open until the shared gate opens, so overlapping
    calls are observable."""

    def __init__(self, tracker: _ConcurrencyTracker, gate: asyncio.Event, stdout: str) -> None:
        super().__init__(stdout=stdout)
        self._tracker = tracker
        self._gate = gate
        self.stdout = _GatedStream(self)

    async def _await_gate(self) -> None:
        try:
            await self._gate.wait()
        finally:
            self._tracker.leave()

    async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
        if input is not None:
            self.stdin_input = input
        await self._await_gate()
        return self._stdout, self._stderr


@pytest.mark.asyncio
async def test_concurrent_evaluations_are_capped_at_max_concurrent(
    project_paths, monkeypatch
) -> None:
    backend = _backend(project_paths, max_concurrent=3)
    tracker = _ConcurrencyTracker()
    gate = asyncio.Event()

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        tracker.enter()
        return _GatedProcess(tracker, gate, _maple_capture_stdout(result="ok"))

    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    tasks = [asyncio.create_task(backend.evaluate(f"{i}+1")) for i in range(9)]
    # Pump until the cap is saturated rather than for a fixed number of turns:
    # each call crosses a worker thread before it spawns, so how many event-loop
    # turns nine of them need is scheduling-dependent. Stop early if it ever
    # overshoots, so the ``peak`` assertion below still catches a cap that
    # admits too many.
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and tracker.active < 3:
        await asyncio.sleep(0)

    assert tracker.active == 3
    assert tracker.peak == 3

    gate.set()
    results = await asyncio.gather(*tasks)

    assert all(result.success for result in results)
    assert tracker.peak == 3  # never exceeded across the whole burst


# --------------------------------------------------------------------------- #
# Warm kernel pool                                                            #
# --------------------------------------------------------------------------- #


class _WarmProcess(_FakeProcess):
    """A kernel that is still running (``returncode is None``) until the call
    collects it — the shape a pooled kernel has while it waits on stdin."""

    def __init__(self, *, stdout: str = "", stderr: str = "", exit_code: int = 0) -> None:
        super().__init__(stdout=stdout, stderr=stderr, returncode=None)  # type: ignore[arg-type]
        self._exit_code = exit_code
        self.exited = asyncio.Event()
        # The backend drains the streams rather than calling ``communicate``, so
        # the exit happens on the first read — where the real kernel, handed its
        # wrapper on stdin, finishes and exits.
        self.stdout = _FakeStream([self._stdout], on_first_read=self._finish)

    def _finish(self) -> None:
        self.returncode = self._exit_code
        self.exited.set()

    async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
        out, err = await super().communicate(input)
        self._finish()
        return out, err

    async def wait(self) -> int:
        await self.exited.wait()
        return self.returncode

    def expire(self, code: int = 1) -> None:
        """The kernel exited on its own — what the standing pool watches for."""
        self.returncode = code
        self.exited.set()


async def _settle() -> None:
    """Let the pool's background refills run to completion."""
    for _ in range(60):
        await asyncio.sleep(0)


def _install_pool_spawn(monkeypatch, backend, *, stdout: str, first: _FakeProcess | None = None):
    """Serve every spawn a ``_WarmProcess``; record ``(command, process)``.

    ``first`` replaces the process handed to the first spawn — the call's own
    kernel, since a claim against an empty pool falls through to a cold start
    before any refill has run."""
    created: list[tuple[list[str], _FakeProcess]] = []

    async def fake_spawn(*command, stdin=None, stdout_=None, stderr=None, env=None, **kwargs):
        if first is not None and not created:
            process: _FakeProcess = first
        else:
            process = _WarmProcess(stdout=stdout)
        created.append((list(command), process))
        return process

    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
    return created


def _pooled_backend(project_paths, **pool_kwargs) -> MapleKernelBackend:
    return _backend(project_paths, kernel_pool=KernelPoolConfig(**pool_kwargs))


def test_kernel_pool_is_off_by_default() -> None:
    assert MapleConfig().kernel_pool == KernelPoolConfig(
        enabled=False, always_on=False, count=4, idle_timeout_seconds=900, poll_hz=20.0
    )
    assert DEFAULT_CONFIG["capabilities"]["maple"]["kernel_pool"] == {
        "enabled": False,
        "always_on": False,
        "count": 4,
        "idle_timeout_seconds": 900,
        "poll_hz": 20,
    }


def test_kernel_pool_config_values_are_read_and_validated(project_paths) -> None:
    def _set(value):
        def _update(cfg):
            cfg.setdefault("capabilities", {}).setdefault("maple", {})["kernel_pool"] = value
            return cfg

        project_paths.update_config(_update)

    def _pool():
        return MapleConfig.from_project(project_paths).kernel_pool

    _set({"enabled": True, "always_on": True, "count": 3, "idle_timeout_seconds": 60, "poll_hz": 5})
    assert _pool() == KernelPoolConfig(
        enabled=True, always_on=True, count=3, idle_timeout_seconds=60, poll_hz=5.0
    )
    _set({"enabled": True})  # the cascade deep-merges, so the rest keep their defaults
    assert _pool() == KernelPoolConfig(enabled=True)
    _set({"enabled": True, "count": 0})
    assert _pool().count == 1  # floored
    _set({"enabled": True, "count": "not-a-number"})
    assert _pool().count == 4
    _set({"enabled": True, "idle_timeout_seconds": 0})
    assert _pool().idle_timeout_seconds == 1  # floored
    _set({"enabled": True, "idle_timeout_seconds": "soon"})
    assert _pool().idle_timeout_seconds == 900
    _set({"enabled": True, "poll_hz": 0.25})
    assert _pool().poll_hz == 1.0  # floored: at least one check a second
    _set({"enabled": True, "poll_hz": 10_000})
    assert _pool().poll_hz == 200.0  # capped
    _set({"enabled": True, "poll_hz": "fast"})
    assert _pool().poll_hz == 20.0
    _set("nonsense")
    assert _pool() == KernelPoolConfig()


@pytest.mark.asyncio
async def test_pool_disabled_leaves_the_spawn_path_untouched(
    project_paths, monkeypatch
) -> None:
    backend = _pooled_backend(project_paths, enabled=False)
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_maple_capture_stdout(result="2")
    )

    result = await backend.evaluate("1+1")
    await _settle()

    assert result.success is True
    assert len(created) == 1  # the call's own kernel, and nothing warmed
    assert backend._kernel_pool.idle_count == 0


@pytest.mark.asyncio
async def test_enabling_the_pool_starts_nothing_until_a_call(
    project_paths, monkeypatch
) -> None:
    """Greedy-off: an enabled pool holds no kernels until an evaluation asks for
    one. That first call starts its own kernel and leaves the pool filling."""
    backend = _pooled_backend(project_paths, enabled=True, count=2)
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_maple_capture_stdout(result="ok")
    )

    backend.prewarm_kernel_pool()  # not always-on: nothing to start
    await _settle()

    assert created == []
    assert backend._kernel_pool.idle_count == 0

    await backend.evaluate("1+1")
    await _settle()

    assert len(created) == 3  # the call's own kernel, then the pool behind it
    assert backend._kernel_pool.idle_count == 2


@pytest.mark.asyncio
async def test_a_call_after_the_idle_window_is_a_first_call_again(
    project_paths, monkeypatch
) -> None:
    """The pool is warm for ``idle_timeout_seconds`` after the last call. A call
    that arrives later finds it drained, runs cold, and starts the fill again."""
    backend = _pooled_backend(
        project_paths, enabled=True, count=2, idle_timeout_seconds=900
    )
    _install_pool_spawn(
        monkeypatch, backend, stdout=_maple_capture_stdout(result="ok")
    )

    await backend.evaluate("1+1")
    await _settle()
    warmed = [warm.process for warm in backend._kernel_pool._idle]
    assert len(warmed) == 2

    # The window passed with nothing calling.
    backend._kernel_pool._last_call = time.monotonic() - 901
    result = await backend.evaluate("2+2")
    await _settle()

    assert result.success is True
    assert all(process.killed for process in warmed)  # the stale pool was killed
    assert all(process.stdin_input is None for process in warmed)  # none served it
    assert backend._kernel_pool.idle_count == 2  # filled again behind the cold call


@pytest.mark.asyncio
async def test_the_pool_expires_on_its_own_when_no_call_comes_back(
    project_paths, monkeypatch
) -> None:
    """Nothing inside a pooled cmaple ends its wait — it is blocked reading a
    stdin nothing will write — so the pool holds the window itself and kills the
    kernels one window after the last call, with no further call needed."""
    backend = _pooled_backend(project_paths, enabled=True, count=2, idle_timeout_seconds=1)
    _install_pool_spawn(monkeypatch, backend, stdout=_maple_capture_stdout(result="ok"))

    await backend.evaluate("1+1")
    await _settle()
    warmed = [warm.process for warm in backend._kernel_pool._idle]
    assert len(warmed) == 2

    await asyncio.sleep(1.1)  # one warm window, and no second call

    assert all(process.killed for process in warmed)
    assert backend._kernel_pool.idle_count == 0


@pytest.mark.asyncio
async def test_always_on_fills_the_pool_before_any_call(project_paths, monkeypatch) -> None:
    """``always_on`` is the eager exception: an evaluation-serving process
    prewarms the pool, so even the first call is served warm."""
    backend = _pooled_backend(project_paths, enabled=True, always_on=True, count=2)
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_maple_capture_stdout(result="ok")
    )

    backend.prewarm_kernel_pool()
    await _settle()

    assert len(created) == 2  # no call has run, and the kernels are up
    assert backend._kernel_pool.idle_count == 2

    result = await backend.evaluate("1+1")
    await _settle()

    assert result.success is True
    served = [
        process for _command, process in created if process.stdin_input is not None
    ]
    assert len(served) == 1  # the first call took a warm kernel
    assert backend._kernel_pool.idle_count == 2


@pytest.mark.asyncio
async def test_always_on_keeps_the_pool_past_the_idle_window(
    project_paths, monkeypatch
) -> None:
    backend = _pooled_backend(
        project_paths, enabled=True, always_on=True, count=2, idle_timeout_seconds=900
    )
    _install_pool_spawn(monkeypatch, backend, stdout=_maple_capture_stdout(result="ok"))

    backend.prewarm_kernel_pool()
    await _settle()
    standing = [warm.process for warm in backend._kernel_pool._idle]

    # Long past the window a demand-started pool would have been drained at.
    backend._kernel_pool._last_call = time.monotonic() - 10_000
    result = await backend.evaluate("1+1")
    await _settle()

    assert result.success is True
    assert any(process.stdin_input is not None for process in standing)  # still warm
    assert backend._kernel_pool.idle_count == 2
    assert backend._kernel_pool._idle_expiry is None  # no window to close


@pytest.mark.asyncio
async def test_always_on_replaces_a_kernel_that_exits(project_paths, monkeypatch) -> None:
    """A standing pool is a promise that ``count`` kernels are ready, so a
    kernel that dies under it is replaced when it exits rather than at the next
    call."""
    backend = _pooled_backend(project_paths, enabled=True, always_on=True, count=2)
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_maple_capture_stdout(result="ok")
    )
    backend.prewarm_kernel_pool()
    await _settle()
    lost = backend._kernel_pool._idle[0]

    lost.process.expire()
    await _settle()

    assert len(created) == 3  # one replacement started
    assert backend._kernel_pool.idle_count == 2
    assert all(warm is not lost for warm in backend._kernel_pool._idle)


@pytest.mark.asyncio
async def test_a_standing_pool_stops_replacing_kernels_that_exit_at_once(
    project_paths, monkeypatch
) -> None:
    """A kernel that exits within its warm window did not start: the license
    server had no seat for it. One started in its place meets the same refusal,
    so the pool replaces a few and then leaves the vacancies open until a call
    arrives."""
    backend = _pooled_backend(project_paths, enabled=True, always_on=True, count=2)
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_maple_capture_stdout(result="ok")
    )
    spawn = asyncio.create_subprocess_exec
    seats = {"free": False}

    async def spawn_against_the_license(*command, **kwargs):
        process = await spawn(*command, **kwargs)
        if not seats["free"]:
            process.expire(1)  # the launcher exits at once
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn_against_the_license)

    backend.prewarm_kernel_pool()
    for _ in range(50):  # until a pass starts no kernel
        before = len(created)
        await _settle()
        if len(created) == before:
            break

    assert len(created) == 2 + _POOL_EARLY_EXIT_LIMIT
    assert backend._kernel_pool.idle_count == 0

    seats["free"] = True
    result = await backend.evaluate("1+1")
    await _settle()

    assert result.success is True
    assert backend._kernel_pool.idle_count == 2  # the call filled the pool again

    backend._kernel_pool._idle[0].process.expire()
    await _settle()

    assert backend._kernel_pool.idle_count == 2  # and the count started over


@pytest.mark.asyncio
async def test_a_standing_pool_replaces_every_kernel_that_outlived_its_window(
    project_paths, monkeypatch
) -> None:
    """A kernel that held its place for a whole window started. However many
    of those exit with nothing calling, each is replaced."""
    backend = _pooled_backend(
        project_paths, enabled=True, always_on=True, count=1, idle_timeout_seconds=900
    )
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_maple_capture_stdout(result="ok")
    )
    backend.prewarm_kernel_pool()
    await _settle()

    rounds = _POOL_EARLY_EXIT_LIMIT + 2
    for _ in range(rounds):
        parked = backend._kernel_pool._idle[0]
        parked.spawned_at = time.monotonic() - 905  # parked a whole window ago
        parked.process.expire()
        await _settle()
        assert backend._kernel_pool.idle_count == 1

    assert len(created) == 1 + rounds


@pytest.mark.asyncio
async def test_a_pooled_kernel_is_started_with_the_calls_own_argv(
    project_paths, monkeypatch
) -> None:
    """Start-equivalence: cmaple takes its program on stdin, so a pooled kernel
    is started with byte-identical argv and differs from a cold one only in
    having done its start-up already."""
    backend = _pooled_backend(project_paths, enabled=True, count=2)
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_maple_capture_stdout(result="2")
    )

    await backend.evaluate("1+1")  # pool empty: cold start, then warms two
    await _settle()

    cold_command = created[0][0]
    assert backend._kernel_pool.idle_count == 2
    assert all(command == cold_command for command, _process in created[1:])

    result = await backend.evaluate("1+1")

    assert result.success is True
    assert tuple(result.command) == tuple(cold_command)
    served = [
        process
        for _command, process in created[1:]
        if isinstance(process, _WarmProcess) and process.stdin_input is not None
    ]
    assert len(served) == 1
    # The warm kernel was handed exactly the wrapper the cold call sent.
    assert served[0].stdin_text == created[0][1].stdin_text


@pytest.mark.asyncio
async def test_pool_serves_a_warm_kernel_then_refills_it(project_paths, monkeypatch) -> None:
    backend = _pooled_backend(project_paths, enabled=True, count=2)
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_maple_capture_stdout(result="ok")
    )

    await backend.evaluate("1+1")
    await _settle()
    assert len(created) == 3  # one cold start + two warmed
    warmed = [warm.process for warm in backend._kernel_pool._idle]
    assert len(warmed) == 2

    result = await backend.evaluate("2+2")
    await _settle()

    assert result.success is True
    served = [process for process in warmed if process.stdin_input is not None]
    assert len(served) == 1  # exactly one warm kernel took the call
    assert backend._kernel_pool.idle_count == 2  # the vacancy was refilled
    assert len(created) == 4  # exactly one replacement was started
    assert served[0] not in [warm.process for warm in backend._kernel_pool._idle]


@pytest.mark.asyncio
async def test_a_pooled_kernel_is_discarded_after_one_use(project_paths, monkeypatch) -> None:
    backend = _pooled_backend(project_paths, enabled=True, count=1)
    _install_pool_spawn(monkeypatch, backend, stdout=_maple_capture_stdout(result="ok"))

    await backend.evaluate("1+1")
    await _settle()
    warm = backend._kernel_pool._idle[0].process

    await backend.evaluate("2+2")
    await _settle()

    assert warm.stdin_input is not None  # it served the call
    assert backend._kernel_pool.idle_count == 1
    assert backend._kernel_pool._idle[0].process is not warm  # never handed out twice


@pytest.mark.asyncio
async def test_pool_never_holds_more_kernels_than_count(project_paths, monkeypatch) -> None:
    backend = _pooled_backend(project_paths, enabled=True, count=2)
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_maple_capture_stdout(result="ok")
    )

    for index in range(6):
        await backend.evaluate(f"{index}+1")
        await _settle()
        assert backend._kernel_pool.idle_count <= 2

    assert backend._kernel_pool.idle_count == 2
    assert len(created) == 1 + 2 + 5


@pytest.mark.asyncio
async def test_a_script_run_never_takes_a_pooled_kernel(
    project_paths, monkeypatch, tmp_path
) -> None:
    """A script run allowlists its own path in the kernel's ``--secure-read``
    argv, so no kernel started before the call can serve it."""
    backend = _backend(
        project_paths,
        sandbox_enabled=True,
        kernel_pool=KernelPoolConfig(enabled=True, count=2),
    )
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_maple_capture_stdout(result="ok")
    )
    script = tmp_path / "job.mpl"
    script.write_text("1 + 1;\n", encoding="utf-8")

    await backend.evaluate("1+1")
    await _settle()
    warmed = [warm.process for warm in backend._kernel_pool._idle]
    assert len(warmed) == 2

    result = await backend.run_script(script)

    assert result.success is True
    assert f"--secure-read={script}" in result.command
    assert all(process.stdin_input is None for process in warmed)  # none was claimed
    assert backend._kernel_pool.idle_count == 2  # and the pool was left alone


@pytest.mark.asyncio
async def test_a_license_failure_drains_the_pool(project_paths, monkeypatch) -> None:
    """The call's own kernel reports the expired license; the kernels already
    warmed are killed rather than left waiting for calls that cannot run."""
    backend = _pooled_backend(project_paths, enabled=True, count=2)
    created = _install_pool_spawn(
        monkeypatch,
        backend,
        stdout=_maple_capture_stdout(result="ok"),
        first=_FakeProcess(stdout=_EXPIRED_LICENSE_STDOUT, returncode=1),
    )

    result = await backend.evaluate("1+1")
    await _settle()

    assert result.success is False
    assert backend.license_health()["status"] == "license_error"
    assert backend._kernel_pool.idle_count == 0
    warmed = [process for _command, process in created[1:]]
    assert warmed and all(process.killed for process in warmed)

    # The cached verdict fast-fails the next call, and warms nothing new.
    spawns_before = len(created)
    follow_up = await backend.evaluate("2+2")
    await _settle()

    assert follow_up.success is False
    assert "not licensed" in follow_up.error
    assert backend._kernel_pool.idle_count == 0
    assert len(created) == spawns_before


@pytest.mark.asyncio
async def test_drain_kills_every_pooled_kernel(project_paths, monkeypatch) -> None:
    capability = MapleCapability(
        project_paths,
        MapleConfig(
            sandbox_enabled=False,
            ram_limit_mb=0,
            timeout_seconds=0,
            kernel_pool=KernelPoolConfig(enabled=True, count=2),
        ),
    )
    _install_pool_spawn(
        monkeypatch, capability.backend, stdout=_maple_capture_stdout(result="ok")
    )

    await capability.evaluate("1+1")
    await _settle()
    warmed = [warm.process for warm in capability.backend._kernel_pool._idle]
    assert len(warmed) == 2

    await capability.drain_kernel_pool()

    assert capability.backend._kernel_pool.idle_count == 0
    assert all(process.killed for process in warmed)


# --------------------------------------------------------------------------- #
# A discarded pooled kernel's process tree is stopped, once                   #
# --------------------------------------------------------------------------- #


_POOL_COMMAND = ("/opt/maple/bin.X86_64_LINUX/cmaple", "-q")
_OTHER_COMMAND = ("/opt/maple/bin.X86_64_LINUX/cmaple", "-q", "-T", "1,0,0,0")


def _pool_spawn(backend, command):
    return lambda: backend._spawn_warm_kernel(list(command), None)


async def _filled_pool(backend, *, count: int = 2):
    """A pool holding ``count`` real stand-in kernels, filled by a first call."""
    from openphysics.capabilities.maple import _KernelPool

    pool = _KernelPool()
    pool.claim(
        _POOL_COMMAND,
        count=count,
        idle_timeout=600,
        standing=False,
        spawn=_pool_spawn(backend, _POOL_COMMAND),
    )
    deadline = time.monotonic() + 10
    while pool.idle_count < count:
        assert time.monotonic() < deadline, "the pool did not fill"
        await asyncio.sleep(0.01)
    return pool


def _discard_claim(pool, backend, command=_POOL_COMMAND) -> None:
    pool.claim(
        command, count=0, idle_timeout=600, standing=False, spawn=_pool_spawn(backend, command)
    )


async def _discard_by_closed_window(pool, backend) -> None:
    pool._last_call = time.monotonic() - 601
    _discard_claim(pool, backend)


async def _discard_by_another_argv_in_claim(pool, backend) -> None:
    _discard_claim(pool, backend, _OTHER_COMMAND)


async def _discard_by_another_argv_in_prewarm(pool, backend) -> None:
    pool.prewarm(
        _OTHER_COMMAND, count=0, idle_timeout=600, spawn=_pool_spawn(backend, _OTHER_COMMAND)
    )


async def _discard_by_an_outlived_window(pool, backend) -> None:
    for warm in pool._idle:
        warm.spawned_at = time.monotonic() - 601
    _discard_claim(pool, backend)


async def _discard_by_expiry(pool, backend) -> None:
    pool._expire_idle()


async def _discard_by_drain(pool, backend) -> None:
    await pool.drain()


async def _discard_all(pool, backend) -> None:
    pool.discard_all()


async def _discard_on_a_loop_that_is_gone(pool, backend) -> None:
    pool._loop = object()  # the loop the kernels were parked on
    _discard_claim(pool, backend)


@pytest.mark.skipif(sys.platform == "win32", reason="the kernels are POSIX shell stand-ins")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("discard", "grace"),
    [
        (_discard_by_closed_window, 0.5),
        (_discard_by_another_argv_in_claim, 0.5),
        (_discard_by_another_argv_in_prewarm, 0.5),
        (_discard_by_an_outlived_window, 0.5),
        (_discard_by_expiry, 0.5),
        (_discard_by_drain, 0.5),
        (_discard_all, 0.0),
        (_discard_on_a_loop_that_is_gone, 0.0),
    ],
)
async def test_a_discarded_pooled_kernel_leaves_neither_launcher_nor_child(
    project_paths, real_pool_kernels, discard, grace
) -> None:
    """Fails where a discard kills the launcher alone, which leaves the
    kernel beneath it running, and where a kernel is stopped twice."""
    backend = _pooled_backend(project_paths, enabled=True)
    pool = await _filled_pool(backend)
    held = [warm.process.pid for warm in pool._idle]
    assert all(warm.handle is not None for warm in pool._idle)

    await discard(pool, backend)
    await asyncio.gather(*pool._reaps, return_exceptions=True)

    await real_pool_kernels.assert_all_gone()
    for pid in held:
        assert real_pool_kernels.stops_of(pid) == [grace]
    assert real_pool_kernels.own_kills == []
    if discard is _discard_by_drain:
        assert real_pool_kernels.stops == [(sorted(held), 0.5)]  # together, one grace


@pytest.mark.skipif(sys.platform == "win32", reason="the kernels are POSIX shell stand-ins")
@pytest.mark.asyncio
async def test_a_refill_that_is_no_longer_wanted_leaves_neither_launcher_nor_child(
    project_paths, real_pool_kernels
) -> None:
    from openphysics.capabilities.maple import _KernelPool

    backend = _pooled_backend(project_paths, enabled=True)
    pool = _KernelPool()
    pool.claim(
        _POOL_COMMAND,
        count=1,
        idle_timeout=600,
        standing=False,
        spawn=_pool_spawn(backend, _POOL_COMMAND),
    )
    refills = list(pool._refills)
    # Re-targeted before the refill lands: the kernel it brings is not wanted.
    _discard_claim(pool, backend, _OTHER_COMMAND)
    await asyncio.gather(*refills)

    assert pool.idle_count == 0
    assert len(real_pool_kernels.started) == 1
    await real_pool_kernels.assert_all_gone()
    assert real_pool_kernels.stops_of(real_pool_kernels.pids[0]) == [0.5]
    assert real_pool_kernels.own_kills == []


@pytest.mark.skipif(sys.platform == "win32", reason="the kernels are POSIX shell stand-ins")
@pytest.mark.asyncio
async def test_a_drain_after_a_discard_by_a_closed_window_leaves_nothing_alive_when_it_returns(
    project_paths, real_pool_kernels
) -> None:
    """Fails where ``drain`` does not wait for the stops a discard left in
    tasks of their own."""
    backend = _pooled_backend(project_paths, enabled=True)
    pool = await _filled_pool(backend)
    children = await real_pool_kernels.children()

    await _discard_by_closed_window(pool, backend)
    reaps = list(pool._reaps)
    assert reaps
    try:
        await pool.drain()

        real_pool_kernels.assert_none_alive(children)
    finally:
        await asyncio.gather(*reaps, return_exceptions=True)


@pytest.mark.skipif(sys.platform == "win32", reason="the kernels are POSIX shell stand-ins")
@pytest.mark.asyncio
async def test_a_drain_with_a_refill_in_flight_leaves_nothing_alive_when_it_returns(
    project_paths, real_pool_kernels
) -> None:
    """Fails where ``drain`` does not wait for the refills in flight: the
    kernel a refill brings is started after ``drain`` has returned."""
    from openphysics.capabilities.maple import _KernelPool

    backend = _pooled_backend(project_paths, enabled=True)
    pool = _KernelPool()
    pool.claim(
        _POOL_COMMAND,
        count=1,
        idle_timeout=600,
        standing=False,
        spawn=_pool_spawn(backend, _POOL_COMMAND),
    )
    refills = list(pool._refills)
    assert refills
    try:
        await pool.drain()

        assert len(real_pool_kernels.started) == 1
        real_pool_kernels.assert_none_alive(await real_pool_kernels.children())
        assert pool.idle_count == 0
    finally:
        # Where the drain returned early, the refill still lands its kernel,
        # which the fixture can then end.
        await asyncio.gather(*refills, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["no handle", "a tree stop"])
async def test_kill_and_reap_leaves_the_kernel_collected(monkeypatch, stop: str) -> None:
    """Fails where a stopped kernel is not reaped: nothing then collects it
    while the loop runs."""
    from openphysics.capabilities import _compute_children

    stops: list[float] = []
    handle = None
    if stop == "a tree stop":
        handle = object()
        monkeypatch.setattr(
            _compute_children, "stop_trees", lambda handles, grace: stops.append(grace)
        )

    warm = _stand_in_kernel(handle=handle)
    await warm.kill_and_reap()

    assert warm.process.returncode is not None
    assert stops == ([0.5] if handle is not None else [])


def test_a_drain_on_a_new_loop_after_a_reap_was_left_pending_on_a_loop_that_is_gone() -> None:
    """Fails where the pool keeps the reaps of a loop that is gone: ``drain``
    on the next loop then awaits a task of the other loop and raises."""
    from openphysics.capabilities.maple import _KernelPool

    pool = _KernelPool()
    old_loop = asyncio.new_event_loop()
    stale: list[asyncio.Task[None]] = []

    async def discard_on_the_old_loop() -> None:
        pool._sync_loop()
        pool._target = _POOL_COMMAND
        pool._idle.append(_stand_in_kernel())
        pool._last_call = time.monotonic() - 601
        _discard_claim(pool, None)

    async def drain_on_a_new_loop() -> None:
        _discard_claim(pool, None)
        await asyncio.wait_for(pool.drain(), 5)

    try:
        old_loop.run_until_complete(discard_on_the_old_loop())
        stale = list(pool._reaps)
        assert stale and not any(task.done() for task in stale)

        asyncio.run(drain_on_a_new_loop())
    finally:
        if stale:
            old_loop.run_until_complete(asyncio.gather(*stale, return_exceptions=True))
        old_loop.close()


def _stand_in_kernel(*, handle=None):
    from openphysics.capabilities.maple import _WarmKernel

    return _WarmKernel(
        process=_WarmProcess(),
        command=list(_POOL_COMMAND),
        signature=_POOL_COMMAND,
        handle=handle,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["no handle", "a stop that raises"])
async def test_a_kernel_the_tree_stop_cannot_reach_is_killed_itself_at_once(
    monkeypatch, stop: str
) -> None:
    """Fails where a kernel with no handle, or one whose tree stop raises, is
    left running; and, with no handle, where its kill waits on a worker
    thread."""
    from openphysics.capabilities import _compute_children

    def raising_stop_trees(handles, grace_seconds) -> None:
        raise OSError("the process table could not be read")

    handle = None
    if stop == "a stop that raises":
        handle = object()
        monkeypatch.setattr(_compute_children, "stop_trees", raising_stop_trees)

    reaped = _stand_in_kernel(handle=handle)
    task = asyncio.ensure_future(reaped.kill_and_reap())
    await asyncio.sleep(0)
    if handle is None:
        assert reaped.process.killed  # before the first suspension
    await task
    assert reaped.process.killed

    killed = _stand_in_kernel(handle=handle)
    killed.kill()
    assert killed.process.killed


@pytest.mark.asyncio
async def test_pooled_evaluations_still_obey_max_concurrent(
    project_paths, monkeypatch
) -> None:
    """The pool supplies kernels; ``max_concurrent`` still caps how many calls
    are inside a kernel at once."""
    backend = _backend(
        project_paths,
        max_concurrent=2,
        kernel_pool=KernelPoolConfig(enabled=True, count=4),
    )
    tracker = _ConcurrencyTracker()
    gate = asyncio.Event()

    class _GatedWarmStream:
        """A pooled kernel's stdout, held open until the shared gate opens."""

        def __init__(self, process) -> None:
            self._process = process
            self._done = False

        async def read(self, _size: int = -1) -> bytes:
            if self._done:
                return b""
            self._done = True
            tracker.enter()
            try:
                await gate.wait()
            finally:
                tracker.leave()
            self._process._finish()
            return self._process._stdout

    class _GatedWarmProcess(_WarmProcess):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            self.stdout = _GatedWarmStream(self)

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None, **kwargs):
        return _GatedWarmProcess(stdout=_maple_capture_stdout(result="ok"))

    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    tasks = [asyncio.create_task(backend.evaluate(f"{index}+1")) for index in range(8)]
    # Pump until the cap is saturated rather than for a fixed number of turns:
    # each call crosses a worker thread before it spawns, so how many event-loop
    # turns eight of them need is scheduling-dependent. Stop early if it ever
    # overshoots, so the ``peak`` assertion below still catches a cap that
    # admits too many.
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and tracker.active < 2:
        await asyncio.sleep(0)

    assert tracker.active == 2
    assert tracker.peak == 2

    gate.set()
    results = await asyncio.gather(*tasks)

    assert all(result.success for result in results)
    assert tracker.peak == 2


# --------------------------------------------------------------------------- #
# The orphan guarantee: a pooled kernel outlives nothing                       #
# --------------------------------------------------------------------------- #


#: A stand-in for a pooled ``cmaple``: started with ``stdin=PIPE`` and nothing
#: written to it, so it blocks on the read exactly as a warm kernel waiting for
#: its program does, and it stops at end of input.
_KERNEL_STANDIN = (
    "import sys, pathlib\n"
    "sys.stdin.read()\n"
    "pathlib.Path(sys.argv[1]).write_text('eof')\n"
)

#: The host that owns that kernel. Starts it the way ``_spawn_warm_kernel``
#: does, reports its pid, and then does nothing — it is killed mid-wait.
_HOST_STANDIN = (
    "import subprocess, sys, time\n"
    "child = subprocess.Popen(\n"
    "    [sys.executable, '-c', sys.argv[1], sys.argv[2]], stdin=subprocess.PIPE\n"
    ")\n"
    "print(child.pid, flush=True)\n"
    "time.sleep(120)\n"
)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def test_a_pooled_kernel_stops_at_end_of_input_when_its_host_dies(tmp_path) -> None:
    """Nothing inside a pooled cmaple ends its wait: ``-T`` bounds CPU time,
    which a kernel blocked on stdin never spends, and the warm window is held on
    the host's event loop. The wait ends because the kernel's stdin pipe is held
    open by the host alone — so a host that dies without draining closes it and
    the kernel stops at end of input rather than waiting forever.

    Empirical, with a stand-in kernel: no Maple install is involved, and what is
    under test is the pipe lifetime the pool relies on, not cmaple's parser.
    """
    marker = tmp_path / "reached-eof"
    host = subprocess.Popen(
        [sys.executable, "-c", _HOST_STANDIN, _KERNEL_STANDIN, str(marker)],
        stdout=subprocess.PIPE,
        text=True,
    )
    kernel_pid: int | None = None
    try:
        assert host.stdout is not None
        kernel_pid = int(host.stdout.readline().strip())

        # The host is alive, so the write end is open and the kernel is parked.
        time.sleep(0.3)
        assert not marker.exists()
        assert _alive(kernel_pid)

        host.kill()
        host.wait(timeout=10)

        # Poll the content, not just existence: ``write_text`` creates the file
        # before it writes, so an ``exists()`` wait can read back an empty file.
        deadline = time.monotonic() + 10
        marked = ""
        while time.monotonic() < deadline and marked != "eof":
            with contextlib.suppress(OSError):
                marked = marker.read_text()
            if marked != "eof":
                time.sleep(0.02)
        assert marked == "eof"
    finally:
        if kernel_pid is not None and _alive(kernel_pid):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(kernel_pid, signal.SIGKILL)
        host.kill()
        host.wait(timeout=10)


# --------------------------------------------------------------------------- #
# Per-call timeout and the null-bound fix (DR-18)                             #
# --------------------------------------------------------------------------- #


def test_a_null_timeout_is_genuinely_unbounded(project_paths) -> None:
    """The bug: ``timeout_seconds or 0`` turned a null timeout into ``0``, which
    dropped the ``-T`` CPU field (correct — Maple reads 0 as no limit) but also
    made the asyncio wall timeout ``0 + 15``. "No timeout" was therefore the
    *tightest* setting available, a quarter of the 60 s default."""
    backend = _backend(project_paths, timeout_seconds=None)

    bounds = backend._call_timeout(None)

    assert bounds.seconds is None
    assert backend._wall_timeout(bounds.seconds) is None
    assert backend._resource_flags(bounds.seconds) == []


def test_a_null_timeout_still_carries_the_ram_limit(project_paths) -> None:
    """Removing the time bound must not remove the memory one: they are separate
    fields of the same ``-T`` flag, and only the CPU field is being cleared."""
    backend = _backend(project_paths, timeout_seconds=None, ram_limit_mb=64)

    assert backend._resource_flags(None) == ["-T", f"0,{64 * 1024},0,0"]


def test_a_bounded_call_keeps_the_wall_backstop_above_the_cpu_limit(
    project_paths,
) -> None:
    """The kernel's own CPU stop is clean and in-band, so it has to fire first;
    the wall timeout is the backstop for a wedged kernel."""
    backend = _backend(project_paths, timeout_seconds=30)

    assert backend._resource_flags(30) == ["-T", "30,0,0,0"]
    assert backend._wall_timeout(30) == 30 + _WALL_TIMEOUT_BUFFER_S


def test_a_longer_request_clamps_to_the_ceiling_and_says_so(project_paths) -> None:
    backend = _backend(project_paths, timeout_seconds=60)

    bounds = backend._call_timeout(300)

    assert bounds.seconds == 60
    assert bounds.notes == (
        "Note: requested timeout 300 s exceeds the system ceiling; 60 s applied "
        "(`capabilities.maple.timeout_seconds` — the user can raise or clear it "
        "in Settings → Capabilities).",
    )


def test_a_tighter_request_bounds_the_kernel_itself(project_paths) -> None:
    """A per-call bound is not advisory: it reaches the kernel's own ``-T``
    limit, so the CPU stop still reports in-band rather than through a kill."""
    backend = _backend(project_paths, timeout_seconds=600)

    bounds = backend._call_timeout(20)

    assert backend._resource_flags(bounds.seconds) == ["-T", "20,0,0,0"]
    assert backend._wall_timeout(bounds.seconds) == 20 + _WALL_TIMEOUT_BUFFER_S


@pytest.mark.asyncio
async def test_the_clamp_notice_rides_the_result(project_paths, monkeypatch) -> None:
    backend = _backend(project_paths, timeout_seconds=60)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return _FakeProcess(stdout=_maple_capture_stdout(result="ok"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("1+1", timeout=300)

    assert result.success is True
    assert result.notes and "system ceiling" in result.notes[0]
    # A clamp says nothing about the mathematics, so it must not raise the
    # warning-class headline a kernel message does.
    assert result.warnings == []


@pytest.mark.asyncio
async def test_a_timeout_keeps_what_the_kernel_had_written(
    project_paths, monkeypatch
) -> None:
    """The partial record a timed-out run leaves behind (DR-15), on the Maple
    side of the same shared collector."""
    controller = _FakeProcessController()
    backend = MapleKernelBackend(
        project_paths,
        MapleConfig(sandbox_enabled=False, ram_limit_mb=0, timeout_seconds=0),
        process_controller=controller,
    )
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    monkeypatch.setattr(backend, "_wall_timeout", lambda _timeout_s: 0.01)

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return _TimeoutProcess(partial="rows 1..40 reduced\n")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("loop()")

    assert result.success is False
    assert "rows 1..40 reduced" in result.output


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stdout", "output"),
    [
        (
            _maple_capture_stdout(output="partial sums", result="42"),
            "partial sums\n42",
        ),
        (f"partial sums\n{_CAPTURE_START_MARKER}\nresult:NDIz", "partial sums"),
        ("Licence error\nSN=1234\nLicense path: /example/license.dat", "Licence error"),
        (f"partial sums\n{_CAPTURE_START_MARKER[:13]}", "partial sums"),
        (f"debug {_CAPTURE_START_MARKER} in a print\nlast print", f"debug {_CAPTURE_START_MARKER} in a print\nlast print"),
    ],
    ids=["after-the-payload", "inside-the-payload", "licensing-block", "torn-marker", "quoted-marker"],
)
async def test_a_timeout_returns_only_the_stopped_calls_output(
    project_paths, monkeypatch, stdout: str, output: str
) -> None:
    backend = _backend(project_paths, ram_limit_mb=0)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    monkeypatch.setattr(backend, "_wall_timeout", lambda _timeout_s: 0.01)
    monkeypatch.setattr(backend, "process_controller", _FakeProcessController())

    async def fake_spawn(*args, **kwargs):
        return _TimeoutProcess(partial=stdout)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("loop()")

    assert result.error == "cmaple timed out"
    assert result.output == output


@pytest.mark.asyncio
async def test_a_maple_timeout_covers_exit_after_the_pipes_close(project_paths, monkeypatch) -> None:
    captured = _maple_capture_stdout(output="partial sums", result="42")
    program = (
        "import os, sys, time\n"
        "sys.stdin.buffer.read()\n"
        f"os.write(1, {captured.encode()!r})\n"
        "os.close(1)\n"
        "os.close(2)\n"
        "time.sleep(0.7)\n"
    )
    backend = _backend(
        project_paths, operating_mode="script",
        maple_command=[sys.executable, "-c", program], ram_limit_mb=0,
    )
    monkeypatch.setattr(backend, "_wall_timeout", lambda _timeout_s: 0.3)

    result = await backend.evaluate("1+1")

    assert result.error == "cmaple timed out"
    assert result.output == "partial sums\n42"


@pytest.mark.asyncio
async def test_a_completed_maple_capture_keeps_a_quoted_marker(project_paths, monkeypatch) -> None:
    backend = _backend(project_paths)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    printed = f"debug {_CAPTURE_START_MARKER} in a print\nlast print"

    async def fake_spawn(*args, **kwargs):
        return _FakeProcess(stdout=_maple_capture_stdout(output=printed, result="42"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("1+1")

    assert result.success
    assert result.output == f"{printed}\n42"


@pytest.mark.asyncio
async def test_a_result_names_the_kernel_that_produced_it(
    project_paths, monkeypatch
) -> None:
    backend = _backend(project_paths)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return _FakeProcess(stdout=_maple_capture_stdout(result="ok"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("1+1")

    assert result.success is True
    assert result.kernel is not None and result.kernel.startswith("Maple")
    assert result.kernel_route == "cmaple, auto mode"


@pytest.mark.asyncio
async def test_a_non_positive_timeout_is_refused_at_the_boundary(
    project_paths, monkeypatch
) -> None:
    """Same refusal at Maple's boundary: a bound that cannot bound anything is
    an input error, not a run that times out instantly."""
    backend = _backend(project_paths)
    spawned: list[tuple] = []

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        spawned.append(command)
        return _FakeProcess(stdout=_maple_capture_stdout(result="ok"))

    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("1+1", timeout=-1)

    assert result.success is False
    assert (result.error or "").startswith("Invalid timeout:")
    assert spawned == []


class _FailingStore:
    """A store whose one named write raises, as a locked database does."""

    def __init__(self, failing: str) -> None:
        self.failing = failing

    def get_revision(self, _name: str) -> int:
        return 0

    def get_state_value(self, _key: str):
        return None

    def record_compute_timeout(self, _capability_id: str) -> None:
        if self.failing == "record_compute_timeout":
            raise RuntimeError("database is locked")

    def set_state_value(self, *_args, **_kwargs) -> None:
        if self.failing == "set_state_value":
            raise RuntimeError("database is locked")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failing", "failure_kind"),
    [("record_compute_timeout", "timeout_visibility"), ("set_state_value", "license_visibility")],
)
async def test_a_failed_store_write_keeps_the_call_and_is_logged_once(
    project_paths, monkeypatch, failing: str, failure_kind: str
) -> None:
    """Fails where the handler of a failed write raises out of the call it was
    there to keep, and where it logs the row on every call."""
    timing_out = failing == "record_compute_timeout"
    backend = MapleKernelBackend(
        project_paths,
        MapleConfig(sandbox_enabled=False, ram_limit_mb=0, timeout_seconds=0),
        store=_FailingStore(failing),
        process_controller=_FakeProcessController(),
    )
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    if timing_out:
        monkeypatch.setattr(backend, "_wall_timeout", lambda _timeout_s: 0.01)
    processes = [
        _TimeoutProcess() if timing_out else _FakeProcess(stdout=_maple_capture_stdout(result="ok"))
        for _ in range(2)
    ]

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return processes.pop(0)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    results = [await backend.evaluate("1+1") for _ in range(2)]

    if timing_out:
        assert [result.error for result in results] == ["cmaple timed out"] * 2
    else:
        assert [(result.success, result.output) for result in results] == [(True, "ok")] * 2
    rows = [
        row
        for row in read_log_records(project_paths)
        if row["context"].get("failure_kind") == failure_kind
    ]
    assert len(rows) == 1
    assert rows[0]["level"] == "warning"
    assert rows[0]["event"] == "capability_execution_failed"


class _ExplodingStream:
    """A child pipe that fails mid-read the way a reset connection does."""

    def __init__(self, exception: BaseException) -> None:
        self._exception = exception

    async def read(self, _size: int = -1) -> bytes:
        await asyncio.sleep(0)
        raise self._exception


class _ExplodingProcess(_FakeProcess):
    """A child whose stdout drain dies for a reason that is not the timeout."""

    def __init__(self, exception: BaseException) -> None:
        super().__init__(stdout="", stderr="", returncode=None)  # type: ignore[arg-type]
        self.stdout = _ExplodingStream(exception)


@pytest.mark.asyncio
async def test_a_drain_that_fails_for_any_other_reason_still_stops_the_childs_tree(
    project_paths, monkeypatch
) -> None:
    """The Maple side of the same cleanup: a drain that died for a reason other
    than the bound firing must not leave a live kernel behind it."""
    controller = _FakeProcessController()
    backend = MapleKernelBackend(
        project_paths,
        MapleConfig(sandbox_enabled=False, ram_limit_mb=0, timeout_seconds=0),
        process_controller=controller,
    )
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    boom = ConnectionResetError("peer reset the pipe")
    process = _ExplodingProcess(boom)

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    with pytest.raises(ConnectionResetError) as caught:
        await backend.evaluate("1+1")

    assert caught.value is boom
    assert controller.terminated == [(1234, 0.5)]  # the tree stop ran
    # and was the whole stop: the process's own kill() would collect the child
    # ahead of the event loop.
    assert not process.killed


@pytest.mark.asyncio
async def test_a_stopped_process_with_no_id_is_killed_by_its_own_kill(
    project_paths, monkeypatch
) -> None:
    """Fails where a process with no id, which no tree stop can reach, is left
    running."""
    controller = _FakeProcessController()
    backend = MapleKernelBackend(
        project_paths,
        MapleConfig(sandbox_enabled=False, ram_limit_mb=0, timeout_seconds=0),
        process_controller=controller,
    )
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    monkeypatch.setattr(backend, "_wall_timeout", lambda _timeout_s: 0.01)
    process = _TimeoutProcess()
    process.pid = None  # type: ignore[assignment]

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("loop()")

    assert "timed out" in (result.error or "")
    assert controller.terminated == []
    assert process.killed is True
