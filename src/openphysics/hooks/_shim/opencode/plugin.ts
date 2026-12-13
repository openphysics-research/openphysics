/**
 * OpenPhysics hook shim for OpenCode.
 *
 * OpenCode's only hook surface is an in-process plugin, so this file is the
 * whole registration: the adapter writes one `plugin` entry into
 * `<root>/.opencode/opencode.json` naming this file inside the installed
 * OpenPhysics package (`providers/opencode/hooks_settings.py`), and OpenCode
 * loads it. The project carries no OpenPhysics JavaScript; upgrading
 * OpenPhysics upgrades the shim.
 *
 * It is a translator, not a hook. Every OpenCode event it maps becomes one
 * spawn of a shared Python hook module —
 *
 *     <python> -P -m openphysics.hooks.<module> --harness opencode
 *
 * — with a JSON envelope on stdin, so every Layer-1 harness still injects
 * through the same `openphysics.hooks.pre_call`. The envelope, the per-hook
 * mapping and the failure rule are the hooks contract's OpenCode
 * registration rules.
 *
 * Two OpenCode facts shape everything below.
 *
 * 1. `plugin.trigger` hands one shared `output` object to every hook and
 *    ignores what a hook returns, so an in-place write lands and a
 *    reassignment is dropped. `output.args` is stamped key by key and the
 *    reminder part is *pushed* onto `output.parts`.
 * 2. Every event carries the calling session's id and nothing else that names
 *    the thread, so the `sessionID -> parentID` map below is what tells a
 *    subagent from a main thread. It routes the band-3 signals — a child's
 *    idle is a `subagent_stop`, a parentless one a `turn_end` — while every
 *    attributed tool call is stamped with the calling session's own id
 *    regardless, the way the other two Layer-1 harnesses do it.
 *
 * The tool-name sets, the spawn helper `runHook` and the envelope helpers live
 * in `common.ts` beside this file, shared with the OpenCode 2 plugin in `v2/`.
 *
 * The interpreter arrives in the plugin's own options (`{ python }`), written
 * beside the spec by the same adapter call. `OPENPHYSICS_HOOK_PYTHON`
 * overrides it. With neither, every hook is a no-op and one warning is
 * reported: a guessed interpreter that lacks `openphysics` fails exactly like
 * no hook at all, while looking configured.
 *
 * Warnings go to OpenCode's own log, through the client's `app.log`, each
 * message beginning `openphysics: `: OpenCode 1 draws a line written to this
 * process's stderr into its terminal interface. A log call that rejects or throws, and a client without `app`,
 * cost the warning and nothing else.
 *
 * Env:
 *   OPENPHYSICS_HOOK_PYTHON      interpreter override (test harnesses)
 *   OPENPHYSICS_HOOK_TIMEOUT_MS  per-spawn budget, default 15000
 *   OPENPHYSICS_HOOK_DEBUG       "1" traces every spawn to stderr, and copies
 *                                every warning there too
 */

import type { Plugin } from "@opencode-ai/plugin"
import { ATTRIBUTION_TOOLS, FILE_TOOLS_V1, IDENTITY_TOOLS, filePathOnly, hookSpecific, parseTimeout, patchedFiles, runHook, timestamp, trace } from "./common.ts"

/** OpenCode 1's file tools, both arms; `common.ts` documents the two shapes. */
const FILE_TOOLS = FILE_TOOLS_V1

/** Marks the part this shim pushes, so a later reader can tell it from OpenCode's own synthetic parts. */
const REMINDER_MARKER = "session_read_reminder"

/** A `prt`-prefixed part id; `session/schema.ts` requires the prefix. */
function partId(): string {
  return `prt_openphysics${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`
}

export const OpenPhysicsPlugin: Plugin = async (input, options) => {
  // Every warning of this plugin and of the hooks it spawns goes through here.
  // OpenCode 1's log line shows the message and not the service, so the
  // message names OpenPhysics itself, as the stderr line does; `trace`'s copy
  // gets that prefix from `warn`.
  const report = (message: string): void => {
    try {
      const logged: any = (input as any)?.client?.app?.log?.({
        body: { service: "openphysics", level: "warn", message: `openphysics: ${message}` },
      })
      if (logged && typeof logged.then === "function") logged.then(undefined, () => {})
    } catch {
      // A plugin that cannot even report is still not allowed to break the turn.
    }
    trace(message)
  }
  const configured = options?.["python"]
  const python =
    process.env["OPENPHYSICS_HOOK_PYTHON"] ||
    (typeof configured === "string" && configured ? configured : "")
  const timeoutMs = parseTimeout()
  const cwd = input.directory || input.worktree || process.cwd()

  if (!python) {
    report(
      "the OpenCode plugin entry names no interpreter (its options carry no " +
        "`python`), so OpenPhysics hooks are inert. Re-run the OpenCode setup " +
        "action to rewrite .opencode/opencode.json.",
    )
    return {}
  }
  trace(`shim loaded: python=${python} cwd=${cwd} timeout=${timeoutMs}ms`)

  /**
   * `sessionID -> parentID`, learned from `session.created` and filled in from
   * the SDK for a session created before this process started (a resumed
   * session, or a second server attaching). `undefined` means "not known":
   * band-3 routing then treats the session as parentless, which is the
   * cosmetic error of the two (a stray `turn_end` marker rather than a
   * `subagent_stop` the daemon would refuse).
   *
   * Nothing evicts from the map, and nothing needs to: plugin state is built
   * through `InstanceState.make` (`plugin/index.ts`), so this closure is per
   * Instance and per directory rather than global to a server, and each entry
   * is two short ids.
   */
  const parents = new Map<string, string | null>()

  async function parentOf(sessionID: string): Promise<string | null | undefined> {
    if (parents.has(sessionID)) return parents.get(sessionID)
    try {
      // `PluginInput.client` is the **v1** SDK client, whose generated
      // `session.get` takes `{ path: { id } }` — the flat `{ sessionID }` form
      // belongs to the hand-written v2 wrapper and would send the literal
      // `/session/{id}`.
      const result: any = await input.client.session.get({ path: { id: sessionID } })
      const info = result?.data
      if (!info || typeof info.id !== "string") {
        // The v1 client resolves on a non-2xx rather than throwing, so an
        // absent `data` is the failure shape and the `catch` below never sees
        // it. Report unknown *without* caching: a wrong `null` here would
        // stand for the life of the instance and misroute every later signal
        // for this session, where a miss only costs one more lookup.
        trace(
          `parent lookup for ${sessionID} returned no session: ` +
            `${JSON.stringify(result?.error ?? null)}`,
        )
        return undefined
      }
      const parentID = typeof info.parentID === "string" && info.parentID ? info.parentID : null
      parents.set(sessionID, parentID)
      return parentID
    } catch (err) {
      trace(`parent lookup failed for ${sessionID}: ${String(err)}`)
      return undefined
    }
  }

  const isChild = (parent: string | null | undefined): parent is string =>
    typeof parent === "string" && parent.length > 0

  function baseEnvelope(sessionID: string, parent: string | null | undefined) {
    return {
      harness: "opencode",
      session_id: sessionID,
      parent_session_id: isChild(parent) ? parent : null,
      cwd,
      timestamp: timestamp(),
    }
  }

  return {
    event: async ({ event }) => {
      try {
        const e = event as { type?: string; properties?: Record<string, any> }
        const type = e?.type
        if (type === "session.created") {
          const info = e.properties?.["info"]
          if (info && typeof info["id"] === "string") {
            const parentID = typeof info["parentID"] === "string" ? info["parentID"] : null
            parents.set(info["id"], parentID)
          }
          return
        }
        // Turn liveness keys on `session.status`, never the deprecated
        // `session.idle` the schema publishes as a strict subset of it.
        if (type !== "session.status") return
        const props = e.properties ?? {}
        if (props["status"]?.["type"] !== "idle") return
        const sessionID = props["sessionID"]
        if (typeof sessionID !== "string" || !sessionID) return

        const parent = await parentOf(sessionID)
        const envelope: Record<string, unknown> = baseEnvelope(sessionID, parent)
        if (isChild(parent)) {
          // The child session's own id is the agent id the daemon resolves the
          // brief from.
          envelope["agent_id"] = sessionID
          await runHook(python, "subagent_stop", envelope, timeoutMs, report)
        } else {
          await runHook(python, "turn_end", envelope, timeoutMs, report)
        }
      } catch (err) {
        report(`event hook failed: ${String(err)}`)
      }
    },

    "chat.message": async (inp, out) => {
      try {
        const sessionID = inp?.sessionID
        if (typeof sessionID !== "string" || !sessionID) return
        const parent = await parentOf(sessionID)
        if (isChild(parent)) return // a subagent's prompt is not a main-thread turn

        const parts: any[] = Array.isArray(out?.parts) ? (out.parts as any[]) : []
        // A finished background subagent is injected into its parent as a fresh
        // `chat.message` whose parts are all `synthetic`; a real user turn
        // always carries at least one part that is not.
        if (!parts.some((part) => part && !part["synthetic"])) return

        const envelope: Record<string, unknown> = baseEnvelope(sessionID, parent)
        const messageID =
          (typeof inp?.messageID === "string" && inp.messageID) ||
          (typeof (out?.message as any)?.["id"] === "string" ? (out.message as any)["id"] : "")

        await Promise.all([
          runHook(python, "turn_start", envelope, timeoutMs, report),
          (async () => {
            const payload = await runHook(python, "session_read_reminder", envelope, timeoutMs, report)
            const text = hookSpecific(payload, "additionalContext")
            if (typeof text !== "string" || !text) return
            if (!messageID) {
              report("read reminder skipped: the chat.message hook carried no message id")
              return
            }
            if (parts.some((part) => part?.["metadata"]?.["openphysics"] === REMINDER_MARKER)) return
            // Push, never reassign: the caller keeps its own reference to this
            // array and ignores what the hook returns. The full part shape is
            // required — a hook-pushed part bypasses the caller's `assign` step,
            // and a part that fails to decode is logged as invalid and saved
            // regardless, so an incomplete one reaches the session as it stands.
            parts.push({
              id: partId(),
              sessionID,
              messageID,
              type: "text",
              text,
              synthetic: true,
              metadata: { openphysics: REMINDER_MARKER },
            })
          })(),
        ])
      } catch (err) {
        report(`chat.message hook failed: ${String(err)}`)
      }
    },

    "tool.execute.before": async (inp, out) => {
      try {
        const tool = inp?.tool
        if (typeof tool !== "string") return
        const identity = IDENTITY_TOOLS.has(tool)
        const attribution = ATTRIBUTION_TOOLS.has(tool)
        if (!identity && !attribution) return
        const args = out?.args
        if (!args || typeof args !== "object") return

        const sessionID = inp.sessionID
        // Every attributed call is stamped with the calling session's own id,
        // main thread included — the same value Claude Code and Codex inject
        // through their `agent_id || session_id` fallback. Leaving a main
        // thread's call unstamped is not neutral: the daemon resolves a
        // missing id to the latest open id-less binding, which would attribute
        // a main-thread call to a stray subagent's brief.
        const envelope: Record<string, unknown> = {
          ...baseEnvelope(sessionID, await parentOf(sessionID)),
          hook_event_name: "PreToolUse",
          tool_name: tool,
          tool_input: args,
          call_id: inp.callID,
          agent_id: sessionID,
        }

        const jobs: Promise<unknown>[] = [
          (async () => {
            const payload = await runHook(python, "pre_call", envelope, timeoutMs, report)
            const updated = hookSpecific(payload, "updatedInput")
            if (!updated || typeof updated !== "object") return
            // Key by key, in place: OpenCode passes this same object on to
            // `execute(args, opts)` and on to `client.callTool`, so replacing
            // the reference would be lost.
            for (const [key, value] of Object.entries(updated as Record<string, unknown>)) {
              ;(args as Record<string, unknown>)[key] = value
            }
          })(),
        ]
        if (identity) jobs.push(runHook(python, "main_identity", envelope, timeoutMs, report))
        await Promise.all(jobs)
      } catch (err) {
        report(`tool.execute.before hook failed: ${String(err)}`)
      }
    },

    "tool.execute.after": async (inp, out) => {
      try {
        const tool = inp?.tool
        if (typeof tool !== "string") return
        const metadata = (out as any)?.metadata
        if (tool === "task") {
          // A background dispatch returns here before its child is idle, so the
          // child's `subagent_stop` arrives after the parent's task result.
          // Nothing keys on the ordering; the discriminator is recorded because
          // it is the only reliable one (a nominally-foreground call can be
          // promoted, so the request parameter does not answer it).
          if (metadata?.["background"] === true) {
            trace(`task ${inp.callID} returned as a background dispatch; child still running`)
          }
          return
        }
        if (!FILE_TOOLS.has(tool)) return

        // Paths only, on both halves. `write`'s arguments carry the whole
        // file and `apply_patch`'s result carries every diff, and the envelope
        // crosses a pipe to a process that reads neither: `log_write` wants
        // `args.filePath` or `metadata.files[].filePath` and nothing else. An
        // envelope larger than the pipe's buffer is also what turns an
        // interpreter that dies without reading it into a pipe error.
        const envelope: Record<string, unknown> = {
          ...baseEnvelope(inp.sessionID, await parentOf(inp.sessionID)),
          hook_event_name: "PostToolUse",
          tool_name: tool,
          tool_input: filePathOnly(inp.args),
          tool_result: { metadata: { files: patchedFiles(metadata) } },
          call_id: inp.callID,
          // A write is attributed to whichever session made it, main or child.
          agent_id: inp.sessionID,
        }
        await runHook(python, "log_write", envelope, timeoutMs, report)
      } catch (err) {
        report(`tool.execute.after hook failed: ${String(err)}`)
      }
    },
  }
}
