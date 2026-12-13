/**
 * Executable checks for the packaged OpenCode shim, run under Node.
 *
 * `tests/unit/hooks/test_opencode_shim.py` reads the shim as text; this runs
 * it. Node ≥ 22.18 strips TypeScript types on import, so the *shipped* file is
 * what loads here — no build step, no `node_modules`, and no Bun (which is not
 * installed on any machine this repo is developed on). OpenCode runs the same
 * file under Bun, whose `child_process` is Node-API-compatible, so the two
 * behaviours under test — the v1 SDK call shape and unhandled `error` events on
 * a child's stdin — are the same semantics in both runtimes.
 *
 * Each check guards a defect that reading the source does not show and
 * running it does:
 *
 *   1. `parentOf` must call the **v1** SDK shape, `session.get({path:{id}})`.
 *      The flat `{sessionID}` form belongs to the hand-written v2 wrapper and
 *      resolves against the literal URL `/session/{id}` instead of throwing —
 *      so the fallback silently answers "no parent" for every session created
 *      before this plugin instance, and the answer must not be cached.
 *   2. `runHook` must survive an envelope larger than the pipe buffer sent to a
 *      child that dies without draining stdin. Node emits EPIPE on the stream,
 *      and an `error` event with no listener is rethrown as an uncaught
 *      exception — asynchronously, after the hook's promise has settled, so
 *      outside every `try` in the shim. Under `opencode run` and `opencode
 *      serve` that kills the host process. A separate check proves the
 *      stimulus: the dead child's stdin stream did error, so a host on which
 *      the write raises nothing fails here rather than passing the check
 *      above it unexercised.
 *   3. A warning must reach OpenCode's own log through the client's
 *      `app.log`, and not the plugin process's stderr, which OpenCode 1 draws
 *      into its terminal interface: for every hook entry whose module cannot
 *      run, for every other failure `runHook` reports (an interpreter that
 *      cannot be spawned, a module that outlives the timeout, one that exits
 *      non-zero with text on stderr, one that writes non-JSON stdout, an
 *      envelope that cannot be written), for every hook body that throws,
 *      for an entry with no interpreter, and for a read reminder skipped.
 *      Every logged message begins `openphysics: `, since OpenCode 1's log
 *      line shows the message and not the service. The stub's `log` reads
 *      `this`, so a call detached from the client loses
 *      the warning and fails. A log call that rejects or throws, or a client
 *      without `app`, changes nothing a hook does and raises nothing, and
 *      `runHook` survives a reporting function that throws at every one of
 *      those failures. `OPENPHYSICS_HOOK_DEBUG=1`,
 *      which `common.ts` reads when it loads, copies the warning to stderr;
 *      that check runs a second Node process started with the variable set,
 *      which imports the plugin and reports what it logged.
 *
 * `runHook` lives in `common.ts` beside `plugin.ts`, which imports it, so a
 * plugin file under test needs its `common.ts` beside it. `node:child_process`'s
 * `spawn` is wrapped (and the wrapper synced into the ESM binding `common.ts`
 * imports) to keep every hook child for that proof. Every `OPENPHYSICS_HOOK_*`
 * variable is removed before the plugin is imported, so an inherited one cannot
 * change what a check sees; the timeout check sets `OPENPHYSICS_HOOK_TIMEOUT_MS`
 * while its plugin instance reads it, and removes it again.
 *
 * Usage: `node opencode_shim_runtime.mjs [path/to/plugin.ts]`. Prints one line
 * per check, then a closing line when every check passed. Exits 1 if a check
 * fails or an uncaught error is recorded while the checks run. A run that
 * cannot reach its end prints one `FAILED:` line saying why and exits 1: the
 * plugin cannot be imported or exports no `OpenPhysicsPlugin`, a label holds
 * the detail separator, or the harness's own code throws.
 */

import childProcess from "node:child_process"
import { chmodSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs"
import { syncBuiltinESMExports } from "node:module"
import { tmpdir } from "node:os"
import { dirname, join, resolve } from "node:path"
import { fileURLToPath } from "node:url"

const HERE = fileURLToPath(new URL(".", import.meta.url))
const SHIM =
  process.argv[2] ??
  resolve(HERE, "../../../src/openphysics/hooks/_shim/opencode/plugin.ts")

for (const name of Object.keys(process.env)) {
  if (name.toUpperCase().startsWith("OPENPHYSICS_HOOK_")) delete process.env[name]
}

/**
 * The dead-child check's payload: far past what one write to a child's stdin
 * socket absorbs whole (about 219 KB on Linux, where `net.core.wmem_default`
 * is 212,992), so the stream errors whether the child is already dead when
 * the write starts or dies while the write is still pending.
 */
const DEAD_CHILD_ENVELOPE_BYTES = 4 * 1024 * 1024

/** What a check's line puts between its label and its detail. */
const DETAIL_SEPARATOR = " — "

/** Whether the run reached its summary, or stopped through `fail`. */
let reachedEnd = false

/** `err` as one line of text, whatever value was thrown. */
function shown(err) {
  let text
  try {
    text = String(err)
  } catch {
    try {
      text = Object.prototype.toString.call(err)
    } catch {
      text = "a thrown value that cannot be shown"
    }
  }
  return text.replace(/\s*\n\s*/g, " ")
}

/**
 * Ends the run: writes its last line, then exits with `code` from that
 * write's callback, once everything printed before it has gone out too. An
 * exit right after a write would drop what a pipe has not yet taken.
 */
function finish(line, code) {
  reachedEnd = true
  process.exitCode = code
  process.stdout.write(`${line}\n`, () => process.exit(code))
}

/** What `fail` throws to stop the harness's own code; never recorded. */
class Stopped extends Error {}

/** Ends a run that cannot reach its end: one `FAILED:` line, exit 1. */
function fail(reason) {
  finish(`FAILED: ${reason.replace(/\s*\n\s*/g, " ")}`, 1)
  throw new Stopped(reason)
}

const failures = []
function check(label, ok, detail = "") {
  if (label.includes(DETAIL_SEPARATOR)) fail(`a check label holds the separator "${DETAIL_SEPARATOR}": ${label}`)
  console.log(`  [${ok ? "PASS" : "FAIL"}] ${label}${detail ? `${DETAIL_SEPARATOR}${detail}` : ""}`)
  if (!ok) failures.push(label)
}

// The shim's own guarantee is that a hook failure never reaches the host. In
// the real OpenCode process nothing catches an uncaught exception (only the
// TUI's worker installs a no-op handler), so recording them here is exactly the
// assertion: any entry in this array is a process that would have died.
const uncaught = []
const recordUncaught = (err) => {
  if (!(err instanceof Stopped)) uncaught.push(err)
}
process.on("uncaughtException", recordUncaught)
process.on("unhandledRejection", recordUncaught)

/** The line a run that stopped before its end prints. */
function stoppedLine() {
  const reason = uncaught.length ? `: ${uncaught.map(shown).join("; ")}` : ", with no error recorded"
  return `FAILED: the harness stopped before its end${reason}`
}

// A throw in the harness's own code lands in `uncaught` and ends the run
// before its summary, with nothing left to run: the event loop empties, and
// the stopped line is written as `finish` writes. An exit someone else calls
// skips that, and the `exit` listener prints the line as it can.
process.on("beforeExit", () => {
  if (!reachedEnd) finish(stoppedLine(), 1)
})
process.on("exit", () => {
  if (reachedEnd) return
  process.exitCode = 1
  console.log(stoppedLine())
})

const dir = mkdtempSync(join(tmpdir(), "opencode-shim-"))
const record = join(dir, "spawned.log")
writeFileSync(record, "")

/** A stand-in interpreter that records the module it was asked to run. */
function recorder() {
  const path = join(dir, "recorder.sh")
  writeFileSync(path, `#!/bin/sh\ncat >/dev/null\necho "$3" >> ${JSON.stringify(record)}\n`)
  chmodSync(path, 0o755)
  return path
}

/** A stand-in interpreter that dies before reading a byte of the envelope. */
function diesImmediately() {
  const path = join(dir, "dies.sh")
  writeFileSync(path, "#!/bin/sh\nexit 1\n")
  chmodSync(path, 0o755)
  return path
}

/** A stand-in interpreter written from `body`, after a `#!/bin/sh` line. */
function interpreter(name, body) {
  const path = join(dir, name)
  writeFileSync(path, `#!/bin/sh\n${body}\n`)
  chmodSync(path, 0o755)
  return path
}

const spawned = () =>
  readFileSync(record, "utf8").split("\n").filter(Boolean).map((m) => m.replace("openphysics.hooks.", ""))
const resetRecord = () => writeFileSync(record, "")

/**
 * A stub of the v1 SDK client, which resolves on a miss rather than throwing.
 * Its `app.log` records every call in `logged` (`log = "records"`), or
 * records it and rejects (`"rejects"`), or throws (`"throws"`); with
 * `"absent"` the client has no `app`. `log` is a method that reads `this`,
 * as a generated client's does, so a call detached from `client.app` fails.
 */
function stubClient(sessions, log = "records") {
  const calls = []
  const logged = []
  // What every stub records lands in `everyLogged` too.
  const entries = {
    push(entry) {
      everyLogged.push(entry)
      return logged.push(entry)
    },
  }
  const client = {
    session: {
      get: async (args) => {
        calls.push(args)
        const id = args?.path?.id
        const info = id ? sessions[id] : undefined
        if (!info) return { data: undefined, error: { data: { message: "not found" } } }
        return { data: info }
      },
    },
  }
  if (log === "records") {
    client.app = {
      entries,
      log(args) {
        this.entries.push(args)
        return Promise.resolve({ data: true })
      },
    }
  } else if (log === "rejects") {
    client.app = {
      entries,
      log(args) {
        this.entries.push(args)
        return Promise.reject(new Error("the log refused the entry"))
      },
    }
  } else if (log === "throws") {
    client.app = {
      log: () => {
        throw new Error("the log threw")
      },
    }
  }
  return { calls, logged, client }
}

/** Every chunk written to stderr while `body` runs. */
async function capturingStderr(body) {
  const written = []
  const realWrite = process.stderr.write
  process.stderr.write = function (chunk, ...rest) {
    written.push(String(chunk))
    return realWrite.call(this, chunk, ...rest)
  }
  try {
    await body()
  } finally {
    process.stderr.write = realWrite
  }
  return written
}

/** What every message the plugin logs begins with, as its stderr line does. */
const PREFIX = "openphysics: "

/** Every `app.log` entry any stub client recorded, oldest first. */
const everyLogged = []

/** A logged message after its prefix; one without the prefix is read whole. */
const unprefixed = (message) => {
  const text = String(message)
  return text.startsWith(PREFIX) ? text.slice(PREFIX.length) : text
}

/** One `app.log` call's body is a warning of this service saying `said` after the prefix. */
const warned = (entry, said) =>
  entry?.body?.service === "openphysics" && entry?.body?.level === "warn" && said(unprefixed(entry?.body?.message))

/** Every hook child spawned, oldest first. */
const children = []
{
  const realSpawn = childProcess.spawn
  childProcess.spawn = function (...args) {
    const child = realSpawn.apply(this, args)
    children.push(child)
    return child
  }
  syncBuiltinESMExports()
}

let OpenPhysicsPlugin
try {
  ;({ OpenPhysicsPlugin } = await import(SHIM))
} catch (err) {
  fail(`cannot import ${SHIM}: ${shown(err)}`)
}
if (typeof OpenPhysicsPlugin !== "function") fail(`${SHIM} exports no OpenPhysicsPlugin function`)

const idle = (sessionID) => ({
  event: { type: "session.status", properties: { sessionID, status: { type: "idle" } } },
})

const settle = () => new Promise((r) => setTimeout(r, 250))

// --- 1. the SDK fallback resolves a resumed child -----------------------------

{
  const stub = stubClient({
    ses_resumed_child: { id: "ses_resumed_child", parentID: "ses_parent" },
  })
  const hooks = await OpenPhysicsPlugin(
    { directory: dir, worktree: dir, client: stub.client },
    { python: recorder() },
  )
  // No `session.created` was observed for this session, so the map is empty and
  // the SDK fallback is the only answer — the resumed-session case.
  await hooks.event(idle("ses_resumed_child"))
  await settle()
  check(
    "parentOf calls the v1 SDK shape session.get({path:{id}})",
    stub.calls.length === 1 && stub.calls[0]?.path?.id === "ses_resumed_child",
    JSON.stringify(stub.calls[0] ?? null),
  )
  check(
    "a resumed child's idle routes to subagent_stop, not turn_end",
    spawned().includes("subagent_stop") && !spawned().includes("turn_end"),
    JSON.stringify(spawned()),
  )
  resetRecord()
}

// --- 2. an unresolved lookup is not cached ------------------------------------

{
  const stub = stubClient({})
  const hooks = await OpenPhysicsPlugin(
    { directory: dir, worktree: dir, client: stub.client },
    { python: recorder() },
  )
  await hooks.event(idle("ses_unknown"))
  await settle()
  const afterFirst = stub.calls.length
  await hooks.event(idle("ses_unknown"))
  await settle()
  check(
    "an unresolved parent lookup is retried rather than cached as parentless",
    afterFirst === 1 && stub.calls.length === 2,
    `calls after first=${afterFirst}, after second=${stub.calls.length}`,
  )
  check(
    "an unknown parent is treated as a main thread (turn_end, the cosmetic error)",
    spawned().every((m) => m === "turn_end") && spawned().length === 2,
    JSON.stringify(spawned()),
  )
  resetRecord()
}

// --- 3. a large envelope to a dead child must not kill the process ------------

{
  const stub = stubClient({ ses_main: { id: "ses_main", parentID: null } })
  const dies = diesImmediately()
  const hooks = await OpenPhysicsPlugin(
    { directory: dir, worktree: dir, client: stub.client },
    { python: dies },
  )
  // A 4 MiB envelope, far past what the child's stdin socket absorbs in one
  // write, so the stream errors whether the child dies before the write starts
  // or while it is pending: `comm.write_report`'s payload is the reachable
  // shape, and `pre_call` forwards the arguments whole.
  const args = { summary: "x".repeat(DEAD_CHILD_ENVELOPE_BYTES) }
  const before = uncaught.length
  await hooks["tool.execute.before"](
    { tool: "openphysics_comm_write_report", sessionID: "ses_main", callID: "call_1" },
    { args },
  )
  await settle()
  check(
    "a 4 MiB envelope to a child that never reads stdin raises no uncaught error",
    uncaught.length === before,
    uncaught.slice(before).map((e) => String(e)).join("; "),
  )
  check(
    "and the hook leaves the tool arguments untouched when the module cannot run",
    args.subagent_session_id === undefined,
  )
  // The stimulus: the stream of the one child the hook spawned errored. Read
  // here, before check 4 spawns the same stand-in.
  const stood = children.filter((child) => child.spawnfile === dies)
  check(
    "the stimulus holds: the stdin stream of the hook's child errored",
    stood.length === 1 && Boolean(stood[0].stdin?.errored),
    stood.length === 1 ? `errored=${String(stood[0].stdin?.errored ?? null)}` : `${stood.length} children`,
  )
}

// --- 4. the same, on the file-tool arm ----------------------------------------

// The envelope is `log_write`'s, a few hundred bytes whatever the file's size,
// so a pipe error here arises only when the child is gone before the write.
{
  const stub = stubClient({ ses_main: { id: "ses_main", parentID: null } })
  const hooks = await OpenPhysicsPlugin(
    { directory: dir, worktree: dir, client: stub.client },
    { python: diesImmediately() },
  )
  const before = uncaught.length
  await hooks["tool.execute.after"](
    {
      tool: "write",
      sessionID: "ses_main",
      callID: "call_2",
      args: { filePath: "/tmp/big.md", content: "y".repeat(200_000) },
    },
    { title: "big.md", output: "y".repeat(200_000), metadata: {} },
  )
  await settle()
  check(
    "log_write's few-hundred-byte envelope for a 200 KB file, to a child that never reads stdin, raises no uncaught error either",
    uncaught.length === before,
    uncaught.slice(before).map((e) => String(e)).join("; "),
  )
}

// --- 5. the file-tool envelope carries paths, not file contents ---------------

{
  const stub = stubClient({ ses_main: { id: "ses_main", parentID: null } })
  const sizes = []
  const sizer = join(dir, "sizer.sh")
  const sizeLog = join(dir, "sizes.log")
  writeFileSync(sizeLog, "")
  writeFileSync(sizer, `#!/bin/sh\nwc -c >> ${JSON.stringify(sizeLog)}\n`)
  chmodSync(sizer, 0o755)
  const hooks = await OpenPhysicsPlugin(
    { directory: dir, worktree: dir, client: stub.client },
    { python: sizer },
  )
  await hooks["tool.execute.after"](
    {
      tool: "write",
      sessionID: "ses_main",
      callID: "call_3",
      args: { filePath: "/tmp/big.md", content: "y".repeat(200_000) },
    },
    { title: "big.md", output: "y".repeat(200_000), metadata: { filepath: "/tmp/big.md" } },
  )
  await settle()
  sizes.push(...readFileSync(sizeLog, "utf8").split("\n").filter(Boolean).map((n) => Number(n.trim())))
  check(
    "log_write's envelope is a few hundred bytes, not the file",
    sizes.length === 1 && sizes[0] > 0 && sizes[0] < 2000,
    `${sizes[0]} bytes`,
  )
}

// --- 6. a warning goes to OpenCode's log, not to stderr -----------------------

const missingPython = join(dir, "no-such-python")
const writeCall = (callID) => [
  { tool: "write", sessionID: "ses_main", callID, args: { filePath: "/tmp/notes.md" } },
  { title: "notes.md", output: "", metadata: {} },
]

// The stand-ins for the failures `runHook` reports beside a module that
// cannot run.
/** An interpreter path `spawn` refuses before it starts anything: it holds a NUL byte. */
const unspawnable = join(dir, "no\0python")
const slow = interpreter("slow.sh", "cat >/dev/null\nexec sleep 30")
const failing = interpreter("failing.sh", "cat >/dev/null\necho 'No module named openphysics' >&2\nexit 3")
const garbled = interpreter("garbled.sh", "cat >/dev/null\necho 'not json'")
/** The per-spawn budget `slow` outlives. */
const SHORT_TIMEOUT_MS = 300
/** A call id the envelope cannot be serialized with. */
const UNSERIALIZABLE_CALL_ID = 1n

/**
 * One plugin instance under `python` (with `timeoutMs` as its per-spawn
 * budget, when given) runs `tool.execute.after` for `callID`: whether the
 * hook resolved, the messages its client logged, and what reached stderr.
 */
async function afterHookUnder(python, { callID = "call_f", timeoutMs } = {}) {
  const stub = stubClient({ ses_main: { id: "ses_main", parentID: null } })
  let resolved = false
  const written = await capturingStderr(async () => {
    // The plugin reads the budget once, as its instance is made.
    if (timeoutMs !== undefined) process.env.OPENPHYSICS_HOOK_TIMEOUT_MS = String(timeoutMs)
    let hooks
    try {
      hooks = await OpenPhysicsPlugin({ directory: dir, worktree: dir, client: stub.client }, { python })
    } finally {
      delete process.env.OPENPHYSICS_HOOK_TIMEOUT_MS
    }
    try {
      await hooks["tool.execute.after"](...writeCall(callID))
      resolved = true
    } catch {}
    await settle()
  })
  return { resolved, logged: stub.logged, written }
}

/** `outcome` resolved, logged one warning per entry of `said` in order, and wrote nothing to stderr. */
const loggedOnly = (outcome, ...said) =>
  outcome.resolved &&
  outcome.written.length === 0 &&
  outcome.logged.length === said.length &&
  said.every((test, i) => warned(outcome.logged[i], test))

const detailOf = (outcome) =>
  JSON.stringify({ resolved: outcome.resolved, logged: outcome.logged.map((entry) => entry?.body), written: outcome.written })

{
  const stub = stubClient({ ses_main: { id: "ses_main", parentID: null } })
  const written = await capturingStderr(async () => {
    const hooks = await OpenPhysicsPlugin(
      { directory: dir, worktree: dir, client: stub.client },
      { python: missingPython },
    )
    await hooks["tool.execute.after"](...writeCall("call_6"))
    await settle()
  })
  check(
    "a hook whose module cannot run logs one warn entry and writes nothing to stderr",
    stub.logged.length === 1 &&
      warned(stub.logged[0], (said) => said.startsWith("hook log_write failed to run under")) &&
      written.length === 0,
    JSON.stringify({ logged: stub.logged, written }),
  )
}

{
  const stub = stubClient({})
  let hooks
  const written = await capturingStderr(async () => {
    hooks = await OpenPhysicsPlugin({ directory: dir, worktree: dir, client: stub.client }, {})
  })
  check(
    "a plugin entry with no interpreter logs its warning and writes nothing to stderr",
    Object.keys(hooks ?? { unset: true }).length === 0 &&
      stub.logged.length === 1 &&
      warned(stub.logged[0], (said) => said.includes("names no interpreter")) &&
      written.length === 0,
    JSON.stringify({ hooks: Object.keys(hooks ?? {}), logged: stub.logged, written }),
  )
}

{
  // A stand-in that answers `session_read_reminder` with a reminder, for a
  // `chat.message` that carries no message id to attach it to.
  const reminding = join(dir, "reminding.sh")
  writeFileSync(
    reminding,
    [
      "#!/bin/sh",
      "cat >/dev/null",
      `if [ "$3" = "openphysics.hooks.session_read_reminder" ]; then printf '%s\n' '{"hookSpecificOutput":{"hookEventName":"UserPromptSubmit","additionalContext":"READ-THE-ROLE-FILES"}}'; fi`,
      "",
    ].join("\n"),
  )
  chmodSync(reminding, 0o755)
  const stub = stubClient({ ses_main: { id: "ses_main", parentID: null } })
  const parts = [{ type: "text", text: "hello" }]
  const written = await capturingStderr(async () => {
    const hooks = await OpenPhysicsPlugin(
      { directory: dir, worktree: dir, client: stub.client },
      { python: reminding },
    )
    await hooks["chat.message"]({ sessionID: "ses_main" }, { parts, message: {} })
    await settle()
  })
  check(
    "a chat.message hook that carries no message id logs the skipped reminder and writes nothing to stderr",
    stub.logged.length === 1 &&
      warned(stub.logged[0], (said) => said === "read reminder skipped: the chat.message hook carried no message id") &&
      parts.length === 1 &&
      written.length === 0,
    JSON.stringify({ logged: stub.logged, parts: parts.length, written }),
  )
}

{
  const outcomes = {}
  const before = uncaught.length
  for (const mode of ["rejects", "throws", "absent"]) {
    const stub = stubClient({ ses_main: { id: "ses_main", parentID: null } }, mode)
    const outcome = { inert: null, stamped: null, resolved: false }
    try {
      outcome.inert = Object.keys(
        await OpenPhysicsPlugin({ directory: dir, worktree: dir, client: stub.client }, {}),
      ).length
      const hooks = await OpenPhysicsPlugin(
        { directory: dir, worktree: dir, client: stub.client },
        { python: missingPython },
      )
      const args = { target_id: "t1" }
      await hooks["tool.execute.before"](
        { tool: "openphysics_comm_write_report", sessionID: "ses_main", callID: "call_9" },
        { args },
      )
      await hooks["tool.execute.after"](...writeCall("call_9w"))
      outcome.stamped = JSON.stringify(args) !== JSON.stringify({ target_id: "t1" })
      outcome.resolved = true
    } catch (err) {
      outcome.error = shown(err)
    }
    outcomes[mode] = outcome
  }
  await settle()
  check(
    "a client whose app.log rejects, throws or is absent leaves the hook's result unchanged and raises nothing",
    Object.values(outcomes).every((o) => o.resolved && o.inert === 0 && o.stamped === false) &&
      uncaught.length === before,
    `${JSON.stringify(outcomes)} uncaught=${uncaught.slice(before).map(shown).join("; ")}`,
  )
}

{
  // Every hook entry, against an interpreter that cannot run: each spawn's
  // failure is one warning in the log, and none reaches stderr.
  const sessions = {
    ses_main: { id: "ses_main", parentID: null },
    ses_child: { id: "ses_child", parentID: "ses_main" },
  }
  const prompt = () => ({ parts: [{ type: "text", text: "hello" }], message: {} })
  const entries = [
    ["event idle of a main session", (h) => h.event(idle("ses_main")), ["turn_end"]],
    ["event idle of a child session", (h) => h.event(idle("ses_child")), ["subagent_stop"]],
    [
      "chat.message",
      (h) => h["chat.message"]({ sessionID: "ses_main", messageID: "msg_1" }, prompt()),
      ["session_read_reminder", "turn_start"],
    ],
    [
      "tool.execute.before on the identity tool",
      (h) =>
        h["tool.execute.before"](
          { tool: "openphysics_workflow_get_status", sessionID: "ses_main", callID: "call_i" },
          { args: {} },
        ),
      ["main_identity", "pre_call"],
    ],
    [
      "tool.execute.before on an attribution tool",
      (h) =>
        h["tool.execute.before"](
          { tool: "openphysics_comm_get_brief", sessionID: "ses_main", callID: "call_a" },
          { args: {} },
        ),
      ["pre_call"],
    ],
    ["tool.execute.after", (h) => h["tool.execute.after"](...writeCall("call_w")), ["log_write"]],
  ]
  const outcomes = {}
  for (const [name, run, modules] of entries) {
    const stub = stubClient(sessions)
    const written = await capturingStderr(async () => {
      const hooks = await OpenPhysicsPlugin(
        { directory: dir, worktree: dir, client: stub.client },
        { python: missingPython },
      )
      await run(hooks)
      await settle()
    })
    const failed = stub.logged
      .filter((entry) => warned(entry, (said) => / failed to run under /.test(said)))
      .map((entry) => unprefixed(entry.body.message).split(" ")[1])
      .sort()
    outcomes[name] = {
      ok: stub.logged.length === modules.length && JSON.stringify(failed) === JSON.stringify(modules) && written.length === 0,
      logged: failed,
      written,
    }
  }
  check(
    "every hook whose module cannot run logs one warn entry per spawn and writes nothing to stderr",
    Object.values(outcomes).every((o) => o.ok),
    JSON.stringify(outcomes),
  )
}

// Every other failure `runHook` reports, through the plugin: one warning in
// the log per report, and none on stderr.
{
  const outcome = await afterHookUnder(unspawnable)
  check(
    "a hook whose interpreter cannot be spawned logs one warn entry and writes nothing to stderr",
    loggedOnly(outcome, (said) => said.startsWith("hook log_write could not be spawned with ")),
    detailOf(outcome),
  )
}

{
  const outcome = await afterHookUnder(slow, { timeoutMs: SHORT_TIMEOUT_MS })
  check(
    "a hook whose module outlives the timeout logs one warn entry and writes nothing to stderr",
    loggedOnly(outcome, (said) => said === `hook log_write exceeded ${SHORT_TIMEOUT_MS} ms; killed`),
    detailOf(outcome),
  )
}

{
  const outcome = await afterHookUnder(failing)
  check(
    "a hook whose module exits non-zero with text on stderr logs a warn entry for each and writes nothing to stderr",
    loggedOnly(
      outcome,
      (said) => said === "hook log_write stderr: No module named openphysics",
      (said) => said === "hook log_write exited 3; its output was not applied",
    ),
    detailOf(outcome),
  )
}

{
  const outcome = await afterHookUnder(garbled)
  check(
    "a hook whose module writes non-JSON stdout logs one warn entry and writes nothing to stderr",
    loggedOnly(outcome, (said) => said.startsWith("hook log_write wrote non-JSON stdout: ")),
    detailOf(outcome),
  )
}

{
  // The envelope fails to serialize inside the write's `try`; the stand-in
  // is killed there, and its exit comes after the hook has settled.
  const outcome = await afterHookUnder(diesImmediately(), { callID: UNSERIALIZABLE_CALL_ID })
  check(
    "a hook whose envelope cannot be written to its module logs one warn entry and writes nothing to stderr",
    loggedOnly(outcome, (said) => said.startsWith("hook log_write stdin write failed: ")),
    detailOf(outcome),
  )
}

{
  // A hook body that throws reaches its own `catch`, which reports to the log.
  const thrower = new Proxy(
    {},
    {
      get() {
        throw new Error("the input threw")
      },
    },
  )
  const bodies = [
    ["event", (h) => h.event({ event: thrower })],
    ["chat.message", (h) => h["chat.message"](thrower, { parts: [] })],
    ["tool.execute.before", (h) => h["tool.execute.before"](thrower, { args: {} })],
    ["tool.execute.after", (h) => h["tool.execute.after"](thrower, {})],
  ]
  const outcomes = {}
  const before = uncaught.length
  for (const [name, run] of bodies) {
    const stub = stubClient({})
    let resolved = false
    const written = await capturingStderr(async () => {
      const hooks = await OpenPhysicsPlugin(
        { directory: dir, worktree: dir, client: stub.client },
        { python: recorder() },
      )
      try {
        await run(hooks)
        resolved = true
      } catch {}
    })
    outcomes[name] = {
      ok:
        resolved &&
        stub.logged.length === 1 &&
        warned(stub.logged[0], (said) => said === `${name} hook failed: Error: the input threw`) &&
        written.length === 0,
      logged: stub.logged.map((entry) => entry?.body?.message),
      written,
    }
  }
  check(
    "every hook body that throws logs its failure and writes nothing to stderr",
    Object.values(outcomes).every((o) => o.ok) && uncaught.length === before,
    JSON.stringify(outcomes),
  )
}

{
  // `runHook` calls its reporting function from timer and stream callbacks,
  // where a throw would be uncaught, and from the frame that spawns and
  // writes, where it would reject the hook's promise; one that throws costs
  // its line only. Each stand-in reaches its own report sites, and each
  // site is reached.
  let runHook
  try {
    ;({ runHook } = await import(join(dirname(SHIM), "common.ts")))
  } catch (err) {
    fail(`cannot import the common.ts beside ${SHIM}: ${shown(err)}`)
  }
  const cases = [
    // name, interpreter, budget, envelope keys, reports
    ["cannot be spawned", unspawnable, 10_000, {}, 1],
    ["outlives the timeout", slow, SHORT_TIMEOUT_MS, {}, 1],
    ["cannot run", missingPython, 10_000, {}, 1],
    ["exits non-zero with text on stderr", failing, 10_000, {}, 2],
    ["writes non-JSON stdout", garbled, 10_000, {}, 1],
    ["envelope cannot be written", diesImmediately(), 10_000, { call_id: UNSERIALIZABLE_CALL_ID }, 1],
  ]
  const before = uncaught.length
  const outcomes = {}
  for (const [name, python, budget, keys, reports] of cases) {
    let calls = 0
    let answer
    let pending
    try {
      answer = await Promise.race([
        runHook(python, "log_write", { harness: "opencode", ...keys }, budget, () => {
          calls += 1
          throw new Error("the reporter threw")
        }),
        new Promise((r) => {
          pending = setTimeout(() => r("still pending"), budget + 3000)
        }),
      ])
    } catch (err) {
      answer = `rejected: ${shown(err)}`
    } finally {
      clearTimeout(pending)
    }
    await settle()
    outcomes[name] = { answer, calls, ok: answer === null && calls === reports }
  }
  check(
    "runHook given a reporting function that throws resolves with nothing and raises nothing",
    Object.values(outcomes).every((o) => o.ok) && uncaught.length === before,
    `${JSON.stringify(outcomes)} uncaught=${uncaught.slice(before).map(shown).join("; ")}`,
  )
}

{
  // `common.ts` reads `OPENPHYSICS_HOOK_DEBUG` when it loads, and this
  // process removed it before the import: a second Node process, started
  // with it set, imports the plugin and prints the entries it logged.
  const script = join(dir, "debug-child.mjs")
  writeFileSync(
    script,
    [
      "const [shim, directory, python] = process.argv.slice(2)",
      "const { OpenPhysicsPlugin } = await import(shim)",
      "const logged = []",
      "const client = {",
      '  session: { get: async () => ({ data: { id: "ses_main", parentID: null } }) },',
      "  app: { log: async (args) => { logged.push(args) } },",
      "}",
      "const hooks = await OpenPhysicsPlugin({ directory, worktree: directory, client }, { python })",
      'await hooks["tool.execute.after"](',
      '  { tool: "write", sessionID: "ses_main", callID: "call_d", args: { filePath: "/tmp/notes.md" } },',
      '  { title: "notes.md", output: "", metadata: {} },',
      ")",
      "process.stdout.write(JSON.stringify(logged), () => process.exit(0))",
      "",
    ].join("\n"),
  )
  const ran = childProcess.spawnSync(process.execPath, [script, SHIM, dir, missingPython], {
    env: { ...process.env, OPENPHYSICS_HOOK_DEBUG: "1" },
    encoding: "utf8",
    timeout: 60_000,
  })
  let logged = []
  try {
    logged = JSON.parse(ran.stdout)
  } catch {}
  const lines = String(ran.stderr ?? "").split("\n")
  const message = String(logged[0]?.body?.message ?? "")
  check(
    "in a process started with OPENPHYSICS_HOOK_DEBUG=1 the warning is logged and on stderr too",
    logged.length === 1 && unprefixed(message).startsWith("hook log_write failed to run under") && lines.includes(message),
    JSON.stringify({ status: ran.status, logged, stderr: ran.stderr ?? null, error: ran.error ? shown(ran.error) : null }),
  )
  if (Array.isArray(logged)) everyLogged.push(...logged)
}

{
  // OpenCode 1's log line shows an entry's message and not its service, so
  // the message is what says where the line comes from.
  const bare = everyLogged.filter((entry) => !String(entry?.body?.message).startsWith(PREFIX))
  check(
    `every message the plugin logs begins with "${PREFIX}"`,
    everyLogged.length > 0 && bare.length === 0,
    `${everyLogged.length} logged; without the prefix: ${JSON.stringify(bare.map((entry) => entry?.body?.message))}`,
  )
}

await settle()
reachedEnd = true
console.log()
if (uncaught.length) {
  console.log(`UNCAUGHT (${uncaught.length}): ${uncaught.map(shown).join("; ")}`)
}
// The summary of a run that reached its end: the number of failed checks,
// then their labels.
if (failures.length || uncaught.length) {
  finish(`FAILED: ${failures.length}${DETAIL_SEPARATOR}${failures.join("; ")}`, 1)
} else {
  finish("all shim runtime checks passed", 0)
}
