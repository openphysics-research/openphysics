"""Run the packaged OpenCode shim under Node and assert its runtime behaviour.

`test_opencode_shim.py` reads the shim as text — it can pin the tool lists and
the hook names, and it cannot execute a line. Three defects show only in
execution: a v2-shaped SDK call that resolves against a literal
`/session/{id}` instead of throwing, a missing `error` listener on a spawned
child's stdin whose EPIPE escapes as an uncaught exception and kills the host
process, and a warning written to the plugin process's stderr, which OpenCode 1
draws into its terminal interface, where it belongs in OpenCode's own log.
`opencode_shim_runtime.mjs` exercises all three against the real file.

Node ≥ 22.18 strips TypeScript types on import, so the shipped `.ts` is what
runs; no build step and no `node_modules`. OpenCode itself runs it under Bun,
which is not installed on the machines this repo is developed on — both
behaviours under test are core `child_process` / `EventEmitter` semantics the
two runtimes share, and the live smoke
(`tools/opencode-probe/g13_shim_live.sh`) is what exercises the file under Bun.

Each harness run gets the test's own `tmp_path` as its `TMPDIR`, so the
directory the harness makes lives and dies with the test's.

Skips cleanly where `node` is absent or too old to strip types.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

HARNESS = Path(__file__).with_name("opencode_shim_runtime.mjs")

#: Type stripping is unflagged from 22.18; before that the import of a `.ts`
#: file fails outright rather than reporting a shim defect.
_MIN_NODE = (22, 18)

#: How long the mutants' harnesses, started at once (`_run_all`), have to
#: finish.
_MUTANT_DEADLINE_SECONDS = 300

#: A substring of each check label the mutants are read against, each one
#: that label's alone. The two dead-child checks both say "uncaught error".
DEAD_CHILD = "a 4 MiB envelope to a child that never reads stdin"
FILE_TOOL_DEAD_CHILD = "log_write's few-hundred-byte envelope"
STIMULUS = "the stimulus holds"
V1_SDK_SHAPE = "parentOf calls the v1 SDK shape"
RESUMED_CHILD = "a resumed child's idle routes to subagent_stop"
LOOKUP_RETRIED = "an unresolved parent lookup is retried"
LOGGED_HOOK = "a hook whose module cannot run logs one warn entry"
LOGGED_NO_INTERPRETER = "a plugin entry with no interpreter logs its warning"
LOGGED_SKIPPED_REMINDER = "a chat.message hook that carries no message id logs the skipped reminder"
EVERY_HOOK = "every hook whose module cannot run logs one warn entry per spawn"
SPAWN_REFUSED = "a hook whose interpreter cannot be spawned"
TIMED_OUT = "a hook whose module outlives the timeout"
NON_ZERO_EXIT = "a hook whose module exits non-zero with text on stderr"
NON_JSON = "a hook whose module writes non-JSON stdout"
STDIN_WRITE = "a hook whose envelope cannot be written"
CATCHES = "every hook body that throws logs its failure"
REPORTER_THROWS = "runHook given a reporting function that throws"
DEBUG_RUN = "in a process started with OPENPHYSICS_HOOK_DEBUG=1"
PREFIXED = "every message the plugin logs begins with"

#: The hook modules `plugin.ts` runs, one `runHook` call each.
_PLUGIN_MODULES = (
    "pre_call",
    "main_identity",
    "turn_start",
    "session_read_reminder",
    "turn_end",
    "subagent_stop",
    "log_write",
)

_FAILED_LINE = re.compile(r"^  \[FAIL\] (.*)$", re.MULTILINE)

#: What the harness prints between a check's label and its detail.
_DETAIL_SEPARATOR = " — "


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed; the shim's runtime checks need it")
    result = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=60)
    match = re.match(r"v(\d+)\.(\d+)", result.stdout.strip())
    if match is None or (int(match.group(1)), int(match.group(2))) < _MIN_NODE:
        pytest.skip(
            f"node {result.stdout.strip()} cannot strip TypeScript types; "
            f"the shim's runtime checks need >= v{_MIN_NODE[0]}.{_MIN_NODE[1]}"
        )
    return node


def _run(node: str, tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [node, str(HARNESS), *args],
        capture_output=True,
        encoding="utf-8",
        timeout=300,
        env={**os.environ, "TMPDIR": str(tmp_path)},
    )


def _kill(process: subprocess.Popen[str]) -> None:
    """Kill a harness not yet reaped, with its hook children.

    Each harness leads a process group of its own (`_run_all`), and the group
    is killed where the platform has process groups. Where it has none, or
    the harness leads no group, the harness alone is killed, and a hook child
    still running ends by itself.
    """
    if hasattr(os, "killpg"):
        try:
            os.killpg(process.pid, signal.SIGKILL)
            return
        except ProcessLookupError:
            pass
    process.kill()


def _run_all(
    commands: list[tuple[str, list[str]]], env: dict[str, str], deadline_seconds: float
) -> dict[str, tuple[int | None, str, str]]:
    """Start every command at once; each one's exit status, stdout and stderr,
    by name.

    The outputs are collected in order under one deadline, counted from the
    last start. Past it the wait raises before it reads, so a harness that has
    exited is collected then too; one still running is killed and its status
    is `None`. Every harness is collected, or killed and collected, before this
    returns or raises.
    """
    running: list[tuple[str, subprocess.Popen[str]]] = []
    outcomes: dict[str, tuple[int | None, str, str]] = {}
    try:
        for name, command in commands:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                encoding="utf-8",
                env=env,
                start_new_session=True,
            )
            running.append((name, process))
        deadline = time.monotonic() + deadline_seconds
        for name, process in running:
            try:
                stdout, stderr = process.communicate(timeout=max(deadline - time.monotonic(), 0))
            except subprocess.TimeoutExpired:
                if process.poll() is None:
                    _kill(process)
                    stdout, stderr = process.communicate()
                    outcomes[name] = (None, stdout, stderr)
                    continue
                stdout, stderr = process.communicate()
            outcomes[name] = (process.returncode, stdout, stderr)
    finally:
        for _, process in running:
            if process.returncode is None:
                _kill(process)
                process.communicate()
    return outcomes


def _verdict(stdout: str, *, required: tuple[str, ...], allowed: tuple[str, ...]) -> str | None:
    """What is wrong with a mutant run's output, or `None` when it was caught.

    Caught means every check in `required` has a `[FAIL]` line and every
    `[FAIL]` line is a check in `allowed`. Each entry is a substring of one
    check's label, matched against a line's label and not the detail after
    it; a `[PASS]` line carrying it does not count.
    """
    failed = [line.partition(_DETAIL_SEPARATOR)[0] for line in _FAILED_LINE.findall(stdout)]
    missing = [label for label in required if not any(label in check for check in failed)]
    stray = [check for check in failed if not any(label in check for label in allowed)]
    problems = []
    if missing:
        problems.append(f"no [FAIL] line for {missing!r}")
    if stray:
        problems.append(f"failed checks outside {allowed!r}: {stray!r}")
    return "; ".join(problems) or None


_END_LINE = re.compile(r"^FAILED:.*$", re.MULTILINE)
_SUMMARY = re.compile(rf"FAILED: (\d+){re.escape(_DETAIL_SEPARATOR)}")
_UNCAUGHT_LINE = re.compile(r"^UNCAUGHT ", re.MULTILINE)


def _mutant_problem(
    returncode: int,
    stdout: str,
    *,
    required: tuple[str, ...],
    allowed: tuple[str, ...],
    reads_uncaught: bool = False,
) -> str | None:
    """What is wrong with a mutant's harness run, or `None` when it was caught.

    Caught means the harness exited 1; the run reached its summary, the one
    `FAILED: <n> — <labels>` line with `n` the number of `[FAIL]` lines (any
    other `FAILED:` line ends a run that stopped before its end); it printed
    no `UNCAUGHT` line unless `reads_uncaught`, the mutant's expected checks
    being the ones that read the uncaught record; and `_verdict` finds
    nothing wrong with its output.
    """
    if returncode != 1:
        return f"its harness exited {returncode}, not 1"
    ends = _END_LINE.findall(stdout)
    summary = _SUMMARY.match(ends[0]) if len(ends) == 1 else None
    if summary is None or int(summary[1]) != len(_FAILED_LINE.findall(stdout)):
        return f"its harness did not reach its summary: {ends!r}"
    if not reads_uncaught and _UNCAUGHT_LINE.search(stdout):
        return "its harness recorded an uncaught error that its expected checks do not read"
    return _verdict(stdout, required=required, allowed=allowed)


def test_the_shim_behaves_under_a_real_runtime(tmp_path: Path) -> None:
    node = _node()
    result = _run(node, tmp_path)
    assert result.returncode == 0, (
        "the OpenCode shim's runtime checks failed:\n"
        f"{result.stdout}\n--- stderr ---\n{result.stderr}"
    )
    assert "all shim runtime checks passed" in result.stdout


def _output(*lines: tuple[str, ...]) -> str:
    """Harness output: one `(status, label)` or `(status, label, detail)` per check."""
    return "".join(
        f"  [{status}] {label} — {detail[0] if detail else 'detail'}\n"
        for status, label, *detail in lines
    )


_LISTENER = {"required": (DEAD_CHILD,), "allowed": (DEAD_CHILD, FILE_TOOL_DEAD_CHILD)}
_SDK = (V1_SDK_SHAPE, RESUMED_CHILD, LOOKUP_RETRIED)
_SDK_SHAPE = {"required": _SDK, "allowed": _SDK}
#: The checks that drive `runHook`'s failures other than a module that
#: cannot run, each through `log_write`.
_REPORTED = (SPAWN_REFUSED, TIMED_OUT, NON_ZERO_EXIT, NON_JSON, STDIN_WRITE)
_LOGGED = (LOGGED_HOOK, LOGGED_NO_INTERPRETER, LOGGED_SKIPPED_REMINDER, EVERY_HOOK, *_REPORTED, CATCHES)
_STDERR = {"required": _LOGGED, "allowed": _LOGGED}


def _only(*labels: str) -> dict[str, tuple[str, ...]]:
    return {"required": labels, "allowed": labels}


def test_the_verdict_reads_the_failed_checks_only() -> None:
    """The mutant test's verdict on canned output: the required check must
    fail, and nothing outside the allowed set may."""
    assert _verdict(_output(("FAIL", FILE_TOOL_DEAD_CHILD)), **_LISTENER) is not None
    assert _verdict(_output(("PASS", DEAD_CHILD), ("PASS", FILE_TOOL_DEAD_CHILD)), **_LISTENER) is not None
    assert _verdict(_output(("FAIL", DEAD_CHILD), ("FAIL", STIMULUS)), **_LISTENER) is not None
    assert _verdict(_output(("FAIL", DEAD_CHILD)), **_LISTENER) is None
    assert _verdict(_output(("FAIL", DEAD_CHILD), ("PASS", STIMULUS)), **_LISTENER) is None
    assert _verdict(_output(("FAIL", DEAD_CHILD), ("FAIL", FILE_TOOL_DEAD_CHILD)), **_LISTENER) is None
    # A substring in a failing line's detail is not that line's label.
    assert (
        _verdict(_output(("FAIL", DEAD_CHILD), ("FAIL", STIMULUS, f"saw: {DEAD_CHILD}")), **_LISTENER)
        is not None
    )
    assert (
        _verdict(_output(("FAIL", FILE_TOOL_DEAD_CHILD, f"after: {DEAD_CHILD}")), **_LISTENER)
        is not None
    )
    # A check with no detail prints no separator; no output is no failure.
    assert _verdict(f"  [FAIL] {DEAD_CHILD}\n", **_LISTENER) is None
    assert _verdict("", **_LISTENER) is not None

    assert _verdict(_output(("FAIL", V1_SDK_SHAPE), ("FAIL", RESUMED_CHILD)), **_SDK_SHAPE) is not None
    assert (
        _verdict(_output(*(("FAIL", label) for label in (*_SDK, DEAD_CHILD))), **_SDK_SHAPE)
        is not None
    )
    assert _verdict(_output(*(("FAIL", label) for label in _SDK)), **_SDK_SHAPE) is None


def _summarized(output: str, *, count: int | None = None) -> str:
    """`output` followed by the summary a run reaching its end prints; `count`
    replaces the number of failed checks it names."""
    labels = [line.partition(_DETAIL_SEPARATOR)[0] for line in _FAILED_LINE.findall(output)]
    n = len(labels) if count is None else count
    return f"{output}\nFAILED: {n}{_DETAIL_SEPARATOR}{'; '.join(labels)}\n"


def test_a_mutant_is_caught_only_when_its_harness_exits_1() -> None:
    caught = _summarized(_output(("FAIL", DEAD_CHILD)))
    assert _mutant_problem(1, caught, **_LISTENER) is None
    for returncode in (0, 2, 13, -9):
        assert _mutant_problem(returncode, caught, **_LISTENER) == (
            f"its harness exited {returncode}, not 1"
        )
    assert _mutant_problem(1, _summarized(_output(("FAIL", FILE_TOOL_DEAD_CHILD))), **_LISTENER) is not None


def test_a_mutant_is_caught_only_when_its_run_reached_its_summary() -> None:
    """A run that stopped before its end, after its expected `[FAIL]` lines,
    never ran the checks after the stop; an `UNCAUGHT` line counts only for a
    mutant whose expected checks read the uncaught record."""
    failed = _output(("FAIL", DEAD_CHILD))
    uncaught = "UNCAUGHT (1): Error: write EPIPE\n"
    for stopped in (
        failed,
        failed + "FAILED: the harness stopped before its end: TypeError: x\n",
        failed + "FAILED: cannot import /plugin.ts: SyntaxError\n",
        _summarized(failed) + "FAILED: the harness stopped before its end, with no error recorded\n",
    ):
        assert "did not reach its summary" in (_mutant_problem(1, stopped, **_LISTENER) or "")
    assert "did not reach its summary" in (_mutant_problem(1, _summarized(failed, count=2), **_LISTENER) or "")
    assert "uncaught" in (_mutant_problem(1, _summarized(failed + uncaught), **_LISTENER) or "")
    assert _mutant_problem(1, _summarized(failed + uncaught), **_LISTENER, reads_uncaught=True) is None
    assert _mutant_problem(1, _summarized(failed), **_LISTENER) is None


def test_the_separator_is_the_harness_s_own() -> None:
    """The cut at `_DETAIL_SEPARATOR` reads the harness's lines only while the
    harness puts the same separator between a label and its detail."""
    declared = re.findall(r'^const DETAIL_SEPARATOR = "(.*)"$', HARNESS.read_text(encoding="utf-8"), re.M)
    assert declared == [_DETAIL_SEPARATOR]


def test_a_harness_that_cannot_reach_its_end_says_so(tmp_path: Path) -> None:
    """A plugin that cannot be imported, and one without the export: one
    `FAILED:` line naming why, and exit status 1."""
    node = _node()
    no_export = tmp_path / "no-export" / "plugin.ts"
    no_export.parent.mkdir()
    no_export.write_text("export const somethingElse = 1\n", encoding="utf-8")
    for plugin, reason in (
        (tmp_path / "missing" / "plugin.ts", "cannot import"),
        (no_export, "exports no OpenPhysicsPlugin function"),
    ):
        result = _run(node, tmp_path, str(plugin))
        ends = _END_LINE.findall(result.stdout)
        assert result.returncode == 1 and len(ends) == 1 and reason in ends[0], result.stdout


def test_a_harness_whose_own_code_throws_says_it_stopped(tmp_path: Path) -> None:
    """A copy of the harness that throws in its own code after its first
    checks: exit status 1 and one `FAILED:` line saying the run stopped."""
    node = _node()
    from openphysics.providers.opencode.hooks_settings import packaged_shim_path

    marker = "// --- 2. an unresolved lookup is not cached"
    source = HARNESS.read_text(encoding="utf-8")
    assert source.count(marker) == 1
    copy = tmp_path / "throws.mjs"
    copy.write_text(source.replace(marker, 'throw new Error("the harness body threw")\n' + marker), encoding="utf-8")
    result = subprocess.run(
        [node, str(copy), str(packaged_shim_path())],
        capture_output=True,
        encoding="utf-8",
        timeout=300,
        env={**os.environ, "TMPDIR": str(tmp_path)},
    )
    assert result.returncode == 1 and _END_LINE.findall(result.stdout) == [
        "FAILED: the harness stopped before its end: Error: the harness body threw"
    ], result.stdout


def test_the_harness_s_output_is_decoded_as_utf_8(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The separator is not ASCII, so the cut holds whatever the locale."""
    calls: list[dict[str, object]] = []

    def run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(kwargs)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    _run("node", tmp_path)
    assert [call.get("encoding") for call in calls] == ["utf-8"]


def test_the_harness_catches_the_defects_it_was_written_for(tmp_path: Path) -> None:
    """A green harness is only worth what it fails on.

    Three mutants of the shipped files, each reintroducing one of the
    defects that show only in execution: the v2-shaped SDK call that caches
    its own miss (in `plugin.ts`), the missing stdin `error` listener (in
    `common.ts`, where `runHook` lives), and the reporting function that
    writes every warning to stderr as well as to OpenCode's log (in
    `plugin.ts`). Each mutant is laid out as the shipped pair, `plugin.ts`
    with `common.ts` beside it. Each harness must exit 1 after reaching its
    summary and fail its own checks and no other, or the harness above is
    decoration: the SDK mutant the three checks of the session lookup, the
    missing listener the 4 MiB dead-child check, and perhaps the file-tool one
    beside it, whose few-hundred-byte envelope meets a pipe error only when
    the child is gone before the write, and the stderr write every check that
    a warning writes nothing to stderr. Beside them, each `runHook` call of
    `plugin.ts` without the reporting function fails the check that drives
    every hook (and `log_write`'s also the first stderr check, the debug run
    and the five checks of `runHook`'s other failures, which run through
    `log_write`), a hook body's `catch` that writes stderr the check of the
    bodies that throw, and a `runHook` whose call of the reporting function
    is unguarded the check of a reporter that throws. Each report site of
    `runHook` that writes stderr in place of reporting fails the checks that
    drive it: its own check through the plugin, and the check of a reporter
    that throws, which counts the reports of each failure. Only the missing
    listener and the unguarded call may record an uncaught error: their
    checks are the ones that read the record. A logged message without its
    `openphysics: ` prefix fails the check that every message carries it and
    the debug run, which compares the logged message whole with the stderr
    line.

    The harnesses run at once, under one deadline (`_run_all`), and every
    mutant's outcome is collected before the test asserts.
    """
    node = _node()
    from openphysics.providers.opencode.hooks_settings import packaged_shim_path

    source = packaged_shim_path().read_text(encoding="utf-8")
    common = packaged_shim_path().with_name("common.ts").read_text(encoding="utf-8")

    wrong_sdk_shape = source.replace(
        "const result: any = await input.client.session.get({ path: { id: sessionID } })",
        "const result: any = await input.client.session.get({ sessionID })",
    ).replace(
        '      const info = result?.data\n      if (!info || typeof info.id !== "string") {',
        "      const info = result?.data ?? result\n      if (false) {",
    )
    assert wrong_sdk_shape != source

    start = common.index('    child.stdin?.on("error"')
    end = common.index("    try {\n      child.stdin?.end(")
    no_stdin_listener = common[:start] + common[end:]
    assert 'child.stdin?.on("error"' not in no_stdin_listener

    # The reporting function writes every warning to stderr, whatever the
    # debug flag says, beside the log call.
    copy = "    trace(message)\n  }\n"
    assert source.count(copy) == 1
    stderr_restored = source.replace(
        copy, "    process.stderr.write(`openphysics: ${message}\\n`)\n  }\n"
    )

    mutants = [
        # The child session's idle routes as a main thread's, so the check
        # that drives every hook fails beside the lookup's three.
        ("wrong_sdk_shape", wrong_sdk_shape, common, _only(*_SDK, EVERY_HOOK), False),
        ("no_stdin_listener", source, no_stdin_listener, _LISTENER, True),
        ("stderr_restored", stderr_restored, common, _STDERR, False),
    ]
    # Each `runHook` call without the reporting function: its failure goes to
    # stderr through `runHook`'s default.
    for module in _PLUGIN_MODULES:
        call = re.compile(rf'(runHook\(python, "{module}", [^()]*?), report\)')
        assert len(call.findall(source)) == 1, module
        # `log_write` is also the hook the first stderr check, the debug run
        # and the checks of `runHook`'s other failures drive.
        expected = (
            (EVERY_HOOK, LOGGED_HOOK, DEBUG_RUN, *_REPORTED) if module == "log_write" else (EVERY_HOOK,)
        )
        mutants.append((f"no_report_{module}", call.sub(r"\1)", source), common, _only(*expected), False))
    # A hook body's `catch` that writes stderr in place of reporting.
    catch = "        report(`tool.execute.before hook failed: ${String(err)}`)"
    assert source.count(catch) == 1
    mutants.append(
        (
            "catch_to_stderr",
            source.replace(
                catch,
                "        process.stderr.write(`openphysics: tool.execute.before hook failed: ${String(err)}\\n`)",
            ),
            common,
            _only(CATCHES),
            False,
        )
    )
    # `runHook` calling a reporting function that throws without a guard.
    guard = "    try {\n      report(message)\n    } catch {}\n"
    assert common.count(guard) == 1
    mutants.append(
        ("report_unguarded", source, common.replace(guard, "    report(message)\n"), _only(REPORTER_THROWS), True)
    )
    # The reporting function logging the message without its prefix.
    prefixed = "message: `openphysics: ${message}` }"
    assert source.count(prefixed) == 1
    mutants.append(("no_prefix", source.replace(prefixed, "message }"), common, _only(PREFIXED, DEBUG_RUN), False))
    # Each report site of `runHook` writing stderr in place of reporting.
    for site, words, checks in (
        ("spawn", "could not be spawned", (SPAWN_REFUSED,)),
        ("timeout", "exceeded", (TIMED_OUT,)),
        ("failed_to_run", "failed to run under", (LOGGED_HOOK, EVERY_HOOK, DEBUG_RUN)),
        ("stderr", "stderr:", (NON_ZERO_EXIT,)),
        ("exit", "exited", (NON_ZERO_EXIT,)),
        ("non_json", "wrote non-JSON stdout", (NON_JSON,)),
        ("stdin_write", "stdin write failed", (STDIN_WRITE,)),
    ):
        report = f"say(`hook ${{moduleName}} {words}"
        assert common.count(report) == 1, site
        mutants.append(
            (
                f"say_to_warn_{site}",
                source,
                common.replace(report, f"warn(`hook ${{moduleName}} {words}"),
                _only(*checks, REPORTER_THROWS),
                False,
            )
        )

    paths = {}
    for name, mutant_plugin, mutant_common, _, _ in mutants:
        (tmp_path / name).mkdir()
        paths[name] = tmp_path / name / "plugin.ts"
        paths[name].write_text(mutant_plugin, encoding="utf-8")
        (tmp_path / name / "common.ts").write_text(mutant_common, encoding="utf-8")
    outcomes = _run_all(
        [(name, [node, str(HARNESS), str(path)]) for name, path in paths.items()],
        {**os.environ, "TMPDIR": str(tmp_path)},
        _MUTANT_DEADLINE_SECONDS,
    )
    problems = []
    for name, _, _, expected, reads_uncaught in mutants:
        returncode, stdout, _ = outcomes[name]
        wrong = _mutant_problem(returncode, stdout, **expected, reads_uncaught=reads_uncaught)
        if wrong is not None:
            problems.append(f"{name} was not caught as it should be ({wrong}):\n{stdout}")
    assert not problems, "\n\n".join(problems)
