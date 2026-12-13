/**
 * The slice of OpenCode 2's plugin context that `server.ts` uses, as types.
 *
 * Declared here rather than imported from `@opencode/plugin`: the plugin ships
 * inside the OpenPhysics package with no `node_modules` beside it, so a value
 * import of the SDK would not resolve, and `server.ts` imports this file with
 * `import type` only, which erases it. The shapes follow `@opencode/plugin`
 * 2.1.2 (`promise/{plugin,tool,session,event,registration}.ts`) and
 * `@opencode/schema` (`location.ts`, `event.ts`, `session.ts`,
 * `session-event.ts`), narrowed to the fields the plugin reads or writes.
 */

/** Where a session or event lives (`Location.Ref`). */
export interface LocationRef {
  readonly directory: string
  readonly workspaceID?: string
}

/** Where this plugin instance loaded (`Location.Info`). */
export interface LocationInfo extends LocationRef {
  readonly project: {
    readonly id: string
    readonly directory: string
    readonly canonical: string
  }
}

export interface Registration {
  readonly dispose: () => Promise<void>
}

export interface ToolExecuteBefore {
  tool: string
  readonly sessionID: string
  readonly agent: string
  readonly messageID: string
  readonly id: string
  input: unknown
}

export interface ToolResult {
  readonly output?: unknown
  readonly content?: unknown
  readonly metadata?: Record<string, unknown>
}

export type ToolExecuteAfter = {
  readonly tool: string
  readonly sessionID: string
  readonly agent: string
  readonly messageID: string
  readonly id: string
  readonly input: unknown
} & (
  | { readonly status: "completed"; result: ToolResult }
  | { readonly status: "error"; error: unknown }
)

export interface ToolHooks {
  readonly "execute.before": ToolExecuteBefore
  readonly "execute.after": ToolExecuteAfter
}

export type Delivery = "steer" | "queue"

export interface SessionPrompt {
  readonly sessionID: string
  readonly messageID: string
  prompt: {
    text: string
    files?: unknown[]
    agents?: unknown[]
    skills?: unknown[]
  }
  metadata?: Record<string, unknown>
  delivery: Delivery
}

/** One system-context part (`@opencode/ai` `SystemPart`). */
export interface SystemPart {
  type: "text"
  text: string
  cache?: unknown
  metadata?: Record<string, unknown>
}

export interface SessionContext {
  readonly sessionID: string
  readonly agent: string
  system: SystemPart[]
}

export interface SessionHooks {
  readonly prompt: SessionPrompt
  readonly context: SessionContext
}

/** `Session.Info`, narrowed. */
export interface SessionInfo {
  readonly id: string
  readonly parentID?: string
  readonly fork?: { readonly sessionID: string; readonly boundary: unknown }
  readonly location: LocationRef
}

/** A server event as `event.subscribe` yields it (`Event.Payload`). */
export interface ServerEvent {
  readonly id: string
  readonly type: string
  readonly created: number
  readonly location?: LocationRef
  readonly durable?: { readonly aggregateID: string; readonly seq: number; readonly version: number }
  readonly data: Record<string, unknown>
}

export type Hooks<Spec> = <Name extends keyof Spec>(
  name: Name,
  callback: (event: Spec[Name]) => Promise<void> | void,
) => Promise<Registration>

export interface PluginContext {
  readonly location: LocationInfo
  readonly options: Record<string, unknown>
  readonly tool: { readonly hook: Hooks<ToolHooks> }
  readonly session: {
    readonly hook: Hooks<SessionHooks>
    readonly get: (input: { sessionID: string }) => Promise<SessionInfo>
  }
  readonly event: {
    readonly subscribe: (options?: { signal?: AbortSignal }) => AsyncIterable<ServerEvent>
  }
}

export type Cleanup = () => Promise<void> | void

export interface PluginDefinition {
  readonly id: string
  readonly setup: (context: PluginContext) => Promise<Cleanup | void> | Cleanup | void
}
