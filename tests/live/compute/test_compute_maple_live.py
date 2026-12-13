from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from contextlib import suppress
from pathlib import Path

import pytest

from openphysics.capabilities.maple import MapleConfig, MapleKernelBackend
from openphysics.capabilities.maple_paths import resolve_maple_kernel


def _maple_available() -> bool:
    kernel = resolve_maple_kernel()
    if kernel is None:
        return False
    path: str | None = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".mpl", delete=False) as handle:
            handle.write('printf("%d\\n", 1 + 1):\n')
            path = handle.name
    except OSError:
        return False
    try:
        result = subprocess.run(
            [kernel.cmaple, "-q", path],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=20,
            env=kernel.env(),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    finally:
        if path is not None:
            with suppress(OSError):
                os.unlink(path)
    return result.returncode == 0 and "2" in result.stdout


pytestmark = pytest.mark.skipif(
    not _maple_available(),
    reason="cmaple is not available for live Maple integration tests",
)


def _backend(project_paths) -> MapleKernelBackend:
    return MapleKernelBackend(
        project_paths,
        MapleConfig(enabled=True, sandbox_enabled=False, trusted_library_dirs=[], ram_limit_mb=0),
    )


def _sandbox_backend(project_paths, restricted_symbols: list[str]) -> MapleKernelBackend:
    return MapleKernelBackend(
        project_paths,
        MapleConfig(
            enabled=True,
            sandbox_enabled=True,
            trusted_library_dirs=[],
            restricted_symbols=restricted_symbols,
            ram_limit_mb=0,
        ),
    )


@pytest.mark.asyncio
async def test_live_inline_plain_and_tex(project_paths) -> None:
    backend = _backend(project_paths)

    plain = await backend.evaluate("int(x^2, x)", output_form="plain")
    tex = await backend.evaluate("int(x^2, x)", output_form="tex")

    assert plain.success is True, plain.error
    assert "x^3" in plain.output
    assert "\\frac" not in plain.output
    assert tex.success is True, tex.error
    assert "\\frac" in tex.output


@pytest.mark.asyncio
async def test_live_expression_sequence_is_not_truncated(project_paths) -> None:
    # A bare `sprintf("%a", __op_val)` spreads an expression sequence and keeps
    # only the first operand; the capture wrapper must render the whole result.
    backend = _backend(project_paths)

    roots = await backend.evaluate("solve(x^2 = 4, x)", output_form="plain")
    assert roots.success is True, roots.error
    assert "2" in roots.output and "-2" in roots.output

    seq = await backend.evaluate("seq(i, i = 1 .. 3)", output_form="plain")
    assert seq.success is True, seq.error
    assert seq.output == "1, 2, 3"

    tex_roots = await backend.evaluate("solve(x^2 = 4, x)", output_form="tex")
    assert tex_roots.success is True, tex_roots.error
    assert "-2" in tex_roots.output


@pytest.mark.asyncio
async def test_live_null_result_is_clean_empty(project_paths) -> None:
    # NULL (the empty sequence) is a valid result, not an error: it must come
    # back as success with empty output rather than a sprintf/latex failure.
    backend = _backend(project_paths)

    plain = await backend.evaluate("NULL", output_form="plain")
    assert plain.success is True, plain.error
    assert plain.output == ""

    tex = await backend.evaluate("NULL", output_form="tex")
    assert tex.success is True, tex.error
    assert tex.output == ""


@pytest.mark.asyncio
async def test_live_error_is_reported(project_paths) -> None:
    backend = _backend(project_paths)
    result = await backend.evaluate("1/0", output_form="plain")
    assert result.success is False
    assert "division by zero" in (result.error or "")


@pytest.mark.asyncio
async def test_live_script_execution_captures_print_and_last_value(project_paths) -> None:
    script_path = project_paths.root / "scripts" / "live_example.mpl"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(
        'printf("%s\\n", "openphysics-live-script"):\n6 * 7;\n',
        encoding="utf-8",
    )

    backend = _backend(project_paths)
    result = await backend.run_script("scripts/live_example.mpl")

    assert result.success is True, result.error
    assert "openphysics-live-script" in result.output
    assert "42" in result.output


@pytest.mark.asyncio
async def test_live_sandbox_allows_cas_blocks_system_at_kernel(project_paths) -> None:
    # restricted_symbols=[] disables the pre-scan, so the kernel's own secure
    # mode is what must block the system call.
    backend = _sandbox_backend(project_paths, restricted_symbols=[])

    ok = await backend.evaluate("int(x^2, x)", output_form="plain")
    assert ok.success is True, ok.error
    assert "x^3" in ok.output

    blocked = await backend.evaluate('system("echo pwned")', output_form="plain")
    assert blocked.success is False
    assert "system" in (blocked.error or "") or "permission denied" in (blocked.error or "")


@pytest.mark.asyncio
async def test_live_prescan_blocks_system_before_kernel(project_paths) -> None:
    backend = _sandbox_backend(project_paths, restricted_symbols=["system"])
    result = await backend.evaluate('system("echo pwned")', output_form="plain")
    assert result.success is False
    assert "pre-scan" in (result.error or "")


@pytest.mark.asyncio
async def test_live_sandboxed_run_script_reads_allowlisted_path(project_paths) -> None:
    script_path = project_paths.root / "scripts" / "sb.mpl"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text("2 + 3;\n", encoding="utf-8")

    backend = _sandbox_backend(project_paths, restricted_symbols=[])
    result = await backend.run_script("scripts/sb.mpl")

    assert result.success is True, result.error
    assert "5" in result.output


def _build_mla_fixture(directory: Path, name: str) -> Path:
    """Build a real ``.mla`` archive exporting ``greet`` (needs write -> no -z)."""
    kernel = resolve_maple_kernel()
    assert kernel is not None
    mla = directory / f"{name}.mla"
    build = directory / "build.mpl"
    build.write_text(
        f'savelibname := "{mla}":\n'
        "LibraryTools:-Create(savelibname):\n"
        'greet := proc() return "hello from mylib"; end proc:\n'
        "savelib('greet'):\n",
        encoding="utf-8",
    )
    subprocess.run(
        [kernel.cmaple, "-q", str(build)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        env=kernel.env(),
    )
    return mla


@pytest.mark.asyncio
async def test_live_trusted_library_loads_under_sandbox(project_paths, tmp_path: Path) -> None:
    libs = tmp_path / "mlibs"
    libs.mkdir()
    mla = _build_mla_fixture(libs, "mylib")
    assert mla.exists(), "fixture .mla was not built"

    backend = MapleKernelBackend(
        project_paths,
        MapleConfig(
            enabled=True,
            sandbox_enabled=True,
            trusted_library_dirs=[str(libs)],
            restricted_symbols=[],
            ram_limit_mb=0,
        ),
    )

    listed = await backend.list_libraries()
    assert "mylib" in [record.name for record in listed]

    result = await backend.evaluate("greet()", libraries=["mylib"], output_form="plain")
    assert result.success is True, result.error
    assert "hello from mylib" in result.output
    assert [lib.name for lib in result.libraries] == ["mylib"]


@pytest.mark.asyncio
async def test_live_script_mode_routes_through_wrapper(project_paths, tmp_path: Path) -> None:
    # The drop-in command override: a trivial routing wrapper that re-establishes
    # the kernel env (script mode passes env=None) and execs the real cmaple,
    # forwarding the same CLI args + the program on its inherited stdin. The
    # routed result must match driving the kernel directly. The two-token command
    # [python, wrapper] also exercises the multi-token prepend.
    kernel = resolve_maple_kernel()
    assert kernel is not None
    lib_var = (
        "PATH"
        if sys.platform == "win32"
        else "DYLD_LIBRARY_PATH"
        if sys.platform == "darwin"
        else "LD_LIBRARY_PATH"
    )
    wrapper = tmp_path / "route_maple.py"
    wrapper.write_text(
        "import os, sys\n"
        f"os.environ['MAPLE'] = {kernel.root!r}\n"
        f"_prev = os.environ.get({lib_var!r}, '')\n"
        f"os.environ[{lib_var!r}] = {kernel.bindir!r} + (os.pathsep + _prev if _prev else '')\n"
        f"os.execv({kernel.cmaple!r}, [{kernel.cmaple!r}, *sys.argv[1:]])\n",
        encoding="utf-8",
    )

    backend = MapleKernelBackend(
        project_paths,
        MapleConfig(
            enabled=True,
            operating_mode="script",
            maple_command=[sys.executable, str(wrapper)],
            sandbox_enabled=False,
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )

    plain = await backend.evaluate("int(x^2, x)", output_form="plain")
    assert plain.success is True, plain.error
    assert "x^3" in plain.output

    script_path = project_paths.root / "scripts" / "routed.mpl"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text('printf("%s\\n", "routed-script"):\n6 * 7;\n', encoding="utf-8")
    scripted = await backend.run_script("scripts/routed.mpl")
    assert scripted.success is True, scripted.error
    assert "routed-script" in scripted.output
    assert "42" in scripted.output
