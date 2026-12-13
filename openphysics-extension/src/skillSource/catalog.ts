import type { BackendClient } from "../backendClient";
import type {
  SkillAuthoringCatalog,
  SkillAuthoringFragment,
  SkillAuthoringSkillBlock,
  SkillAuthoringStateSubscription,
  SkillAuthoringSubstitution,
  SkillAuthoringTool,
} from "../types";

export type CatalogStatus = "empty" | "fresh" | "stale" | "unreachable";

export interface CatalogChangeEvent {
  status: CatalogStatus;
}

export type CatalogListener = (event: CatalogChangeEvent) => void;

export interface AuthoringCatalogOptions {
  /** Last known catalog (for prefetch / hydration). */
  initial?: SkillAuthoringCatalog;
}

/**
 * In-memory cache of the authoring catalog.
 *
 * Backed by `/skills/authoring/catalog`. Refreshes are triggered by:
 * 1. The SSE `skill_library_reloaded` event (primary signal).
 * 2. The extension's source-file watcher (belt-and-braces for missed events).
 * 3. Explicit `refresh()` calls (initial activation, manual reload).
 *
 * Defensively ignores out-of-order responses (revision lower than cached).
 * Failed refreshes flip status to `unreachable` but preserve the last known
 * catalog so completion / hover continue to work against stale data.
 */
export class AuthoringCatalog {
  private cached: SkillAuthoringCatalog | null;
  private statusValue: CatalogStatus;
  private lastFetchedAt: Date | null = null;
  private inflight: Promise<void> | null = null;
  private readonly listeners: Set<CatalogListener> = new Set();

  constructor(private readonly client: BackendClient, options: AuthoringCatalogOptions = {}) {
    this.cached = options.initial ?? null;
    this.statusValue = this.cached ? "fresh" : "empty";
  }

  get status(): CatalogStatus {
    return this.statusValue;
  }

  get revision(): number {
    return this.cached?.registry_revision ?? -1;
  }

  get snapshot(): SkillAuthoringCatalog | null {
    return this.cached;
  }

  get fetchedAt(): Date | null {
    return this.lastFetchedAt;
  }

  onDidChange(listener: CatalogListener): { dispose: () => void } {
    this.listeners.add(listener);
    return { dispose: () => this.listeners.delete(listener) };
  }

  async refresh(): Promise<void> {
    if (this.inflight) {
      return this.inflight;
    }
    this.inflight = this._refresh().finally(() => {
      this.inflight = null;
    });
    return this.inflight;
  }

  private async _refresh(): Promise<void> {
    let next: SkillAuthoringCatalog;
    try {
      next = await this.client.skillAuthoringCatalog();
    } catch {
      this.updateState("unreachable");
      return;
    }
    if (this.cached && next.registry_revision < this.cached.registry_revision) {
      // Out-of-order response: keep cached, but mark fresh because the daemon answered.
      this.lastFetchedAt = new Date();
      this.updateState("fresh");
      return;
    }
    const previousRevision = this.cached?.registry_revision;
    this.cached = next;
    this.lastFetchedAt = new Date();
    this.updateState("fresh", previousRevision !== next.registry_revision);
  }

  private updateState(status: CatalogStatus, contentChanged = false): void {
    if (this.statusValue === status && !contentChanged) {
      return;
    }
    this.statusValue = status;
    this.emitChange();
  }

  private emitChange(): void {
    for (const listener of this.listeners) {
      try {
        listener({ status: this.statusValue });
      } catch {
        // ignore listener errors
      }
    }
  }

  // ---- lookup helpers ----

  fragmentsByKind(kind: string): SkillAuthoringFragment[] {
    return (this.cached?.fragments ?? []).filter(row => row.kind === kind);
  }

  fragmentById(id: string): SkillAuthoringFragment | undefined {
    return (this.cached?.fragments ?? []).find(row => row.id === id);
  }

  skillBlocksByKind(kind: SkillAuthoringSkillBlock["kind"]): SkillAuthoringSkillBlock[] {
    return (this.cached?.skill_blocks ?? []).filter(row => row.kind === kind);
  }

  tools(): SkillAuthoringTool[] {
    return this.cached?.tools ?? [];
  }

  toolById(id: string): SkillAuthoringTool | undefined {
    return (this.cached?.tools ?? []).find(row => row.id === id);
  }

  stateSubscriptions(): SkillAuthoringStateSubscription[] {
    return this.cached?.state_subscriptions ?? [];
  }

  stateSubscriptionById(id: string): SkillAuthoringStateSubscription | undefined {
    return (this.cached?.state_subscriptions ?? []).find(row => row.id === id);
  }

  substitutions(): SkillAuthoringSubstitution[] {
    return this.cached?.substitutions ?? [];
  }

  /** The daemon's `schemas/` location, or undefined until the catalog is fetched. */
  schemasRoot(): string | undefined {
    return this.cached?.source_roots?.schemas;
  }
}
