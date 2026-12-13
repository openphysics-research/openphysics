from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from openphysics.capabilities.base import (
    CapabilityRegistry,
    ComputeResult,
    StreamCollector,
    TrustedLibrary,
    screen_availability,
)
from openphysics.capabilities.mathematica import (
    _CAPTURE_END_MARKER,
    _CAPTURE_EVENT_MARKER,
    _CAPTURE_START_MARKER,
    _EVALUATE_PROGRAM_PREFIX,
    _LICENSE_VERDICT_TTL_S,
    _SANDBOX_BLOCK_MARKER,
    _POOL_EARLY_EXIT_LIMIT,
    _POOL_EXPIRED_MESSAGE,
    _POOL_EXPIRY_GRACE_S,
    KernelPoolConfig,
    LicenseVerdict,
    MathematicaCapability,
    MathematicaConfig,
    WolframScriptBackend,
    _is_noisy_warning,
    _normalize_wolfram_output,
    _as_sentence,
    _redact_license_identifiers,
    _ResolvedWolframRoute,
    _install_route_for_tests,
    _signal_from_returncode,
    _signal_name,
)
from openphysics.capabilities.mathematica_paths import (
    discover_wolfram_kernel_candidates,
)
from openphysics.formatting._style import compact_compute_result, compute_text
from openphysics.logging import read_log_records
from openphysics.oscompat import (
    MemoryWatchResult,
    MemoryWatchState,
    detect_platform_profile,
)
from openphysics.project import DEFAULT_CONFIG, ProjectPaths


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
        # A pooled kernel reads its payload file and exits once the call starts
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


class _FakeProcess:
    def __init__(
        self,
        *,
        stdout: str = "42\n",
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
        self.stdout = _FakeStream([self._stdout], hang=hang)
        self.stderr = _FakeStream([self._stderr], hang=hang)

    async def wait(self) -> int | None:
        await asyncio.sleep(0)
        return self.returncode

    async def communicate(self) -> tuple[bytes, bytes]:
        await asyncio.sleep(0)
        return self._stdout, self._stderr

    def kill(self) -> None:
        self.killed = True


class _TimeoutProcess(_FakeProcess):
    """A child that emits ``partial`` and then never finishes."""

    def __init__(self, partial: str = "") -> None:
        super().__init__(stdout=partial, stderr="", returncode=None, hang=True)  # type: ignore[arg-type]
        self.communicate_calls = 0

    async def communicate(self) -> tuple[bytes, bytes]:
        self.communicate_calls += 1
        return b"", b""


class _FakeProcessController:
    def __init__(
        self, result: MemoryWatchResult | None = None, *, peak_bytes: int = 0
    ) -> None:
        self.result = result
        self.peak_bytes = peak_bytes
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
        if state is not None and self.peak_bytes > state.peak_bytes:
            state.peak_bytes = self.peak_bytes
        if state is not None and self.result is not None and self.result.exceeded:
            state.verdict = self.result
        return self.result or MemoryWatchResult(
            exceeded=False,
            limit_bytes=limit_bytes,
            observed_bytes=0,
        )

    def terminate_tree(self, pid: int, grace_seconds: float = 0.5) -> None:
        self.terminated.append((pid, grace_seconds))


def _encode(value: str) -> str:
    return base64.b64encode(value.encode("utf-8")).decode("ascii")


def _capture_stream(*, output: str = "", warnings: str = "", **payload: str) -> str:
    """What the capture wrapper writes: a print event for each line of
    ``output``, a message event for each line of ``warnings``, then the end
    payload with ``payload``'s keys."""
    lines = [f"{_CAPTURE_EVENT_MARKER}p:{_encode(line)}" for line in output.splitlines()]
    lines += [f"{_CAPTURE_EVENT_MARKER}m:{_encode(line)}" for line in warnings.splitlines()]
    lines.append(_CAPTURE_START_MARKER)
    lines += [f"{key}:{_encode(value)}" for key, value in payload.items()]
    lines.append(_CAPTURE_END_MARKER)
    return "\n".join(lines) + "\n"


def _capture_stdout(*, output: str = "", result: str = "", warnings: str = "") -> str:
    return _capture_stream(output=output, warnings=warnings, result=result)


def _program_of(command) -> str | None:
    """The program a spawn hands the launcher: the argument after ``-code``,
    or the text of the file after ``-file``, which is there while the call
    runs. Read inside the stand-in's spawn."""
    args = list(command)
    if "-file" in args:
        return Path(args[args.index("-file") + 1]).read_text(encoding="utf-8")
    if "-code" in args:
        return args[args.index("-code") + 1]
    return None


def _make_library_tree(tmp_path: Path) -> Path:
    trusted_root = tmp_path / "trusted"
    scalar = trusted_root / "ScalarPkg" / "Kernel"
    nested = trusted_root / "Collection" / "NestedPkg" / "Kernel"
    scalar.mkdir(parents=True)
    nested.mkdir(parents=True)
    (scalar / "init.m").write_text(
        '$ScalarPkgPath = "unset";\nScalarValue[x_] := x^2;\n',
        encoding="utf-8",
    )
    (nested / "init.m").write_text(
        "NestedValue[x_] := x + 1;\n",
        encoding="utf-8",
    )
    return trusted_root


@pytest.mark.asyncio
async def test_registry_exposes_enabled_capability_and_readiness(
    project_paths, monkeypatch
) -> None:
    capability = MathematicaCapability(
        project_paths,
        MathematicaConfig(
            enabled=True, trusted_library_dirs=[], restricted_symbols=["Run"]
        ),
    )
    monkeypatch.setattr(
        capability.backend,
        "_selected_route",
        lambda: SimpleNamespace(
            command=("/usr/bin/wolframscript",),
            identity=_route_identity(),
            fallback_used=False,
        ),
    )

    registry = CapabilityRegistry()
    registry.register(capability)

    assert registry.get("mathematica") is capability
    assert registry.enabled() == [capability]
    checks = registry.readiness_checks()
    assert [check.id for check in checks] == [
        "capability_mathematica_executable",
        "capability_mathematica_kernel",
        "capability_mathematica_libraries",
        "capability_mathematica_sandbox",
    ]
    assert all(check.status == "ready" for check in checks)


@pytest.mark.asyncio
async def test_evaluate_builds_tex_capture_wrapper_and_library_preload(
    project_paths,
    monkeypatch,
    tmp_path: Path,
) -> None:
    trusted_root = _make_library_tree(tmp_path)
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=["Run", "Import"],
            trusted_library_dirs=[str(trusted_root)],
            ram_limit_mb=0,
        ),
    )
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")

    recorded: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        recorded["command"] = command
        recorded["program"] = _program_of(command)
        recorded["stdin"] = stdin
        recorded["stdout"] = stdout
        recorded["stderr"] = stderr
        return _FakeProcess(stdout=_capture_stdout(result="x^2 + 2 x + 1"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate(
        "Expand[(x + 1)^2]",
        output_form="tex",
        libraries=["ScalarPkg`"],
    )

    command = recorded["command"]
    assert isinstance(command, tuple)
    assert command[:2] == ("/usr/bin/wolframscript", "-file")
    assert recorded["stdin"] is asyncio.subprocess.DEVNULL
    wrapped = recorded["program"]
    # Run is an unconditional-block symbol → a Block Throw binding.
    assert "Run = Function" in wrapped
    # Import is a guarded-read symbol → an InheritedBlock + prepended DownValue guard,
    # NOT a Block rebinding, and NOT the old self-recursive System`Import[##] shape.
    assert re.search(r"Internal`InheritedBlock\[\{[^}]*\bImport\b", wrapped)
    assert "PrependTo[DownValues[Import]" in wrapped
    assert "codexReadDeniedQ[codexFirst]" in wrapped
    assert "Import = Function" not in wrapped
    assert "System`Import" not in wrapped
    assert 'Needs["ScalarPkg`"]' in wrapped
    assert "$ScalarPkgPath" in wrapped
    assert "OpenPhysicsCapture`codexTeX[First[OpenPhysicsCapture`codexValues]]" in wrapped
    assert result.output == "x^2 + 2 x + 1"
    assert result.output_form == "tex"
    assert result.libraries[0].context == "ScalarPkg`"
    assert result.success is True


@pytest.mark.asyncio
async def test_evaluate_plain_output_uses_inputform(project_paths, monkeypatch) -> None:
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=False,
            restricted_symbols=[],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")

    recorded: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        recorded["program"] = _program_of(command)
        return _FakeProcess(stdout=_capture_stdout(result="x^2 + 2*x + 1"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("Expand[(x + 1)^2]", output_form="plain")

    assert "ToString[First[OpenPhysicsCapture`codexValues], InputForm]" in str(
        recorded["program"]
    )
    assert result.output == "x^2 + 2*x + 1"
    assert result.output_form == "plain"


@pytest.mark.asyncio
async def test_run_script_resolves_relative_project_path_uses_wrapper_and_cleans_it(
    project_paths,
    monkeypatch,
) -> None:
    # Script location is user-owned; the resolution
    # contract is what the test exercises (project-relative → absolute).
    source_script = project_paths.root / "scripts" / "input.wl"
    source_script.parent.mkdir(parents=True, exist_ok=True)
    source_script.write_text('Print["from-script"];\n', encoding="utf-8")
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=["Run"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")

    recorded: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        recorded["command"] = command
        scratch_path = Path(command[2])
        recorded["scratch_exists_during_run"] = scratch_path.exists()
        recorded["scratch_text"] = scratch_path.read_text(encoding="utf-8")
        return _FakeProcess(stdout=_capture_stdout(output="from-script"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.run_script("scripts/input.wl")

    command = recorded["command"]
    assert isinstance(command, tuple)
    assert command[:2] == ("/usr/bin/wolframscript", "-file")
    scratch_path = Path(command[2])
    assert recorded["scratch_exists_during_run"] is True
    assert f'Get["{source_script.resolve()}"]' in str(recorded["scratch_text"])
    assert "Run = Function" in str(recorded["scratch_text"])
    assert not scratch_path.exists()
    assert result.output == "from-script"
    assert result.source_kind == "script"
    assert result.source_path == str(source_script.resolve())


@pytest.mark.asyncio
async def test_run_script_applies_requested_output_form_to_final_result(
    project_paths,
    monkeypatch,
) -> None:
    source_script = project_paths.root / "scripts" / "tex_input.wl"
    source_script.parent.mkdir(parents=True, exist_ok=True)
    source_script.write_text("Expand[(x + 1)^2]\n", encoding="utf-8")
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=["Run"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")

    recorded: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        recorded["command"] = command
        scratch_path = Path(command[2])
        recorded["scratch_text"] = scratch_path.read_text(encoding="utf-8")
        return _FakeProcess(
            stdout=_capture_stdout(output="from-script", result="x^2 + 2 x + 1")
        )

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.run_script("scripts/tex_input.wl", output_form="tex")

    assert "OpenPhysicsCapture`codexTeX[OpenPhysicsCapture`codexResult]" in str(recorded["scratch_text"])
    assert result.output_form == "tex"
    assert result.output == "from-script\nx^2 + 2 x + 1"


@pytest.mark.asyncio
async def test_run_script_rejects_missing_file_and_wrong_extension(
    project_paths,
) -> None:
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=["Run"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )

    missing = await backend.run_script("missing.wl")
    assert missing.success is False
    assert "Script not found" in (missing.error or "")

    bad = project_paths.root / "notes.txt"
    bad.write_text("not wolfram", encoding="utf-8")
    invalid = await backend.run_script("notes.txt")
    assert invalid.success is False
    assert ".wl or .m" in (invalid.error or "")


def test_default_sandbox_symbols_cover_documented_file_network_and_process_operations(
    project_paths,
) -> None:
    config = MathematicaConfig.from_project(project_paths)
    restricted = set(config.restricted_symbols or [])

    assert {
        "Run",
        "RunProcess",
        "StartProcess",
        "SystemOpen",
        "Import",
        "OpenRead",
        "OpenWrite",
        "OpenAppend",
        "Export",
        "Put",
        "PutAppend",
        "CreateFile",
        "CreateDirectory",
        "DeleteFile",
        "RenameFile",
        "CopyFile",
        "CopyDirectory",
        "DeleteDirectory",
        "Encode",
        "Save",
        "DumpSave",
        "WriteString",
        "Write",
        "WriteLine",
        "BinaryWrite",
        "OpenTemporary",
        "ReadString",
        "ReadList",
        "Read",
        "BinaryRead",
        "BinaryReadList",
        "FindList",
        "FilePrint",
        "URLRead",
        "URLFetch",
        "URLExecute",
        "URLDownload",
        "URLSave",
        "CloudGet",
        "CloudPut",
        "CloudImport",
        "CloudExport",
        "SendMail",
        "SocketConnect",
    } <= restricted


_METADATA_ORACLES = {
    "Environment",
    "GetEnvironment",
    "SystemInformation",
    "FileByteCount",
    "FileDate",
}


def test_the_default_list_holds_no_metadata_oracle_and_still_holds_run_through(
    project_paths,
) -> None:
    """The host queries and the two file-metadata probes are called by
    Wolfram's own code (an `Export` to PNG reaches `Environment`), so they are
    refused in the source and never rebound: the default list does not name
    them. The external-program pipe beside them stays an unconditional block."""
    config = MathematicaConfig.from_project(project_paths)
    restricted = set(config.restricted_symbols or [])
    default = set(DEFAULT_CONFIG["capabilities"]["mathematica"]["restricted_symbols"])

    assert _METADATA_ORACLES & restricted == set()
    assert _METADATA_ORACLES & default == set()
    assert "RunThrough" in restricted


def test_import_internals_are_excluded_from_the_blocklist(project_paths) -> None:
    """The pre-scan-only class: the four file probes and the five metadata
    oracles stay OUT of the default list.

    `Import` is a guarded read this sandbox permits on a trusted root, and it
    calls the four file probes internally — so rebinding any of them makes the
    *allowed* read throw the sandbox tag instead of returning content
    (live-kernel verified; the trusted-root guard does not help, because
    `Import` reaches them on its own internal paths, which are under no trusted
    root). Wolfram's exports and solvers reach the five oracles the same way.
    The class is refused at the pre-scan instead — see
    `test_import_internals_are_refused_by_the_prescan_in_every_mode`."""
    from openphysics.capabilities.mathematica import _PRESCAN_ONLY_SYMBOLS

    config = MathematicaConfig.from_project(project_paths)
    restricted = set(config.restricted_symbols or [])

    assert _PRESCAN_ONLY_SYMBOLS == {
        "FileNames",
        "FileType",
        "DirectoryQ",
        "FileExistsQ",
        *_METADATA_ORACLES,
    }
    assert len(_PRESCAN_ONLY_SYMBOLS) == 9
    assert _PRESCAN_ONLY_SYMBOLS & restricted == set()


def _mode_backend(
    project_paths, operating_mode: str, restricted_symbols: list[str]
) -> WolframScriptBackend:
    """A sandboxed backend in ``operating_mode``, built with the mode's own
    setting (a launcher path for ``binary``, a routing command for
    ``script``), so that the mode is the one in force."""
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            operating_mode=operating_mode,
            wolframscript_path=(
                "/opt/wolfram/wolframscript" if operating_mode == "binary" else None
            ),
            wolframscript_command=(
                ["/opt/wolfram/route"] if operating_mode == "script" else None
            ),
            restricted_symbols=restricted_symbols,
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    assert backend.config.effective_mode() == (operating_mode, None)
    return backend


@pytest.mark.parametrize("operating_mode", ["auto", "script", "binary"])
@pytest.mark.parametrize(
    "symbol", ["FileNames", "FileType", "DirectoryQ", "FileExistsQ"]
)
def test_import_internals_are_refused_by_the_prescan_in_every_mode(
    project_paths, operating_mode: str, symbol: str
) -> None:
    """The pre-scan-only class is refused wherever the sandbox runs.

    The guarded reads are deferred to the in-kernel guard where that guard is
    verifiable, and these four have no such counterpart: they are deliberately
    never rebound, so there is nothing to defer to. Folding them into the
    deferral branch would silently disable the control in auto and binary mode.
    """
    backend = _mode_backend(project_paths, operating_mode, ["Run", "Import"])

    assert backend._prescan(f'{symbol}["/etc"]', True) == symbol


@pytest.mark.parametrize("operating_mode", ["auto", "script", "binary"])
@pytest.mark.parametrize(
    ("expression", "symbol"),
    [
        ('Environment["HOME"]', "Environment"),
        ("GetEnvironment[]", "GetEnvironment"),
        ("SystemInformation[]", "SystemInformation"),
        ('FileByteCount["/etc/hostname"]', "FileByteCount"),
        ('FileDate["/etc/hostname"]', "FileDate"),
    ],
)
def test_the_metadata_oracles_are_refused_by_the_prescan_in_every_mode(
    project_paths, operating_mode: str, expression: str, symbol: str
) -> None:
    """The five are members of the pre-scan-only class: refused in the source
    whatever `restricted_symbols` lists, since the kernel never rebinds them."""
    backend = _mode_backend(project_paths, operating_mode, ["Run", "Import"])

    assert backend._prescan(expression, True) == symbol


@pytest.mark.parametrize("operating_mode", ["auto", "binary", "script"])
@pytest.mark.parametrize("lists_the_class", [False, True], ids=["unlisted", "listed"])
@pytest.mark.parametrize(
    "symbol",
    [
        "FileNames",
        "FileType",
        "DirectoryQ",
        "FileExistsQ",
        "Environment",
        "GetEnvironment",
        "SystemInformation",
        "FileByteCount",
        "FileDate",
    ],
)
def test_a_symbol_of_the_class_in_a_string_counts_in_script_mode_alone(
    project_paths, operating_mode: str, lists_the_class: bool, symbol: str
) -> None:
    """Each of the nine is refused in the source in every mode. Inside a string
    it counts only where the in-kernel guard does not run, and a configuration
    that still lists the class changes neither verdict."""
    from openphysics.capabilities.mathematica import _PRESCAN_ONLY_SYMBOLS

    restricted = ["Run", *sorted(_PRESCAN_ONLY_SYMBOLS)] if lists_the_class else ["Run"]
    backend = _mode_backend(project_paths, operating_mode, restricted)

    assert backend._prescan(f'{symbol}["x"]', True) == symbol
    in_a_string = backend._prescan(f'Print["Tracing out the {symbol}"]', True)
    assert in_a_string == (symbol if operating_mode == "script" else None)


def _rebinds(code: str, symbol: str) -> bool:
    """Whether ``code`` rebinds ``symbol`` in either in-kernel shape: a `Block`
    binding, a prepended `DownValue`, or a place in the `InheritedBlock` list.
    (The write predicate calls `FileNames`, a class symbol, without rebinding
    it.)"""
    blocks = re.findall(r"Internal`InheritedBlock\[\{([^}]*)\}", code)
    return (
        re.search(rf"(?<![A-Za-z0-9$`]){symbol} = Function\[", code) is not None
        or f"DownValues[{symbol}]" in code
        or any(symbol in block.split(", ") for block in blocks)
    )


def test_sandbox_wrap_binds_no_symbol_of_the_class_whatever_the_list_names(
    project_paths,
) -> None:
    """A project whose configuration still lists a metadata oracle is served as
    every other: the wrap works on the list less the class."""
    from openphysics.capabilities.mathematica import _PRESCAN_ONLY_SYMBOLS

    def wrap(restricted: list[str]) -> str:
        return WolframScriptBackend(
            project_paths,
            MathematicaConfig(
                enabled=True,
                sandbox_enabled=True,
                restricted_symbols=restricted,
                trusted_library_dirs=[],
                ram_limit_mb=0,
            ),
        )._sandbox_wrap("myExpr")

    wrapped = wrap(["Run", "Import", "DeleteFile", "Environment", *sorted(_PRESCAN_ONLY_SYMBOLS)])

    assert not _rebinds(wrapped, "Environment")
    for symbol in sorted(_PRESCAN_ONLY_SYMBOLS):
        assert not _rebinds(wrapped, symbol), symbol
    assert 'Run = Function[Null, Throw["Run"' in wrapped
    guarded = wrap(sorted(_METADATA_ORACLES))
    assert all(not _rebinds(guarded, symbol) for symbol in _METADATA_ORACLES)
    assert "DownValues[CreateTemporary]" in guarded


@pytest.mark.parametrize("entry", ["System`Environment", " FileDate ", "System`FileNames"])
def test_a_listed_symbol_of_the_class_is_known_by_its_name_without_its_context(
    project_paths, entry: str
) -> None:
    wrapped = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=["Run", entry],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )._sandbox_wrap("myExpr")

    assert entry.strip() not in wrapped
    assert 'Run = Function[Null, Throw["Run"' in wrapped


@pytest.mark.parametrize("route", ["inline", "script"])
def test_no_symbol_of_the_class_is_rebound_in_the_program_the_kernel_runs(
    project_paths, route: str
) -> None:
    """The whole program a call sends, not only the wrap: no rebinding of a
    class symbol reaches the kernel by any route, whatever the list names."""
    from openphysics.capabilities.mathematica import _PRESCAN_ONLY_SYMBOLS

    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=[
                *DEFAULT_CONFIG["capabilities"]["mathematica"]["restricted_symbols"],
                *sorted(_PRESCAN_ONLY_SYMBOLS),
            ],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    if route == "inline":
        code, error = backend._build_inline_capture_code(
            expression="1 + 1", output_form="plain", sandboxed=True, libraries=[]
        )
    else:
        script = project_paths.root / "calculations" / "s.wl"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("1 + 1\n", encoding="utf-8")
        code, error = backend._build_script_capture_code(
            script, sandboxed=True, output_form="plain", script_text="1 + 1\n"
        )

    assert error is None
    assert 'Run = Function[Null, Throw["Run"' in code
    for symbol in _METADATA_ORACLES:
        assert not _rebinds(code, symbol), symbol
    for symbol in sorted(_PRESCAN_ONLY_SYMBOLS):
        assert not _rebinds(code, symbol), symbol


def test_the_prescan_only_symbols_are_never_rebound_in_kernel(project_paths) -> None:
    """They stay out of both in-kernel guard shapes, which is the whole point:
    `Import` must keep reaching them on its internal paths."""
    from openphysics.capabilities.mathematica import (
        _GUARDED_READ_SYMBOLS,
        _PRESCAN_ONLY_SYMBOLS,
    )

    assert _PRESCAN_ONLY_SYMBOLS & _GUARDED_READ_SYMBOLS == set()

    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=["Run", "Import", "OpenRead"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    wrapped = backend._sandbox_wrap("myExpr")

    for symbol in sorted(_PRESCAN_ONLY_SYMBOLS):
        assert not _rebinds(wrapped, symbol)


def test_the_installation_directory_is_an_implicit_trusted_read_root(
    project_paths, tmp_path: Path
) -> None:
    """It is spliced as the bare WL token, not a path this host resolved.

    The installation path belongs to the kernel that runs the code, so the
    guard reads it there at install time; resolving it here would pin a second
    source of truth. Configured roots keep going in as string literals.
    """
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=["Import"],
            trusted_library_dirs=[str(tmp_path)],
            ram_limit_mb=0,
        ),
    )
    wrapped = backend._sandbox_wrap("myExpr")

    assert "{$InstallationDirectory, " in wrapped
    assert '"$InstallationDirectory"' not in wrapped
    assert f'"{tmp_path}"' in wrapped


def test_the_installation_root_stands_alone_without_configured_dirs(
    project_paths,
) -> None:
    """With no `trusted_library_dirs`, the guard's read roots are the installation
    and base directories and the project working trees — nothing configured,
    nothing else (not `$UserBaseDirectory`)."""
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=["Import"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    wrapped = backend._sandbox_wrap("myExpr")
    working_trees = ", ".join(
        f'"{tree}"' for tree in backend._working_tree_roots()
    )

    assert f"{{$InstallationDirectory, $BaseDirectory, {working_trees}}}" in wrapped


def test_the_metadata_oracles_and_run_through_are_not_guarded_reads() -> None:
    """The guard's deny predicate passes a non-path first argument through, which
    is safe only because a readable stream comes solely from a guarded `OpenRead`
    and a process stream solely from the unconditional-block set. Putting a
    metadata symbol in the guarded family would widen that predicate's surface
    for no gain, since none of them has a trusted-root use."""
    from openphysics.capabilities.mathematica import _GUARDED_READ_SYMBOLS

    added = {
        "FileByteCount",
        "FileDate",
        "Environment",
        "GetEnvironment",
        "SystemInformation",
        "RunThrough",
    }
    assert added & _GUARDED_READ_SYMBOLS == set()
    # The contingency the expansion must preserve: the process-stream sources
    # stay unconditionally blocked.
    assert {"Run", "RunProcess", "StartProcess"} & _GUARDED_READ_SYMBOLS == set()


@pytest.mark.asyncio
async def test_prescan_blocks_a_metadata_oracle_before_launch(
    project_paths, monkeypatch
) -> None:
    """`SystemInformation` never reaches a kernel: it is not a guarded read, so
    the pre-scan refuses it outright rather than deferring to the in-kernel
    guard."""
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=list(
                DEFAULT_CONFIG["capabilities"]["mathematica"]["restricted_symbols"]
            ),
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")

    spawned = {"called": False}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        spawned["called"] = True
        return _FakeProcess(stdout=_capture_stdout(result="ok"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("SystemInformation[]", output_form="plain")

    assert result.success is False
    assert "pre-scan" in (result.error or "")
    assert "SystemInformation" in (result.error or "")
    assert spawned["called"] is False


@pytest.mark.asyncio
async def test_prescan_blocks_restricted_token_before_launch(
    project_paths, monkeypatch
) -> None:
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=["Run", "Export"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")

    spawned = {"called": False}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        spawned["called"] = True
        return _FakeProcess(stdout=_capture_stdout(result="ok"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate('Run["rm -rf /tmp/x"]')
    assert result.success is False
    assert "pre-scan" in (result.error or "")
    assert "Run" in (result.error or "")
    assert spawned["called"] is False  # blocked before wolframscript was ever launched


@pytest.mark.asyncio
async def test_prescan_matches_whole_wl_identifier_including_context(
    project_paths, monkeypatch
) -> None:
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=["Run"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return _FakeProcess(stdout=_capture_stdout(result="ok"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    # "Runner" embeds "Run" in a longer identifier — must NOT trip.
    assert (await backend.evaluate("Runner")).success is True
    # Context-qualified "System`Run" is still the Run symbol — it MUST trip (WL
    # identifiers exclude the backtick context mark from the boundary).
    blocked = await backend.evaluate('System`Run["ls"]')
    assert blocked.success is False
    assert "pre-scan" in (blocked.error or "")


@pytest.mark.asyncio
async def test_prescan_inactive_when_sandbox_off(project_paths, monkeypatch) -> None:
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=False,
            restricted_symbols=["Run"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")

    spawned = {"called": False}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        spawned["called"] = True
        return _FakeProcess(stdout=_capture_stdout(result="ok"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate('Run["echo hi"]')
    assert result.success is True
    assert spawned["called"] is True  # pre-scan inactive → reached the kernel


@pytest.mark.asyncio
async def test_prescan_defers_guarded_read_to_kernel_in_auto_mode(
    project_paths, monkeypatch
) -> None:
    """A guarded-read symbol (OpenRead/Import/…) is not pre-scan-blocked in auto mode:
    the in-kernel trusted-root guard decides, so the call must reach the kernel."""
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            operating_mode="auto",
            restricted_symbols=["Run", "OpenRead"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")

    spawned = {"called": False}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        spawned["called"] = True
        return _FakeProcess(stdout=_capture_stdout(result="ok"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate('OpenRead["/some/path"]')
    assert result.success is True
    assert (
        spawned["called"] is True
    )  # deferred to the in-kernel guard, not pre-scan-blocked

    # A non-guarded symbol is still hard-blocked before launch.
    spawned["called"] = False
    blocked = await backend.evaluate('Run["echo hi"]')
    assert blocked.success is False
    assert "pre-scan" in (blocked.error or "")
    assert spawned["called"] is False


@pytest.mark.asyncio
async def test_prescan_hard_blocks_guarded_read_in_script_mode(
    project_paths, monkeypatch
) -> None:
    """In script mode the in-kernel guard's enforcement is delegated to the routing
    command, so the pre-scan stays the sole verifiable host gate and hard-blocks the
    guarded-read symbols too — no kernel launch."""
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            operating_mode="script",
            wolframscript_command=["/usr/bin/wolframscript"],
            restricted_symbols=["OpenRead"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")

    spawned = {"called": False}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        spawned["called"] = True
        return _FakeProcess(stdout=_capture_stdout(result="ok"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate('OpenRead["/some/path"]')
    assert result.success is False
    assert "pre-scan" in (result.error or "")
    assert "OpenRead" in (result.error or "")
    assert spawned["called"] is False  # sole host gate blocked before launch


@pytest.mark.asyncio
async def test_prescan_blocks_new_network_symbol_before_launch(
    project_paths, monkeypatch
) -> None:
    """A newly-restricted network/cloud egress symbol is hard-blocked (not guarded)."""
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            operating_mode="auto",
            restricted_symbols=["URLDownload"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")

    spawned = {"called": False}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        spawned["called"] = True
        return _FakeProcess(stdout=_capture_stdout(result="ok"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate('URLDownload["http://example.test/x"]')
    assert result.success is False
    assert "pre-scan" in (result.error or "")
    assert spawned["called"] is False


def test_sandbox_wrap_uses_inherited_block_not_self_recursive_shape(
    project_paths,
) -> None:
    """Regression guard: the guarded-read shape must be InheritedBlock + prepended
    DownValue, never the old Block[{sym = …System`sym[##]…}] shape that recursed."""
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=["Run", "OpenRead", "Import"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    wrapped = backend._sandbox_wrap("myExpr")
    # Guarded reads via InheritedBlock + guarded DownValue.
    assert re.search(r"Internal`InheritedBlock\[\{[^}]*\bImport\b[^}]*\bOpenRead\b", wrapped)
    assert "PrependTo[DownValues[OpenRead]" in wrapped
    assert "codexReadDeniedQ[codexFirst]" in wrapped
    # The deny predicate is a With-inlined closure, NOT a redefinable global helper
    # (`codexReadDenied[Q] := ...` / `codexDenyReadQ` / `codexTrustedReadPathQ`),
    # so agent code cannot neutralize it before invoking a guarded read.
    assert "With[{codexReadDeniedQ = " in wrapped
    assert "codexReadDeniedQ :=" not in wrapped
    assert "codexReadDeniedQ[a_] :=" not in wrapped
    assert "codexDenyReadQ" not in wrapped
    assert "codexTrustedReadPathQ" not in wrapped
    assert "codexReadPathSpec" not in wrapped
    # The symlink fix: AbsoluteFileName, never ExpandFileName.
    assert "AbsoluteFileName" in wrapped
    assert "ExpandFileName" not in backend._sandbox_read_deny_predicate()
    # No self-recursive shape for any guarded read.
    assert "System`OpenRead" not in wrapped
    assert "System`Import" not in wrapped
    # Run stays an unconditional Block Throw binding.
    assert 'Run = Function[Null, Throw["Run"' in wrapped


def test_the_read_guard_checks_the_file_the_kernel_would_find(project_paths) -> None:
    """A reader given a name its working directory does not hold looks along
    ``$Path``. The guard asks ``FindFile`` for that file and checks it against
    the roots, and refuses a name nothing resolves."""
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=["Run", "Import", "Export"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    predicate = backend._sandbox_read_deny_predicate()

    resolved = "codexResolved = Quiet[Check[AbsoluteFileName[codexSpec], $Failed]];"
    found = "codexResolved = Quiet[Check[AbsoluteFileName[FindFile[codexSpec]], $Failed]]"
    refused = "If[!StringQ[codexResolved], Return[True]];"
    assert predicate.index(resolved) < predicate.index(found) < predicate.index(refused)


def test_the_users_paclet_directory_is_a_read_root_and_no_write_root(
    project_paths,
) -> None:
    """The kernel's exporters read the data files of paclets installed under the
    user base. That directory is captured before the guards are installed, it
    joins the read roots, and the write roots stay the working trees and the
    kernel's temporary directory."""
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=["Run", "Import", "Export"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    wrapped = backend._sandbox_wrap("myExpr")

    captured = wrapped.index(
        "codexPacletRoots = Quiet[Check[With[{p = AbsoluteFileName[$UserBasePacletsDirectory]}, "
        "If[StringQ[p], {p}, {}]], {}]]"
    )
    assert captured < wrapped.index("Internal`InheritedBlock[")
    assert wrapped.count("codexPacletRoots") == 2  # the capture, and the read roots
    assert re.search(
        r"!AnyTrue\[Join\[\{[^}]*\}, codexPacletRoots, codexTempRoots\]",
        backend._sandbox_read_deny_predicate(),
    )
    assert re.search(
        r"codexWriteDeniedQ = Function\[a, codexDeny\[a, Join\[\{[^}]*\}, codexTempRoots\]\]\]",
        wrapped,
    )


def test_the_front_end_allowlist_takes_either_name_of_the_front_end() -> None:
    """An installation names its front end ``Mathematica`` or ``WolframNB``.
    The allowlist is built from the first of the two the installation holds,
    in the directories each operating system keeps it in."""
    from openphysics.capabilities.mathematica import _FRONT_END_COMMANDS

    assert '{"Mathematica", "WolframNB"}' in _FRONT_END_COMMANDS
    assert '{"SystemFiles","FrontEnd","Binaries",$SystemID,name}' in _FRONT_END_COMMANDS
    assert '{{"Executables",name},{"Executables",ToLowerCase[name]}}' in _FRONT_END_COMMANDS
    assert '"MacOSX", {{"MacOS",name}, {}}' in _FRONT_END_COMMANDS
    assert '"Windows", {{name <> ".exe"}, {}}' in _FRONT_END_COMMANDS
    # Only a regular file of the installation that is no link is accepted.
    assert (
        "FileType[First[#]] === File && Quiet[AbsoluteFileName[First[#]]] === First[#] &"
        in _FRONT_END_COMMANDS
    )


@pytest.mark.asyncio
async def test_trusted_library_discovery_returns_structured_records_and_collections(
    project_paths,
    tmp_path: Path,
) -> None:
    trusted_root = _make_library_tree(tmp_path)
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            trusted_library_dirs=[str(trusted_root)],
            restricted_symbols=["Run"],
            ram_limit_mb=0,
        ),
    )

    libraries = await backend.list_libraries()
    cached = await backend.list_libraries()

    assert [library.name for library in libraries] == ["Collection", "ScalarPkg"]
    assert libraries == cached
    collection = libraries[0]
    scalar = libraries[1]
    assert collection.kind == "collection"
    assert collection.context == "Collection`"
    assert collection.children[0].context == "Collection`NestedPkg`"
    assert collection.children[0].entrypoint == "Kernel/init.m"
    assert collection.children[0].load_hint == 'Needs["Collection`NestedPkg`"]'
    assert scalar.kind == "library"
    assert scalar.context == "ScalarPkg`"
    assert scalar.entrypoint == "Kernel/init.m"
    assert scalar.bootstrap_var == "$ScalarPkgPath"
    assert "$ScalarPkgPath = " in (scalar.load_hint or "")


@pytest.mark.asyncio
async def test_evaluate_rejects_unknown_or_collection_library_contexts(
    project_paths,
    monkeypatch,
    tmp_path: Path,
) -> None:
    trusted_root = _make_library_tree(tmp_path)
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=False,
            trusted_library_dirs=[str(trusted_root)],
            restricted_symbols=[],
            ram_limit_mb=0,
        ),
    )

    async def fail_spawn(*_args, **_kwargs):
        raise AssertionError("subprocess should not be spawned for invalid libraries")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fail_spawn)

    collection = await backend.evaluate("1+1", libraries=["Collection`"])
    assert collection.success is False
    assert "collection" in (collection.error or "").lower()

    unknown = await backend.evaluate("1+1", libraries=["MissingPkg`"])
    assert unknown.success is False
    assert "Unknown library context" in (unknown.error or "")


@pytest.mark.asyncio
async def test_successful_call_lists_each_kernel_message_once_and_makes_the_launchers_stderr_notes(
    project_paths, monkeypatch
) -> None:
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=False,
            trusted_library_dirs=[],
            restricted_symbols=[],
            ram_limit_mb=0,
        ),
    )
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return _FakeProcess(
            stdout=_capture_stdout(
                output="printed", result="42", warnings="MyPkg::warn\nMyPkg::warn"
            ),
            stderr=(
                "(kernel 1):\nFrontEndObject::notavail\n"
                "(kernel 1):\nSolve::ifun\n"
                "From (kernel 1):\nSolve::ifun\n"
            ),
        )

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("40+2", output_form="plain")

    assert result.success is True
    assert result.output == "printed\n42"
    # The kernel's messages, a repeat once; the launcher's standard error on a
    # run that reported is no kernel message, and goes to the notes.
    assert result.warnings == ["MyPkg::warn"]
    assert result.notes == ["Standard error of the kernel's launcher:\n  Solve::ifun"]


_RAM_ERROR_1_MIB = (
    "RAM limit exceeded: configured 1 MiB, observed 2.0 MiB RSS across process tree."
)


def _ram_verdict(*, limit_mib: int = 1, observed_mib: int = 2) -> MemoryWatchResult:
    return MemoryWatchResult(
        exceeded=True,
        limit_bytes=limit_mib * 1024 * 1024,
        observed_bytes=observed_mib * 1024 * 1024,
    )


def _ram_rows(project_paths) -> list[dict]:
    return [
        row
        for row in read_log_records(project_paths)
        if row["event"] == "capability_ram_limit_exceeded"
    ]


@pytest.mark.asyncio
async def test_ram_limit_exceeded_returns_failed_compute_result(
    project_paths, monkeypatch
) -> None:
    """A run the watch stopped after it had written its result: the end
    payload is there and the exit code is not 0, so the run failed and the
    verdict claims it."""
    controller = _FakeProcessController(_ram_verdict())
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=False,
            trusted_library_dirs=[],
            restricted_symbols=[],
            timeout_seconds=60,
            ram_limit_mb=1,
        ),
        process_controller=controller,  # type: ignore[arg-type]
    )
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return _FakeProcess(stdout=_capture_stdout(result="42"), returncode=-15)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("40+2", output_form="plain")

    assert result.success is False
    assert result.error == _RAM_ERROR_1_MIB
    assert result.warnings == [result.error]
    assert controller.watch_calls == [(1234, 1024 * 1024)]
    assert len(_ram_rows(project_paths)) == 1


class _VerdictThenSilenceController:
    """A watch that finds the tree over its limit, stores its verdict in the
    caller's state, and then never returns: the shape of a watch still waiting
    out the tree's grace when the child's streams close, which the caller
    cancels."""

    def __init__(self, verdict: MemoryWatchResult) -> None:
        self.verdict = verdict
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
        if state is not None:
            state.peak_bytes = self.verdict.observed_bytes
            state.verdict = self.verdict
        await asyncio.sleep(3600)
        raise AssertionError("the watch is cancelled long before this")

    def terminate_tree(self, pid: int, grace_seconds: float = 0.5) -> None:
        self.terminated.append((pid, grace_seconds))


def _ram_backend(project_paths, controller, *, ram_limit_mb: int = 1) -> WolframScriptBackend:
    return WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=False,
            trusted_library_dirs=[],
            restricted_symbols=[],
            ram_limit_mb=ram_limit_mb,
        ),
        process_controller=controller,  # type: ignore[arg-type]
    )


@pytest.mark.asyncio
async def test_a_ram_stop_with_no_payload_is_the_ram_failure_once(
    project_paths, monkeypatch
) -> None:
    """Fails where the verdict is read from the watch's return, which the
    caller cancels before it comes, and where the RAM failure is reported or
    logged twice."""
    backend = _ram_backend(project_paths, _VerdictThenSilenceController(_ram_verdict()))
    printed = f"{_CAPTURE_EVENT_MARKER}p:{_encode('step 1')}\n"
    _install_spawn(monkeypatch, backend, [_FakeProcess(stdout=printed, returncode=-9)])

    result = await backend.evaluate("hog[]")

    assert result.success is False
    assert result.error == _RAM_ERROR_1_MIB
    assert result.warnings == [_RAM_ERROR_1_MIB]
    assert result.output == "step 1"
    assert len(_ram_rows(project_paths)) == 1


@pytest.mark.asyncio
async def test_a_run_that_wrote_its_result_and_exited_0_succeeds_whatever_the_watch_saw(
    project_paths, monkeypatch
) -> None:
    """Fails where the verdict alone claims the call."""
    backend = _ram_backend(project_paths, _FakeProcessController(_ram_verdict()))
    _install_spawn(
        monkeypatch,
        backend,
        [_FakeProcess(stdout=_capture_stdout(output="partial sums", result="42"))],
    )

    result = await backend.evaluate("hog[]")

    assert result.success is True
    assert result.output == "partial sums\n42"
    assert result.warnings == []
    assert _ram_rows(project_paths) == []


@pytest.mark.asyncio
async def test_a_payload_and_a_non_zero_exit_under_a_verdict_is_the_ram_failure(
    project_paths, monkeypatch
) -> None:
    backend = _ram_backend(project_paths, _VerdictThenSilenceController(_ram_verdict()))
    _install_spawn(
        monkeypatch,
        backend,
        [_FakeProcess(stdout=_capture_stdout(output="partial sums", result="42"), returncode=-9)],
    )

    result = await backend.evaluate("hog[]")

    assert result.success is False
    assert result.error == _RAM_ERROR_1_MIB
    assert result.output == "partial sums\n42"
    assert len(_ram_rows(project_paths)) == 1


@pytest.mark.asyncio
async def test_a_refusal_under_a_ram_stop_leaves_the_output_with_the_prints_alone(
    project_paths, monkeypatch
) -> None:
    """The run was refused and then stopped by the watch: the refusal in the
    end payload is no value, and the failure is the RAM limit's."""
    backend = _ram_backend(project_paths, _VerdictThenSilenceController(_ram_verdict()))
    stream = _capture_stdout(
        output="before", result=_refusal('"DeleteFile"', _encode("/tmp/zz_one"))
    )
    _install_spawn(monkeypatch, backend, [_FakeProcess(stdout=stream, returncode=-9)])

    result = await backend.evaluate('Print["before"]; DeleteFile["/tmp/zz_one"]')

    assert result.success is False
    assert result.error == _RAM_ERROR_1_MIB
    assert result.output == "before"


@pytest.mark.asyncio
async def test_a_verdict_with_no_end_payload_and_exit_0_is_the_ram_failure(
    project_paths, monkeypatch
) -> None:
    """Fails where the verdict claims only a run that exited with a non-zero
    code: a run that wrote no end payload has failed whatever its exit code."""
    backend = _ram_backend(project_paths, _VerdictThenSilenceController(_ram_verdict()))
    printed = f"{_CAPTURE_EVENT_MARKER}p:{_encode('step 1')}\n"
    _install_spawn(monkeypatch, backend, [_FakeProcess(stdout=printed, returncode=0)])

    result = await backend.evaluate("hog[]")

    assert result.success is False
    assert result.error == _RAM_ERROR_1_MIB
    assert result.warnings == [_RAM_ERROR_1_MIB]
    assert result.output == "step 1"
    assert len(_ram_rows(project_paths)) == 1


@pytest.mark.asyncio
async def test_a_ram_failures_output_carries_no_license_identifier(
    project_paths, monkeypatch
) -> None:
    """Fails where the RAM failure hands over what was printed with the
    licensing block's serial number and license-file path in it."""
    backend = _ram_backend(project_paths, _VerdictThenSilenceController(_ram_verdict()))
    printed = "".join(
        f"{_CAPTURE_EVENT_MARKER}p:{_encode(line)}\n"
        for line in _LICENSE_STDERR_WITH_IDENTIFIERS.splitlines()
    )
    _install_spawn(monkeypatch, backend, [_FakeProcess(stdout=printed, returncode=-9)])

    result = await backend.evaluate("hog[]")

    assert result.error == _RAM_ERROR_1_MIB
    assert "SN=" not in result.output
    assert "License path" not in result.output
    assert result.output == (
        "Your Wolfram product is not activated or is experiencing a license-related problem.\n"
        "FlexNet Licensing error:-10,32"
    )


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
    backend = _ram_backend(project_paths, controller)
    _install_spawn(monkeypatch, backend, [_FakeProcess(stdout=_capture_stdout(result="2"))])

    result = await backend.evaluate("1+1")

    assert result.success is True
    assert controller.cancelled is True


_MEMORY_WATCH_FAILED = (
    "The memory watch of a compute call failed; the call ran without its RAM limit."
)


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
        backend = _ram_backend(project_paths, _FailingWatchController())
        _install_spawn(
            monkeypatch,
            backend,
            [_FakeProcess(stdout=_capture_stdout(result="2")) for _ in range(2)],
        )

        results = [await backend.evaluate("1+1") for _ in range(2)]
        gc.collect()
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(previous)

    assert [(result.success, result.output) for result in results] == [(True, "2")] * 2
    rows = [
        row
        for row in read_log_records(project_paths)
        if row["context"].get("failure_kind") == "memory_watch"
    ]
    assert len(rows) == 1
    assert rows[0]["level"] == "warning"
    assert rows[0]["event"] == "capability_execution_failed"
    assert rows[0]["message"] == _MEMORY_WATCH_FAILED
    assert rows[0]["context"]["exception_type"] == "RuntimeError"
    assert unhandled == []


#: A stand-in kernel launcher for the real watch: it starts a child that
#: ignores the termination and holds none of the launcher's streams, writes the
#: child's id, then takes 128 MiB and waits.
_GREEDY_LAUNCHER = """
import signal, subprocess, sys, time
child = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(30)"],
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    preexec_fn=lambda: signal.signal(signal.SIGTERM, signal.SIG_IGN),
)
with open(sys.argv[1], "w") as handle:
    handle.write(str(child.pid))
hog = b"\\x01" * (128 << 20)
time.sleep(30)
"""


def _process_gone(pid: int) -> bool:
    import psutil

    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def _kill_if_running(pid: int | None) -> None:
    import psutil

    if pid is not None and not _process_gone(pid):
        try:
            psutil.Process(pid).kill()
        except psutil.NoSuchProcess:
            pass


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in ignores SIGTERM")
@pytest.mark.asyncio
async def test_the_real_watch_stops_a_greedy_kernel_through_the_backend(
    project_paths, monkeypatch, tmp_path
) -> None:
    """The real controller's watch, through the backend: a launcher past the
    limit of 64 MiB is one RAM failure with one log row and no strike; the
    event loop reports the launcher's own exit status; and the launcher's
    child, which ignores the termination, is gone within the grace after the
    call returned, killed by the watch's stop that the call cancelled. Fails
    where the verdict reaches the state only after the stop."""
    from openphysics.oscompat import ProcessTreeController

    backend = _ram_backend(project_paths, ProcessTreeController(), ram_limit_mb=64)
    child_file = tmp_path / "greedy-child"
    real_spawn = asyncio.create_subprocess_exec
    launchers: list[asyncio.subprocess.Process] = []

    async def greedy_spawn(*_command, stdin=None, stdout=None, stderr=None, env=None):
        process = await real_spawn(
            sys.executable,
            "-c",
            _GREEDY_LAUNCHER,
            str(child_file),
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
        )
        launchers.append(process)
        return process

    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", greedy_spawn)
    child: int | None = None
    try:
        result = await asyncio.wait_for(backend.evaluate("hog[]"), 20)
        returned = time.monotonic()
        child = int(child_file.read_text())
        while not _process_gone(child) and time.monotonic() - returned < 1.0:
            await asyncio.sleep(0.01)
        child_gone_after = time.monotonic() - returned

        assert result.success is False
        assert (result.error or "").startswith("RAM limit exceeded: configured 64 MiB")
        assert result.warnings == [result.error]
        assert len(_ram_rows(project_paths)) == 1
        assert backend._license_failure_pending is False
        assert backend.license_health()["status"] == "unknown"
        assert len(launchers) == 1
        assert launchers[0].returncode not in (None, 255)
        assert child_gone_after < 0.5 + 0.25
    finally:
        for launcher in launchers:
            _kill_if_running(launcher.pid if launcher.returncode is None else None)
        if child is None and child_file.exists() and child_file.read_text().strip():
            child = int(child_file.read_text())
        _kill_if_running(child)


@pytest.mark.asyncio
async def test_the_ram_guards_kill_outranks_the_license_signature(
    project_paths, monkeypatch
) -> None:
    """A kernel the guard kills inside its load window makes the launcher exit
    255 with the activation text — the license classifier's exact signature. The
    verdict has to be read first, or OpenPhysics files its own deliberate kill
    as a licensing failure and banks a strike towards a verdict on a licensed
    install."""
    backend = _ram_backend(
        project_paths,
        _VerdictThenSilenceController(_ram_verdict(limit_mib=64, observed_mib=142)),
        ram_limit_mb=64,
    )
    _install_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(stdout="", stderr=_LICENSE_STDERR, returncode=255),
            _FakeProcess(stdout="", stderr=_LICENSE_STDERR, returncode=255),
        ],
    )

    result = await backend.evaluate("1+1")

    assert result.success is False
    assert result.error == (
        "RAM limit exceeded: configured 64 MiB, observed 142.0 MiB RSS across "
        "process tree."
    )
    assert result.warnings == [result.error]
    assert backend.license_health()["status"] == "unknown"

    # No strike was banked either: a genuine licensing failure after it is still
    # a first occurrence, not the confirming one.
    backend.process_controller = _FakeProcessController()  # type: ignore[assignment]
    follow_up = await backend.evaluate("2+2")

    assert "Run the call again" in follow_up.error
    assert backend.license_health()["status"] == "unknown"


@pytest.mark.asyncio
async def test_timeout_uses_process_tree_termination(
    project_paths, monkeypatch
) -> None:
    controller = _FakeProcessController()
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=False,
            trusted_library_dirs=[],
            restricted_symbols=[],
            timeout_seconds=0.01,  # type: ignore[arg-type]
            ram_limit_mb=0,
        ),
        process_controller=controller,  # type: ignore[arg-type]
    )
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")

    fake_process = _TimeoutProcess()

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return fake_process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("Pause[1]", output_form="plain")

    assert result.success is False
    assert result.error == "wolframscript timed out"
    assert controller.terminated == [(1234, 0.5)]
    # The tree stop is the whole stop: the process's own kill() would collect
    # the child ahead of the event loop.
    assert fake_process.killed is False
    assert "Timed out after 0.01s (capabilities.mathematica.timeout_seconds)" in result.warnings


@pytest.mark.asyncio
async def test_a_stopped_process_with_no_id_is_killed_by_its_own_kill(
    project_paths, monkeypatch
) -> None:
    """Fails where a process with no id, which no tree stop can reach, is left
    running."""
    controller = _FakeProcessController()
    backend = _partial_backend(
        project_paths, controller=controller, timeout_seconds=0.01  # type: ignore[arg-type]
    )
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")
    process = _TimeoutProcess()
    process.pid = None  # type: ignore[assignment]
    _install_spawn(monkeypatch, backend, [process])

    result = await backend.evaluate("Pause[1]")

    assert result.error == "wolframscript timed out"
    assert controller.terminated == []
    assert process.killed is True


def test_compute_result_to_agent_dict_strips_input_echo_and_plumbing() -> None:
    """Agent-facing payload omits the original input, the wolframscript command,
    backend identifier, sandbox flag, source kind/path, and libraries — all
    fields the agent already has or doesn't need."""
    result = ComputeResult(
        output=r"\frac{x^3}{3}",
        output_form="tex",
        backend="mathematica",
        input="Integrate[x^2, x]",
        success=True,
        warnings=["Power::indet"],
        duration_ms=1234,
        command=("wolframscript", "-code", "<long scaffolding>"),
        libraries=[
            TrustedLibrary(
                kind="library",
                name="ScalarPkg",
                context="ScalarPkg`",
                path="/tmp/ScalarPkg",
            )
        ],
        sandboxed=True,
        source_kind="expression",
    )
    payload = result.to_agent_dict()

    assert payload == {
        "output": r"\frac{x^3}{3}",
        "output_form": "tex",
        "success": True,
        "warnings": ["Power::indet"],
        "duration_ms": 1234,
    }
    # Forbidden: nothing the agent already has or doesn't need
    for forbidden in (
        "input",
        "command",
        "backend",
        "sandboxed",
        "source_kind",
        "source_path",
        "libraries",
    ):
        assert forbidden not in payload


def test_compute_result_to_agent_dict_includes_error_only_when_present() -> None:
    failed = ComputeResult(
        output="",
        output_form="plain",
        backend="mathematica",
        input="Bad[",
        success=False,
        error="syntax error",
    )
    assert "error" in failed.to_agent_dict()

    ok = ComputeResult(
        output="42",
        output_form="plain",
        backend="mathematica",
        input="6*7",
        success=True,
    )
    assert "error" not in ok.to_agent_dict()


def test_effective_library_dirs_returns_only_config_listed_roots(
    project_paths, tmp_path
) -> None:
    """``effective_library_dirs`` returns exactly the existing
    paths listed in ``capabilities.mathematica.trusted_library_dirs``; no
    implicit root is added."""
    explicit_a = tmp_path / "lib-a"
    explicit_a.mkdir()
    explicit_b = tmp_path / "lib-b"
    explicit_b.mkdir()
    config = MathematicaConfig(
        enabled=True,
        trusted_library_dirs=[str(explicit_a), str(explicit_b)],
    )
    roots = config.effective_library_dirs()
    assert roots == [explicit_a.resolve(), explicit_b.resolve()]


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


def test_paths_under_an_unknown_users_tilde_are_missing_and_name_no_executable(
    project_paths,
) -> None:
    executable = _unknown_user_path("bin/wolframscript")
    libraries = _unknown_user_path("wolfram-libs")
    config = MathematicaConfig(
        enabled=True,
        operating_mode="binary",
        wolframscript_path=executable,
        trusted_library_dirs=[libraries],
        sandbox_enabled=False,
        restricted_symbols=["Run"],
        ram_limit_mb=0,
    )
    capability = MathematicaCapability(project_paths, config)

    by_id = {check.id: check for check in capability.readiness_checks()}

    assert config.effective_library_dirs() == []
    assert by_id["capability_mathematica_executable"].status == "blocking"
    assert by_id["capability_mathematica_libraries"].status == "warning"
    assert by_id["capability_mathematica_libraries"].message == (
        f"Missing trusted library directories: {libraries}"
    )


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="a user's home is looked up in the password database on POSIX",
)
def test_install_roots_and_a_configuration_path_under_an_unknown_users_tilde_are_missing() -> (
    None
):
    from openphysics.capabilities import mathematica as mathematica_module
    from openphysics.capabilities.mathematica_paths import (
        _default_wolfram_install_roots,
        candidate_wolfram_user_library_dirs,
    )

    from dataclasses import replace

    unknown = _unknown_user_path("Wolfram")
    linux = replace(
        detect_platform_profile({}, home="/home/r", system="Linux"), home=Path(unknown)
    )
    windows = detect_platform_profile(
        {"USERPROFILE": "C:\\Users\\r", "LOCALAPPDATA": "C:\\Users\\r\\AppData\\Local"},
        system="Windows",
    )
    environment = {
        "WOLFRAM_INSTALLATION_DIRECTORY": unknown,
        "MATHEMATICA_HOME": unknown,
        "WOLFRAM_HOME": unknown,
        "ProgramFiles": unknown,
    }

    assert _default_wolfram_install_roots(linux, environment)[-3:] == [Path(unknown)] * 3
    assert _default_wolfram_install_roots(windows, environment)[0] == (
        Path(unknown) / "Wolfram Research"
    )
    assert discover_wolfram_kernel_candidates(profile=linux, env={}, roots=[unknown]) == []
    assert candidate_wolfram_user_library_dirs(profile=linux) == [
        Path(unknown) / ".Wolfram" / "Applications",
        Path(unknown) / ".Mathematica" / "Applications",
    ]
    assert mathematica_module._persistent_kernel_pin(
        {"WOLFRAMSCRIPT_CONFIGURATIONPATH": unknown}
    ) == (None, (unknown, None, None, False))


@pytest.mark.asyncio
async def test_a_script_under_an_unknown_users_tilde_is_not_found(project_paths) -> None:
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=["Run"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    script = _unknown_user_path("scripts/input.wl")

    result = await backend.run_script(script)

    assert result.success is False
    assert result.error == f"Script not found: {script}"


#: Paths that hold a null character: relative, absolute, and in a user's name.
_NULL_CHARACTER_PATHS = ["a\x00b", "/a\x00b", "~no\x00body"]


@pytest.mark.parametrize("written", _NULL_CHARACTER_PATHS)
def test_paths_that_hold_a_null_character_are_missing_and_name_no_executable(
    project_paths, written: str
) -> None:
    libraries = f"{written}/wolfram-libs"
    config = MathematicaConfig(
        enabled=True,
        operating_mode="binary",
        wolframscript_path=f"{written}/bin/wolframscript",
        trusted_library_dirs=[libraries],
        sandbox_enabled=False,
        restricted_symbols=["Run"],
        ram_limit_mb=0,
    )
    capability = MathematicaCapability(project_paths, config)

    by_id = {check.id: check for check in capability.readiness_checks()}

    assert config.effective_library_dirs() == []
    assert by_id["capability_mathematica_executable"].status == "blocking"
    assert by_id["capability_mathematica_libraries"].status == "warning"
    assert by_id["capability_mathematica_libraries"].message == (
        f"Missing trusted library directories: {libraries}"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("written", _NULL_CHARACTER_PATHS)
async def test_a_script_whose_path_holds_a_null_character_is_not_found(
    project_paths, written: str
) -> None:
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=["Run"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    script = f"{written}/input.wl"

    result = await backend.run_script(script)

    assert result.success is False
    assert result.error == f"Script not found: {script}"


def test_mathematica_readiness_warns_for_missing_dirs_and_missing_binary(
    project_paths,
) -> None:
    capability = MathematicaCapability(
        project_paths,
        MathematicaConfig(
            enabled=True,
            operating_mode="binary",
            wolframscript_path="/missing/wolframscript",
            trusted_library_dirs=["/missing/libs"],
            sandbox_enabled=False,
            restricted_symbols=["Run"],
            ram_limit_mb=0,
        ),
    )

    checks = capability.readiness_checks()
    by_id = {check.id: check for check in checks}

    assert by_id["capability_mathematica_executable"].status == "blocking"
    assert by_id["capability_mathematica_executable"].severity == "error"
    assert by_id["capability_mathematica_libraries"].status == "warning"
    assert by_id["capability_mathematica_sandbox"].status == "warning"


def test_mathematica_readiness_surfaces_effective_kernel_without_its_path(
    project_paths, monkeypatch
) -> None:
    capability = MathematicaCapability(project_paths, MathematicaConfig())
    monkeypatch.setattr(
        capability.backend,
        "_selected_route",
        lambda: SimpleNamespace(
            command=("/usr/bin/wolframscript", "-local", "/private/kernel"),
            identity=_route_identity("15.0.1"),
            fallback_used=True,
        ),
    )

    check = {item.id: item for item in capability.readiness_checks()}[
        "capability_mathematica_kernel"
    ]
    assert check.status == "ready"
    assert "15.0.1" in check.message
    assert "automatic local-kernel fallback" in check.message
    assert "/private/kernel" not in check.message


def test_mathematica_readiness_warns_for_an_unidentified_kernel_without_stderr(
    project_paths, monkeypatch
) -> None:
    capability = MathematicaCapability(project_paths, MathematicaConfig())
    monkeypatch.setattr(
        capability.backend,
        "_selected_route",
        lambda: SimpleNamespace(
            command=("/usr/bin/wolframscript",), identity=None, fallback_used=False
        ),
    )

    check = {item.id: item for item in capability.readiness_checks()}[
        "capability_mathematica_kernel"
    ]
    assert check.status == "warning"
    assert "activation diagnostic" not in check.message
    assert "serial" not in check.message.lower()


def test_mathematica_script_override_flips_availability(project_paths) -> None:
    capability = MathematicaCapability(
        project_paths,
        MathematicaConfig(
            enabled=True,
            operating_mode="script",
            wolframscript_command=["/bin/sh"],
            sandbox_enabled=True,
        ),
    )
    checks = {c.id: c for c in capability.readiness_checks()}
    assert checks["capability_mathematica_executable"].status == "ready"
    assert (
        checks["capability_mathematica_sandbox"].status == "warning"
    )  # enforcement delegated
    available, _ = screen_availability(capability.readiness_checks())
    assert available is True


def test_mathematica_script_override_unresolvable_command_blocks(project_paths) -> None:
    capability = MathematicaCapability(
        project_paths,
        MathematicaConfig(
            enabled=True,
            operating_mode="script",
            wolframscript_command=["/no/such/cmd-xyz"],
        ),
    )
    checks = {c.id: c for c in capability.readiness_checks()}
    assert checks["capability_mathematica_executable"].status == "blocking"


def test_mathematica_effective_mode_degrades_when_empty() -> None:
    cfg = MathematicaConfig(operating_mode="script", wolframscript_command=[])
    assert cfg.effective_mode()[0] == "auto"
    assert cfg.effective_mode()[1] is not None
    assert MathematicaConfig(
        operating_mode="script", wolframscript_command=["/bin/sh"]
    ).effective_mode() == ("script", None)


def test_mathematica_binary_mode_missing_path_is_strict(project_paths) -> None:
    # binary mode points at a specific file and fails closed when it is absent.
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            operating_mode="binary", wolframscript_path="/missing/wolframscript"
        ),
    )
    assert backend.resolve_executable() is None


def _route_identity(version: str = "15.0.1") -> dict[str, object]:
    """A parsed identity returned by the bounded route probe test double."""

    return {
        "raw": f"{version} for test",
        "version_number": 15.0,
        "release_number": 1,
        "system_id": "Test-x86-64",
        "kernel_command_path": "/kernels/active/WolframKernel",
    }


def _route_backend(project_paths) -> WolframScriptBackend:
    return WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            operating_mode="auto",
            sandbox_enabled=False,
            restricted_symbols=[],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )


def test_mathematica_auto_route_keeps_a_working_generic_launcher_and_caches_it(
    project_paths, monkeypatch
) -> None:
    """A healthy generic launcher is never needlessly replaced or re-probed."""
    from openphysics.capabilities import mathematica as mathematica_module

    backend = _route_backend(project_paths)
    probes: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        mathematica_module,
        "resolve_wolframscript_path",
        lambda override: "/generic/wolframscript",
    )
    monkeypatch.setattr(
        mathematica_module,
        "_persistent_kernel_pin",
        lambda environment: (None, ("/no-config", None, None, False)),
    )

    def probe(command, **kwargs):
        probes.append(command)
        return _route_identity()

    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    monkeypatch.setattr(
        mathematica_module,
        "discover_wolfram_kernel_candidates",
        lambda **kwargs: (_ for _ in ()).throw(
            AssertionError("fallback should not scan")
        ),
    )

    assert backend.resolve_executable() == "/generic/wolframscript"
    assert backend.resolve_executable() == "/generic/wolframscript"
    assert backend._command_tail() == []
    assert probes == [("/generic/wolframscript",)]


def test_mathematica_explicit_kernel_pins_never_fall_back(
    project_paths, monkeypatch
) -> None:
    """Inherited and persistent pins retain the user's launcher route on failure."""
    from openphysics.capabilities import mathematica as mathematica_module

    backend = _route_backend(project_paths)
    monkeypatch.setenv("WOLFRAMSCRIPT_KERNELPATH", "/kernels/pinned")
    monkeypatch.setattr(
        mathematica_module,
        "resolve_wolframscript_path",
        lambda override: "/generic/wolframscript",
    )
    monkeypatch.setattr(
        mathematica_module,
        "_persistent_kernel_pin",
        lambda environment: (None, ("/no-config", None, None, False)),
    )
    monkeypatch.setattr(
        mathematica_module, "_probe_kernel_identity", lambda command, **kwargs: None
    )
    monkeypatch.setattr(
        mathematica_module,
        "discover_wolfram_kernel_candidates",
        lambda **kwargs: (_ for _ in ()).throw(
            AssertionError("pinned routes do not fall back")
        ),
    )

    route = backend._selected_route()
    assert route is not None
    assert route.command == ("/generic/wolframscript",)
    assert route.identity is None
    assert route.explicit is True
    assert route.fallback_used is False

    monkeypatch.delenv("WOLFRAMSCRIPT_KERNELPATH")
    monkeypatch.setattr(
        mathematica_module,
        "_persistent_kernel_pin",
        lambda environment: (
            "/kernels/persisted",
            ("/config/WolframScript.conf", 1, 1, True),
        ),
    )
    persisted_route = _route_backend(project_paths)._selected_route()
    assert persisted_route is not None
    assert persisted_route.command == ("/generic/wolframscript",)
    assert persisted_route.explicit is True

    # A historical 13.3 selection written as a WolframScript comment is not a pin.
    assert (
        mathematica_module._active_configured_kernel_path(
            [
                "//WOLFRAMSCRIPT_KERNELPATH=C:/Program Files/Wolfram/13.3/wolfram.exe\n",
                "# WOLFRAMSCRIPT_KERNELPATH=/also/commented\n",
                "WOLFRAMSCRIPT_KERNELPATH=/kernels/active\n",
            ]
        )
        == "/kernels/active"
    )


def test_mathematica_auto_route_tries_candidates_newest_first_and_keeps_local_argv(
    project_paths, monkeypatch
) -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    backend = _route_backend(project_paths)
    tried: list[tuple[str, ...]] = []
    candidates = [
        SimpleNamespace(path=Path("/kernels/15/WolframKernel")),
        SimpleNamespace(path=Path("/kernels/14/WolframKernel")),
    ]
    monkeypatch.setattr(
        mathematica_module,
        "resolve_wolframscript_path",
        lambda override: "/generic/wolframscript",
    )
    monkeypatch.setattr(
        mathematica_module,
        "_persistent_kernel_pin",
        lambda environment: (None, ("/no-config", None, None, False)),
    )
    monkeypatch.setattr(
        mathematica_module,
        "discover_wolfram_kernel_candidates",
        lambda **kwargs: candidates,
    )

    def probe(command, **kwargs):
        tried.append(command)
        return (
            _route_identity("14.3.0") if command[-1].startswith("/kernels/14") else None
        )

    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)

    assert backend.resolve_executable() == "/generic/wolframscript"
    assert backend._command_tail() == ["-local", "/kernels/14/WolframKernel"]
    assert tried == [
        ("/generic/wolframscript",),
        ("/generic/wolframscript", "-local", "/kernels/15/WolframKernel"),
        ("/generic/wolframscript", "-local", "/kernels/14/WolframKernel"),
    ]
    assert backend._pool_signature("/generic/wolframscript") == (
        "/generic/wolframscript",
        "-local",
        "/kernels/14/WolframKernel",
    )


def test_mathematica_auto_fallback_uses_discovered_linux_native_kernel(
    project_paths, monkeypatch, tmp_path: Path
) -> None:
    """The auto fallback passes the native Linux binary, never its wrapper."""
    from openphysics.capabilities import mathematica as mathematica_module

    profile = detect_platform_profile({}, home=tmp_path / "home", system="Linux")
    install_root = tmp_path / "Wolfram" / "WolframEngine" / "15.0"
    native = (
        install_root
        / "SystemFiles"
        / "Kernel"
        / "Binaries"
        / "Linux-x86-64"
        / "WolframKernel"
    )
    native.parent.mkdir(parents=True)
    native.write_text("native", encoding="utf-8")
    wrapper = install_root / "Executables" / "WolframKernel"
    wrapper.parent.mkdir(parents=True)
    wrapper.write_text("wrapper", encoding="utf-8")
    candidates = discover_wolfram_kernel_candidates(
        profile=profile, roots=(tmp_path / "Wolfram",), existing_only=True
    )
    assert [candidate.path for candidate in candidates] == [native.resolve()]

    backend = _route_backend(project_paths)
    tried: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        mathematica_module,
        "resolve_wolframscript_path",
        lambda override: "/generic/wolframscript",
    )
    monkeypatch.setattr(
        mathematica_module,
        "_persistent_kernel_pin",
        lambda environment: (None, ("/no-config", None, None, False)),
    )
    monkeypatch.setattr(
        mathematica_module,
        "discover_wolfram_kernel_candidates",
        lambda **kwargs: candidates,
    )

    def probe(command, **kwargs):
        tried.append(command)
        return _route_identity() if command[-1] == str(native.resolve()) else None

    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)

    assert backend.resolve_executable() == "/generic/wolframscript"
    assert backend._command_tail() == ["-local", str(native.resolve())]
    assert tried == [
        ("/generic/wolframscript",),
        ("/generic/wolframscript", "-local", str(native.resolve())),
    ]
    assert str(wrapper.resolve()) not in str(tried)


def test_mathematica_auto_route_retains_generic_when_no_candidate_responds(
    project_paths, monkeypatch
) -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    backend = _route_backend(project_paths)
    monkeypatch.setattr(
        mathematica_module,
        "resolve_wolframscript_path",
        lambda override: "/generic/wolframscript",
    )
    monkeypatch.setattr(
        mathematica_module,
        "_persistent_kernel_pin",
        lambda environment: (None, ("/no-config", None, None, False)),
    )
    monkeypatch.setattr(
        mathematica_module,
        "discover_wolfram_kernel_candidates",
        lambda **kwargs: [SimpleNamespace(path=Path("/kernels/15/WolframKernel"))],
    )
    monkeypatch.setattr(
        mathematica_module, "_probe_kernel_identity", lambda command, **kwargs: None
    )

    assert backend.resolve_executable() == "/generic/wolframscript"
    assert backend._command_tail() == []


def test_mathematica_route_cache_invalidates_when_effective_kernel_pin_changes(
    project_paths, monkeypatch
) -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    backend = _route_backend(project_paths)
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        mathematica_module,
        "resolve_wolframscript_path",
        lambda override: "/generic/wolframscript",
    )
    monkeypatch.setattr(
        mathematica_module,
        "_persistent_kernel_pin",
        lambda environment: (None, ("/no-config", None, None, False)),
    )

    def probe(command, **kwargs):
        calls.append(command)
        return _route_identity()

    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)

    assert backend.resolve_executable() == "/generic/wolframscript"
    assert backend.resolve_executable() == "/generic/wolframscript"
    monkeypatch.setenv("WOLFRAMSCRIPT_KERNELPATH", "/kernels/changed")
    assert backend.resolve_executable() == "/generic/wolframscript"
    assert calls == [
        ("/generic/wolframscript",),
        ("/generic/wolframscript",),
    ]

    monkeypatch.delenv("WOLFRAMSCRIPT_KERNELPATH")
    monkeypatch.setenv("WOLFRAM_INSTALLATION_DIRECTORY", "/installations/changed")
    assert backend.resolve_executable() == "/generic/wolframscript"
    assert calls == [
        ("/generic/wolframscript",),
        ("/generic/wolframscript",),
        ("/generic/wolframscript",),
    ]


@pytest.mark.asyncio
async def test_mathematica_cold_route_resolution_keeps_the_event_loop_responsive(
    project_paths, monkeypatch
) -> None:
    """The bounded sync probe is delegated off the MCP-serving event loop."""
    from openphysics.capabilities import mathematica as mathematica_module

    backend = _route_backend(project_paths)
    route = mathematica_module._ResolvedWolframRoute(
        command=("/generic/wolframscript",),
        identity=_route_identity(),
        fallback_used=False,
        explicit=False,
    )

    def slow_route():
        time.sleep(0.08)
        return route

    monkeypatch.setattr(backend, "_selected_route", slow_route)
    task = asyncio.create_task(backend._execution_route())
    await asyncio.sleep(0.01)

    # Had the synchronous resolver run on this thread, the sleep above would
    # not resume until after `slow_route` completed and this task would be done.
    assert task.done() is False
    assert await task == ("/generic/wolframscript",)


@pytest.mark.asyncio
async def test_mathematica_concurrent_cold_routes_share_one_probe(
    project_paths, monkeypatch
) -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    backend = _route_backend(project_paths)
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        mathematica_module,
        "resolve_wolframscript_path",
        lambda override: "/generic/wolframscript",
    )
    monkeypatch.setattr(
        mathematica_module,
        "_persistent_kernel_pin",
        lambda environment: (None, ("/no-config", None, None, False)),
    )

    def slow_probe(command, **kwargs):
        calls.append(command)
        time.sleep(0.05)
        return _route_identity()

    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", slow_probe)

    routes = await asyncio.gather(
        backend._execution_route(),
        backend._execution_route(),
        backend._execution_route(),
    )

    assert routes == [("/generic/wolframscript",)] * 3
    assert calls == [("/generic/wolframscript",)]


def test_mathematica_route_selection_has_an_aggregate_probe_budget(
    project_paths, monkeypatch
) -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    backend = _route_backend(project_paths)
    candidates = [
        SimpleNamespace(
            path=Path(f"/kernels/{version}/WolframKernel"),
            product="Mathematica",
            version_text=version,
            version=(int(version),),
        )
        for version in ("15", "14", "13", "12")
    ]
    timeouts: list[float] = []
    monkeypatch.setattr(
        mathematica_module,
        "resolve_wolframscript_path",
        lambda override: "/generic/wolframscript",
    )
    monkeypatch.setattr(
        mathematica_module,
        "_persistent_kernel_pin",
        lambda environment: (None, ("/no-config", None, None, False)),
    )
    monkeypatch.setattr(
        mathematica_module,
        "discover_wolfram_kernel_candidates",
        lambda **kwargs: candidates,
    )
    monkeypatch.setattr(mathematica_module, "_KERNEL_ROUTE_SELECTION_TIMEOUT_S", 0.03)

    def stalled_probe(command, **kwargs):
        timeouts.append(kwargs["timeout_s"])
        time.sleep(0.02)
        return None

    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", stalled_probe)

    route = backend._selected_route()
    assert route is not None
    assert route.command == ("/generic/wolframscript",)
    # Generic + at most one candidate fit the aggregate 30 ms budget; later
    # candidates are never launched after it expires.
    assert 1 <= len(timeouts) <= 2
    assert all(
        0 < timeout <= mathematica_module._KERNEL_IDENTITY_TIMEOUT_S
        for timeout in timeouts
    )


def test_mathematica_fallback_cache_invalidates_when_candidate_topology_changes(
    project_paths, monkeypatch
) -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    backend = _route_backend(project_paths)
    candidates = [
        SimpleNamespace(
            path=Path("/kernels/15/WolframKernel"),
            product="Mathematica",
            version_text="15.0",
            version=(15, 0),
        )
    ]
    probes: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        mathematica_module,
        "resolve_wolframscript_path",
        lambda override: "/generic/wolframscript",
    )
    monkeypatch.setattr(
        mathematica_module,
        "_persistent_kernel_pin",
        lambda environment: (None, ("/no-config", None, None, False)),
    )
    monkeypatch.setattr(
        mathematica_module,
        "discover_wolfram_kernel_candidates",
        lambda **kwargs: candidates,
    )

    def probe(command, **kwargs):
        probes.append(command)
        return _route_identity() if command[-1].startswith("/kernels/") else None

    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)

    assert backend.resolve_executable() == "/generic/wolframscript"
    assert backend._command_tail() == ["-local", "/kernels/15/WolframKernel"]
    assert len(probes) == 2

    candidates[:] = [
        SimpleNamespace(
            path=Path("/kernels/16/WolframKernel"),
            product="Mathematica",
            version_text="16.0",
            version=(16, 0),
        )
    ]
    assert backend.resolve_executable() == "/generic/wolframscript"
    assert backend._command_tail() == ["-local", "/kernels/16/WolframKernel"]
    assert len(probes) == 4


@pytest.mark.asyncio
async def test_mathematica_evaluation_uses_the_selected_local_route(
    project_paths, monkeypatch
) -> None:
    """The fallback prefix is shared by the cold execution and pool signatures."""
    from openphysics.capabilities import mathematica as mathematica_module

    backend = _route_backend(project_paths)
    inputs = mathematica_module._WolframRouteInputs(
        launcher_command=("/generic/wolframscript",),
        signature=("selected-local-test",),
        explicit=False,
    )
    mathematica_module._install_route_for_tests(
        backend,
        mathematica_module._ResolvedWolframRoute(
            command=("/generic/wolframscript", "-local", "/kernels/15/WolframKernel"),
            identity=_route_identity(),
            fallback_used=True,
            explicit=False,
        ),
        signature=inputs.signature,
    )
    monkeypatch.setattr(mathematica_module, "_route_inputs", lambda config: inputs)
    captured: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        captured["command"] = command
        captured["stdin"] = stdin
        return _FakeProcess(stdout=_capture_stdout(result="2"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    assert (await backend.evaluate("1+1")).success is True
    assert captured["command"][:4] == (
        "/generic/wolframscript",
        "-local",
        "/kernels/15/WolframKernel",
        "-file",
    )
    assert captured["stdin"] is asyncio.subprocess.DEVNULL


@pytest.mark.asyncio
async def test_a_failed_compose_probe_is_the_route_evaluations_read(
    project_paths, monkeypatch
) -> None:
    """The version token and the evaluations read one resolution: a backend of
    the signature a compose failed to identify starts no probe of its own, and
    evaluates through that route."""
    from openphysics.capabilities import mathematica as mathematica_module

    substitution_backend = _route_backend(project_paths)
    evaluation_backend = _route_backend(project_paths)
    monkeypatch.setattr(
        mathematica_module,
        "resolve_wolframscript_path",
        lambda override: "/generic/wolframscript",
    )
    monkeypatch.setattr(
        mathematica_module,
        "_persistent_kernel_pin",
        lambda environment: (None, ("/no-config", None, None, False)),
    )
    monkeypatch.setattr(
        mathematica_module,
        "discover_wolfram_kernel_candidates",
        lambda **kwargs: [],
    )
    phase = {"name": "substitution"}
    probes: list[tuple[str, tuple[str, ...]]] = []

    def probe(command, **kwargs):
        probes.append((phase["name"], command))
        return None if phase["name"] == "substitution" else _route_identity()

    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    substitution_signature = mathematica_module._route_inputs(
        substitution_backend.config
    ).signature

    assert mathematica_module.get_version(config=substitution_backend.config) is None
    cached = mathematica_module._SUBSTITUTION_ROUTE_COMPLETED[substitution_signature]
    assert cached.route is not None
    assert cached.route.identity is None

    # The fresh backend has the exact same route signature and reads that entry.
    assert (
        mathematica_module._route_inputs(evaluation_backend.config).signature
        == substitution_signature
    )
    phase["name"] = "backend"
    route = evaluation_backend._selected_route()
    assert route is cached.route
    captured: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        captured["command"] = command
        return _FakeProcess(stdout=_capture_stdout(result="2"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
    result = await evaluation_backend.evaluate("1+1")

    assert result.success is True
    assert captured["command"][:2] == ("/generic/wolframscript", "-file")
    assert probes == [("substitution", ("/generic/wolframscript",))]


@pytest.mark.asyncio
async def test_mathematica_script_mode_prepends_command_and_appends_code(
    project_paths, monkeypatch
) -> None:
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            operating_mode="script",
            wolframscript_command=["/bin/sh", "route", "--cluster"],
            sandbox_enabled=False,
            restricted_symbols=[],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )

    recorded: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        recorded["command"] = command
        return _FakeProcess(stdout=_capture_stdout(result="42"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("6*7", output_form="plain")

    command = recorded["command"]
    # argv[0] is the resolved routing command; its later tokens follow, then the
    # `-code` program — so ["ssh", "host", "wolframscript"] reaches the kernel
    # intact rather than collapsing to argv[0].
    assert command[:3] == ("/bin/sh", "route", "--cluster")
    assert command[3] == "-code"
    assert "ToString[First[OpenPhysicsCapture`codexValues], InputForm]" in command[4]
    assert result.output == "42"


def _capture_stdout_prov(
    *,
    output: str = "",
    result: str = "",
    warnings: str = "",
    version: str = "",
    seed_initial: str = "",
    seed_final: str = "",
) -> str:
    return _capture_stream(
        output=output,
        warnings=warnings,
        result=result,
        version=version,
        seedInitial=seed_initial,
        seedFinal=seed_final,
    )


def test_capture_wrapper_injects_seed_only_when_seed_given(project_paths) -> None:
    backend = WolframScriptBackend(project_paths, MathematicaConfig(enabled=True))

    with_seed = backend._capture_wrapper(
        'Get["x"]', result_formatter="codexResult", seed=98765
    )
    assert "$OpenPhysicsSeed = 98765" in with_seed
    assert "codexSeedInitial = $OpenPhysicsSeed" in with_seed
    assert 'codexSeedFinal = If[ValueQ[$OpenPhysicsSeed], $OpenPhysicsSeed, "cleared"]' in with_seed
    assert "codexVersion = $Version" in with_seed
    assert '"seedInitial:"' in with_seed

    without_seed = backend._capture_wrapper('Get["x"]', result_formatter="codexResult")
    assert "$OpenPhysicsSeed" not in without_seed
    assert "seedInitial" not in without_seed


def test_evaluate_wrapper_does_not_inject_seed(project_paths) -> None:
    # Seed injection + provenance is scoped to script runs; evaluate stays transient.
    backend = WolframScriptBackend(project_paths, MathematicaConfig(enabled=True))
    code, error = backend._build_inline_capture_code(
        expression="1 + 1", output_form="plain", sandboxed=False, libraries=[]
    )
    assert error is None
    assert "$OpenPhysicsSeed" not in code


@pytest.mark.asyncio
async def test_run_script_writes_sidecar_and_captures_provenance(
    project_paths, monkeypatch
) -> None:
    source_script = project_paths.root / "scripts" / "calc.wl"
    source_script.parent.mkdir(parents=True, exist_ok=True)
    source_script.write_text("1 + 1\n", encoding="utf-8")
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(enabled=True, sandbox_enabled=False, ram_limit_mb=0),
    )
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")

    recorded: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        recorded["scratch_text"] = Path(command[2]).read_text(encoding="utf-8")
        return _FakeProcess(
            stdout=_capture_stdout_prov(
                result="2",
                version="14.0.0 for Linux",
                seed_initial="98765",
                seed_final="98765",
            )
        )

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.run_script("scripts/calc.wl")

    # The wrapper injected the seed, and the captured provenance round-tripped.
    assert "$OpenPhysicsSeed = " in str(recorded["scratch_text"])
    assert result.provenance == {
        "version": "14.0.0 for Linux",
        "seed_initial": "98765",
        "seed_final": "98765",
    }
    # A sidecar landed under outputs/ beside the script with the metadata + output.
    files = list((source_script.parent / "outputs").glob("calc-*.txt"))
    assert len(files) == 1
    text = files[0].read_text(encoding="utf-8")
    assert "tool: Mathematica" in text
    assert "status: ok" in text
    assert "version: 14.0.0 for Linux" in text
    assert "seed_final: 98765" in text
    assert "2" in text


# --- Obs 3b: config live-read (no MCP restart for a config-value change) ------


def test_backend_config_is_read_live_not_frozen_at_construction(project_paths) -> None:
    """A backend constructed WITHOUT an explicit config reads config.json live per
    access, so a config-value change takes effect with no reconstruction/restart."""
    backend = WolframScriptBackend(project_paths)  # no explicit config

    def _set_ram(mb: int):
        def _update(cfg):
            cfg.setdefault("capabilities", {}).setdefault("mathematica", {})[
                "ram_limit_mb"
            ] = mb
            return cfg

        project_paths.update_config(_update)

    _set_ram(1234)
    assert backend.config.ram_limit_mb == 1234
    _set_ram(4096)
    assert backend.config.ram_limit_mb == 4096  # same instance sees the new value


def test_backend_library_cache_invalidates_on_trusted_dir_change(project_paths) -> None:
    """The library-discovery cache is keyed on the (now live) trusted dirs, so a
    config change to the trusted dirs is not masked by a stale cache."""
    lib_a = project_paths.root / "libs_a"
    lib_b = project_paths.root / "libs_b"
    lib_a.mkdir()
    lib_b.mkdir()
    backend = WolframScriptBackend(project_paths)

    def _set_dirs(dirs):
        def _update(cfg):
            cfg.setdefault("capabilities", {}).setdefault("mathematica", {})[
                "trusted_library_dirs"
            ] = [str(d) for d in dirs]
            return cfg

        project_paths.update_config(_update)

    _set_dirs([lib_a])
    asyncio.run(backend.list_libraries())  # primes the cache under libs_a
    assert backend._library_cache_dirs == [lib_a.resolve()]
    _set_dirs([lib_a, lib_b])
    asyncio.run(backend.list_libraries())  # dirs changed -> cache rebuilt
    assert backend._library_cache_dirs == [lib_a.resolve(), lib_b.resolve()]


def test_injected_config_pins_and_does_not_reload(project_paths) -> None:
    """An explicitly injected config is authoritative (not re-derived from disk)."""
    backend = WolframScriptBackend(
        project_paths, MathematicaConfig(enabled=True, ram_limit_mb=7)
    )

    def _update(cfg):
        cfg.setdefault("capabilities", {}).setdefault("mathematica", {})[
            "ram_limit_mb"
        ] = 9999
        return cfg

    project_paths.update_config(_update)
    assert backend.config.ram_limit_mb == 7  # injected value pinned, disk ignored


# --------------------------------------------------------------------------- #
# License / activation classification                                         #
# --------------------------------------------------------------------------- #

#: What an unactivated Wolfram install writes to stderr before exiting 255.
_LICENSE_STDERR = "Your Wolfram product is not activated or is experiencing a license-related problem."

#: wolframscript's ordinary stderr chatter on this class of host. It accompanies
#: an ``Exit[255]`` from evaluated code — the other producer of a 255 exit — and
#: carries no license vocabulary.
_NON_LICENSE_EXIT_STDERR = (
    "Failed to open configuaration file at path: /home/u/.config/Wolfram/"
    "WolframScript/WolframScript.conf\n"
) * 4


#: A licensing block in the shape the FlexNet-based licensing layer prints it:
#: the fault, then the license file's location and the install's serial number.
#: Captured from an expired Maple 2026 install (tests/unit/compute/
#: test_compute_maple.py holds it verbatim); the two identifier lines are what
#: must not reach an agent from either CAS.
_LICENSE_STDERR_WITH_IDENTIFIERS = (
    "Your Wolfram product is not activated or is experiencing a license-related problem.\n"
    "License path:  /usr/local/Wolfram/licensing/mathpass:\n"
    "FlexNet Licensing error:-10,32\n"
    "SN=H34QJ2WJ8M56R9RR\n"
)


def _license_backend(project_paths, **overrides) -> WolframScriptBackend:
    config = MathematicaConfig(ram_limit_mb=0, sandbox_enabled=False, **overrides)
    return WolframScriptBackend(project_paths, config)


def _install_spawn(monkeypatch, backend, processes) -> list[tuple]:
    """Serve ``processes`` in order to successive spawns; record each command."""
    recorded: list[tuple] = []
    queue = list(processes)

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        recorded.append(command)
        return queue.pop(0)

    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
    return recorded


def _record_drains(monkeypatch, backend) -> list[None]:
    """Every kernel-pool drain the backend performs, so a test can assert one
    did not happen."""
    drains: list[None] = []
    inner = backend.drain_kernel_pool

    async def counted() -> None:
        drains.append(None)
        await inner()

    monkeypatch.setattr(backend, "drain_kernel_pool", counted)
    return drains


@pytest.mark.asyncio
async def test_one_license_shaped_failure_is_reported_but_not_recorded(
    project_paths, monkeypatch
) -> None:
    """Exit 255 with the activation text is what an unlicensed install produces,
    and it is also what a kernel killed before it finished loading produces.
    One occurrence cannot tell them apart, so it names both and records
    nothing — a killed kernel must not disable a licensed install."""
    backend = _license_backend(project_paths)
    drains = _record_drains(monkeypatch, backend)
    _install_spawn(
        monkeypatch,
        backend,
        [_FakeProcess(stdout="", stderr=_LICENSE_STDERR, returncode=255)],
    )

    result = await backend.evaluate("1+1")

    assert result.success is False
    assert result.error == (
        f"Wolfram exited without evaluating anything, reporting: {_LICENSE_STDERR} "
        "An unlicensed installation looks like this, and so does a kernel killed "
        "before it finished starting. Run the call again — a second failure of "
        "the same shape is recorded as a licensing problem."
    )
    assert backend.license_health()["status"] == "unknown"
    assert drains == []


@pytest.mark.asyncio
async def test_a_second_consecutive_license_failure_is_recorded_and_drains(
    project_paths, monkeypatch
) -> None:
    backend = _license_backend(project_paths)
    drains = _record_drains(monkeypatch, backend)
    _install_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(stdout="", stderr=_LICENSE_STDERR, returncode=255),
            _FakeProcess(stdout="", stderr=_LICENSE_STDERR, returncode=255),
        ],
    )

    await backend.evaluate("1+1")
    result = await backend.evaluate("2+2")

    assert result.success is False
    assert "not licensed" in result.error
    assert "retrying does not help" in result.error
    assert _LICENSE_STDERR in result.error
    health = backend.license_health()
    assert health["status"] == "license_error"
    assert health["detail"] == _LICENSE_STDERR
    assert health["checked_at"]
    assert len(drains) == 1


@pytest.mark.asyncio
async def test_a_verdict_recorded_in_a_call_names_the_route_the_call_ran(
    project_paths, monkeypatch
) -> None:
    """The store's entry for the call's signature is replaced while each call
    runs. The verdict the second call records names the route that call ran
    through, and a read outside a call, which reads the entry, retires it."""
    from openphysics.capabilities import mathematica as mathematica_module

    backend = _license_backend(project_paths)
    inputs = mathematica_module._WolframRouteInputs(
        launcher_command=("/route-a/wolframscript",),
        signature=("verdict-in-a-call",),
        explicit=True,
    )
    monkeypatch.setattr(mathematica_module, "_route_inputs", lambda config: inputs)
    routes = [
        mathematica_module._ResolvedWolframRoute(
            command=(f"/route-{name}/wolframscript",),
            identity=None,
            fallback_used=False,
            explicit=True,
        )
        for name in ("a", "b", "c")
    ]
    mathematica_module._install_route_for_tests(
        backend, routes[0], signature=inputs.signature
    )
    launched: list[str] = []

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        launched.append(command[0])
        mathematica_module._install_route_for_tests(
            backend, routes[len(launched)], signature=inputs.signature
        )
        return _FakeProcess(stdout="", stderr=_LICENSE_STDERR, returncode=255)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    await backend.evaluate("1+1")
    await backend.evaluate("2+2")

    assert launched == ["/route-a/wolframscript", "/route-b/wolframscript"]
    verdict = backend._license_verdict
    assert verdict is not None and verdict.status == "license_error"
    assert verdict.route_key == ("/route-b/wolframscript",)
    assert backend.license_health()["status"] == "unknown"


@pytest.mark.asyncio
async def test_a_call_that_ran_between_two_failures_resets_the_count(
    project_paths, monkeypatch
) -> None:
    """The two strikes are consecutive ones. A call the kernel actually ran is
    proof the install is licensed, so the failure after it is a first occurrence
    again and records nothing."""
    backend = _license_backend(project_paths)
    _install_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(stdout="", stderr=_LICENSE_STDERR, returncode=255),
            _FakeProcess(stdout=_capture_stdout(result="4")),
            _FakeProcess(stdout="", stderr=_LICENSE_STDERR, returncode=255),
        ],
    )

    await backend.evaluate("1+1")
    await backend.evaluate("2+2")
    third = await backend.evaluate("3+3")

    assert "Run the call again" in third.error
    # The successful call's own verdict, untouched: nothing recorded a failure.
    assert backend.license_health()["status"] == "ok"


def test_redaction_drops_only_the_installation_identifier_lines() -> None:
    redacted = _redact_license_identifiers(_LICENSE_STDERR_WITH_IDENTIFIERS)
    assert "SN=" not in redacted
    assert "License path:" not in redacted
    assert "mathpass" not in redacted
    # Everything that describes the fault survives verbatim.
    assert _LICENSE_STDERR in redacted
    assert "FlexNet Licensing error:-10,32" in redacted


def test_redaction_leaves_ordinary_kernel_output_alone() -> None:
    """Conservative by shape: a whole-line ``SN=<serial>`` and a line opening
    ``License path:`` go, and nothing else. Output that merely mentions either
    is kept."""
    text = "SN = 5\nSet::write: SN=x is protected\nSyntax::sntx: no license path: given"
    assert _redact_license_identifiers(text) == text
    assert _redact_license_identifiers("") == ""


@pytest.mark.asyncio
async def test_unclassified_license_output_is_redacted_before_the_agent_sees_it(
    project_paths, monkeypatch
) -> None:
    """A non-zero exit that is not the licensing one attributes the launcher's
    own first line rather than adopting it, and a licensing block arriving that
    way must reach the caller without the install's serial number or
    license-file path."""
    backend = _license_backend(project_paths)
    _install_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(
                stdout="", stderr=_LICENSE_STDERR_WITH_IDENTIFIERS, returncode=1
            )
        ],
    )

    result = await backend.evaluate("1+1")

    assert result.success is False
    assert backend.license_health()["status"] == "unknown"  # genuinely unclassified
    # The diagnosis reaches the agent, as Wolfram's word rather than as ours.
    assert result.error == (
        f"wolframscript exited with code 1. Wolfram reported: {_LICENSE_STDERR}"
    )
    assert "SN=" not in result.error
    assert "H34QJ2WJ8M56R9RR" not in result.error
    assert "License path:" not in result.error
    assert "mathpass" not in result.error


@pytest.mark.asyncio
async def test_classified_license_failure_carries_no_install_identifiers(
    project_paths, monkeypatch
) -> None:
    backend = _license_backend(project_paths)
    _install_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(
                stdout="", stderr=_LICENSE_STDERR_WITH_IDENTIFIERS, returncode=255
            ),
            _FakeProcess(
                stdout="", stderr=_LICENSE_STDERR_WITH_IDENTIFIERS, returncode=255
            ),
        ],
    )

    await backend.evaluate("1+1")  # the first is unconfirmed and records nothing
    result = await backend.evaluate("2+2")
    health = backend.license_health()

    assert health["status"] == "license_error"
    for surface in (result.error, health["detail"]):
        assert "SN=" not in surface
        assert "H34QJ2WJ8M56R9RR" not in surface
        assert "License path:" not in surface
        assert "mathpass" not in surface


@pytest.mark.asyncio
async def test_a_standing_verdict_does_not_refuse_the_next_call(
    project_paths, monkeypatch
) -> None:
    """A verdict is stamped from a signature a killed kernel also leaves, so it
    never refuses a call: every requested call runs, and the first one that
    succeeds clears a verdict that should not have stood. It is also what a user
    who has just activated their install needs — the call after the activation
    works, with no window to wait out."""
    backend = _license_backend(project_paths)
    recorded = _install_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(stdout="", stderr=_LICENSE_STDERR, returncode=255),
            _FakeProcess(stdout="", stderr=_LICENSE_STDERR, returncode=255),
            _FakeProcess(stdout=_capture_stdout(result="4")),
        ],
    )

    await backend.evaluate("1+1")
    await backend.evaluate("2+2")
    assert backend.license_health()["status"] == "license_error"

    third = await backend.evaluate("2+2")  # the install has since been activated

    assert len(recorded) == 3  # the standing verdict spawned nothing away
    assert third.success is True
    assert third.output == "4"
    assert backend.license_health()["status"] == "ok"


@pytest.mark.asyncio
async def test_license_verdict_expiry_returns_the_health_row_to_unknown(
    project_paths, monkeypatch
) -> None:
    """The verdict the dashboard's license row and the pool's warm-start
    suppression read ages out on its own."""
    backend = _license_backend(project_paths)
    recorded = _install_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(stdout="", stderr=_LICENSE_STDERR, returncode=255),
            _FakeProcess(stdout="", stderr=_LICENSE_STDERR, returncode=255),
            _FakeProcess(stdout=_capture_stdout(result="4")),
        ],
    )

    await backend.evaluate("1+1")
    await backend.evaluate("2+2")
    stale = backend._license_verdict
    backend._license_verdict = LicenseVerdict(
        status=stale.status,
        detail=stale.detail,
        checked_at=stale.checked_at,
        recorded_monotonic=stale.recorded_monotonic - _LICENSE_VERDICT_TTL_S - 1,
    )
    assert backend.license_health()["status"] == "unknown"

    result = await backend.evaluate("3+3")

    assert len(recorded) == 3
    assert result.success is True
    assert backend.license_health()["status"] == "ok"


@pytest.mark.asyncio
async def test_successful_call_clears_a_license_verdict(
    project_paths, monkeypatch
) -> None:
    backend = _license_backend(project_paths)
    _install_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(stdout="", stderr=_LICENSE_STDERR, returncode=255),
            _FakeProcess(stdout="", stderr=_LICENSE_STDERR, returncode=255),
            _FakeProcess(stdout=_capture_stdout(result="4")),
        ],
    )
    await backend.evaluate("1+1")
    await backend.evaluate("2+2")
    assert backend.license_health()["status"] == "license_error"

    result = await backend.evaluate("3+3")

    assert result.success is True
    assert backend.license_health()["status"] == "ok"
    assert backend.license_health()["detail"] is None


@pytest.mark.asyncio
async def test_exit_255_without_license_text_is_not_a_license_failure(
    project_paths, monkeypatch
) -> None:
    """``Exit[255]`` in evaluated code exits 255 with no license vocabulary; it
    must stay an ordinary failure and must not poison the verdict cache."""
    backend = _license_backend(project_paths)
    recorded = _install_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(stdout="", stderr=_NON_LICENSE_EXIT_STDERR, returncode=255),
            _FakeProcess(stdout=_capture_stdout(result="4")),
        ],
    )

    result = await backend.evaluate("Exit[255]")

    assert result.success is False
    assert "not licensed" not in result.error
    assert backend.license_health()["status"] == "unknown"

    assert (await backend.evaluate("2+2")).success is True
    assert len(recorded) == 2  # the next call still ran


@pytest.mark.asyncio
async def test_capture_payload_blocks_license_classification(
    project_paths, monkeypatch
) -> None:
    """A capture payload proves the kernel ran, so a non-zero exit afterwards is
    the evaluated code's failure however its stderr reads."""
    backend = _license_backend(project_paths)
    _install_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(
                stdout=_capture_stdout(result="$Failed"),
                stderr=_LICENSE_STDERR,
                returncode=255,
            )
        ],
    )

    result = await backend.evaluate('Print["license"]; Exit[255]')

    assert result.success is False
    assert "not licensed" not in result.error
    assert backend.license_health()["status"] == "ok"


@pytest.mark.asyncio
async def test_ordinary_nonzero_exit_is_not_a_license_failure(
    project_paths, monkeypatch
) -> None:
    backend = _license_backend(project_paths)
    _install_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(
                stdout="", stderr="Syntax::sntx: something went wrong", returncode=1
            )
        ],
    )

    result = await backend.evaluate("1+")

    assert result.success is False
    assert "not licensed" not in result.error
    assert backend.license_health()["status"] == "unknown"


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
    """The window a ``license_error`` verdict stands for, and the same window
    the daemon reads the persisted copy of that verdict under.
    Named as a literal here because every other test spends the constant
    symbolically, so a drift in the value alone moves no assertion.

    One constant, in ``capabilities/base.py``: writer and readers cannot drift
    into disagreeing about whether a verdict still stands."""
    from openphysics.capabilities.base import LICENSE_VERDICT_TTL_S as _SHARED_TTL_S

    assert _LICENSE_VERDICT_TTL_S == 60.0
    assert _LICENSE_VERDICT_TTL_S is _SHARED_TTL_S


@pytest.mark.asyncio
async def test_capability_exposes_license_health(project_paths, monkeypatch) -> None:
    capability = MathematicaCapability(
        project_paths, MathematicaConfig(ram_limit_mb=0, sandbox_enabled=False)
    )
    assert capability.license_health() == {
        "status": "unknown",
        "detail": None,
        "checked_at": None,
    }
    _install_spawn(
        monkeypatch,
        capability.backend,
        [
            _FakeProcess(stdout="", stderr=_LICENSE_STDERR, returncode=255),
            _FakeProcess(stdout="", stderr=_LICENSE_STDERR, returncode=255),
        ],
    )

    await capability.evaluate("1+1")
    await capability.evaluate("2+2")

    assert capability.license_health()["status"] == "license_error"
    assert capability.license_health()["detail"] == _LICENSE_STDERR


# --------------------------------------------------------------------------- #
# A non-zero exit with no payload: observed facts, no verdict                 #
# --------------------------------------------------------------------------- #


#: What wolframscript prints when its kernel is killed mid-call. Observed on
#: this host (kernel 13.2.1) by sending SIGKILL to the ``WolframKernel`` child
#: of a running ``wolframscript``: exit 137, empty stdout, and this one line —
#: 47 bytes — on stderr. The launcher reports a dead link in licensing
#: vocabulary, which is why the report attributes the sentence to Wolfram
#: instead of adopting it.
_KERNEL_DEATH_STDERR = "The product exited because of a license error."

#: The other wording the launcher reports a dead link in. Observed on this host
#: through the capability path, on a kill that differed from the one above in
#: nothing but the memory watch — so which of the two arrives is not something a
#: caller can predict, and both have to be read.
_CONNECTION_CLOSED_STDERR = "Connection closed by WolframKernel."

#: 128 + SIGKILL, the way a launcher reports a child it did not outlive.
_SIGKILL_EXIT_CODE = 137


def _kernel_death_backend(project_paths, *, ram_limit_mb, controller=None):
    return WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=False,
            trusted_library_dirs=[],
            restricted_symbols=[],
            ram_limit_mb=ram_limit_mb,
        ),
        process_controller=controller,  # type: ignore[arg-type]
    )


def test_signal_exit_codes_are_read_as_signals_and_nothing_else() -> None:
    """The two conventions, and the range that keeps the reported number a real
    signal: 129-159 is 128 + signals 1-31, and 255 — the license exit — is an
    ordinary exit code that stays on the generic path."""
    assert _signal_from_returncode(-9) == 9
    assert _signal_from_returncode(_SIGKILL_EXIT_CODE) == 9
    assert _signal_from_returncode(129) == 1
    assert _signal_from_returncode(159) == 31
    assert _signal_from_returncode(160) is None
    assert _signal_from_returncode(255) is None
    assert _signal_from_returncode(128) is None
    assert _signal_from_returncode(1) is None
    assert _signal_from_returncode(0) is None
    assert _signal_from_returncode(None) is None


@pytest.mark.asyncio
async def test_a_killed_kernel_is_reported_as_one_with_the_memory_it_reached(
    project_paths, monkeypatch
) -> None:
    """The papercut: an OOM-killed ``WolframKernel`` makes wolframscript
    print a license line, and the run reads as a licensing fault with no
    mention of memory. The peak the watch saw is what tells the two apart."""
    controller = _FakeProcessController(peak_bytes=6144 * 1024 * 1024)
    backend = _kernel_death_backend(
        project_paths, ram_limit_mb=8192, controller=controller
    )
    _install_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(
                stdout="",
                stderr=_KERNEL_DEATH_STDERR,
                returncode=_SIGKILL_EXIT_CODE,
            )
        ],
    )

    result = await backend.evaluate("1+1")

    assert result.success is False
    assert result.error == (
        "The Wolfram kernel exited without completing (signal 9, SIGKILL). Peak "
        "memory 6144.0 MiB against the 8192 MiB limit. Wolfram reported: The "
        "product exited because of a license error."
    )
    assert backend.license_health()["status"] == "unknown"


@pytest.mark.asyncio
async def test_a_killed_kernel_with_no_memory_watch_says_so(
    project_paths, monkeypatch
) -> None:
    """``ram_limit_mb`` at zero runs no watch, so there is no reading to report
    and the message says so rather than implying one was taken."""
    backend = _kernel_death_backend(project_paths, ram_limit_mb=0)
    _install_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(
                stdout="",
                stderr=_KERNEL_DEATH_STDERR,
                returncode=_SIGKILL_EXIT_CODE,
            )
        ],
    )

    result = await backend.evaluate("1+1")

    assert result.success is False
    assert result.error == (
        "The Wolfram kernel exited without completing (signal 9, SIGKILL). No "
        "memory reading was taken for this call. Wolfram reported: The product "
        "exited because of a license error."
    )
    assert backend.license_health()["status"] == "unknown"


@pytest.mark.asyncio
async def test_a_kernel_python_saw_die_of_a_signal_reads_the_same(
    project_paths, monkeypatch
) -> None:
    """A negative return code is Python's own report of a signal."""
    backend = _kernel_death_backend(project_paths, ram_limit_mb=0)
    _install_spawn(
        monkeypatch,
        backend,
        [_FakeProcess(stdout="", stderr=_KERNEL_DEATH_STDERR, returncode=-9)],
    )

    result = await backend.evaluate("1+1")

    assert "exited without completing (signal 9, SIGKILL)" in result.error


@pytest.mark.asyncio
async def test_a_negative_return_code_needs_no_corroboration_on_stderr(
    project_paths, monkeypatch
) -> None:
    """An ``Exit[n]`` can never produce a negative return code, so Python's own
    report of a signal stands on its own — a SIGKILLed launcher writes nothing
    at all, and the classifier this replaced reported it generically."""
    backend = _kernel_death_backend(project_paths, ram_limit_mb=0)
    _install_spawn(
        monkeypatch,
        backend,
        [_FakeProcess(stdout="", stderr="", returncode=-11)],
    )

    result = await backend.evaluate("1+1")

    assert result.error == (
        "The Wolfram kernel exited without completing (signal 11, SIGSEGV). No "
        "memory reading was taken for this call."
    )
    assert backend.license_health()["status"] == "unknown"


@pytest.mark.asyncio
async def test_a_signal_exit_with_a_reading_and_a_silent_launcher(
    project_paths, monkeypatch
) -> None:
    """The memory template with nothing to attribute: no dangling "Wolfram
    reported:" is left behind."""
    controller = _FakeProcessController(peak_bytes=6144 * 1024 * 1024)
    backend = _kernel_death_backend(
        project_paths, ram_limit_mb=8192, controller=controller
    )
    _install_spawn(
        monkeypatch,
        backend,
        [_FakeProcess(stdout="", stderr="", returncode=-9)],
    )

    result = await backend.evaluate("1+1")

    assert result.error == (
        "The Wolfram kernel exited without completing (signal 9, SIGKILL). Peak "
        "memory 6144.0 MiB against the 8192 MiB limit."
    )


@pytest.mark.asyncio
async def test_a_dead_link_the_launcher_words_as_a_closed_connection(
    project_paths, monkeypatch
) -> None:
    """The other half of the corroboration, and not a hypothetical one: the
    launcher picks between this wording and the licensing sentence on nothing
    the caller controls, so a call reaching this branch is an ordinary kill
    rather than an exotic one."""
    backend = _kernel_death_backend(project_paths, ram_limit_mb=0)
    _install_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(
                stdout="",
                stderr=_CONNECTION_CLOSED_STDERR,
                returncode=_SIGKILL_EXIT_CODE,
            )
        ],
    )

    result = await backend.evaluate("1+1")

    assert result.error == (
        "The Wolfram kernel exited without completing (signal 9, SIGKILL). No "
        "memory reading was taken for this call. Wolfram reported: Connection "
        "closed by WolframKernel."
    )
    assert backend.license_health()["status"] == "unknown"


@pytest.mark.asyncio
async def test_a_signal_number_outside_the_enum_is_named_as_the_number(
    project_paths, monkeypatch
) -> None:
    """``_signal_from_returncode`` bounds its answer at the standard signals, so
    a negative code whose magnitude exceeds that bound needs the magnitude read
    off directly — and the mnemonic has no entry to offer for it."""
    backend = _kernel_death_backend(project_paths, ram_limit_mb=0)
    _install_spawn(
        monkeypatch,
        backend,
        [_FakeProcess(stdout="", stderr="", returncode=-40)],
    )

    result = await backend.evaluate("1+1")

    assert result.error == (
        "The Wolfram kernel exited without completing (signal 40, 40). No "
        "memory reading was taken for this call."
    )


def test_a_signal_is_named_by_its_mnemonic_or_by_its_number() -> None:
    assert _signal_name(9) == "SIGKILL"
    assert _signal_name(11) == "SIGSEGV"
    assert _signal_name(40) == "40"


@pytest.mark.asyncio
async def test_the_license_exit_code_still_takes_the_license_path(
    project_paths, monkeypatch
) -> None:
    """Exit 255 is not in the signal range, so the same stderr line still
    classifies as the licensing failure it is, verdict and all — on the second
    consecutive occurrence, which is when a verdict is stamped."""
    backend = _kernel_death_backend(project_paths, ram_limit_mb=0)
    _install_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(stdout="", stderr=_KERNEL_DEATH_STDERR, returncode=255),
            _FakeProcess(stdout="", stderr=_KERNEL_DEATH_STDERR, returncode=255),
        ],
    )

    await backend.evaluate("1+1")
    result = await backend.evaluate("2+2")

    assert "not licensed" in result.error
    assert "exited without completing" not in result.error
    assert backend.license_health()["status"] == "license_error"


@pytest.mark.asyncio
async def test_a_signal_exit_that_still_captured_a_payload_is_not_a_kernel_death(
    project_paths, monkeypatch
) -> None:
    """The wrapper ran and reported, so whatever killed the launcher afterwards
    did not cost the call its result."""
    backend = _kernel_death_backend(project_paths, ram_limit_mb=0)
    _install_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(
                stdout=_capture_stdout(result="42"),
                stderr="",
                returncode=_SIGKILL_EXIT_CODE,
            )
        ],
    )

    result = await backend.evaluate("1+1")

    assert "exited without completing" not in (result.error or "")


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_code", [137, 140])
async def test_a_deliberate_exit_in_the_signal_range_is_not_a_kernel_death(
    project_paths, monkeypatch, exit_code
) -> None:
    """``Exit[137]`` and ``Exit[140]`` in evaluated code exit with a signal's
    code and both streams empty — observed on this host, kernel 13.2.1 — so the
    exit code alone cannot tell them from a launcher whose kernel was killed.
    The launcher's own stderr line is what does, the way license vocabulary
    separates a license failure from an ``Exit[255]``."""
    controller = _FakeProcessController(peak_bytes=6144 * 1024 * 1024)
    backend = _kernel_death_backend(
        project_paths, ram_limit_mb=8192, controller=controller
    )
    _install_spawn(
        monkeypatch,
        backend,
        [_FakeProcess(stdout="", stderr="", returncode=exit_code)],
    )

    result = await backend.evaluate(f"Exit[{exit_code}]")

    assert result.success is False
    # Its code, and nothing else: no signal name, no memory clause, and no
    # dangling attribution for a launcher that wrote nothing.
    assert result.error == f"wolframscript exited with code {exit_code}."
    assert backend.license_health()["status"] == "unknown"


@pytest.mark.asyncio
async def test_a_deliberate_exit_beside_ordinary_stderr_chatter_stays_generic(
    project_paths, monkeypatch
) -> None:
    """The host chatter an ``Exit[n]`` can carry is not a dead kernel's line
    either, so the signal range plus a non-empty stderr is not enough."""
    backend = _kernel_death_backend(project_paths, ram_limit_mb=0)
    _install_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(
                stdout="", stderr=_NON_LICENSE_EXIT_STDERR, returncode=_SIGKILL_EXIT_CODE
            )
        ],
    )

    result = await backend.evaluate("Exit[137]")

    assert result.success is False
    assert "exited without completing" not in result.error
    assert backend.license_health()["status"] == "unknown"


@pytest.mark.asyncio
async def test_a_kernel_death_message_ends_in_a_full_stop(
    project_paths, monkeypatch
) -> None:
    """The message ends on the launcher's line, so a line without punctuation
    of its own would leave the sentence unterminated."""
    backend = _kernel_death_backend(project_paths, ram_limit_mb=0)
    _install_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(
                stdout="",
                stderr="The product exited because of a license error",
                returncode=_SIGKILL_EXIT_CODE,
            )
        ],
    )

    result = await backend.evaluate("1+1")

    assert result.error == (
        "The Wolfram kernel exited without completing (signal 9, SIGKILL). No "
        "memory reading was taken for this call. Wolfram reported: The product "
        "exited because of a license error."
    )


def test_a_detail_keeps_the_punctuation_it_has_and_is_given_what_it_lacks() -> None:
    assert _as_sentence("The product exited because of a license error.") == (
        "The product exited because of a license error."
    )
    assert _as_sentence("wolframscript exited with code 137") == (
        "wolframscript exited with code 137."
    )
    assert _as_sentence("Is it licensed?") == "Is it licensed?"
    assert _as_sentence("") == ""


# --------------------------------------------------------------------------- #
# Per-call config memo / concurrency ceiling                                  #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_evaluate_reads_the_project_config_once_per_call(
    project_paths, monkeypatch
) -> None:
    backend = WolframScriptBackend(  # no injected config -> reads config.json
        project_paths, process_controller=_FakeProcessController()
    )
    reads = {"count": 0}
    original = ProjectPaths.load_config

    def counting(self, *args, **kwargs):
        reads["count"] += 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(ProjectPaths, "load_config", counting)
    _install_spawn(
        monkeypatch,
        backend,
        [_FakeProcess(stdout=_capture_stdout(result="2")) for _ in range(2)],
    )

    assert (await backend.evaluate("1+1")).success is True
    assert reads["count"] == 1

    assert (await backend.evaluate("1+1")).success is True
    assert reads["count"] == 2  # the memo does not outlive one call


def test_max_concurrent_config_value_is_read_and_validated(project_paths) -> None:
    def _set(value):
        def _update(cfg):
            cfg.setdefault("capabilities", {}).setdefault("mathematica", {})[
                "max_concurrent"
            ] = value
            return cfg

        project_paths.update_config(_update)

    assert MathematicaConfig().max_concurrent == 4  # default
    _set(2)
    assert MathematicaConfig.from_project(project_paths).max_concurrent == 2
    _set(0)
    assert MathematicaConfig.from_project(project_paths).max_concurrent == 1  # floored
    _set(-7)
    assert MathematicaConfig.from_project(project_paths).max_concurrent == 1
    _set("not-a-number")
    assert MathematicaConfig.from_project(project_paths).max_concurrent == 4  # default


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

    def __init__(
        self, tracker: _ConcurrencyTracker, gate: asyncio.Event, stdout: str
    ) -> None:
        super().__init__(stdout=stdout)
        self._tracker = tracker
        self._gate = gate
        self.stdout = _GatedStream(self)

    async def _await_gate(self) -> None:
        try:
            await self._gate.wait()
        finally:
            self._tracker.leave()

    async def communicate(self) -> tuple[bytes, bytes]:
        try:
            await self._gate.wait()
        finally:
            self._tracker.leave()
        return self._stdout, self._stderr


@pytest.mark.asyncio
async def test_concurrent_evaluations_are_capped_at_max_concurrent(
    project_paths, monkeypatch
) -> None:
    backend = _license_backend(project_paths, max_concurrent=3)
    tracker = _ConcurrencyTracker()
    gate = asyncio.Event()

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        tracker.enter()
        return _GatedProcess(tracker, gate, _capture_stdout(result="ok"))

    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")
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
    collects it — the shape a pooled kernel has while it waits for its payload.

    Reads the delivered payload inside ``communicate``, which is where the real
    kernel reads it and before the backend cleans the file up."""

    def __init__(
        self,
        payload_path: Path | None = None,
        *,
        stdout: str = "",
        stderr: str = "",
        exit_code: int = 0,
        pid: int = 4321,
    ) -> None:
        super().__init__(stdout=stdout, stderr=stderr, returncode=None, pid=pid)  # type: ignore[arg-type]
        self.payload_path = payload_path
        self.delivered: str | None = None
        #: The program its spawn handed the launcher.
        self.program: str | None = None
        self._exit_code = exit_code
        self.exited = asyncio.Event()
        # The backend drains the streams rather than calling ``communicate``, so
        # the payload read happens on the first read — where the real kernel
        # does it, and before the backend cleans the payload file up.
        self.stdout = _FakeStream([self._stdout], on_first_read=self._collect_payload)

    def _collect_payload(self) -> None:
        if self.payload_path is not None and self.payload_path.exists():
            self.delivered = self.payload_path.read_text(encoding="utf-8")
        self.returncode = self._exit_code
        self.exited.set()

    async def communicate(self) -> tuple[bytes, bytes]:
        await asyncio.sleep(0)
        self._collect_payload()
        return self._stdout, self._stderr

    async def wait(self) -> int:
        await self.exited.wait()
        return self.returncode

    def expire(self, code: int = 1) -> None:
        """The kernel's own wait ran out and it exited — what the standing pool
        watches for."""
        self.returncode = code
        self.exited.set()


_PAYLOAD_PATH_RE = re.compile(r'"([^"]*_pool_payload_[0-9]+-[0-9]+-[0-9a-f]+\.wl)"')


def _install_pool_spawn(
    monkeypatch,
    backend,
    *,
    stdout: str,
    license_stderr: str = "",
    unlicensed_pool: bool = False,
):
    """Serve every spawn a ``_WarmProcess``; record ``(command, process)``.

    A pooled kernel's argv ends in the bootstrap naming its own payload path, so
    the payload path is read back out of the command the backend passed.
    ``license_stderr`` makes the call's own kernel report an unlicensed install;
    ``unlicensed_pool`` makes the pooled kernels report it too, which is what a
    pool standing on an install that lost its license looks like."""
    created: list[tuple[list[str], _WarmProcess]] = []

    async def fake_spawn(*command, stdout_=None, stderr=None, env=None, **kwargs):
        match = _PAYLOAD_PATH_RE.search(command[-1]) if command else None
        payload_path = Path(match.group(1)) if match else None
        if license_stderr and (payload_path is None or unlicensed_pool):
            process = _WarmProcess(
                payload_path, stdout="", stderr=license_stderr, exit_code=255
            )
        else:
            process = _WarmProcess(payload_path, stdout=stdout)
        process.program = _program_of(command)
        created.append((list(command), process))
        return process

    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
    return created


@pytest.mark.asyncio
async def test_an_unclaimed_demand_kernel_releases_its_directory_at_expiry(project_paths, monkeypatch):
    backend = _pooled_backend(project_paths, enabled=True, count=1)
    _install_pool_spawn(monkeypatch, backend, stdout=_capture_stdout(result="2"))
    await backend.evaluate("1+1")
    await _settle()
    pool = backend._kernel_pool
    warm, = pool._idle
    directory = warm.temporary_directory
    assert directory.is_dir()
    assert set(directory.parent.iterdir()) == {directory}
    watcher = warm.watcher
    warm.process.expire()
    await watcher
    await asyncio.gather(*pool._reaps)
    assert not directory.exists()
    assert pool.idle_count == 0


async def _settle() -> None:
    """Let the pool's background refills run to completion."""
    for _ in range(60):
        await asyncio.sleep(0)


def _pooled_backend(project_paths, **pool_kwargs) -> WolframScriptBackend:
    config = MathematicaConfig(
        ram_limit_mb=0,
        sandbox_enabled=False,
        kernel_pool=KernelPoolConfig(**pool_kwargs),
    )
    return WolframScriptBackend(project_paths, config)


def test_kernel_pool_is_off_by_default() -> None:
    assert MathematicaConfig().kernel_pool == KernelPoolConfig(
        enabled=False, always_on=False, count=4, idle_timeout_seconds=900, poll_hz=20.0
    )
    assert DEFAULT_CONFIG["capabilities"]["mathematica"]["kernel_pool"] == {
        "enabled": False,
        "always_on": False,
        "count": 4,
        "idle_timeout_seconds": 900,
        "poll_hz": 20,
    }


def test_kernel_pool_config_values_are_read_and_validated(project_paths) -> None:
    def _set(value):
        def _update(cfg):
            cfg.setdefault("capabilities", {}).setdefault("mathematica", {})[
                "kernel_pool"
            ] = value
            return cfg

        project_paths.update_config(_update)

    def _pool():
        return MathematicaConfig.from_project(project_paths).kernel_pool

    _set(
        {
            "enabled": True,
            "always_on": True,
            "count": 2,
            "idle_timeout_seconds": 60,
            "poll_hz": 5,
        }
    )
    assert _pool() == KernelPoolConfig(
        enabled=True, always_on=True, count=2, idle_timeout_seconds=60, poll_hz=5.0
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
    _set({"enabled": True, "poll_hz": 2.5})
    assert _pool().poll_hz == 2.5  # a fraction of a check per second is kept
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
        monkeypatch, backend, stdout=_capture_stdout(result="2")
    )

    result = await backend.evaluate("1+1")
    await _settle()

    assert result.success is True
    assert len(created) == 1  # the call's own kernel, and nothing warmed
    command, process = created[0]
    assert command[:2] == ["/usr/bin/wolframscript", "-file"]
    assert _CAPTURE_START_MARKER in process.program  # the call's own program
    assert "_pool_payload_" not in process.program
    assert backend._kernel_pool.idle_count == 0


@pytest.mark.asyncio
async def test_pooled_kernel_receives_the_program_an_unpooled_call_hands_its_launcher(
    project_paths, monkeypatch
) -> None:
    """Start-equivalence: a pooled kernel is spawned on a bootstrap whose argv
    names only its own payload path, and the code delivered to that path is the
    program the unpooled call would have handed its own launcher."""
    unpooled = _pooled_backend(project_paths, enabled=False)
    unpooled_created = _install_pool_spawn(
        monkeypatch, unpooled, stdout=_capture_stdout(result="2")
    )
    await unpooled.evaluate("1+1")
    expected_code = unpooled_created[0][1].program
    assert expected_code is not None and _CAPTURE_START_MARKER in expected_code

    backend = _pooled_backend(project_paths, enabled=True, count=1)
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_capture_stdout(result="2")
    )
    await backend.evaluate("1+1")  # pool empty: starts its own kernel, warms one
    await _settle()
    assert backend._kernel_pool.idle_count == 1

    warm_command, warm_process = created[-1]
    assert warm_command[:2] == ["/usr/bin/wolframscript", "-code"]
    bootstrap = warm_command[2]
    assert "FileExistsQ" in bootstrap and "Get[" in bootstrap
    assert str(warm_process.payload_path) in bootstrap
    assert _CAPTURE_START_MARKER not in bootstrap  # no call code in argv

    result = await backend.evaluate("1+1")

    assert result.success is True
    assert warm_process.delivered == expected_code
    assert not warm_process.payload_path.exists()  # cleaned up after the call
    assert tuple(result.command) == tuple(warm_command)


@pytest.mark.asyncio
async def test_pool_serves_a_warm_kernel_then_refills_it(
    project_paths, monkeypatch
) -> None:
    backend = _pooled_backend(project_paths, enabled=True, count=2)
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_capture_stdout(result="ok")
    )

    await backend.evaluate("1+1")  # pool empty: cold start, then warms two
    await _settle()
    assert backend._kernel_pool.idle_count == 2
    assert len(created) == 3
    warmed = [process for _command, process in created[1:]]

    result = await backend.evaluate("2+2")

    assert result.success is True
    served = [process for process in warmed if process.delivered is not None]
    assert len(served) == 1  # exactly one warm kernel took the call

    await _settle()

    assert backend._kernel_pool.idle_count == 2  # the vacancy was refilled
    assert len(created) == 4  # exactly one replacement was started
    assert served[0] not in [warm.process for warm in backend._kernel_pool._idle]


@pytest.mark.asyncio
async def test_a_pooled_kernel_is_discarded_after_one_use(
    project_paths, monkeypatch
) -> None:
    backend = _pooled_backend(project_paths, enabled=True, count=1)
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_capture_stdout(result="ok")
    )

    await backend.evaluate("1+1")
    await _settle()
    warm = created[-1][1]
    assert backend._kernel_pool._idle[0].process is warm

    await backend.evaluate("2+2")
    await _settle()

    assert warm.delivered is not None  # it served the call
    assert backend._kernel_pool.idle_count == 1
    assert backend._kernel_pool._idle[0].process is not warm  # never handed out twice


@pytest.mark.asyncio
async def test_pool_never_holds_more_kernels_than_count(
    project_paths, monkeypatch
) -> None:
    backend = _pooled_backend(project_paths, enabled=True, count=2)
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_capture_stdout(result="ok")
    )

    for index in range(6):
        await backend.evaluate(f"{index}+1")
        await _settle()
        assert backend._kernel_pool.idle_count <= 2

    assert backend._kernel_pool.idle_count == 2
    # One cold start (empty pool) + five served warm + a replacement for each of
    # the six vacancies the burst opened.
    assert len(created) == 1 + 2 + 5


def _pool_spawns(created) -> int:
    """How many of the spawns started a pooled kernel rather than serving a
    call, told apart by the payload path only a pool bootstrap carries."""
    return len(
        [1 for command, _p in created if _PAYLOAD_PATH_RE.search(command[-1])]
    )


@pytest.mark.asyncio
async def test_a_confirmed_license_failure_drains_the_pool(
    project_paths, monkeypatch
) -> None:
    backend = _pooled_backend(project_paths, enabled=True, count=2)
    created = _install_pool_spawn(
        monkeypatch,
        backend,
        stdout=_capture_stdout(result="ok"),
        license_stderr=_LICENSE_STDERR,
        unlicensed_pool=True,
    )

    first = await backend.evaluate("1+1")  # the cold start fails to be licensed
    await _settle()

    # One occurrence is not a verdict, so the pool it left filling stands.
    assert first.success is False
    assert backend.license_health()["status"] == "unknown"
    assert backend._kernel_pool.idle_count == 2

    result = await backend.evaluate("2+2")  # the warm kernel fails the same way
    await _settle()

    assert result.success is False
    assert backend.license_health()["status"] == "license_error"
    assert backend._kernel_pool.idle_count == 0
    warmed = [
        process
        for command, process in created
        if _PAYLOAD_PATH_RE.search(command[-1])
    ]
    assert warmed and all(
        process.killed or process.delivered is not None for process in warmed
    )


@pytest.mark.asyncio
async def test_drain_kills_every_pooled_kernel(project_paths, monkeypatch) -> None:
    capability = MathematicaCapability(
        project_paths,
        MathematicaConfig(
            ram_limit_mb=0,
            sandbox_enabled=False,
            kernel_pool=KernelPoolConfig(enabled=True, count=2),
        ),
    )
    created = _install_pool_spawn(
        monkeypatch, capability.backend, stdout=_capture_stdout(result="ok")
    )

    await capability.evaluate("1+1")
    await _settle()
    warmed = [process for _command, process in created[1:]]
    payload_paths = [process.payload_path for process in warmed]
    assert len(warmed) == 2

    await capability.drain_kernel_pool()

    assert capability.backend._kernel_pool.idle_count == 0
    assert all(process.killed for process in warmed)
    assert not any(path.exists() for path in payload_paths if path is not None)


# --------------------------------------------------------------------------- #
# A discarded pooled kernel's process tree is stopped, once                   #
# --------------------------------------------------------------------------- #


_POOL_SIGNATURE = ("/usr/bin/wolframscript",)
_OTHER_SIGNATURE = ("/opt/other/wolframscript",)


async def _filled_pool(backend, *, count: int = 2):
    """A pool holding ``count`` real stand-in kernels, filled by a first call."""
    from openphysics.capabilities.mathematica import _KernelPool

    pool = _KernelPool()
    pool.claim(
        _POOL_SIGNATURE,
        count=count,
        idle_timeout=600,
        standing=False,
        spawn=lambda: backend._spawn_warm_kernel(_POOL_SIGNATURE),
    )
    deadline = time.monotonic() + 10
    while pool.idle_count < count:
        assert time.monotonic() < deadline, "the pool did not fill"
        await asyncio.sleep(0.01)
    return pool


def _discard_claim(pool, backend, signature=_POOL_SIGNATURE) -> None:
    pool.claim(
        signature,
        count=0,
        idle_timeout=600,
        standing=False,
        spawn=lambda: backend._spawn_warm_kernel(signature),
    )


async def _discard_by_closed_window(pool, backend) -> None:
    pool._last_call = time.monotonic() - 601
    _discard_claim(pool, backend)


async def _discard_by_another_argv_in_claim(pool, backend) -> None:
    _discard_claim(pool, backend, _OTHER_SIGNATURE)


async def _discard_by_another_argv_in_prewarm(pool, backend) -> None:
    pool.prewarm(
        _OTHER_SIGNATURE,
        count=0,
        idle_timeout=600,
        spawn=lambda: backend._spawn_warm_kernel(_OTHER_SIGNATURE),
    )


async def _discard_by_an_outlived_window(pool, backend) -> None:
    for warm in pool._idle:
        warm.spawned_at = time.monotonic() - 601
    _discard_claim(pool, backend)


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
    dirs = [warm.temporary_directory for warm in pool._idle]
    assert all(path and (path / "held").exists() for path in dirs)
    assert all(warm.handle is not None for warm in pool._idle)

    await discard(pool, backend)
    await asyncio.gather(*pool._reaps, return_exceptions=True)

    await real_pool_kernels.assert_all_gone()
    assert all(not path.exists() for path in dirs)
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
    from openphysics.capabilities.mathematica import _KernelPool

    backend = _pooled_backend(project_paths, enabled=True)
    pool = _KernelPool()
    pool.claim(
        _POOL_SIGNATURE,
        count=1,
        idle_timeout=600,
        standing=False,
        spawn=lambda: backend._spawn_warm_kernel(_POOL_SIGNATURE),
    )
    refills = list(pool._refills)
    # Re-targeted before the refill lands: the kernel it brings is not wanted.
    _discard_claim(pool, backend, _OTHER_SIGNATURE)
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
    from openphysics.capabilities.mathematica import _KernelPool

    backend = _pooled_backend(project_paths, enabled=True)
    pool = _KernelPool()
    pool.claim(
        _POOL_SIGNATURE,
        count=1,
        idle_timeout=600,
        standing=False,
        spawn=lambda: backend._spawn_warm_kernel(_POOL_SIGNATURE),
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
async def test_kill_and_reap_leaves_the_kernel_collected(
    tmp_path, monkeypatch, stop: str
) -> None:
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

    warm = _stand_in_kernel(tmp_path, handle=handle)
    await warm.kill_and_reap()

    assert warm.process.returncode is not None
    assert stops == ([0.5] if handle is not None else [])


@pytest.mark.asyncio
async def test_a_pooled_kernel_whose_delivery_fails_is_stopped(
    project_paths, monkeypatch
) -> None:
    """Fails where a pooled kernel that could not be handed its payload is
    dropped while it still runs."""
    from openphysics.capabilities.mathematica import _WarmKernel

    backend = _pooled_backend(project_paths, enabled=True, count=1)
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_capture_stdout(result="ok")
    )
    await backend.evaluate("1+1")
    await _settle()
    parked = backend._kernel_pool._idle[0]
    directory = parked.temporary_directory
    assert directory.is_dir()
    warm = parked.process

    def failing_deliver(self, code: str) -> None:
        raise OSError("the runtime directory is not writable")

    monkeypatch.setattr(_WarmKernel, "deliver", failing_deliver)
    calls_before = len(created)

    result = await backend.evaluate("2+2")

    assert result.success is True
    assert warm.killed is True
    assert warm.returncode is not None
    assert warm.delivered is None
    assert not directory.exists()
    assert len(created) > calls_before  # the call started a kernel of its own


def test_a_drain_on_a_new_loop_after_a_reap_was_left_pending_on_a_loop_that_is_gone(
    tmp_path,
) -> None:
    """Fails where the pool keeps the reaps of a loop that is gone: ``drain``
    on the next loop then awaits a task of the other loop and raises."""
    from openphysics.capabilities.mathematica import _KernelPool

    pool = _KernelPool()
    old_loop = asyncio.new_event_loop()
    stale: list[asyncio.Task[None]] = []

    async def discard_on_the_old_loop() -> None:
        pool._sync_loop()
        pool._target = _POOL_SIGNATURE
        pool._idle.append(_stand_in_kernel(tmp_path))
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


def _stand_in_kernel(tmp_path, *, handle=None):
    from openphysics.capabilities.mathematica import _WarmKernel

    return _WarmKernel(
        process=_WarmProcess(),
        command=["wolframscript"],
        signature=_POOL_SIGNATURE,
        payload_path=tmp_path / "_pool_payload_stand_in.wl",
        handle=handle,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["no handle", "a stop that raises"])
async def test_a_kernel_the_tree_stop_cannot_reach_is_killed_itself_at_once(
    tmp_path, monkeypatch, stop: str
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

    reaped = _stand_in_kernel(tmp_path, handle=handle)
    task = asyncio.ensure_future(reaped.kill_and_reap())
    await asyncio.sleep(0)
    if handle is None:
        assert reaped.process.killed  # before the first suspension
    await task
    assert reaped.process.killed

    killed = _stand_in_kernel(tmp_path, handle=handle)
    killed.kill()
    assert killed.process.killed


@pytest.mark.asyncio
async def test_pooled_evaluations_still_obey_max_concurrent(
    project_paths, monkeypatch
) -> None:
    """The pool supplies kernels; ``max_concurrent`` still caps how many calls
    are inside a kernel at once."""
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            ram_limit_mb=0,
            sandbox_enabled=False,
            max_concurrent=2,
            kernel_pool=KernelPoolConfig(enabled=True, count=4),
        ),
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
            self._process._collect_payload()
            return self._process._stdout

    class _GatedWarmProcess(_WarmProcess):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            self.stdout = _GatedWarmStream(self)

    async def fake_spawn(*command, stdout=None, stderr=None, env=None, **kwargs):
        match = _PAYLOAD_PATH_RE.search(command[-1]) if command else None
        return _GatedWarmProcess(
            Path(match.group(1)) if match else None,
            stdout=_capture_stdout(result="ok"),
        )

    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    tasks = [asyncio.create_task(backend.evaluate(f"{index}+1")) for index in range(8)]
    # Pump until the gate is saturated rather than for a fixed number of turns:
    # how many turns the pool needs to fill both slots varies with scheduling.
    # Stop early if it ever overshoots, so the ``peak`` assertion below still
    # catches a cap that admits too many.
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and tracker.active < 2:
        await asyncio.sleep(0)

    assert tracker.active == 2
    assert tracker.peak == 2

    gate.set()
    results = await asyncio.gather(*tasks)

    assert all(result.success for result in results)
    assert tracker.peak == 2


def test_pool_bootstrap_wait_is_the_configured_window_at_the_configured_rate(
    project_paths,
) -> None:
    """The kernel's own wait is what holds the warm window when no call ever
    comes back: it is the configured idle timeout (plus the delivery margin a
    claim taken at the edge needs), checked at the configured rate."""
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            kernel_pool=KernelPoolConfig(
                enabled=True, idle_timeout_seconds=120, poll_hz=4
            )
        ),
    )
    payload = project_paths.wolfram_runtime_dir / "_pool_payload_deadbeef.wl"

    bootstrap = backend._pool_bootstrap_code(payload)

    assert f"codexPoolTicks < {(120 + _POOL_EXPIRY_GRACE_S) * 4}" in bootstrap
    assert "Pause[0.25]" in bootstrap
    assert f'Get["{payload}"]' in bootstrap
    assert "Exit[1]" in bootstrap  # a non-zero exit, so the run is not a success
    # It reports why it exited, so the exit is not read as an empty result.
    assert _POOL_EXPIRED_MESSAGE.format(seconds=120 + _POOL_EXPIRY_GRACE_S) in bootstrap


@pytest.mark.asyncio
async def test_a_standing_kernel_carries_the_same_finite_wait(
    project_paths, monkeypatch
) -> None:
    """``always_on`` changes who restarts a kernel, not how long one waits.

    The in-kernel tick budget is the whole orphan guarantee on this capability:
    a standing kernel whose host dies is holding a file nobody will write, and
    it is that bound — not the host — that ends the wait. So the bound is read
    off the argv the always-on spawn actually passed, and it is the same finite
    ``(idle_timeout + grace) * poll_hz`` a demand-started kernel gets."""
    backend = _pooled_backend(
        project_paths,
        enabled=True,
        always_on=True,
        count=2,
        idle_timeout_seconds=120,
        poll_hz=4,
    )
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_capture_stdout(result="ok")
    )

    backend.prewarm_kernel_pool()
    await _settle()

    assert len(created) == 2
    ticks = (120 + _POOL_EXPIRY_GRACE_S) * 4
    for command, _process in created:
        bootstrap = command[-1]
        assert f"While[codexPoolTicks < {ticks} &&" in bootstrap
        # The wait ends in an exit, so the kernel is gone rather than parked.
        assert "Exit[1]" in bootstrap
        assert (
            _POOL_EXPIRED_MESSAGE.format(seconds=120 + _POOL_EXPIRY_GRACE_S)
            in bootstrap
        )

    demand_started = _pooled_backend(
        project_paths, enabled=True, count=2, idle_timeout_seconds=120, poll_hz=4
    )
    assert f"While[codexPoolTicks < {ticks} &&" in demand_started._pool_bootstrap_code(
        project_paths.wolfram_runtime_dir / "_pool_payload_deadbeef.wl"
    )


def test_pool_bootstrap_wait_follows_the_default_window(project_paths) -> None:
    backend = WolframScriptBackend(
        project_paths, MathematicaConfig(kernel_pool=KernelPoolConfig(enabled=True))
    )

    bootstrap = backend._pool_bootstrap_code(
        project_paths.wolfram_runtime_dir / "_pool_payload_deadbeef.wl"
    )

    assert f"codexPoolTicks < {(900 + _POOL_EXPIRY_GRACE_S) * 20}" in bootstrap
    assert "Pause[0.05]" in bootstrap


@pytest.mark.asyncio
async def test_enabling_the_pool_starts_nothing_until_a_call(
    project_paths, monkeypatch
) -> None:
    """Greedy-off: an enabled pool holds no kernels until an evaluation asks for
    one. That first call starts its own kernel and leaves the pool filling."""
    backend = _pooled_backend(project_paths, enabled=True, count=2)
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_capture_stdout(result="ok")
    )

    backend.prewarm_kernel_pool()  # not always-on: nothing to start
    await _settle()

    assert created == []
    assert backend._kernel_pool.idle_count == 0

    await backend.evaluate("1+1")

    _cold_command, cold_process = created[0]
    assert _CAPTURE_START_MARKER in cold_process.program  # the call ran its own kernel
    await _settle()
    assert backend._kernel_pool.idle_count == 2  # and the pool filled behind it


@pytest.mark.asyncio
async def test_a_call_after_the_idle_window_is_a_first_call_again(
    project_paths, monkeypatch
) -> None:
    """The pool is warm for ``idle_timeout_seconds`` after the last call. A call
    that arrives later finds it drained, runs cold, and starts the fill again."""
    backend = _pooled_backend(
        project_paths, enabled=True, count=2, idle_timeout_seconds=900
    )
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_capture_stdout(result="ok")
    )

    await backend.evaluate("1+1")
    await _settle()
    warmed = [process for _command, process in created[1:]]
    assert len(warmed) == 2

    # The window passed with nothing calling.
    backend._kernel_pool._last_call = time.monotonic() - 901
    spawns_before = len(created)
    result = await backend.evaluate("2+2")
    await _settle()

    assert result.success is True
    assert all(process.killed for process in warmed)  # the stale pool was killed
    assert all(process.delivered is None for process in warmed)  # none served the call
    _cold_command, cold_process = created[spawns_before]
    assert _CAPTURE_START_MARKER in cold_process.program  # the call ran its own kernel
    assert backend._kernel_pool.idle_count == 2  # filled again behind it


@pytest.mark.asyncio
async def test_a_kernel_older_than_the_window_is_never_handed_a_call(
    project_paths, monkeypatch
) -> None:
    """A kernel's own wait runs out one window after it started, so the pool
    stops offering it at that edge rather than handing a call to a kernel that
    is about to exit under it."""
    backend = _pooled_backend(
        project_paths, enabled=True, count=1, idle_timeout_seconds=900
    )
    _install_pool_spawn(monkeypatch, backend, stdout=_capture_stdout(result="ok"))

    await backend.evaluate("1+1")
    await _settle()
    stale = backend._kernel_pool._idle[0]
    stale.spawned_at = time.monotonic() - 901  # started a whole window ago

    await backend.evaluate("2+2")
    await _settle()

    assert stale.process.killed
    assert stale.process.delivered is None
    assert backend._kernel_pool.idle_count == 1
    assert backend._kernel_pool._idle[0] is not stale


@pytest.mark.asyncio
async def test_always_on_fills_the_pool_before_any_call(
    project_paths, monkeypatch
) -> None:
    """``always_on`` is the eager exception: an evaluation-serving process
    prewarms the pool, so even the first call is served warm."""
    backend = _pooled_backend(project_paths, enabled=True, always_on=True, count=2)
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_capture_stdout(result="ok")
    )

    backend.prewarm_kernel_pool()
    backend.prewarm_kernel_pool()  # once per process, however often it is offered
    await _settle()

    assert len(created) == 2  # no call has run, and the kernels are up
    assert backend._kernel_pool.idle_count == 2

    result = await backend.evaluate("1+1")
    await _settle()

    assert result.success is True
    served = [process for _command, process in created if process.delivered is not None]
    assert len(served) == 1  # the first call took a warm kernel
    assert backend._kernel_pool.idle_count == 2


@pytest.mark.asyncio
async def test_always_on_keeps_the_pool_past_the_idle_window(
    project_paths, monkeypatch
) -> None:
    backend = _pooled_backend(
        project_paths, enabled=True, always_on=True, count=2, idle_timeout_seconds=900
    )
    _install_pool_spawn(monkeypatch, backend, stdout=_capture_stdout(result="ok"))

    backend.prewarm_kernel_pool()
    await _settle()
    standing = [warm.process for warm in backend._kernel_pool._idle]

    # Long past the window a demand-started pool would have been drained at.
    backend._kernel_pool._last_call = time.monotonic() - 10_000
    result = await backend.evaluate("1+1")
    await _settle()

    assert result.success is True
    assert any(process.delivered is not None for process in standing)  # still warm
    assert backend._kernel_pool.idle_count == 2


@pytest.mark.asyncio
async def test_always_on_replaces_a_kernel_that_expires_on_its_own(
    project_paths, monkeypatch
) -> None:
    """A standing kernel still exits when its own wait runs out. The pool is
    watching for that exit, so the promised count is restored without waiting
    for a call."""
    backend = _pooled_backend(project_paths, enabled=True, always_on=True, count=2)
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_capture_stdout(result="ok")
    )
    backend.prewarm_kernel_pool()
    await _settle()
    expiring = backend._kernel_pool._idle[0]

    expiring.process.expire()
    await _settle()

    assert len(created) == 3  # one replacement started
    assert backend._kernel_pool.idle_count == 2
    assert all(warm is not expiring for warm in backend._kernel_pool._idle)


async def _settle_until_quiet(created) -> None:
    """Let a chain of replacements run out: settle until a pass starts no
    kernel."""
    for _ in range(50):
        before = len(created)
        await _settle()
        if len(created) == before:
            return


@pytest.mark.asyncio
async def test_a_standing_pool_stops_replacing_kernels_that_exit_at_once(
    project_paths, monkeypatch
) -> None:
    """A kernel that exits before its warm window has run did not start: the
    license server had no seat for it. One started in its place meets the same
    refusal, so the pool replaces a few and then leaves the vacancies open
    until a call arrives."""
    backend = _pooled_backend(project_paths, enabled=True, always_on=True, count=2)
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_capture_stdout(result="ok")
    )
    spawn = asyncio.create_subprocess_exec
    seats = {"free": False}

    async def spawn_against_the_license(*command, **kwargs):
        process = await spawn(*command, **kwargs)
        if not seats["free"] and process.payload_path is not None:
            process.expire(255)  # a pooled launch, and the launcher exits at once
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn_against_the_license)

    backend.prewarm_kernel_pool()
    await _settle_until_quiet(created)

    assert _pool_spawns(created) == 2 + _POOL_EARLY_EXIT_LIMIT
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
async def test_a_standing_pool_replaces_every_kernel_whose_window_ran_out(
    project_paths, monkeypatch
) -> None:
    """With nothing calling, the kernels of a standing pool expire one window
    after they start, round after round. Every one of those exits is
    replaced."""
    backend = _pooled_backend(
        project_paths, enabled=True, always_on=True, count=1, idle_timeout_seconds=900
    )
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_capture_stdout(result="ok")
    )
    backend.prewarm_kernel_pool()
    await _settle()

    rounds = _POOL_EARLY_EXIT_LIMIT + 2
    for _ in range(rounds):
        parked = backend._kernel_pool._idle[0]
        parked.spawned_at = time.monotonic() - 905  # its own wait ran out
        parked.process.expire()
        await _settle()
        assert backend._kernel_pool.idle_count == 1

    assert len(created) == 1 + rounds


@pytest.mark.asyncio
async def test_a_license_failure_drains_a_standing_pool_and_keeps_it_drained(
    project_paths, monkeypatch
) -> None:
    """The license drain wins over ``always_on``: kernels that cannot be
    licensed are worth nothing standing. The call itself is still served — a
    verdict never refuses one — but it is served without a claim, so the pool
    is not refilled with kernels that fail the same way."""
    backend = _pooled_backend(project_paths, enabled=True, always_on=True, count=2)
    created = _install_pool_spawn(
        monkeypatch,
        backend,
        stdout=_capture_stdout(result="ok"),
        license_stderr=_LICENSE_STDERR,
        unlicensed_pool=True,
    )
    backend.prewarm_kernel_pool()
    await _settle()
    standing = [process for _command, process in created]
    assert len(standing) == 2

    await backend.evaluate("1+1")  # the warm kernel it takes is unlicensed
    await _settle()
    result = await backend.evaluate("2+2")  # and so is the one that replaced it
    await _settle()

    assert result.success is False
    assert backend.license_health()["status"] == "license_error"
    # One standing kernel reported the failure; every other one was killed.
    assert all(process.killed or process.delivered is not None for process in standing)
    assert backend._kernel_pool.idle_count == 0

    spawns_before = len(created)
    pool_spawns_before = _pool_spawns(created)
    follow_up = await backend.evaluate("3+3")
    await _settle()

    assert follow_up.success is False
    assert "not licensed" in follow_up.error
    assert backend._kernel_pool.idle_count == 0
    # The call ran on its own kernel; the verdict kept it from claiming, so
    # nothing was speculatively started behind it.
    assert len(created) == spawns_before + 1
    assert _pool_spawns(created) == pool_spawns_before


@pytest.mark.asyncio
async def test_no_pooled_kernel_is_started_while_a_verdict_stands(
    project_paths, monkeypatch
) -> None:
    """The invariant sits on the spawn itself, not on the three ``_top_up`` call
    sites that reach it. This drives the one that never had a gate of its own: a
    standing pool replaces a kernel the moment it exits, through the ``spawn``
    the pool stored rather than through ``claim`` or ``prewarm``.

    Stamping the verdict without the drain that always accompanies it in
    production is what makes that path reachable here at all — which is exactly
    why gating the call sites left this one resting on an unwritten property
    (that a drain had set ``_closed`` and nothing had cleared it) instead of on
    the rule."""
    backend = _pooled_backend(project_paths, enabled=True, always_on=True, count=2)
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_capture_stdout(result="ok")
    )
    backend.prewarm_kernel_pool()
    await _settle()
    standing = [process for _command, process in created]
    assert len(standing) == 2
    assert backend._kernel_pool.idle_count == 2

    backend._record_license_error(
        "not activated", command=["wolframscript"], duration_ms=1
    )
    assert backend._kernel_pool._closed is False  # no drain: the path is live
    spawns_before = len(created)

    standing[0].expire()  # the parked kernel's own wait ran out
    await _settle()

    assert backend._kernel_pool.idle_count == 1  # gone, and not replaced
    assert len(created) == spawns_before


@pytest.mark.asyncio
async def test_a_standing_verdict_stops_the_prewarm(
    project_paths, monkeypatch
) -> None:
    """The other warm-start entry point. ``_prewarm_kernel_pools`` runs from the
    FastMCP wrapper on every tool call, and nothing on that path consulted the
    verdict."""
    backend = _pooled_backend(project_paths, enabled=True, always_on=True, count=2)
    created = _install_pool_spawn(
        monkeypatch,
        backend,
        stdout=_capture_stdout(result="ok"),
        license_stderr=_LICENSE_STDERR,
        unlicensed_pool=True,
    )
    await backend.evaluate("1+1")
    await backend.evaluate("2+2")
    await _settle()
    assert backend.license_health()["status"] == "license_error"

    spawns_before = len(created)
    backend.prewarm_kernel_pool()
    await _settle()

    assert len(created) == spawns_before
    assert backend._kernel_pool.idle_count == 0


def test_strip_wl_literals_follows_the_tokenizer() -> None:
    from openphysics.capabilities.mathematica import _strip_wl_literals

    text = 'Print["Run (* not a comment *) \\" quoted"]; (* Run nested (* Run *) *) Runner[1]'
    no_comments = _strip_wl_literals(text, strings=False)
    assert "nested" not in no_comments
    assert 'Print["Run (* not a comment *) \\" quoted"]' in no_comments
    assert "Runner[1]" in no_comments
    no_strings = _strip_wl_literals(text, strings=True)
    assert 'Print[""]' in no_strings
    assert "Run " not in no_strings and "nested" not in no_strings
    assert "Runner[1]" in no_strings
    # A comment becomes one space so adjacent identifiers do not fuse.
    assert _strip_wl_literals("a(*x*)b", strings=False) == "a b"
    # Unterminated literals run to the end.
    assert _strip_wl_literals('Print["Run', strings=True) == 'Print[""'
    assert _strip_wl_literals("x (* Run", strings=False) == "x  "


@pytest.mark.parametrize("operating_mode", ["auto", "binary"])
def test_prescan_ignores_strings_and_comments_where_the_kernel_guard_runs(
    project_paths, operating_mode: str
) -> None:
    """In auto/binary mode a token inside a string literal or a comment is
    not a pre-scan hit: a comment never executes, and a string executes only
    through ToExpression, where a rebound symbol still meets its in-kernel
    block and a pre-scan-only symbol passes, as any dynamically constructed
    call does."""
    backend = _mode_backend(project_paths, operating_mode, ["Run"])
    assert backend._prescan('Print["Run the check"]; 5', True) is None
    assert backend._prescan('(* Run["ls"] *) 5', True) is None
    assert backend._prescan('Run["ls"]', True) == "Run"
    assert backend._prescan('(* comment *) Run["ls"]', True) == "Run"
    # A string counts for no symbol of the pre-scan-only class either.
    assert backend._prescan('Print["Tracing out the Environment"]', True) is None
    assert backend._prescan('Print["FileNames"]', True) is None
    assert backend._prescan('ToExpression["FileNames[\\"/etc\\"]"]', True) is None
    # Nor does a comment; the symbol itself does.
    assert backend._prescan("(* FileNames *) 5", True) is None
    assert backend._prescan('Environment["HOME"]', True) == "Environment"


@pytest.mark.asyncio
async def test_prescan_keeps_strings_in_script_mode(project_paths, monkeypatch) -> None:
    """Script mode delegates the in-kernel guard to an unverifiable routing
    command, so the pre-scan is the one enforced layer and a string still
    counts there."""
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            operating_mode="script",
            wolframscript_command=["/bin/sh", "route"],
            restricted_symbols=["Run"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    assert backend._prescan('Print["Run the check"]; 5', True) == "Run"
    assert backend._prescan("(* Run *) 5", True) is None
    # The pre-scan-only class likewise: the kernel a routing command reaches
    # rebinds none of it.
    assert backend._prescan('Print["Tracing out the Environment"]', True) == "Environment"
    assert backend._prescan('Print["FileNames"]', True) == "FileNames"
    assert backend._prescan("(* Environment *) 5", True) is None


def test_deferred_inline_result_releases_each_top_level_expression(project_paths) -> None:
    """``ToExpression[…, HoldComplete]`` holds one element per top-level
    expression, so a multi-line input is released element by element and the
    last value is formatted — never ``ToString`` over a released ``Sequence``."""
    backend = WolframScriptBackend(project_paths, MathematicaConfig(enabled=True))
    code, error = backend._build_deferred_inline_result_expression("a=1;\nb=2;\n{a,b}", "plain")
    assert error is None
    assert "Fold[Function[ReleaseHold[#2]], Null, List @@ Map[HoldComplete, OpenPhysicsCapture`codexHeld]]" in code
    assert "ToString[First[OpenPhysicsCapture`codexValues], InputForm]" in code
    # The last value is kept inside a list so a raw Sequence value cannot
    # splice into its consumer; several elements render as Sequence[...].
    assert '"Sequence[" <> StringRiffle' in code
    assert "ReleaseHold[OpenPhysicsCapture`codexHeld]" not in code
    tex, _ = backend._build_deferred_inline_result_expression("x", "tex")
    assert "OpenPhysicsCapture`codexTeX[First[OpenPhysicsCapture`codexValues]]" in tex


def test_the_capture_wrapper_leaves_message_alone(project_paths) -> None:
    """Rebinding ``Message`` changed what the kernel's own code saw — an
    optimizer whose option handling calls it came back unevaluated — and
    recorded messages ``Quiet`` had already silenced. The wrapper takes the
    messages from the kernel's message handler instead, which acts only on a
    message the kernel flags as issued, and keeps the ``$MessageList`` mark for
    a kernel that never calls the handler."""
    backend = WolframScriptBackend(project_paths, MathematicaConfig(enabled=True))
    wrapped = backend._capture_wrapper(
        "NMaximize[{-(x - 1)^2, -2 < x < 2}, x]",
        result_formatter="OpenPhysicsCapture`codexResult",
    )

    assert "Message = Function" not in wrapped
    assert re.search(r"(?<![$`A-Za-z])Message\s*=", wrapped) is None
    assert 'Internal`AddHandler["Message", OpenPhysicsCapture`codexHandler]' in wrapped
    assert 'Quiet[Internal`RemoveHandler["Message", OpenPhysicsCapture`codexHandler]]' in wrapped
    assert "OpenPhysicsCapture`codexMessageMark = Length[$MessageList]" in wrapped
    assert "Drop[$MessageList, OpenPhysicsCapture`codexMessageMark]" in wrapped
    # Nothing swallows the messages any more, so the streams they would print
    # to are emptied for the evaluation instead of the result carrying them.
    assert "$Messages = {}" in wrapped


def test_the_capture_wrapper_filters_shadowing_messages_by_tag(project_paths) -> None:
    """A shadowing message is named for the symbol it shadows (``$FEQ::shdw``,
    ``$ProgressOptions::shdw``), so only the tag can be matched on."""
    backend = WolframScriptBackend(project_paths, MathematicaConfig(enabled=True))
    wrapped = backend._capture_wrapper("1+1", result_formatter="codexResult")

    # In the handler's admission rule, and in the names read where the handler
    # is never called.
    assert 'StringEndsQ[OpenPhysicsCapture`codexName, "::shdw"]' in wrapped
    assert 'StringEndsQ[#, "::shdw"]' in wrapped


def test_shadowing_messages_are_noise_whatever_symbol_they_name() -> None:
    assert _is_noisy_warning("$FEQ::shdw")
    assert _is_noisy_warning("$ProgressOptions::shdw")
    assert _is_noisy_warning("General::shdw")
    assert _is_noisy_warning("MyPkg`Sym::shdw: Symbol Sym appears in two contexts.")
    assert _is_noisy_warning("FrontEndObject::notavail")
    assert not _is_noisy_warning("Solve::ifun")
    assert not _is_noisy_warning("MyPkg::shdwx")


def test_normalization_drops_a_subkernels_shadowing_message(project_paths) -> None:
    """A parallel subkernel's forwarded messages arrive behind a label, past the
    wrapper's own filter, and carry the same noise. Wolfram 13.2 writes the
    label both ways: ``LaunchKernels[1]; ParallelEvaluate[Sin[1, 2]]`` prints
    ``(kernel 1):`` on this host, and the packet printer prefixes "From "."""
    normalized = _normalize_wolfram_output(
        "(kernel 1):\n$FEQ::shdw\n"
        "From (kernel 1):\nSolve::ifun\n"
    )

    assert normalized == "Solve::ifun"


def test_capture_wrapper_keeps_its_state_out_of_the_global_context(project_paths) -> None:
    """Every wrapper symbol is context-qualified so a script's
    ``ClearAll["Global`*"]`` cannot wipe the output collector; only the
    agent-facing ``$OpenPhysicsSeed`` stays in ``Global```."""
    backend = WolframScriptBackend(project_paths, MathematicaConfig(enabled=True))
    wrapped = backend._capture_wrapper('Get["x"]', result_formatter="OpenPhysicsCapture`codexResult", seed=1)
    assert "OpenPhysicsCapture`codexEmit = Function[" in wrapped
    assert re.search(r"(?<![`A-Za-z])codex[A-Za-z]+", wrapped) is None
    assert "$OpenPhysicsSeed = 1" in wrapped


# --------------------------------------------------------------------------- #
# Partial output on the failure paths (DR-15)                                 #
# --------------------------------------------------------------------------- #


def _partial_backend(project_paths, controller=None, **overrides) -> WolframScriptBackend:
    overrides.setdefault("ram_limit_mb", 0)
    overrides.setdefault("timeout_seconds", 60)
    config = MathematicaConfig(sandbox_enabled=False, **overrides)
    return WolframScriptBackend(
        project_paths, config, process_controller=controller  # type: ignore[arg-type]
    )


@pytest.mark.asyncio
async def test_a_sandbox_block_keeps_what_the_script_had_printed(
    project_paths, monkeypatch
) -> None:
    """The papercut: a sandbox-blocked script "dies with no partial stdout and no
    partial output in the auto-recorded run file, so each occurrence costs a
    manual bisection".

    The capture wrapper's ``Catch`` sits inside the capture ``Module``, so the
    prints issued before the block are in the payload the kernel emitted — they
    were being thrown away by ``_failure_result``, not lost by the kernel."""
    backend = _partial_backend(project_paths)
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")
    blocked = _capture_stdout(
        output="stage 1 done\nstage 2 done",
        result=f"{_SANDBOX_BLOCK_MARKER}:Run",
    )
    _install_spawn(monkeypatch, backend, [_FakeProcess(stdout=blocked)])

    result = await backend.evaluate("Print[\"stage 1 done\"]; Run[\"ls\"]")

    assert result.success is False
    assert "Blocked by OpenPhysics sandbox (Run)" in (result.error or "")
    assert "stage 1 done" in result.output
    assert "stage 2 done" in result.output


@pytest.mark.asyncio
async def test_a_ram_stop_keeps_what_the_script_had_printed(
    project_paths, monkeypatch
) -> None:
    """Same discard, other branch: the RSS watch stops a kernel that had been
    printing, before it wrote its result."""
    controller = _FakeProcessController(_ram_verdict())
    backend = _partial_backend(project_paths, controller=controller, ram_limit_mb=1)
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")
    printed = f"{_CAPTURE_EVENT_MARKER}p:{_encode('partial sums')}\n"
    _install_spawn(monkeypatch, backend, [_FakeProcess(stdout=printed, returncode=-9)])

    result = await backend.evaluate("hog[]")

    assert result.success is False
    assert "RAM limit exceeded" in (result.error or "")
    assert "partial sums" in result.output


@pytest.mark.asyncio
async def test_a_timeout_keeps_what_the_kernel_had_written(
    project_paths, monkeypatch
) -> None:
    """The third path, and the most common one at the 60 s default. Cancelling
    ``communicate()`` discards its internal buffer; reading the streams
    incrementally keeps whatever arrived before the kill."""
    controller = _FakeProcessController()
    backend = _partial_backend(
        project_paths, controller=controller, timeout_seconds=0.01  # type: ignore[arg-type]
    )
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")
    process = _TimeoutProcess(partial="halfway through the sum\n")
    _install_spawn(monkeypatch, backend, [process])

    result = await backend.evaluate("Pause[100]")

    assert result.success is False
    assert result.error == "wolframscript timed out"
    assert "halfway through the sum" in result.output
    assert controller.terminated  # the tree-kill backstop still fired


@pytest.mark.asyncio
async def test_the_run_record_carries_the_partial_output(
    project_paths, monkeypatch, tmp_path
) -> None:
    """The sidecar wrote the same emptiness the result did, so the partial record
    a script run is meant to leave behind was empty too."""
    backend = _partial_backend(project_paths)
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")
    blocked = _capture_stdout(
        output="reached the boundary", result=f"{_SANDBOX_BLOCK_MARKER}:Export"
    )
    _install_spawn(monkeypatch, backend, [_FakeProcess(stdout=blocked)])
    script = project_paths.root / "calculations" / "probe.wl"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("Export[\"/etc/x\", 1]\n", encoding="utf-8")

    await backend.run_script(script)

    records = sorted((script.parent / "outputs").glob("probe-*.txt"))
    assert records
    written = records[-1].read_text(encoding="utf-8")
    assert "reached the boundary" in written


# --------------------------------------------------------------------------- #
# A sandbox refusal names what it refused                                     #
# --------------------------------------------------------------------------- #


#: The sandbox wrap a licensed 15.0.1 kernel ran, which the generator is held
#: to: a placeholder body, the restricted symbols written beside it, no
#: trusted-library root, and a project at a fixed POSIX path that need not
#: exist.
_SANDBOX_WRAP_EXPECTED = (
    Path(__file__).resolve().parent / "sandbox_wrap_expected" / "sandbox_wrap.wl"
)
_SANDBOX_WRAP_RESTRICTED = _SANDBOX_WRAP_EXPECTED.with_name("restricted_symbols.json")


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX project path")
def test_sandbox_wrap_matches_the_pinned_source(monkeypatch) -> None:
    monkeypatch.setattr(os, "pathconf", lambda path, name: 4096)
    backend = WolframScriptBackend(
        ProjectPaths(Path("/openphysics-probe/project")),
        MathematicaConfig(
            enabled=True,
            trusted_library_dirs=[],
            restricted_symbols=json.loads(
                _SANDBOX_WRAP_RESTRICTED.read_text(encoding="utf-8")
            ),
        ),
    )

    assert backend._sandbox_wrap("OpenPhysicsCapture`codexBody") == (
        _SANDBOX_WRAP_EXPECTED.read_text(encoding="utf-8")
    )


def _guard_backend(project_paths) -> WolframScriptBackend:
    return WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=list(
                DEFAULT_CONFIG["capabilities"]["mathematica"]["restricted_symbols"]
            ),
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )


def test_each_guard_throws_the_symbol_and_what_it_refused(project_paths) -> None:
    backend = _guard_backend(project_paths)
    tag = '"OpenPhysicsSandbox"'

    # A read: the argument it refused.
    assert (
        f'Throw[{{"Import", codexFirst}}, {tag}] /; codexReadDeniedQ[codexFirst]'
        in backend._sandbox_read_guard_rule("Import")
    )
    # A write whose target is its first argument, and its zero-argument form.
    first, zero = backend._sandbox_write_guard_rules("DeleteFile")
    assert f'Throw[{{"DeleteFile", codexFirst}}, {tag}] /; codexWriteDeniedQ[codexFirst]' in first
    assert f'HoldPattern[DeleteFile[]] :> Throw[{{"DeleteFile"}}, {tag}]' in zero
    # A write whose target is its last argument.
    (last,) = backend._sandbox_write_guard_rules("Put")
    assert f'Throw[{{"Put", codexLast}}, {tag}] /; codexWriteDeniedQ[codexLast]' in last
    # A source and a target.
    (copy,) = backend._sandbox_write_guard_rules("CopyFile")
    assert (
        f'Throw[{{"CopyFile", codexSource, codexTarget}}, {tag}] /; '
        "(codexStaleDirectoryQ[{codexSource, codexTarget}] || "
        "codexReadDeniedQ[codexSource] || codexWriteDeniedQ[codexTarget])"
    ) in copy
    # Both of RenameFile's paths.
    (rename,) = backend._sandbox_write_guard_rules("RenameFile")
    assert (
        f'Throw[{{"RenameFile", codexOld, codexNew}}, {tag}] /; '
        "(codexWriteDeniedQ[codexOld] || codexWriteDeniedQ[codexNew])"
    ) in rename
    # An unconditional symbol throws the symbol alone, as before.
    assert backend._sandbox_thrower_binding("Run") == (
        f'Run = Function[Null, Throw["Run", {tag}], HoldAllComplete]'
    )


def test_the_catch_handler_writes_the_symbol_and_each_path_by_itself(project_paths) -> None:
    from openphysics.capabilities.mathematica import (
        _ARGUMENT_BYTE_LIMIT,
        _MESSAGE_TEXT_LIMIT,
    )

    wrapped = _guard_backend(project_paths)._sandbox_wrap("myExpr")
    handler = wrapped[wrapped.index('  "OpenPhysicsSandbox",\n') :]

    assert "(StringJoin[" not in handler and ") &" not in handler
    assert handler.startswith(
        '  "OpenPhysicsSandbox",\n  Function[codexThrown, If[ListQ[codexThrown],\n'
    )
    # The marker and the symbol, then for each path a colon and its base64.
    assert (
        f'StringJoin["{_SANDBOX_BLOCK_MARKER}:", ToString[First[codexThrown], InputForm],'
        in handler
    )
    assert '":" <> BaseEncode[StringToByteArray[' in handler
    assert "Rest[codexThrown]" in handler
    # A string as itself, the string inside File or URL, a large argument as
    # its size, anything else in InputForm; cut with an ellipsis.
    assert "StringQ[codexRefused], codexRefused," in handler
    assert "MatchQ[codexRefused, (File | URL)[_String]], First[codexRefused]," in handler
    assert f"ByteCount[codexRefused] > {_ARGUMENT_BYTE_LIMIT}," in handler
    assert "True, ToString[codexRefused, InputForm]" in handler
    assert (
        f"If[StringLength[codexPathText] > {_MESSAGE_TEXT_LIMIT}, "
        f'StringTake[codexPathText, {_MESSAGE_TEXT_LIMIT}] <> "\\[Ellipsis]", codexPathText]'
    ) in handler
    # What an unconditional symbol throws reads as before.
    assert (
        f'StringJoin["{_SANDBOX_BLOCK_MARKER}:", ToString[codexThrown, InputForm]]]]'
        in handler
    )


def _refusal(symbol: str, *encoded: str) -> str:
    return ":".join([f"{_SANDBOX_BLOCK_MARKER}", symbol, *encoded])


#: The longest path the handler writes: 500 characters and the ellipsis.
_LONGEST_PATH = f"/tmp/{'x' * 495}…"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("result", "error", "symbol", "paths"),
    [
        (
            _refusal('"DeleteFile"', _encode("/tmp/zz_one")),
            'Blocked by OpenPhysics sandbox ("DeleteFile" on "/tmp/zz_one")',
            "DeleteFile",
            ["/tmp/zz_one"],
        ),
        (
            _refusal('"CopyFile"', _encode("/etc/hostname"), _encode("/tmp/zz_copy")),
            'Blocked by OpenPhysics sandbox ("CopyFile" from "/etc/hostname" to "/tmp/zz_copy")',
            "CopyFile",
            ["/etc/hostname", "/tmp/zz_copy"],
        ),
        (
            _refusal('"RenameFile"', _encode("/tmp/a\nb"), _encode("/tmp/c")),
            'Blocked by OpenPhysics sandbox ("RenameFile" from "/tmp/a\nb" to "/tmp/c")',
            "RenameFile",
            ["/tmp/a\nb", "/tmp/c"],
        ),
        (
            _refusal('"OpenWrite"'),
            'Blocked by OpenPhysics sandbox ("OpenWrite" called with no argument)',
            "OpenWrite",
            [],
        ),
        (_refusal('"Run"'), 'Blocked by OpenPhysics sandbox ("Run")', "Run", []),
        (
            _refusal('"DeleteFile"', "not*base64"),
            'Blocked by OpenPhysics sandbox ("DeleteFile" called with no argument)',
            "DeleteFile",
            [],
        ),
        (
            _refusal('"CopyFile"', _encode("/etc/hostname"), "not*base64"),
            'Blocked by OpenPhysics sandbox ("CopyFile" on "/etc/hostname")',
            "CopyFile",
            ["/etc/hostname"],
        ),
        (_refusal("Run"), "Blocked by OpenPhysics sandbox (Run)", "Run", []),
        (
            _refusal("", _encode("/tmp/zz_one")),
            'Blocked by OpenPhysics sandbox (unknown on "/tmp/zz_one")',
            "unknown",
            ["/tmp/zz_one"],
        ),
        (
            _refusal('"DeleteFile"', _encode(_LONGEST_PATH)),
            f'Blocked by OpenPhysics sandbox ("DeleteFile" on "{_LONGEST_PATH}")',
            "DeleteFile",
            [_LONGEST_PATH],
        ),
        (
            _refusal('"CopyFile"', _encode(f"/tmp/{'x' * 595}"), _encode("/tmp/zz_copy")),
            'Blocked by OpenPhysics sandbox ("CopyFile" on "/tmp/zz_copy")',
            "CopyFile",
            ["/tmp/zz_copy"],
        ),
    ],
    ids=[
        "one-path",
        "two-paths",
        "a-line-end-in-a-path",
        "zero-argument",
        "unconditional",
        "no-base64",
        "one-of-two-decodes",
        "bare",
        "empty-symbol",
        "the-longest-path",
        "a-path-of-600-characters",
    ],
)
async def test_a_refusal_names_its_paths_in_the_error_and_the_log_and_leaves_the_output(
    project_paths, monkeypatch, result: str, error: str, symbol: str, paths: list[str]
) -> None:
    backend = _partial_backend(project_paths)
    _install_spawn(
        monkeypatch,
        backend,
        [_FakeProcess(stdout=_capture_stdout(output="before", result=result))],
    )

    refused = await backend.evaluate('Print["before"]; DeleteFile["/tmp/zz_one"]')

    assert refused.success is False
    assert refused.error == error
    # The marker line is the refusal and no value: the output is what the
    # evaluation printed before it.
    assert refused.output == "before"
    rendered = compute_text(compact_compute_result(refused))
    assert _SANDBOX_BLOCK_MARKER not in rendered
    assert f"Error: {error}" in rendered
    rows = [
        row
        for row in read_log_records(project_paths)
        if row["event"] == "capability_sandbox_blocked"
    ]
    assert len(rows) == 1
    # The symbol without its quotes, as the pre-scan's row has it.
    assert rows[0]["context"]["restricted_symbol"] == symbol
    assert rows[0]["context"]["paths"] == paths


@pytest.mark.asyncio
async def test_a_refusal_line_with_no_end_payload_still_reads_and_leaves_the_output(
    project_paths, monkeypatch
) -> None:
    """A bare marker line on standard output, with no end payload, is a refusal
    as well, and is taken out of the output."""
    backend = _partial_backend(project_paths)
    refusal = _refusal('"Export"', _encode("/etc/zz_out"))
    stream = f"{_CAPTURE_EVENT_MARKER}p:{_encode('before')}\n{refusal}\n"
    _install_spawn(monkeypatch, backend, [_FakeProcess(stdout=stream)])

    refused = await backend.evaluate('Export["/etc/zz_out", 1]')

    assert refused.success is False
    assert refused.error == 'Blocked by OpenPhysics sandbox ("Export" on "/etc/zz_out")'
    assert refused.output == "before"


def _sandbox_rows(project_paths) -> list[dict]:
    return [
        row
        for row in read_log_records(project_paths)
        if row["event"] == "capability_sandbox_blocked"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("line", "alone"),
    [
        (
            _refusal('"CopyFile"', _encode("/tmp/a"), _encode("/tmp/b"), _encode("/tmp/c")),
            _refusal('"CopyFile"'),
        ),
        (
            _refusal('"Run"', _encode("/tmp/a"), _encode("/tmp/b"), _encode("/tmp/c")),
            _refusal('"Run"'),
        ),
        (_refusal('"DeleteFile"', _encode(f"/tmp/{'x' * 595}")), _refusal('"DeleteFile"')),
    ],
    ids=["three-paths-of-a-guarded-symbol", "three-paths", "a-path-of-600-characters"],
)
async def test_a_line_with_paths_the_handler_cannot_write_reads_as_the_symbol_alone(
    project_paths, monkeypatch, line: str, alone: str
) -> None:
    """The handler writes at most two paths, each at most 501 characters long:
    a line with more paths, or with a longer one, names no path."""
    backend = _partial_backend(project_paths)
    _install_spawn(
        monkeypatch,
        backend,
        [
            _FakeProcess(stdout=_capture_stdout(result=line)),
            _FakeProcess(stdout=_capture_stdout(result=alone)),
        ],
    )

    read = await backend.evaluate("1")
    expected = await backend.evaluate("1")

    assert read.success is False
    assert read.error == expected.error
    first, second = _sandbox_rows(project_paths)
    assert first["context"]["paths"] == second["context"]["paths"] == []
    assert first["context"]["restricted_symbol"] == second["context"]["restricted_symbol"]


_PRINTED_REFUSAL = _refusal('"Run"')


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stream",
    [
        _capture_stream(output=_PRINTED_REFUSAL, result="4"),
        f"{_PRINTED_REFUSAL}\n" + _capture_stream(result="4"),
        _capture_stream(result=f"4\n{_PRINTED_REFUSAL}"),
    ],
    ids=["a-printed-line", "a-raw-line", "a-line-after-the-result-begins"],
)
async def test_beside_an_end_payload_only_its_result_is_a_refusal(
    project_paths, monkeypatch, stream: str
) -> None:
    """With an end payload the refusal is the payload's result where it begins
    with the marker: a marker's line the script printed or wrote itself is
    output."""
    backend = _partial_backend(project_paths)
    _install_spawn(monkeypatch, backend, [_FakeProcess(stdout=stream)])

    result = await backend.evaluate("1")

    assert result.success is True, result.error
    assert _PRINTED_REFUSAL in result.output
    assert "4" in result.output
    assert _sandbox_rows(project_paths) == []


@pytest.mark.asyncio
async def test_without_an_end_payload_the_first_marker_line_is_the_refusal(
    project_paths, monkeypatch
) -> None:
    backend = _partial_backend(project_paths)
    second = _refusal('"Export"', _encode("/etc/zz_out"))
    stream = f"{_PRINTED_REFUSAL}\n{second}\n"
    _install_spawn(monkeypatch, backend, [_FakeProcess(stdout=stream)])

    refused = await backend.evaluate("1")

    assert refused.error == 'Blocked by OpenPhysics sandbox ("Run")'
    assert refused.output == second
    assert [row["context"]["restricted_symbol"] for row in _sandbox_rows(project_paths)] == [
        "Run"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("before", ["abc ", "abc\r"], ids=["after-text", "after-a-carriage-return"])
async def test_a_marker_inside_a_line_is_no_refusal(project_paths, monkeypatch, before: str) -> None:
    """A line ends at a line feed alone; the marker has to begin one."""
    backend = _partial_backend(project_paths)
    _install_spawn(
        monkeypatch,
        backend,
        [_FakeProcess(stdout=f"{before}{_PRINTED_REFUSAL}\n")],
    )

    result = await backend.evaluate("1")

    assert "Blocked by OpenPhysics sandbox" not in (result.error or "")
    assert _sandbox_rows(project_paths) == []


@pytest.mark.asyncio
async def test_a_refusal_line_ended_by_a_carriage_return_and_a_line_feed_keeps_its_path(
    project_paths, monkeypatch
) -> None:
    backend = _partial_backend(project_paths)
    line = _refusal('"Export"', _encode("/etc/zz_out"))
    _install_spawn(monkeypatch, backend, [_FakeProcess(stdout=f"{line}\r\nafter\r\n")])

    refused = await backend.evaluate('Export["/etc/zz_out", 1]')

    assert refused.error == 'Blocked by OpenPhysics sandbox ("Export" on "/etc/zz_out")'
    assert refused.output == "after"
    assert [row["context"]["paths"] for row in _sandbox_rows(project_paths)] == [["/etc/zz_out"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["timeout", "output-limit"])
async def test_a_stopped_call_leaves_a_refusal_in_its_payload_out_of_the_output(
    project_paths, monkeypatch, stop: str
) -> None:
    """A kernel that wrote its end payload and was then stopped returns what it
    printed; a refusal in that payload is no value."""
    from openphysics.capabilities import mathematica

    stream = _capture_stdout(
        output="before", result=_refusal('"DeleteFile"', _encode("/tmp/zz_one"))
    )
    controller = _FakeProcessController()
    if stop == "timeout":
        backend = _partial_backend(
            project_paths, controller=controller, timeout_seconds=0.01  # type: ignore[arg-type]
        )
        process = _TimeoutProcess(partial=stream)
    else:
        monkeypatch.setattr(mathematica, "_OUTPUT_LIMIT_BYTES", 4096)
        backend = _partial_backend(project_paths, controller=controller)
        process = _FakeProcess(stdout=stream, stderr="e" * 8192, returncode=None, hang=True)  # type: ignore[arg-type]
    _install_spawn(monkeypatch, backend, [process])

    result = await backend.evaluate('Print["before"]; DeleteFile["/tmp/zz_one"]')

    assert result.success is False
    assert result.output == "before"
    assert controller.terminated


# --------------------------------------------------------------------------- #
# Kernel identity (DR-17)                                                     #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_a_result_names_the_kernel_that_produced_it(
    project_paths, monkeypatch
) -> None:
    """Byte-identical input can be served by different Wolfram versions
    depending on whether a bounded probe won a race, and no surface said which —
    which is why that class of flake was undiagnosable from transcripts."""
    backend = _partial_backend(project_paths)
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")
    _install_route_for_tests(
        backend,
        _ResolvedWolframRoute(
            command=("/usr/bin/wolframscript", "-local", "/opt/Wolfram/14/WolframKernel"),
            identity={"raw": "14.0.0 for Linux", "version_number": 14.0, "release_number": 0},
            fallback_used=True,
            explicit=False,
        ),
        signature=("kernel-identity", "fallback"),
    )
    _install_spawn(
        monkeypatch, backend, [_FakeProcess(stdout=_capture_stdout(result="42"))]
    )

    result = await backend.evaluate("40+2")

    assert result.success is True
    assert result.kernel == "Wolfram 14.0.0"
    assert result.kernel_route == "wolframscript -local, auto mode"
    assert result.to_agent_dict()["kernel"] == "Wolfram 14.0.0"


@pytest.mark.asyncio
async def test_a_failure_names_the_kernel_too(project_paths, monkeypatch) -> None:
    """A divergence report is written about a failure as often as a success."""
    backend = _partial_backend(project_paths)
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")
    _install_route_for_tests(
        backend,
        _ResolvedWolframRoute(
            command=("/usr/bin/wolframscript",),
            identity={"raw": "13.2.1 for Linux", "version_number": 13.2, "release_number": 1},
            fallback_used=False,
            explicit=False,
        ),
        signature=("kernel-identity", "launcher"),
    )
    _install_spawn(
        monkeypatch,
        backend,
        [_FakeProcess(stdout="", stderr="boom", returncode=1)],
    )

    result = await backend.evaluate("1/0")

    assert result.success is False
    assert result.kernel == "Wolfram 13.2.1"
    assert result.kernel_route == "wolframscript, auto mode"


@pytest.mark.asyncio
async def test_a_call_names_the_kernel_of_the_route_it_resolved(
    project_paths, monkeypatch
) -> None:
    """A call carries the route it resolved: where the store's entry for its
    signature is replaced while the call runs, its result still names the
    kernel it ran on."""
    from openphysics.capabilities import mathematica as mathematica_module

    backend = _partial_backend(project_paths)
    inputs = mathematica_module._WolframRouteInputs(
        launcher_command=("/usr/bin/wolframscript",),
        signature=("call-carries-its-route",),
        explicit=True,
    )
    monkeypatch.setattr(mathematica_module, "_route_inputs", lambda config: inputs)
    _install_route_for_tests(
        backend,
        _ResolvedWolframRoute(
            command=("/usr/bin/wolframscript",),
            identity={"raw": "14.0.0 for Linux", "version_number": 14.0, "release_number": 0},
            fallback_used=False,
            explicit=True,
        ),
        signature=inputs.signature,
    )

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        _install_route_for_tests(
            backend,
            _ResolvedWolframRoute(
                command=("/usr/bin/wolframscript",),
                identity={
                    "raw": "15.0.1 for Linux",
                    "version_number": 15.0,
                    "release_number": 1,
                },
                fallback_used=False,
                explicit=True,
            ),
            signature=inputs.signature,
        )
        return _FakeProcess(stdout=_capture_stdout(result="2"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("1+1")

    assert result.success is True
    assert result.kernel == "Wolfram 14.0.0"
    assert backend._kernel_identity()[0] == "Wolfram 15.0.1"


# --------------------------------------------------------------------------- #
# Per-call timeout (DR-18)                                                    #
# --------------------------------------------------------------------------- #


def test_a_call_with_no_timeout_takes_the_configured_bound(project_paths) -> None:
    backend = _partial_backend(project_paths, timeout_seconds=90)

    bounds = backend._call_timeout(None)

    assert bounds.seconds == 90
    assert bounds.notes == ()


def test_a_tighter_request_is_honoured(project_paths) -> None:
    backend = _partial_backend(project_paths, timeout_seconds=90)

    bounds = backend._call_timeout(10)

    assert bounds.seconds == 10
    assert bounds.notes == ()


def test_a_longer_request_clamps_to_the_ceiling_and_says_so(project_paths) -> None:
    """Choosing how long a computation may run stays the user's decision, so the
    config value is a ceiling rather than a default the call can raise. The
    response names the ceiling and where to change it."""
    backend = _partial_backend(project_paths, timeout_seconds=60)

    bounds = backend._call_timeout(300)

    assert bounds.seconds == 60
    assert bounds.notes == (
        "Note: requested timeout 300 s exceeds the system ceiling; 60 s applied "
        "(`capabilities.mathematica.timeout_seconds` — the user can raise or "
        "clear it in Settings → Capabilities).",
    )


def test_a_null_configured_timeout_removes_the_ceiling(project_paths) -> None:
    """Both null is unlimited; a null ceiling honours any request unclamped."""
    backend = _partial_backend(project_paths, timeout_seconds=None)

    assert backend._call_timeout(None).seconds is None
    assert backend._call_timeout(6000).seconds == 6000
    assert backend._call_timeout(6000).notes == ()


@pytest.mark.asyncio
async def test_the_clamp_notice_rides_the_result(project_paths, monkeypatch) -> None:
    backend = _partial_backend(project_paths, timeout_seconds=60)
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")
    _install_spawn(
        monkeypatch, backend, [_FakeProcess(stdout=_capture_stdout(result="42"))]
    )

    result = await backend.evaluate("40+2", timeout=300)

    assert result.success is True
    assert result.notes and "system ceiling" in result.notes[0]
    # Not a kernel message: a clamp says nothing about the mathematics, and must
    # not raise the warning-class headline.
    assert result.warnings == []


@pytest.mark.asyncio
async def test_a_null_timeout_arms_no_wall_bound(project_paths, monkeypatch) -> None:
    """A null ``timeout_seconds`` has to reach the collector as ``None``: any
    number here would be a bound the user asked to remove."""
    backend = _partial_backend(project_paths, timeout_seconds=None)
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")
    _install_spawn(
        monkeypatch, backend, [_FakeProcess(stdout=_capture_stdout(result="42"))]
    )
    seen: list[float | None] = []
    original = StreamCollector.collect

    async def recording_collect(self, *, timeout, input=None):
        seen.append(timeout)
        return await original(self, timeout=timeout, input=input)

    monkeypatch.setattr(StreamCollector, "collect", recording_collect)

    result = await backend.evaluate("40+2")

    assert result.success is True
    assert seen == [None]


@pytest.mark.asyncio
async def test_a_per_call_timeout_names_itself_in_the_timeout_warning(
    project_paths, monkeypatch
) -> None:
    """A timeout the call asked for is not the user's Timeout setting, so the
    warning must not send the agent to Settings for a bound it chose itself."""
    controller = _FakeProcessController()
    backend = _partial_backend(project_paths, controller=controller, timeout_seconds=60)
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")
    _install_spawn(monkeypatch, backend, [_TimeoutProcess()])

    result = await backend.evaluate("Pause[100]", timeout=0.01)

    assert result.success is False
    assert any("the timeout requested for this call" in w for w in result.warnings)
    assert not any("timeout_seconds" in w for w in result.warnings)


@pytest.mark.parametrize("requested", [0, -30, "soon"])
@pytest.mark.asyncio
async def test_a_non_positive_timeout_is_refused_at_the_boundary(
    project_paths, monkeypatch, requested
) -> None:
    """A zero or negative bound arms a timer that fires before the kernel
    starts, so every such call would report a timeout it had no chance to avoid.
    Refused where the unknown ``output_form`` is, with the reason and the two
    valid shapes — and without spawning anything."""
    backend = _partial_backend(project_paths)
    spawned = _install_spawn(monkeypatch, backend, [])

    result = await backend.evaluate("1+1", timeout=requested)  # type: ignore[arg-type]

    assert result.success is False
    assert (result.error or "").startswith("Invalid timeout:")
    assert "positive number of seconds" in (result.error or "")
    assert spawned == []


@pytest.mark.asyncio
async def test_run_script_refuses_a_non_positive_timeout_too(
    project_paths, monkeypatch
) -> None:
    backend = _partial_backend(project_paths)
    _install_spawn(monkeypatch, backend, [])

    result = await backend.run_script("calculations/anything.wl", timeout=0)

    assert result.success is False
    assert (result.error or "").startswith("Invalid timeout:")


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
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=False,
            restricted_symbols=[],
            trusted_library_dirs=[],
            ram_limit_mb=0,
            timeout_seconds=0.01 if timing_out else 60,  # type: ignore[arg-type]
        ),
        store=_FailingStore(failing),
        process_controller=_FakeProcessController(),  # type: ignore[arg-type]
    )
    _install_spawn(
        monkeypatch,
        backend,
        [
            _TimeoutProcess() if timing_out else _FakeProcess(stdout=_capture_stdout(result="2"))
            for _ in range(2)
        ],
    )

    results = [await backend.evaluate("1+1") for _ in range(2)]

    if timing_out:
        assert [result.error for result in results] == ["wolframscript timed out"] * 2
    else:
        assert [(result.success, result.output) for result in results] == [(True, "2")] * 2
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
    """The tree stop and the reap are the drain's cleanup, not the timeout's.

    A drain that dies any other way — a reset pipe, a cancelled call — leaves
    a process still running that the caller has stopped reading. The exception
    is the caller's to handle; the orphan is not.
    """
    controller = _FakeProcessController()
    backend = _partial_backend(project_paths, controller=controller)
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")
    boom = ConnectionResetError("peer reset the pipe")
    process = _ExplodingProcess(boom)
    _install_spawn(monkeypatch, backend, [process])

    with pytest.raises(ConnectionResetError) as caught:
        await backend.evaluate("1+1")

    assert caught.value is boom  # propagates unwrapped
    assert controller.terminated == [(1234, 0.5)]  # the tree stop ran
    assert not process.killed  # and was the whole stop


# --- a run the kernel did not finish: Abort[] and a script that does not parse


def _capture_stdout_flagged(
    *, output: str = "", aborted: str = "", syntax: str = ""
) -> str:
    return _capture_stream(
        output=output,
        result="$Aborted" if aborted == "true" else "",
        aborted=aborted,
        syntax=syntax,
    )


def _script_backend(project_paths, monkeypatch, script_body: str) -> tuple[WolframScriptBackend, Path]:
    script = project_paths.root / "scripts" / "checks.wl"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(script_body, encoding="utf-8")
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=["Run"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")
    return backend, script


@pytest.mark.asyncio
async def test_run_script_that_aborts_is_a_failure_that_keeps_its_prints(
    project_paths, monkeypatch,
) -> None:
    """An `Abort[]` after failed assertions used to come back as `$Aborted`
    with status ok and every Print gone; now it is the failure it is, with
    the diagnostics printed before the abort preserved."""
    backend, _script = _script_backend(
        project_paths, monkeypatch, 'Print["check A ok"];\nPrint["check B FAILED"];\nAbort[];\n'
    )

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return _FakeProcess(
            stdout=_capture_stdout_flagged(output="check A ok\ncheck B FAILED", aborted="true")
        )

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.run_script("scripts/checks.wl")

    assert result.success is False
    assert "Abort[]" in (result.error or "")
    assert "check A ok" in result.output
    assert "check B FAILED" in result.output


@pytest.mark.asyncio
async def test_run_script_that_does_not_parse_is_a_failure_naming_the_line(
    project_paths, monkeypatch,
) -> None:
    backend, _script = _script_backend(
        project_paths, monkeypatch, 'Print["early"];\nx = f[(a + b;\nPrint["late"];\n'
    )

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return _FakeProcess(stdout=_capture_stdout_flagged(syntax="2"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.run_script("scripts/checks.wl")

    assert result.success is False
    assert "Syntax error in checks.wl at line 2" in (result.error or "")
    assert "nothing was evaluated" in (result.error or "")


@pytest.mark.asyncio
async def test_run_script_without_the_flags_is_still_a_success(
    project_paths, monkeypatch,
) -> None:
    # The flags default to absent on the Python side, so a payload without them
    # (and a payload with them unset) reads as it always did.
    backend, _script = _script_backend(project_paths, monkeypatch, 'Print["ok"];\n')

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return _FakeProcess(stdout=_capture_stdout_flagged(output="ok", aborted="false"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.run_script("scripts/checks.wl")
    assert result.success is True
    assert result.output == "ok"


def test_capture_wrapper_guards_the_evaluation_with_checkabort(project_paths) -> None:
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(enabled=True, sandbox_enabled=False, restricted_symbols=[], trusted_library_dirs=[], ram_limit_mb=0),
    )
    formatter, _ = backend._capture_result_formatter("plain")

    evaluate_code = backend._capture_wrapper("1 + 1", result_formatter=formatter)
    assert "CheckAbort[1 + 1, (OpenPhysicsCapture`codexAborted = True; $Aborted)]" in evaluate_code
    assert 'Print["aborted:"' in evaluate_code
    assert "SyntaxQ[" not in evaluate_code

    script_code = backend._capture_wrapper(
        'Get["/tmp/s.wl"]', result_formatter=formatter, seed=1, script_text='Print[1]\n'
    )
    assert "SyntaxQ[OpenPhysicsCapture`codexScriptText]" in script_code
    assert "SyntaxLength[OpenPhysicsCapture`codexScriptText]" in script_code
    assert 'CheckAbort[Get["/tmp/s.wl"]' in script_code
    assert 'Print["syntax:"' in script_code
    # The script text rides in as base64, so no character of it needs escaping.
    assert base64.b64encode(b"Print[1]\n").decode("ascii") in script_code
    assert "Print[1]\n" not in script_code


def test_the_capture_stream_reader_reads_the_flags() -> None:
    from openphysics.capabilities.mathematica import _read_capture_stream

    payload = _read_capture_stream(
        _capture_stdout_flagged(output="x", aborted="true", syntax=""), stopped=False
    ).payload
    assert payload["aborted"] == "true"
    assert payload["syntax"] == ""
    payload = _read_capture_stream(_capture_stdout(output="x"), stopped=False).payload
    assert payload["aborted"] == ""
    assert payload["syntax"] == ""


# --------------------------------------------------------------------------- #
# How evaluate hands its program over                                         #
# --------------------------------------------------------------------------- #


def _evaluate_program_files(project_paths) -> list[Path]:
    runtime_dir = project_paths.wolfram_runtime_dir
    if not runtime_dir.is_dir():
        return []
    return sorted(runtime_dir.glob(f"{_EVALUATE_PROGRAM_PREFIX}*"))


def _program_backend(project_paths, **config) -> WolframScriptBackend:
    config.setdefault("sandbox_enabled", True)
    config.setdefault("restricted_symbols", ["Run"])
    config.setdefault("trusted_library_dirs", [])
    config.setdefault("ram_limit_mb", 0)
    return WolframScriptBackend(
        project_paths,
        MathematicaConfig(enabled=True, **config),
        process_controller=_FakeProcessController(),  # type: ignore[arg-type]
    )


def _expected_program(backend: WolframScriptBackend, expression: str) -> str:
    code, error = backend._build_inline_capture_code(
        expression=expression,
        output_form="plain",
        sandboxed=backend.config.sandbox_enabled,
        libraries=[],
    )
    assert error is None
    return code


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["success", "failure", "timeout", "spawn"])
@pytest.mark.parametrize("mode", ["auto", "binary"])
async def test_a_local_kernel_gets_the_program_as_a_file_that_is_gone_after_the_call(
    project_paths, monkeypatch, tmp_path: Path, mode: str, ending: str
) -> None:
    launcher = tmp_path / "bin" / "wolframscript"
    launcher.parent.mkdir()
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    launcher.chmod(0o755)
    config: dict[str, object] = {"operating_mode": mode}
    if mode == "binary":
        config["wolframscript_path"] = str(launcher)
    if ending == "timeout":
        config["timeout_seconds"] = 0.01
    backend = _program_backend(project_paths, **config)
    assert backend.config.effective_mode()[0] == mode
    monkeypatch.setattr(backend, "resolve_executable", lambda: str(launcher))
    seen: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        seen["command"] = command
        program_path = Path(command[2])
        seen["path"] = program_path
        seen["program"] = program_path.read_text(encoding="utf-8")
        if ending == "spawn":
            raise OSError("the launcher could not be started")
        if ending == "timeout":
            return _TimeoutProcess()
        if ending == "failure":
            process = _FakeProcess(stdout="", stderr="the kernel crashed", returncode=3)
        else:
            process = _FakeProcess(stdout=_capture_stdout(result="2"))

        def while_running() -> None:
            seen["while_running"] = program_path.read_text(encoding="utf-8")

        process.stdout = _FakeStream([process._stdout], on_first_read=while_running)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
    expected = _expected_program(backend, "1+1")

    result = await backend.evaluate("1+1")

    command = seen["command"]
    program_path = seen["path"]
    assert isinstance(command, tuple) and isinstance(program_path, Path)
    assert command == (str(launcher), "-file", str(program_path))
    assert program_path.parent == project_paths.wolfram_runtime_dir
    assert program_path.name.startswith(_EVALUATE_PROGRAM_PREFIX)
    assert program_path.suffix == ".wl"
    assert seen["program"] == expected
    if ending in ("success", "failure"):
        assert seen["while_running"] == expected
    assert result.success is (ending == "success")
    assert not program_path.exists()
    assert _evaluate_program_files(project_paths) == []


@pytest.mark.asyncio
async def test_a_routing_command_gets_the_program_as_code_and_no_file_is_written(
    project_paths, monkeypatch
) -> None:
    backend = _program_backend(
        project_paths,
        operating_mode="script",
        wolframscript_command=["/bin/sh", "route", "--cluster"],
    )
    assert backend.config.effective_mode()[0] == "script"
    seen: dict[str, object] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        seen["command"] = command
        seen["files"] = _evaluate_program_files(project_paths)
        return _FakeProcess(stdout=_capture_stdout(result="2"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
    expected = _expected_program(backend, "1+1")

    result = await backend.evaluate("1+1")

    assert result.success is True
    assert seen["command"] == ("/bin/sh", "route", "--cluster", "-code", expected)
    assert seen["files"] == []
    assert _evaluate_program_files(project_paths) == []


@pytest.mark.asyncio
async def test_a_runtime_directory_that_cannot_be_made_gives_code(
    project_paths, monkeypatch
) -> None:
    """The runtime directory's path is a file: the program goes as ``-code``,
    and the file is left as it was."""
    runtime_dir = project_paths.wolfram_runtime_dir
    runtime_dir.parent.mkdir(parents=True, exist_ok=True)
    runtime_dir.write_text("not a directory", encoding="utf-8")
    backend = _program_backend(project_paths)
    commands = _install_spawn(
        monkeypatch, backend, [_FakeProcess(stdout=_capture_stdout(result="2"))]
    )
    expected = _expected_program(backend, "1+1")

    result = await backend.evaluate("1+1")

    assert result.success is True
    assert commands == [("/usr/bin/wolframscript", "-code", expected)]
    assert runtime_dir.read_text(encoding="utf-8") == "not a directory"


@pytest.mark.asyncio
async def test_a_program_file_that_cannot_be_written_gives_code_and_is_removed(
    project_paths, monkeypatch
) -> None:
    """A write that fails half way leaves no file behind, and the call goes on
    with ``-code``."""
    real_write_text = Path.write_text

    def failing_write_text(self, data, *args, **kwargs):
        if self.name.startswith(_EVALUATE_PROGRAM_PREFIX):
            real_write_text(self, data[: len(data) // 2], *args, **kwargs)
            raise OSError(28, "No space left on device")
        return real_write_text(self, data, *args, **kwargs)

    backend = _program_backend(project_paths)
    commands = _install_spawn(
        monkeypatch, backend, [_FakeProcess(stdout=_capture_stdout(result="2"))]
    )
    expected = _expected_program(backend, "1+1")
    monkeypatch.setattr(Path, "write_text", failing_write_text)

    result = await backend.evaluate("1+1")

    assert result.success is True
    assert commands == [("/usr/bin/wolframscript", "-code", expected)]
    assert _evaluate_program_files(project_paths) == []


@pytest.mark.asyncio
async def test_a_call_a_pooled_kernel_serves_takes_its_program_through_the_pool(
    project_paths, monkeypatch
) -> None:
    backend = _pooled_backend(project_paths, enabled=True, count=1)
    created = _install_pool_spawn(
        monkeypatch, backend, stdout=_capture_stdout(result="2")
    )
    expected = _expected_program(backend, "1+1")

    cold = await backend.evaluate("1+1")  # the pool is empty: the call's own kernel
    await _settle()
    warm_command, warm_process = created[-1]
    served = await backend.evaluate("1+1")

    assert cold.success is True and served.success is True
    assert created[0][0][1] == "-file"
    assert created[0][1].program == expected
    assert warm_command[1] == "-code" and _PAYLOAD_PATH_RE.search(warm_command[2])
    assert warm_process.delivered == expected
    assert tuple(served.command) == tuple(warm_command)
    assert _evaluate_program_files(project_paths) == []


@pytest.mark.asyncio
async def test_an_expression_of_200000_characters_reaches_the_file_whole(
    project_paths, monkeypatch
) -> None:
    expression = "1+" * 99_999 + "10"
    assert len(expression) == 200_000
    backend = _program_backend(project_paths, sandbox_enabled=False, restricted_symbols=[])
    seen: dict[str, str] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        assert command[1] == "-file"
        seen["program"] = Path(command[2]).read_text(encoding="utf-8")
        return _FakeProcess(stdout=_capture_stdout(result="100009"))

    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate(expression)

    assert result.success is True
    assert seen["program"] == _expected_program(backend, expression)
    assert json.dumps(expression) in seen["program"]


@pytest.mark.asyncio
async def test_two_calls_with_the_runtime_directory_there_already_each_get_a_file(
    project_paths, monkeypatch
) -> None:
    """The runtime directory a project's initialization makes: each call
    starts the launcher with ``-file`` on a file that is there, and leaves
    none."""
    project_paths.ensure_dirs()
    assert project_paths.wolfram_runtime_dir.is_dir()
    backend = _program_backend(project_paths)
    seen: list[tuple[tuple, bool]] = []

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        seen.append((command, command[1] == "-file" and Path(command[2]).is_file()))
        return _FakeProcess(stdout=_capture_stdout(result="2"))

    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    results = [await backend.evaluate("1+1") for _ in range(2)]

    assert [result.success for result in results] == [True, True]
    assert [(command[:2], there) for command, there in seen] == [
        (("/usr/bin/wolframscript", "-file"), True)
    ] * 2
    assert _evaluate_program_files(project_paths) == []


@pytest.mark.asyncio
async def test_three_calls_at_once_have_three_files_each_holding_its_own_expression(
    project_paths, monkeypatch
) -> None:
    backend = _program_backend(project_paths, max_concurrent=3)
    expressions = ["11+1", "22+2", "33+3"]
    arrived: list[str] = []
    all_arrived = asyncio.Event()
    seen: dict[str, tuple[Path, str, list[Path]]] = {}

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        assert command[1] == "-file"
        program_path = Path(command[2])
        arrived.append(str(program_path))
        if len(arrived) == len(expressions):
            all_arrived.set()
        await all_arrived.wait()
        program = program_path.read_text(encoding="utf-8")
        (expression,) = [item for item in expressions if json.dumps(item) in program]
        seen[expression] = (program_path, program, _evaluate_program_files(project_paths))
        return _FakeProcess(stdout=_capture_stdout(result=expression))

    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    results = await asyncio.wait_for(
        asyncio.gather(*(backend.evaluate(item) for item in expressions)), 10
    )

    assert [result.output for result in results] == expressions
    paths = [seen[item][0] for item in expressions]
    assert len(set(paths)) == 3
    for expression in expressions:
        program_path, program, there = seen[expression]
        assert program == _expected_program(backend, expression)
        assert sorted(there) == sorted(paths)
    assert _evaluate_program_files(project_paths) == []


#: A stand-in launcher for a call that is cancelled: it reads the program file
#: it is handed, says so, and waits.
_WAITING_LAUNCHER = """
import sys, time
program = open(sys.argv[2], encoding="utf-8").read()
with open(sys.argv[1], "w") as handle:
    handle.write(str(len(program)))
time.sleep(30)
"""


@pytest.mark.asyncio
async def test_a_cancelled_call_leaves_no_program_file_and_no_launcher(
    project_paths, monkeypatch, tmp_path
) -> None:
    from openphysics.oscompat import ProcessTreeController

    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=["Run"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
        process_controller=ProcessTreeController(),
    )
    read_file = tmp_path / "launcher-read"
    real_spawn = asyncio.create_subprocess_exec
    launchers: list[asyncio.subprocess.Process] = []

    async def waiting_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        assert command[1] == "-file"
        process = await real_spawn(
            sys.executable,
            "-c",
            _WAITING_LAUNCHER,
            str(read_file),
            command[2],
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
        )
        launchers.append(process)
        return process

    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", waiting_spawn)
    try:
        call = asyncio.create_task(backend.evaluate("1+1"))
        deadline = time.monotonic() + 10
        while not read_file.exists() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert read_file.exists()
        assert len(_evaluate_program_files(project_paths)) == 1

        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(call, 10)

        assert int(read_file.read_text()) == len(_expected_program(backend, "1+1"))
        assert _evaluate_program_files(project_paths) == []
        assert len(launchers) == 1
        assert _process_gone(launchers[0].pid)
    finally:
        for launcher in launchers:
            _kill_if_running(launcher.pid)


@pytest.mark.asyncio
async def test_a_removal_of_the_program_file_that_raises_leaves_the_result_as_it_was(
    project_paths, monkeypatch
) -> None:
    real_unlink = Path.unlink
    attempts: list[Path] = []

    def failing_unlink(self, *args, **kwargs):
        if self.name.startswith(_EVALUATE_PROGRAM_PREFIX):
            attempts.append(self)
            raise PermissionError(13, "The file is in use by another process")
        return real_unlink(self, *args, **kwargs)

    backend = _program_backend(project_paths)
    commands = _install_spawn(
        monkeypatch, backend, [_FakeProcess(stdout=_capture_stdout(result="2"))]
    )
    monkeypatch.setattr(Path, "unlink", failing_unlink)

    result = await backend.evaluate("1+1")

    assert commands[0][1] == "-file"
    assert attempts == [Path(commands[0][2])]
    assert (result.success, result.output, result.error) == (True, "2", None)


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "linux", reason="Linux single-argument limit")
async def test_script_program_over_the_argument_limit_is_refused_before_spawn(project_paths, monkeypatch):
    backend = _program_backend(project_paths, operating_mode="script", wolframscript_command=["route"])
    limit = 32 * os.sysconf("SC_PAGE_SIZE")
    commands = _install_spawn(monkeypatch, backend, [_FakeProcess(stdout=_capture_stdout(result="2"))])
    result = await backend.evaluate('"' + "a" * limit + '"')
    assert commands == []
    assert not result.success and f"{limit:,} bytes" in result.error


@pytest.mark.parametrize("mode", ["auto", "binary", "script"])
def test_known_process_routes_are_refused_in_source_and_bound_in_the_kernel(project_paths, mode):
    backend = _program_backend(
        project_paths, operating_mode=mode, wolframscript_path="/launcher",
        wolframscript_command=["route"], restricted_symbols=["Run", "OpenRead", "OpenWrite"],
    )
    wrapped = backend._sandbox_wrap("Null")
    for symbol in ("LinkLaunch", "Install", "ExternalEvaluate", "StartExternalSession",
                   "JLink`InstallJava", "JLink`ReinstallJava"):
        assert backend._prescan(symbol + "[1]", True) == symbol
        if symbol == "LinkLaunch":
            assert "MemberQ[Values[codexFrontEndCommands], s]" in wrapped
        else:
            assert backend._sandbox_thrower_binding(symbol) in wrapped
    for call, name in [('OpenRead["!"]', "OpenRead"), ('OpenWrite[File["!"]]', "OpenWrite"),
                       ('Get["!"]', "Get"), ('1 >> "!"', "Put"), ('<< "!"', "Get")]:
        assert backend._prescan(call, True) == name
    assert backend._prescan('Print["!"] (* Get["!"] *)', True) is None


@pytest.mark.parametrize("mode", ["auto", "binary", "script"])
def test_process_guard_is_mandatory_with_an_empty_saved_list(project_paths, mode):
    backend = _program_backend(
        project_paths, operating_mode=mode, wolframscript_path="/launcher",
        wolframscript_command=["route"], restricted_symbols=[],
    )
    wrapped = backend._sandbox_wrap("Null")
    for symbol in ("Run", "RunProcess", "StartProcess", "SystemOpen", "RunThrough", "Install"):
        assert backend._prescan(symbol, True) == symbol
        assert backend._sandbox_thrower_binding(symbol) in wrapped
    for call, symbol in [
        ('Find["!", "example"]', "Find"), ('ReadByteArray[File["!"]]', "ReadByteArray"),
        ('Skip["!", Word]', "Skip"), ('DumpGet["!"]', "DumpGet"),
        ('Needs["OpenPhysicsTestPackage`", "!"]', "Needs"),
    ]:
        assert backend._prescan(call, True) == symbol
        assert f"PrependTo[DownValues[{symbol}]" in wrapped


def test_linux_inline_argument_limit_counts_the_null_terminator(monkeypatch):
    from openphysics.capabilities import mathematica

    monkeypatch.setattr(mathematica, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(mathematica.os, "sysconf", {"SC_PAGE_SIZE": 4096, "SC_ARG_MAX": 2097152}.__getitem__,
                        raising=False)
    assert mathematica._inline_command_error(["route", "-code", "a" * 131_071]) is None
    assert mathematica._inline_command_error(["route", "-code", "a" * 131_072]) == (
        "A Wolfram command argument requires more than the Linux limit of 131,072 bytes "
        "including its terminating NUL. Put the expression in a script and call run_wolfram_script."
    )


def test_explicit_sandbox_installs_the_guard_over_a_disabled_default(project_paths):
    backend = _program_backend(project_paths, sandbox_enabled=False)
    code, error = backend._build_inline_capture_code(
        expression="1", sandboxed=True, libraries=[], output_form="plain",
    )
    assert error is None and "DownValues[LinkLaunch]" in code


def test_windows_inline_limit_includes_the_quoted_route_and_utf16_terminator(monkeypatch):
    from openphysics.capabilities import mathematica

    monkeypatch.setattr(mathematica, "sys", SimpleNamespace(platform="win32"))
    prefix = ["a route", "-code"]
    command = [*prefix, "😀" * 16375]
    size = len(mathematica.subprocess.list2cmdline(command).encode("utf-16-le")) // 2 + 1
    command[-1] += "x" * (32767 - size)
    assert mathematica._inline_command_error(command) is None
    command[-1] += "x"
    assert "32,767 UTF-16 code units" in mathematica._inline_command_error(command)


def test_posix_inline_limit_includes_the_child_environment(monkeypatch):
    from openphysics.capabilities import mathematica

    monkeypatch.setattr(mathematica, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(mathematica.os, "sysconf", lambda key: 2048, raising=False)
    monkeypatch.setattr(mathematica, "mathematica_child_environment", lambda: {"HOME": "a" * 1024})
    assert mathematica._inline_command_error(["route", "-code", "a" * 100]) is None
    assert "2,048 bytes" in mathematica._inline_command_error(["route", "-code", "a" * 1024])
