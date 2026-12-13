"""CAS sandboxes: guarded writes under the project working trees.

A Mathematica or Maple run may write only under the project working trees —
``calculations/``, ``code/``, ``.openphysics/record/calculations/``,
``.openphysics/record/code/`` — so a ``Stage`` can leave its object of record on
disk and a later run can read it back. A local Wolfram kernel also has private
temporary storage. The write guard excludes the
project root, not ``/tmp``, not a path reached through ``..`` or a symlink out
of a tree. Process spawns and network calls stay unconditionally blocked.

Mathematica: the write family (``_GUARDED_WRITE_SYMBOLS``) is guarded in-kernel
by the same ``InheritedBlock`` + prepended-``DownValue`` shape as the reads,
with a ``With``-inlined ``codexWriteDeniedQ`` predicate. The predicate must
reference kernel builtins only: a symbol that autoloads inside a ``/;``
condition lets the builtin run before the block surfaces (live verified — the
old predicate deleted a file outside the tree while reporting a block), so the
symbol set is pinned here structurally and, when ``wolframscript`` is present,
live with a fresh kernel per case in
``tests/live/compute/test_guarded_writes_live.py`` (``--live``).

Maple: every run allowlists the trees with ``--secure-read=<tree>/*`` and
``--secure-write=<tree>/*``; the pre-scan defers the write tokens to that
allowlist where secure mode runs (auto/binary) and hard-blocks them in script
mode. ``--secure-write`` enforcement is argv-pinned here, not kernel-verified.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from openphysics.capabilities import mathematica
from openphysics.capabilities.maple import (
    _GUARDED_WRITE_TOKENS,
    MapleConfig,
    MapleKernelBackend,
)
from openphysics.capabilities.maple_paths import MapleKernel
from openphysics.capabilities.mathematica import (
    _GUARDED_READ_SYMBOLS,
    _GUARDED_WRITE_SYMBOLS,
    _PRESCAN_ONLY_SYMBOLS,
    MathematicaConfig,
    WolframScriptBackend,
)
from openphysics.project import DEFAULT_CONFIG, ProjectPaths

WRITE_SYMBOLS = [
    "OpenWrite",
    "OpenAppend",
    "Put",
    "PutAppend",
    "Export",
    "CreateFile",
    "CreateDirectory",
    "CreateTemporary",
    "CreateArchive",
    "CopyFile",
    "RenameFile",
    "DeleteFile",
    "WriteString",
    "Write",
    "WriteLine",
    "BinaryWrite",
    "Save",
    "DumpSave",
    "DeleteDirectory",
    "CopyDirectory",
    "Encode",
]
PATH_FIRST = [
    "OpenWrite", "OpenAppend", "Export", "CreateFile", "CreateDirectory", "CreateTemporary", "DeleteFile",
    "WriteString", "Write", "WriteLine", "BinaryWrite", "Save", "DumpSave", "DeleteDirectory",
]
PATH_LAST = ["Put", "PutAppend"]
SOURCE_TARGET = ["CopyFile", "CopyDirectory", "Encode"]

# Every identifier the write predicate may name. All are kernel builtins that
# need no autoload; `codex*` are the guard's own local names.
PREDICATE_SYMBOLS = {
    "Function", "AnyTrue", "If", "ListQ", "Module", "Which", "StringQ", "MatchQ",
    "File", "First", "True", "False", "URL", "StringMatchQ", "RegularExpression",
    "FileNameSplit", "ExpandFileName", "MemberQ", "Length", "While", "Quiet",
    "Check", "AbsoluteFileName", "FileNameJoin", "FileNames", "Take", "Drop", "Join",
    "StringStartsQ", "$PathnameSeparator", "$Failed", "String", "StringLength",
    "ToCharacterCode", "OutputStream", "DeleteCases", "Directory", "Map", "Total",
}


def _default_restricted() -> list[str]:
    return list(DEFAULT_CONFIG["capabilities"]["mathematica"]["restricted_symbols"])


def _wolfram_backend(paths: ProjectPaths, **overrides) -> WolframScriptBackend:
    config = dict(
        enabled=True,
        sandbox_enabled=True,
        operating_mode="auto",
        restricted_symbols=_default_restricted(),
        trusted_library_dirs=[],
        ram_limit_mb=0,
    )
    config.update(overrides)
    return WolframScriptBackend(paths, MathematicaConfig(**config))


def _working_trees(paths: ProjectPaths) -> list[Path]:
    return [
        paths.calculations_dir,
        paths.code_dir,
        paths.record_calculations_dir,
        paths.record_code_dir,
    ]


def _write_root_list(wrapped: str) -> str:
    match = re.search(r"codexWriteDeniedQ = Function\[a, codexDeny\[a, Join\[\{([^}]*)\}, codexTempRoots", wrapped)
    assert match, "no working roots in the write guard"
    return match[1]



# --------------------------------------------------------------------------- #
# Mathematica: family membership and defaults                                 #
# --------------------------------------------------------------------------- #


def test_the_write_family_is_exactly_the_documented_symbols() -> None:
    assert _GUARDED_WRITE_SYMBOLS == set(WRITE_SYMBOLS)


def test_the_default_restricted_symbols_cover_the_write_family(project_paths) -> None:
    restricted = set(MathematicaConfig.from_project(project_paths).restricted_symbols or [])
    assert _GUARDED_WRITE_SYMBOLS <= restricted


def test_the_write_family_is_disjoint_from_the_other_classes() -> None:
    assert _GUARDED_WRITE_SYMBOLS & _GUARDED_READ_SYMBOLS == set()
    assert _GUARDED_WRITE_SYMBOLS & _PRESCAN_ONLY_SYMBOLS == set()


def test_process_and_network_symbols_stay_unconditional() -> None:
    """The write guard passes a stream argument through, which is safe only while
    a process stream cannot be obtained: the process family must stay in the
    unconditional-block set, never in a guarded one."""
    never_guarded = {
        "Run", "RunProcess", "StartProcess", "SystemOpen", "RunThrough",
        "URLRead", "URLFetch", "URLExecute", "URLDownload", "URLSave",
        "CloudGet", "CloudPut", "CloudImport", "CloudExport", "SendMail", "SocketConnect",
    }
    assert never_guarded & _GUARDED_WRITE_SYMBOLS == set()
    assert never_guarded & _GUARDED_READ_SYMBOLS == set()


# --------------------------------------------------------------------------- #
# Mathematica: wrapper shape                                                  #
# --------------------------------------------------------------------------- #


def test_write_roots_are_the_working_trees_and_the_local_kernels_directory(project_paths) -> None:
    backend = _wolfram_backend(project_paths)
    wrapped = backend._sandbox_wrap("myExpr")
    roots = _write_root_list(wrapped)

    expected = ", ".join(
        json.dumps(str(tree.resolve(strict=False))) for tree in _working_trees(project_paths)
    )
    assert roots == expected
    # Capture one specific child directory before installing the rules.
    root = str(project_paths.root.resolve())
    assert f'"{root}"' not in wrapped
    assert '"/tmp"' not in wrapped
    assert "t = AbsoluteFileName[$TemporaryDirectory]" in wrapped
    assert 't === Environment["OPENPHYSICS_WOLFRAM_TEMP"]' in wrapped
    assert f'StringStartsQ[t, "{project_paths.wolfram_runtime_dir.resolve()}" <> $PathnameSeparator], {{t}}, {{}}' in wrapped
    assert "$InstallationDirectory" not in roots


def test_write_roots_are_project_derived_not_configured(project_paths, tmp_path: Path) -> None:
    """A trusted-library root is a read root only; it never becomes writable."""
    lib = tmp_path / "lib"
    lib.mkdir()
    backend = _wolfram_backend(project_paths, trusted_library_dirs=[str(lib)])
    wrapped = backend._sandbox_wrap("myExpr")
    assert json.dumps(str(lib.resolve())) not in _write_root_list(wrapped)
    assert json.dumps(str(lib.resolve())) in wrapped  # still a read root


def test_read_roots_include_the_working_trees(project_paths) -> None:
    backend = _wolfram_backend(project_paths, restricted_symbols=["Import"])
    wrapped = backend._sandbox_wrap("myExpr")
    trees = ", ".join(
        json.dumps(str(tree.resolve(strict=False))) for tree in _working_trees(project_paths)
    )
    assert f"{{$InstallationDirectory, $BaseDirectory, {trees}}}" in wrapped
    assert "$UserBaseDirectory" not in wrapped


@pytest.mark.parametrize("symbol", PATH_FIRST)
def test_path_first_symbols_guard_the_first_argument_and_refuse_zero_args(
    project_paths, symbol: str
) -> None:
    wrapped = _wolfram_backend(project_paths)._sandbox_wrap("myExpr")
    assert f"HoldPattern[{symbol}[codexFirst_, codexRest___]]" in wrapped
    assert (
        f'Throw[{{"{symbol}", codexFirst}}, "OpenPhysicsSandbox"] /;'
        in wrapped
    )
    if symbol in {"OpenWrite", "OpenAppend", "CreateFile", "CreateDirectory", "CreateTemporary"}:
        assert f"HoldPattern[{symbol}[(_Rule | _RuleDelayed" in wrapped
        assert 'If[codexTempDeniedQ[$TemporaryDirectory, True], $TemporaryDirectory, $TemporaryPrefix]' in wrapped
    else:
        assert f'HoldPattern[{symbol}[]] :> Throw[{{"{symbol}"}}, "OpenPhysicsSandbox"]' in wrapped


@pytest.mark.parametrize("symbol", PATH_LAST)
def test_put_family_guards_the_last_argument(project_paths, symbol: str) -> None:
    wrapped = _wolfram_backend(project_paths)._sandbox_wrap("myExpr")
    assert f"HoldPattern[{symbol}[codexInit___, codexLast_]]" in wrapped
    assert (
        f'Throw[{{"{symbol}", codexLast}}, "OpenPhysicsSandbox"] /; codexWriteDeniedQ[codexLast]'
        in wrapped
    )


@pytest.mark.parametrize("symbol", SOURCE_TARGET)
def test_copy_checks_source_as_read_and_target_as_write(project_paths, symbol: str) -> None:
    wrapped = _wolfram_backend(project_paths)._sandbox_wrap("myExpr")
    assert f"HoldPattern[{symbol}[codexSource_, codexTarget_, codexRest___]]" in wrapped
    assert (
        f'Throw[{{"{symbol}", codexSource, codexTarget}}, "OpenPhysicsSandbox"] /; '
        "(codexStaleDirectoryQ[{codexSource, codexTarget}] || "
        "codexReadDeniedQ[codexSource] || codexWriteDeniedQ[codexTarget])"
    ) in wrapped


def test_open_temporary_is_an_unconditional_block(project_paths) -> None:
    """The stream passthrough is safe only while a file stream to an outside
    path cannot be obtained; `OpenTemporary` would hand one out under
    `$TemporaryDirectory`, so it is a thrower, never guarded."""
    assert "OpenTemporary" not in _GUARDED_WRITE_SYMBOLS
    restricted = set(MathematicaConfig.from_project(project_paths).restricted_symbols or [])
    assert "OpenTemporary" in restricted
    wrapped = _wolfram_backend(project_paths)._sandbox_wrap("myExpr")
    assert 'OpenTemporary = Function[Null, Throw["OpenTemporary"' in wrapped


def test_write_predicate_detects_a_dangling_symlink_and_passes_channel_names(
    project_paths,
) -> None:
    predicate = _wolfram_backend(project_paths)._sandbox_write_deny_predicate()
    # The first unresolved component is looked up in the resolved ancestor's
    # listing: present-but-unresolvable is a dangling symlink and denies.
    assert "codexCwd === codexResolved, FileNames[codexName]" in predicate
    assert "codexCwd === Directory[], FileNames[codexName, codexResolved], True, $Failed" in predicate
    assert 'codexItem === "stdout" || codexItem === "stderr", False' in predicate
    assert "codexExpanded = Quiet[ExpandFileName[codexSpec]]" in predicate


def test_rename_checks_both_paths_as_writes(project_paths) -> None:
    wrapped = _wolfram_backend(project_paths)._sandbox_wrap("myExpr")
    assert "HoldPattern[RenameFile[codexOld_, codexNew_, codexRest___]]" in wrapped
    assert (
        'Throw[{"RenameFile", codexOld, codexNew}, "OpenPhysicsSandbox"] /; '
        "(codexWriteDeniedQ[codexOld] || codexWriteDeniedQ[codexNew])"
    ) in wrapped


def test_guarded_writes_use_the_inherited_block_shape(project_paths) -> None:
    wrapped = _wolfram_backend(project_paths)._sandbox_wrap("myExpr")
    for symbol in WRITE_SYMBOLS:
        assert f"PrependTo[DownValues[{symbol}]" in wrapped
        # Not an unconditional thrower.
        assert f'{symbol} = Function[Null, Throw["{symbol}"' not in wrapped
        assert f"System`{symbol}" not in wrapped
    assert "With[{codexReadDeniedQ = " in wrapped
    assert "codexWriteDeniedQ = Function[" in wrapped
    # Inlined via With, never an agent-redefinable global helper.
    assert "codexWriteDeniedQ :=" not in wrapped
    assert "codexWriteDeniedQ[a_] :=" not in wrapped


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_write_predicate_names_kernel_builtins_only(project_paths, monkeypatch, platform) -> None:
    """The load-bearing constraint. An autoloading symbol inside the guard
    condition lets the builtin run before the block surfaces, so every symbol
    must be a kernel builtin; the per-item test is a value expression, not a
    `Return` (which `Condition` happens to honour but a value never depends on)."""
    monkeypatch.setattr(mathematica, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(mathematica.os, "pathconf", lambda *_: 4096, raising=False)
    predicate = _wolfram_backend(project_paths)._sandbox_write_deny_predicate()
    assert "Return[" not in predicate
    assert "CloudObject" not in predicate
    body = re.sub(r'"(?:[^"\\]|\\.)*"', "", predicate)  # drop string literals
    names = set(re.findall(r"\$?[A-Za-z][A-Za-z0-9]*", body))
    unexpected = {n for n in names if not n.startswith("codex")} - PREDICATE_SYMBOLS
    assert unexpected == set(), unexpected


def test_write_predicate_resolves_the_existing_ancestor_with_symlinks_followed(
    project_paths,
) -> None:
    predicate = _wolfram_backend(project_paths)._sandbox_write_deny_predicate()
    assert "AbsoluteFileName[FileNameJoin[Take[codexParts, codexDepth]]]" in predicate
    assert "FileNameSplit[codexExpanded]" in predicate
    assert 'MemberQ[codexParts, $Failed | "." | ".."]' in predicate
    assert "MatchQ[codexItem, _URL], True" in predicate


def test_write_predicate_checks_both_path_lengths_before_the_walk(project_paths) -> None:
    predicate = _wolfram_backend(project_paths)._sandbox_write_deny_predicate()

    assert predicate.index('MemberQ[FileNameSplit[codexSpec], ".."]') < predicate.index("ExpandFileName[")
    assert predicate.index("StringLength[codexSpec]") < predicate.index("ExpandFileName[")
    assert predicate.index("StringLength[codexExpanded]") < predicate.index("FileNameSplit[codexExpanded]")
    assert predicate.index("FileNameSplit[codexExpanded]") < predicate.index("While[")


@pytest.mark.parametrize(
    ("platform", "reported", "limit"),
    [("linux", 3072, 3072), ("darwin", -1, 1024), ("win32", -1, 32767)],
)
def test_write_predicate_uses_the_hosts_path_limit(
    project_paths, monkeypatch, platform, reported, limit
) -> None:
    monkeypatch.setattr(mathematica, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(mathematica.os, "pathconf", lambda path, name: reported, raising=False)

    predicate = _wolfram_backend(project_paths)._sandbox_write_deny_predicate()

    for path in ("codexSpec", "codexExpanded"):
        assert f"StringLength[{path}] >= {limit}" in predicate
        if platform != "win32":
            assert f'Length[ToCharacterCode[{path}, "UTF-8"]] >= {limit}' in predicate
    if platform == "win32":
        assert 'ToCharacterCode[codexSpec, "Unicode"]' in predicate
        assert 'If[# > 65535, 2, 1]' in predicate


def test_saved_read_list_keeps_write_guards_only_when_sandboxed(project_paths) -> None:
    reads_only = _wolfram_backend(project_paths, restricted_symbols=["Run", "Import"])
    assert "codexWriteDeniedQ" in reads_only._sandbox_wrap("myExpr")
    off = _wolfram_backend(project_paths, sandbox_enabled=False)
    assert off._sandbox_wrap("myExpr") == "myExpr"


# --------------------------------------------------------------------------- #
# Mathematica: pre-scan                                                       #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("symbol", WRITE_SYMBOLS)
def test_prescan_defers_the_write_family_to_the_kernel_guard(project_paths, symbol: str) -> None:
    backend = _wolfram_backend(project_paths)
    assert backend._prescan(f'{symbol}["/etc/x", 1]', True) is None


@pytest.mark.parametrize("symbol", WRITE_SYMBOLS)
def test_prescan_hard_blocks_the_write_family_in_script_mode(project_paths, symbol: str) -> None:
    backend = _wolfram_backend(
        project_paths,
        operating_mode="script",
        wolframscript_command=["/usr/bin/wolframscript"],
    )
    assert backend._prescan(f'{symbol}["/etc/x", 1]', True) == symbol


def test_prescan_still_hard_blocks_the_unconditional_family(project_paths) -> None:
    backend = _wolfram_backend(project_paths)
    assert backend._prescan('Run["touch /tmp/x"]', True) == "Run"
    assert backend._prescan('CloudPut[1, "x"]', True) == "CloudPut"


# --------------------------------------------------------------------------- #
# Maple                                                                       #
# --------------------------------------------------------------------------- #


def _fake_kernel() -> MapleKernel:
    return MapleKernel(
        cmaple="/opt/maple/bin.X86_64_LINUX/cmaple",
        root="/opt/maple",
        bindir="/opt/maple/bin.X86_64_LINUX",
    )


def _maple_backend(paths: ProjectPaths, **overrides) -> MapleKernelBackend:
    config = dict(
        sandbox_enabled=True,
        ram_limit_mb=0,
        timeout_seconds=0,
        restricted_symbols=list(DEFAULT_CONFIG["capabilities"]["maple"]["restricted_symbols"]),
        trusted_library_dirs=[],
    )
    config.update(overrides)
    return MapleKernelBackend(paths, MapleConfig(**config))


def _expected_globs(paths: ProjectPaths) -> list[str]:
    return [f"{tree.resolve(strict=False)}/*" for tree in _working_trees(paths)]


def test_maple_write_globs_are_exactly_the_working_trees(project_paths) -> None:
    backend = _maple_backend(project_paths)
    globs = backend._working_tree_globs()
    assert globs == _expected_globs(project_paths)
    root = str(project_paths.root.resolve())
    assert f"{root}/*" not in globs
    assert "/tmp/*" not in globs


def test_maple_secure_flags_emit_write_entries_only_for_supplied_paths(tmp_path: Path) -> None:
    backend = _maple_backend(ProjectPaths(root=tmp_path))
    assert backend._secure_flags(True, [], []) == ["-z", "-s"]
    flags = backend._secure_flags(True, ["/r/a"], ["/w/a", "/w/a", "/w/b"])
    assert flags == ["-z", "-s", "--secure-read=/r/a", "--secure-write=/w/a", "--secure-write=/w/b"]
    assert backend._secure_flags(False, ["/r/a"], ["/w/a"]) == []


def test_maple_kernel_argv_allowlists_the_trees_for_read_and_write(project_paths, monkeypatch) -> None:
    backend = _maple_backend(project_paths)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    globs = _expected_globs(project_paths)
    invocation = backend._kernel_invocation(
        sandboxed=True, secure_read_paths=globs, secure_write_paths=globs
    )
    assert invocation is not None
    command, _ = invocation
    assert [a for a in command if a.startswith("--secure-write=")] == [
        f"--secure-write={g}" for g in globs
    ]
    assert [a for a in command if a.startswith("--secure-read=")] == [
        f"--secure-read={g}" for g in globs
    ]


@pytest.mark.asyncio
async def test_maple_evaluate_and_run_script_hand_the_trees_to_the_kernel(
    project_paths, monkeypatch
) -> None:
    """Both entry points allowlist the trees for reading and writing; a library
    root is handed in for reading only."""
    lib = project_paths.root / "lib"
    lib.mkdir()
    backend = _maple_backend(project_paths, trusted_library_dirs=[str(lib)])
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    recorded: list[dict] = []

    async def fake_run_kernel(wrapper_code, **kwargs):
        recorded.append(kwargs)
        return backend._failure_result(
            original_input="x", output_form="plain", source_kind=kwargs["source_kind"],
            error="stub", sandboxed=True,
        )

    monkeypatch.setattr(backend, "_run_kernel", fake_run_kernel)
    globs = _expected_globs(project_paths)

    await backend.evaluate("1 + 1")
    script = project_paths.root / "s.mpl"
    script.write_text("6 * 7;\n", encoding="utf-8")
    await backend.run_script(str(script))

    assert len(recorded) == 2
    for kwargs in recorded:
        assert kwargs["secure_write_paths"] == globs
        assert f"{lib.resolve()}/*" not in kwargs["secure_write_paths"]
        for glob in globs:
            assert glob in kwargs["secure_read_paths"]
        assert f"{lib.resolve()}/*" in kwargs["secure_read_paths"]
    assert str(script.resolve()) in recorded[1]["secure_read_paths"]


@pytest.mark.asyncio
async def test_maple_sandbox_off_hands_no_write_allowlist(project_paths, monkeypatch) -> None:
    backend = _maple_backend(project_paths, sandbox_enabled=False)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    recorded: list[dict] = []

    async def fake_run_kernel(wrapper_code, **kwargs):
        recorded.append(kwargs)
        return backend._failure_result(
            original_input="x", output_form="plain", source_kind="script",
            error="stub", sandboxed=False,
        )

    monkeypatch.setattr(backend, "_run_kernel", fake_run_kernel)
    script = project_paths.root / "s.mpl"
    script.write_text("6 * 7;\n", encoding="utf-8")
    await backend.run_script(str(script))
    assert recorded[0]["secure_write_paths"] == []
    assert recorded[0]["secure_read_paths"] == []


def test_maple_write_tokens_are_the_documented_three() -> None:
    assert _GUARDED_WRITE_TOKENS == {"fopen", "writeto", "appendto"}
    assert "FileTools" not in _GUARDED_WRITE_TOKENS


@pytest.mark.parametrize("token", sorted(_GUARDED_WRITE_TOKENS))
def test_maple_prescan_defers_write_tokens_to_secure_mode(project_paths, token: str) -> None:
    backend = _maple_backend(project_paths)
    assert backend._prescan(f'{token}("/etc/x", WRITE)', True) is None


@pytest.mark.parametrize("token", sorted(_GUARDED_WRITE_TOKENS))
def test_maple_prescan_hard_blocks_write_tokens_in_script_mode(project_paths, token: str) -> None:
    backend = _maple_backend(
        project_paths, operating_mode="script", maple_command=["/usr/local/bin/route-maple"]
    )
    assert backend._prescan(f'{token}("/etc/x", WRITE)', True) == token


def test_maple_filetools_and_process_tokens_stay_hard_blocked(project_paths) -> None:
    backend = _maple_backend(project_paths)
    assert backend._prescan('FileTools:-Text:-WriteFile("/etc/x", "y")', True) == "FileTools"
    assert backend._prescan('system("rm -rf /")', True) == "system"
    assert backend._prescan("define_external(f, LIB=\"x.so\")", True) == "define_external"
