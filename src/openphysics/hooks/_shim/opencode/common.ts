/**
 * What the two OpenPhysics plugins for OpenCode share.
 *
 * `plugin.ts` beside this file is the OpenCode 1 plugin; `v2/server.ts` is the
 * OpenCode 2 plugin. Both are translators that spawn the shared Python hook
 * modules —
 *
 *     <python> -P -m openphysics.hooks.<module> --harness opencode
 *
 * — with a JSON envelope on stdin. What both plugins use lives here, so the
 * two cannot drift apart: the attribution and identity tool sets (each
 * major's file-tool set sits beside them), the spawn helper `runHook`, the
 * envelope's `timestamp`, `hookSpecific` for reading a module's answer, and
 * `warn`, `trace` and `parseTimeout`. `filePathOnly` and `patchedFiles`
 * reduce OpenCode 1's file-tool shapes for `plugin.ts`. Each
 * plugin builds the rest of the envelope, and its session map, over its own
 * major's event shapes.
 *
 * This module exports helpers only, never a plugin: OpenCode 1's loader walks
 * the exports of the entry module it was handed, and this is not that module.
 *
 * Env:
 *   OPENPHYSICS_HOOK_TIMEOUT_MS        per-spawn budget, default 15000
 *   OPENPHYSICS_HOOK_DEBUG             "1" traces every spawn to stderr
 *   OPENPHYSICS_HOOK_STREAM_STABLE_MS  OpenCode 2 only: how long an event
 *                                      subscription must stay up to end a
 *                                      streak of stream failures, default
 *                                      30000 (the resubscription backoff cap)
 */

import { spawn } from "node:child_process"

/**
 * The OpenPhysics MCP tools whose calls carry the per-subagent attribution id.
 * OpenCode surfaces an MCP tool as `<server>_<tool>` with every character
 * outside `[A-Za-z0-9_-]` replaced by `_`, so these are the wire names, not the
 * canonical ids. A plugin is a static file OpenCode imports directly and cannot
 * read Python, so the list is literal here and a unit test pins it against
 * `providers/_attribution.py`'s `ATTRIBUTION_TOOL_IDS`.
 */
export const ATTRIBUTION_TOOLS = new Set([
  "openphysics_comm_get_brief",
  "openphysics_comm_write_report",
  "openphysics_comm_judge_prenode",
  "openphysics_comm_judge_file",
  "openphysics_comm_judge_target_completion",
  "openphysics_comm_get_judgments",
  "openphysics_graph_store_prenode",
  "openphysics_graph_store_prenodes_batch",
  "openphysics_graph_delete_prenode",
  "openphysics_graph_get_my_prenodes",
  "openphysics_graph_judge_node",
  "openphysics_graph_flag_node",
  "openphysics_graph_unflag_node",
  "openphysics_graph_propose_node_edit",
  "openphysics_graph_store_node",
  "openphysics_graph_store_nodes_batch",
  "openphysics_graph_delete_node",
  "openphysics_graph_mark_draft_resolved",
  "openphysics_workflow_record_papercut",
])

/**
 * The tools stamped with the *calling thread's own* session id — the serve
 * cursor's key — rather than a subagent's. Pinned against
 * `SESSION_IDENTITY_TOOL_IDS` by the same test. This is also the tool the
 * main-thread identity hook watches.
 */
export const IDENTITY_TOOLS = new Set(["openphysics_workflow_get_status"])

/**
 * OpenCode 1's built-in file tools, both arms. The tool registry makes them
 * mutually exclusive by model id (`tool/registry.ts:297-300`): GPT-family ids
 * other than `oss` and `gpt-4` register `apply_patch` only, every other model
 * registers `write`/`edit`. `write`/`edit` carry the path in `args.filePath`;
 * `apply_patch` carries only a patch text and reports its touched paths in the
 * result.
 */
export const FILE_TOOLS_V1 = new Set(["write", "edit", "apply_patch"])

/**
 * OpenCode 2's built-in file tools. `write` and `edit` name the file as `path`;
 * `patch` takes only `patchText`; `edit` and `patch` report the files they
 * touched as `result.metadata.files[]` entries whose path is `file`. Paths are
 * often relative to the session's directory.
 */
export const FILE_TOOLS_V2 = new Set(["write", "edit", "patch"])

export const DEBUG = process.env["OPENPHYSICS_HOOK_DEBUG"] === "1"

/**
 * Per-spawn budget. A full `pre_call` spawn measured 61 ms on the reference
 * install, so this
 * is three orders of magnitude of headroom: it exists so a wedged interpreter
 * cannot hold a turn open indefinitely, not to bound normal work.
 */
const DEFAULT_HOOK_TIMEOUT_MS = 15000

export function parseTimeout(): number {
  const raw = Number(process.env["OPENPHYSICS_HOOK_TIMEOUT_MS"])
  return Number.isFinite(raw) && raw > 0 ? raw : DEFAULT_HOOK_TIMEOUT_MS
}

/**
 * One line on the plugin process's stderr: what `runHook` reports a failure
 * through when its caller passes no reporting function of its own, and what
 * `trace` writes through.
 */
export function warn(message: string): void {
  try {
    process.stderr.write(`openphysics: ${message}\n`)
  } catch {
    // A hook that cannot even report is still not allowed to break the turn.
  }
}

export function trace(message: string): void {
  if (DEBUG) warn(message)
}

/** `utc_now()`'s format: second-resolution ISO-8601 in UTC with a `Z` suffix. */
export function timestamp(): string {
  return new Date().toISOString().replace(/\.\d{3}Z$/, "Z")
}

/**
 * Run one hook module and return its parsed stdout, or `null`.
 *
 * `null` covers every failure — a non-zero exit, a spawn that never happened, a
 * timeout, stdout that is not JSON — because none of them is the tool call's
 * problem. The caller applies nothing and the call proceeds; a missing Layer-1
 * stamp then surfaces through the MCP server's fail-loud `comm.get_brief`
 * guard, which is the designed path.
 *
 * Failures are reported through `report`, and through `warn`, the plugin
 * process's stderr, when the caller passes none. A `report` that throws costs
 * the line and nothing else: it is called from timer and stream callbacks,
 * where a throw would reach the top of the event loop. `trace` lines stay on
 * stderr.
 */
export function runHook(
  python: string,
  moduleName: string,
  envelope: Record<string, unknown>,
  timeoutMs: number,
  report: (message: string) => void = warn,
): Promise<Record<string, unknown> | null> {
  const say = (message: string): void => {
    try {
      report(message)
    } catch {}
  }
  return new Promise((resolve) => {
    let settled = false
    const finish = (value: Record<string, unknown> | null) => {
      if (settled) return
      settled = true
      resolve(value)
    }

    let child
    try {
      child = spawn(python, ["-P", "-m", `openphysics.hooks.${moduleName}`, "--harness", "opencode"], {
        stdio: ["pipe", "pipe", "pipe"],
      })
    } catch (err) {
      say(`hook ${moduleName} could not be spawned with ${python}: ${String(err)}`)
      finish(null)
      return
    }

    const started = Date.now()
    const timer = setTimeout(() => {
      say(`hook ${moduleName} exceeded ${timeoutMs} ms; killed`)
      try {
        child.kill("SIGKILL")
      } catch {}
      finish(null)
    }, timeoutMs)

    let stdout = ""
    let stderr = ""
    // Decoded as a stream, so a multibyte character split across two chunks
    // survives.
    child.stdout?.setEncoding("utf8")
    child.stderr?.setEncoding("utf8")
    child.stdout?.on("data", (chunk) => {
      stdout += String(chunk)
    })
    child.stderr?.on("data", (chunk) => {
      stderr += String(chunk)
    })
    child.on("error", (err) => {
      clearTimeout(timer)
      say(`hook ${moduleName} failed to run under ${python}: ${String(err)}`)
      finish(null)
    })
    child.on("close", (code) => {
      clearTimeout(timer)
      // A spawn error or a timeout already reported and settled; `close` fires
      // afterwards too, and a second line for one failure reads as two.
      if (settled) return
      trace(`hook ${moduleName} exit=${code} ms=${Date.now() - started}`)
      if (stderr.trim()) say(`hook ${moduleName} stderr: ${stderr.trim().slice(0, 2000)}`)
      if (code !== 0) {
        say(`hook ${moduleName} exited ${code}; its output was not applied`)
        finish(null)
        return
      }
      const text = stdout.trim()
      if (!text) {
        finish(null)
        return
      }
      try {
        const parsed = JSON.parse(text)
        finish(parsed && typeof parsed === "object" ? (parsed as Record<string, unknown>) : null)
      } catch (err) {
        say(`hook ${moduleName} wrote non-JSON stdout: ${String(err)}`)
        finish(null)
      }
    })

    // The child can close its read end while the envelope is still flushing —
    // an interpreter that dies on import, or our own SIGKILL on timeout. Node
    // then emits EPIPE on `child.stdin`, and an `error` event with no listener
    // is rethrown as an uncaught exception at the top of the event loop: after
    // this promise has already settled, outside every `try` in either plugin,
    // and fatal to the OpenCode process serving the session, which installs no
    // catch-all. The failure is already reported through the `error`/`close`
    // paths, so this listener exists solely to keep a hook that cannot run from
    // taking the host process down with it.
    child.stdin?.on("error", (err) => {
      trace(`hook ${moduleName} stdin closed before the envelope was written: ${String(err)}`)
    })

    try {
      child.stdin?.end(JSON.stringify(envelope))
    } catch (err) {
      clearTimeout(timer)
      say(`hook ${moduleName} stdin write failed: ${String(err)}`)
      try {
        child.kill("SIGKILL")
      } catch {}
      finish(null)
    }
  })
}

/** An OpenCode 1 file tool's arguments, reduced to the one key `log_write` reads. */
export function filePathOnly(args: unknown): Record<string, unknown> {
  const value = (args as Record<string, unknown> | undefined)?.["filePath"]
  return typeof value === "string" && value ? { filePath: value } : {}
}

/** The paths an OpenCode 1 `apply_patch` result reports, without the diffs beside them. */
export function patchedFiles(metadata: unknown): Record<string, unknown>[] {
  const files = (metadata as Record<string, unknown> | undefined)?.["files"]
  if (!Array.isArray(files)) return []
  const reduced: Record<string, unknown>[] = []
  for (const entry of files) {
    const filePath = entry?.["filePath"]
    if (typeof filePath !== "string" || !filePath) continue
    const relativePath = entry?.["relativePath"]
    reduced.push(
      typeof relativePath === "string" ? { filePath, relativePath } : { filePath },
    )
  }
  return reduced
}

/** `hookSpecificOutput.<key>` off a hook module's parsed stdout. */
export function hookSpecific(payload: Record<string, unknown> | null, key: string): unknown {
  if (!payload) return undefined
  const specific = payload["hookSpecificOutput"]
  if (!specific || typeof specific !== "object") return undefined
  return (specific as Record<string, unknown>)[key]
}
