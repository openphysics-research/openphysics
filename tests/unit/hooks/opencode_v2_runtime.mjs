/**
 * Executable checks for the packaged OpenCode 2 plugin, run under Node.
 *
 * `test_opencode_shim.py` reads the plugin as text; this runs it. Node strips
 * TypeScript types on import, so the shipped `v2/server.ts` and the
 * `common.ts` it imports are what load here — no build step, no
 * `node_modules`, and no OpenCode. The context handed to `setup` is a fake with
 * the shapes of `@opencode/plugin` 2.1.2: `tool.hook`, `session.hook`,
 * `session.get` (which **rejects** for an id it does not know, as OpenCode 2's
 * does), `event.subscribe` as an async generator honouring its abort signal —
 * or one that fails once, or one that completes as soon as it is drained —
 * `location` (with an optional `workspaceID`) and `options`. The interpreter is a shell stand-in that records
 * the module it was asked to run and the envelope it was handed.
 *
 * No check waits a fixed time. `node:child_process`'s `spawn` is wrapped (and
 * the wrapper synced into the ESM binding `common.ts` imports) to count the
 * hook children still running and to keep every child for the dead-child
 * check's stimulus proof, and the fake stream reports when the plugin has
 * handled every queued event and asked for the next one; `quiet()` polls
 * both, bounded by a deadline, so a check reads the spawn log once every
 * spawn its events caused has finished.
 *
 * Five timer calls are wrapped too, before the plugin is imported: the global
 * `setTimeout` (and `promisify(setTimeout)`, which resolves to the wrapped
 * `node:timers/promises` one), `node:timers`' `setTimeout`,
 * `node:timers/promises`' `setTimeout` and `scheduler.wait`, and
 * `AbortSignal.timeout`. A check reads the delay of every call of those five
 * made while it ran: the spawn budget is held by what the plugin schedules,
 * where a bound on elapsed time would have to leave room for load. A timer
 * made another way (`setInterval`, a `setImmediate` poll, a timer of another
 * module's own) is not read.
 *
 * Usage: `node opencode_v2_runtime.mjs [path/to/v2/server.ts]`. Prints one line
 * per check, then a closing line when every check passed. Exits 1 if a check
 * fails or an uncaught error is recorded while the checks run. A run that
 * cannot reach its end prints one `FAILED:` line saying why and exits 1: the
 * plugin cannot be imported or exports no `setup`, a label holds the detail
 * separator, or the harness's own code throws.
 */

import childProcess from "node:child_process"
import { AsyncLocalStorage } from "node:async_hooks"
import timers from "node:timers"
import timersPromises from "node:timers/promises"
import { chmodSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs"
import { syncBuiltinESMExports } from "node:module"
import { homedir, tmpdir } from "node:os"
import { join, resolve } from "node:path"
import { fileURLToPath } from "node:url"
import { promisify } from "node:util"

const HERE = fileURLToPath(new URL(".", import.meta.url))
const SERVER =
  process.argv[2] ??
  resolve(HERE, "../../../src/openphysics/hooks/_shim/opencode/v2/server.ts")

// Every `OPENPHYSICS_HOOK_*` variable, removed before the plugin is imported so
// an inherited one cannot change what a check sees; `start()` sets the ones a
// check needs for itself.
for (const name of Object.keys(process.env)) {
  if (name.toUpperCase().startsWith("OPENPHYSICS_HOOK_")) delete process.env[name]
}

/**
 * The timers the plugin sets. Inside `timerScope.run(delays, body)` every call
 * of the five wrapped timer functions from `body`'s asynchronous context, the
 * plugin instances `body` starts included, appends its delay to `delays`. A
 * late call by a plugin instance an earlier check started goes into that
 * check's own record when the check ran in a scope, and is recorded nowhere
 * when it did not. The harness's own waits call `realSetTimeout`. The
 * wrapped `node:timers` and `node:timers/promises` functions reach the
 * plugin's named imports through the `syncBuiltinESMExports()` call below,
 * made before the plugin is imported.
 */
const timerScope = new AsyncLocalStorage()
const recordDelay = (delay) => timerScope.getStore()?.push(delay)
const realPromisedTimeout = timersPromises.setTimeout
timersPromises.setTimeout = function (delay, ...args) {
  recordDelay(delay)
  return realPromisedTimeout.call(this, delay, ...args)
}
const realWait = timersPromises.scheduler.wait
timersPromises.scheduler.wait = function (delay, ...args) {
  recordDelay(delay)
  return realWait.call(this, delay, ...args)
}
const realSetTimeout = globalThis.setTimeout
globalThis.setTimeout = function (callback, delay, ...args) {
  recordDelay(delay)
  return realSetTimeout.call(this, callback, delay, ...args)
}
// What `promisify(setTimeout)` returns, as it does for the real one.
Object.defineProperty(globalThis.setTimeout, promisify.custom, { value: timersPromises.setTimeout })
timers.setTimeout = globalThis.setTimeout
const realAbortTimeout = AbortSignal.timeout
AbortSignal.timeout = function (delay) {
  recordDelay(delay)
  return realAbortTimeout.call(this, delay)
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

// Nothing in the OpenCode service catches an uncaught exception or an
// unhandled rejection, so any entry here is a service that would have died.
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

const dir = mkdtempSync(join(tmpdir(), "opencode-v2-"))
const project = join(dir, "project")
const elsewhere = join(dir, "elsewhere")
const log = join(dir, "spawned.log")
const freshFlag = join(dir, "fresh")
const REMINDER = "READ-THE-ROLE-FILES"
const STAMP = "stamped-by-pre_call"
writeFileSync(log, "")

/**
 * A stand-in interpreter: records `<module>\t<envelope>` and answers as the
 * real modules do — `pre_call` with an `updatedInput`, `session_read_reminder`
 * with the reminder while the fresh flag exists.
 */
function recorder() {
  const path = join(dir, "recorder.sh")
  writeFileSync(
    path,
    [
      "#!/bin/sh",
      'envelope=$(cat)',
      `printf '%s\\t%s\\n' "$3" "$envelope" >> ${JSON.stringify(log)}`,
      'case "$3" in',
      `  openphysics.hooks.pre_call) printf '%s\\n' '{"hookSpecificOutput":{"hookEventName":"PreToolUse","updatedInput":{"subagent_session_id":"${STAMP}"}}}' ;;`,
      `  openphysics.hooks.session_read_reminder) if [ -e ${JSON.stringify(freshFlag)} ]; then printf '%s\\n' '{"hookSpecificOutput":{"hookEventName":"UserPromptSubmit","additionalContext":"${REMINDER}"}}'; fi ;;`,
      "esac",
      "",
    ].join("\n"),
  )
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

const RECORDER = recorder()

/** Every recorded spawn, oldest first, as `{module, envelope}`. */
function spawned() {
  return readFileSync(log, "utf8")
    .split("\n")
    .filter(Boolean)
    .map((line) => {
      const tab = line.indexOf("\t")
      const module = line.slice(0, tab).replace("openphysics.hooks.", "")
      let envelope = null
      try {
        envelope = JSON.parse(line.slice(tab + 1))
      } catch {}
      return { module, envelope }
    })
}
const modules = () => spawned().map((s) => s.module)
const resetLog = () => writeFileSync(log, "")
const setFresh = (on) => (on ? writeFileSync(freshFlag, "") : rmSync(freshFlag, { force: true }))

/** Hook children spawned and not yet closed. */
let inflight = 0
const live = new Set()
/** Every hook child spawned, oldest first. */
const children = []
{
  const realSpawn = childProcess.spawn
  childProcess.spawn = function (...args) {
    const child = realSpawn.apply(this, args)
    inflight += 1
    live.add(child)
    children.push(child)
    let finished = false
    const finish = () => {
      if (finished) return
      finished = true
      inflight -= 1
      live.delete(child)
    }
    child.once("close", finish)
    child.once("error", finish)
    return child
  }
  syncBuiltinESMExports()
}

const tick = () => new Promise((r) => setImmediate(r))
const QUIET_DEADLINE_MS = 20_000

/**
 * Resolves once `stream` (when given) has handed the plugin every queued event
 * and the plugin has asked for the next one, and no hook child is running —
 * or at the deadline, which a check then fails on. Two macrotask turns after
 * that let a closed child's trailing stdio events and a rejected detached
 * promise surface before the check reads anything.
 */
async function quiet(stream) {
  const deadline = Date.now() + QUIET_DEADLINE_MS
  while (Date.now() < deadline) {
    if ((!stream || stream.drained()) && inflight === 0) break
    await new Promise((r) => realSetTimeout(r, 5))
  }
  await tick()
  await tick()
}

/** Polls `predicate` until it holds or the deadline passes; returns its last value. */
async function until(predicate, deadlineMs = QUIET_DEADLINE_MS) {
  const deadline = Date.now() + deadlineMs
  while (!predicate() && Date.now() < deadline) await new Promise((r) => realSetTimeout(r, 5))
  return predicate()
}

let plugin
try {
  ;({ default: plugin } = await import(SERVER))
} catch (err) {
  fail(`cannot import ${SERVER}: ${shown(err)}`)
}
if (typeof plugin?.setup !== "function") fail(`${SERVER} default-exports no plugin with a setup function`)

let seq = 0
function event(type, data, extra = {}) {
  seq += 1
  return {
    id: `evt_${String(seq).padStart(6, "0")}`,
    created: Date.now(),
    type,
    durable: { aggregateID: data.sessionID, seq, version: 1 },
    data,
    ...extra,
  }
}
const createdEvent = (sessionID, directory, parentID, workspaceID) => {
  const location = workspaceID ? { directory, workspaceID } : { directory }
  return event(
    "session.created",
    {
      sessionID,
      projectID: "global",
      location,
      subpath: "",
      slug: "probe",
      version: "2.1.2",
      ...(parentID ? { parentID } : {}),
    },
    { location },
  )
}
const execEvent = (kind, sessionID, extra = {}) => event(`session.execution.${kind}`, { sessionID, ...extra })
const sessionInfo = (id, directory, extra = {}) => ({
  id,
  projectID: "global",
  location: { directory },
  time: { created: 0, updated: 0 },
  ...extra,
})

/**
 * Starts the plugin against a fake context. `store` maps a session id to the
 * `Session.Info` that `session.get` answers with; an id it lacks rejects.
 * `stream` picks the subscription's behaviour: `"live"` waits for events until
 * aborted, `"failsOnce"` makes the first subscription throw on its first read,
 * `"completes"` ends every subscription once its queue is drained, and
 * `"scripted"` takes subscription n's behaviour from `script[n]`: `"fail"`
 * throws on its first read, `"live"` waits for events until `stream.fail()`
 * makes it throw. Failures carry `label` in their message. `refuse` names
 * hooks whose registration rejects; `get` replaces the lookup; `timeoutMs`
 * and `streamStableMs` set the plugin's spawn budget and stream-streak
 * threshold for this instance; `options` joins the plugin's options. A
 * scripted `"complete"` subscription ends once drained, and `stream.end()`
 * ends a live one.
 */
async function start(
  store,
  {
    python = RECORDER,
    directory = project,
    workspaceID,
    stream: mode = "live",
    script = [],
    label = "the stream was reset",
    refuse = [],
    get,
    timeoutMs,
    streamStableMs,
    options = {},
  } = {},
) {
  const hooks = { tool: {}, session: {} }
  /** Hook names in the order the plugin registered them, refused ones included. */
  const order = []
  const lookups = []
  const queue = []
  const stream = {
    subscribed: 0,
    /** When each subscription was made, in epoch ms. */
    times: [],
    /** Subscriptions that ended without an abort. */
    completions: 0,
    closed: false,
    waiting: false,
    /** Every queued event handed over and the next one asked for, or no stream left to hand them to. */
    drained: () => stream.closed || (queue.length === 0 && stream.waiting),
    broken: false,
    /** Subscriptions that threw. */
    failures: 0,
    ended: false,
    /** Makes the live subscription complete on its next read. */
    end: () => {
      stream.ended = true
      wake?.()
    },
    /** Makes the live subscription throw on its next read. */
    fail: () => {
      stream.broken = true
      wake?.()
    },
  }
  let wake = null
  const subscribe = ({ signal } = {}) => {
    stream.subscribed += 1
    stream.times.push(Date.now())
    stream.since = performance.now()
    const scripted = mode === "scripted" ? (script[stream.subscribed - 1] ?? "live") : undefined
    if ((mode === "failsOnce" && stream.subscribed === 1) || scripted === "fail") {
      return (async function* () {
        stream.failures += 1
        throw new Error(label)
      })()
    }
    stream.broken = false
    stream.ended = false
    if (mode === "completes" || scripted === "complete") {
      return (async function* () {
        while (queue.length) yield queue.shift()
        // Completes on a later macrotask, so a loop that resubscribes without
        // waiting shows up as subscriptions rather than starving the harness.
        await tick()
        stream.completions += 1
      })()
    }
    return (async function* () {
      try {
        while (!signal?.aborted) {
          if (queue.length) {
            yield queue.shift()
            continue
          }
          stream.waiting = true
          await new Promise((r) => {
            const done = () => {
              signal?.removeEventListener("abort", done)
              r()
            }
            wake = done
            signal?.addEventListener("abort", done, { once: true })
          })
          stream.waiting = false
          wake = null
          if (stream.broken) {
            stream.failures += 1
            throw new Error(label)
          }
          if (stream.ended) {
            stream.completions += 1
            return
          }
        }
      } finally {
        stream.waiting = false
        stream.closed = true
      }
    })()
  }
  const registration = { dispose: async () => {} }
  const ctx = {
    location: {
      directory,
      ...(workspaceID ? { workspaceID } : {}),
      project: { id: "global", directory, canonical: directory },
    },
    options: { ...(python ? { python } : {}), ...options },
    tool: {
      hook: async (name, callback) => {
        order.push(name)
        if (refuse.includes(name)) throw new Error(`the host refused ${name}`)
        hooks.tool[name] = callback
        return registration
      },
    },
    session: {
      hook: async (name, callback) => {
        order.push(name)
        if (refuse.includes(name)) throw new Error(`the host refused ${name}`)
        hooks.session[name] = callback
        return registration
      },
      get: ({ sessionID }) => {
        lookups.push(sessionID)
        if (get) return get(sessionID)
        const info = store[sessionID]
        return info ? Promise.resolve(info) : Promise.reject(new Error(`Session not found: ${sessionID}`))
      },
    },
    event: { subscribe },
  }
  // The plugin reads both variables once, in `setup`.
  const overrides = { OPENPHYSICS_HOOK_TIMEOUT_MS: timeoutMs, OPENPHYSICS_HOOK_STREAM_STABLE_MS: streamStableMs }
  const saved = Object.fromEntries(Object.keys(overrides).map((name) => [name, process.env[name]]))
  for (const [name, value] of Object.entries(overrides)) if (value) process.env[name] = String(value)
  let cleanup
  let setupError
  try {
    cleanup = await plugin.setup(ctx)
  } catch (err) {
    setupError = err
  } finally {
    for (const [name, value] of Object.entries(saved)) {
      if (value === undefined) delete process.env[name]
      else process.env[name] = value
    }
  }
  /** Queues events without waiting for the plugin to handle them. */
  const push = (...events) => {
    queue.push(...events)
    wake?.()
  }
  const emit = async (...events) => {
    queue.push(...events)
    wake?.()
    await quiet(stream)
  }
  const prompt = async (sessionID, messageID, delivery = "steer") => {
    const e = { sessionID, messageID, prompt: { text: "hello", files: [] }, delivery }
    await hooks.session.prompt(e)
    return e
  }
  const request = async (sessionID) => {
    const e = {
      sessionID,
      agent: "build",
      model: { id: "m", providerID: "p" },
      system: [{ type: "text", text: "base" }],
      messages: [],
      options: {},
      tools: {},
    }
    await hooks.session.context(e)
    return e
  }
  /** The reminder parts a request carried beyond the base system part. */
  const delivered = (e) => e.system.slice(1)
  const lookupsOf = (id) => lookups.filter((l) => l === id).length
  return { hooks, order, setupError, lookups, lookupsOf, stream, push, emit, prompt, request, delivered, cleanup }
}

/**
 * A lookup over `store` that fails by throwing before it returns a promise.
 * The cases built on it need a failing lookup and are about something else,
 * so their failure must not be one the rejection mutant turns into an answer.
 */
const throwingGet = (store) => (id) => {
  const info = store[id]
  if (!info) throw new Error(`Session not found: ${id}`)
  return Promise.resolve(info)
}

/** `"resolved"` or `"rejected: <error>"` for one hook call. */
const outcome = (call) =>
  Promise.resolve()
    .then(call)
    .then(
      () => "resolved",
      (err) => `rejected: ${String(err)}`,
    )

/**
 * How long a hook may take to count as answering "at once" while another
 * lookup hangs. Far below the plugin's 15 s lookup deadline, so a hook that
 * waited on that lookup still reads as pending. Each of those checks also
 * counts the lookups of its own session, which must be none: a hook that
 * looks its session up fails on that count whatever the time it took.
 */
const AT_ONCE_MS = 5000

/** The spawn budget the bounded-lookup and failure-path checks give the plugin. */
const HOOK_BUDGET_MS = 500

/**
 * How long a hook given `HOOK_BUDGET_MS` may take before it reads as pending:
 * the budget, plus the room an "at once" answer has. A hook that nothing
 * bounds, waiting on a lookup that never settles or on the stand-in that
 * sleeps 30 s, still reads as pending. That the plugin holds to the budget is
 * read from the timers it sets (`onBudget`).
 */
const WITHIN_BUDGET_MS = HOOK_BUDGET_MS + AT_ONCE_MS

/** The plugin set at least one timer, and each carries `HOOK_BUDGET_MS`. */
const onBudget = (delays) => delays.length > 0 && delays.every((delay) => delay === HOOK_BUDGET_MS)

/** `"resolved"`, `"rejected: …"`, or `"pending"` when `call` is still running after `ms`. */
function within(ms, call) {
  return Promise.race([outcome(call), new Promise((r) => realSetTimeout(() => r("pending"), ms))])
}

/** Every line `body` writes to stderr while it runs, alongside its own result. */
async function capturingStderr(body) {
  const written = []
  const realWrite = process.stderr.write
  process.stderr.write = function (chunk, ...rest) {
    written.push(String(chunk))
    return realWrite.call(this, chunk, ...rest)
  }
  try {
    await body(written)
  } finally {
    process.stderr.write = realWrite
  }
}

// --- registration ------------------------------------------------------------

{
  check(
    "the module default-exports { id: 'openphysics', setup }",
    plugin?.id === "openphysics" && typeof plugin?.setup === "function",
  )
  const p = await start({})
  await until(() => p.stream.subscribed === 1)
  check(
    "setup registers both tool hooks, the prompt and context hooks, and subscribes",
    typeof p.hooks.tool["execute.before"] === "function" &&
      typeof p.hooks.tool["execute.after"] === "function" &&
      typeof p.hooks.session.prompt === "function" &&
      typeof p.hooks.session.context === "function" &&
      p.stream.subscribed === 1,
    JSON.stringify({ tool: Object.keys(p.hooks.tool), session: Object.keys(p.hooks.session), subscribed: p.stream.subscribed }),
  )
  await p.cleanup?.()

  const inert = await start({}, { python: "" })
  await quiet()
  check(
    "with no interpreter, setup registers nothing and does not subscribe",
    Object.keys(inert.hooks.tool).length === 0 &&
      Object.keys(inert.hooks.session).length === 0 &&
      inert.stream.subscribed === 0 &&
      inert.cleanup === undefined,
  )
}

{
  const p = await start({})
  check("execute.before registers first", p.order[0] === "execute.before", JSON.stringify(p.order))
  await p.cleanup?.()

  resetLog()
  let refusals = 0
  let refused
  await capturingStderr(async (written) => {
    refused = await start({}, { refuse: ["execute.after", "prompt", "context"] })
    refusals = written.filter((line) => line.includes("registration was refused")).length
  })
  let stamped = false
  if (!refused.setupError && refused.hooks.tool["execute.before"]) {
    const input = {}
    await refused.hooks.tool["execute.before"]({
      tool: "openphysics_comm_get_brief",
      sessionID: "ses_main",
      agent: "build",
      messageID: "msg_1",
      id: "call_r",
      input,
    })
    stamped = input.subagent_session_id === STAMP
  }
  check(
    "a host that refuses the later registrations leaves setup resolved with execute.before registered, the stamp lands, and each refusal is warned",
    refusals === 3 &&
      refused.setupError === undefined &&
      Object.keys(refused.hooks.tool).join(",") === "execute.before" &&
      Object.keys(refused.hooks.session).length === 0 &&
      stamped,
    JSON.stringify({
      setupError: refused.setupError ? String(refused.setupError) : null,
      tool: Object.keys(refused.hooks.tool),
      session: Object.keys(refused.hooks.session),
      stamped,
      refusals,
    }),
  )
  await refused.cleanup?.()
}

// --- pre_call's updatedInput lands in e.input, in place ----------------------

{
  resetLog()
  const p = await start({ ses_main: sessionInfo("ses_main", project) })
  const input = { target_id: "t1" }
  const e = {
    tool: "openphysics_comm_get_brief",
    sessionID: "ses_main",
    agent: "build",
    messageID: "msg_1",
    id: "call_1",
    input,
  }
  await p.hooks.tool["execute.before"](e)
  const [pre] = spawned()
  check(
    "pre_call's updatedInput is applied key by key onto the event's own input",
    e.input === input && input.subagent_session_id === STAMP && input.target_id === "t1",
    JSON.stringify(input),
  )
  check(
    "the PreToolUse envelope carries the input, the call id and the calling session",
    pre?.module === "pre_call" &&
      pre.envelope?.hook_event_name === "PreToolUse" &&
      pre.envelope?.tool_name === "openphysics_comm_get_brief" &&
      pre.envelope?.tool_input?.target_id === "t1" &&
      pre.envelope?.call_id === "call_1" &&
      pre.envelope?.agent_id === "ses_main" &&
      pre.envelope?.session_id === "ses_main" &&
      pre.envelope?.parent_session_id === null &&
      pre.envelope?.harness === "opencode" &&
      pre.envelope?.cwd === project,
    JSON.stringify(pre ?? null),
  )
  resetLog()
  await p.hooks.tool["execute.before"]({ ...e, tool: "openphysics_workflow_get_status", input: {} })
  check(
    "workflow.get_status runs pre_call and main_identity",
    modules().sort().join(",") === "main_identity,pre_call",
    JSON.stringify(modules()),
  )
  resetLog()
  await p.hooks.tool["execute.before"]({ ...e, tool: "shell", input: { command: "ls" } })
  check("a tool outside both sets spawns nothing", modules().length === 0, JSON.stringify(modules()))

  // This instance's interpreter answers with the stamp and logs nothing: the
  // prompt below finishes only when its lookup times out, possibly after the
  // checks that follow have started reading the spawn log.
  const unlogged = interpreter(
    "unlogged.sh",
    `cat >/dev/null\nprintf '%s\\n' '{"hookSpecificOutput":{"hookEventName":"PreToolUse","updatedInput":{"subagent_session_id":"${STAMP}"}}}'`,
  )
  const hung = await start({}, { python: unlogged, get: () => new Promise(() => {}) })
  const waiting = hung.prompt("ses_waits", "msg_w") // its lookup never settles
  waiting.catch(() => {})
  const unknownCall = { ...e, sessionID: "ses_unmapped", input: {} }
  const landed = await within(AT_ONCE_MS, () => hung.hooks.tool["execute.before"](unknownCall))
  check(
    "an attributed call for a session the map does not know is stamped at once, with no lookup, while another lookup hangs",
    landed === "resolved" && unknownCall.input.subagent_session_id === STAMP && hung.lookupsOf("ses_unmapped") === 0,
    `${landed} ${JSON.stringify(unknownCall.input)} lookups=${hung.lookupsOf("ses_unmapped")}`,
  )
  const logged = await within(AT_ONCE_MS, () =>
    hung.hooks.tool["execute.after"]({
      ...e,
      sessionID: "ses_unmapped_writer",
      tool: "write",
      input: { path: "n.txt", content: "n" },
      status: "completed",
      result: { output: { operation: "write", target: join(project, "n.txt"), resource: "n.txt", existed: false }, content: [] },
    }),
  )
  check(
    "a file-tool call for a session the map does not know is logged at once, with no lookup, while another lookup hangs",
    logged === "resolved" && hung.lookupsOf("ses_unmapped_writer") === 0,
    `${logged} lookups=${hung.lookupsOf("ses_unmapped_writer")}`,
  )
  await hung.cleanup()

  const absent = { ...e, input: undefined }
  const empty = { ...e, input: null }
  await p.hooks.tool["execute.before"](absent)
  await p.hooks.tool["execute.before"](empty)
  check(
    "an attributed call whose input is undefined or null gets the stamp as its input",
    absent.input?.subagent_session_id === STAMP && empty.input?.subagent_session_id === STAMP,
    JSON.stringify({ absent: absent.input ?? null, empty: empty.input ?? null }),
  )
  resetLog()
  const identity = { ...e, tool: "openphysics_workflow_get_status", input: undefined }
  await p.hooks.tool["execute.before"](identity)
  check(
    "an identity call with no input still runs pre_call and main_identity",
    modules().sort().join(",") === "main_identity,pre_call",
    `${JSON.stringify(modules())} ${JSON.stringify(identity.input ?? null)}`,
  )
  await p.cleanup()
}

{
  resetLog()
  const p = await start({})
  await p.emit(createdEvent("ses_sub", project, "ses_main"))
  await p.hooks.tool["execute.before"]({
    tool: "openphysics_comm_get_brief",
    sessionID: "ses_sub",
    agent: "explore",
    messageID: "msg_2",
    id: "call_2",
    input: {},
  })
  const [pre] = spawned()
  check(
    "a child's PreToolUse envelope carries its parent and its own id as the agent id",
    pre?.envelope?.parent_session_id === "ses_main" &&
      pre.envelope?.session_id === "ses_sub" &&
      pre.envelope?.agent_id === "ses_sub",
    JSON.stringify(pre ?? null),
  )
  await p.cleanup()
}

// --- a large envelope to a dead child must not kill the service --------------

{
  // A 4 MiB envelope, far past what the child's stdin socket absorbs in one
  // write, so the stream errors whether the child dies before the write starts
  // or while it is pending.
  const dies = diesImmediately()
  const p = await start({ ses_main: sessionInfo("ses_main", project) }, { python: dies })
  const input = { summary: "x".repeat(DEAD_CHILD_ENVELOPE_BYTES) }
  const before = uncaught.length
  await p.hooks.tool["execute.before"]({
    tool: "openphysics_comm_write_report",
    sessionID: "ses_main",
    agent: "build",
    messageID: "msg_1",
    id: "call_big",
    input,
  })
  await quiet()
  // The stimulus first: the stream of the one child the hook spawned errored.
  // The child's `close` does not wait for its stdin, so the error is waited
  // for, and one tick more lets an unheard one surface before the next check.
  const stood = () => children.filter((child) => child.spawnfile === dies)
  const errored = await until(() => stood().length === 1 && Boolean(stood()[0].stdin?.errored), 2000)
  await tick()
  check(
    "the stimulus holds: the stdin stream of the hook's child errored",
    errored,
    stood().length === 1 ? `errored=${String(stood()[0].stdin?.errored ?? null)}` : `${stood().length} children`,
  )
  check(
    "a 4 MiB envelope to a child that never reads stdin raises no uncaught error",
    uncaught.length === before,
    uncaught.slice(before).map((err) => String(err)).join("; "),
  )
  check(
    "and the hook leaves the tool input untouched when the module cannot run",
    input.subagent_session_id === undefined,
  )
  await p.cleanup()
}

// --- session scope: foreign sessions, lookups, verdict caching ---------------

{
  resetLog()
  const p = await start({
    ses_far: sessionInfo("ses_far", elsewhere),
    ses_unseen: sessionInfo("ses_unseen", elsewhere),
    ses_old: sessionInfo("ses_old", project),
  })
  await p.emit(createdEvent("ses_far", elsewhere))
  await p.emit(execEvent("succeeded", "ses_far"))
  await p.emit(execEvent("succeeded", "ses_far"))
  check(
    "a foreign-location session.created is cached as foreign: its execution events post nothing and cost no lookup",
    modules().length === 0 && p.lookupsOf("ses_far") === 0,
    `${JSON.stringify(modules())} lookups=${p.lookupsOf("ses_far")}`,
  )
  await p.emit(execEvent("succeeded", "ses_unseen"))
  await p.emit(execEvent("succeeded", "ses_unseen"))
  check(
    "an execution event for an unseen session of another directory resolves once and caches the foreign verdict",
    modules().length === 0 && p.lookupsOf("ses_unseen") === 1,
    `${JSON.stringify(modules())} lookups=${p.lookupsOf("ses_unseen")}`,
  )
  resetLog()
  await p.emit(execEvent("succeeded", "ses_old"))
  await p.emit(execEvent("succeeded", "ses_old"))
  check(
    "an execution event for an unseen session of this directory resolves once and routes",
    modules().join(",") === "turn_end,turn_end" && p.lookupsOf("ses_old") === 1,
    `${JSON.stringify(modules())} lookups=${p.lookupsOf("ses_old")}`,
  )
  await p.cleanup()
}

{
  resetLog()
  const p = await start({
    ses_liar: { ...sessionInfo("ses_other", project) },
    ses_blank: { location: { directory: project } },
  })
  await p.emit(execEvent("succeeded", "ses_liar"), execEvent("succeeded", "ses_blank"))
  await p.emit(execEvent("succeeded", "ses_liar"), execEvent("succeeded", "ses_blank"))
  check(
    "a session.get answering with another record is neither adopted nor cached",
    modules().length === 0 && p.lookupsOf("ses_liar") === 2 && p.lookupsOf("ses_blank") === 2,
    `${JSON.stringify(modules())} lookups liar=${p.lookupsOf("ses_liar")} blank=${p.lookupsOf("ses_blank")}`,
  )
  resetLog()
  await p.emit(execEvent("succeeded", "ses_ghost"))
  await p.emit(execEvent("succeeded", "ses_ghost"))
  await p.prompt("ses_ghost", "msg_g1")
  await p.prompt("ses_ghost", "msg_g2")
  check(
    "a rejected session.get is retried, not cached",
    p.lookupsOf("ses_ghost") === 4,
    `lookups=${p.lookupsOf("ses_ghost")}`,
  )
  check(
    "an unknown session's execution events post nothing; its prompts route as parentless",
    modules().filter((m) => m === "turn_end" || m === "subagent_stop").length === 0 &&
      modules().filter((m) => m === "turn_start").length === 2,
    JSON.stringify(modules()),
  )
  await p.cleanup()
}

{
  // A lookup's answer never lands over an entry the map wrote while it was in
  // flight: the child's creation event arrives during a failing prompt lookup.
  setFresh(true)
  resetLog()
  let release
  const gate = new Promise((_, reject) => {
    release = () => reject(new Error("Session not found: ses_race"))
  })
  gate.catch(() => {})
  const p = await start({}, { get: (id) => (id === "ses_race" ? gate : Promise.reject(new Error(`Session not found: ${id}`))) })
  const prompting = p.prompt("ses_race", "msg_1")
  await until(() => p.lookupsOf("ses_race") === 1)
  await p.emit(createdEvent("ses_race", project, "ses_top"))
  release()
  await prompting
  const request = await p.request("ses_race")
  const promptPosts = modules()
  resetLog()
  await p.emit(execEvent("succeeded", "ses_race"))
  check(
    "a child's session.created that arrives during a failing prompt-time lookup keeps the child",
    promptPosts.length === 0 && p.delivered(request).length === 0 && modules().join(",") === "subagent_stop",
    `prompt=${JSON.stringify(promptPosts)} delivered=${p.delivered(request).length} end=${JSON.stringify(modules())}`,
  )
  await p.cleanup()
}

{
  // A session.deleted that arrives during a detached event-path lookup.
  resetLog()
  let release
  const gate = new Promise((done) => {
    release = () => done(sessionInfo("ses_gone", project))
  })
  const p = await start({}, { get: (id) => (id === "ses_gone" ? gate : Promise.reject(new Error(`Session not found: ${id}`))) })
  p.push(execEvent("succeeded", "ses_gone"))
  await until(() => p.lookupsOf("ses_gone") === 1)
  p.push(event("session.deleted", { sessionID: "ses_gone" }))
  await until(() => p.stream.drained(), 1000)
  release()
  await quiet(p.stream)
  const afterDelete = modules().length
  resetLog()
  await p.emit(execEvent("succeeded", "ses_gone"))
  // No entry: the next run end looks the session up again.
  check(
    "a session.deleted during a run-ending event's lookup leaves no entry behind",
    p.lookupsOf("ses_gone") === 2 && modules().join(",") === "turn_end",
    `posted-after-delete=${afterDelete} lookups=${p.lookupsOf("ses_gone")} ${JSON.stringify(modules())}`,
  )
  await p.cleanup()
}

{
  // The unresolved kind, both ways a later lookup can answer.
  resetLog()
  const store = {}
  const p = await start(store, { get: throwingGet(store) })
  await p.prompt("ses_later_ours", "msg_1")
  await p.prompt("ses_later_away", "msg_1")
  store.ses_later_ours = sessionInfo("ses_later_ours", project, { parentID: "ses_p" })
  store.ses_later_away = sessionInfo("ses_later_away", elsewhere)
  resetLog()
  await p.emit(execEvent("succeeded", "ses_later_ours"))
  const stop = spawned()
  check(
    "an unresolved session whose later lookup answers from this directory is adopted with the answer's parentage",
    stop.length === 1 && stop[0].module === "subagent_stop" && stop[0].envelope?.parent_session_id === "ses_p",
    JSON.stringify(stop.map((x) => [x.module, x.envelope?.parent_session_id])),
  )
  resetLog()
  await p.emit(execEvent("succeeded", "ses_later_away"))
  await p.emit(execEvent("succeeded", "ses_later_away"))
  check(
    "an unresolved session whose later lookup names another directory is foreign",
    modules().length === 0 && p.lookupsOf("ses_later_away") === 2,
    `${JSON.stringify(modules())} lookups=${p.lookupsOf("ses_later_away")}`,
  )
  await p.cleanup()
}

{
  // A child adopted by a later lookup between its prompt and its request.
  setFresh(true)
  resetLog()
  const store = {}
  const p = await start(store, { get: throwingGet(store) })
  await p.prompt("ses_kid_late", "msg_1") // the lookup fails: routed as parentless, a reminder owed
  store.ses_kid_late = sessionInfo("ses_kid_late", project, { parentID: "ses_top" })
  await p.prompt("ses_kid_late", "msg_2") // this lookup adopts it as a child
  const request = await p.request("ses_kid_late")
  check(
    "a child adopted by a later lookup between its prompt and its request gets no reminder",
    p.delivered(request).length === 0,
    JSON.stringify(request.system),
  )
  await p.cleanup()
}

{
  // A session cached foreign from its creation event, then seen by the prompt hook.
  resetLog()
  const p = await start({ ses_back: sessionInfo("ses_back", project) })
  await p.emit(createdEvent("ses_back", elsewhere))
  await p.prompt("ses_back", "msg_1")
  await p.emit(execEvent("succeeded", "ses_back"))
  check(
    "a session cached foreign at creation and then seen by the prompt hook becomes ours",
    modules().includes("turn_start") && modules().includes("turn_end"),
    JSON.stringify(modules()),
  )
  await p.cleanup()
}

{
  // A session a hook saw is this directory's even when no lookup resolves it.
  resetLog()
  const p = await start({})
  await p.prompt("ses_seen", "msg_1")
  const opened = modules().includes("turn_start")
  resetLog()
  await p.emit(execEvent("succeeded", "ses_seen"), execEvent("succeeded", "ses_stream_only"))
  check(
    "a session the prompt hook saw but no lookup resolves ends its turn on its run's end; one seen only on the stream posts nothing",
    opened &&
      modules().join(",") === "turn_end" &&
      spawned()[0]?.envelope?.session_id === "ses_seen" &&
      spawned()[0]?.envelope?.parent_session_id === null &&
      p.lookupsOf("ses_stream_only") === 1,
    `opened=${opened} ${JSON.stringify(spawned().map((x) => [x.module, x.envelope?.session_id]))}`,
  )
  await p.cleanup()
}

{
  resetLog()
  const bare = await start({})
  await bare.emit(createdEvent("ses_ws", project, undefined, "wrk_1"))
  await bare.emit(execEvent("succeeded", "ses_ws"))
  const plain = modules().length === 0 && bare.lookupsOf("ses_ws") === 0
  await bare.cleanup()
  resetLog()
  const scoped = await start({}, { workspaceID: "wrk_1" })
  await scoped.emit(createdEvent("ses_nows", project), createdEvent("ses_otherws", project, undefined, "wrk_2"))
  await scoped.emit(execEvent("succeeded", "ses_nows"), execEvent("succeeded", "ses_otherws"))
  const mismatched =
    modules().length === 0 && scoped.lookupsOf("ses_nows") === 0 && scoped.lookupsOf("ses_otherws") === 0
  resetLog()
  await scoped.emit(createdEvent("ses_samews", project, undefined, "wrk_1"))
  await scoped.emit(execEvent("succeeded", "ses_samews"))
  check(
    "a session.created whose workspaceID differs from the plugin's, either one absent, is foreign",
    plain && mismatched,
    JSON.stringify({ plain, mismatched }),
  )
  check("a session.created in the plugin's own workspace is adopted", modules().join(",") === "turn_end", JSON.stringify(modules()))
  await scoped.cleanup()
}

// --- routing by parentage and interrupt reason --------------------------------

{
  resetLog()
  const p = await start({})
  await p.emit(createdEvent("ses_root", project), createdEvent("ses_child", project, "ses_root"))
  await p.emit(execEvent("succeeded", "ses_child"))
  const stop = spawned()
  check(
    "a child's execution event routes to subagent_stop with the child as agent id",
    stop.length === 1 &&
      stop[0].module === "subagent_stop" &&
      stop[0].envelope?.agent_id === "ses_child" &&
      stop[0].envelope?.session_id === "ses_child" &&
      stop[0].envelope?.parent_session_id === "ses_root" &&
      stop[0].envelope?.cwd === project,
    JSON.stringify(stop),
  )
  resetLog()
  await p.emit(execEvent("failed", "ses_root", { error: { type: "unknown", message: "x" } }))
  check(
    "a parentless session's execution event routes to turn_end, its envelope carrying the plugin's directory",
    modules().join(",") === "turn_end" &&
      spawned()[0].envelope?.parent_session_id === null &&
      spawned()[0].envelope?.cwd === project,
    JSON.stringify(modules()),
  )
  resetLog()
  await p.emit(
    execEvent("interrupted", "ses_root", { reason: "superseded" }),
    execEvent("interrupted", "ses_root", { reason: "shutdown" }),
  )
  check("interrupted(superseded) and interrupted(shutdown) post nothing", modules().length === 0, JSON.stringify(modules()))
  resetLog()
  await p.emit(
    execEvent("interrupted", "ses_root", { reason: "user" }),
    execEvent("interrupted", "ses_root", { reason: "inactivity" }),
  )
  check(
    "interrupted(user) and interrupted(inactivity) post turn_end",
    modules().join(",") === "turn_end,turn_end",
    JSON.stringify(modules()),
  )
  resetLog()
  await p.emit(execEvent("interrupted", "ses_root"))
  check("an interrupted event without a reason ends no turn", modules().length === 0, JSON.stringify(modules()))
  await p.cleanup()
}

{
  resetLog()
  const p = await start({
    ses_fork: sessionInfo("ses_fork", project, { fork: { sessionID: "ses_root", boundary: { messageID: "msg_x" } } }),
  })
  await p.emit(createdEvent("ses_fork", project))
  await p.prompt("ses_fork", "msg_f1")
  await p.emit(execEvent("succeeded", "ses_fork"))
  check(
    "a session.created without parentID opens a main session even when Session.Info.fork is set",
    modules().includes("turn_start") && modules().includes("turn_end") && !modules().includes("subagent_stop"),
    JSON.stringify(modules()),
  )
  await p.cleanup()
}

{
  resetLog()
  const p = await start({
    ses_forked: sessionInfo("ses_forked", project, {
      parentID: "ses_root",
      fork: { sessionID: "ses_root", boundary: { messageID: "msg_x" } },
    }),
  })
  await p.prompt("ses_forked", "msg_f2")
  await p.emit(execEvent("succeeded", "ses_forked"))
  check(
    "a fork known only through session.get, with parentID and fork set, is a main session",
    modules().includes("turn_start") &&
      modules().includes("turn_end") &&
      !modules().includes("subagent_stop") &&
      p.lookupsOf("ses_forked") === 1,
    `${JSON.stringify(modules())} lookups=${p.lookupsOf("ses_forked")}`,
  )
  await p.cleanup()
}

{
  resetLog()
  const p = await start({})
  await p.emit(createdEvent("ses_fk", project, "ses_root"))
  await p.emit(event("session.forked", { sessionID: "ses_fk", parentID: "ses_root", boundary: { messageID: "msg_x" } }))
  await p.emit(execEvent("succeeded", "ses_fk"))
  check(
    "session.forked makes an adopted session a main session, whatever its creation event carried",
    modules().join(",") === "turn_end",
    JSON.stringify(modules()),
  )
  await p.cleanup()
}

{
  resetLog()
  const store = { ses_env: sessionInfo("ses_env", project) }
  const p = await start(store)
  const { location: _omitted, ...data } = createdEvent("ses_env", project).data
  await p.emit(event("session.created", data, { location: { directory: project } }))
  await p.emit(execEvent("succeeded", "ses_env"))
  check(
    "a session.created whose location is on the envelope only is adopted from it",
    modules().join(",") === "turn_end" && p.lookupsOf("ses_env") === 0,
    `${JSON.stringify(modules())} lookups=${p.lookupsOf("ses_env")}`,
  )
  resetLog()
  store.ses_env = sessionInfo("ses_env", elsewhere)
  await p.emit(event("session.moved", { sessionID: "ses_env", projectID: "global" }, { location: { directory: elsewhere } }))
  await p.emit(execEvent("succeeded", "ses_env"))
  const out = modules().length === 0
  store.ses_env = sessionInfo("ses_env", project)
  await p.emit(event("session.moved", { sessionID: "ses_env", projectID: "global" }, { location: { directory: project } }))
  await p.emit(execEvent("succeeded", "ses_env"))
  check(
    "a session.moved whose location is on the envelope only moves the session out and back in",
    out && modules().join(",") === "turn_end",
    `out=${out} ${JSON.stringify(modules())}`,
  )
  await p.cleanup()
}

{
  resetLog()
  setFresh(true)
  const store = { ses_mv: sessionInfo("ses_mv", project) }
  const p = await start(store)
  await p.emit(createdEvent("ses_mv", project))
  await p.prompt("ses_mv", "msg_m1")
  resetLog()
  store.ses_mv = sessionInfo("ses_mv", elsewhere)
  await p.emit(event("session.moved", { sessionID: "ses_mv", location: { directory: elsewhere }, projectID: "global" }))
  await p.emit(execEvent("succeeded", "ses_mv"))
  check("session.moved out of the location stops the plugin's posts", modules().length === 0, JSON.stringify(modules()))
  const movedOut = await p.request("ses_mv")
  check("and clears the reminder the session owed", p.delivered(movedOut).length === 0, JSON.stringify(movedOut.system))
  store.ses_mv = sessionInfo("ses_mv", project)
  await p.emit(event("session.moved", { sessionID: "ses_mv", location: { directory: project }, projectID: "global" }))
  await p.emit(execEvent("succeeded", "ses_mv"))
  check("session.moved into the location starts them", modules().join(",") === "turn_end", JSON.stringify(modules()))
  await p.cleanup()
}

{
  // A move into this directory drops a foreign verdict before its lookup, and
  // the lookup is detached: a run end that arrives while it is held open does
  // its own lookup and routes.
  resetLog()
  const store = { ses_mvf: sessionInfo("ses_mvf", project) }
  let held = true
  let release
  const gate = new Promise((done) => {
    release = () => done(sessionInfo("ses_mvf", project))
  })
  const p = await start(store, {
    get: (id) => {
      if (id === "ses_mvf" && held) {
        held = false
        return gate
      }
      const info = store[id]
      return info ? Promise.resolve(info) : Promise.reject(new Error(`Session not found: ${id}`))
    },
  })
  await p.emit(createdEvent("ses_mvf", elsewhere))
  p.push(event("session.moved", { sessionID: "ses_mvf", location: { directory: project }, projectID: "global" }), execEvent("succeeded", "ses_mvf"))
  const routed = await until(() => modules().includes("turn_end"), 3000)
  const pending = !held && p.lookupsOf("ses_mvf") === 2
  release()
  await quiet(p.stream)
  check(
    "a session moved in from a foreign verdict routes its run's end while the move's lookup is still pending",
    routed && pending && modules().join(",") === "turn_end",
    `routed=${routed} pending=${pending} lookups=${p.lookupsOf("ses_mvf")} ${JSON.stringify(modules())}`,
  )
  await p.cleanup()
}

{
  // The move's answer is not written over a later write: the session moves
  // back out while the move-in lookup is in flight.
  resetLog()
  const store = { ses_mvg: sessionInfo("ses_mvg", elsewhere) }
  let held = true
  let release
  const gate = new Promise((done) => {
    release = () => done(sessionInfo("ses_mvg", project))
  })
  const p = await start(store, {
    get: (id) => {
      if (id === "ses_mvg" && held) {
        held = false
        return gate
      }
      const info = store[id]
      return info ? Promise.resolve(info) : Promise.reject(new Error(`Session not found: ${id}`))
    },
  })
  p.push(event("session.moved", { sessionID: "ses_mvg", location: { directory: project }, projectID: "global" }))
  await until(() => p.lookupsOf("ses_mvg") === 1)
  await p.emit(event("session.moved", { sessionID: "ses_mvg", location: { directory: elsewhere }, projectID: "global" }))
  release()
  await quiet(p.stream)
  await p.emit(execEvent("succeeded", "ses_mvg"))
  check(
    "a move-in lookup that answers after the session moved back out writes nothing",
    modules().length === 0 && p.lookupsOf("ses_mvg") === 2,
    `${JSON.stringify(modules())} lookups=${p.lookupsOf("ses_mvg")}`,
  )
  await p.cleanup()
}

{
  resetLog()
  const p = await start({
    ses_kid: sessionInfo("ses_kid", project, { parentID: "ses_root" }),
    ses_top: sessionInfo("ses_top", project),
  })
  await p.prompt("ses_kid", "msg_k1")
  check(
    "a prompt for a child known only through session.get is ignored",
    modules().length === 0 && p.lookupsOf("ses_kid") === 1,
    `${JSON.stringify(modules())} lookups=${p.lookupsOf("ses_kid")}`,
  )
  await p.prompt("ses_top", "msg_t1")
  check(
    "a prompt for a root known only through session.get posts turn_start",
    modules().includes("turn_start"),
    JSON.stringify(modules()),
  )
  await p.emit(execEvent("succeeded", "ses_kid"))
  check(
    "and the lookup's parentage is adopted for its events",
    modules().includes("subagent_stop") && p.lookupsOf("ses_kid") === 1,
    `${JSON.stringify(modules())} lookups=${p.lookupsOf("ses_kid")}`,
  )
  await p.cleanup()
}

// --- the read reminder: one owed flag, delivered by the context hook ----------

{
  setFresh(true)
  resetLog()
  const p = await start({})
  await p.emit(createdEvent("ses_r", project), createdEvent("ses_rc", project, "ses_r"))
  const e = await p.prompt("ses_r", "msg_1")
  check(
    "a parentless prompt runs turn_start and session_read_reminder",
    modules().sort().join(",") === "session_read_reminder,turn_start",
    JSON.stringify(modules()),
  )
  check("the prompt text is untouched", e.prompt.text === "hello", JSON.stringify(e.prompt))
  const first = await p.request("ses_r")
  const parts = p.delivered(first)
  check(
    "the context hook pushes the reminder once as a {type: 'text', text} part",
    parts.length === 1 &&
      typeof parts[0] === "object" &&
      parts[0]?.type === "text" &&
      parts[0]?.text === REMINDER &&
      first.system[0]?.text === "base",
    JSON.stringify(first.system),
  )
  const second = await p.request("ses_r")
  check("a second context request carries nothing", p.delivered(second).length === 0, JSON.stringify(second.system))
  resetLog()
  await p.prompt("ses_rc", "msg_c1")
  const child = await p.request("ses_rc")
  check(
    "a child session's prompt spawns nothing and its requests carry nothing",
    modules().length === 0 && p.delivered(child).length === 0,
    JSON.stringify(modules()),
  )

  // Two steer prompts before a request owe one reminder.
  await p.prompt("ses_r", "msg_2")
  await p.prompt("ses_r", "msg_3")
  const twice = await p.request("ses_r")
  const afterTwice = await p.request("ses_r")
  check(
    "two steer prompts before a request yield one push",
    p.delivered(twice).length === 1 && p.delivered(afterTwice).length === 0,
    JSON.stringify([twice.system, afterTwice.system]),
  )

  // A prompt queued while a turn runs is delivered on that turn's next request.
  await p.emit(execEvent("started", "ses_r"))
  await p.prompt("ses_r", "msg_q1", "queue")
  const during = await p.request("ses_r")
  await p.emit(execEvent("succeeded", "ses_r"))
  const afterEnd = await p.request("ses_r")
  check(
    "a prompt during a running turn is delivered on that turn's next request, once",
    p.delivered(during).length === 1 && p.delivered(during)[0]?.text === REMINDER && p.delivered(afterEnd).length === 0,
    JSON.stringify([during.system, afterEnd.system]),
  )

  // The terminal execution events leave an owed reminder alone.
  await p.prompt("ses_r", "msg_4")
  await p.emit(execEvent("succeeded", "ses_r"), execEvent("failed", "ses_r"), execEvent("interrupted", "ses_r", { reason: "user" }))
  const survived = await p.request("ses_r")
  check(
    "a run's end leaves the owed reminder for the next request",
    p.delivered(survived).length === 1,
    JSON.stringify(survived.system),
  )
  await p.cleanup()
}

{
  setFresh(true)
  const p = await start({})
  await p.emit(createdEvent("ses_d", project))
  await p.prompt("ses_d", "msg_1")
  await p.emit(event("session.deleted", { sessionID: "ses_d" }))
  const afterDelete = await p.request("ses_d")
  check("session.deleted clears the owed reminder", p.delivered(afterDelete).length === 0, JSON.stringify(afterDelete.system))

  await p.emit(createdEvent("ses_e", project))
  await p.prompt("ses_e", "msg_1")
  setFresh(false)
  await p.prompt("ses_e", "msg_2")
  const emptied = await p.request("ses_e")
  check("an empty reminder clears the flag", p.delivered(emptied).length === 0, JSON.stringify(emptied.system))

  // A child whose prompt-time lookup failed was routed as parentless.
  setFresh(true)
  await p.prompt("ses_lost", "msg_1")
  await p.emit(createdEvent("ses_lost", project, "ses_d2"))
  const childRequest = await p.request("ses_lost")
  check(
    "a child whose prompt preceded a failed lookup gets no reminder once its session.created names a parent",
    p.delivered(childRequest).length === 0,
    JSON.stringify(childRequest.system),
  )
  await p.cleanup()
}

// --- file tools: absolute paths, the OpenCode 1 envelope shape ----------------

{
  resetLog()
  const p = await start({ ses_w: sessionInfo("ses_w", project) })
  const base = { sessionID: "ses_w", agent: "build", messageID: "msg_1" }
  // The session opened in a subdirectory: OpenCode resolved `a.txt` there.
  const sub = join(project, "sub")
  await p.hooks.tool["execute.after"]({
    ...base,
    tool: "write",
    id: "call_w",
    input: { path: "a.txt", content: "y".repeat(200_000) },
    status: "completed",
    result: { output: { operation: "write", target: join(sub, "a.txt"), resource: "a.txt", existed: false }, content: [] },
  })
  await p.hooks.tool["execute.after"]({
    ...base,
    tool: "write",
    id: "call_w2",
    input: { path: "notes/b.txt", content: "y" },
    status: "completed",
    result: { output: { operation: "write", target: "notes/b.txt", resource: "notes/b.txt", existed: true }, content: [] },
  })
  await p.hooks.tool["execute.after"]({
    ...base,
    tool: "edit",
    id: "call_e",
    input: { path: "~/x.txt", oldString: "a", newString: "b" },
    status: "completed",
    result: { content: [], metadata: { files: [{ file: "rel/b.txt", patch: "@@", additions: 1, deletions: 1, status: "modified" }] } },
  })
  await p.hooks.tool["execute.after"]({
    ...base,
    tool: "patch",
    id: "call_pm",
    input: { patchText: "*** Begin Patch" },
    status: "completed",
    result: {
      output: {
        applied: [
          { type: "update", resource: "moved/new.txt", target: join(sub, "moved/new.txt") },
          { type: "delete", resource: "gone.txt", target: join(sub, "gone.txt") },
        ],
        files: [],
      },
      content: [],
      metadata: { files: [{ file: "moved/new.txt", patch: "@@" }, { file: "gone.txt", patch: "@@" }] },
    },
  })
  await p.hooks.tool["execute.after"]({
    ...base,
    tool: "patch",
    id: "call_p",
    input: { patchText: "*** Begin Patch" },
    status: "completed",
    result: { content: [], metadata: { files: [{ file: "/abs/c.txt", patch: "@@" }, { file: "d.txt", patch: "@@" }] } },
  })
  await p.hooks.tool["execute.after"]({
    ...base,
    tool: "write",
    id: "call_x",
    input: { path: "notes/failed.txt", content: "z" },
    status: "error",
    error: { message: "denied" },
  })
  await p.hooks.tool["execute.after"]({
    ...base,
    tool: "shell",
    id: "call_s",
    input: { command: "ls" },
    status: "completed",
    result: { content: [] },
  })
  const [write, writeRelative, edit, moved, patch, ...rest] = spawned()
  check(
    "a write reports the absolute target its result carries; write reports no tool_result",
    write?.module === "log_write" &&
      write.envelope?.hook_event_name === "PostToolUse" &&
      write.envelope?.tool_input?.filePath === join(sub, "a.txt") &&
      Object.keys(write.envelope?.tool_input ?? {}).length === 1 &&
      write.envelope?.tool_result === undefined &&
      write.envelope?.call_id === "call_w" &&
      write.envelope?.agent_id === "ses_w",
    JSON.stringify(write ?? null),
  )
  check(
    "a write whose result target is not absolute falls back to its path, absolutized against the plugin's directory",
    writeRelative?.envelope?.tool_input?.filePath === join(project, "notes/b.txt"),
    JSON.stringify(writeRelative ?? null),
  )
  check(
    "a ~-relative path expands to the home directory, and edit's result files are absolutized",
    edit?.envelope?.tool_input?.filePath === join(homedir(), "x.txt") &&
      JSON.stringify(edit?.envelope?.tool_result) ===
        JSON.stringify({ metadata: { files: [{ filePath: join(project, "rel/b.txt") }] } }),
    JSON.stringify(edit ?? null),
  )
  check(
    "a patch without applied targets reports its metadata files, absolute paths kept as they are",
    JSON.stringify(patch?.envelope?.tool_input) === "{}" &&
      JSON.stringify(patch?.envelope?.tool_result) ===
        JSON.stringify({ metadata: { files: [{ filePath: "/abs/c.txt" }, { filePath: join(project, "d.txt") }] } }),
    JSON.stringify(patch ?? null),
  )
  check(
    "a failed file tool call and a non-file tool spawn nothing",
    rest.length === 0,
    JSON.stringify(rest.map((r) => r.module)),
  )
  resetLog()
  await p.hooks.tool["execute.after"]({
    ...base,
    tool: "patch",
    id: "call_pd",
    input: { patchText: "*** Begin Patch" },
    status: "completed",
    result: {
      output: { applied: [{ type: "delete", resource: "gone.txt", target: join(sub, "gone.txt") }], files: [] },
      content: [],
      metadata: { files: [{ file: "gone.txt", patch: "@@" }] },
    },
  })
  const [deleteOnly] = spawned()
  check(
    "a patch's applied deletes report nothing: a move and a delete report the target written, a delete-only patch no files",
    JSON.stringify(moved?.envelope?.tool_input) === "{}" &&
      JSON.stringify(moved?.envelope?.tool_result) ===
        JSON.stringify({ metadata: { files: [{ filePath: join(sub, "moved/new.txt") }] } }) &&
      deleteOnly?.envelope !== undefined &&
      deleteOnly.envelope.tool_result === undefined,
    JSON.stringify([moved ?? null, deleteOnly ?? null]),
  )
  resetLog()
  await p.hooks.tool["execute.after"]({
    ...base,
    tool: "patch",
    id: "call_pmd",
    input: { patchText: "*** Begin Patch" },
    status: "completed",
    result: {
      content: [],
      metadata: {
        files: [
          { file: "gone.txt", patch: "@@", status: "deleted" },
          { file: "kept.txt", patch: "@@", status: "modified" },
        ],
      },
    },
  })
  const [metadataDelete] = spawned()
  check(
    "a metadata files entry whose status is deleted reports nothing",
    JSON.stringify(metadataDelete?.envelope?.tool_result) ===
      JSON.stringify({ metadata: { files: [{ filePath: join(project, "kept.txt") }] } }),
    JSON.stringify(metadataDelete ?? null),
  )
  await p.cleanup()
}

// --- every hook body contains a throw -------------------------------------------

{
  setFresh(true)
  resetLog()
  const p = await start({ ses_c: sessionInfo("ses_c", project) })
  await p.prompt("ses_c", "msg_0") // owes a reminder, so the context hook pushes
  const before = uncaught.length
  const base = { sessionID: "ses_c", agent: "build", messageID: "msg_1" }
  const original = Date.prototype.toISOString
  // Every envelope stamps a timestamp, so a throwing clock is a throw inside
  // each hook body.
  Date.prototype.toISOString = () => {
    throw new Error("clock unavailable")
  }
  const outcomes = {}
  try {
    outcomes.before = await outcome(() =>
      p.hooks.tool["execute.before"]({ ...base, tool: "openphysics_comm_get_brief", id: "call_c1", input: {} }),
    )
    outcomes.after = await outcome(() =>
      p.hooks.tool["execute.after"]({
        ...base,
        tool: "write",
        id: "call_c2",
        input: { path: "c.txt", content: "c" },
        status: "completed",
        result: { output: { operation: "write", target: join(project, "c.txt"), resource: "c.txt", existed: false }, content: [] },
      }),
    )
    outcomes.prompt = await outcome(() => p.prompt("ses_c", "msg_2"))
  } finally {
    Date.prototype.toISOString = original
  }
  const frozen = { ...base, model: { id: "m", providerID: "p" }, system: Object.freeze([{ type: "text", text: "base" }]), messages: [], options: {}, tools: {} }
  outcomes.context = await outcome(() => p.hooks.session.context(frozen))
  await quiet()
  const clean = uncaught.length === before
  check("execute.before contains a throw in its body", outcomes.before === "resolved" && clean, outcomes.before)
  check("execute.after contains a throw in its body", outcomes.after === "resolved" && clean, outcomes.after)
  check("the prompt hook contains a throw in its body", outcomes.prompt === "resolved" && clean, outcomes.prompt)
  check("the context hook contains a throw on a frozen system array", outcomes.context === "resolved" && clean, outcomes.context)
  await p.cleanup()
}

// --- a lookup that never settles is bounded ----------------------------------

{
  resetLog()
  // The lookup deadlines and the hook spawns' kill timers of this instance.
  const delays = []
  await timerScope.run(delays, () => capturingStderr(async (written) => {
    const warned = () => written.filter((line) => line.includes("session lookups in a row failed")).length
    const p = await start(
      {},
      {
        timeoutMs: HOOK_BUDGET_MS,
        get: (id) => (id === "ses_known" ? Promise.resolve(sessionInfo("ses_known", project)) : new Promise(() => {})),
      },
    )
    const prompts = (...ids) => Promise.all(ids.map((id) => within(WITHIN_BUDGET_MS, () => p.prompt(id, "msg_1"))))
    const outcomes = []
    const counts = []
    for (const round of [["ses_h1", "ses_h2"], ["ses_h3"], ["ses_h4"], ["ses_known"], ["ses_h5", "ses_h6", "ses_h7"]]) {
      outcomes.push(...(await prompts(...round)))
      counts.push(warned())
      if (outcomes.includes("pending")) break
    }
    check(
      "a session.get that never settles is bounded by the spawn budget, the delay of every timer the plugin sets here; three failures in a row warn once, and again after a success",
      outcomes.length === 8 &&
        outcomes.every((o) => o === "resolved") &&
        JSON.stringify(counts) === "[0,1,1,1,2]" &&
        onBudget(delays),
      `outcomes=${JSON.stringify(outcomes)} warnings after each round=${JSON.stringify(counts)} timers=${JSON.stringify(delays)}`,
    )

    await p.cleanup()
  }))
}

{
  // A run-ending event whose lookup is held open does not hold up the events
  // behind it: the other session's turn end is recorded while it is pending.
  resetLog()
  let release
  const held = new Promise((_, reject) => {
    release = () => reject(new Error("released"))
  })
  held.catch(() => {})
  const p = await start({}, { get: (id) => (id === "ses_held" ? held : Promise.reject(new Error(`Session not found: ${id}`))) })
  p.push(execEvent("succeeded", "ses_held"), createdEvent("ses_ok", project), execEvent("succeeded", "ses_ok"))
  const routed = await until(() => modules().includes("turn_end"), 3000)
  const pending = p.lookupsOf("ses_held") === 1
  release()
  await quiet(p.stream)
  check(
    "a lookup held open for one run's end does not stall the events behind it",
    routed && pending && spawned()[0]?.envelope?.session_id === "ses_ok",
    `routed=${routed} pending=${pending} ${JSON.stringify(spawned().map((x) => [x.module, x.envelope?.session_id]))}`,
  )
  await p.cleanup()
}

// --- a detached dispatch that fails is contained ------------------------------

{
  resetLog()
  const p = await start({})
  await p.emit(createdEvent("ses_boom", project))
  const before = uncaught.length
  const original = Date.prototype.toISOString
  // Building the envelope stamps a timestamp inside the detached dispatch; a
  // throw there is the shape of any failure past the event loop's own catch.
  Date.prototype.toISOString = () => {
    throw new Error("clock unavailable")
  }
  try {
    await p.emit(execEvent("succeeded", "ses_boom"))
  } finally {
    Date.prototype.toISOString = original
  }
  await quiet()
  check(
    "a detached dispatch that throws raises no unhandled rejection",
    uncaught.length === before,
    uncaught.slice(before).map((err) => String(err)).join("; "),
  )
  await p.cleanup()
}

// --- the event loop: a failed stream, a stream that completes -------------------

{
  const written = []
  const realWrite = process.stderr.write
  process.stderr.write = function (chunk, ...rest) {
    written.push(String(chunk))
    return realWrite.call(this, chunk, ...rest)
  }
  const ended = () => written.filter((line) => line.includes("event stream ended")).length
  try {
    // Aborted while it waits to resubscribe: it must never subscribe again.
    const aborted = await start({}, { stream: "completes" })
    await until(() => aborted.stream.completions === 1 && ended() === 1)
    await aborted.cleanup()

    resetLog()
    const failing = await start({}, { stream: "failsOnce" })
    const ending = await start({}, { stream: "completes" })
    const flapping = await start({}, { stream: "scripted", script: ["fail", "fail"], label: "the flapping stream broke" })
    const steady = await start(
      {},
      { stream: "scripted", script: ["fail", "live"], label: "the steady stream broke", streamStableMs: 200 },
    )
    const failed = (text) => written.filter((line) => line.includes("event stream failed") && line.includes(text)).length
    await until(() => steady.stream.subscribed === 2 && Date.now() - steady.stream.times[1] > 300)
    steady.stream.fail()
    await until(
      () =>
        ending.stream.completions === 2 &&
        failing.stream.subscribed === 2 &&
        flapping.stream.failures === 2 &&
        steady.stream.failures === 2,
    )
    await tick()
    check(
      "two stream failures with no long-lived subscription between them are reported once",
      flapping.stream.failures === 2 && failed("the flapping stream broke") === 1,
      `failures=${flapping.stream.failures} warnings=${failed("the flapping stream broke")}`,
    )
    check(
      "a failure after a subscription that outlived the threshold is reported again",
      steady.stream.failures === 2 && failed("the steady stream broke") === 2,
      `failures=${steady.stream.failures} warnings=${failed("the steady stream broke")}`,
    )
    const steadyWarnings = written.filter((line) => line.includes("event stream failed") && line.includes("the steady stream broke"))
    check(
      "the first failure after a subscription that outlived the threshold waits the initial backoff",
      steadyWarnings.length === 2 && steadyWarnings[1].includes("resubscribing in 1000 ms"),
      JSON.stringify(steadyWarnings),
    )
    await flapping.cleanup()
    await steady.cleanup()
    const gap = ending.stream.times[1] - ending.stream.times[0]
    check(
      "a stream that completes unasked is reported once and resubscribed after the backoff, without spinning",
      ending.stream.subscribed === 2 && ended() === 2 && gap >= 900,
      `subscribed=${ending.stream.subscribed} ended-warnings=${ended()} gap=${gap}ms`,
    )
    check(
      "a loop aborted while it waits to resubscribe never subscribes again",
      aborted.stream.subscribed === 1,
      `subscribed=${aborted.stream.subscribed}`,
    )
    await failing.emit(createdEvent("ses_loop", project))
    await failing.emit(execEvent("succeeded", "ses_loop"))
    check(
      "a stream that fails is resubscribed, and later events route",
      failing.stream.subscribed === 2 && modules().join(",") === "turn_end",
      `subscribed=${failing.stream.subscribed} ${JSON.stringify(modules())}`,
    )
    await failing.cleanup()
    await ending.cleanup()
  } finally {
    process.stderr.write = realWrite
  }
}

{
  // The completion report re-arms by the same rule as the failure report.
  await capturingStderr(async (written) => {
    const ended = () => written.filter((line) => line.includes("event stream ended")).length
    const p = await start({}, { stream: "scripted", script: ["complete", "live"], streamStableMs: 200 })
    await until(() => p.stream.subscribed === 2 && performance.now() - p.stream.since > 300)
    p.stream.end()
    await until(() => p.stream.completions === 2 && ended() === 2)
    check(
      "a completion after a subscription that outlived the threshold is reported again",
      p.stream.completions === 2 && ended() === 2,
      `completions=${p.stream.completions} warnings=${ended()}`,
    )
    await p.cleanup()
  })
}

// --- a resubscription withdraws the cached verdicts ----------------------------

for (const [how, said] of [["fail", "fails"], ["end", "ends unasked"]]) {
  // A move during the stream's gap reaches no session.moved arm: after the
  // resubscribe each session is looked up again on its next event.
  resetLog()
  setFresh(true)
  const store = {
    ses_gr: sessionInfo("ses_gr", project),
    ses_gk: sessionInfo("ses_gk", project, { parentID: "ses_gr" }),
    ses_gi: sessionInfo("ses_gi", elsewhere),
  }
  const p = await start(store, { stream: "scripted", script: ["live", "live"] })
  await p.emit(createdEvent("ses_gr", project), createdEvent("ses_gk", project, "ses_gr"), createdEvent("ses_gi", elsewhere))
  await p.prompt("ses_gr", `msg_${how}`) // a main thread that now owes a reminder
  const before = { gr: p.lookupsOf("ses_gr"), gk: p.lookupsOf("ses_gk"), gi: p.lookupsOf("ses_gi") }
  await capturingStderr(async () => {
    p.stream[how]()
    // The gap: the child moves out, the foreign session moves in.
    store.ses_gk = sessionInfo("ses_gk", elsewhere, { parentID: "ses_gr" })
    store.ses_gi = sessionInfo("ses_gi", project)
    await until(() => p.stream.subscribed === 2 && p.stream.waiting)
  })
  resetLog()
  p.push(execEvent("succeeded", "ses_gk"))
  await until(() => p.lookupsOf("ses_gk") > before.gk, 3000)
  await quiet()
  const childPosts = modules()
  resetLog()
  p.push(execEvent("succeeded", "ses_gi"))
  await until(() => modules().length > 0, 3000)
  await quiet()
  const movedInPosts = modules()
  const owedRequest = await p.request("ses_gr")
  resetLog()
  p.push(execEvent("succeeded", "ses_gr"))
  await until(() => modules().length > 0, 3000)
  await quiet()
  check(
    `after the stream ${said}, a child moved out during the gap is looked up again and posts nothing here`,
    before.gk === 0 && p.lookupsOf("ses_gk") === 1 && childPosts.length === 0,
    `lookups=${p.lookupsOf("ses_gk")} ${JSON.stringify(childPosts)}`,
  )
  check(
    `after the stream ${said}, a session moved in during the gap is adopted on its next event`,
    before.gi === 0 && p.lookupsOf("ses_gi") === 1 && movedInPosts.join(",") === "turn_end",
    `lookups=${p.lookupsOf("ses_gi")} ${JSON.stringify(movedInPosts)}`,
  )
  check(
    `after the stream ${said}, the reminder owed before the gap is delivered, and the main session routes after its lookup`,
    p.delivered(owedRequest).map((part) => part.text).join(",") === REMINDER &&
      before.gr === 0 &&
      p.lookupsOf("ses_gr") === 1 &&
      modules().join(",") === "turn_end",
    `delivered=${JSON.stringify(p.delivered(owedRequest))} lookups=${p.lookupsOf("ses_gr")} ${JSON.stringify(modules())}`,
  )
  setFresh(false)
  await p.cleanup()
}

{
  // Lookups that fail after the gap: a parentless session this directory owned
  // before it still ends its turn here, as does one the prompt hook saw whose
  // lookup failed before the gap too; a child and a foreign session post
  // nothing.
  resetLog()
  const store = {
    ses_hm: sessionInfo("ses_hm", project),
    ses_hk: sessionInfo("ses_hk", project, { parentID: "ses_hm" }),
    ses_hf: sessionInfo("ses_hf", elsewhere),
  }
  const p = await start(store, { stream: "scripted", script: ["live", "live"], get: throwingGet(store) })
  await p.emit(createdEvent("ses_hm", project), createdEvent("ses_hk", project, "ses_hm"), createdEvent("ses_hf", elsewhere))
  await p.prompt("ses_hu", "msg_hu") // its lookup fails: unresolved
  await capturingStderr(async () => {
    p.stream.fail()
    for (const id of Object.keys(store)) delete store[id]
    await until(() => p.stream.subscribed === 2 && p.stream.waiting)
  })
  const after = async (sessionID, posts) => {
    resetLog()
    const before = p.lookupsOf(sessionID)
    p.push(execEvent("succeeded", sessionID))
    await until(() => p.lookupsOf(sessionID) > before && (!posts || modules().length > 0), 3000)
    await quiet()
    return { lookups: p.lookupsOf(sessionID) - before, posts: spawned().map((s) => [s.module, s.envelope?.parent_session_id]) }
  }
  const main = await after("ses_hm", true)
  const unresolved = await after("ses_hu", true)
  const child = await after("ses_hk", false)
  const foreign = await after("ses_hf", false)
  check(
    "after the stream fails, a main session adopted before the gap whose lookup now fails posts its turn_end as parentless",
    main.lookups === 1 && JSON.stringify(main.posts) === JSON.stringify([["turn_end", null]]),
    JSON.stringify(main),
  )
  check(
    "after the stream fails, a session whose lookup failed before and after the gap still posts its turn_end",
    unresolved.lookups === 1 && JSON.stringify(unresolved.posts) === JSON.stringify([["turn_end", null]]),
    JSON.stringify(unresolved),
  )
  check(
    "after the stream fails, an adopted child and a foreign session whose lookups now fail post nothing",
    child.lookups === 1 && child.posts.length === 0 && foreign.lookups === 1 && foreign.posts.length === 0,
    JSON.stringify({ child, foreign }),
  )
  await p.cleanup()
}

// --- a resubscription withdraws the lookups in flight ---------------------------

/**
 * A lookup over `store` that holds the first lookup of each id in `hold` until
 * `releaseAll()`, then answers with the record the session had when it was
 * asked, as an answer read before a stream gap and delivered after it would.
 * Every other lookup answers from `store` as it stands, and an id `store`
 * lacks throws before it returns a promise (as `throwingGet`'s does).
 */
function heldGet(store, ids) {
  const hold = new Set(ids)
  const held = []
  const get = (id) => {
    const info = store[id]
    if (!info) throw new Error(`Session not found: ${id}`)
    if (!hold.delete(id)) return Promise.resolve(info)
    return new Promise((done) => held.push(() => done(info)))
  }
  const releaseAll = () => {
    hold.clear()
    for (const release of held.splice(0)) release()
  }
  return { get, held, releaseAll }
}

/** Ends `p`'s live subscription with a failure, applies `gap`, and waits for the next subscription. */
async function dropStream(p, gap) {
  await capturingStderr(async () => {
    p.stream.fail()
    gap()
    await until(() => p.stream.subscribed === 2 && p.stream.waiting)
  })
  return p.stream.subscribed === 2
}

/** The posts and the lookups of `sessionID`'s next run end. */
async function nextRunEnd(p, sessionID, posts) {
  resetLog()
  const before = p.lookupsOf(sessionID)
  p.push(execEvent("succeeded", sessionID))
  await until(() => p.lookupsOf(sessionID) > before && (!posts || modules().length > 0), 3000)
  await quiet()
  return { lookups: p.lookupsOf(sessionID) - before, posts: spawned().map((s) => [s.module, s.envelope?.parent_session_id]) }
}

{
  // The reconnect race: a run end's lookup of a session the map does
  // not know is asked before the stream drops and answered after the plugin
  // resubscribed, with where the session was before the gap. The answer is
  // not cached, the run end that waited on it posts nothing, and the session's
  // next event is looked up again and routes by where it is now.
  resetLog()
  const store = {
    ses_xo: sessionInfo("ses_xo", project, { parentID: "ses_xp" }), // a child that moves out in the gap
    ses_xi: sessionInfo("ses_xi", elsewhere), // a main session that moves in
  }
  const lookups = heldGet(store, ["ses_xo", "ses_xi"])
  const p = await start(store, { stream: "scripted", script: ["live", "live"], get: lookups.get })
  p.push(execEvent("succeeded", "ses_xo"), execEvent("succeeded", "ses_xi"))
  const asked = await until(() => lookups.held.length === 2, 3000)
  const resubscribed = await dropStream(p, () => {
    store.ses_xo = sessionInfo("ses_xo", elsewhere, { parentID: "ses_xp" })
    store.ses_xi = sessionInfo("ses_xi", project)
  })
  lookups.releaseAll()
  await tick()
  await quiet()
  const stale = spawned().map((s) => [s.module, s.envelope?.session_id])
  const out = await nextRunEnd(p, "ses_xo", false)
  const moved = await nextRunEnd(p, "ses_xi", true)
  check(
    "a lookup in flight across a resubscribe is discarded: the run end that waited on it posts nothing, and the session's next event is looked up again and routes by where it is now",
    asked &&
      resubscribed &&
      stale.length === 0 &&
      out.lookups === 1 &&
      out.posts.length === 0 &&
      moved.lookups === 1 &&
      JSON.stringify(moved.posts) === JSON.stringify([["turn_end", null]]),
    JSON.stringify({ asked, resubscribed, stale, out, moved }),
  )
  lookups.releaseAll()
  await p.cleanup()
}

{
  // The same race for a session the prompt hook saw and no lookup resolved:
  // its `"unresolved"` entry stays across the resubscribe, and its lookup in
  // flight is withdrawn with the others, so the run end that waited on it
  // posts its turn_end as parentless, as a failed lookup's would, the answer
  // from before the gap is not cached, and its next event is looked up again.
  resetLog()
  const store = {}
  const lookups = heldGet(store, ["ses_xu"])
  const p = await start(store, { stream: "scripted", script: ["live", "live"], get: lookups.get })
  await p.prompt("ses_xu", "msg_xu") // its lookup fails: unresolved
  store.ses_xu = sessionInfo("ses_xu", project)
  p.push(execEvent("succeeded", "ses_xu"))
  const asked = await until(() => lookups.held.length === 1, 3000)
  const resubscribed = await dropStream(p, () => {
    store.ses_xu = sessionInfo("ses_xu", elsewhere)
  })
  resetLog()
  lookups.releaseAll()
  await tick()
  await quiet()
  const waited = spawned().map((s) => [s.module, s.envelope?.parent_session_id])
  const away = await nextRunEnd(p, "ses_xu", false)
  check(
    "an unresolved session's lookup in flight across a resubscribe is discarded too: the run end that waited on it posts its turn_end as parentless, and its next event is looked up again",
    asked &&
      resubscribed &&
      JSON.stringify(waited) === JSON.stringify([["turn_end", null]]) &&
      away.lookups === 1 &&
      away.posts.length === 0,
    JSON.stringify({ asked, resubscribed, waited, away }),
  )
  lookups.releaseAll()
  await p.cleanup()
}

{
  // A child's prompt whose parentage lookup is asked before the stream drops
  // and answered after the plugin resubscribed. The withdrawn answer still
  // routes the prompt, since a move does not change parentage and the host
  // fires the prompt hook only for this directory's sessions: the prompt posts
  // nothing and owes no reminder. Nothing of the answer is cached, so the
  // child's next run end is looked up again.
  setFresh(true)
  resetLog()
  const store = { ses_xc: sessionInfo("ses_xc", project, { parentID: "ses_xp" }) }
  const lookups = heldGet(store, ["ses_xc"])
  const p = await start(store, { stream: "scripted", script: ["live", "live"], get: lookups.get })
  const prompting = p.prompt("ses_xc", "msg_xc")
  const asked = await until(() => lookups.held.length === 1, 3000)
  const resubscribed = await dropStream(p, () => {})
  lookups.releaseAll()
  await prompting
  await quiet()
  const promptPosts = modules()
  const request = await p.request("ses_xc")
  const end = await nextRunEnd(p, "ses_xc", true)
  check(
    "a child's prompt whose lookup is in flight across a resubscribe is routed by that lookup's answer: it posts nothing, no reminder reaches its context, and its next run end is looked up again",
    asked &&
      resubscribed &&
      promptPosts.length === 0 &&
      p.delivered(request).length === 0 &&
      end.lookups === 1 &&
      JSON.stringify(end.posts) === JSON.stringify([["subagent_stop", "ses_xp"]]),
    JSON.stringify({ asked, resubscribed, promptPosts, delivered: p.delivered(request), end }),
  )
  setFresh(false)
  lookups.releaseAll()
  await p.cleanup()
}

{
  // A session.moved into this directory whose lookup is asked before the
  // stream drops and answered after the plugin resubscribed, the session
  // having moved out again in the gap: the move-in answer is not written, and
  // the session's next run end is looked up again and posts nothing here.
  resetLog()
  const store = { ses_xm: sessionInfo("ses_xm", project) }
  const lookups = heldGet(store, ["ses_xm"])
  const p = await start(store, { stream: "scripted", script: ["live", "live"], get: lookups.get })
  p.push(event("session.moved", { sessionID: "ses_xm", location: { directory: project }, projectID: "global" }))
  const asked = await until(() => lookups.held.length === 1, 3000)
  const resubscribed = await dropStream(p, () => {
    store.ses_xm = sessionInfo("ses_xm", elsewhere)
  })
  lookups.releaseAll()
  await tick()
  await quiet()
  const away = await nextRunEnd(p, "ses_xm", false)
  check(
    "a move-in lookup in flight across a resubscribe is discarded: the session, moved out again in the gap, is looked up again on its next run end and posts nothing here",
    asked && resubscribed && away.lookups === 1 && away.posts.length === 0,
    JSON.stringify({ asked, resubscribed, away }),
  )
  lookups.releaseAll()
  await p.cleanup()
}

// --- runHook's failure paths ---------------------------------------------------

{
  const slow = interpreter("slow.sh", "cat >/dev/null\nexec sleep 30")
  const garbled = interpreter("garbled.sh", "cat >/dev/null\necho 'not json'")
  const missing = join(dir, "no-such-python")
  // The kill timers of the three instances' hook spawns.
  const delays = []
  await timerScope.run(delays, () => capturingStderr(async (written) => {
    const call = (p) => {
      const e = {
        tool: "openphysics_comm_get_brief",
        sessionID: "ses_main",
        agent: "build",
        messageID: "msg_1",
        id: "call_f",
        input: { target_id: "t1" },
      }
      return { e, run: () => p.hooks.tool["execute.before"](e) }
    }
    const results = {}
    for (const [name, python] of [["slow", slow], ["garbled", garbled], ["missing", missing]]) {
      const before = uncaught.length
      const from = written.length
      const p = await start({ ses_main: sessionInfo("ses_main", project) }, { python, timeoutMs: HOOK_BUDGET_MS })
      const { e, run } = call(p)
      const startedAt = Date.now()
      const result = await within(WITHIN_BUDGET_MS, run)
      const elapsed = Date.now() - startedAt
      for (const child of live) child.kill("SIGKILL")
      await quiet()
      await p.cleanup()
      const lines = written.slice(from).filter((line) => line.startsWith("openphysics: hook pre_call"))
      results[name] = { result, elapsed, stamped: "subagent_session_id" in e.input, clean: uncaught.length === before, lines }
    }
    const said = (name, text) => results[name].lines.some((line) => line.includes(text))
    check(
      "a module that outlives the budget is killed, and the hook resolves without a stamp; every timer the plugin sets here carries the budget",
      results.slow.result === "resolved" &&
        !results.slow.stamped &&
        results.slow.elapsed >= HOOK_BUDGET_MS &&
        said("slow", "exceeded") &&
        results.slow.clean &&
        onBudget(delays),
      `${JSON.stringify(results.slow)} timers=${JSON.stringify(delays)}`,
    )
    check(
      "a module that writes non-JSON stdout is contained, and nothing is applied",
      results.garbled.result === "resolved" && !results.garbled.stamped && said("garbled", "non-JSON") && results.garbled.clean,
      JSON.stringify(results.garbled),
    )
    check(
      "an interpreter path that does not exist is contained, and nothing is applied",
      results.missing.result === "resolved" && !results.missing.stamped && said("missing", "failed to run") && results.missing.clean,
      JSON.stringify(results.missing),
    )
    check(
      "each of those failures writes exactly one stderr line",
      ["slow", "garbled", "missing"].every((name) => results[name].lines.length === 1),
      JSON.stringify(Object.fromEntries(Object.entries(results).map(([name, r]) => [name, r.lines]))),
    )
  }))
}

{
  // The module writes the first byte of a two-byte character, pauses, then
  // the second byte and the rest, so the character is split across reads
  // whatever size the runtime reads in.
  const prefix = '{"hookSpecificOutput":{"hookEventName":"PreToolUse","updatedInput":{"subagent_session_id":"'
  const value = "a".repeat(1000) + "é" + "b".repeat(1000)
  const bytes = Buffer.from(`${prefix}${value}"}}}\n`, "utf8")
  const cut = Buffer.byteLength(prefix + "a".repeat(1000)) + 1 // just after the character's first byte
  const head = join(dir, "split-head.bin")
  const tail = join(dir, "split-tail.bin")
  writeFileSync(head, bytes.subarray(0, cut))
  writeFileSync(tail, bytes.subarray(cut))
  const split = interpreter("split.sh", `cat >/dev/null\ncat ${JSON.stringify(head)}\nsleep 0.2\ncat ${JSON.stringify(tail)}`)
  const p = await start({}, { python: split })
  const e = { tool: "openphysics_comm_get_brief", sessionID: "ses_big", agent: "build", messageID: "msg_1", id: "call_u", input: {} }
  await p.hooks.tool["execute.before"](e)
  const got = e.input.subagent_session_id
  check(
    "a multibyte character split across the module's stdout chunks comes back intact",
    got === value,
    typeof got === "string" ? `length ${got.length} of ${value.length}; around the split: ${JSON.stringify(got.slice(995, 1006))}` : String(got),
  )
  await p.cleanup()
}

// --- cleanup aborts the loop --------------------------------------------------

{
  resetLog()
  const p = await start({})
  await p.emit(createdEvent("ses_end", project))
  await p.cleanup()
  await until(() => p.stream.closed)
  await p.emit(execEvent("succeeded", "ses_end"))
  check(
    "cleanup aborts the subscription and later events post nothing",
    p.stream.closed && modules().length === 0,
    `closed=${p.stream.closed} ${JSON.stringify(modules())}`,
  )
}

await quiet()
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
  finish("all v2 plugin runtime checks passed", 0)
}
