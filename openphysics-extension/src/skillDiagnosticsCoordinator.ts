import * as path from "node:path";

/**
 * The daemon diagnostics endpoint has two useful scopes: the daemon's ambient
 * project (`undefined`) and an explicitly selected, absolute project root.
 * `undefined` is converted to a private key so it can never collide with a
 * real filesystem path in the coordinator's maps and FIFO.
 */
export type SkillDiagnosticsScope = string | undefined;
export type SkillDiagnosticsGeneration = string | number;

export interface SkillDiagnosticsClientSnapshot<TClient> {
  readonly client: TClient | undefined;
  readonly generation: SkillDiagnosticsGeneration;
}

export interface SkillDiagnosticsEvent {
  readonly scope: SkillDiagnosticsScope;
  readonly generation: SkillDiagnosticsGeneration;
  readonly epoch: number;
}

export interface SkillDiagnosticsResultEvent<TResult> extends SkillDiagnosticsEvent {
  readonly value: TResult;
}

export interface SkillDiagnosticsErrorEvent extends SkillDiagnosticsEvent {
  readonly error: unknown;
}

export interface SkillDiagnosticsCoordinatorOptions<TClient, TResult> {
  /** Must synchronously describe the currently installed client generation. */
  readonly current: () => SkillDiagnosticsClientSnapshot<TClient>;
  /** Performs the one backend request owned by an event. */
  readonly load: (client: TClient, scope: SkillDiagnosticsScope) => Promise<TResult>;
  /** Whether publishing/loading this scope still has a consumer. */
  readonly isNeeded: (scope: SkillDiagnosticsScope) => boolean;
  readonly loading?: (event: SkillDiagnosticsEvent) => void;
  readonly result?: (event: SkillDiagnosticsResultEvent<TResult>) => void;
  readonly error?: (event: SkillDiagnosticsErrorEvent) => void;
  readonly disconnected?: (event: SkillDiagnosticsEvent) => void;
}

export interface SkillDiagnosticsCoordinator<TResult> {
  /** Mark the scope stale without starting otherwise-idle work. */
  invalidate(scope: SkillDiagnosticsScope): void;
  /** Start a cache-aware detached load for a needed scope. */
  schedule(scope: SkillDiagnosticsScope): void;
  /** Resolve with a cached/fresh result, or undefined for an expected failure/disconnect. */
  ensure(scope: SkillDiagnosticsScope): Promise<TResult | undefined>;
  /** Suppress pre-disconnect work. Any later request may recover; unlike dispose, this is not terminal. */
  disconnect(): void;
  /** Permanently suppress work and publication and settle outstanding ensures. */
  dispose(): void;
}

const AMBIENT_SCOPE = Symbol("ambient-skill-diagnostics-scope");
type ScopeKey = string | typeof AMBIENT_SCOPE;

interface CacheEntry<TResult> {
  readonly generation: SkillDiagnosticsGeneration;
  readonly epoch: number;
  readonly value: TResult;
}

interface Waiter<TResult> {
  readonly resolve: (value: TResult | undefined) => void;
  readonly reject: (error: unknown) => void;
}

interface ScopeState<TResult> {
  epoch: number;
  queued: boolean;
  active: boolean;
  cache?: CacheEntry<TResult>;
  waiters: Array<Waiter<TResult>>;
}

/**
 * Create a serial, generation-aware diagnostics request coordinator.
 *
 * There is one FIFO shared by every scope. A scope appears in it at most once;
 * repeated invalidations while it is active therefore retain exactly one
 * follow-up at the tail, and that follow-up reads the newest epoch when it
 * starts. Load rejections are expected operational failures: they are reported
 * through `error` and resolve `ensure` with `undefined` rather than escaping a
 * detached drain.
 */
export function createSkillDiagnosticsCoordinator<TClient, TResult>(
  options: SkillDiagnosticsCoordinatorOptions<TClient, TResult>,
): SkillDiagnosticsCoordinator<TResult> {
  return new SerialSkillDiagnosticsCoordinator(options);
}

class SerialSkillDiagnosticsCoordinator<TClient, TResult>
implements SkillDiagnosticsCoordinator<TResult> {
  private readonly states = new Map<ScopeKey, ScopeState<TResult>>();
  private readonly fifo: ScopeKey[] = [];
  private drainPromise: Promise<void> | undefined;
  private disconnectVersion = 0;
  private disposed = false;

  constructor(private readonly options: SkillDiagnosticsCoordinatorOptions<TClient, TResult>) {}

  invalidate(scope: SkillDiagnosticsScope): void {
    const key = scopeKey(scope);
    if (this.disposed) {
      return;
    }
    const state = this.stateFor(key);
    state.epoch += 1;
    state.cache = undefined;

    // An invalidation does not wake an idle scope, but it must retain a rerun
    // for work already promised or in flight. `enqueue` coalesces it with an
    // existing dirty entry.
    if (state.active || state.queued || state.waiters.length > 0) {
      this.enqueue(key, state);
      this.startDrain();
    }
  }

  schedule(scope: SkillDiagnosticsScope): void {
    const key = scopeKey(scope);
    if (this.disposed || !this.options.isNeeded(scope)) {
      return;
    }
    this.enqueue(key, this.stateFor(key));
    this.startDrain();
  }

  async ensure(scope: SkillDiagnosticsScope): Promise<TResult | undefined> {
    const key = scopeKey(scope);
    if (this.disposed || !this.options.isNeeded(scope)) {
      return undefined;
    }

    const state = this.stateFor(key);
    const snapshot = this.options.current();
    if (
      snapshot.client !== undefined
      && state.cache?.generation === snapshot.generation
      && state.cache.epoch === state.epoch
    ) {
      const cached = state.cache;
      const event = this.eventFor(key, cached.epoch, cached.generation);
      const version = this.disconnectVersion;
      if (this.canPublishOperation(key, state, event, version)) {
        this.options.result?.({ ...event, value: cached.value });
        if (this.canPublishOperation(key, state, event, version)) {
          this.resolveWaiters(state, cached.value);
          return cached.value;
        }
        // The hook may synchronously invalidate, disconnect, dispose, or make
        // the scope inapplicable. Only a still-live stale scope should fall
        // through and await a fresh load.
        if (
          this.disposed
          || version !== this.disconnectVersion
          || !this.options.isNeeded(scope)
        ) {
          return undefined;
        }
      }
    }

    const pending = new Promise<TResult | undefined>((resolve, reject) => {
      state.waiters.push({ resolve, reject });
    });
    this.enqueue(key, state);
    this.startDrain();
    return pending;
  }

  disconnect(): void {
    if (this.disposed) {
      return;
    }

    this.disconnectVersion += 1;
    const snapshot = this.options.current();
    this.fifo.length = 0;

    let programmingError: unknown;
    for (const [key, state] of this.states) {
      state.queued = false;
      state.epoch += 1;
      state.cache = undefined;
      const event = this.eventFor(key, state.epoch, snapshot.generation);
      try {
        if (this.canPublishExplicitDisconnect(key, state, event, snapshot.generation)) {
          this.options.disconnected?.(event);
        }
      } catch (error) {
        programmingError ??= error;
      } finally {
        this.resolveWaiters(state, undefined);
      }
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
    this.fifo.length = 0;
    for (const state of this.states.values()) {
      state.queued = false;
      state.cache = undefined;
      this.resolveWaiters(state, undefined);
    }
  }

  private stateFor(key: ScopeKey): ScopeState<TResult> {
    let state = this.states.get(key);
    if (!state) {
      state = {
        epoch: 0,
        queued: false,
        active: false,
        waiters: [],
      };
      this.states.set(key, state);
    }
    return state;
  }

  private enqueue(key: ScopeKey, state: ScopeState<TResult>): void {
    if (this.disposed || state.queued) {
      return;
    }
    state.queued = true;
    this.fifo.push(key);
  }

  private startDrain(): void {
    if (this.disposed || this.drainPromise) {
      return;
    }

    // Deferring the loop one microtask lets us install `drainPromise` before a
    // loading hook can synchronously schedule more work.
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
    if (!this.disposed && this.fifo.length > 0) {
      this.startDrain();
    }
  }

  private async drain(): Promise<void> {
    while (!this.disposed) {
      const key = this.fifo.shift();
      if (key === undefined) {
        return;
      }
      const state = this.states.get(key);
      if (!state) {
        continue;
      }
      state.queued = false;
      state.active = true;
      try {
        await this.process(key, state);
      } catch (error) {
        // A callback/current/isNeeded defect is not an expected load failure.
        // Reject callers that can observe it, but keep the detached global
        // drain alive so an unrelated scope is not starved.
        this.rejectWaiters(state, error);
      } finally {
        state.active = false;
      }
    }
  }

  private async process(key: ScopeKey, state: ScopeState<TResult>): Promise<void> {
    const scope = scopeFor(key);
    if (!this.options.isNeeded(scope)) {
      this.resolveWaiters(state, undefined);
      return;
    }

    const snapshot = this.options.current();
    const epoch = state.epoch;
    const event = this.eventFor(key, epoch, snapshot.generation);
    const version = this.disconnectVersion;

    if (snapshot.client === undefined) {
      // A lifecycle refresh may temporarily remove the client. This is not a
      // disconnection publication: retain waiters dormant until an external
      // schedule/ensure observes the replacement client. Requeueing here would
      // create a busy drain loop while the client remains absent.
      return;
    }

    if (
      state.cache?.generation === snapshot.generation
      && state.cache.epoch === epoch
    ) {
      this.resolveWaiters(state, state.cache.value);
      return;
    }

    if (!this.canPublishOperation(key, state, event, version)) {
      this.retainAfterStaleOperation(key, state, version);
      return;
    }
    // The validity check is deliberately adjacent to the callback: callbacks
    // are the publication boundary, not merely notification after the fact.
    this.options.loading?.(event);

    // A loading hook may synchronously invalidate/disconnect/dispose. Do not
    // start a now-obsolete request in that case.
    if (!this.canPublishOperation(key, state, event, version)) {
      this.retainAfterStaleOperation(key, state, version);
      return;
    }

    let value: TResult;
    try {
      value = await this.options.load(snapshot.client, scope);
    } catch (error) {
      this.publishLoadError(key, state, event, version, error);
      return;
    }

    if (!this.canPublishOperation(key, state, event, version)) {
      this.retainAfterStaleOperation(key, state, version);
      return;
    }
    this.options.result?.({ ...event, value });

    // Cache only the result that is still current after publication. A result
    // hook is allowed to invalidate synchronously, which must retain a rerun.
    if (!this.canPublishOperation(key, state, event, version)) {
      this.retainAfterStaleOperation(key, state, version);
      return;
    }
    state.cache = {
      generation: event.generation,
      epoch: event.epoch,
      value,
    };
    this.resolveWaiters(state, value);
  }

  private publishLoadError(
    key: ScopeKey,
    state: ScopeState<TResult>,
    event: SkillDiagnosticsEvent,
    version: number,
    error: unknown,
  ): void {
    if (!this.canPublishOperation(key, state, event, version)) {
      this.retainAfterStaleOperation(key, state, version);
      return;
    }
    this.options.error?.({ ...event, error });

    if (!this.canPublishOperation(key, state, event, version)) {
      this.retainAfterStaleOperation(key, state, version);
      return;
    }
    this.resolveWaiters(state, undefined);
  }

  private canPublishOperation(
    key: ScopeKey,
    state: ScopeState<TResult>,
    event: SkillDiagnosticsEvent,
    version: number,
  ): boolean {
    if (
      this.disposed
      || version !== this.disconnectVersion
      || state !== this.states.get(key)
      || state.epoch !== event.epoch
      || !this.options.isNeeded(event.scope)
    ) {
      return false;
    }
    const current = this.options.current();
    // Generation is the authoritative connection identity. BackendClient is a
    // replaceable wrapper and may change by reference within one generation.
    return current.generation === event.generation && current.client !== undefined;
  }

  private canPublishExplicitDisconnect(
    key: ScopeKey,
    state: ScopeState<TResult>,
    event: SkillDiagnosticsEvent,
    generation: SkillDiagnosticsGeneration,
  ): boolean {
    if (
      this.disposed
      || state !== this.states.get(key)
      || state.epoch !== event.epoch
      || !this.options.isNeeded(event.scope)
    ) {
      return false;
    }
    const current = this.options.current();
    return current.generation === generation;
  }

  private retainAfterStaleOperation(
    key: ScopeKey,
    state: ScopeState<TResult>,
    operationVersion: number,
  ): void {
    if (this.disposed) {
      this.resolveWaiters(state, undefined);
      return;
    }
    // An explicit disconnect owns settlement and must not be undone by a late
    // request from the disconnected generation.
    if (operationVersion !== this.disconnectVersion) {
      return;
    }

    const scope = scopeFor(key);
    if (!this.options.isNeeded(scope)) {
      this.resolveWaiters(state, undefined);
      return;
    }
    const current = this.options.current();
    if (current.client === undefined) {
      // Keep the latest epoch and its waiters dormant. A real disconnect is
      // explicit (`disconnect()`); a temporary client gap must publish nothing
      // and must not schedule itself repeatedly.
      return;
    }

    // Covers both epoch changes and client-generation drift. Enqueueing the
    // state (not the captured event) means the rerun always uses the latest
    // epoch and remains FIFO-fair with other dirty scopes.
    this.enqueue(key, state);
  }

  private eventFor(
    key: ScopeKey,
    epoch: number,
    generation: SkillDiagnosticsGeneration,
  ): SkillDiagnosticsEvent {
    return { scope: scopeFor(key), generation, epoch };
  }

  private resolveWaiters(state: ScopeState<TResult>, value: TResult | undefined): void {
    const waiters = state.waiters.splice(0);
    for (const waiter of waiters) {
      waiter.resolve(value);
    }
  }

  private rejectWaiters(state: ScopeState<TResult>, error: unknown): void {
    const waiters = state.waiters.splice(0);
    for (const waiter of waiters) {
      waiter.reject(error);
    }
  }
}

function scopeKey(scope: SkillDiagnosticsScope): ScopeKey {
  if (scope === undefined) {
    return AMBIENT_SCOPE;
  }
  if (!path.isAbsolute(scope)) {
    throw new TypeError("Skill diagnostics scope must be undefined or an absolute project root");
  }
  return scope;
}

function scopeFor(key: ScopeKey): SkillDiagnosticsScope {
  return key === AMBIENT_SCOPE ? undefined : key;
}
