import type { CapabilityReport, ReadinessResponse } from "./types";

export type HostStateConnectionGeneration = string | number;

/**
 * Host readiness belongs to a research-project connection, not merely to a
 * BackendClient wrapper. Keep these fields explicit so a pre-init result can
 * never become the initialized project's result and an authoring fixture can
 * never be mistaken for a research graph.
 */
export interface HostStateApplicability {
  readonly initializedResearchProject: boolean;
  readonly authoringMode: boolean;
}

export interface HostStateClientSnapshot<TClient> {
  readonly client: TClient | undefined;
  readonly connectionGeneration: HostStateConnectionGeneration;
  readonly applicability: HostStateApplicability;
}

/** The immutable composite shared by every slow host-state consumer. */
export interface HostStateValue {
  readonly readiness: ReadinessResponse;
  readonly capabilities: readonly CapabilityReport[];
}

export interface HostStateCompleted {
  readonly connectionGeneration: HostStateConnectionGeneration;
  readonly applicability: HostStateApplicability;
  readonly epoch: number;
  readonly completedAt: number;
  readonly value: HostStateValue;
}

export type HostStateStaleReason = "invalidated" | "expired" | "scope-changed" | "rescan";

export interface HostStateEventBase {
  readonly connectionGeneration: HostStateConnectionGeneration;
  readonly applicability: HostStateApplicability;
  readonly epoch: number;
}

export interface HostStateStaleEvent extends HostStateEventBase {
  readonly type: "stale";
  readonly reason: HostStateStaleReason;
  /** Display-only; host-derived actions must not treat this as current. */
  readonly lastGood: HostStateCompleted | undefined;
}

export interface HostStateLoadingEvent extends HostStateEventBase {
  readonly type: "loading";
  readonly revalidating: boolean;
  readonly stale: boolean;
  /** Display-only; host-derived actions must not treat this as current. */
  readonly lastGood: HostStateCompleted | undefined;
}

export interface HostStateResultEvent extends HostStateEventBase {
  readonly type: "result";
  readonly value: HostStateValue;
  readonly completedAt: number;
  /** True when ensure/schedule republishes a still-fresh completed value. */
  readonly cacheHit: boolean;
}

export interface HostStateErrorEvent extends HostStateEventBase {
  readonly type: "error";
  readonly error: unknown;
  readonly stale: boolean;
  /** Display-only; host-derived actions must not treat this as current. */
  readonly lastGood: HostStateCompleted | undefined;
}

export interface HostStateDisconnectedEvent extends HostStateEventBase {
  readonly type: "disconnected";
}

export type HostStateEvent =
  | HostStateStaleEvent
  | HostStateLoadingEvent
  | HostStateResultEvent
  | HostStateErrorEvent
  | HostStateDisconnectedEvent;

export interface HostStateReadinessLoadOptions {
  /** The adapter maps this to the readiness request's no-cache header. */
  readonly revalidate?: boolean;
}

export interface HostStateCoordinatorOptions<TClient> {
  /** Must synchronously describe the currently installed connection and scope. */
  readonly current: () => HostStateClientSnapshot<TClient>;
  /** First half of the composite load. It is never retried automatically. */
  readonly loadReadiness: (
    client: TClient,
    options?: HostStateReadinessLoadOptions,
  ) => Promise<ReadinessResponse>;
  /** Second half, started only after readiness succeeds and is still current. */
  readonly loadCapabilities: (client: TClient) => Promise<CapabilityReport[]>;
  /** The sole guarded publication boundary used by extension state and panels. */
  readonly publish?: (event: HostStateEvent) => void;
  /** Injectable monotonic-ish clock for deterministic completion-age tests. */
  readonly now?: () => number;
  readonly completionTtlMs?: number;
}

export interface HostStateCoordinator {
  /** Mark the current epoch stale without starting otherwise-idle work. */
  invalidate(reason?: HostStateStaleReason): void;
  /** Start a freshness-aware detached load for an initialized research project. */
  schedule(): void;
  /** Explicitly load/reuse host state; pre-initialization callers are supported. */
  ensure(): Promise<HostStateValue | undefined>;
  /** Coalesce a forced no-cache readiness load followed by ordinary capabilities. */
  rescan(): Promise<HostStateValue | undefined>;
  /** Recoverably clear state and suppress pre-disconnect work. */
  disconnect(): void;
  /** Permanently suppress work/publication and settle outstanding callers. */
  dispose(): void;
}

/**
 * How long a completed composite stays fresh enough to reuse.
 *
 * Matched to the daemon's own readiness/capabilities envelope TTL: a reload
 * inside that window is answered from the daemon's cache, so it buys a
 * request and a log row and no new information. Anything that can actually
 * change host readiness — a settings write, a skill-library reload — does not
 * wait for this window; it invalidates explicitly.
 */
export const HOST_STATE_COMPLETION_TTL_MS = 90_000;

interface Identity {
  readonly connectionGeneration: HostStateConnectionGeneration;
  readonly applicability: HostStateApplicability;
}

interface CapturedOperation<TClient> extends Identity {
  readonly client: TClient;
  readonly epoch: number;
  readonly disconnectVersion: number;
  readonly revalidating: boolean;
  readonly explicit: boolean;
}

interface Waiter {
  readonly resolve: (value: HostStateValue | undefined) => void;
  readonly reject: (error: unknown) => void;
}

export function createHostStateCoordinator<TClient>(
  options: HostStateCoordinatorOptions<TClient>,
): HostStateCoordinator {
  return new CompositeHostStateCoordinator(options);
}

/**
 * One serial state machine owns both slow routes. Invalidations update one
 * latest epoch; they never create overlapping work. A stale operation is an
 * ownership barrier: after it settles, the drain starts at most one rerun for
 * the newest observed generation/applicability/epoch.
 */
class CompositeHostStateCoordinator<TClient> implements HostStateCoordinator {
  private readonly now: () => number;
  private readonly completionTtlMs: number;
  private readonly waiters: Waiter[] = [];
  private observed: Identity | undefined;
  private lastGood: HostStateCompleted | undefined;
  private epoch = 0;
  private revalidateEpoch: number | undefined;
  private requested = false;
  private active = false;
  private drainPromise: Promise<void> | undefined;
  private disconnectVersion = 0;
  private disposed = false;

  constructor(private readonly options: HostStateCoordinatorOptions<TClient>) {
    this.now = options.now ?? Date.now;
    this.completionTtlMs = options.completionTtlMs ?? HOST_STATE_COMPLETION_TTL_MS;
    if (!Number.isFinite(this.completionTtlMs) || this.completionTtlMs < 0) {
      throw new RangeError("Host-state completion TTL must be a finite non-negative number");
    }
  }

  invalidate(reason: HostStateStaleReason = "invalidated"): void {
    if (this.disposed) {
      return;
    }
    const snapshot = this.synchronizeCurrent();
    this.advanceEpoch();
    this.publishStale(snapshot, reason);

    // Invalidating idle state does not itself create traffic. Work which was
    // already scheduled/promised retains exactly one newest-epoch rerun.
    if (this.active || this.requested || this.waiters.length > 0) {
      this.requested = true;
      this.startDrain();
    }
  }

  schedule(): void {
    if (this.disposed) {
      return;
    }
    const snapshot = this.prepareCurrent();
    if (!this.canLoad(snapshot, false)) {
      return;
    }
    this.requested = true;
    this.startDrain();
  }

  async ensure(): Promise<HostStateValue | undefined> {
    if (this.disposed) {
      return undefined;
    }
    const snapshot = this.prepareCurrent();
    if (!this.canLoad(snapshot, true)) {
      return undefined;
    }

    const cached = this.currentCache(snapshot);
    if (cached) {
      const operation = this.captureOperation(snapshot, false, true);
      if (this.publishResult(operation, cached, true)) {
        return cached.value;
      }
      if (this.disposed || operation.disconnectVersion !== this.disconnectVersion) {
        return undefined;
      }
      const afterHook = this.normalizedCurrent();
      if (!this.canLoad(afterHook, true)) {
        return undefined;
      }
    }

    const pending = new Promise<HostStateValue | undefined>((resolve, reject) => {
      this.waiters.push({ resolve, reject });
    });
    this.requested = true;
    this.startDrain();
    return pending;
  }

  async rescan(): Promise<HostStateValue | undefined> {
    if (this.disposed) {
      return undefined;
    }
    const snapshot = this.synchronizeCurrent();
    if (!this.canLoad(snapshot, true)) {
      return undefined;
    }

    // The marker stays installed before the deferred drain begins and while
    // its request is active, so concurrent callers share one forced epoch.
    if (this.revalidateEpoch !== this.epoch) {
      this.advanceEpoch();
      this.revalidateEpoch = this.epoch;
      this.publishStale(snapshot, "rescan");
    }

    const pending = new Promise<HostStateValue | undefined>((resolve, reject) => {
      this.waiters.push({ resolve, reject });
    });
    this.requested = true;
    this.startDrain();
    return pending;
  }

  disconnect(): void {
    if (this.disposed) {
      return;
    }

    this.disconnectVersion += 1;
    this.requested = false;
    this.advanceEpoch();
    this.lastGood = undefined;
    const snapshot = this.normalizedCurrent();
    this.observed = identityFor(snapshot);
    const event: HostStateDisconnectedEvent = {
      ...this.eventBase(snapshot),
      type: "disconnected",
    };

    let programmingError: unknown;
    try {
      if (!this.disposed) {
        this.options.publish?.(event);
      }
    } catch (error) {
      programmingError = error;
    } finally {
      this.resolveWaiters(undefined);
    }
    if (programmingError !== undefined) {
      throw programmingError;
    }
  }

  dispose(): void {
    if (this.disposed) {
      return;
    }
    this.disposed = true;
    this.disconnectVersion += 1;
    this.requested = false;
    this.revalidateEpoch = undefined;
    this.lastGood = undefined;
    this.resolveWaiters(undefined);
  }

  private prepareCurrent(): HostStateClientSnapshot<TClient> {
    const snapshot = this.synchronizeCurrent();
    const cached = this.lastGood;
    if (
      cached
      && cached.epoch === this.epoch
      && sameIdentity(cached, snapshot)
      && this.now() - cached.completedAt >= this.completionTtlMs
    ) {
      this.advanceEpoch();
      this.publishStale(snapshot, "expired");
    }
    return snapshot;
  }

  private synchronizeCurrent(): HostStateClientSnapshot<TClient> {
    const snapshot = this.normalizedCurrent();
    const nextIdentity = identityFor(snapshot);
    if (!this.observed) {
      this.observed = nextIdentity;
      return snapshot;
    }
    if (sameIdentity(this.observed, nextIdentity)) {
      return snapshot;
    }

    this.observed = nextIdentity;
    this.advanceEpoch();
    this.lastGood = undefined;
    if (snapshot.client !== undefined) {
      this.publishStale(snapshot, "scope-changed");
    }

    if (this.active || this.requested || this.waiters.length > 0) {
      if (this.canLoad(snapshot, this.waiters.length > 0)) {
        this.requested = true;
      } else if (snapshot.applicability.authoringMode) {
        this.requested = false;
        this.resolveWaiters(undefined);
      }
    }
    return snapshot;
  }

  private normalizedCurrent(): HostStateClientSnapshot<TClient> {
    const snapshot = this.options.current();
    return {
      client: snapshot.client,
      connectionGeneration: snapshot.connectionGeneration,
      applicability: copyApplicability(snapshot.applicability),
    };
  }

  private advanceEpoch(): void {
    this.epoch += 1;
    this.revalidateEpoch = undefined;
  }

  private canLoad(snapshot: HostStateClientSnapshot<TClient>, explicit: boolean): snapshot is
  HostStateClientSnapshot<TClient> & { readonly client: TClient } {
    return snapshot.client !== undefined
      && !snapshot.applicability.authoringMode
      && (snapshot.applicability.initializedResearchProject || explicit);
  }

  private currentCache(snapshot: HostStateClientSnapshot<TClient>): HostStateCompleted | undefined {
    const cached = this.lastGood;
    if (
      cached
      && cached.epoch === this.epoch
      && sameIdentity(cached, snapshot)
      && this.now() - cached.completedAt < this.completionTtlMs
    ) {
      return cached;
    }
    return undefined;
  }

  private startDrain(): void {
    if (this.disposed || this.drainPromise || !this.requested) {
      return;
    }
    const run = Promise.resolve().then(() => this.drain());
    this.drainPromise = run;
    void run.then(
      () => this.finishDrain(run),
      () => this.finishDrain(run),
    );
  }

  private finishDrain(run: Promise<void>): void {
    if (this.drainPromise !== run) {
      return;
    }
    this.drainPromise = undefined;
    if (!this.disposed && this.requested) {
      this.startDrain();
    }
  }

  private async drain(): Promise<void> {
    while (!this.disposed && this.requested) {
      this.requested = false;
      this.active = true;
      try {
        await this.process();
      } catch (error) {
        // Callback/current defects are programming failures. Reject observable
        // callers, but keep detached scheduling from becoming unhandled.
        this.rejectWaiters(error);
      } finally {
        this.active = false;
      }
    }
  }

  private async process(): Promise<void> {
    const explicit = this.waiters.length > 0;
    const snapshot = this.prepareCurrent();
    if (!this.canLoad(snapshot, explicit)) {
      // Temporary client absence is dormant: keep ensures pending and require
      // an external schedule/ensure after the replacement appears.
      if (snapshot.applicability.authoringMode) {
        this.resolveWaiters(undefined);
      }
      return;
    }

    const revalidating = this.revalidateEpoch === this.epoch;
    const operation = this.captureOperation(snapshot, revalidating, explicit);
    const cached = this.currentCache(snapshot);
    if (cached) {
      if (this.publishResult(operation, cached, true)) {
        this.resolveWaiters(cached.value);
      } else {
        this.retainAfterStaleOperation(operation);
      }
      return;
    }

    if (!this.publishLoading(operation)) {
      this.retainAfterStaleOperation(operation);
      return;
    }

    let readiness: ReadinessResponse;
    try {
      readiness = revalidating
        ? await this.options.loadReadiness(operation.client, { revalidate: true })
        : await this.options.loadReadiness(operation.client);
    } catch (error) {
      this.publishLoadError(operation, error);
      return;
    }

    // Never start the capabilities half for an obsolete readiness result. The
    // current drain iteration remains the global ownership barrier, and then
    // performs exactly one rerun for the newest retained epoch.
    if (!this.operationIsCurrent(operation)) {
      this.retainAfterStaleOperation(operation);
      return;
    }

    let capabilities: CapabilityReport[];
    try {
      capabilities = await this.options.loadCapabilities(operation.client);
    } catch (error) {
      this.publishLoadError(operation, error);
      return;
    }

    if (!this.operationIsCurrent(operation)) {
      this.retainAfterStaleOperation(operation);
      return;
    }
    if (this.revalidateEpoch === operation.epoch) {
      this.revalidateEpoch = undefined;
    }

    // Backend DTOs are JSON-like but still caller-owned mutable objects. Clone
    // before recursively freezing so one panel (or a reused loader fixture)
    // cannot mutate the shared cache through checks, setup actions, capability
    // readiness rows, definitions, or future nested/children arrays.
    const value: HostStateValue = cloneAndDeepFreeze({ readiness, capabilities });
    const completed: HostStateCompleted = Object.freeze({
      connectionGeneration: operation.connectionGeneration,
      applicability: operation.applicability,
      epoch: operation.epoch,
      completedAt: this.now(),
      value,
    });
    if (!this.publishResult(operation, completed, false)) {
      this.retainAfterStaleOperation(operation);
      return;
    }

    // A result hook may synchronously invalidate, disconnect, dispose, or
    // change applicability. Install the cache only after the final guard.
    if (!this.operationIsCurrent(operation)) {
      this.retainAfterStaleOperation(operation);
      return;
    }
    this.lastGood = completed;
    this.resolveWaiters(value);
  }

  private captureOperation(
    snapshot: HostStateClientSnapshot<TClient> & { readonly client: TClient },
    revalidating: boolean,
    explicit: boolean,
  ): CapturedOperation<TClient> {
    return {
      client: snapshot.client,
      connectionGeneration: snapshot.connectionGeneration,
      applicability: snapshot.applicability,
      epoch: this.epoch,
      disconnectVersion: this.disconnectVersion,
      revalidating,
      explicit,
    };
  }

  private publishStale(
    snapshot: HostStateClientSnapshot<TClient>,
    reason: HostStateStaleReason,
  ): void {
    if (this.disposed || snapshot.client === undefined) {
      return;
    }
    const event: HostStateStaleEvent = {
      ...this.eventBase(snapshot),
      type: "stale",
      reason,
      lastGood: this.lastGoodFor(snapshot),
    };
    this.options.publish?.(event);
  }

  private publishLoading(operation: CapturedOperation<TClient>): boolean {
    if (!this.operationIsCurrent(operation)) {
      return false;
    }
    const lastGood = this.lastGoodFor(operation);
    const event: HostStateLoadingEvent = {
      ...this.eventBase(operation),
      type: "loading",
      revalidating: operation.revalidating,
      stale: lastGood !== undefined,
      lastGood,
    };
    this.options.publish?.(event);
    return this.operationIsCurrent(operation);
  }

  private publishResult(
    operation: CapturedOperation<TClient>,
    completed: HostStateCompleted,
    cacheHit: boolean,
  ): boolean {
    if (!this.operationIsCurrent(operation)) {
      return false;
    }
    const event: HostStateResultEvent = {
      ...this.eventBase(operation),
      type: "result",
      value: completed.value,
      completedAt: completed.completedAt,
      cacheHit,
    };
    this.options.publish?.(event);
    return this.operationIsCurrent(operation);
  }

  private publishLoadError(operation: CapturedOperation<TClient>, error: unknown): void {
    if (!this.operationIsCurrent(operation)) {
      this.retainAfterStaleOperation(operation);
      return;
    }
    if (this.revalidateEpoch === operation.epoch) {
      this.revalidateEpoch = undefined;
    }
    const lastGood = this.lastGoodFor(operation);
    const event: HostStateErrorEvent = {
      ...this.eventBase(operation),
      type: "error",
      error,
      stale: lastGood !== undefined,
      lastGood,
    };
    this.options.publish?.(event);

    if (!this.operationIsCurrent(operation)) {
      this.retainAfterStaleOperation(operation);
      return;
    }
    this.resolveWaiters(undefined);
  }

  private operationIsCurrent(operation: CapturedOperation<TClient>): boolean {
    if (
      this.disposed
      || operation.disconnectVersion !== this.disconnectVersion
      || operation.epoch !== this.epoch
    ) {
      return false;
    }
    const current = this.normalizedCurrent();
    if (!sameIdentity(operation, current)) {
      this.synchronizeCurrent();
      return false;
    }
    return this.canLoad(current, operation.explicit);
  }

  private retainAfterStaleOperation(operation: CapturedOperation<TClient>): void {
    if (this.disposed) {
      this.resolveWaiters(undefined);
      return;
    }
    if (operation.disconnectVersion !== this.disconnectVersion) {
      return;
    }
    if (this.revalidateEpoch === operation.epoch && operation.epoch !== this.epoch) {
      this.revalidateEpoch = undefined;
    }

    const current = this.synchronizeCurrent();
    if (current.client === undefined) {
      return;
    }
    const explicit = this.waiters.length > 0;
    if (!this.canLoad(current, explicit)) {
      if (current.applicability.authoringMode) {
        this.resolveWaiters(undefined);
      }
      return;
    }
    this.requested = true;
  }

  private lastGoodFor(identity: Identity): HostStateCompleted | undefined {
    return this.lastGood && sameIdentity(this.lastGood, identity) ? this.lastGood : undefined;
  }

  private eventBase(identity: Identity): HostStateEventBase {
    return {
      connectionGeneration: identity.connectionGeneration,
      applicability: identity.applicability,
      epoch: this.epoch,
    };
  }

  private resolveWaiters(value: HostStateValue | undefined): void {
    const waiters = this.waiters.splice(0);
    for (const waiter of waiters) {
      waiter.resolve(value);
    }
  }

  private rejectWaiters(error: unknown): void {
    const waiters = this.waiters.splice(0);
    for (const waiter of waiters) {
      waiter.reject(error);
    }
  }
}

function identityFor(snapshot: {
  readonly connectionGeneration: HostStateConnectionGeneration;
  readonly applicability: HostStateApplicability;
}): Identity {
  return {
    connectionGeneration: snapshot.connectionGeneration,
    applicability: snapshot.applicability,
  };
}

function copyApplicability(applicability: HostStateApplicability): HostStateApplicability {
  return Object.freeze({
    initializedResearchProject: applicability.initializedResearchProject,
    authoringMode: applicability.authoringMode,
  });
}

function sameIdentity(
  left: { readonly connectionGeneration: HostStateConnectionGeneration; readonly applicability: HostStateApplicability },
  right: { readonly connectionGeneration: HostStateConnectionGeneration; readonly applicability: HostStateApplicability },
): boolean {
  return left.connectionGeneration === right.connectionGeneration
    && left.applicability.initializedResearchProject
      === right.applicability.initializedResearchProject
    && left.applicability.authoringMode === right.applicability.authoringMode;
}

function cloneAndDeepFreeze<T>(value: T): T {
  return deepFreeze(structuredClone(value));
}

function deepFreeze<T>(value: T): T {
  if (value === null || typeof value !== "object" || Object.isFrozen(value)) {
    return value;
  }
  const record = value as Record<PropertyKey, unknown>;
  for (const key of Reflect.ownKeys(record)) {
    deepFreeze(record[key]);
  }
  return Object.freeze(value);
}
