/**
 * Typed SSE event taxonomy + per-panel subscription registry.
 *
 * The daemon emits one named event per state-revision channel.
 * Panels declare which event names
 * trigger their refresh; the central dispatcher in `extension.ts`
 * routes incoming frames through this registry so each panel only
 * re-fetches when its subscribed channel advances.
 *
 * Adding a new event:
 *   1. Add its name to `OpenPhysicsEventName`.
 *   2. Add its payload shape under `OpenPhysicsEventPayloads`.
 *   3. Panels that care call `subscribe(<name>, handler)`.
 *
 * Wiring rule: the daemon's `state_changed` catch-all
 * still fires when no typed channel advances in a poll tick. Panels
 * that need broad refresh (e.g. legacy ports not yet migrated to a
 * typed subscription) may subscribe to it; new panels should subscribe
 * to the narrow channel that actually matches their data source.
 */

export type RevisionPayload = { revision: number };
export type HelloPayload = { initialized: boolean };
export type SkillsReloadPayload = { registry_revision: number };
export type StateChangedPayload = { initialized: boolean };
export type HeartbeatPayload = { initialized: boolean };

export type OpenPhysicsEventPayloads = {
  hello: HelloPayload;
  skill_library_reloaded: SkillsReloadPayload;
  targets_changed: RevisionPayload;
  guidance_changed: RevisionPayload;
  nodes_changed: RevisionPayload;
  briefs_changed: RevisionPayload;
  cluster_graph_changed: RevisionPayload;
  layout_changed: RevisionPayload;
  settings_changed: RevisionPayload;
  changes_changed: RevisionPayload;
  attention_changed: RevisionPayload;
  liveness_changed: RevisionPayload;
  // Sharing: one channel per part of an origin's history view. The payload
  // names no origin, so a view refetches the origin it shows.
  sharing_origins_changed: RevisionPayload;
  sharing_checkpoints_changed: RevisionPayload;
  sharing_draft_changed: RevisionPayload;
  state_changed: StateChangedPayload;
  heartbeat: HeartbeatPayload;
};

export type OpenPhysicsEventName = keyof OpenPhysicsEventPayloads;

export type EventHandler<N extends OpenPhysicsEventName> = (
  payload: OpenPhysicsEventPayloads[N]
) => void | Promise<void>;

type AnyHandler = (payload: unknown) => void | Promise<void>;

/**
 * Process-local subscription registry. One instance per extension
 * activation; cleared on `dispose()`.
 */
export class TypedEventRegistry {
  private readonly handlers = new Map<OpenPhysicsEventName, Set<AnyHandler>>();

  subscribe<N extends OpenPhysicsEventName>(
    name: N,
    handler: EventHandler<N>
  ): () => void {
    const bucket = this.handlers.get(name) ?? new Set<AnyHandler>();
    bucket.add(handler as AnyHandler);
    this.handlers.set(name, bucket);
    return () => {
      bucket.delete(handler as AnyHandler);
    };
  }

  /**
   * Dispatch a frame from `BackendClient.streamEvents`. Unknown event
   * names are silently dropped so the daemon can grow new typed events
   * without crashing older extension builds.
   */
  dispatch(rawName: string, payload: unknown): void {
    const bucket = this.handlers.get(rawName as OpenPhysicsEventName);
    if (!bucket) {
      return;
    }
    for (const handler of bucket) {
      try {
        const result = handler(payload);
        if (result instanceof Promise) {
          result.catch(() => {
            /* per-handler errors are isolated; they do not abort dispatch */
          });
        }
      } catch {
        /* per-handler errors are isolated; they do not abort dispatch */
      }
    }
  }

  dispose(): void {
    this.handlers.clear();
  }
}
