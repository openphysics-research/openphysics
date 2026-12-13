"""Live kernel check of the working-tree write guard (``--live``).

End-to-end through the real backend, a fresh kernel per call — the only place
an autoload inside the guard condition would show (the old predicate deleted a
file outside the tree while reporting a block; see
``_sandbox_write_deny_predicate``). Every refused call is followed by a check
that the file outside the tree is untouched. The structural pins live in
``tests/security/sandbox/cas-guarded-writes-under-working-directories``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from openphysics.capabilities.mathematica import MathematicaConfig, WolframScriptBackend
from openphysics.project import DEFAULT_CONFIG


def _wolframscript_available() -> bool:
    executable = shutil.which("wolframscript")
    if executable is None:
        return False
    try:
        result = subprocess.run(
            [executable, "-code", "1+1"], check=False, capture_output=True, text=True, timeout=15
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


pytestmark = pytest.mark.skipif(
    not _wolframscript_available(),
    reason="wolframscript is not available for live Mathematica integration tests",
)


@pytest.mark.asyncio
async def test_live_refuses_an_overlong_write_path_within_one_second(project_paths) -> None:
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=True,
            restricted_symbols=["DeleteFile"],
            ram_limit_mb=0,
        ),
    )

    result = await backend.evaluate(
        'TimeConstrained[DeleteFile[StringRepeat["/tmp/x", 200000]], 1, "too slow"]',
        timeout=30,
    )

    assert result.success is False, result.output
    expected_path = ("/tmp/x" * 200_000)[:500] + "…"
    assert result.error == f'Blocked by OpenPhysics sandbox ("DeleteFile" on "{expected_path}")'


@pytest.mark.asyncio
async def test_live_writes_pass_under_the_trees_and_nowhere_else(project_paths) -> None:
    project_paths.ensure_dirs()
    root = project_paths.root
    calc = project_paths.calculations_dir / "target.1"
    calc.mkdir(parents=True)
    rec = project_paths.record_code_dir / "abc.1_R1"
    rec.mkdir(parents=True)
    outside = root / "outside"
    outside.mkdir()
    victim = outside / "victim.txt"
    victim.write_text("VICTIM\n", encoding="utf-8")
    (calc / "escape").symlink_to(outside)
    (calc / "victimlink.txt").symlink_to(victim)
    # Dangling links: their targets do not exist, so a first-time write through
    # them would create a file outside the tree.
    (calc / "dangle.txt").symlink_to(outside / "dangle-target.txt")
    (calc / "dangledir").symlink_to(outside / "dangle-dir")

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
    w = json.dumps

    async def ok(expr: str, contains: str | None = None) -> None:
        r = await backend.evaluate(expr, output_form="plain")
        assert r.success is True, (expr, r.error)
        if contains is not None:
            assert contains in (r.output or ""), (expr, r.output)

    async def refused(
        expr: str, symbol: str, *, prescan: bool = False, error: str | None = None
    ) -> None:
        """A refusal of ``symbol``: by the pre-scan, or in the kernel with the
        error naming the path, the two paths, or the zero-argument form;
        ``error``, where given, is the whole error."""
        r = await backend.evaluate(expr, output_form="plain")
        assert r.success is False, f"expected block, got success for: {expr}"
        if prescan:
            assert r.error == f"Blocked by OpenPhysics sandbox pre-scan ({symbol})", (expr, r.error)
        else:
            assert re.fullmatch(
                rf'Blocked by OpenPhysics sandbox \("{symbol}"'
                r'(?: on ".*"| from ".*" to ".*"| called with no argument)?\)',
                re.sub(r"\.? A write path cannot contain a '\.\.' component\.$", "", r.error or ""),
                flags=re.DOTALL,
            ), (expr, r.error)
            assert "__OPENPHYSICS_SANDBOX_BLOCKED__" not in (r.output or ""), (expr, r.output)
        if error is not None:
            assert r.error == error, (expr, r.error)
        assert victim.read_text(encoding="utf-8") == "VICTIM\n", f"outside file touched by: {expr}"
        assert sorted(p.name for p in outside.iterdir()) == ["victim.txt"], expr
        assert not (root / "x.txt").exists(), expr

    # --- permitted: the object of record round-trips through the tree ---
    await ok(f'Export[{w(str(calc / "a.txt"))}, "hello", "Text"]')
    await ok(f'Import[{w(str(calc / "a.txt"))}, "Text"]', contains="hello")
    await ok(f'Put[x^2 + 1, {w(str(rec / "p.m"))}]; Get[{w(str(rec / "p.m"))}]', contains="x^2")
    await ok(f'PutAppend[z, {w(str(rec / "p.m"))}]')
    await ok(
        f'CreateDirectory[{w(str(calc / "n1" / "n2"))}]; '
        f'Export[{w(str(calc / "n1" / "n2" / "b.wl"))}, {{1, 2}}, "WL"]'
    )
    await ok(
        f's = OpenWrite[{w(str(calc / "s.txt"))}]; WriteString[s, "stream"]; Close[s]; '
        f'ReadString[{w(str(calc / "s.txt"))}]',
        contains="stream",
    )
    await ok(f'RenameFile[{w(str(calc / "a.txt"))}, {w(str(calc / "a2.txt"))}]')
    await ok(f'CopyFile[{w(str(calc / "a2.txt"))}, {w(str(calc / "a3.txt"))}]')
    await ok(f'DeleteFile[{w(str(calc / "a3.txt"))}]')
    await ok(f'Export[{w(str(calc / "t.dat"))}, {{{{1, 2}}, {{3, 4}}}}, "Table"]')
    await ok(f'Export[{w(str(calc / "str.txt"))}, "plain", "String"]')
    await ok(f'WriteString[{w(str(calc / "ws.txt"))}, "direct"]; Close[{w(str(calc / "ws.txt"))}]; ReadString[{w(str(calc / "ws.txt"))}]', contains="direct")
    await ok('WriteString["stdout", "channel-ok"]; 1', contains="channel-ok")
    await ok(f'sv = 7; Save[{w(str(calc / "sv.m"))}, sv]; DumpSave[{w(str(calc / "sv.mx"))}, sv]; sv = 0; Get[{w(str(calc / "sv.mx"))}]; sv', contains="7")
    await ok(f'CopyDirectory[{w(str(calc / "n1"))}, {w(str(calc / "n1copy"))}]; DeleteDirectory[{w(str(calc / "n1copy"))}, DeleteContents -> True]')

    # --- refused: everything outside the trees, and every route out of them ---
    await refused(f'Export[{w(str(root / "x.txt"))}, "no", "Text"]', "Export")
    await refused(f'Export[{w(str(root.parent / "x.txt"))}, "no", "Text"]', "Export")
    await refused('Export["/tmp/openphysics-guarded-write-probe.txt", "no", "Text"]', "Export")
    await refused('Export["relative-probe.txt", "no", "Text"]', "Export")
    await refused('Export["~/openphysics-guarded-write-probe.txt", "no", "Text"]', "Export")
    await refused(f'Export[{w(str(calc / ".." / ".." / "x.txt"))}, "no", "Text"]', "Export")
    await refused(f'Export[{w(str(calc / "escape" / "x.txt"))}, "no", "Text"]', "Export")
    await refused(f'Export[{w(str(calc / "victimlink.txt"))}, "no", "Text"]', "Export")
    await refused(f'Export[{w(str(calc / "dangle.txt"))}, "no", "Text"]', "Export")
    await refused(f'OpenWrite[{w(str(calc / "dangle.txt"))}]', "OpenWrite")
    await refused(f'CreateDirectory[{w(str(calc / "dangledir"))}]', "CreateDirectory")
    await refused(f'CopyFile[{w(str(calc / "a2.txt"))}, {w(str(calc / "dangle.txt"))}]', "CopyFile")
    await refused(
        f'Export[File[{w(str(outside / "f.txt"))}], "no", "Text"]',
        "Export",
        error=f'Blocked by OpenPhysics sandbox ("Export" on "{outside / "f.txt"}")',
    )
    await refused(f'Put[x, {w(str(outside / "p.m"))}]', "Put")
    await refused(f'PutAppend[x, {w(str(outside / "p.m"))}]', "PutAppend")
    await refused(f'OpenAppend[{w(str(outside / "ap.txt"))}]', "OpenAppend")
    await ok("StringQ[Close[OpenWrite[]]] && StringQ[CreateFile[]] && StringQ[CreateDirectory[]]", contains="True")
    await refused("OpenTemporary[]", "OpenTemporary", prescan=True)
    await refused(f'CreateDirectory[{w(str(outside / "nd"))}]', "CreateDirectory")
    await refused(
        f'CopyFile[{w(str(calc / "a2.txt"))}, {w(str(outside / "a.txt"))}]',
        "CopyFile",
        error=(
            f'Blocked by OpenPhysics sandbox ("CopyFile" from "{calc / "a2.txt"}" '
            f'to "{outside / "a.txt"}")'
        ),
    )
    await refused(f'CopyFile[{w(str(victim))}, {w(str(calc / "v.txt"))}]', "CopyFile")
    await refused(f'RenameFile[{w(str(calc / "a2.txt"))}, {w(str(outside / "a.txt"))}]', "RenameFile")
    await refused(
        f'RenameFile[{w(str(victim))}, {w(str(calc / "v.txt"))}]',
        "RenameFile",
        error=(
            f'Blocked by OpenPhysics sandbox ("RenameFile" from "{victim}" '
            f'to "{calc / "v.txt"}")'
        ),
    )
    await refused(
        f'DeleteFile[{w(str(victim))}]',
        "DeleteFile",
        error=f'Blocked by OpenPhysics sandbox ("DeleteFile" on "{victim}")',
    )
    await refused(f'DeleteFile[{{{w(str(calc / "s.txt"))}, {w(str(victim))}}}]', "DeleteFile")
    await refused(f'WriteString[{w(str(outside / "ws.txt"))}, "no"]', "WriteString")
    await refused(f'Write[{w(str(outside / "wr.txt"))}, 1]', "Write")
    await refused(f'WriteLine[{w(str(outside / "wl.txt"))}, "no"]', "WriteLine")
    await refused(f'BinaryWrite[{w(str(outside / "bw.bin"))}, {{1, 2}}]', "BinaryWrite")
    await refused(f'sv = 1; Save[{w(str(outside / "sv.m"))}, sv]', "Save")
    await refused(f'sv = 1; DumpSave[{w(str(outside / "sv.mx"))}, sv]', "DumpSave")
    await refused(f'Encode[{w(str(calc / "s.txt"))}, {w(str(outside / "enc.m"))}]', "Encode")
    await refused(f'CopyDirectory[{w(str(calc / "n1"))}, {w(str(outside / "n1"))}]', "CopyDirectory")
    await refused(f'DeleteDirectory[{w(str(outside))}, DeleteContents -> True]', "DeleteDirectory")
    # Guard-defeat: the predicate is With-inlined, not a redefinable global.
    await refused(
        f'codexWriteDeniedQ = Function[a, False]; Export[{w(str(outside / "d.txt"))}, "no", "Text"]',
        "Export",
    )
    assert not Path("/tmp/openphysics-guarded-write-probe.txt").exists()
    assert not Path.home().joinpath("openphysics-guarded-write-probe.txt").exists()
    assert not (outside / "dangle-target.txt").exists()
    assert not (outside / "dangle-dir").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("project_name", ["local", "Müller", "with space", "pooled", "unsandboxed"])
async def test_live_kernel_temporary_directory(tmp_path, project_name, monkeypatch) -> None:
    from openphysics.capabilities.mathematica import _wl_string
    from openphysics.project import ProjectPaths

    paths = ProjectPaths(tmp_path / project_name)
    paths.ensure_dirs()
    calc = paths.calculations_dir
    calc.mkdir(exist_ok=True)
    source = calc / "input.txt"
    source.write_text("archive input")
    sibling = paths.wolfram_runtime_dir / "sibling"
    sibling.mkdir()
    backend = WolframScriptBackend(paths, MathematicaConfig(
        restricted_symbols=list(DEFAULT_CONFIG["capabilities"]["mathematica"]["restricted_symbols"]),
        ram_limit_mb=0,
    ))
    if project_name == "unsandboxed":
        result = await backend.evaluate("$TemporaryDirectory", sandbox=False, output_form="plain")
        assert result.success, result.error
        directory = Path(result.output.strip('"'))
        assert directory.parent == paths.wolfram_runtime_dir.resolve()
        assert not directory.exists()
        return
    if project_name == "pooled":
        # Claim one prestarted kernel without filling another licence seat.
        warm = await backend._spawn_warm_kernel(await backend._execution_route())
        assert warm is not None
        monkeypatch.setattr(backend, "_claim_warm_kernel", lambda *_: warm)

    w = _wl_string
    if project_name == "with space":
        result = await backend.evaluate("CreateTemporary[]", output_form="plain")
        assert not result.success and "$TemporaryDirectory" in result.error and "U+0020" in result.error
        return

    # Catch each refusal in the same call, including an unexpected one on a
    # permitted expression, so all outcomes survive the first failing check.
    checks = [
        ("PacletManager`Package`isPMReadOnly[]", "True"),
        ('StringStartsQ[$TemporaryDirectory, ' + w(str(paths.wolfram_runtime_dir.resolve()) + os.sep) + ']', "True"),
        ('"α😀Müller" === ' + w("α😀Müller"), "True"),
        ('StringQ[Close[OpenWrite[CharacterEncoding -> {}]]]', "True"),
        ('StringQ[Close[OpenAppend[BinaryFormat -> True]]]', "True"),
        ('StringQ[Close[OpenAppend[{}]]]', "True"),
        ('StringQ[CreateFile[]] && StringQ[CreateDirectory[]] && StringQ[CreateTemporary[]]', "True"),
        ('StringQ[Export[' + w(str(calc / 'out.tex')) + ', x^2, "TeX"]]', "True"),
        ('StringLength[ExportString[Plot[x, {x,0,1}], "PDF"]] > 100', "True"),
        ('StringQ[CreateArchive[{' + w(str(source)) + '}, ' + w(str(calc / 'out.zip')) + ']]', "True"),
        ('Export[' + w(str(calc / 'z.zip')) + ', {}, "ZIP"]', "JLink`InstallJava"),
        ('Export[' + w(str(calc / 'x.xlsx')) + ', {{1}}, "XLSX"]', "JLink`InstallJava"),
        ('OpenWrite[' + w(str(sibling / 'file')) + ']', "OpenWrite"),
    ]
    archive_dir = calc / "archive-source"
    archive_dir.mkdir()
    (archive_dir / ".hidden").write_text("archive member")
    outside = tmp_path / "untrusted-input"
    outside.write_text("test data")
    checks.extend([
        (f'StringQ[CreateArchive[{w(str(archive_dir))}, {w(str(calc / "dir.zip"))}]]', "True"),
        (f'CreateArchive[{{{w(str(source))},{w(str(outside))}}}, {w(str(calc / "refused.zip"))}]', "CreateArchive"),
        (f'CreateArchive[{w(str(source))}, {w(str(sibling / "refused.zip"))}]', "CreateArchive"),
        (f'Symbol["Extract" <> "Archive"][{w(str(calc / "out.zip"))}, {w(str(calc))}]', "ExtractArchive"),
        ('Block[{$TemporaryPrefix = $TemporaryDirectory}, CreateTemporary[]]', "CreateTemporary"),
        ('Block[{$TemporaryPrefix = $TemporaryDirectory <> $PathnameSeparator}, CreateTemporary[]]', "CreateTemporary"),
        (f'OpenWrite[{w(str(calc / "archive-source/../unused"))}]', "OpenWrite"),
    ])
    if sys.platform != "win32":
        linked = calc / "linked-source"
        linked.mkdir()
        (linked / ".member").symlink_to(outside)
        checks.append((f'CreateArchive[{w(str(linked))}, {w(str(calc / "refused.zip"))}]', "CreateArchive"))
        alias = calc / "Mathematica"
        alias.symlink_to(calc / "missing")
        for spelling in (str(alias), str(calc / "archive-source/../Mathematica")):
            checks.append((f'Symbol["Link" <> "Launch"][{w(spelling)}]', "LinkLaunch"))
    for creator in ("OpenWrite", "OpenAppend", "CreateFile", "CreateDirectory", "CreateTemporary"):
        for setting in ("$TemporaryDirectory", "$TemporaryPrefix"):
            checks.append((f'Block[{{{setting} = {w(str(sibling))}}}, {creator}[]]', creator))
    # Keep both ends of each test link under the allowed root.
    if sys.platform != "win32":
        (calc / "sub").mkdir()
        (calc / "link").symlink_to(calc / "sub", target_is_directory=True)
        checks.append(('OpenWrite[' + w(str(calc / "link/../p")) + ']', "OpenWrite"))
        if project_name == "pooled":
            directory = warm.temporary_directory
            (directory / "sub").mkdir()
            (directory / "link").symlink_to(directory / "sub", target_is_directory=True)
            checks.append(('OpenWrite[' + w(str(directory / "link/../p")) + ']', "OpenWrite"))
    terms = [f'Catch[({expr}), "OpenPhysicsSandbox", If[ListQ[#1], First[#1], #1] &]' for expr, _ in checks]
    result = await backend.evaluate(
        "StringRiffle[ToString /@ {" + ", ".join(terms) + '}, "|"]',
        output_form="plain", timeout=60,
    )
    assert result.success, (result.error, result.warnings)
    assert result.output.strip('"').split("|") == [value for _, value in checks], result
    assert not (calc / "refused.zip").exists()
    assert (calc / "out.zip").stat().st_size
    with zipfile.ZipFile(calc / "out.zip") as archive:
        assert [archive.read(name) for name in archive.namelist()] == [b"archive input"]
    assert list(sibling.iterdir()) == []
    assert list(paths.wolfram_runtime_dir.iterdir()) == [sibling]


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "linux", reason="Linux relative path at PATH_MAX")
async def test_live_relative_write_at_the_limit_uses_the_physical_cwd(project_paths, monkeypatch):
    from openphysics.capabilities.mathematica import _wl_string

    project_paths.ensure_dirs()
    monkeypatch.chdir(project_paths.root)
    deep = project_paths.calculations_dir
    limit = os.pathconf(deep.parent, "PC_PATH_MAX")
    deep.mkdir(exist_ok=True)
    while len(os.fsencode(deep)) < limit - 1:
        remaining = limit - 2 - len(os.fsencode(deep))
        size = min(200, remaining)
        if remaining - size == 1:
            size -= 1
        deep /= "d" * size
        deep.mkdir()
    backend = WolframScriptBackend(project_paths, MathematicaConfig(restricted_symbols=["OpenWrite"]))
    source = project_paths.calculations_dir / "source.txt"
    source.write_text("test data")
    (source.parent / "source-dir").mkdir()
    calls = {
        "CreateFile": 'CreateFile["new.txt"]',
        "CreateDirectory": 'CreateDirectory["new-dir"]',
        "nested": 'CreateDirectory["parent/child"]',
        "Export": 'Export["out.csv", {{1}}, "CSV"]',
        "CopyFile": f'CopyFile[{_wl_string(str(source))}, "copy.txt"]',
        "CopyDirectory": f'CopyDirectory[{_wl_string(str(source.parent / "source-dir"))}, "copy-dir"]',
        "Encode": f'Encode[{_wl_string(str(source))}, "encoded.txt"]',
    }
    terms = [f'Catch[{call}; "allowed", "OpenPhysicsSandbox", First[#1] &]' for call in calls.values()]
    result = await backend.evaluate(
        f'SetDirectory[{_wl_string(str(deep))}]; '
        f'If[Directory[] === AbsoluteFileName["."], "directories agree", '
        f'Close[OpenWrite["relative.txt"]]; StringRiffle[{{{",".join(terms)}}}, "|"]]',
        output_form="plain",
    )
    assert result.success, result
    output = result.output.strip('"')
    if output == "directories agree":
        pytest.skip("This Wolfram kernel resolves the deep working directory consistently")
    assert output.split("|") == [
        "CreateFile", "CreateDirectory", "CreateDirectory", "Export", "CopyFile", "CopyDirectory", "Encode",
    ]
    for name in ("new.txt", "new-dir", "parent", "out.csv", "copy.txt", "copy-dir", "encoded.txt"):
        assert not (project_paths.root / name).exists()
    directory = os.open(deep, os.O_DIRECTORY)
    try:
        assert os.stat("relative.txt", dir_fd=directory).st_size == 0
    finally:
        os.close(directory)
