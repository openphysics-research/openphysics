"""The temporary filesystem a local kernel receives and releases."""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
from pathlib import Path

import psutil
import pytest

from openphysics.capabilities import mathematica as wl
from openphysics.capabilities.child_env import mathematica_child_environment


def test_private_directory_and_child_environment(tmp_path):
    from openphysics.capabilities import _wolfram_runtime as runtime

    path = runtime.kernel_directory(tmp_path / "Müller")
    assert path is not None
    assert path.parent == (tmp_path / "Müller").resolve()
    assert re.fullmatch(rf"k-{os.getpid()}-{int(psutil.Process().create_time())}-[a-z0-9_]{{8}}", path.name)
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o700
    source = {"tmpdir": "a", "tMp": "b", "temp": "c", "OPENPHYSICS_WOLFRAM_TEMP": "bad"}
    env = mathematica_child_environment(source=source, temporary_directory=path)
    assert env == dict.fromkeys(("TMPDIR", "TMP", "TEMP", "OPENPHYSICS_WOLFRAM_TEMP"), str(path))
    assert "OPENPHYSICS_WOLFRAM_TEMP" not in mathematica_child_environment(source=source)
    runtime.remove(path)


def test_fallback_logs_once_and_adds_no_directory(tmp_path, caplog, monkeypatch):
    from openphysics.capabilities import _wolfram_runtime as runtime

    monkeypatch.setattr(runtime, "_fallback_pid", None)
    taken = tmp_path / "file"
    taken.touch()
    for path in (tmp_path / "with space", taken):
        assert runtime.kernel_directory(path) is None
    assert len(caplog.records) == 1
    assert not (tmp_path / "with space").exists()


def test_sweep_recognizes_dead_owners_and_leaves_other_names(tmp_path):
    from openphysics.capabilities import _wolfram_runtime as runtime

    folder = tmp_path / "runtime"
    runtime.sweep(folder)
    assert not folder.exists()
    live = runtime.kernel_directory(folder)
    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"]) as child:
        try:
            born = int(psutil.Process(child.pid).create_time())
            dead = folder / f"k-{child.pid}-{born}-abcdefgh"
            dead.mkdir()
            (dead / "file").touch()
            reused = folder / f"k-{child.pid}-{born - 15}-abcdefgh"
            reused.mkdir()
            old = folder / "_pool_payload_anything.wl"
            old.touch()
            programs = []
            for prefix in ("_evaluate_program_", "_pool_payload_", "_capture_wrapper_source_"):
                file = folder / f"{prefix}{child.pid}-{born}-{'a'*32}.wl"
                file.touch()
                programs.append(file)
            runtime.sweep(folder)
            assert all(p.exists() for p in (dead, reused, old, live, *programs))
        finally:
            child.kill()
            child.wait()
    if os.name == "posix":
        link = folder / f"k-{child.pid}-{born}-abcdefgh"
        (link / "file").unlink()
        link.rmdir()
        link.symlink_to(live, target_is_directory=True)
    runtime.sweep(folder)
    assert set(folder.iterdir()) == {old, live}
    runtime.remove(live)


@pytest.mark.parametrize("pooled", [False, True])
@pytest.mark.parametrize("failure", [OSError, asyncio.CancelledError])
@pytest.mark.parametrize("sandboxed", [True, False])
@pytest.mark.asyncio
async def test_failed_spawn_releases_its_directory(project_paths, monkeypatch, pooled, failure, sandboxed):
    backend = wl.WolframScriptBackend(project_paths, wl.MathematicaConfig(sandbox_enabled=sandboxed))
    seen = []

    async def fail(*argv, env, **kwargs):
        path = Path(env["TMPDIR"])
        assert path == Path(env["TMP"]) == Path(env["TEMP"])
        assert path.is_dir()
        (path / "started").touch()
        seen.append(path)
        raise failure("spawn stopped")

    monkeypatch.setattr(backend, "resolve_executable", lambda: "stand-in")
    monkeypatch.setattr(wl._compute_children, "spawn", fail)
    if pooled:
        with pytest.raises(failure):
            await backend._spawn_warm_kernel(("stand-in",))
    elif failure is OSError:
        assert not (await backend.evaluate("1")).success
    else:
        with pytest.raises(failure):
            await backend.evaluate("1")
    assert len(seen) == 1
    assert list(project_paths.wolfram_runtime_dir.iterdir()) == []


def test_exit_releases_own_files_after_pool_stop(tmp_path):
    script = """
import sys
from pathlib import Path
from openphysics.capabilities import mathematica as wl, _wolfram_runtime as runtime
path = runtime.kernel_directory(Path(sys.argv[1]))
class Pool:
    def discard_all(self):
        (path / 'last-use').touch()
        (path.parent / 'stopped').touch()
pool = Pool()
wl._LIVE_POOLS.add(pool)
"""
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path)], capture_output=True, timeout=20)
    assert result.returncode == 0 and not result.stderr, result.stderr
    assert [p.name for p in tmp_path.iterdir()] == ["stopped"]


def test_wolfram_string_encodes_code_points_and_literal_backslashes():
    assert wl._wl_string("αéħ😀\x01\x00\udc80") == r'"\:03b1\:00e9\:0127\|01f600\.01\.00\:dc80"'
    assert wl._wl_string('a\\u0123\t\n\r"') == r'"a\\u0123\t\n\r\""'
    assert wl._wl_string("/Müller/project") == r'"/M\:00fcller/project"'


def test_identity_and_routing_command_receive_no_private_directory(project_paths, monkeypatch):
    received = []
    monkeypatch.delenv("OPENPHYSICS_TEST_MATHEMATICA_IDENTITY", raising=False)
    monkeypatch.setenv("TMPDIR", "ambient")

    def capture(argv, *, env, **kwargs):
        received.append(env)
        return subprocess.CompletedProcess(argv, 1, "", "")

    monkeypatch.setattr(wl._compute_children, "run", capture)
    wl._probe_kernel_identity(("stand-in",))
    assert received[0]["TMPDIR"] == "ambient"
    assert "OPENPHYSICS_WOLFRAM_TEMP" not in received[0]
    for mode in ("auto", "binary", "script"):
        backend = wl.WolframScriptBackend(project_paths, wl.MathematicaConfig(
            operating_mode=mode, wolframscript_command=["route"], wolframscript_path="local",
            restricted_symbols=["CreateTemporary"],
        ))
        wrap = backend._sandbox_wrap("1")
        assert "HoldPattern[CreateTemporary[" in wrap
        assert ("With[{codexTempRoots = {}, codexPacletRoots = " in wrap) == (mode == "script")


def test_parent_component_refusal_explains_the_write_side():
    for name, paths, explains in [
        ("OpenWrite", ["/root/sub/../name"], True),
        ("RenameFile", ["/root/sub/../name", "/root/new"], True),
        ("CopyFile", ["/library/sub/../old", "/outside/new"], False),
        ("CopyFile", ["/library/old", "/root/sub/../new"], True),
        ("Import", ["/library/sub/../old"], False),
    ]:
        error = wl._sandbox_refusal_error(wl._SandboxRefusal(name, paths))
        assert ("A write path cannot contain a '..' component." in error) == explains


def test_removal_retries_and_leaves_an_unrelated_link_target(tmp_path, monkeypatch):
    from openphysics.capabilities import _wolfram_runtime as runtime

    path = runtime.kernel_directory(tmp_path)
    real_remove = runtime.shutil.rmtree
    attempts = []

    def held_once(target):
        attempts.append(target)
        if len(attempts) == 1:
            raise PermissionError("held open")
        real_remove(target)

    monkeypatch.setattr(runtime.shutil, "rmtree", held_once)
    runtime.remove(path, retry=True)
    assert attempts == [path, path]
    assert not path.exists()
    if sys.platform != "win32":
        target = tmp_path / "survivor"
        target.mkdir()
        (target / "contents").touch()
        path.symlink_to(target, target_is_directory=True)
        runtime.remove(path)
        assert not path.is_symlink()
        assert (target / "contents").exists()


@pytest.mark.asyncio
async def test_server_startups_sweep_the_project_runtime(project_paths, monkeypatch):
    import threading
    from types import SimpleNamespace
    from openphysics.capabilities import _wolfram_runtime as runtime
    from openphysics.daemon_runtime import DaemonRuntime
    from openphysics.mcp import server

    events = []
    done = threading.Event()

    def fail_sweep(path):
        events.append((path, threading.get_ident()))
        done.set()
        raise ValueError("unreadable process metadata")

    monkeypatch.setattr(runtime, "sweep", fail_sweep)
    monitor = DaemonRuntime(project_paths.root, host="127.0.0.1", port=0,
                            idle_timeout_seconds=0, lock_check_interval_seconds=1)
    await monitor.monitor_server(SimpleNamespace(should_exit=True))
    assert await asyncio.to_thread(done.wait, 2)
    done.clear()
    monkeypatch.setattr(server, "_enabled_tools", lambda *_: ())
    monkeypatch.setattr(server, "_import_fastmcp", lambda: lambda name, **kwargs: SimpleNamespace(**kwargs))
    built = server.create_mcp_server(service=SimpleNamespace(paths=project_paths))
    assert len(events) == 1
    async with built.lifespan(built):
        assert await asyncio.to_thread(done.wait, 2)
    assert [path for path, _ in events] == [project_paths.wolfram_runtime_dir] * 2
    assert all(tid != threading.get_ident() for _, tid in events)


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["normal", "nonzero", "timeout", "cancel", "output_limit"])
async def test_one_shot_releases_directory_after_the_launcher_ends(project_paths, monkeypatch, end):
    launcher = project_paths.root / "stand-in.py"
    seen = launcher.with_suffix(".seen")
    launcher.write_text("""
import os, sys, time
from pathlib import Path
directory = Path(os.environ["TMPDIR"])
with (directory / "held").open("w"):
    Path(__file__).with_suffix(".seen").write_text(str(directory))
    if sys.argv[1] in ("timeout", "cancel"):
        time.sleep(20)
    if sys.argv[1] == "output_limit":
        print("x" * 100)
    sys.exit(3 if sys.argv[1] == "nonzero" else 0)
""")
    backend = wl.WolframScriptBackend(project_paths, wl.MathematicaConfig(ram_limit_mb=0))
    monkeypatch.setattr(backend, "resolve_executable", lambda: sys.executable)
    monkeypatch.setattr(backend, "_command_tail", lambda _: [str(launcher), end])
    if end == "output_limit":
        monkeypatch.setattr(wl, "_OUTPUT_LIMIT_BYTES", 32)
    task = asyncio.create_task(backend.evaluate("1", timeout=1 if end == "timeout" else 8))
    if end == "cancel":
        async with asyncio.timeout(5):
            while not (seen.exists() and seen.stat().st_size):
                await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        await task
    directory = Path(seen.read_text())
    assert directory.parent == project_paths.wolfram_runtime_dir.resolve()
    assert not directory.exists()
    assert list(directory.parent.iterdir()) == []


def test_saved_list_keeps_all_filesystem_guards(project_paths):
    for mode in ("binary", "script"):
        backend = wl.WolframScriptBackend(project_paths, wl.MathematicaConfig(
            operating_mode=mode, wolframscript_command=["route"], wolframscript_path="local",
            restricted_symbols=["Run"],
        ))
        wrap = backend._sandbox_wrap("1")
        for symbol in wl._GUARDED_READ_SYMBOLS | wl._GUARDED_WRITE_SYMBOLS | {"CreateArchive"}:
            assert f"DownValues[{symbol}]" in wrap
            assert backend._prescan(f"{symbol}[]", True) == (symbol if mode == "script" else None)
        assert backend._prescan("ExtractArchive[]", True) == "ExtractArchive"
        assert 'ExtractArchive = Function' in wrap


def test_printable_ascii_encoder_does_not_iterate_in_python():
    class Printable(str):
        def __iter__(self):
            raise AssertionError("per-character Python loop")

    assert wl._wl_string(Printable(r'a\ "b"')) == r'"a\\ \"b\""'


def test_refusal_reason_survives_the_display_cut():
    import base64

    path = "a" * 500 + "…"
    encoded = base64.b64encode(path.encode()).decode()
    for tag, expected in [
        ("parent", "A write path cannot contain a '..' component."),
        ("prefix+20", "$TemporaryPrefix"),
        ("directory+20", "U+0020"),
    ]:
        marker = f'{wl._SANDBOX_REFUSAL_PREFIX}"OpenWrite"@{tag}:{encoded}'
        error = wl._sandbox_refusal_error(wl._sandbox_refusal_from_line(marker))
        assert expected in error and error.endswith(".")


@pytest.mark.asyncio
async def test_astral_payload_never_starts_a_warm_kernel(tmp_path, monkeypatch):
    from openphysics.project import ProjectPaths
    backend = wl.WolframScriptBackend(ProjectPaths(tmp_path / "😀"))
    monkeypatch.setattr(backend, "_spawn_kernel", lambda *_: pytest.fail("unreadable payload"))
    assert await backend._spawn_warm_kernel(("stand-in",)) is None
    assert not backend.paths.wolfram_runtime_dir.exists()


@pytest.mark.parametrize("mode", ["auto", "binary", "script"])
@pytest.mark.parametrize("sandboxed", [True, False])
@pytest.mark.asyncio
async def test_paclet_and_private_directory_by_launch_mode(project_paths, monkeypatch, mode, sandboxed):
    backend = wl.WolframScriptBackend(project_paths, wl.MathematicaConfig(
        operating_mode=mode, wolframscript_command=["route"], wolframscript_path="local",
        sandbox_enabled=sandboxed,
    ))
    inline, _ = backend._build_inline_capture_code(
        expression="1", sandboxed=sandboxed, libraries=[], output_form="plain",
    )
    script, _ = backend._build_script_capture_code(
        Path("test.wl"), sandboxed=sandboxed, output_form="plain", script_text="1",
    )
    enabled = sandboxed and mode != "script"
    assert inline.startswith(wl._PACLET_READ_ONLY) == enabled
    assert script.startswith(wl._PACLET_READ_ONLY) == enabled
    observed = []

    async def capture(command, directory):
        observed.append((command[-1], directory))
        if directory is not None:
            assert directory.is_dir()
        raise OSError("stand-in")

    monkeypatch.setattr(backend, "_spawn_kernel", capture)
    key, spawn = backend._pool_launch(("stand-in",), sandboxed)
    assert key[-2:] == (mode, str(sandboxed))
    with pytest.raises(OSError):
        await spawn()
    code, directory = observed[0]
    assert code.startswith(wl._PACLET_READ_ONLY) == enabled
    assert (directory is not None) == (mode != "script")
    assert directory is None or not directory.exists()


def test_startup_sweep_attempts_a_held_leftover_once(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from openphysics.capabilities import _wolfram_runtime as runtime

    held = tmp_path / "k-99999999-100-abcdefgh"
    held.mkdir()
    attempts = []

    def busy(path):
        attempts.append(path)
        raise PermissionError("held")

    monkeypatch.setattr(runtime, "process_at_start_time", lambda *_: SimpleNamespace(status="absent"))
    monkeypatch.setattr(runtime.shutil, "rmtree", busy)
    runtime.sweep(tmp_path)
    assert attempts == [held]


def test_front_end_rewrites_fixed_launcher_spellings_to_the_physical_binary(project_paths):
    backend = wl.WolframScriptBackend(project_paths)
    wrap = backend._sandbox_wrap("Null")
    assert "AbsoluteFileName[$InstallationDirectory]" in wrap
    assert '{"Mathematica", "WolframNB"}' in wrap
    assert "Quiet[AbsoluteFileName[First[#]]] === First[#] &" in wrap
    assert "AbsoluteFileName[#]] === #" in wrap
    assert "(name <> flags) -> (executable <> flags)" in wrap
    assert "MatchQ[{args}, {_String}]" in wrap
    assert 'Lookup[codexFrontEndCommands, StringTrim[First[{args}], " "], $Failed]' in wrap
    assert "MemberQ[Values[codexFrontEndCommands], s]" in wrap
    assert 'If[StringQ[cmd], LinkLaunch[cmd], Throw["LinkLaunch"' in wrap
    assert backend._prescan('LinkLaunch["unused"]', True) == "LinkLaunch"


def test_archive_checks_real_inputs_and_immediate_directory_members(project_paths):
    backend = wl.WolframScriptBackend(project_paths)
    wrap = backend._sandbox_wrap("Null")
    assert wrap.index("Options[CreateArchive];") < wrap.index("Internal`InheritedBlock[")
    assert "codexReadDeniedQ[path]" in wrap
    assert "AbsoluteFileName[FindFile[path]]] =!= real" in wrap
    assert "ExpandFileName[path] =!= real" in wrap
    assert 'FileNames[{"*", ".*"}, real, 1]' in wrap
    assert "!codexWriteDeniedQ[dest]" in wrap
    assert "!codexWriteDeniedQ[ExpandFileName[dest]]" in wrap
    assert backend._sandbox_thrower_binding("ExtractArchive") in wrap


def test_script_checks_tex_before_opening_its_destination(project_paths):
    backend = wl.WolframScriptBackend(project_paths, wl.MathematicaConfig(
        operating_mode="script", wolframscript_command=["route"],
    ))
    rules = backend._sandbox_write_guard_rules("Export")
    assert any("HoldPattern[Export[p_, _, fmt___]]" in r and '"TeXFragment"' in r for r in rules)


def test_temporary_prefix_excludes_the_physical_root(project_paths):
    source = wl.WolframScriptBackend(project_paths)._sandbox_wrap("Null")
    assert "codexTempDeniedQ[$TemporaryDirectory, True]" in source
    assert "codexTempDeniedQ[$TemporaryPrefix, False]" in source
    assert "(allowRoot || Quiet[AbsoluteFileName[a]] =!= r)" in source
