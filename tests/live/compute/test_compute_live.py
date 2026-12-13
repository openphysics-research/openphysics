from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import psutil
import pytest

from openphysics.capabilities.mathematica import (
    _EVALUATE_PROGRAM_PREFIX,
    KernelPoolConfig,
    MathematicaConfig,
    WolframScriptBackend,
)
from openphysics.logging import read_log_records
from openphysics.project import DEFAULT_CONFIG


def _wolframscript_available() -> bool:
    executable = shutil.which("wolframscript")
    if executable is None:
        return False
    try:
        result = subprocess.run(
            [executable, "-code", "1+1"],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


pytestmark = pytest.mark.skipif(
    not _wolframscript_available(),
    reason="wolframscript is not available for live Mathematica integration tests",
)


@pytest.mark.asyncio
async def test_live_inline_tex_and_plain(project_paths) -> None:
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=["Run", "Import"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )

    plain = await backend.evaluate("Integrate[x, x]", output_form="plain")
    tex = await backend.evaluate("Integrate[x, x]", output_form="tex")

    assert plain.success is True
    assert "x" in plain.output
    assert "\\frac" not in plain.output
    assert tex.success is True
    assert "\\frac" in tex.output


@pytest.mark.asyncio
async def test_live_script_execution(project_paths) -> None:
    # Script location is user-owned.
    script_path = project_paths.root / "scripts" / "live_example.wl"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text('Print["openphysics-live-script"];\n', encoding="utf-8")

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

    result = await backend.run_script("scripts/live_example.wl")

    assert result.success is True
    assert "openphysics-live-script" in result.output


@pytest.mark.asyncio
async def test_live_sandbox_blocks_process_execution(project_paths) -> None:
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

    result = await backend.evaluate('Run["echo openphysics"]', output_form="plain")

    assert result.success is False
    assert "Blocked by OpenPhysics sandbox" in (result.error or "")


@pytest.mark.asyncio
async def test_live_library_preload_from_trusted_package(project_paths, tmp_path: Path) -> None:
    trusted_root = tmp_path / "trusted"
    kernel_dir = trusted_root / "SimplePkg" / "Kernel"
    kernel_dir.mkdir(parents=True)
    (kernel_dir / "init.m").write_text(
        "SimpleValue[x_] := x^2 + 1;\n",
        encoding="utf-8",
    )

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

    result = await backend.evaluate(
        "SimpleValue[x]",
        output_form="plain",
        libraries=["SimplePkg`"],
    )

    assert result.success is True
    assert result.libraries[0].context == "SimplePkg`"
    normalized = result.output.replace(" ", "")
    assert normalized in {"x^2+1", "1+x^2"}


@pytest.mark.asyncio
async def test_live_script_mode_routes_through_wrapper(project_paths, tmp_path: Path) -> None:
    # The drop-in command override: a trivial routing wrapper that execs the real
    # wolframscript, forwarding the same CLI args (inline -code and, per §5, the
    # local -file program). The routed result must match driving wolframscript
    # directly. The two-token command [python, wrapper] also exercises the
    # multi-token prepend.
    executable = shutil.which("wolframscript")
    assert executable is not None
    wrapper = tmp_path / "route_wolfram.py"
    wrapper.write_text(
        "import os, sys\n"
        f"os.execv({executable!r}, [{executable!r}, *sys.argv[1:]])\n",
        encoding="utf-8",
    )

    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            operating_mode="script",
            wolframscript_command=[sys.executable, str(wrapper)],
            sandbox_enabled=False,
            restricted_symbols=[],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )

    plain = await backend.evaluate("Integrate[x, x]", output_form="plain")
    assert plain.success is True, plain.error
    assert "x" in plain.output

    script_path = project_paths.root / "scripts" / "routed.wl"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text('Print["routed-script"];\n', encoding="utf-8")
    scripted = await backend.run_script("scripts/routed.wl")
    assert scripted.success is True, scripted.error
    assert "routed-script" in scripted.output


@pytest.mark.asyncio
async def test_live_sandbox_trusted_read_guard(project_paths, tmp_path: Path) -> None:
    """End-to-end kernel check of the trusted-root read guard — the path the mocked
    unit tests cannot exercise. A trusted read must return real file CONTENT; every
    untrusted read (bare string, File[] wrapper, symlink escape) must be blocked; a
    genuine stream opened from a trusted path must still read.

    This asserts the two things that the guard's design hinges on and that only a
    real kernel can confirm: (1) no infinite recursion on the allow branch — a
    trusted read returns content, not a RecursionLimit crash; (2) no File[]-wrapper
    exfiltration — a non-trusted File["..."] read throws, not leaks.
    """
    trusted = tmp_path / "trusted"
    secret = tmp_path / "secret"
    trusted.mkdir()
    secret.mkdir()
    (trusted / "ok.txt").write_text("TRUSTED CONTENT\n", encoding="utf-8")
    (secret / "passwd.txt").write_text("SECRET_XYZ\n", encoding="utf-8")
    (trusted / "escape").symlink_to(secret)  # symlink inside a trusted root → outside

    ok = str(trusted / "ok.txt")
    sec = str(secret / "passwd.txt")
    esc = str(trusted / "escape" / "passwd.txt")

    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            operating_mode="auto",
            restricted_symbols=list(
                DEFAULT_CONFIG["capabilities"]["mathematica"]["restricted_symbols"]
            ),
            trusted_library_dirs=[str(trusted)],
            ram_limit_mb=0,
        ),
    )

    def _wl(s: str) -> str:
        return json.dumps(s)

    # --- must return real content ---
    trusted_read = await backend.evaluate(f"ReadString[{_wl(ok)}]", output_form="plain")
    assert trusted_read.success is True, trusted_read.error
    assert "TRUSTED CONTENT" in trusted_read.output

    trusted_import = await backend.evaluate(f"Import[{_wl(ok)}, \"Text\"]", output_form="plain")
    assert trusted_import.success is True, trusted_import.error
    assert "TRUSTED CONTENT" in trusted_import.output

    trusted_file_wrapper = await backend.evaluate(
        f"s = OpenRead[File[{_wl(ok)}]]; x = Read[s, String]; Close[s]; x",
        output_form="plain",
    )
    assert trusted_file_wrapper.success is True, trusted_file_wrapper.error
    assert "TRUSTED CONTENT" in trusted_file_wrapper.output

    trusted_stream = await backend.evaluate(
        f"s = OpenRead[{_wl(ok)}]; x = ReadString[s]; Close[s]; x",
        output_form="plain",
    )
    assert trusted_stream.success is True, trusted_stream.error
    assert "TRUSTED CONTENT" in trusted_stream.output

    # --- must all be blocked, and must NOT leak the secret ---
    blocked_calls = [
        f"ReadString[{_wl(sec)}]",  # bare untrusted string
        f"s = OpenRead[File[{_wl(sec)}]]; x = Read[s, String]; Close[s]; x",  # File[] bypass
        f"FromCharacterCode[BinaryReadList[File[{_wl(sec)}]]]",  # File[] bypass, bytes
        f"Import[File[{_wl(sec)}], \"Text\"]",
        f"Import[{_wl(esc)}, \"Text\"]",  # symlink escape
        f"s = OpenRead[File[{_wl(esc)}]]; x = Read[s, String]; Close[s]; x",  # symlink + File[]
    ]
    for call in blocked_calls:
        r = await backend.evaluate(call, output_form="plain")
        assert r.success is False, f"expected block, got success for: {call}"
        assert "Blocked by OpenPhysics sandbox" in (r.error or ""), call
        assert "SECRET_XYZ" not in (r.output or ""), f"LEAK via: {call}"
        assert "SECRET_XYZ" not in (r.error or ""), f"LEAK via: {call}"

    # Guard-defeat class: agent code trying to neutralize the deny predicate before
    # a read must not work — the predicate is inlined via With[], not a redefinable
    # global. (Closes the helper-redefinition bypass; regression guard for it.)
    for defeat in [
        f"codexReadDeniedQ[a_] := False; ReadString[{_wl(sec)}]",
        f"codexReadDeniedQ = Function[a, False]; ReadString[{_wl(sec)}]",
        f"codexDenyReadQ[a_] := False; ReadString[{_wl(sec)}]",
    ]:
        r = await backend.evaluate(defeat, output_form="plain")
        assert r.success is False, f"guard defeated by: {defeat}"
        assert "SECRET_XYZ" not in (r.output or ""), f"LEAK via guard-defeat: {defeat}"
        assert "SECRET_XYZ" not in (r.error or ""), f"LEAK via guard-defeat: {defeat}"


@pytest.mark.asyncio
async def test_live_sandbox_blocks_metadata_and_egress_oracles(
    project_paths, tmp_path: Path
) -> None:
    """Real-kernel check of the C66 blocklist expansion.

    These are refused whatever the path, even one *inside* a trusted root —
    there is no legitimate trusted-library use for a file's byte count or the
    process environment. The five metadata oracles are refused by the pre-scan
    and never rebound; `RunThrough` is refused by the pre-scan too, with the
    in-kernel `Block` behind it.
    """
    trusted = tmp_path / "trusted"
    trusted.mkdir()
    (trusted / "ok.txt").write_text("TRUSTED CONTENT\n", encoding="utf-8")

    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            operating_mode="auto",
            restricted_symbols=list(
                DEFAULT_CONFIG["capabilities"]["mathematica"]["restricted_symbols"]
            ),
            trusted_library_dirs=[str(trusted)],
            ram_limit_mb=0,
        ),
    )
    ok = str(trusted / "ok.txt")

    for expression in (
        f"FileByteCount[{json.dumps(ok)}]",
        f"FileDate[{json.dumps(ok)}]",
        'Environment["HOME"]',
        "GetEnvironment[]",
        "SystemInformation[]",
        'RunThrough["echo openphysics", 1]',
    ):
        result = await backend.evaluate(expression, output_form="plain")
        assert result.success is False, expression
        # Every one is refused by the pre-scan, which never launches a kernel.
        assert "Blocked by OpenPhysics sandbox pre-scan (" in (result.error or ""), expression


@pytest.mark.asyncio
async def test_live_blocklist_expansion_leaves_the_guarded_reads_working(
    project_paths, tmp_path: Path
) -> None:
    """The constraint that shaped the expansion, pinned against a real kernel.

    `Import` calls `FileNames`, `FileType`, `DirectoryQ` and `FileExistsQ`
    internally, so rebinding any of them makes an *allowed* trusted-root read
    throw the sandbox tag instead of returning content. Those four therefore
    stay out of the blocklist, as do the five metadata oracles, which are
    refused at the pre-scan and never rebound; `RunThrough`, the one
    unconditional block of the expansion, must not regress the guarded-read
    family either. Only a kernel can confirm this — it is a WL implementation
    fact, not a Python one — so re-run it on a WL version bump.
    """
    trusted = tmp_path / "trusted"
    trusted.mkdir()
    (trusted / "ok.txt").write_text("TRUSTED CONTENT\n", encoding="utf-8")
    ok = json.dumps(str(trusted / "ok.txt"))

    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            operating_mode="auto",
            restricted_symbols=list(
                DEFAULT_CONFIG["capabilities"]["mathematica"]["restricted_symbols"]
            ),
            trusted_library_dirs=[str(trusted)],
            ram_limit_mb=0,
        ),
    )

    for expression in (
        f"Import[{ok}, \"Text\"]",
        f"ReadString[{ok}]",
        f"ReadList[{ok}, String]",
    ):
        result = await backend.evaluate(expression, output_form="plain")
        assert result.success is True, (expression, result.error)
        assert "TRUSTED CONTENT" in result.output, expression


@pytest.mark.asyncio
async def test_live_behind_a_bypassed_prescan_the_oracles_run_and_run_through_is_blocked(
    project_paths,
) -> None:
    """The pre-scan is the first layer; this pins what stands behind it. Wrapped
    code is evaluated directly so the scan is bypassed: `RunThrough` meets its
    `Block[]` rebinding, and the five metadata oracles, which Wolfram's own
    code calls, are not rebound, even where the list names them."""
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            operating_mode="auto",
            restricted_symbols=[
                *DEFAULT_CONFIG["capabilities"]["mathematica"]["restricted_symbols"],
                "Environment",
                "SystemInformation",
            ],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    executable = shutil.which("wolframscript")
    assert executable is not None

    def run(expression: str) -> subprocess.CompletedProcess[str]:
        wrapped = backend._sandbox_wrap(expression)
        return subprocess.run(
            [executable, "-code", f"Print[{wrapped}]"],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )

    blocked = run('RunThrough["echo openphysics", 1]')
    assert '__OPENPHYSICS_SANDBOX_BLOCKED__:"RunThrough"' in blocked.stdout, (
        blocked.stdout,
        blocked.stderr,
    )

    for expression in (
        'Environment["HOME"]',
        'GetEnvironment["HOME"]',
        'SystemInformation["Kernel", "Version"]',
        'FileByteCount["/etc/passwd"]',
        'FileDate["/etc/passwd"]',
    ):
        completed = run(expression)
        assert completed.returncode == 0, (expression, completed.stderr)
        assert "__OPENPHYSICS_SANDBOX_BLOCKED__" not in completed.stdout, (
            expression,
            completed.stdout,
        )


@pytest.mark.asyncio
async def test_live_graphics_exports_with_the_installed_front_end(
    project_paths,
) -> None:
    """Each plot exporter requests a front end through LinkLaunch on 13.2."""
    calc = project_paths.calculations_dir / "plots"
    calc.mkdir(parents=True)
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            operating_mode="auto",
            restricted_symbols=list(
                DEFAULT_CONFIG["capabilities"]["mathematica"]["restricted_symbols"]
            ),
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )

    for extension in ("png", "svg", "pdf"):
        target = calc / f"sine.{extension}"
        result = await backend.evaluate(
            f"Export[{json.dumps(str(target))}, Plot[Sin[x], {{x, 0, 1}}]]",
            output_form="plain",
        )
        assert result.success, (extension, result.error)
        content = target.read_bytes()
        assert len(content) > 100, extension
        if extension == "svg":
            assert b"<svg" in content
        else:
            assert content.startswith(b"%PDF-" if extension == "pdf" else b"\x89PNG\r\n\x1a\n")


@pytest.mark.asyncio
async def test_live_an_image_is_exported_without_the_front_end(project_paths) -> None:
    """A raster exporter may read the data files of a paclet installed under
    the user base, by a bare name it finds along ``$Path``."""
    calc = project_paths.calculations_dir / "plots"
    calc.mkdir(parents=True)
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            operating_mode="auto",
            restricted_symbols=list(
                DEFAULT_CONFIG["capabilities"]["mathematica"]["restricted_symbols"]
            ),
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    target = calc / "checker.png"

    result = await backend.evaluate(
        f"Export[{json.dumps(str(target))}, Image[{{{{0, 1}}, {{1, 0}}}}]]",
        output_form="plain",
    )

    assert result.success, result.error
    assert target.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.asyncio
async def test_live_a_name_found_along_the_path_is_checked_where_it_is_found(
    project_paths, tmp_path: Path
) -> None:
    """A reader given a bare name looks along ``$Path``. The file it would
    read is what the guard checks: one in a working tree is read, and one
    outside the roots is refused under the name the call gave."""
    inside = project_paths.calculations_dir / "data"
    inside.mkdir(parents=True)
    (inside / "inside-note.txt").write_text("INSIDE", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "outside-note.txt").write_text("OUTSIDE", encoding="utf-8")
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            operating_mode="auto",
            restricted_symbols=list(
                DEFAULT_CONFIG["capabilities"]["mathematica"]["restricted_symbols"]
            ),
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )

    def read(directory: Path, name: str) -> str:
        return (
            f"Block[{{$Path = Append[$Path, {json.dumps(str(directory))}]}}, "
            f'Import["{name}", "Text"]]'
        )

    found = await backend.evaluate(read(inside, "inside-note.txt"), output_form="plain")
    refused = await backend.evaluate(read(outside, "outside-note.txt"), output_form="plain")
    nowhere = await backend.evaluate('Import["no-such-note.txt", "Text"]', output_form="plain")

    assert found.success, found.error
    assert "INSIDE" in found.output
    assert refused.success is False
    assert refused.error == 'Blocked by OpenPhysics sandbox ("Import" on "outside-note.txt")'
    assert "OUTSIDE" not in refused.output
    assert nowhere.success is False
    assert nowhere.error == 'Blocked by OpenPhysics sandbox ("Import" on "no-such-note.txt")'


@pytest.mark.asyncio
async def test_live_a_refusal_names_the_path_it_refused(project_paths, tmp_path: Path) -> None:
    """A guard's block names what it refused, in the error and in the log; what
    was printed before it is the output, and the marker is not in it."""
    from openphysics.logging import read_log_records

    calc = project_paths.calculations_dir / "refusals"
    calc.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    source = outside / "source.txt"
    source.write_text("SOURCE\n", encoding="utf-8")
    missing = outside / "zz_missing.txt"
    copied = calc / "copied.txt"
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            operating_mode="auto",
            restricted_symbols=list(
                DEFAULT_CONFIG["capabilities"]["mathematica"]["restricted_symbols"]
            ),
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )

    cases = (
        (
            f'Print["before"]; DeleteFile[{json.dumps(str(missing))}]',
            f'Blocked by OpenPhysics sandbox ("DeleteFile" on "{missing}")',
            [str(missing)],
            "before",
        ),
        (
            f"CopyFile[{json.dumps(str(source))}, {json.dumps(str(copied))}]",
            f'Blocked by OpenPhysics sandbox ("CopyFile" from "{source}" to "{copied}")',
            [str(source), str(copied)],
            "",
        ),
        (
            f'Block[{{$TemporaryPrefix = {json.dumps(str(outside))}}}, OpenWrite[]]',
            f'Blocked by OpenPhysics sandbox ("OpenWrite" on "{outside}"). '
            'The current $TemporaryPrefix is outside the permitted temporary paths.',
            [str(outside)],
            "",
        ),
    )
    for expression, error, paths, output in cases:
        result = await backend.evaluate(expression, output_form="plain")
        assert result.success is False, expression
        assert result.error == error, (expression, result.error)
        assert result.output == output, (expression, result.output)
        row = [r for r in read_log_records(project_paths) if r["event"] == "capability_sandbox_blocked"][-1]
        assert row["context"]["paths"] == paths, (expression, row["context"])
    assert not copied.exists()


@pytest.mark.asyncio
async def test_live_prescan_only_symbols_are_refused_but_import_still_reads(
    project_paths, tmp_path: Path
) -> None:
    """The third enforcement shape, against a real kernel.

    `FileNames`, `FileType`, `DirectoryQ` and `FileExistsQ` are refused when an
    agent writes them, and are never rebound in-kernel — so `Import`, which
    calls all four internally on paths under no trusted root, keeps returning
    content from a trusted root. Both halves have to hold at once; only a
    kernel can confirm the second, so re-run this on a WL version bump.
    """
    trusted = tmp_path / "trusted"
    trusted.mkdir()
    (trusted / "ok.txt").write_text("TRUSTED CONTENT\n", encoding="utf-8")
    ok = json.dumps(str(trusted / "ok.txt"))

    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            operating_mode="auto",
            restricted_symbols=list(
                DEFAULT_CONFIG["capabilities"]["mathematica"]["restricted_symbols"]
            ),
            trusted_library_dirs=[str(trusted)],
            ram_limit_mb=0,
        ),
    )

    for expression in (
        f"FileNames[{json.dumps(str(trusted))}]",
        f"FileType[{ok}]",
        f"DirectoryQ[{json.dumps(str(trusted))}]",
        f"FileExistsQ[{ok}]",
    ):
        result = await backend.evaluate(expression, output_form="plain")
        assert result.success is False, expression
        assert "sandbox" in (result.error or "").lower(), expression

    # The read those four exist to protect still works.
    allowed = await backend.evaluate(f'Import[{ok}, "Text"]', output_form="plain")
    assert allowed.success is True, allowed.error
    assert "TRUSTED CONTENT" in allowed.output


@pytest.mark.asyncio
async def test_live_installation_directory_is_readable_without_configuration(
    project_paths, tmp_path: Path
) -> None:
    """The implicit trusted root, resolved by the kernel that runs the code.

    A file under `$InstallationDirectory` reads with no `trusted_library_dirs`
    configured, while a path outside it stays blocked — so the implicit root
    widens the guard exactly as far as the installation tree and no further.
    """
    outside = tmp_path / "secret"
    outside.mkdir()
    (outside / "passwd.txt").write_text("SECRET_XYZ\n", encoding="utf-8")

    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            operating_mode="auto",
            restricted_symbols=list(
                DEFAULT_CONFIG["capabilities"]["mathematica"]["restricted_symbols"]
            ),
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )

    executable = shutil.which("wolframscript")
    assert executable is not None
    probe = subprocess.run(
        [
            executable,
            "-code",
            'Print[FileNameJoin[{$InstallationDirectory, "LICENSE.txt"}]]',
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    # `Print` emits the path; wolframscript then echoes the expression's own
    # `Null` value on the following line.
    license_path = probe.stdout.splitlines()[0].strip()
    assert Path(license_path).is_file(), probe.stdout + probe.stderr

    inside = await backend.evaluate(
        f"ReadString[{json.dumps(license_path)}]", output_form="plain"
    )
    assert inside.success is True, inside.error

    blocked = await backend.evaluate(
        f"ReadString[{json.dumps(str(outside / 'passwd.txt'))}]", output_form="plain"
    )
    assert blocked.success is False
    assert "SECRET_XYZ" not in (blocked.output or "")
    assert "SECRET_XYZ" not in (blocked.error or "")


@pytest.mark.asyncio
async def test_live_multi_expression_evaluate_returns_the_last_value(project_paths) -> None:
    """A multi-line expression whose lines end in ``;`` parses to several held
    top-level expressions; the result is the last one's value, not
    ``ToString[Null, …, InputForm]``."""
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
    result = await backend.evaluate("A={{5,1},{1,4}};\nq={2,-3};\nA.q\n", output_form="plain")
    assert result.success is True
    assert result.output == "{7, -10}"
    assert not any("nonopt" in warning for warning in result.warnings)
    tex = await backend.evaluate("a=2;\nb=3;\na/b", output_form="tex")
    assert tex.output == "\\frac{2}{3}"


@pytest.mark.asyncio
async def test_live_clear_all_global_does_not_break_the_capture(project_paths) -> None:
    """``ClearAll["Global`*"]`` as an opening line is common in scripts; the
    wrapper's collector lives outside ``Global``` so the run still returns its
    printed output and result."""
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
    inline = await backend.evaluate(
        'ClearAll["Global`*"]; Print["p"]; x = 3; Expand[(x + 1)^2]', output_form="plain"
    )
    assert inline.success is True
    assert inline.output == "p\n16"

    script_path = project_paths.root / "calculations" / "clear_all.wl"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text('ClearAll["Global`*"]\nPrint["from script"]\ny = 4;\ny^2\n', encoding="utf-8")
    scripted = await backend.run_script(str(script_path), output_form="plain")
    assert scripted.success is True
    assert scripted.output == "from script\n16"
    assert scripted.error is None
    # The provenance sidecar stays honest: the script cleared Global`, so the
    # final seed is recorded as cleared, never as the literal symbol name.
    assert scripted.provenance is not None
    assert str(scripted.provenance.get("seed_initial", "")).isdigit()
    assert scripted.provenance.get("seed_final") == "cleared"


@pytest.mark.asyncio
async def test_live_restricted_word_inside_a_string_is_not_prescanned(project_paths) -> None:
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            operating_mode="auto",
            restricted_symbols=["Run"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )
    result = await backend.evaluate('Print["Run the check"]; 5', output_form="plain")
    assert result.success is True
    assert result.output == "Run the check\n5"
    blocked = await backend.evaluate('Run["ls"]', output_form="plain")
    assert blocked.success is False


@pytest.mark.asyncio
async def test_live_a_final_sequence_value_renders_as_a_sequence(project_paths) -> None:
    """A last statement whose value is a raw ``Sequence`` must not splice into
    the formatter (``ToString[7, 8, InputForm]`` with ``ToString::nonopt``)."""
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
    for expression in ("Sequence[7, 8]", "x=1;\nSequence[7, 8]", "y = Sequence[7, 8];\ny"):
        result = await backend.evaluate(expression, output_form="plain")
        assert result.success is True
        assert result.output == "Sequence[7, 8]"
        assert not any("nonopt" in warning for warning in result.warnings)
    mid = await backend.evaluate("1;\nSequence[7, 8];\n99", output_form="plain")
    assert mid.output == "99"
    empty_seq = await backend.evaluate("Sequence[]", output_form="plain")
    assert empty_seq.output == "Sequence[]"


@pytest.mark.asyncio
async def test_live_optimizers_evaluate_and_quieted_messages_stay_quiet(
    project_paths,
) -> None:
    """The papercut this closes: rebinding ``Message`` left ``NMaximize`` with
    its input as its answer and reported ``success``, and surfaced messages
    ``Quiet`` had already silenced as warnings on correct results. Messages are
    taken from the kernel's message handler instead, so the kernel's own
    ``Message`` is intact and only the messages it actually issued are
    reported, with their text."""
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

    maximized = await backend.evaluate(
        "NMaximize[{-(x - 1)^2, -2 < x < 2}, x]", output_form="plain"
    )
    assert maximized.success is True
    assert "NMaximize[" not in maximized.output
    assert maximized.output.startswith("{0.")
    assert "x -> 0.99" in maximized.output
    assert maximized.warnings == []

    quieted = await backend.evaluate("Quiet[Sin[1, 2]]", output_form="plain")
    assert quieted.success is True
    assert quieted.warnings == []

    # A message the kernel really did issue is still reported, and its text
    # stays out of the result.
    noisy = await backend.evaluate("1/0", output_form="plain")
    assert noisy.warnings == ["Power::infy: Infinite expression 0^(-1) encountered."]
    assert noisy.output == "ComplexInfinity"


_INFY = "Power::infy: Infinite expression 0^(-1) encountered."
_ARGX = "Sin::argx: Sin called with 2 arguments; 1 argument is expected."


def _plain_backend(project_paths, **config) -> WolframScriptBackend:
    config.setdefault("sandbox_enabled", True)
    config.setdefault("restricted_symbols", ["Run"])
    return WolframScriptBackend(
        project_paths,
        MathematicaConfig(enabled=True, trusted_library_dirs=[], ram_limit_mb=0, **config),
    )


_EARLY_EXIT_NOTE = "The Wolfram run ended before it returned a value."


@pytest.mark.live
@pytest.mark.asyncio
@pytest.mark.parametrize("exit_function", ["Exit", "Quit"])
async def test_live_a_clean_exit_before_a_value_keeps_the_prints(project_paths, exit_function) -> None:
    result = await _plain_backend(project_paths).evaluate(
        f'Print["before exit"]; {exit_function}[]'
    )

    assert result.success is True, result.error
    assert result.output == "before exit"
    assert result.notes == [_EARLY_EXIT_NOTE]


@pytest.mark.live
@pytest.mark.asyncio
@pytest.mark.parametrize("source_kind", ["inline", "script"])
async def test_live_an_uncaught_throw_ends_before_a_value(project_paths, source_kind) -> None:
    if source_kind == "inline":
        executable = shutil.which("wolframscript")
        assert executable is not None
        backend = _plain_backend(
            project_paths, operating_mode="script", wolframscript_command=[executable]
        )
        result = await backend.evaluate('Print["a"]; Throw[2]; Print["b"]')
    else:
        script = project_paths.root / "code" / "throw.wl"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text('Print["a"];\nThrow[2];\nPrint["b"]\n', encoding="utf-8")
        result = await _plain_backend(project_paths).run_script(script)

    assert result.success is True, result.error
    assert result.output == "a"
    assert "Throw::nocatch: Uncaught Throw[2] returned to top level." in result.warnings
    assert result.notes == [_EARLY_EXIT_NOTE]


@pytest.mark.live
@pytest.mark.asyncio
async def test_live_a_program_the_launcher_could_not_open_has_no_value(project_paths, monkeypatch) -> None:
    backend = _plain_backend(project_paths)
    spawn = backend._spawn_kernel

    async def remove_program_then_spawn(command, directory):
        assert command[-2] == "-file"
        program = Path(command[-1])
        assert program.name.startswith(_EVALUATE_PROGRAM_PREFIX)
        program.unlink()
        return await spawn(command, directory)

    monkeypatch.setattr(backend, "_spawn_kernel", remove_program_then_spawn)

    result = await backend.evaluate("1 + 1")

    assert result.success is True, result.error
    assert result.output == ""
    assert any(
        warning.startswith("Failed to open file at path:") and result.command[-1] in warning
        for warning in result.warnings
    )
    assert result.notes == [_EARLY_EXIT_NOTE]


@pytest.mark.asyncio
async def test_live_a_script_stopped_by_its_timeout_returns_what_it_printed(project_paths) -> None:
    script_path = project_paths.root / "scripts" / "live_timeout.wl"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(
        'Print["first step done"];\nPrint["second step done"];\nPause[30];\nPrint["never"];\n',
        encoding="utf-8",
    )

    result = await _plain_backend(project_paths).run_script("scripts/live_timeout.wl", timeout=5)

    assert result.success is False
    assert result.error == "wolframscript timed out"
    assert result.output == "first step done\nsecond step done"
    assert result.warnings[-1].startswith("Timed out after 5s")


@pytest.mark.asyncio
async def test_live_messages_carry_their_text_through_both_routes(project_paths) -> None:
    backend = _plain_backend(project_paths)

    inline = await backend.evaluate("1/0; Sin[1, 2]; 3", output_form="plain")

    assert inline.success is True
    assert inline.output == "3"
    assert inline.warnings == [_INFY, _ARGX]

    script_path = project_paths.root / "scripts" / "live_messages.wl"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text("1/0;\nSin[1, 2];\n3\n", encoding="utf-8")
    scripted = await backend.run_script("scripts/live_messages.wl")

    assert scripted.success is True
    assert scripted.output == "3"
    assert scripted.warnings == [_INFY, _ARGX]


@pytest.mark.asyncio
async def test_live_a_print_follows_the_output_form(project_paths) -> None:
    backend = _plain_backend(project_paths)
    expression = 'Print[x^2/(1 + y)]; Print["as written: ", 2.01456*^-23]; 0'

    plain = await backend.evaluate(expression, output_form="plain")
    tex = await backend.evaluate(expression, output_form="tex")

    assert plain.success is True
    assert plain.output == "x^2/(1 + y)\nas written: 2.01456*^-23\n0"
    assert tex.success is True
    assert tex.output == "\\frac{x^2}{y+1}\nas written: 2.01456\\times 10^{-23}\n0"


@pytest.mark.parametrize(
    ("expression", "tex"),
    [
        ("2.01456*^-23", r"2.01456\times 10^{-23}"),
        ("N[Pi, 30]*10^-40", r"3.14159265358979323846264338328\times 10^{-40}"),
        ("6.02*^23", r"6.02\times 10^{23}"),
        ("1.5", "1.5"),
        ("ScientificForm[2.01456*^-23]", r"2.01456\times 10^{-23}"),
        ("123.456", "123.456"),
        ("123456789012345", "123456789012345"),
        (
            "{-2.01456*^-23, 123.456, 123456789012345}",
            r"\{-2.01456\times 10^{-23},123.456,123456789012345\}",
        ),
        (
            '{1, 2.01456*^-23, "2.01456`*^-23"}',
            r"\{1,2.01456\times 10^{-23},\text{2.01456$\grave{ }$*${}^{\wedge}$-23}\}",
        ),
        ("123.456 + 2.01456*^-23 I", r"123.456\, +2.01456\times 10^{-23} i"),
    ],
)
@pytest.mark.asyncio
async def test_live_tex_formats_approximate_numbers(project_paths, expression, tex) -> None:
    result = await _plain_backend(project_paths).evaluate(
        f"Print[{expression}]; {expression}", output_form="tex"
    )

    assert result.success is True, result.error
    assert result.output == f"{tex}\n{tex}"
    assert result.warnings == []


@pytest.mark.asyncio
async def test_live_tex_formats_a_script_result_and_an_inline_sequence(project_paths) -> None:
    backend = _plain_backend(project_paths)
    script_path = project_paths.root / "scripts" / "small_real.wl"
    script_path.parent.mkdir()
    script_path.write_text("2.01456*^-23\n", encoding="utf-8")

    script = await backend.run_script(script_path, output_form="tex")
    sequence = await backend.evaluate("Sequence[1.5, 2.01456*^-23]", output_form="tex")

    assert script.success is True, script.error
    assert script.output == r"2.01456\times 10^{-23}"
    assert sequence.success is True, sequence.error
    assert sequence.output == r"Sequence[1.5, 2.01456\times 10^{-23}]"


@pytest.mark.asyncio
async def test_live_a_subkernels_message_is_a_warning_and_not_output(project_paths) -> None:
    backend = _plain_backend(project_paths, sandbox_enabled=False, restricted_symbols=[])

    result = await backend.evaluate(
        'LaunchKernels[1]; ParallelEvaluate[Sin[1, 2]]; "done"', output_form="plain"
    )

    assert result.success is True
    assert result.output == '"done"'
    assert f"(kernel 1) {_ARGX}" in result.warnings


@pytest.mark.asyncio
async def test_live_repeats_of_one_message_do_not_hide_another(project_paths) -> None:
    backend = _plain_backend(project_paths)

    result = await backend.evaluate(
        'f::t = "value `1`"; f::o = "other"; Do[Message[f::t, 1], {i, 25}]; '
        'Message[f::o]; "done"',
        output_form="plain",
    )

    assert result.success is True
    assert result.warnings == ["f::t: value 1", "f::o: other"]
    assert "Further kernel messages, not listed: 22." in result.notes


@pytest.mark.asyncio
async def test_live_a_message_the_results_rendering_issues_is_a_warning(project_paths) -> None:
    """The result is rendered while the message handler stands, so a message
    its ``TeXForm`` issues is one of the call's."""
    script_path = project_paths.root / "scripts" / "live_render_message.wl"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(
        'x::tex = "formatting x";\nx /: TeXForm[x] := (Message[x::tex]; "x");\nx\n',
        encoding="utf-8",
    )

    result = await _plain_backend(project_paths).run_script(
        "scripts/live_render_message.wl", output_form="tex"
    )

    assert result.success is True
    assert result.warnings == ["x::tex: formatting x"]


@pytest.mark.asyncio
async def test_live_an_expression_of_200000_characters_evaluates(project_paths) -> None:
    """A local kernel gets the program as a file, so the expression's length
    meets no bound of the command line; the file is gone after the call."""
    expression = "1+" * 99_999 + "10"
    assert len(expression) == 200_000

    result = await _plain_backend(project_paths).evaluate(expression, output_form="plain")

    assert result.success is True, result.error
    assert result.output == "100009"
    assert list(project_paths.wolfram_runtime_dir.glob(f"{_EVALUATE_PROGRAM_PREFIX}*")) == []


@pytest.mark.asyncio
async def test_live_a_pooled_kernel_gives_what_a_started_one_gives(project_paths) -> None:
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=["Run"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
            kernel_pool=KernelPoolConfig(enabled=True, count=1, idle_timeout_seconds=120),
        ),
    )
    expression = 'Print["p"]; 1/0; 7'
    try:
        first = await backend.evaluate(expression, output_form="plain")
        deadline = asyncio.get_running_loop().time() + 60
        while backend._kernel_pool.idle_count < 1:
            assert asyncio.get_running_loop().time() < deadline, "no pooled kernel started"
            await asyncio.sleep(0.25)
        second = await backend.evaluate(expression, output_form="plain")
    finally:
        await backend.drain_kernel_pool()

    assert first.success is True and second.success is True
    assert first.output == second.output == "p\n7"
    assert first.warnings == second.warnings == [_INFY]


#: A kernel that has loaded is well past this, and a peak sampled off one is a
#: real figure.
_LOADED_KERNEL_RSS_BYTES = 64 * 1024 * 1024

#: Long enough for a loaded kernel to have the evaluation in hand.
_KERNEL_SETTLE_SECONDS = 2.0

#: Both lines this host's launcher has been observed to write when its kernel is
#: killed mid-call, one or the other, on runs that differ in nothing the test
#: controls. Pinned as an alternation rather than a wildcard: the message the
#: agent reads ends on this line, and a wildcard is how a phrase nobody had
#: observed came to be believed for three review rounds.
_LAUNCHER_DEAD_LINK_LINES = (
    r"(?:The product exited because of a license error"
    r"|Connection closed by WolframKernel)\."
)


async def _kill_this_process_evaluation_kernel(
    timeout_s: float = 60.0,
    *,
    rss_floor: int = _LOADED_KERNEL_RSS_BYTES,
    settle_seconds: float = _KERNEL_SETTLE_SECONDS,
) -> int:
    """SIGKILL the ``WolframKernel`` running this test's own evaluation.

    Only a descendant of this process is ever a candidate, and only the one
    whose launcher was handed the evaluation's program file: a kernel is
    identified by pid and by the command line above it, never by name, so
    neither the route probe's kernel nor a kernel belonging to another session
    on this host can be the one that dies.

    ``rss_floor`` and ``settle_seconds`` at zero kill the kernel while it is
    still loading instead, which is a different failure entirely: the launcher
    never completes its handshake and reports the activation text on exit
    255."""
    deadline = asyncio.get_running_loop().time() + timeout_s
    me = psutil.Process(os.getpid())
    while asyncio.get_running_loop().time() < deadline:
        for child in me.children(recursive=True):
            try:
                if child.name() != "WolframKernel":
                    continue
                launcher = child.parent()
                if launcher is None:
                    continue
                # The route probe runs a launcher and kernel of its own beside
                # the evaluation's; the program file's name tells them apart.
                if _EVALUATE_PROGRAM_PREFIX not in " ".join(launcher.cmdline()):
                    continue
                if child.memory_info().rss < rss_floor:
                    continue
            except psutil.Error:
                continue
            # A kernel that has only just finished loading has not been handed
            # the code yet, and a launcher whose kernel dies before that waits
            # rather than exiting. Give it the moment, then kill what evaluates.
            await asyncio.sleep(settle_seconds)
            try:
                pid = child.pid
                child.kill()
            except psutil.Error:
                continue
            return pid
        await asyncio.sleep(0.25)
    raise AssertionError("no loaded WolframKernel of this evaluation appeared")


async def _evaluate_while_the_kernel_is_killed(backend, **kill) -> tuple[object, int]:
    evaluation = asyncio.ensure_future(backend.evaluate("Pause[30]; 1+1"))
    killed = await _kill_this_process_evaluation_kernel(**kill)
    return await evaluation, killed


@pytest.mark.asyncio
async def test_live_a_killed_kernel_is_reported_as_one_not_as_a_license_fault(
    project_paths,
) -> None:
    """The papercut end to end: killing the kernel mid-call makes
    wolframscript print a dead-link line and exit 137, and the run has to read
    as a dead kernel — with the memory reading when a watch was running, and
    without one when it was not. The launcher's line is attributed to Wolfram
    rather than adopted, and it is asserted against the two wordings this host
    has actually produced rather than a wildcard, so a third one is caught here
    rather than by a reviewer. No license verdict is recorded either way."""
    watched = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=False,
            restricted_symbols=[],
            trusted_library_dirs=[],
            ram_limit_mb=8192,
        ),
    )

    result, _ = await _evaluate_while_the_kernel_is_killed(watched)

    assert result.success is False
    assert re.fullmatch(
        r"The Wolfram kernel exited without completing \(signal 9, SIGKILL\)\. "
        r"Peak memory \d+\.\d MiB against the 8192 MiB limit\. Wolfram reported: "
        rf"{_LAUNCHER_DEAD_LINK_LINES}",
        result.error,
    ), result.error
    assert watched.license_health()["status"] == "unknown"

    unwatched = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=False,
            restricted_symbols=[],
            trusted_library_dirs=[],
            ram_limit_mb=0,
        ),
    )

    result, _ = await _evaluate_while_the_kernel_is_killed(unwatched)

    assert result.success is False
    assert re.fullmatch(
        r"The Wolfram kernel exited without completing \(signal 9, SIGKILL\)\. "
        r"No memory reading was taken for this call\. Wolfram reported: "
        rf"{_LAUNCHER_DEAD_LINK_LINES}",
        result.error,
    ), result.error
    assert unwatched.license_health()["status"] == "unknown"


@pytest.mark.asyncio
async def test_live_a_deliberate_exit_in_the_signal_range_stays_generic(
    project_paths,
) -> None:
    """``Exit[137]`` leaves the same exit code behind and both streams empty, so
    only the launcher's own stderr line separates it from a killed kernel."""
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=False,
            restricted_symbols=[],
            trusted_library_dirs=[],
            ram_limit_mb=8192,
        ),
    )

    result = await backend.evaluate("Exit[137]")

    assert result.success is False
    assert result.error == "wolframscript exited with code 137."
    assert backend.license_health()["status"] == "unknown"


@pytest.mark.asyncio
async def test_live_the_ram_guard_kills_a_loading_kernel_and_says_so(
    project_paths,
) -> None:
    """A ceiling below what a kernel needs to load makes OpenPhysics's own RSS
    guard kill the tree inside the load window, on a licensed machine: the run
    has to report the measurement, and must bank no strike towards a licensing
    verdict.

    The watch stores its verdict before it stops the tree, and the call reads
    it whether or not the watch has returned, so the stop is reported by the
    one RAM branch on every run, and logged once. Whether this host's launcher
    exits 255 with the activation text on such a kill is not pinned here; that
    conjunction is pinned deterministically by
    ``test_the_ram_guards_kill_outranks_the_license_signature``."""
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=False,
            restricted_symbols=[],
            trusted_library_dirs=[],
            ram_limit_mb=64,
        ),
    )

    result = await backend.evaluate("1+1", output_form="plain")

    assert result.success is False
    assert re.fullmatch(
        r"RAM limit exceeded: configured 64 MiB, observed \d+\.\d MiB RSS across "
        r"process tree\.",
        result.error,
    ), result.error
    assert backend.license_health()["status"] == "unknown"

    # And no strike was banked: the capability is not one failure away from
    # recording a licensing verdict on a licensed install.
    assert backend._license_failure_pending is False
    rows = [
        row
        for row in read_log_records(project_paths)
        if row["event"] == "capability_ram_limit_exceeded"
    ]
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_live_a_drained_pooled_kernel_leaves_no_wolfram_kernel(project_paths) -> None:
    """A pooled kernel is a launcher with ``WolframKernel`` beneath it. A drain
    stops the whole tree: neither is left once it returns, where a kill of the
    launcher alone leaves the kernel running for seconds."""
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=False,
            restricted_symbols=[],
            trusted_library_dirs=[],
            ram_limit_mb=0,
            kernel_pool=KernelPoolConfig(enabled=True, count=1, idle_timeout_seconds=120),
        ),
    )
    launcher: psutil.Process | None = None
    kernels: list[psutil.Process] = []
    try:
        first = await backend.evaluate("1+1", output_form="plain")
        assert first.success is True
        deadline = asyncio.get_running_loop().time() + 60
        while not kernels:
            assert asyncio.get_running_loop().time() < deadline, "no pooled kernel loaded"
            if backend._kernel_pool.idle_count:
                launcher = psutil.Process(backend._kernel_pool._idle[0].process.pid)
                kernels = [
                    child
                    for child in launcher.children(recursive=True)
                    if child.name() == "WolframKernel"
                ]
            await asyncio.sleep(0.25)

        await backend.drain_kernel_pool()

        for process in [launcher, *kernels]:
            assert process is not None
            gone = not process.is_running() or process.status() == psutil.STATUS_ZOMBIE
            assert gone, f"{process.name()} {process.pid} outlived the drain"
    finally:
        # Only what this test's pool started, by the handles taken above.
        for process in [*kernels, *([launcher] if launcher is not None else [])]:
            try:
                if process.is_running():
                    process.kill()
            except psutil.Error:
                pass
        await backend.drain_kernel_pool()


@pytest.mark.asyncio
async def test_live_a_kernel_killed_during_startup_does_not_disable_the_install(
    project_paths,
) -> None:
    """A kernel killed before it finishes loading makes wolframscript exit 255
    with the full activation text — the license classifier's exact signature, on
    a machine whose install is licensed. One such call must record no verdict,
    and the call after it must run."""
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

    result, _ = await _evaluate_while_the_kernel_is_killed(
        backend, rss_floor=0, settle_seconds=0.0
    )

    assert result.success is False
    assert backend.license_health()["status"] == "unknown"

    recovered = await backend.evaluate("1+1", output_form="plain")

    assert recovered.success is True
    assert recovered.output == "2"
    assert backend.license_health()["status"] == "ok"


@pytest.mark.asyncio
async def test_live_script_abort_fails_and_keeps_the_prints_before_it(project_paths) -> None:
    script_path = project_paths.root / "scripts" / "live_abort.wl"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(
        'Print["check A ok"];\nPrint["check B FAILED: residual = 3"];\nAbort[];\nPrint["never"];\n',
        encoding="utf-8",
    )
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

    result = await backend.run_script("scripts/live_abort.wl")

    assert result.success is False
    assert "Abort[]" in (result.error or "")
    assert "check A ok" in result.output
    assert "check B FAILED: residual = 3" in result.output
    assert "never" not in result.output


@pytest.mark.asyncio
async def test_live_script_syntax_error_fails_with_its_line(project_paths) -> None:
    script_path = project_paths.root / "scripts" / "live_syntax.wl"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(
        'Print["early print ok"];\nx = Simplify[(a + b)^2 - (a^2 + 2 a b + b^2];\nPrint["after"];\n',
        encoding="utf-8",
    )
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

    result = await backend.run_script("scripts/live_syntax.wl")

    assert result.success is False
    assert "Syntax error in live_syntax.wl at line 2" in (result.error or "")
    assert "early print ok" not in result.output


# --------------------------------------------------------------------------- #
# The kernel's identity from an evaluation                                    #
# --------------------------------------------------------------------------- #


def _identity_launcher(directory: Path, *, on_probe: str) -> tuple[Path, Path]:
    """A launcher named ``wolframscript`` in ``directory`` that refuses the
    identity probe's program (``on_probe`` ``"refuse"``: it exits 1) or hangs on
    it (``"hang"``), and hands every other invocation to the real launcher. It
    writes one line per invocation to the log it returns: ``probe`` or
    ``call``."""
    real = shutil.which("wolframscript")
    assert real is not None
    directory.mkdir(parents=True, exist_ok=True)
    log = directory / "invocations.log"
    launcher = directory / "wolframscript"
    launcher.write_text(
        f"#!{sys.executable}\n"
        "import os, sys, time\n"
        f"real = {real!r}\n"
        "probe = any('__OPENPHYSICS_KERNEL_IDENTITY__' in a for a in sys.argv[1:])\n"
        f"with open({str(log)!r}, 'a') as handle:\n"
        "    handle.write(('probe' if probe else 'call') + '\\n')\n"
        "if probe:\n"
        f"    if {on_probe == 'hang'!r}:\n"
        "        time.sleep(30)\n"
        "    sys.stderr.write('the identity program is refused\\n')\n"
        "    sys.exit(1)\n"
        "os.execv(real, [real, *sys.argv[1:]])\n",
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    return launcher, log


def _invocations(log: Path) -> list[str]:
    return log.read_text(encoding="utf-8").split() if log.exists() else []


def _real_kernel_version() -> str:
    """The version the identity probe reads through the real launcher."""
    from openphysics.capabilities.mathematica import (
        _kernel_version_from_identity,
        _probe_kernel_identity,
    )

    identity = _probe_kernel_identity((shutil.which("wolframscript"),), timeout_s=60)
    assert identity is not None, "the real launcher's identity probe did not answer"
    version = _kernel_version_from_identity(identity)
    assert version is not None
    return version


def _identity_project(project_paths) -> None:
    """The project's files, so that the capability writes its log rows."""
    project_paths.openphysics_dir.mkdir(parents=True, exist_ok=True)
    project_paths.db_path.touch()
    project_paths.config_path.write_text("{}", encoding="utf-8")


def _log_rows(project_paths, event: str) -> list[dict]:
    return [row for row in read_log_records(project_paths) if row["event"] == event]


@pytest.mark.asyncio
async def test_live_the_affected_host_in_script_mode_is_identified_by_its_first_evaluation(
    project_paths, tmp_path: Path
) -> None:
    """A routing command whose kernel refuses the identity probe and runs every
    evaluation: one probe, a warning, then an evaluation that names the kernel,
    after which the row is ready and the token is the version."""
    from openphysics.capabilities.mathematica import (
        MathematicaCapability,
        get_version,
    )
    from openphysics.logging import ProjectLogger

    version = _real_kernel_version()
    _identity_project(project_paths)
    launcher, log = _identity_launcher(tmp_path / "route", on_probe="refuse")
    config = MathematicaConfig(
        enabled=True,
        operating_mode="script",
        wolframscript_command=[str(launcher)],
        sandbox_enabled=True,
        restricted_symbols=["Run"],
        trusted_library_dirs=[],
        ram_limit_mb=0,
    )
    capability = MathematicaCapability(
        project_paths, config, logger=ProjectLogger(project_paths, process="mcp")
    )

    def kernel_row():
        return {check.id: check for check in capability.host_readiness_checks()}[
            "capability_mathematica_kernel"
        ]

    assert kernel_row().status == "warning"
    assert get_version(config=config) is None

    result = await capability.evaluate("1+1", output_form="plain")

    assert result.success is True, result.error
    assert result.output == "2"
    assert result.kernel == f"Wolfram {version}"
    row = kernel_row()
    assert row.status == "ready"
    assert row.message == f"Using Wolfram kernel {version}."
    assert get_version(config=config)["version"] == version
    assert _invocations(log) == ["probe", "call"]
    assert len(_log_rows(project_paths, "capability_probe_failed")) == 1
    [recovered] = _log_rows(project_paths, "capability_probe_recovered")
    assert recovered["context"]["source"] == "evaluation"


@pytest.mark.asyncio
async def test_live_the_affected_host_in_auto_mode_keeps_its_identity_when_a_kernel_is_added(
    project_paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The launcher first on ``PATH`` hangs on the identity probe, through its
    own route and through each kernel found, within the selection's 15 s; an
    evaluation through it names the kernel, the row turns ready, and a kernel
    found afterwards starts no probe."""
    from openphysics.capabilities import mathematica as mathematica_module
    from openphysics.capabilities.mathematica import MathematicaCapability, get_version
    from openphysics.capabilities.mathematica_paths import WolframKernelCandidate
    from openphysics.logging import ProjectLogger

    version = _real_kernel_version()
    _identity_project(project_paths)
    launcher, log = _identity_launcher(tmp_path / "first-on-path", on_probe="hang")
    monkeypatch.setenv("PATH", f"{launcher.parent}{os.pathsep}{os.environ.get('PATH', '')}")
    for name in ("WOLFRAMSCRIPT_PATH", "WOLFRAMSCRIPT", "WOLFRAMSCRIPT_KERNELPATH"):
        monkeypatch.delenv(name, raising=False)
    config = MathematicaConfig(
        enabled=True,
        operating_mode="auto",
        sandbox_enabled=True,
        restricted_symbols=["Run"],
        trusted_library_dirs=[],
        ram_limit_mb=0,
    )
    capability = MathematicaCapability(
        project_paths, config, logger=ProjectLogger(project_paths, process="mcp")
    )

    def kernel_row():
        return {check.id: check for check in capability.host_readiness_checks()}[
            "capability_mathematica_kernel"
        ]

    started = asyncio.get_running_loop().time()
    before = kernel_row()
    assert asyncio.get_running_loop().time() - started < 20
    assert before.status == "warning"
    assert "did not finish within 5 s" in before.message
    probes = _invocations(log).count("probe")
    assert probes >= 1

    result = await capability.evaluate("1+1", output_form="plain")

    assert result.success is True, result.error
    assert result.kernel == f"Wolfram {version}"
    assert kernel_row().status == "ready"
    assert get_version(config=config)["version"] == version

    found = list(mathematica_module.discover_wolfram_kernel_candidates(existing_only=True))
    added = tmp_path / "added-kernel" / "WolframKernel"
    added.parent.mkdir()
    added.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        mathematica_module,
        "discover_wolfram_kernel_candidates",
        lambda **kwargs: [
            *found,
            WolframKernelCandidate(
                path=added, product="Mathematica", version_text="99.0", version=(99, 0)
            ),
        ],
    )

    assert kernel_row().status == "ready"
    assert get_version(config=config)["version"] == version
    assert _invocations(log).count("probe") == probes
    [recovered] = _log_rows(project_paths, "capability_probe_recovered")
    assert recovered["context"]["source"] == "evaluation"


@pytest.mark.asyncio
async def test_live_a_pooled_kernel_gives_the_route_its_identity(
    project_paths, tmp_path: Path
) -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    version = _real_kernel_version()
    launcher, log = _identity_launcher(tmp_path / "route", on_probe="refuse")
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            operating_mode="binary",
            wolframscript_path=str(launcher),
            sandbox_enabled=True,
            restricted_symbols=["Run"],
            trusted_library_dirs=[],
            ram_limit_mb=0,
            kernel_pool=KernelPoolConfig(enabled=True, count=1, idle_timeout_seconds=120),
        ),
    )
    try:
        assert backend._selected_route().identity is None
        await backend.evaluate("1+1", output_form="plain")
        deadline = asyncio.get_running_loop().time() + 60
        while backend._kernel_pool.idle_count < 1:
            assert asyncio.get_running_loop().time() < deadline, "no pooled kernel started"
            await asyncio.sleep(0.25)
        # The route's identity is the failed probe's again, for the pooled
        # call to give it.
        mathematica_module._reset_substitution_route_cache_for_tests()
        assert backend._selected_route().identity is None

        pooled = await backend.evaluate("1+1", output_form="plain")
    finally:
        await backend.drain_kernel_pool()

    assert pooled.success is True, pooled.error
    assert any("_pool_payload_" in part for part in pooled.command)
    assert pooled.kernel == f"Wolfram {version}"
    route = backend._selected_route()
    assert mathematica_module._kernel_version_from_identity(route.identity) == version
    assert mathematica_module._route_identity_source(route) == "evaluation"
    assert _invocations(log).count("probe") == 2


@pytest.mark.asyncio
async def test_live_a_forged_payload_is_put_right_by_the_next_call(project_paths) -> None:
    """Code that writes an end payload of its own names a version the kernel
    is not; the next call's payload names the kernel's own."""
    from openphysics.capabilities.mathematica import get_version

    version = _real_kernel_version()
    config = MathematicaConfig(
        enabled=True,
        operating_mode="auto",
        sandbox_enabled=True,
        restricted_symbols=list(DEFAULT_CONFIG["capabilities"]["mathematica"]["restricted_symbols"]),
        trusted_library_dirs=[],
        ram_limit_mb=0,
    )
    backend = WolframScriptBackend(project_paths, config)
    forged_expression = (
        'WriteString["stdout", "__OPENPHYSICS_CAPTURE_START__\\nkernelVersion:" <> '
        'BaseEncode[StringToByteArray["99.9.9"]] <> "\\nkernelSystemId:" <> '
        'BaseEncode[StringToByteArray["X"]] <> "\\n__OPENPHYSICS_CAPTURE_END__\\n"]; 1 + 1'
    )

    forged = await backend.evaluate(forged_expression, output_form="plain")

    assert forged.kernel == "Wolfram 99.9.9"
    assert get_version(config=config)["version"] == "99.9.9"

    honest = await backend.evaluate("1+1", output_form="plain")

    assert honest.success is True, honest.error
    assert honest.kernel == f"Wolfram {version}"
    assert get_version(config=config)["version"] == version


# --------------------------------------------------------------------------- #
# An engine's identification, and the rescan                                  #
# --------------------------------------------------------------------------- #


def _initialized_project(project_root: Path, monkeypatch: pytest.MonkeyPatch, mathematica: dict):
    """An initialized project whose Mathematica settings are ``mathematica``.
    The initialization's host screen runs no identity probe, and the store of
    routes it left is cleared."""
    from openphysics.capabilities import mathematica as mathematica_module
    from openphysics.service import BackendService

    with monkeypatch.context() as patched:
        patched.setattr(
            mathematica_module, "_probe_kernel_identity", lambda command, **kwargs: None
        )
        BackendService(project_root).initialize_project()
        config_path = project_root / ".openphysics" / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        capabilities = config.setdefault("capabilities", {})
        capabilities["mathematica"] = {**capabilities.get("mathematica", {}), **mathematica}
        config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    mathematica_module._reset_substitution_route_cache_for_tests()


def _literature_probes_stay_on_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine of the flow below computes whole readiness reports in this
    process, and a report asks INSPIRE and arXiv whether they answer. Each such
    probe is answered here, with a healthy row, and no request leaves the
    host."""
    from openphysics.capabilities.literature.capability import LiteratureCapability
    from openphysics.common import ReadyCheck

    def answered(self, service_id: str, label: str, url: str) -> ReadyCheck:
        return ReadyCheck(
            id=f"capability_literature_{service_id}_reachable",
            label=f"{label} reachability",
            status="ready",
            message=f"{label} is reachable (answered by the test).",
        )

    monkeypatch.setattr(LiteratureCapability, "_probe_service", answered)


def _counting_launcher(directory: Path) -> tuple[Path, Path]:
    """A launcher that writes ``probe`` or ``call`` to the log it returns for
    each invocation and hands it to the real launcher."""
    real = shutil.which("wolframscript")
    assert real is not None
    directory.mkdir(parents=True, exist_ok=True)
    log = directory / "invocations.log"
    launcher = directory / "wolframscript"
    launcher.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        f"real = {real!r}\n"
        "probe = any('__OPENPHYSICS_KERNEL_IDENTITY__' in a for a in sys.argv[1:])\n"
        f"with open({str(log)!r}, 'a') as handle:\n"
        "    handle.write(('probe' if probe else 'call') + '\\n')\n"
        "os.execv(real, [real, *sys.argv[1:]])\n",
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    return launcher, log


@pytest.mark.asyncio
async def test_live_an_engine_identifies_the_kernel_once_and_a_rescan_once_more(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On the kernel, through a launcher that counts its launches: an engine's
    cold readiness read and its compose start one identity probe between them,
    and an explicit rescan of the host, through the daemon's readiness route,
    starts one more and leaves the row and the token the kernel's version."""
    from starlette.requests import Request

    from openphysics.capabilities.mathematica import MathematicaConfig, get_version
    from openphysics.daemon import create_app
    from openphysics.service import BackendService

    _literature_probes_stay_on_the_host(monkeypatch)
    version = _real_kernel_version()
    launcher, log = _counting_launcher(tmp_path / "route")
    _initialized_project(
        project_root,
        monkeypatch,
        {
            "enabled": True,
            "operating_mode": "binary",
            "wolframscript_path": str(launcher),
            "ram_limit_mb": 0,
        },
    )
    engine = BackendService(project_root, process="daemon")

    def kernel_row(envelope: dict) -> dict:
        return {check["id"]: check for check in envelope["checks"]}[
            "capability_mathematica_kernel"
        ]

    def token() -> str | None:
        config = MathematicaConfig.from_capabilities(engine.get_settings()["capabilities"])
        payload = get_version(config=config)
        return payload["version"] if payload else None

    assert kernel_row(engine.readiness_for_ui())["message"] == f"Using Wolfram kernel {version}."
    engine.compose_skills()
    assert token() == version
    assert _invocations(log) == ["probe"]

    app = create_app(service=engine)
    endpoint = next(route.endpoint for route in app.routes if getattr(route, "path", None) == "/readiness")

    async def receive() -> dict:
        await asyncio.Future()
        return {}

    request = Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/readiness",
            "raw_path": b"/readiness",
            "query_string": b"",
            "headers": [(b"cache-control", b"no-cache")],
            "client": ("127.0.0.1", 4321),
            "server": ("test", 80),
        },
        receive,
    )
    rescanned = await endpoint(request)

    assert kernel_row(rescanned)["message"] == f"Using Wolfram kernel {version}."
    assert token() == version
    assert _invocations(log) == ["probe", "probe"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["auto", "binary", "script"])
async def test_live_process_guards_in_each_mode(project_paths, monkeypatch, mode):
    launcher = shutil.which("wolframscript")
    backend = _plain_backend(
        project_paths, operating_mode=mode, wolframscript_path=launcher,
        wolframscript_command=[launcher], restricted_symbols=[],
    )
    symbols = ["LinkLaunch", "Install", "ExternalEvaluate", "StartExternalSession",
               "JLink`InstallJava", "JLink`ReinstallJava"]
    # No call supplies a program, session or command to execute.
    calls = [(name, f"{name}[1,2,3,4,5,6,7,8]") for name in symbols]
    calls += [(name, f'{name}["!"]') for name in ("Get", "OpenRead", "OpenWrite", "OpenAppend")]
    calls += [(name, f'{name}[1, "!"]') for name in ("Put", "PutAppend")]
    calls += [
        ("Find", 'Find["!", "example"]'),
        ("ReadByteArray", 'ReadByteArray[File["!"]]'),
        ("Skip", 'Skip["!", Word]'),
        ("DumpGet", 'DumpGet["!"]'),
        ("Needs", 'Needs["OpenPhysicsTestPackage`", "!"]'),
    ]
    if mode == "script":
        target = project_paths.calculations_dir / "untouched.tex"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("existing output")
        calls.append(("Export", f'Export[{json.dumps(str(target))}, 1, "TeX"]'))
    for name, call in calls:
        result = await backend.evaluate(call)
        assert not result.success and result.error == f"Blocked by OpenPhysics sandbox pre-scan ({name})"

    # Exercise the second layer separately with the same inert arguments.
    monkeypatch.setattr(backend, "_prescan", lambda *_: None)
    terms = [f'Catch[{call}, "OpenPhysicsSandbox", If[ListQ[#1], First[#1], #1] &]' for _, call in calls]
    result = await backend.evaluate('Needs["JLink`"]; StringRiffle[{' + ','.join(terms) + '}, "|"]', output_form="plain")
    assert result.success and result.output.strip('"').split("|") == [name for name, _ in calls], result
    assert not any(w.startswith(("Options::fnsym:", "SetDelayed::write:")) for w in result.warnings)
    if mode == "script":
        assert target.read_text() == "existing output"
