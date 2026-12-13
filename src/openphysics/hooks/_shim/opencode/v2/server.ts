/**
 * OpenPhysics plugin for OpenCode 2.
 *
 * OpenCode 2 loads a plugin definition from a directory: this directory's
 * `server.ts` default-exports `{ id, setup }`, and `setup(ctx)` registers the
 * hooks through the context. Like the OpenCode 1 shim beside it (`../plugin.ts`)
 * it is a translator, not a hook: every OpenCode event it maps becomes one spawn
 * of a shared Python hook module —
 *
 *     <python> -P -m openphysics.hooks.<module> --harness opencode
 *
 * — with the same harness-neutral envelope on stdin, built with the helpers in
 * `../common.ts`, so `hooks/_envelopes/opencode.py` and every hook module read
 * one shape for both majors.
 *
 * | OpenCode 2 surface                                   | hook module                          |
 * | ---------------------------------------------------- | ------------------------------------ |
 * | `tool.hook("execute.before")` on the attribution set | `pre_call` (+ `main_identity`)       |
 * | `tool.hook("execute.after")`, `write`/`edit`/`patch` | `log_write`                          |
 * | `session.hook("prompt")` on a parentless session     | `turn_start`, `session_read_reminder`|
 * | `session.execution.*` on a parentless session        | `turn_end`                           |
 * | `session.execution.*` on a child session             | `subagent_stop`                      |
 *
 * What OpenCode 2 changes, and how this file answers it:
 *
 * - The plugin lives inside the background service, one instance per directory
 *   the service serves. The tool and session hooks fire only for this
 *   directory's sessions, but `event.subscribe` carries every directory's
 *   events, so the session map below adopts a session only on evidence that it
 *   is this directory's and posts nothing for any other.
 * - A prompt edit becomes the user's own persisted words, so the read reminder
 *   is not written into the prompt: the prompt hook marks the session as owing
 *   one reminder, and the `context` hook delivers it as system context on the
 *   first model request that follows.
 * - Only an `execute.before` rejection is contained by OpenCode (it fails that
 *   one call); a throw from `execute.after`, the prompt hook or the event loop
 *   is a defect in the service, and a throw from the prompt hook fails the
 *   user's prompt. Every hook body runs inside its own catch, and every detached
 *   promise carries its own `.catch`. `execute.before` registers first and every
 *   later registration is contained, so a host that refuses one of them still
 *   carries the attribution stamp; each refusal is warned, one line per hook.
 * - The tool hooks read parentage from the session map only, so the stamp never
 *   waits on a session lookup. The prompt hook, which decides between a child
 *   and a main thread, looks a session up; so does the event path, detached
 *   from the stream.
 *
 * The interpreter arrives in the plugin's options (`{ python }`);
 * `OPENPHYSICS_HOOK_PYTHON` overrides it. With neither, `setup` registers
 * nothing and writes only a trace line: OpenCode 2 hands a plugin no logger and
 * the service's console is not a place a user looks, so the readiness plugin
 * row is what tells the user.
 */

import type { Cleanup, PluginContext, ServerEvent, SessionInfo } from "./types.ts"
import { homedir } from "node:os"
import { isAbsolute, join, resolve } from "node:path"
import { ATTRIBUTION_TOOLS, FILE_TOOLS_V2, IDENTITY_TOOLS, hookSpecific, parseTimeout, runHook, timestamp, trace, warn } from "../common.ts"

/** The first wait before resubscribing to the event stream, and the cap its doubling stops at. */
const INITIAL_BACKOFF_MS = 1000
const MAX_BACKOFF_MS = 30000

/** Consecutive failed session lookups after which the plugin reports them, once. */
const LOOKUP_FAILURES_REPORTED = 3

/**
 * The `session.execution.interrupted` reasons that end a turn. OpenCode's
 * `session/execution.ts` emits `user` and labels any interrupt it does not
 * classify `shutdown`, the label a service shutdown also carries; `shutdown`
 * ends no turn. `superseded` and `inactivity` come from elsewhere in OpenCode,
 * and their classification here is inferred from their names: `superseded`
 * reads as a run another prompt took over (that prompt's `turn_start` may
 * already have posted), so it ends no turn, and `inactivity` reads as a run
 * that stopped, so it ends one.
 */
const TURN_ENDING_INTERRUPTS = new Set(["user", "inactivity"])

/**
 * What the plugin knows of one session: adopted with its parentage, another
 * directory's, or this directory's with its parentage not yet known (the
 * prompt hook saw it and its lookup failed, or it was adopted parentless
 * before the event stream was resubscribed).
 */
type Adopted = { parentID: string | null }
type SessionEntry = Adopted | "foreign" | "unresolved"

const isAdopted = (entry: SessionEntry | undefined): entry is Adopted => typeof entry === "object"

function asRecord(value: unknown): Record<string, unknown> | undefined {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : undefined
}

function stringField(record: Record<string, unknown> | undefined, key: string): string | undefined {
  const value = record?.[key]
  return typeof value === "string" && value ? value : undefined
}

const isChild = (parent: string | null | undefined): parent is string =>
  typeof parent === "string" && parent.length > 0

/**
 * A looked-up session's parent. A fork is a main session even when its record
 * names a `parentID`: OpenCode's `session.forked` requires one, and the fork is
 * the user's own thread, not a subagent.
 */
function parentOfInfo(info: SessionInfo): string | null {
  const record = asRecord(info)
  if (asRecord(record?.["fork"])) return null
  return stringField(record, "parentID") ?? null
}

/**
 * A file tool's path, absolute. OpenCode 2's file tools take paths relative to
 * the session's directory as often as absolute ones; a leading `~` is the
 * user's home; an absolute path is kept as it is.
 */
function absolutePath(value: unknown, cwd: string): string | undefined {
  if (typeof value !== "string" || !value) return undefined
  if (value === "~") return homedir()
  if (value.startsWith("~/") || value.startsWith("~\\")) return join(homedir(), value.slice(2))
  if (isAbsolute(value)) return value
  return resolve(cwd, value)
}

/**
 * The files an `edit` or `patch` result reports in `metadata.files[]`, as
 * absolute paths without the diffs. Each entry's `file` is the path as the
 * session named it, so it is resolved against the plugin's directory. A
 * deleted file is not a written artifact, so an entry whose `status` is
 * `"deleted"` reports nothing.
 */
function touchedFiles(result: unknown, cwd: string): string[] {
  const files = asRecord(asRecord(result)?.["metadata"])?.["files"]
  if (!Array.isArray(files)) return []
  const reduced: string[] = []
  for (const entry of files) {
    if (asRecord(entry)?.["status"] === "deleted") continue
    const filePath = absolutePath(asRecord(entry)?.["file"], cwd)
    if (filePath) reduced.push(filePath)
  }
  return reduced
}

/** `value` when it is an absolute path, else `undefined`. */
function absoluteOnly(value: unknown): string | undefined {
  return typeof value === "string" && value && isAbsolute(value) ? value : undefined
}

/**
 * The absolute targets a `patch` result's `output.applied[]` reports, or
 * `undefined` when the result carries no such list. OpenCode resolved each
 * target itself, and a moved file reports its destination. A deleted file is
 * not a written artifact, so a `delete` change reports nothing.
 */
function appliedTargets(result: unknown): string[] | undefined {
  const applied = asRecord(asRecord(result)?.["output"])?.["applied"]
  if (!Array.isArray(applied)) return undefined
  const targets: string[] = []
  for (const change of applied) {
    const record = asRecord(change)
    if (record?.["type"] === "delete") continue
    const target = absoluteOnly(record?.["target"])
    if (target && !targets.includes(target)) targets.push(target)
  }
  return targets
}

/** Waits `ms`, or less when `signal` aborts first. */
function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((done) => {
    if (signal.aborted) return done()
    const finish = () => {
      clearTimeout(timer)
      signal.removeEventListener("abort", finish)
      done()
    }
    const timer = setTimeout(finish, ms)
    timer.unref?.()
    signal.addEventListener("abort", finish, { once: true })
  })
}

async function setup(ctx: PluginContext): Promise<Cleanup | void> {
  const configured = ctx.options?.["python"]
  const python =
    process.env["OPENPHYSICS_HOOK_PYTHON"] ||
    (typeof configured === "string" && configured ? configured : "")
  if (!python) {
    trace("the OpenCode 2 plugin entry names no interpreter; no hook registered")
    return
  }
  const timeoutMs = parseTimeout()
  // How long a subscription must stay up before its end starts a new streak
  // of stream failures: `OPENPHYSICS_HOOK_STREAM_STABLE_MS`, else the backoff cap.
  const configuredStable = Number(process.env["OPENPHYSICS_HOOK_STREAM_STABLE_MS"])
  const streamStableMs = Number.isFinite(configuredStable) && configuredStable > 0 ? configuredStable : MAX_BACKOFF_MS
  const cwd = resolve(ctx.location?.directory || ctx.location?.project?.directory || ".")
  const workspace = stringField(asRecord(ctx.location), "workspaceID")
  trace(`plugin loaded: python=${python} cwd=${cwd} timeout=${timeoutMs}ms`)

  /**
   * `sessionID -> entry` for the sessions this instance has seen. Adopted from
   * a `session.created` naming this directory, or through `session.get` for a
   * session first met elsewhere: a child whose prompt hook runs before its
   * `session.created` arrives, or a session older than this plugin generation.
   * A session of another directory is remembered as `"foreign"`, from its
   * `session.created` or from one lookup, so it costs at most one. A lookup
   * that fails caches no parentage; a session the prompt hook saw is
   * nonetheless this directory's (the host scopes that hook), so it is
   * remembered as `"unresolved"`, looked up again when next needed, and its
   * run's end posts as a parentless session's, so the `turn_start` its prompt
   * posted is not left without a `turn_end`. Every write goes through `put`
   * and `forget`, and a lookup's answer is written only when no other write
   * for that session happened while it was in flight. Entries are pruned on
   * `session.deleted`, and every verdict and every lookup in flight is
   * withdrawn when the event stream is resubscribed (`invalidate`); each is
   * two short ids, and the generation is rebuilt whenever its own or an
   * earlier plugin definition changes.
   */
  const sessions = new Map<string, SessionEntry>()

  /**
   * The lookups in flight, by session: a write or a removal for a session
   * withdraws every token issued for it, so an answer that arrives after the
   * map moved on is not written over the newer entry, and a resubscription
   * withdraws every token, so an answer read before the stream's gap is never
   * written after it.
   */
  const inFlight = new Map<string, Set<symbol>>()

  function put(sessionID: string, entry: SessionEntry): void {
    inFlight.delete(sessionID)
    sessions.set(sessionID, entry)
  }

  function forget(sessionID: string): void {
    inFlight.delete(sessionID)
    sessions.delete(sessionID)
  }

  function watch(sessionID: string): symbol {
    const token = Symbol(sessionID)
    const tokens = inFlight.get(sessionID) ?? new Set<symbol>()
    tokens.add(token)
    inFlight.set(sessionID, tokens)
    return token
  }

  /** Whether no write for `sessionID` happened since `token` was issued; consumes it. */
  function unchanged(sessionID: string, token: symbol): boolean {
    const tokens = inFlight.get(sessionID)
    const current = tokens?.delete(token) ?? false
    if (tokens && tokens.size === 0) inFlight.delete(sessionID)
    return current
  }

  /**
   * Withdraws every lookup in flight, for a session the map knows or not, and
   * every cached verdict. Run when the event stream is resubscribed: a move
   * during the gap reached no `session.moved` arm, so a verdict from before
   * it, or an answer read before it, may name the session's former location.
   * A withdrawn answer is discarded and the event that waited on it routes as
   * the map then stands — a session with no entry posts nothing, as one no
   * lookup resolves — and each session is resolved again through
   * `session.get` on its next event. A prompt that waited on a withdrawn
   * lookup is routed by its answer, which a move does not change, and nothing
   * of the answer is cached (`hookParent`); a main session routed so, with no
   * entry, posts no `turn_end` when its run end's lookup then fails. An
   * adopted parentless session becomes `"unresolved"`: it was this
   * directory's, so a lookup that fails still posts its run's end as a
   * parentless session's, and one that answers adopts or rejects it as for any
   * session the prompt hook saw. Adopted children and foreign entries are
   * forgotten. An `"unresolved"` entry holds no verdict, every event looks it
   * up already, and it stays; so do the owed reminders.
   */
  function invalidate(): void {
    inFlight.clear()
    for (const [sessionID, entry] of [...sessions]) {
      if (entry === "unresolved") continue
      if (isAdopted(entry) && !isChild(entry.parentID)) put(sessionID, "unresolved")
      else forget(sessionID)
    }
  }

  /** How an event routes for an entry: adopted as it stands, unresolved as parentless, else not at all. */
  function routeOf(entry: SessionEntry | undefined): Adopted | undefined {
    if (isAdopted(entry)) return entry
    return entry === "unresolved" ? { parentID: null } : undefined
  }

  /**
   * `sessionID -> reminder` for the parentless sessions that owe one read
   * reminder. The prompt hook sets it and an empty reminder clears it; the
   * first `context` request that follows consumes it; `session.deleted` and a
   * move out of this directory clear it. A run's end leaves it, so a prompt
   * admitted while a turn runs keeps its reminder across that turn's end. A
   * prompt queued behind a running turn has its reminder delivered on that
   * turn's next request rather than on its own run: the plugin learns of a
   * run's progress from the event stream, after the core has moved on.
   */
  const owed = new Map<string, string>()

  /**
   * Whether a location is this plugin's: `undefined` when it names no
   * directory. The workspaces compare strictly — both absent, or equal — as
   * OpenCode's own `isCurrentLocation` compares them.
   */
  function isOurs(location: unknown): boolean | undefined {
    const ref = asRecord(location)
    const directory = stringField(ref, "directory")
    if (!directory) return undefined
    if (resolve(directory) !== cwd) return false
    return stringField(ref, "workspaceID") === workspace
  }

  /** Consecutive lookups that rejected or ran out of time, and whether this streak was reported. */
  let lookupFailures = 0
  let lookupFailureReported = false

  function lookupFailed(sessionID: string, reason: string): void {
    lookupFailures += 1
    trace(`session lookup failed for ${sessionID}: ${reason}`)
    if (lookupFailures >= LOOKUP_FAILURES_REPORTED && !lookupFailureReported) {
      lookupFailureReported = true
      warn(`${lookupFailures} session lookups in a row failed; last: ${reason}`)
    }
  }

  /**
   * This session's own `Session.Info`, or `undefined`. OpenCode 2 rejects for an
   * id it does not know; anything that is not the asked-for session's record is
   * no answer either, since an adopted entry stands for the life of the
   * generation. The lookup is bounded by the spawn budget: the prompt hook
   * waits on it, and the event path runs it detached from the stream.
   */
  async function lookup(sessionID: string): Promise<SessionInfo | undefined> {
    let timer: ReturnType<typeof setTimeout> | undefined
    try {
      const deadline = new Promise<never>((_, reject) => {
        timer = setTimeout(() => reject(new Error(`no answer within ${timeoutMs} ms`)), timeoutMs)
        timer.unref?.()
      })
      const info = await Promise.race([
        ctx.session.get({ sessionID }),
        deadline,
      ])
      if (!info || typeof info !== "object" || info.id !== sessionID) {
        trace(`session lookup for ${sessionID} returned another record; not adopted`)
        return undefined
      }
      lookupFailures = 0
      lookupFailureReported = false
      return info
    } catch (err) {
      lookupFailed(sessionID, String(err))
      return undefined
    } finally {
      clearTimeout(timer)
    }
  }

  /**
   * Parentage for the prompt hook. OpenCode fires it only for this directory's
   * sessions, so a lookup's answer is adopted without a location check.
   * `undefined` is "not known", which routes as parentless. When the map moved
   * on during the lookup and holds an adopted entry (a `session.created`
   * arrived), that entry is the answer. A lookup withdrawn otherwise — the
   * entry written as not adopted or removed, or every lookup withdrawn by a
   * resubscription (`invalidate`) — routes this prompt by its own answer,
   * which a move does not change, and nothing of the answer is cached, so a
   * session left with no entry is looked up again on its next event. A main
   * session whose prompt was routed so, with no entry, posts no `turn_end`
   * when its run end's lookup then fails: no `"unresolved"` entry stands for
   * its `turn_start`.
   */
  async function hookParent(sessionID: string): Promise<string | null | undefined> {
    const known = sessions.get(sessionID)
    if (isAdopted(known)) return known.parentID
    const token = watch(sessionID)
    const info = await lookup(sessionID)
    if (!unchanged(sessionID, token)) {
      const now = sessions.get(sessionID)
      if (isAdopted(now)) return now.parentID
      return info ? parentOfInfo(info) : undefined
    }
    if (!info) {
      put(sessionID, "unresolved")
      return undefined
    }
    const parentID = parentOfInfo(info)
    put(sessionID, { parentID })
    return parentID
  }

  /**
   * The entry a lookup's answer earns. A session the prompt hook saw, or an
   * event placed in this directory, is ours unless the answer names another
   * directory; any other session is ours only when the answer names this one.
   */
  function verdictOf(info: SessionInfo, placedHere: boolean): SessionEntry {
    const ours = isOurs(info.location)
    if (ours === false || (!placedHere && ours !== true)) return "foreign"
    return { parentID: parentOfInfo(info) }
  }

  /** Parentage for a tool hook: the map's, never a lookup's, so the stamp never waits on one. */
  function cachedParent(sessionID: string): string | null {
    const known = sessions.get(sessionID)
    return isAdopted(known) ? known.parentID : null
  }

  /**
   * The adopted entry for an event's session, resolving an unseen one once. An
   * `"unresolved"` session routes as parentless when its lookup fails again; a
   * session no hook has seen and no lookup resolves gets no entry, and posts
   * nothing. An answer naming another directory is cached as foreign, the
   * prompt hook's evidence having held only when it ran. When the map moved
   * on during the lookup, the map's entry decides.
   */
  async function eventEntry(sessionID: string): Promise<Adopted | undefined> {
    const known = sessions.get(sessionID)
    if (known === "foreign") return undefined
    if (isAdopted(known)) return known
    const token = watch(sessionID)
    const info = await lookup(sessionID)
    if (!unchanged(sessionID, token)) return routeOf(sessions.get(sessionID))
    if (!info) return routeOf(known)
    const entry = verdictOf(info, known === "unresolved")
    put(sessionID, entry)
    return isAdopted(entry) ? entry : undefined
  }

  function baseEnvelope(sessionID: string, parent: string | null | undefined): Record<string, unknown> {
    return {
      harness: "opencode",
      session_id: sessionID,
      parent_session_id: isChild(parent) ? parent : null,
      cwd,
      timestamp: timestamp(),
    }
  }

  /**
   * Runs `work` without holding up the caller. An unhandled rejection in a
   * detached promise is a process-level defect in the service, so every one
   * ends in this `.catch`.
   */
  function detach(label: string, work: () => Promise<unknown>): void {
    Promise.resolve()
      .then(work)
      .catch((err) => warn(`${label} failed: ${String(err)}`))
  }

  /**
   * Awaits one registration after `execute.before`'s. A host that refuses it
   * leaves the plugin running without that hook and with the attribution stamp
   * in place, and the refusal is warned: the plugin otherwise looks loaded.
   */
  async function register(name: string, registration: () => Promise<unknown>): Promise<void> {
    try {
      await registration()
    } catch (err) {
      warn(`the ${name} registration was refused: ${String(err)}`)
    }
  }

  // First, before any other registration: the attribution stamp is the one
  // hook the daemon's brief binding depends on.
  await ctx.tool.hook("execute.before", async (e) => {
    try {
      const tool = e?.tool
      if (typeof tool !== "string") return
      const identity = IDENTITY_TOOLS.has(tool)
      const attribution = ATTRIBUTION_TOOLS.has(tool)
      if (!identity && !attribution) return
      // A nullish input is an empty one (OpenCode's MCP tools read `input ?? {}`):
      // it is stamped too, and replaced whole, since the core runs the tool on
      // the event's `input` as it stands after the hook.
      const record = e.input === undefined || e.input === null ? undefined : asRecord(e.input)
      if (!record && e.input !== undefined && e.input !== null) return
      const input: Record<string, unknown> = record ?? {}

      const sessionID = e.sessionID
      // Every attributed call is stamped with the calling session's own id,
      // main thread included — the same value Claude Code and Codex inject
      // through their `agent_id || session_id` fallback. An unstamped
      // main-thread call would resolve to the latest open id-less binding.
      const envelope: Record<string, unknown> = {
        ...baseEnvelope(sessionID, cachedParent(sessionID)),
        hook_event_name: "PreToolUse",
        tool_name: tool,
        tool_input: input,
        call_id: e.id,
        agent_id: sessionID,
      }

      const jobs: Promise<unknown>[] = [
        (async () => {
          const payload = await runHook(python, "pre_call", envelope, timeoutMs)
          const updated = asRecord(hookSpecific(payload, "updatedInput"))
          if (!updated) return
          // Key by key, onto the event's own `input`: that object is what the
          // core decodes against the tool's input schema and runs the tool with.
          // A call that carried no input gets the answer as its input.
          if (!record) {
            e.input = updated
            return
          }
          for (const [key, value] of Object.entries(updated)) {
            input[key] = value
          }
        })(),
      ]
      if (identity) jobs.push(runHook(python, "main_identity", envelope, timeoutMs))
      await Promise.all(jobs)
    } catch (err) {
      warn(`execute.before hook failed: ${String(err)}`)
    }
  })

  await register("execute.after", () =>
    ctx.tool.hook("execute.after", async (e) => {
      try {
        if (e?.status !== "completed") return
        const tool = e.tool
        if (typeof tool !== "string" || !FILE_TOOLS_V2.has(tool)) return

        // Paths only, absolute, in the OpenCode 1 envelope shape: `write`'s
        // input carries the whole file and a `patch` result every diff, and
        // `log_write` reads `tool_input.filePath` and
        // `metadata.files[].filePath` alone. A target OpenCode resolved itself
        // wins over one rebuilt here: `write` reports its own in
        // `output.target`, `patch` one per applied change; `edit` reports
        // none, so its `path` argument is resolved against this directory.
        const named = asRecord(e.input)?.["path"]
        const inputPath =
          tool === "write"
            ? (absoluteOnly(asRecord(asRecord(e.result)?.["output"])?.["target"]) ?? absolutePath(named, cwd))
            : absolutePath(named, cwd)
        const targets = tool === "patch" ? appliedTargets(e.result) : undefined
        const files = (targets ?? touchedFiles(e.result, cwd)).map((filePath) => ({ filePath }))
        const envelope: Record<string, unknown> = {
          ...baseEnvelope(e.sessionID, cachedParent(e.sessionID)),
          hook_event_name: "PostToolUse",
          tool_name: tool,
          tool_input: inputPath ? { filePath: inputPath } : {},
          call_id: e.id,
          // A write is attributed to whichever session made it, main or child.
          agent_id: e.sessionID,
        }
        if (files.length) envelope["tool_result"] = { metadata: { files } }
        await runHook(python, "log_write", envelope, timeoutMs)
      } catch (err) {
        warn(`execute.after hook failed: ${String(err)}`)
      }
    }),
  )

  await register("prompt", () =>
    ctx.session.hook("prompt", async (e) => {
      try {
        const sessionID = e?.sessionID
        if (typeof sessionID !== "string" || !sessionID) return
        const parent = await hookParent(sessionID)
        if (isChild(parent)) return // a subagent's prompt is not a main-thread turn

        const envelope = baseEnvelope(sessionID, parent)
        // Concurrently, each bounded by the spawn budget, so a wedged
        // interpreter delays the prompt once rather than twice.
        await Promise.all([
          runHook(python, "turn_start", envelope, timeoutMs),
          (async () => {
            const payload = await runHook(python, "session_read_reminder", envelope, timeoutMs)
            const text = hookSpecific(payload, "additionalContext")
            if (typeof text !== "string" || !text) {
              owed.delete(sessionID)
              return
            }
            // Not written into `e.prompt`: an edit there becomes the user's own
            // persisted words. The `context` hook delivers it instead.
            owed.set(sessionID, text)
          })(),
        ])
      } catch (err) {
        warn(`prompt hook failed: ${String(err)}`)
      }
    }),
  )

  await register("context", () =>
    ctx.session.hook("context", (e) => {
      try {
        const sessionID = e?.sessionID
        if (typeof sessionID !== "string") return
        // A child owes nothing: a prompt whose parentage lookup failed was
        // routed as parentless, and the session map may know better by now.
        const known = sessions.get(sessionID)
        if (isAdopted(known) && isChild(known.parentID)) {
          owed.delete(sessionID)
          return
        }
        const text = owed.get(sessionID)
        if (!text || !Array.isArray(e.system)) return
        // System context for this one request: never persisted, and the
        // continuations of the same turn find nothing left to deliver.
        e.system.push({ type: "text", text })
        owed.delete(sessionID)
      } catch (err) {
        warn(`context hook failed: ${String(err)}`)
      }
    }),
  )

  async function handle(event: ServerEvent): Promise<void> {
    const type = event?.type
    const data = asRecord(event?.data)
    if (typeof type !== "string" || !data) return
    const sessionID = stringField(data, "sessionID")
    if (!sessionID) return

    switch (type) {
      case "session.created": {
        // `data.location` is required on this event; the envelope's own
        // `location` is optional and only the fallback. A creation naming no
        // location at all is left to a lookup.
        const ours = isOurs(data["location"]) ?? isOurs(event.location)
        if (ours === undefined) return
        const parentID = stringField(data, "parentID") ?? null
        put(sessionID, ours ? { parentID } : "foreign")
        // A child's prompt can precede its creation event; the reminder it was
        // marked as owing is a main thread's, so it goes.
        if (parentID) owed.delete(sessionID)
        return
      }
      case "session.forked": {
        // A fork is the user's own thread, a main session, whatever its
        // creation event carried.
        const known = sessions.get(sessionID)
        if (isAdopted(known) || known === "unresolved") put(sessionID, { parentID: null })
        return
      }
      case "session.deleted": {
        forget(sessionID)
        owed.delete(sessionID)
        return
      }
      case "session.moved": {
        const ours = isOurs(data["location"]) ?? isOurs(event.location)
        if (ours === undefined) return
        if (!ours) {
          forget(sessionID)
          owed.delete(sessionID)
          return
        }
        const known = sessions.get(sessionID)
        if (isAdopted(known)) return
        // A foreign verdict no longer holds; an unresolved entry stays one
        // until a lookup answers. The lookup is detached, like the run-ending
        // events', so it never stalls the stream.
        if (known === "foreign") forget(sessionID)
        const token = watch(sessionID)
        detach(`session.moved for ${sessionID}`, async () => {
          const info = await lookup(sessionID)
          // Consumed whether or not the lookup answered, so no token is left behind.
          if (!unchanged(sessionID, token) || !info) return
          put(sessionID, verdictOf(info, true))
        })
        return
      }
      case "session.execution.succeeded":
      case "session.execution.failed":
      case "session.execution.interrupted": {
        if (type === "session.execution.interrupted" && !TURN_ENDING_INTERRUPTS.has(String(data["reason"]))) {
          return
        }
        // Detached, lookup included, so a slow `session.get` never stalls the
        // stream. A session this plugin cannot resolve posts nothing: it may be
        // another directory's.
        const runEnd = async () => {
          const entry = await eventEntry(sessionID)
          if (!entry) return
          if (isChild(entry.parentID)) {
            // The child session's own id is the agent id the daemon resolves
            // the brief from.
            await runHook(python, "subagent_stop", { ...baseEnvelope(sessionID, entry.parentID), agent_id: sessionID }, timeoutMs)
          } else {
            await runHook(python, "turn_end", baseEnvelope(sessionID, null), timeoutMs)
          }
        }
        detach(`${type} for ${sessionID}`, runEnd)
        return
      }
    }
  }

  const controller = new AbortController()
  const signal = controller.signal

  /**
   * Consumes the service's event stream until cleanup aborts it. A stream that
   * fails, or completes while the signal is not aborted, is resubscribed with
   * exponential backoff. On unload the host runs this plugin's cleanup before
   * its stream finalizer, so a clean unload aborts first and never reaches the
   * completion branch; a completion with the signal still clear is one the
   * plugin did not ask for, answered like a failure. Each is reported once per
   * streak, a streak ending when a subscription has stayed up longer than
   * `streamStableMs`, so a stream that flaps reports once and an outage after
   * a long healthy spell reports again. Every resubscription first withdraws
   * the cached verdicts and the lookups in flight (`invalidate`): the events of
   * the gap are gone. Hook spawns and the lookups of the run-ending and move
   * events are detached, so neither a slow interpreter nor a slow lookup stalls
   * the stream.
   */
  async function consume(): Promise<void> {
    let backoff = INITIAL_BACKOFF_MS
    let completionReported = false
    let failureReported = false
    let subscribedAt = 0
    /**
     * A subscription that outlived the threshold ends the streak: both reports
     * re-arm, and the next resubscription waits the initial backoff. Measured
     * on the monotonic clock, which suspends and clock changes leave alone.
     */
    const settle = () => {
      if (performance.now() - subscribedAt <= streamStableMs) return
      completionReported = false
      failureReported = false
      backoff = INITIAL_BACKOFF_MS
    }
    let resubscribing = false
    while (!signal.aborted) {
      if (resubscribing) invalidate()
      resubscribing = true
      subscribedAt = performance.now()
      try {
        for await (const event of ctx.event.subscribe({ signal })) {
          if (signal.aborted) return
          backoff = INITIAL_BACKOFF_MS
          try {
            await handle(event)
          } catch (err) {
            warn(`event ${String(event?.type)} failed: ${String(err)}`)
          }
        }
        if (signal.aborted) return
        settle()
        if (!completionReported) {
          completionReported = true
          warn(`the event stream ended unasked; resubscribing in ${backoff} ms`)
        }
      } catch (err) {
        if (signal.aborted) return
        settle()
        if (!failureReported) {
          failureReported = true
          warn(`the event stream failed; resubscribing in ${backoff} ms: ${String(err)}`)
        } else {
          trace(`the event stream failed again; resubscribing in ${backoff} ms: ${String(err)}`)
        }
      }
      await sleep(backoff, signal)
      backoff = Math.min(backoff * 2, MAX_BACKOFF_MS)
    }
  }
  // The subscription's own containment is `consume`'s: a `subscribe` that
  // throws is a failed stream, resubscribed with backoff.
  detach("event loop", consume)

  return () => controller.abort()
}

export default { id: "openphysics", setup }
