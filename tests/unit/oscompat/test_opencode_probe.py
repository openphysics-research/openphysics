"""The guarded ``opencode`` runner and the database path it answers.

Two callers depend on this module: readiness, for its version and database
rows, and the adapter, which asks ``opencode db path`` once and observes the
file it names. Both inherit the same guards — stdin on ``/dev/null``, the
child's own process group, a bounded wait, and no exception out — so they are
pinned here on the runner itself rather than through either caller.

The processes spawned below are ``/bin/false``, ``/bin/echo``, and a shell
script that sleeps; no ``opencode`` binary is required or looked for.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

from openphysics.providers.opencode import probe
from openphysics.providers.opencode_paths import (
    DATABASE_FROM_BINARY,
    DATABASE_FROM_RULE,
    DATABASE_FROM_RULE_NO_BINARY,
    DATABASE_FROM_RULE_SILENT,
    DATABASE_FROM_RULE_UNUSABLE,
    IN_MEMORY_DB,
)


def _answer(value: str | None, *, returncode: int = 0, timed_out: bool = False):
    """A fake runner that answers every subcommand the same way."""
    calls: list[tuple[tuple[str, ...], str, float]] = []

    def runner(args, *, executable, timeout=probe.PROBE_TIMEOUT_SECONDS):
        calls.append((tuple(args), executable, timeout))
        return probe.ProbeResult(
            args=tuple(args),
            returncode=returncode,
            stdout="" if value is None else f"{value}\n",
            stderr="",
            timed_out=timed_out,
        )

    runner.calls = calls  # type: ignore[attr-defined]
    return runner


# --- the runner -------------------------------------------------------------


def test_every_shell_out_is_guarded(monkeypatch) -> None:
    """A closed stdin, its own process group, a bounded wait, and no exception
    escaping: ``opencode run`` waits forever on an open non-TTY stdin, and the
    same rules protect every other subcommand."""
    captured: dict[str, object] = {}

    class _Hanging:
        pid = 4242
        returncode = None

        def communicate(self, timeout=None):
            captured.setdefault("timeouts", []).append(timeout)  # type: ignore[union-attr]
            if len(captured["timeouts"]) == 1:  # type: ignore[index]
                raise subprocess.TimeoutExpired(["opencode"], timeout or 0)
            return ("", "")

    def _fake_popen(argv, **kwargs):
        captured.update(kwargs)
        captured["argv"] = argv
        return _Hanging()

    killed: list[int] = []
    monkeypatch.setattr(probe.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(probe.os, "getpgid", lambda pid: pid)
    monkeypatch.setattr(probe.os, "killpg", lambda pgid, sig: killed.append(pgid))

    result = probe.run_opencode(["db", "path"], executable="/bin/opencode")
    assert result.timed_out is True
    assert result.ok is False
    assert result.output is None
    assert captured["stdin"] is subprocess.DEVNULL
    assert captured["start_new_session"] is True
    assert captured["timeouts"][0] == probe.PROBE_TIMEOUT_SECONDS  # type: ignore[index]
    assert captured["argv"] == ["/bin/opencode", "db", "path"]
    # The whole group, not the wrapper alone.
    assert killed == [4242]


@pytest.mark.skipif(os.name != "posix", reason="process groups are POSIX")
def test_a_timeout_takes_the_probes_descendants_with_it(tmp_path: Path) -> None:
    """A version-manager shim is a wrapper script: killing the wrapper alone
    leaves what it spawned running with no parent to reap it."""
    pidfile = tmp_path / "grandchild.pid"
    script = tmp_path / "opencode"
    script.write_text(
        f"#!/bin/sh\nsleep 47 &\necho $! > {pidfile}\nsleep 47\n", encoding="utf-8"
    )
    script.chmod(0o755)

    result = probe.run_opencode(["--version"], executable=str(script), timeout=1.0)
    assert result.timed_out is True
    assert result.output is None

    pid = int(pidfile.read_text(encoding="utf-8").strip())
    for _ in range(100):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    os.kill(pid, signal.SIGKILL)
    pytest.fail(f"the probe's grandchild {pid} outlived the timeout")


@pytest.mark.skipif(os.name != "posix", reason="spawns a POSIX binary")
def test_a_non_zero_exit_reports_nothing_rather_than_its_stderr() -> None:
    result = probe.run_opencode(["--version"], executable="/bin/false")
    assert result.returncode == 1
    assert result.ok is False
    assert result.output is None


def test_a_missing_binary_is_an_answerless_result_not_an_exception() -> None:
    """The binary can vanish between the PATH lookup and the spawn, and a
    readiness poll that raised there would take the whole pass down."""
    result = probe.run_opencode(["db", "path"], executable="/nonexistent/opencode")
    assert result.returncode is None
    assert result.timed_out is False
    assert result.output is None


@pytest.mark.skipif(os.name != "posix", reason="spawns a POSIX binary")
def test_a_successful_run_answers_its_stripped_stdout() -> None:
    result = probe.run_opencode(["path"], executable="/bin/echo")
    assert result.ok is True
    assert result.output == "path"


@pytest.mark.skipif(os.name != "posix", reason="spawns a POSIX binary")
def test_a_successful_run_that_printed_nothing_answers_nothing() -> None:
    result = probe.run_opencode(["-n", ""], executable="/bin/echo")
    assert result.ok is True
    assert result.output is None


# --- the database path ------------------------------------------------------


def test_the_database_probe_asks_db_path_under_the_short_bound() -> None:
    runner = _answer("/data/opencode/opencode-local.db")
    reported = probe.probe_database_path(executable="/bin/opencode", runner=runner)
    assert reported == "/data/opencode/opencode-local.db"
    assert runner.calls == [  # type: ignore[attr-defined]
        (("db", "path"), "/bin/opencode", probe.DATABASE_PROBE_TIMEOUT_SECONDS)
    ]


def test_no_binary_means_no_probe_and_no_answer() -> None:
    runner = _answer("/never/asked.db")
    assert probe.probe_database_path(env={"PATH": ""}, runner=runner) is None
    assert runner.calls == []  # type: ignore[attr-defined]


def test_the_reported_path_is_the_one_resolution_carries() -> None:
    """A from-source build opens ``opencode-local.db``; the channel rule would
    have named ``opencode.db`` and observation would read a file OpenCode never
    writes."""
    reported = "/home/r/.local/share/opencode/opencode-local.db"
    paths = probe.resolve_paths(
        executable="/bin/opencode",
        env={"HOME": "/home/r"},
        runner=_answer(reported),
    )
    assert paths.database == Path(reported)
    assert paths.database_source == DATABASE_FROM_BINARY


def test_an_in_memory_answer_leaves_no_file_to_observe() -> None:
    """``opencode db path`` passes ``:memory:`` through verbatim, exactly as the
    ``$OPENCODE_DB`` override does."""
    paths = probe.resolve_paths(
        executable="/bin/opencode",
        env={"HOME": "/home/r"},
        runner=_answer(IN_MEMORY_DB),
    )
    assert paths.database is None
    assert paths.database_source == DATABASE_FROM_BINARY


def test_a_silent_probe_falls_back_to_the_rule_and_says_it_was_silent() -> None:
    """Readiness words its row from the recorded reason, so "nothing asked" and
    "the binary was asked and said nothing" cannot be told apart by inference."""
    paths = probe.resolve_paths(
        executable="/bin/opencode",
        env={"HOME": "/home/r"},
        runner=_answer(None, returncode=1),
    )
    assert paths.database == Path("/home/r/.local/share/opencode/opencode.db")
    assert paths.database_source == DATABASE_FROM_RULE_SILENT


def test_no_binary_to_ask_is_recorded_as_such() -> None:
    runner = _answer("/never/asked.db")
    paths = probe.resolve_paths(env={"HOME": "/home/r", "PATH": ""}, runner=runner)
    assert paths.database == Path("/home/r/.local/share/opencode/opencode.db")
    assert paths.database_source == DATABASE_FROM_RULE_NO_BINARY
    assert runner.calls == []  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "answer",
    [
        "not a path $$$ () {}",
        "opencode-local.db",
        "/",
        "Error: something went wrong",
        "\x1b[31m/data/opencode.db\x1b[0m",
    ],
)
def test_an_answer_that_is_not_a_database_path_is_not_evidence(answer: str) -> None:
    """A zero exit is not evidence: a broken shim, a stale wrapper, or an
    OPENPHYSICS_OPENCODE_PATH pointing at another program can all succeed while
    printing something else. The rule stands, and says why."""
    paths = probe.resolve_paths(
        executable="/bin/opencode", env={"HOME": "/home/r"}, runner=_answer(answer)
    )
    assert paths.database == Path("/home/r/.local/share/opencode/opencode.db")
    assert paths.database_source == DATABASE_FROM_RULE_UNUSABLE


def test_an_answer_printed_after_a_wrapper_s_own_output_still_counts() -> None:
    """The version banner is read the same way: the last non-empty line."""
    paths = probe.resolve_paths(
        executable="/bin/opencode",
        env={"HOME": "/home/r"},
        runner=_answer("nvm: switching\n\n/data/opencode-local.db  "),
    )
    assert paths.database == Path("/data/opencode-local.db")
    assert paths.database_source == DATABASE_FROM_BINARY


def test_a_wrapper_whose_last_line_is_not_a_path_is_not_evidence() -> None:
    paths = probe.resolve_paths(
        executable="/bin/opencode",
        env={"HOME": "/home/r"},
        runner=_answer("/data/opencode.db\nnvm: done"),
    )
    assert paths.database_source == DATABASE_FROM_RULE_UNUSABLE


def test_an_empty_answer_is_silence_not_a_bad_path() -> None:
    paths = probe.resolve_paths(
        executable="/bin/opencode", env={"HOME": "/home/r"}, runner=_answer("   ")
    )
    assert paths.database_source == DATABASE_FROM_RULE_SILENT


def test_a_suppressed_probe_never_runs() -> None:
    """`probe_database=False` is not a failure: nothing asked, and the row must
    not tell the reader the binary was silent."""
    runner = _answer("/never/asked.db")
    paths = probe.resolve_paths(
        probe_database=False,
        executable="/bin/opencode",
        env={"HOME": "/home/r", "OPENCODE_DB": "/scratch/probe.db"},
        runner=runner,
    )
    assert paths.database == Path("/scratch/probe.db")
    assert paths.database_source == DATABASE_FROM_RULE
    assert runner.calls == []  # type: ignore[attr-defined]


# --- the OpenCode 2 database arm -------------------------------------------


def _by_args(answers: dict[tuple[str, ...], str | None]):
    """A fake runner answering each subcommand from ``answers``; anything
    absent answers nothing and exits 1, as OpenCode 1 answers ``debug paths
    db``."""
    calls: list[tuple[str, ...]] = []

    def runner(args, *, executable, timeout=probe.PROBE_TIMEOUT_SECONDS):
        asked = tuple(args)
        calls.append(asked)
        value = answers.get(asked)
        return probe.ProbeResult(
            args=asked,
            returncode=0 if value is not None else 1,
            stdout="" if value is None else f"{value}\n",
            stderr="",
            timed_out=False,
        )

    runner.calls = calls  # type: ignore[attr-defined]
    return runner


def test_the_opencode_2_arm_asks_debug_paths_db() -> None:
    runner = _by_args({probe.DATABASE_PATH_ARGS_V2: "/data/opencode/opencode.db"})
    reported = probe.probe_database_path(
        executable="/bin/opencode", runner=runner, major=2
    )
    assert reported == "/data/opencode/opencode.db"
    assert runner.calls == [probe.DATABASE_PATH_ARGS_V2]  # type: ignore[attr-defined]


def test_the_auto_arm_falls_to_db_path_when_debug_paths_db_does_not_answer() -> None:
    """OpenCode 1 answers ``debug paths db`` with an empty stdout and exit 1."""
    runner = _by_args({probe.DATABASE_PATH_ARGS: "/data/opencode/opencode.db"})
    reported = probe.probe_database_path(
        executable="/bin/opencode", runner=runner, major="auto"
    )
    assert reported == "/data/opencode/opencode.db"
    assert runner.calls == [  # type: ignore[attr-defined]
        probe.DATABASE_PATH_ARGS_V2,
        probe.DATABASE_PATH_ARGS,
    ]


def test_the_auto_arm_stops_at_a_usable_opencode_2_answer() -> None:
    runner = _by_args(
        {
            probe.DATABASE_PATH_ARGS_V2: "/data/opencode/opencode.db",
            probe.DATABASE_PATH_ARGS: "/never/asked.db",
        }
    )
    reported = probe.probe_database_path(
        executable="/bin/opencode", runner=runner, major="auto"
    )
    assert reported == "/data/opencode/opencode.db"
    assert runner.calls == [probe.DATABASE_PATH_ARGS_V2]  # type: ignore[attr-defined]


def test_the_auto_arm_returns_an_unusable_opencode_2_answer_for_grading() -> None:
    """Only OpenCode 1's signature — no stdout at all — falls through; any
    answer is OpenCode 2's and is graded, not replaced."""
    runner = _by_args(
        {
            probe.DATABASE_PATH_ARGS_V2: "Usage: opencode debug paths",
            probe.DATABASE_PATH_ARGS: "/never/asked.db",
        }
    )
    reported = probe.probe_database_path(
        executable="/bin/opencode", runner=runner, major="auto"
    )
    assert reported == "Usage: opencode debug paths"
    assert runner.calls == [probe.DATABASE_PATH_ARGS_V2]  # type: ignore[attr-defined]


def test_the_auto_arm_does_not_fall_through_on_a_timeout() -> None:
    """Only OpenCode 1's exact signature falls through: exit 1, no timeout, no
    stdout. A timeout answers nothing and asks nothing more."""
    calls: list[tuple[str, ...]] = []

    def runner(args, *, executable, timeout=probe.PROBE_TIMEOUT_SECONDS):
        asked = tuple(args)
        calls.append(asked)
        if asked == probe.DATABASE_PATH_ARGS_V2:
            return probe.ProbeResult(
                args=asked, returncode=None, stdout="", stderr="", timed_out=True
            )
        return probe.ProbeResult(
            args=asked, returncode=0, stdout="/never/asked.db\n", stderr="", timed_out=False
        )

    assert (
        probe.probe_database_path(executable="/bin/opencode", runner=runner, major="auto")
        is None
    )
    assert calls == [probe.DATABASE_PATH_ARGS_V2]


@pytest.mark.parametrize("returncode", [0, 2])
def test_the_auto_arm_needs_exit_1_to_fall_through(returncode: int) -> None:
    calls: list[tuple[str, ...]] = []

    def runner(args, *, executable, timeout=probe.PROBE_TIMEOUT_SECONDS):
        calls.append(tuple(args))
        return probe.ProbeResult(
            args=tuple(args), returncode=returncode, stdout="", stderr="", timed_out=False
        )

    probe.probe_database_path(executable="/bin/opencode", runner=runner, major="auto")
    assert calls == [probe.DATABASE_PATH_ARGS_V2]


def test_the_auto_arm_stays_with_an_opencode_2_failure_that_printed_something() -> None:
    calls: list[tuple[str, ...]] = []

    def runner(args, *, executable, timeout=probe.PROBE_TIMEOUT_SECONDS):
        calls.append(tuple(args))
        return probe.ProbeResult(
            args=tuple(args), returncode=1, stdout="error: no data dir\n", stderr="", timed_out=False
        )

    assert (
        probe.probe_database_path(executable="/bin/opencode", runner=runner, major="auto")
        is None
    )
    assert calls == [probe.DATABASE_PATH_ARGS_V2]


# --- the version banner -----------------------------------------------------


@pytest.mark.parametrize(
    ("banner", "expected"),
    [
        ("opencode v2.1.2", (2, 1, 2)),
        ("1.18.26", (1, 18, 26)),
        ("v1.2.3", (1, 2, 3)),
        ("2.0.0-beta", (2, 0, 0)),
        ("wrapper says hi\nopencode v2.1.2", (2, 1, 2)),
        ("0.0.0-main-202601010000", None),
        ("opencode v0.9.0", (0, 9, 0)),
        ("node v22.1.0", None),
        ("opencode version 1.18.26", None),
        ("", None),
    ],
)
def test_probe_version_parses_the_last_line_of_either_majors_banner(
    banner: str, expected: tuple[int, int, int] | None
) -> None:
    runner = _by_args({probe.VERSION_ARGS: banner or None})
    assert probe.probe_version("/bin/opencode", runner) == expected
    assert runner.calls == [probe.VERSION_ARGS]  # type: ignore[attr-defined]


def test_probe_version_runs_under_the_short_bound() -> None:
    runner = _answer("opencode v2.1.2")
    probe.probe_version("/bin/opencode", runner)
    assert runner.calls == [  # type: ignore[attr-defined]
        (probe.VERSION_ARGS, "/bin/opencode", probe.DATABASE_PROBE_TIMEOUT_SECONDS)
    ]


# --- the version memo -------------------------------------------------------


def _executable(tmp_path: Path, name: str = "opencode") -> Path:
    binary = tmp_path / name
    binary.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    binary.chmod(0o755)
    return binary


@pytest.fixture
def cold_memo():
    """The memo with nothing in it — no wildcard seed — for the resolver's own
    tests; the autouse seam restores its seed after each test."""
    probe.reset_version_memo()
    yield
    probe.reset_version_memo()


def test_a_parsed_banner_is_remembered_and_not_asked_again(
    tmp_path: Path, cold_memo
) -> None:
    binary = _executable(tmp_path)
    runner = _by_args({probe.VERSION_ARGS: "opencode v2.1.2"})

    entry = probe.resolve_version(str(binary), runner=runner)
    again = probe.resolve_version(str(binary), runner=runner)

    assert entry.version == (2, 1, 2)
    assert entry.major == 2
    assert entry.verified is True
    assert entry.evidence == probe.EVIDENCE_BANNER
    assert again is entry
    assert runner.calls == [probe.VERSION_ARGS]  # type: ignore[attr-defined]


def test_a_changed_mtime_re_probes(tmp_path: Path, cold_memo) -> None:
    binary = _executable(tmp_path)
    first = _by_args({probe.VERSION_ARGS: "1.18.26"})
    probe.resolve_version(str(binary), runner=first)
    stat = binary.stat()
    os.utime(binary, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))

    second = _by_args({probe.VERSION_ARGS: "opencode v2.1.2"})
    entry = probe.resolve_version(str(binary), runner=second)

    assert entry.version == (2, 1, 2)
    assert second.calls == [probe.VERSION_ARGS]  # type: ignore[attr-defined]


def test_a_failed_re_probe_keeps_the_known_version_and_retries_after_the_window(
    tmp_path: Path, cold_memo, monkeypatch
) -> None:
    binary = _executable(tmp_path)
    now = [1000.0]
    monkeypatch.setattr(probe, "_clock", lambda: now[0])
    probe.resolve_version(str(binary), runner=_by_args({probe.VERSION_ARGS: "1.18.26"}))
    stat = binary.stat()
    os.utime(binary, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))

    failing = _by_args({})
    entry = probe.resolve_version(str(binary), runner=failing)
    assert entry.version == (1, 18, 26)
    assert entry.major == 1
    assert entry.kept is True
    assert entry.mtime_ns == binary.stat().st_mtime_ns

    # Inside the window the kept version answers without a probe.
    now[0] += probe.PROBE_RETRY_SECONDS - 1
    assert probe.resolve_version(str(binary), runner=failing) is entry
    assert failing.calls == [probe.VERSION_ARGS]  # type: ignore[attr-defined]

    # After it a failure keeps the version again, and the window restarts.
    now[0] += 2
    again = probe.resolve_version(str(binary), runner=failing)
    assert (again.version, again.kept) == ((1, 18, 26), True)
    assert failing.calls == [probe.VERSION_ARGS, probe.VERSION_ARGS]  # type: ignore[attr-defined]

    # And a success refreshes it.
    now[0] += probe.PROBE_RETRY_SECONDS + 1
    answering = _by_args({probe.VERSION_ARGS: "opencode v2.1.2"})
    fresh = probe.resolve_version(str(binary), runner=answering)
    assert (fresh.version, fresh.kept, fresh.verified) == ((2, 1, 2), False, True)
    assert probe.resolve_version(str(binary), runner=answering) is fresh
    assert answering.calls == [probe.VERSION_ARGS]  # type: ignore[attr-defined]


def test_a_failed_first_probe_is_retried_only_after_the_retry_window(
    tmp_path: Path, cold_memo, monkeypatch
) -> None:
    binary = _executable(tmp_path)
    now = [1000.0]
    monkeypatch.setattr(probe, "_clock", lambda: now[0])
    failing = _by_args({})

    entry = probe.resolve_version(str(binary), runner=failing)
    assert entry.version is None
    assert entry.verified is False
    # OPENCODE_DB is :memory: under the test seam: no evidence either way.
    assert entry.evidence == probe.EVIDENCE_DEFAULT
    assert entry.major == probe.DEFAULT_MAJOR

    now[0] += probe.PROBE_RETRY_SECONDS - 1
    probe.resolve_version(str(binary), runner=failing)
    assert failing.calls == [probe.VERSION_ARGS]  # type: ignore[attr-defined]

    now[0] += 2
    answering = _by_args({probe.VERSION_ARGS: "1.18.26"})
    assert probe.resolve_version(str(binary), runner=answering).version == (1, 18, 26)
    assert answering.calls == [probe.VERSION_ARGS]  # type: ignore[attr-defined]


def test_an_executable_that_cannot_be_stat_ed_is_still_probed(cold_memo) -> None:
    runner = _by_args({probe.VERSION_ARGS: "1.18.26"})
    entry = probe.resolve_version("/nowhere/opencode", runner=runner)
    assert entry.mtime_ns is None
    assert entry.version == (1, 18, 26)
    assert runner.calls == [probe.VERSION_ARGS]  # type: ignore[attr-defined]


def _session_database(path: Path, *tables: str) -> Path:
    import sqlite3

    connection = sqlite3.connect(path)
    for table in tables:
        connection.execute(f"CREATE TABLE {table} (id TEXT)")
    connection.commit()
    connection.close()
    return path


@pytest.mark.parametrize(
    ("tables", "expected"),
    [
        (("session", "session_v2"), (2, probe.EVIDENCE_DATABASE)),
        (("session_v2",), (2, probe.EVIDENCE_DATABASE)),
        (("session",), (1, probe.EVIDENCE_DATABASE)),
        ((), (probe.DEFAULT_MAJOR, probe.EVIDENCE_DEFAULT)),
    ],
)
def test_the_evidence_ladder_reads_the_session_tables(
    tmp_path: Path, tables: tuple[str, ...], expected: tuple[int, str]
) -> None:
    database = _session_database(tmp_path / "opencode.db", *tables)
    env = {"HOME": str(tmp_path), "OPENCODE_DB": str(database)}
    assert probe.ladder_verdict(env=env) == expected


def test_an_in_memory_database_or_none_is_no_evidence(tmp_path: Path) -> None:
    assert probe.ladder_verdict(
        env={"HOME": str(tmp_path), "OPENCODE_DB": ":memory:"}
    ) == (probe.DEFAULT_MAJOR, probe.EVIDENCE_DEFAULT)
    assert probe.ladder_verdict(
        env={"HOME": str(tmp_path), "OPENCODE_DB": str(tmp_path / "absent.db")}
    ) == (probe.DEFAULT_MAJOR, probe.EVIDENCE_DEFAULT)


def test_the_ladder_decides_an_unparseable_banner_in_both_directions(
    tmp_path: Path, cold_memo, monkeypatch
) -> None:
    for tables, major in ((("session",), 1), (("session", "session_v2"), 2)):
        probe.reset_version_memo()
        database = _session_database(tmp_path / f"db-{major}.db", *tables)
        monkeypatch.setenv("OPENCODE_DB", str(database))
        binary = _executable(tmp_path, f"opencode-{major}")
        entry = probe.resolve_version(
            str(binary), runner=_by_args({probe.VERSION_ARGS: "not a banner"})
        )
        assert (entry.major, entry.evidence, entry.version) == (
            major,
            probe.EVIDENCE_DATABASE,
            None,
        )


def test_no_executable_stores_the_ladder_verdict_under_the_empty_path(
    cold_memo,
) -> None:
    runner = _by_args({probe.VERSION_ARGS: "opencode v2.1.2"})
    entry = probe.resolve_version(runner=runner)
    assert runner.calls == []  # type: ignore[attr-defined]
    assert entry.evidence == probe.EVIDENCE_DEFAULT
    assert probe.installed_entry() is entry
    assert probe.installed_major() == 2


def test_a_cold_memo_reads_as_the_default_major(cold_memo) -> None:
    entry = probe.installed_entry()
    assert entry.evidence == probe.EVIDENCE_DEFAULT
    assert entry.version is None
    assert probe.installed_major() == probe.DEFAULT_MAJOR


@pytest.mark.parametrize(
    ("version", "implementation"),
    [((0, 9, 0), 1), ((1, 18, 26), 1), ((2, 1, 2), 2), ((3, 0, 0), 2)],
)
def test_the_installed_major_is_the_implementation_major(
    cold_memo, version: tuple[int, int, int], implementation: int
) -> None:
    probe.seed_version_memo(None, version)
    assert probe.installed_entry().major == version[0]
    assert probe.installed_major() == implementation


def test_the_wildcard_seed_answers_any_executable_without_its_own_entry(
    tmp_path: Path, cold_memo, monkeypatch
) -> None:
    probe.seed_version_memo(None, (1, 18, 26))
    binary = _executable(tmp_path)
    monkeypatch.setenv("OPENPHYSICS_OPENCODE_PATH", str(binary))
    runner = _by_args({probe.VERSION_ARGS: "opencode v2.1.2"})

    assert probe.resolve_version(runner=runner).version == (1, 18, 26)
    assert runner.calls == []  # type: ignore[attr-defined]

    probe.seed_version_memo(binary, (2, 1, 2))
    assert probe.installed_major() == 2
    assert probe.resolve_version(runner=runner).version == (2, 1, 2)
    assert runner.calls == []  # type: ignore[attr-defined]


def test_a_test_entry_is_never_re_evaluated(
    tmp_path: Path, cold_memo, monkeypatch
) -> None:
    binary = _executable(tmp_path)
    monkeypatch.setattr(probe, "_clock", lambda: 10_000_000.0)
    probe.seed_version_memo(binary, None, major=1)
    runner = _by_args({probe.VERSION_ARGS: "opencode v2.1.2"})
    entry = probe.resolve_version(str(binary), runner=runner)
    assert (entry.major, entry.evidence) == (1, probe.EVIDENCE_TEST)
    assert runner.calls == []  # type: ignore[attr-defined]


def test_record_version_stores_a_parsed_banner_and_nothing_else(
    tmp_path: Path, cold_memo
) -> None:
    binary = _executable(tmp_path)
    probe.record_version(str(binary), "not a banner")
    assert str(binary) not in probe._memo

    probe.record_version(str(binary), "opencode v2.1.2")
    entry = probe._memo[str(binary)]
    assert (entry.version, entry.evidence, entry.verified) == (
        (2, 1, 2),
        probe.EVIDENCE_BANNER,
        True,
    )


def test_record_version_never_overwrites_a_test_entry(tmp_path: Path, cold_memo) -> None:
    binary = _executable(tmp_path)
    probe.seed_version_memo(binary, (1, 18, 26))
    probe.record_version(str(binary), "opencode v2.1.2")
    assert probe._memo[str(binary)].version == (1, 18, 26)


def test_a_cold_resolve_waits_for_the_probe_in_flight(tmp_path: Path, cold_memo) -> None:
    """Single-flight: a second caller of the same executable waits for the
    probe already running rather than spawning another."""
    import threading

    binary = _executable(tmp_path)
    release = threading.Event()
    started = threading.Event()
    calls: list[tuple[str, ...]] = []

    def slow(args, *, executable, timeout=probe.PROBE_TIMEOUT_SECONDS):
        calls.append(tuple(args))
        started.set()
        release.wait(5)
        return probe.ProbeResult(
            args=tuple(args), returncode=0, stdout="1.18.26\n", stderr="", timed_out=False
        )

    results: list[probe.VersionEntry] = []
    first = threading.Thread(
        target=lambda: results.append(probe.resolve_version(str(binary), runner=slow))
    )
    first.start()
    assert started.wait(5)
    second = threading.Thread(
        target=lambda: results.append(probe.resolve_version(str(binary), runner=slow))
    )
    second.start()
    release.set()
    first.join(5)
    second.join(5)

    assert calls == [probe.VERSION_ARGS]
    assert [entry.version for entry in results] == [(1, 18, 26), (1, 18, 26)]


def test_the_snapshot_stamp_is_no_verdict(tmp_path: Path, cold_memo, monkeypatch) -> None:
    """A snapshot build's ``0.0.0`` stamp says nothing about which
    implementation it is: the ladder decides, unverified."""
    import sqlite3

    database = tmp_path / "opencode.db"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE session (id TEXT)")
    connection.commit()
    connection.close()
    monkeypatch.setenv("OPENCODE_DB", str(database))
    binary = _executable(tmp_path)
    runner = _by_args({probe.VERSION_ARGS: "0.0.0-main-202601010000"})
    entry = probe.resolve_version(str(binary), runner=runner)
    assert (entry.version, entry.major, entry.verified, entry.evidence) == (
        None,
        1,
        False,
        probe.EVIDENCE_DATABASE,
    )
    probe.record_version(str(binary), "0.0.0-main-202601010000")
    assert probe._memo[str(binary)].evidence == probe.EVIDENCE_DATABASE


# --- containment --------------------------------------------------------------


@pytest.mark.skipif(os.name != "posix", reason="spawns a POSIX binary")
def test_undecodable_output_is_decoded_not_raised() -> None:
    """A wrong program, or a wrapper, can print bytes the locale cannot decode;
    they come back escaped, and a path carrying one round-trips."""
    result = probe.run_opencode(["/tmp/\\377abc"], executable="/usr/bin/printf")
    assert result.ok is True
    assert result.stdout.endswith("abc")
    assert os.fsencode(result.stdout) == b"/tmp/\xffabc"


def test_a_communicate_error_is_a_failed_result(monkeypatch) -> None:
    class _Failing:
        pid = 4242
        returncode = None

        def communicate(self, timeout=None):
            if timeout == probe.PROBE_TIMEOUT_SECONDS and not getattr(self, "_once", False):
                self._once = True
                raise ValueError("undecodable")
            return ("", "")

    monkeypatch.setattr(probe.subprocess, "Popen", lambda argv, **kwargs: _Failing())
    monkeypatch.setattr(probe.os, "getpgid", lambda pid: pid)
    monkeypatch.setattr(probe.os, "killpg", lambda pgid, sig: None)
    result = probe.run_opencode(["--version"], executable="/bin/opencode")
    assert (result.returncode, result.ok, result.output) == (None, False, None)


@pytest.mark.parametrize(
    "error",
    [
        PermissionError(13, "Permission denied"),
        RuntimeError("the lookup failed"),
        ValueError("embedded null byte"),
    ],
)
def test_a_lookup_that_raises_finds_no_executable(
    cold_memo, monkeypatch, error: Exception
) -> None:
    def raising_lookup(**_kwargs):
        raise error

    monkeypatch.setattr(probe, "find_opencode_executable", raising_lookup)
    assert probe.installed_major() == probe.DEFAULT_MAJOR
    assert probe.installed_entry().evidence == probe.EVIDENCE_DEFAULT
    assert probe.resolve_version().evidence == probe.EVIDENCE_DEFAULT
    assert probe.probe_database_path() is None


# --- a binary that stops being found ----------------------------------------


def test_a_verified_verdict_survives_the_binary_going_missing(
    tmp_path: Path, cold_memo, monkeypatch
) -> None:
    binary = _executable(tmp_path)
    monkeypatch.setenv("OPENPHYSICS_OPENCODE_PATH", str(binary))
    probe.record_version(str(binary), "1.18.26")
    assert probe.installed_major() == 1

    monkeypatch.setenv("OPENPHYSICS_OPENCODE_PATH", str(tmp_path / "gone"))
    # The no-executable resolution stores the ladder's default under the empty
    # key; the banner-verified entry still answers ahead of it.
    probe.resolve_version()
    assert probe.installed_major() == 1
    assert probe.installed_entry().version == (1, 18, 26)

    monkeypatch.setenv("OPENPHYSICS_OPENCODE_PATH", str(binary))
    assert probe.installed_major() == 1


def test_the_found_executable_s_own_entry_wins_over_a_vanished_one(
    tmp_path: Path, cold_memo, monkeypatch
) -> None:
    old = _executable(tmp_path, "old-opencode")
    new = _executable(tmp_path, "new-opencode")
    probe.record_version(str(old), "1.18.26")
    monkeypatch.setenv("OPENPHYSICS_OPENCODE_PATH", str(new))
    assert probe.installed_major() == 1
    probe.record_version(str(new), "opencode v2.1.2")
    assert probe.installed_major() == 2


def test_the_newest_verified_verdict_answers_when_none_is_found(
    tmp_path: Path, cold_memo, monkeypatch
) -> None:
    now = [10.0]
    monkeypatch.setattr(probe, "_clock", lambda: now[0])
    first = _executable(tmp_path, "first")
    second = _executable(tmp_path, "second")
    probe.record_version(str(first), "opencode v2.1.2")
    now[0] += 1
    probe.record_version(str(second), "1.18.26")
    assert probe.installed_major() == 1


def test_a_banner_that_is_not_a_version_yields_the_kept_verdict_to_the_ladder(
    tmp_path: Path, cold_memo, monkeypatch
) -> None:
    """Only silence keeps a version: a binary at the same path that answers with
    something else has changed, and the ladder decides for it."""
    now = [1000.0]
    monkeypatch.setattr(probe, "_clock", lambda: now[0])
    binary = _executable(tmp_path)
    probe.resolve_version(str(binary), runner=_by_args({probe.VERSION_ARGS: "1.18.26"}))
    stat = binary.stat()
    os.utime(binary, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))

    entry = probe.resolve_version(
        str(binary), runner=_by_args({probe.VERSION_ARGS: "OpenCode v2.2.0 (build abc)"})
    )
    assert (entry.version, entry.verified, entry.kept) == (None, False, False)
    assert (entry.major, entry.evidence) == (probe.DEFAULT_MAJOR, probe.EVIDENCE_DEFAULT)


def test_the_stamp_is_not_silence_either(tmp_path: Path, cold_memo) -> None:
    binary = _executable(tmp_path)
    probe.resolve_version(str(binary), runner=_by_args({probe.VERSION_ARGS: "1.18.26"}))
    stat = binary.stat()
    os.utime(binary, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    entry = probe.resolve_version(
        str(binary), runner=_by_args({probe.VERSION_ARGS: "0.0.0-main-202601010000"})
    )
    assert (entry.version, entry.evidence) == (None, probe.EVIDENCE_DEFAULT)


def test_a_database_verdict_survives_the_binary_going_missing(
    tmp_path: Path, cold_memo, monkeypatch
) -> None:
    """An install whose banner never parses but whose database says OpenCode 1
    keeps that verdict when the binary is no longer found, ahead of the
    no-executable default."""
    import sqlite3

    database = tmp_path / "opencode.db"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE session (id TEXT)")
    connection.commit()
    connection.close()
    monkeypatch.setenv("OPENCODE_DB", str(database))
    binary = _executable(tmp_path)
    monkeypatch.setenv("OPENPHYSICS_OPENCODE_PATH", str(binary))
    entry = probe.resolve_version(runner=_by_args({probe.VERSION_ARGS: "garbage"}))
    assert (entry.major, entry.evidence) == (1, probe.EVIDENCE_DATABASE)

    monkeypatch.setenv("OPENCODE_DB", ":memory:")
    monkeypatch.setenv("OPENPHYSICS_OPENCODE_PATH", str(tmp_path / "gone"))
    probe.resolve_version()
    assert probe.installed_major() == 1
    assert probe.installed_entry().evidence == probe.EVIDENCE_DATABASE


def test_a_banner_verdict_outranks_a_newer_database_verdict(
    tmp_path: Path, cold_memo, monkeypatch
) -> None:
    now = [10.0]
    monkeypatch.setattr(probe, "_clock", lambda: now[0])
    first = _executable(tmp_path, "first")
    probe.record_version(str(first), "opencode v2.1.2")
    now[0] += 1
    probe.seed_version_memo(_executable(tmp_path, "second"), None, evidence=probe.EVIDENCE_DATABASE, major=1)
    assert probe.installed_major() == 2


def test_the_installed_resolution_agrees_with_the_memo_s_reader(
    tmp_path: Path, cold_memo, monkeypatch
) -> None:
    """With a verified verdict held and the binary gone, the resolution and
    :func:`installed_entry` give one answer, so the adapter's major is the
    accessor's."""
    from openphysics.providers.opencode import OpenCodeAdapter

    binary = _executable(tmp_path)
    probe.record_version(str(binary), "1.18.26")
    monkeypatch.setenv("OPENPHYSICS_OPENCODE_PATH", str(tmp_path / "gone"))

    assert probe.resolve_version() is probe.installed_entry()
    assert probe.resolve_version().version == (1, 18, 26)
    adapter = OpenCodeAdapter()
    assert adapter.resolve_harness_version() == probe.installed_major() == 1


def test_a_defect_inside_the_memo_reader_is_logged_once(cold_memo, monkeypatch, caplog) -> None:
    def broken(env=None):
        raise TypeError("a defect")

    monkeypatch.setattr(probe, "_find_executable", broken)
    monkeypatch.setattr(probe, "_entry_failure_logged", False)
    with caplog.at_level("WARNING", logger=probe.__name__):
        assert probe.installed_entry().evidence == probe.EVIDENCE_DEFAULT
        assert probe.installed_entry().evidence == probe.EVIDENCE_DEFAULT
    assert len([r for r in caplog.records if r.name == probe.__name__]) == 1


def test_the_override_variable_is_the_one_the_lookup_reads(tmp_path: Path) -> None:
    """``probe.EXECUTABLE_OVERRIDE_VAR`` names the variable
    ``find_opencode_executable`` reads, so the rows that name it name the one
    the lookup obeys."""
    from openphysics.providers.opencode import probe as probe_module
    from openphysics.providers.opencode_paths import find_opencode_executable

    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    env = {probe_module.EXECUTABLE_OVERRIDE_VAR: str(binary), "PATH": ""}
    assert find_opencode_executable(env=env) == str(binary)
    assert probe_module.executable_override(env) == str(binary)
    assert probe_module.executable_override({probe_module.EXECUTABLE_OVERRIDE_VAR: ""}) is None
