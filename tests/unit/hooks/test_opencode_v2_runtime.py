"""Run the packaged OpenCode 2 plugin under Node and assert its runtime behaviour.

`test_opencode_shim.py` reads `v2/server.ts` as text; `opencode_v2_runtime.mjs`
executes it against a fake of the `setup(ctx)` context: hook registration, its
order and a host that refuses the later registrations, input stamping (in
place, or as the whole input of a call that carried none), session scope across
directories and workspaces, routing by parentage, fork and interrupt reason,
the read reminder's owed flag, the file paths the tool results carry, the
lookup deadline, containment of a dying, slow, garbled or missing interpreter,
of a throw inside every hook body and of a failing detached dispatch, the event
loop's resubscription after a failed or completed stream, the verdicts and the
lookups in flight a resubscription withdraws (and the prompt a withdrawn lookup
still routes), and cleanup.

Node strips TypeScript types on import, so the shipped `server.ts` and the
`../common.ts` it imports are what run; no build step and no `node_modules`.
OpenCode 2 itself runs the plugin under Bun inside its background service; the
behaviours under test are core `child_process`, `EventEmitter` and promise
semantics the two runtimes share.

Each harness run gets the test's own `tmp_path` as its `TMPDIR`, so the
directory the harness makes lives and dies with the test's.

Skips cleanly where `node` is absent or too old to strip types.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from openphysics.providers.opencode.hooks_settings import packaged_shim_path

HARNESS = Path(__file__).with_name("opencode_v2_runtime.mjs")
SHIM_DIR = packaged_shim_path().parent
COMMON = SHIM_DIR / "common.ts"
SERVER = SHIM_DIR / "v2" / "server.ts"
TYPES = SHIM_DIR / "v2" / "types.ts"

#: Type stripping is unflagged from 22.18; before that the import of a `.ts`
#: file fails outright rather than reporting a plugin defect.
_MIN_NODE = (22, 18)

#: How long the harnesses `_run_all` starts at once have to finish: the
#: mutants' batch, and the shipped plugin's one run.
_MUTANT_DEADLINE_SECONDS = 300

_FAILED_LINE = re.compile(r"^  \[FAIL\] (.*)$", re.MULTILINE)

#: What the harness prints between a check's label and its detail.
_DETAIL_SEPARATOR = " — "

_END_LINE = re.compile(r"^FAILED:.*$", re.MULTILINE)
_SUMMARY = re.compile(rf"FAILED: (\d+){re.escape(_DETAIL_SEPARATOR)}")
_UNCAUGHT_LINE = re.compile(r"^UNCAUGHT ", re.MULTILINE)


def _failed_labels(stdout: str) -> list[str]:
    """The label of every `[FAIL]` line, without the detail after it."""
    return [line.partition(_DETAIL_SEPARATOR)[0] for line in _FAILED_LINE.findall(stdout)]


def _mutant_problem(
    name: str,
    expected: str | tuple[str, ...],
    returncode: int | None,
    stdout: str,
    *,
    reads_uncaught: bool = False,
) -> str | None:
    """What is wrong with a mutant's harness run, or `None` when it was caught.

    Caught means the harness exited 1; the run reached its summary, the one
    `FAILED: <n> — <labels>` line with `n` the number of `[FAIL]` lines (any
    other `FAILED:` line ends a run that stopped before its end); it printed
    no `UNCAUGHT` line unless `reads_uncaught`, the mutant's expected checks
    being the ones that read the uncaught record; and its `[FAIL]` lines are
    exactly one per entry of `expected`, each entry a substring of one
    check's label, matched against a line's label and not the detail after
    it. A `returncode` of `None` is a harness killed at the deadline.
    """
    if returncode is None:
        return f"{name} did not finish by the deadline; killed:\n{stdout}"
    if returncode != 1:
        return f"{name} was not caught: its harness exited {returncode}, not 1:\n{stdout}"
    ends = _END_LINE.findall(stdout)
    summary = _SUMMARY.match(ends[0]) if len(ends) == 1 else None
    if summary is None or int(summary[1]) != len(_FAILED_LINE.findall(stdout)):
        return f"{name}'s harness did not reach its summary ({ends!r}):\n{stdout}"
    if not reads_uncaught and _UNCAUGHT_LINE.search(stdout):
        return f"{name}'s harness recorded an uncaught error that its expected checks do not read:\n{stdout}"
    labels = (expected,) if isinstance(expected, str) else expected
    failed = _failed_labels(stdout)
    if len(failed) == len(labels) and all(
        sum(label in check for check in failed) == 1 for label in labels
    ):
        return None
    return f"{name} must fail exactly the checks naming {labels!r}; it failed {failed}:\n{stdout}"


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


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed; the plugin's runtime checks need it")
    result = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=60)
    match = re.match(r"v(\d+)\.(\d+)", result.stdout.strip())
    if match is None or (int(match.group(1)), int(match.group(2))) < _MIN_NODE:
        pytest.skip(
            f"node {result.stdout.strip()} cannot strip TypeScript types; "
            f"the plugin's runtime checks need >= v{_MIN_NODE[0]}.{_MIN_NODE[1]}"
        )
    return node


def _environment(tmp_path: Path) -> dict[str, str]:
    """The test's own environment, with `tmp_path` as the harness's `TMPDIR`."""
    return {**os.environ, "TMPDIR": str(tmp_path)}


def test_the_v2_plugin_behaves_under_a_real_runtime(tmp_path: Path) -> None:
    node = _node()
    outcomes = _run_all(
        [("shipped", [node, str(HARNESS), str(SERVER)])], _environment(tmp_path), _MUTANT_DEADLINE_SECONDS
    )
    returncode, stdout, stderr = outcomes["shipped"]
    assert returncode == 0, (
        f"the OpenCode 2 plugin's runtime checks failed (exit {returncode}):\n"
        f"{stdout}\n--- stderr ---\n{stderr}"
    )
    assert "all v2 plugin runtime checks passed" in stdout


def test_a_harness_that_cannot_reach_its_end_says_so(tmp_path: Path) -> None:
    """A plugin that cannot be imported, and one without the expected export:
    one `FAILED:` line naming why, and exit status 1."""
    node = _node()
    no_setup = _layout(tmp_path / "no-setup", server='export default { id: "openphysics" }\n', common="")
    outcomes = _run_all(
        [
            ("missing", [node, str(HARNESS), str(tmp_path / "missing" / "v2" / "server.ts")]),
            ("no_setup", [node, str(HARNESS), str(no_setup)]),
        ],
        _environment(tmp_path),
        _MUTANT_DEADLINE_SECONDS,
    )
    for name, reason in (("missing", "cannot import"), ("no_setup", "default-exports no plugin with a setup")):
        returncode, stdout, _ = outcomes[name]
        ends = _END_LINE.findall(stdout)
        assert returncode == 1 and len(ends) == 1 and reason in ends[0], (name, stdout)


def test_a_harness_whose_own_code_throws_says_it_stopped(tmp_path: Path) -> None:
    """A copy of the harness that throws in its own code after its first
    checks: exit status 1 and one `FAILED:` line saying the run stopped."""
    node = _node()
    marker = "// --- session scope: foreign sessions"
    source = HARNESS.read_text(encoding="utf-8")
    assert source.count(marker) == 1
    copy = tmp_path / "throws.mjs"
    copy.write_text(source.replace(marker, 'throw new Error("the harness body threw")\n' + marker), encoding="utf-8")
    returncode, stdout, _ = _run_all(
        [("throws", [node, str(copy), str(SERVER)])], _environment(tmp_path), _MUTANT_DEADLINE_SECONDS
    )["throws"]
    assert returncode == 1 and _END_LINE.findall(stdout) == [
        "FAILED: the harness stopped before its end: Error: the harness body threw"
    ], stdout


#: The labels of the checks that a resubscription withdraws the lookups in
#: flight: a run end's for a session the map does not know and for an
#: `"unresolved"` one, a child's prompt's, and a move-in's.
IN_FLIGHT_UNKNOWN = "a lookup in flight across a resubscribe is discarded"
IN_FLIGHT_UNRESOLVED = "an unresolved session's lookup in flight across a resubscribe"
IN_FLIGHT_PROMPT = "a child's prompt whose lookup is in flight across a resubscribe"
IN_FLIGHT_MOVE = "a move-in lookup in flight across a resubscribe"


def _layout(root: Path, *, server: str, common: str) -> Path:
    """The shipped layout — `common.ts` beside a `v2/` directory — under `root`."""
    (root / "v2").mkdir(parents=True)
    (root / "common.ts").write_text(common, encoding="utf-8")
    (root / "v2" / "server.ts").write_text(server, encoding="utf-8")
    (root / "v2" / "types.ts").write_text(TYPES.read_text(encoding="utf-8"), encoding="utf-8")
    return root / "v2" / "server.ts"


def _replace_once(source: str, old: str, new: str) -> str:
    assert source.count(old) == 1, f"the mutant site is not unique: {old!r}"
    return source.replace(old, new)


def test_the_harness_catches_the_defects_it_was_written_for(tmp_path: Path) -> None:
    """A green harness is only worth what it fails on.

    Mutants of the shipped files, each reintroducing one defect: a lookup whose
    rejection is turned into an answer (and so cached), a lookup answer adopted
    without checking it is the asked-for session, a lookup with no deadline,
    the missing stdin `error` listener and the missing spawn timeout in
    `common.ts`'s `runHook`, a lookup deadline (set through the global
    `setTimeout`, `node:timers`, `node:timers/promises` or
    `AbortSignal.timeout`) and a spawn kill timer that ignore the budget the
    plugin was given, a detached dispatch without its `.catch`, each hook
    body without its catch, a `parentOfInfo` that reads a fork's origin as
    its parent, a later registration that is not contained, `execute.before`
    registered last, a run's end that clears the owed reminder, a loose
    `workspaceID` comparison, a hook-seen session whose failed lookup is
    forgotten, a tool hook that waits on a lookup, a lookup answer written over
    an entry the map wrote while it was in flight (prompt and event paths), the
    context hook's child guard, the nullish-input assignment, either deleted-file
    rule, `session.forked`, a run's end handled inline in the stream loop, a
    lookup-failure report that never re-arms, `runHook` without its UTF-8
    decoding, `runHook` reporting a settled failure a second time, a refused
    registration traced instead of warned, `execute.after` waiting on a lookup,
    a move-in lookup written over a later write, a streak end that keeps the
    doubled backoff, a resubscribe that forgets an `"unresolved"` entry,
    forgets an adopted main session, or demotes an adopted child or a foreign
    entry to `"unresolved"`, a resubscribe that leaves the lookups in flight
    standing, or withdraws only those of sessions the map does not know, the
    run end that waited on an `"unresolved"` session's withdrawn lookup
    posting nothing, and a prompt that discards its withdrawn lookup's answer,
    or whose lookup survives the resubscribe. Each must fail exactly its own
    labelled checks and no other: the forgotten hook-seen session fails both
    resubscribe checks of an `"unresolved"` entry too, since each check's
    entry is the one its prompt lookup leaves, and the resubscribe that
    forgets that entry fails the in-flight one too, whose waiting run end
    routes by it; the event-path answer written over a later write, and a
    run's end handled inline, fail both run-end in-flight checks too: the
    withdrawal discards an answer through that guard, and a lookup is in
    flight across a resubscribe only when the stream loop does not wait on
    it; the prompt-path answer written over a later write fails the in-flight
    prompt check too, and the move-in answer written over a later write the
    in-flight move check, since the withdrawal discards each through that
    guard; the lookups left standing fail all four in-flight checks; the kill
    timer that ignores the budget fails the bounded-lookup check too, whose
    prompts spawn their hooks under the same budget. A mutant is caught only
    when its harness exits 1 after reaching its summary, and records no
    uncaught error unless its expected checks are the ones that read the
    record (the missing stdin listener and the missing dispatch catch). The
    mutants run concurrently, each in its own layout, and every outcome is
    collected before the test asserts, so one run names every survivor; a
    harness still running at the deadline is killed with its hook children,
    and that is its outcome.
    """
    node = _node()
    server = SERVER.read_text(encoding="utf-8")
    common = COMMON.read_text(encoding="utf-8")

    lookup_call = "ctx.session.get({ sessionID })"
    returns_instead_of_rejecting = _replace_once(
        server, lookup_call, "ctx.session.get({ sessionID }).catch(() => ({ id: sessionID }))"
    )

    no_id_check = _replace_once(server, "info.id !== sessionID", "false")

    # Killed only because the envelope is built inside the detached closure:
    # the harness's throwing clock fails there, past the event loop's own catch.
    # Building the envelope before `detach` would move the throw into `handle`,
    # whose per-event catch absorbs it, and this mutant would survive.
    no_dispatch_catch = _replace_once(
        server, "      .catch((err) => warn(`${label} failed: ${String(err)}`))\n", ""
    )

    start = common.index('    child.stdin?.on("error"')
    end = common.index("    try {\n      child.stdin?.end(")
    no_stdin_listener = common[:start] + common[end:]
    assert 'child.stdin?.on("error"' not in no_stdin_listener

    fork_as_parent = _replace_once(
        server,
        '  if (asRecord(record?.["fork"])) return null\n  return stringField(record, "parentID") ?? null',
        '  return stringField(asRecord(record?.["fork"]), "sessionID") ?? stringField(record, "parentID") ?? null',
    )

    no_register_try = _replace_once(
        server,
        "    try {\n      await registration()\n    } catch (err) {\n"
        "      warn(`the ${name} registration was refused: ${String(err)}`)\n    }\n",
        "    await registration()\n",
    )

    # `execute.before`'s registration moved to after the `context` one.
    first = server.index("  // First, before any other registration")
    after = server.index('  await register("execute.after"')
    handle = server.index("  async function handle(event: ServerEvent)")
    before_block = server[first:after]
    before_last = server[:first] + server[after:handle] + before_block + server[handle:]

    no_lookup_race = _replace_once(
        server,
        "      const info = await Promise.race([\n        ctx.session.get({ sessionID }),\n        deadline,\n      ])\n",
        # The unraced deadline is still handled, so this mutant shows only the
        # missing bound and never an unhandled rejection in a later check.
        "      deadline.catch(() => {})\n      const info = await ctx.session.get({ sessionID })\n",
    )

    timer_start = common.index("    const timer = setTimeout(() => {")
    timer_end = common.index("    }, timeoutMs)\n", timer_start) + len("    }, timeoutMs)\n")
    no_spawn_timeout = common[:timer_start] + "    const timer = undefined\n" + common[timer_end:]

    # The budget given in `OPENPHYSICS_HOOK_TIMEOUT_MS` ignored for a fixed
    # 3 s: inside the bound on elapsed time, so only the timers' delays tell.
    lookup_deadline = (
        "        timer = setTimeout(() => reject(new Error(`no answer within ${timeoutMs} ms`)), timeoutMs)\n"
    )
    lookup_budget_ignored = _replace_once(
        server, lookup_deadline, lookup_deadline.replace("), timeoutMs)", "), 3000)")
    )
    lookup_budget_ignored_node_timers = _replace_once(
        _replace_once(
            server,
            lookup_deadline,
            lookup_deadline.replace("= setTimeout(", "= nodeSetTimeout(").replace("), timeoutMs)", "), 3000)"),
        ),
        "import { ATTRIBUTION_TOOLS",
        'import { setTimeout as nodeSetTimeout } from "node:timers"\nimport { ATTRIBUTION_TOOLS',
    )
    # An `AbortSignal` deadline and a `node:timers/promises` one cannot be
    # cleared, so their rejection is handled even where the lookup throws
    # before the race: these mutants show only the delay, never an unhandled
    # rejection.
    lookup_budget_ignored_timers_promises = _replace_once(
        _replace_once(
            _replace_once(
                server,
                lookup_deadline + "        timer.unref?.()\n",
                "        promisesSetTimeout(3000, undefined, { ref: false }).then(() =>\n"
                "          reject(new Error(`no answer within ${timeoutMs} ms`)),\n"
                "        )\n",
            ),
            "      const info = await Promise.race([\n",
            "      deadline.catch(() => {})\n      const info = await Promise.race([\n",
        ),
        "import { ATTRIBUTION_TOOLS",
        'import { setTimeout as promisesSetTimeout } from "node:timers/promises"\nimport { ATTRIBUTION_TOOLS',
    )
    lookup_budget_ignored_abort_signal = _replace_once(
        _replace_once(
            server,
            lookup_deadline + "        timer.unref?.()\n",
            "        AbortSignal.timeout(3000).addEventListener(\n"
            '          "abort",\n'
            "          () => reject(new Error(`no answer within ${timeoutMs} ms`)),\n"
            "          { once: true },\n"
            "        )\n",
        ),
        "      const info = await Promise.race([\n",
        "      deadline.catch(() => {})\n      const info = await Promise.race([\n",
    )
    kill_budget_ignored = _replace_once(common, "    }, timeoutMs)\n", "    }, 3000)\n")

    terminal_clears_flag = _replace_once(
        server,
        '        if (type === "session.execution.interrupted" && !TURN_ENDING_INTERRUPTS.has(String(data["reason"]))) {',
        '        owed.delete(sessionID)\n'
        '        if (type === "session.execution.interrupted" && !TURN_ENDING_INTERRUPTS.has(String(data["reason"]))) {',
    )

    loose_workspace = _replace_once(
        server,
        '    return stringField(ref, "workspaceID") === workspace',
        '    const theirs = stringField(ref, "workspaceID")\n'
        "    return !(theirs && workspace && theirs !== workspace)",
    )

    unresolved_forgotten = _replace_once(
        server,
        '    if (!info) {\n      put(sessionID, "unresolved")\n      return undefined\n    }\n',
        "    if (!info) return undefined\n",
    )

    tool_hook_awaits_lookup = _replace_once(
        server,
        "...baseEnvelope(sessionID, cachedParent(sessionID)),",
        "...baseEnvelope(sessionID, await hookParent(sessionID)),",
    )
    prompt_lookup_overwrites = _replace_once(
        server,
        "    if (!unchanged(sessionID, token)) {\n      const now = sessions.get(sessionID)\n"
        "      if (isAdopted(now)) return now.parentID\n"
        "      return info ? parentOfInfo(info) : undefined\n    }\n",
        "    unchanged(sessionID, token)\n",
    )
    event_lookup_overwrites = _replace_once(
        server,
        "    if (!unchanged(sessionID, token)) return routeOf(sessions.get(sessionID))\n",
        "    unchanged(sessionID, token)\n",
    )
    no_context_child_guard = _replace_once(
        server,
        "        if (isAdopted(known) && isChild(known.parentID)) {\n          owed.delete(sessionID)\n          return\n        }\n",
        "",
    )
    no_nullish_assignment = _replace_once(
        server, "          if (!record) {\n            e.input = updated\n            return\n          }\n", "          if (!record) return\n"
    )
    applied_deletes_reported = _replace_once(server, '    if (record?.["type"] === "delete") continue\n', "")
    metadata_deletes_reported = _replace_once(server, '    if (asRecord(entry)?.["status"] === "deleted") continue\n', "")
    no_forked_case = _replace_once(
        server, '        if (isAdopted(known) || known === "unresolved") put(sessionID, { parentID: null })\n', ""
    )
    run_end_inline = _replace_once(server, "detach(`${type} for ${sessionID}`, runEnd)", "await runEnd()")
    no_lookup_report_reset = _replace_once(
        server, "      lookupFailures = 0\n      lookupFailureReported = false\n", "      lookupFailures = 0\n"
    )
    no_utf8_decoding = _replace_once(
        common, '    child.stdout?.setEncoding("utf8")\n    child.stderr?.setEncoding("utf8")\n', ""
    )
    no_settled_guard = _replace_once(
        common,
        "      clearTimeout(timer)\n      // A spawn error or a timeout already reported and settled; `close` fires\n"
        "      // afterwards too, and a second line for one failure reads as two.\n      if (settled) return\n",
        "      clearTimeout(timer)\n",
    )

    refusal_traced = _replace_once(
        server,
        "      warn(`the ${name} registration was refused: ${String(err)}`)",
        "      trace(`the ${name} registration was refused: ${String(err)}`)",
    )
    after_hook_awaits_lookup = _replace_once(
        server,
        "...baseEnvelope(e.sessionID, cachedParent(e.sessionID)),",
        "...baseEnvelope(e.sessionID, await hookParent(e.sessionID)),",
    )
    move_guard_dropped = _replace_once(
        server, "          if (!unchanged(sessionID, token) || !info) return\n", "          if (!info) return\n"
    )
    no_backoff_reset = _replace_once(
        server,
        "      failureReported = false\n      backoff = INITIAL_BACKOFF_MS\n",
        "      failureReported = false\n",
    )
    demoted = '      if (isAdopted(entry) && !isChild(entry.parentID)) put(sessionID, "unresolved")\n'
    invalidate_drops_unresolved = _replace_once(
        server,
        '      if (entry === "unresolved") continue\n',
        '      if (entry === "unresolved") {\n        forget(sessionID)\n        continue\n      }\n',
    )
    invalidate_forgets_main = _replace_once(
        server, demoted + "      else forget(sessionID)\n", "      forget(sessionID)\n"
    )
    invalidate_demotes_children = _replace_once(
        server, demoted, '      if (isAdopted(entry)) put(sessionID, "unresolved")\n'
    )
    invalidate_demotes_foreign = _replace_once(
        server,
        demoted,
        '      if (entry === "foreign" || !isChild(entry.parentID)) put(sessionID, "unresolved")\n',
    )
    no_inflight_clear = _replace_once(server, "    inFlight.clear()\n", "")
    withdrawn_run_end_posts_nothing = _replace_once(
        server,
        "    if (!unchanged(sessionID, token)) return routeOf(sessions.get(sessionID))\n",
        "    if (!unchanged(sessionID, token)) return undefined\n",
    )
    prompt_withdrawn_discarded = _replace_once(
        server,
        "      if (isAdopted(now)) return now.parentID\n      return info ? parentOfInfo(info) : undefined\n",
        "      return isAdopted(now) ? now.parentID : undefined\n",
    )
    # The prompt hook's tokens survive a resubscription: its answer from
    # before the gap is cached as if no gap had happened.
    prompt_token_survives = _replace_once(
        server,
        "  const inFlight = new Map<string, Set<symbol>>()\n",
        "  const inFlight = new Map<string, Set<symbol>>()\n  const promptTokens = new Set<symbol>()\n",
    )
    prompt_token_survives = _replace_once(
        prompt_token_survives,
        "    const token = watch(sessionID)\n    const info = await lookup(sessionID)\n"
        "    if (!unchanged(sessionID, token)) {\n      const now = sessions.get(sessionID)\n",
        "    const token = watch(sessionID)\n    promptTokens.add(token)\n    const info = await lookup(sessionID)\n"
        "    promptTokens.delete(token)\n"
        "    if (!unchanged(sessionID, token)) {\n      const now = sessions.get(sessionID)\n",
    )
    prompt_token_survives = _replace_once(
        prompt_token_survives,
        "    inFlight.clear()\n",
        "    for (const [sessionID, tokens] of [...inFlight]) {\n"
        "      for (const token of [...tokens]) if (!promptTokens.has(token)) tokens.delete(token)\n"
        "      if (tokens.size === 0) inFlight.delete(sessionID)\n"
        "    }\n",
    )
    inflight_clear_unknown_only = _replace_once(
        server,
        "    inFlight.clear()\n",
        "    for (const sessionID of [...inFlight.keys()]) if (!sessions.has(sessionID)) inFlight.delete(sessionID)\n",
    )

    mutants = [
        ("returns_instead_of_rejecting", returns_instead_of_rejecting, common, "a rejected session.get is retried"),
        ("no_id_check", no_id_check, common, "answering with another record"),
        ("no_dispatch_catch", no_dispatch_catch, common, "unhandled rejection"),
        ("no_stdin_listener", server, no_stdin_listener, "uncaught error"),
        ("fork_as_parent", fork_as_parent, common, "a fork known only through session.get"),
        ("no_register_try", no_register_try, common, "a host that refuses the later registrations"),
        ("before_last", before_last, common, "execute.before registers first"),
        ("no_lookup_race", no_lookup_race, common, "a session.get that never settles is bounded"),
        ("no_spawn_timeout", server, no_spawn_timeout, "a module that outlives the budget is killed"),
        ("lookup_budget_ignored", lookup_budget_ignored, common, "a session.get that never settles is bounded"),
        (
            "lookup_budget_ignored_node_timers",
            lookup_budget_ignored_node_timers,
            common,
            "a session.get that never settles is bounded",
        ),
        (
            "lookup_budget_ignored_timers_promises",
            lookup_budget_ignored_timers_promises,
            common,
            "a session.get that never settles is bounded",
        ),
        (
            "lookup_budget_ignored_abort_signal",
            lookup_budget_ignored_abort_signal,
            common,
            "a session.get that never settles is bounded",
        ),
        (
            "kill_budget_ignored",
            server,
            kill_budget_ignored,
            ("a module that outlives the budget is killed", "a session.get that never settles is bounded"),
        ),
        ("terminal_clears_flag", terminal_clears_flag, common, "a run's end leaves the owed reminder"),
        ("loose_workspace", loose_workspace, common, "whose workspaceID differs from the plugin's"),
        (
            "unresolved_forgotten",
            unresolved_forgotten,
            common,
            (
                "a session the prompt hook saw but no lookup resolves",
                "a session whose lookup failed before and after the gap",
                IN_FLIGHT_UNRESOLVED,
            ),
        ),
        ("tool_hook_awaits_lookup", tool_hook_awaits_lookup, common, "is stamped at once, with no lookup"),
        (
            "prompt_lookup_overwrites",
            prompt_lookup_overwrites,
            common,
            ("during a failing prompt-time lookup keeps the child", IN_FLIGHT_PROMPT),
        ),
        (
            "event_lookup_overwrites",
            event_lookup_overwrites,
            common,
            ("leaves no entry behind", IN_FLIGHT_UNKNOWN, IN_FLIGHT_UNRESOLVED),
        ),
        ("no_context_child_guard", no_context_child_guard, common, "a child adopted by a later lookup"),
        ("no_nullish_assignment", no_nullish_assignment, common, "whose input is undefined or null gets the stamp"),
        ("applied_deletes_reported", applied_deletes_reported, common, "a patch's applied deletes report nothing"),
        ("metadata_deletes_reported", metadata_deletes_reported, common, "whose status is deleted reports nothing"),
        ("no_forked_case", no_forked_case, common, "session.forked makes an adopted session a main session"),
        (
            "run_end_inline",
            run_end_inline,
            common,
            ("a lookup held open for one run's end", IN_FLIGHT_UNKNOWN, IN_FLIGHT_UNRESOLVED),
        ),
        ("no_lookup_report_reset", no_lookup_report_reset, common, "a session.get that never settles is bounded"),
        ("no_utf8_decoding", server, no_utf8_decoding, "a multibyte character split across"),
        ("no_settled_guard", server, no_settled_guard, "exactly one stderr line"),
        ("refusal_traced", refusal_traced, common, "each refusal is warned"),
        ("after_hook_awaits_lookup", after_hook_awaits_lookup, common, "a file-tool call for a session the map does not know"),
        (
            "move_guard_dropped",
            move_guard_dropped,
            common,
            ("a move-in lookup that answers after the session moved back out", IN_FLIGHT_MOVE),
        ),
        ("no_backoff_reset", no_backoff_reset, common, "waits the initial backoff"),
        (
            "invalidate_drops_unresolved",
            invalidate_drops_unresolved,
            common,
            ("a session whose lookup failed before and after the gap", IN_FLIGHT_UNRESOLVED),
        ),
        ("invalidate_forgets_main", invalidate_forgets_main, common, "a main session adopted before the gap whose lookup now fails"),
        ("invalidate_demotes_children", invalidate_demotes_children, common, "an adopted child and a foreign session whose lookups now fail"),
        ("invalidate_demotes_foreign", invalidate_demotes_foreign, common, "an adopted child and a foreign session whose lookups now fail"),
        (
            "no_inflight_clear",
            no_inflight_clear,
            common,
            (IN_FLIGHT_UNKNOWN, IN_FLIGHT_UNRESOLVED, IN_FLIGHT_PROMPT, IN_FLIGHT_MOVE),
        ),
        ("inflight_clear_unknown_only", inflight_clear_unknown_only, common, IN_FLIGHT_UNRESOLVED),
        ("withdrawn_run_end_posts_nothing", withdrawn_run_end_posts_nothing, common, IN_FLIGHT_UNRESOLVED),
        ("prompt_withdrawn_discarded", prompt_withdrawn_discarded, common, IN_FLIGHT_PROMPT),
        ("prompt_token_survives", prompt_token_survives, common, IN_FLIGHT_PROMPT),
    ]
    for hook, label, expected in (
        ("execute_before", "execute.before hook failed", "execute.before contains a throw"),
        ("execute_after", "execute.after hook failed", "execute.after contains a throw"),
        ("prompt", "prompt hook failed", "the prompt hook contains a throw"),
        ("context", "context hook failed", "the context hook contains a throw"),
    ):
        mutant = _replace_once(server, f"warn(`{label}: ${{String(err)}}`)", "throw err")
        mutants.append((f"no_hook_catch_{hook}", mutant, common, expected))

    outcomes = _run_all(
        [
            (name, [node, str(HARNESS), str(_layout(tmp_path / name, server=mutant_server, common=mutant_common))])
            for name, mutant_server, mutant_common, _ in mutants
        ],
        _environment(tmp_path),
        _MUTANT_DEADLINE_SECONDS,
    )
    # The two mutants whose expected checks read the uncaught record.
    reads_uncaught = {"no_stdin_listener", "no_dispatch_catch"}
    problems = [
        problem
        for name, _, _, expected in mutants
        if (
            problem := _mutant_problem(
                name, expected, *outcomes[name][:2], reads_uncaught=name in reads_uncaught
            )
        )
        is not None
    ]
    assert not problems, "\n\n".join(problems)


def _summarized(output: str, *, count: int | None = None) -> str:
    """`output` followed by the summary a run reaching its end prints; `count`
    replaces the number of failed checks it names."""
    labels = _failed_labels(output)
    n = len(labels) if count is None else count
    return f"{output}\nFAILED: {n}{_DETAIL_SEPARATOR}{'; '.join(labels)}\n"


def test_the_mutant_verdict_reads_the_exit_status_and_the_failed_labels() -> None:
    """`_mutant_problem` on canned output: the harness exited 1, and its
    `[FAIL]` labels, not their details, are exactly the expected ones."""
    caught = _summarized("  [PASS] other — ok\n  [FAIL] the check — saw 3\n")
    assert _mutant_problem("m", "the check", 1, caught) is None
    assert _mutant_problem("m", "the check", 1, _summarized("  [FAIL] the check\n")) is None
    assert (
        _mutant_problem("m", ("the check", "other"), 1, _summarized("  [FAIL] the check\n  [FAIL] other\n"))
        is None
    )
    # An expected label in a detail is not that check failing, and a check
    # whose detail carries it is a failure outside the expected set.
    assert _mutant_problem("m", "the check", 1, _summarized("  [FAIL] other — saw: the check\n")) is not None
    assert (
        _mutant_problem(
            "m", "the check", 1, _summarized("  [FAIL] the check — saw 3\n  [FAIL] other — the check\n")
        )
        is not None
    )
    assert _mutant_problem("m", "the check", 1, _summarized("  [PASS] the check\n")) is not None
    assert _mutant_problem("m", "the check", 1, "") is not None
    # Each expected label matches exactly one failing line, even where the
    # number of lines and of labels agree.
    twice = _summarized("  [FAIL] the check\n  [FAIL] the check and other\n")
    assert _mutant_problem("m", ("the check", "other"), 1, twice) is not None
    for returncode in (0, 2, -9):
        assert "exited" in (_mutant_problem("m", "the check", returncode, caught) or "")
    assert "m did not finish" in (_mutant_problem("m", "the check", None, caught) or "")


def test_the_mutant_verdict_requires_a_run_that_reached_its_summary() -> None:
    """A run that stopped before its end, after its expected `[FAIL]` lines,
    never ran the checks after the stop; an `UNCAUGHT` line counts only for a
    mutant whose expected checks read the uncaught record."""
    failed = "  [FAIL] the check — saw 3\n"
    uncaught = "UNCAUGHT (1): Error: write EPIPE\n"
    for stopped in (
        failed,
        failed + "FAILED: the harness stopped before its end: TypeError: x\n",
        failed + "FAILED: cannot import /server.ts: SyntaxError\n",
        _summarized(failed) + "FAILED: the harness stopped before its end, with no error recorded\n",
    ):
        assert "did not reach its summary" in (_mutant_problem("m", "the check", 1, stopped) or "")
    wrong_count = _summarized(failed, count=2)
    assert "did not reach its summary" in (_mutant_problem("m", "the check", 1, wrong_count) or "")
    assert "uncaught" in (_mutant_problem("m", "the check", 1, _summarized(failed + uncaught)) or "")
    assert _mutant_problem("m", "the check", 1, _summarized(failed + uncaught), reads_uncaught=True) is None
    assert _mutant_problem("m", "the check", 1, _summarized(failed)) is None


#: The states in which `/proc/<pid>/stat` shows a process that has ended: a
#: zombie, and one the kernel is tearing down.
_ENDED_STATES = ("Z", "X", "x")


def _gone(pid: int) -> bool:
    """`pid` no longer runs: it does not exist, it is reaped while this reads
    it, it has ended and waits to be reaped, or the id now names another
    user's process."""
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return True
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] in _ENDED_STATES
    except (FileNotFoundError, ProcessLookupError):
        # Reaped between the two reads, where there is a procfs to read.
        return Path("/proc/self/stat").exists()
    except (OSError, IndexError):
        return False


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="reads procfs")
def test_a_process_reaped_or_ended_while_it_is_read_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    """The process answers the signal, then its record is gone, or shows a
    state of a process that has ended, when it is read."""
    monkeypatch.setattr(os, "kill", lambda pid, signal: None)
    real_read_text = Path.read_text

    def record(answer: str | type[Exception]) -> None:
        def read_text(path: Path, *args: object, **kwargs: object) -> str:
            if path != Path("/proc/4242/stat"):
                return real_read_text(path, *args, **kwargs)
            if isinstance(answer, str):
                return answer
            raise answer("/proc/4242/stat")

        monkeypatch.setattr(Path, "read_text", read_text)

    for answer in (FileNotFoundError, ProcessLookupError):
        record(answer)
        assert _gone(4242), answer
    for state in ("Z", "X", "x"):
        record(f"4242 (sleep) {state} 1 4242 4242 0 -1")
        assert _gone(4242), state
    record("4242 (sleep) S 1 4242 4242 0 -1")
    assert not _gone(4242)


def _all_gone(pids: list[int], within_seconds: float = 5.0) -> bool:
    """Every one of `pids` is gone within `within_seconds`."""
    deadline = time.monotonic() + within_seconds
    while not all(_gone(pid) for pid in pids):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


def _hangs(pids: Path) -> list[str]:
    """A stand-in harness that hangs with a hook child, writing both pids.

    The child holds none of the harness's output, as a hook child spawned
    with pipes of its own does not.
    """
    return [
        "sh",
        "-c",
        f'sleep 30 </dev/null >/dev/null 2>&1 & echo "$$ $!" > {shlex.quote(str(pids))}; echo started; wait',
    ]


#: How long a collection test's `_run_all` call may take: past its deadline,
#: well short of the stand-in's 30 s child, which a kill that did nothing
#: would wait for.
_COLLECTION_SECONDS = 10


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="process groups are POSIX")
def test_the_collection_judges_what_exited_and_kills_what_runs_past_the_deadline(
    tmp_path: Path,
) -> None:
    """Under a one-second deadline: the harness still running is killed with
    its hook child and reported by name, and the one that exited before its
    turn came is collected and judged."""
    pids = tmp_path / "pids"
    exited = _summarized("  [FAIL] the check — detail\n")
    started = time.monotonic()
    outcomes = _run_all(
        [
            ("hung", _hangs(pids)),
            ("exited", ["sh", "-c", f"printf '{exited}'; exit 1"]),
        ],
        dict(os.environ),
        1.0,
    )
    assert time.monotonic() - started < _COLLECTION_SECONDS
    assert outcomes == {"hung": (None, "started\n", ""), "exited": (1, exited, "")}
    assert _mutant_problem("exited", "the check", *outcomes["exited"][:2]) is None
    assert "hung did not finish" in (_mutant_problem("hung", "the check", *outcomes["hung"][:2]) or "")
    assert _all_gone([int(pid) for pid in pids.read_text().split()])


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="process groups are POSIX")
def test_a_collection_cut_short_leaves_nothing_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A start that fails once another harness and its hook child run: the
    error propagates, and the running harness and its child are killed."""
    pids = tmp_path / "pids"
    real_popen = subprocess.Popen

    def popen(command: list[str], **kwargs: object) -> subprocess.Popen[str]:
        if command == ["missing"]:
            deadline = time.monotonic() + 10
            while len(pids.read_text().split() if pids.exists() else []) < 2:
                assert time.monotonic() < deadline, "the stand-in never wrote its pids"
                time.sleep(0.01)
            raise FileNotFoundError("missing")
        return real_popen(command, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", popen)
    started = time.monotonic()
    with pytest.raises(FileNotFoundError):
        _run_all([("hung", _hangs(pids)), ("missing", ["missing"])], dict(os.environ), 60.0)
    assert time.monotonic() - started < _COLLECTION_SECONDS
    assert _all_gone([int(pid) for pid in pids.read_text().split()])


def test_the_harness_s_output_is_decoded_as_utf_8(monkeypatch: pytest.MonkeyPatch) -> None:
    """The separator is not ASCII, so the cut holds whatever the locale."""
    calls: list[dict[str, object]] = []
    real_popen = subprocess.Popen

    def popen(command: list[str], **kwargs: object) -> subprocess.Popen[str]:
        calls.append(kwargs)
        return real_popen(command, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", popen)
    dash = [sys.executable, "-c", "import sys; sys.stdout.buffer.write('\\u2014'.encode('utf-8'))"]
    assert _run_all([("dash", dash)], dict(os.environ), 60.0) == {"dash": (0, "—", "")}
    assert [call.get("encoding") for call in calls] == ["utf-8"]


def test_the_separator_is_the_harness_s_own() -> None:
    """The cut at `_DETAIL_SEPARATOR` reads the harness's lines only while the
    harness puts the same separator between a label and its detail."""
    declared = re.findall(r'^const DETAIL_SEPARATOR = "(.*)"$', HARNESS.read_text(encoding="utf-8"), re.M)
    assert declared == [_DETAIL_SEPARATOR]
