import { BackendHttpError, BackendClient } from "./backendClient";
import { DaemonManager, WINDOW_CLOSED, type DaemonStartup } from "./daemonManager";
import type {
  HostStateApplicability,
  HostStateClientSnapshot,
  HostStateCoordinator,
  HostStateValue,
} from "./hostStateCoordinator";
import { ExtensionState, formatError, graphCounts } from "./state";
import {
  DaemonConnection,
  ExtensionSnapshot,
  GraphResponse,
  ProviderCapabilitiesResponse,
  SkillManifest
} from "./types";

/**
 * How activation proceeds for a workspace. A project is a workspace with a
 * `.openphysics/` directory; setup in progress is the wizard's Step 1 having
 * landed without Step 2 committing. A project mid-setup comes online exactly
 * like a finished one — it is initialized and its engine is recorded on disk,
 * so the startup sequence the architecture contract gives initialized
 * projects applies — and `resume` only adds the affordances
 * that finish the setup: the side panel's door and the wizard's Step-2
 * revival. A workspace that is not a project defers activation until the
 * wizard initializes it. Authoring mode (the install repo) always activates.
 */
export type ActivationRoute = "defer" | "resume" | "activate";

export function activationRoute(input: {
  authoring: boolean;
  project: boolean;
  setupInProgress: boolean;
}): ActivationRoute {
  if (input.authoring) {
    return "activate";
  }
  if (!input.project) {
    return "defer";
  }
  return input.setupInProgress ? "resume" : "activate";
}

/**
 * How the wizard's deferred client provider reaches an engine. An activated
 * project answers through the shared refresh, which owns the client
 * lifecycle; before activation, the daemon manager is driven directly, which
 * adopts the engine recorded on disk or starts one. The choice keys on
 * activation having completed: the refresh reaches an engine only once
 * activation built the manager it drives.
 */
export type WizardClientRoute = "current" | "refresh" | "connect" | "none";

export function wizardClientRoute(input: {
  hasClient: boolean;
  activationCompleted: boolean;
  canConnect: boolean;
}): WizardClientRoute {
  if (input.hasClient) {
    return "current";
  }
  if (input.activationCompleted) {
    return "refresh";
  }
  return input.canConnect ? "connect" : "none";
}

export interface RefreshResult {
  client?: BackendClient;
  initialized: boolean;
}

/**
 * The context key behind the walkthrough's "Create your first project" step.
 * Invoking the setup command is not the signal — the wizard can be cancelled or
 * refused — so the key follows what the engine reports about the project.
 */
export const PROJECT_INITIALIZED_CONTEXT_KEY = "openphysics.projectInitialized";

/**
 * Publish {@link PROJECT_INITIALIZED_CONTEXT_KEY} from a completed state read:
 * true once health reports an initialized project, false while it reports an
 * uninitialized one. The setter is injected so this module stays vscode-free.
 */
export function publishProjectInitialized(
  snapshot: ExtensionSnapshot,
  setContext: (key: string, value: boolean) => void
): boolean {
  const initialized = snapshot.health?.initialized === true;
  setContext(PROJECT_INITIALIZED_CONTEXT_KEY, initialized);
  return initialized;
}

/**
 * Build the slow host-state identity entirely from state which has already
 * landed in the extension shell. The coordinator's `current` callback must be
 * synchronous: it is a publication guard, never another backend read.
 */
export function currentHostStateClientSnapshot<
  TClient extends { readonly connectionGeneration: string | number },
>(
  client: TClient | undefined,
  snapshot: ExtensionSnapshot | undefined,
  authoring: boolean,
): HostStateClientSnapshot<TClient> {
  const applicability: HostStateApplicability = {
    initializedResearchProject:
      !authoring && snapshot?.health?.initialized === true,
    authoringMode: authoring,
  };
  return {
    client,
    connectionGeneration: client?.connectionGeneration ?? "disconnected",
    applicability,
  };
}

/**
 * Decide whether a fast lifecycle transition needs a host-state clear.
 *
 * Restart acquisition is special: the lifecycle already published its one
 * disconnect boundary before replacing the client, so disconnected -> active
 * must not publish it again. Active generation/scope changes and genuine
 * client loss still clear immediately. A steady absent client only publishes
 * when the shell is not already displaying the disconnected envelope.
 */
export function shouldPublishHostDisconnect<TClient>(
  before: HostStateClientSnapshot<TClient>,
  after: HostStateClientSnapshot<TClient>,
  hostAlreadyDisconnected: boolean,
): boolean {
  const identityChanged =
    before.connectionGeneration !== after.connectionGeneration
    || before.applicability.initializedResearchProject
      !== after.applicability.initializedResearchProject
    || before.applicability.authoringMode !== after.applicability.authoringMode;
  if (identityChanged) {
    const acquiringAfterPublishedDisconnect =
      before.connectionGeneration === "disconnected"
      && after.client !== undefined
      && hostAlreadyDisconnected;
    return !acquiringAfterPublishedDisconnect;
  }
  return after.client === undefined && !hostAlreadyDisconnected;
}

export interface RestartFailureOutcome {
  /** Leave the pre-restart client installed instead of tearing the UI down. */
  retainIncumbent: boolean;
  /** Publish the host-state disconnect boundary for this failure. */
  publishDisconnect: boolean;
}

/**
 * Decide what a failed restart does to the connection it started from.
 *
 * A spawn failure is not by itself evidence that the daemon the user was
 * already talking to has gone away: the incumbent is frequently still serving.
 * Tearing it down turns a failed restart into a dead UI, so an incumbent that
 * still answers a liveness probe is kept. Only a genuinely absent or unhealthy
 * incumbent produces the disconnect boundary.
 */
export function classifyRestartFailure(
  incumbentPresent: boolean,
  incumbentHealthy: boolean,
): RestartFailureOutcome {
  const usable = incumbentPresent && incumbentHealthy;
  return { retainIncumbent: usable, publishDisconnect: !usable };
}

/** Frozen dependency surface for the G3 panel adapters. */
export interface HostStateConsumerDependencies {
  hostStateProvider(): ExtensionSnapshot["host"];
  ensureHostState(): Promise<HostStateValue | undefined>;
}

/** Settings and mutation-capable panels additionally receive these operations. */
export interface HostStateMutationDependencies extends HostStateConsumerDependencies {
  rescanHostState(): Promise<HostStateValue | undefined>;
  invalidateHostState: HostStateCoordinator["invalidate"];
  /** Start freshness-aware host work after the panel's fast preparation settles. */
  scheduleHostState(): void;
}

export interface ExtensionEventPolicyActions {
  scheduleAmbientRefresh(): void;
  invalidateHostState(): void;
  scheduleHostState(): void;
  invalidateAmbientDiagnostics(): void;
  invalidateAllDiagnostics(): void;
  scheduleAmbientDiagnostics(): void;
  scheduleAllDiagnostics(): void;
  prepareSettingsFast(): void | Promise<void>;
  prepareSkillLibraryFast(): void | Promise<void>;
  reportError?(label: string, error: unknown): void;
}

/**
 * VS Code-free typed-event policy. Invalidation is synchronous; slow host and
 * diagnostics work is scheduled only after the event's fast preparation has
 * settled. Ambient state/heartbeat traffic stays freshness-only because the
 * lifecycle refresh schedules host state after its own fast fan-out.
 */
export class ExtensionEventPolicyController {
  private hostFastPreparations = 0;
  private hostScheduleRequested = false;
  private lifecycleDiagnosticsRequested = false;
  private readonly lifecycleHostScheduleSuppressors = new Set<object>();

  constructor(private readonly actions: ExtensionEventPolicyActions) {}

  stateChanged(): void {
    this.actions.scheduleAmbientRefresh();
  }

  /** Called by the lifecycle only after its fast panel fan-out settles. */
  fastLifecycleCompleted(): void {
    if (this.lifecycleHostScheduleSuppressors.size === 0) {
      this.requestHostSchedule();
    }
    this.lifecycleDiagnosticsRequested = true;
    this.flushLifecycleDiagnostics();
  }

  /**
   * Suppress only lifecycle-origin host scheduling while `run` owns the
   * lifecycle drain. The caller then owns the question of whether host state
   * is loaded at all: the Wizard mutation helper schedules one itself in
   * `finally`, while the ambient `state_changed` refresh deliberately
   * schedules none — its trigger cannot change host readiness. Ownership
   * tokens make nested/overlapping transactions safe: one completion cannot
   * release another's suppression, and suppressed schedules are dropped rather
   * than replayed after the caller's own schedule.
   *
   * A token covers every completion inside its window, not one refresh.
   * Refresh requests coalesce, so a refresh that joins a drain a suppressing
   * caller started completes under that suppression as well, having asked for
   * nothing of the kind. What it loses is one deferred host load: a panel's own
   * `ensureHostState()` and the completion window's expiry both still reach the
   * composite, and the routine suppressor is the ambient tick, which schedules
   * nothing either way.
   */
  async runWithLifecycleHostScheduleSuppressed<T>(
    run: () => T | Promise<T>,
  ): Promise<T> {
    const owner = {};
    this.lifecycleHostScheduleSuppressors.add(owner);
    try {
      return await run();
    } finally {
      this.lifecycleHostScheduleSuppressors.delete(owner);
    }
  }

  settingsChanged(): void {
    this.actions.invalidateHostState();
    this.actions.invalidateAmbientDiagnostics();
    this.afterFast(
      "OpenPhysics settings event refresh failed",
      () => this.actions.prepareSettingsFast(),
      () => this.actions.scheduleAmbientDiagnostics(),
      "ambient",
    );
  }

  skillLibraryReloaded(): void {
    this.actions.invalidateHostState();
    this.actions.invalidateAllDiagnostics();
    this.afterFast(
      "OpenPhysics skill-library event refresh failed",
      () => this.actions.prepareSkillLibraryFast(),
      () => this.actions.scheduleAllDiagnostics(),
      "all",
    );
  }

  private afterFast(
    label: string,
    prepare: () => void | Promise<void>,
    scheduleDiagnostics: () => void,
    diagnosticsScope: "ambient" | "all",
  ): void {
    this.hostFastPreparations += 1;
    this.hostScheduleRequested = true;
    let pending: Promise<void>;
    try {
      pending = Promise.resolve(prepare());
    } catch (error) {
      this.actions.reportError?.(label, error);
      pending = Promise.resolve();
    }
    void pending
      .catch(error => this.actions.reportError?.(label, error))
      .then(() => {
        this.hostFastPreparations -= 1;
        this.flushHostSchedule();
        scheduleDiagnostics();
        if (diagnosticsScope === "all") {
          this.lifecycleDiagnosticsRequested = false;
        }
        this.flushLifecycleDiagnostics();
      });
  }

  private requestHostSchedule(): void {
    this.hostScheduleRequested = true;
    this.flushHostSchedule();
  }

  private flushHostSchedule(): void {
    if (!this.hostScheduleRequested || this.hostFastPreparations > 0) {
      return;
    }
    this.hostScheduleRequested = false;
    this.actions.scheduleHostState();
  }

  private flushLifecycleDiagnostics(): void {
    if (!this.lifecycleDiagnosticsRequested || this.hostFastPreparations > 0) {
      return;
    }
    this.lifecycleDiagnosticsRequested = false;
    this.actions.scheduleAllDiagnostics();
  }
}

/** One state read's result, plus whether the caller is holding a fallback
 *  because the read failed. */
interface FetchOutcome<T> {
  value: T | undefined;
  fellBack: boolean;
}

export async function refreshExtensionState(
  manager: DaemonManager,
  state: ExtensionState,
  appendLine: (line: string) => void,
  canPublish: () => boolean = () => true,
  startup?: DaemonStartup,
  verified?: DaemonConnection,
): Promise<RefreshResult> {
  try {
    const connection = verified ?? await manager.connectOrStart(startup);
    if (!canPublish()) return { initialized: false };
    const client = manager.createClient(connection);
    const health = await client.health(startup?.signal);
    if (!canPublish()) return { initialized: false };
    if (!health.initialized) {
      state.update({
        connected: true,
        connection,
        health,
        graph: undefined,
        graphCounts: undefined,
        settings: undefined,
        provider: undefined,
        skillManifests: [],
        degraded: false,
        lastError: undefined
      });
      return { client, initialized: false };
    }

    const [graph, settings, provider, skillManifests] = await Promise.all([
      safeFetch(() => client.graph(), appendLine, "GET /graph"),
      safeFetch(() => client.settings(), appendLine, "GET /settings"),
      safeFetch(() => client.providerCapabilities(), appendLine, "GET /provider/capabilities"),
      safeFetch(() => client.skillManifests(5), appendLine, "GET /skills/manifests", [])
    ]);
    if (!canPublish()) return { initialized: false };
    state.update({
      connected: true,
      connection,
      health,
      graph: graph.value as GraphResponse | undefined,
      graphCounts: graphCounts(graph.value as GraphResponse | undefined),
      settings: settings.value as Record<string, unknown> | undefined,
      provider: provider.value as ProviderCapabilitiesResponse | undefined,
      skillManifests: skillManifests.value as SkillManifest[],
      degraded: [graph, settings, provider, skillManifests].some(
        outcome => outcome.fellBack
      ),
      lastError: undefined
    });
    return { client, initialized: true };
  } catch (error) {
    if (!canPublish()) return { initialized: false };
    state.markDisconnected(error);
    appendLine(`OpenPhysics refresh failed: ${formatError(error)}`);
    return { initialized: false };
  }
}

/** The subset of a backend client needed to own an SSE subscription. */
export interface EventStreamClient {
  readonly connectionGeneration?: string;
  streamEvents(
    onEvent: (event: string, data: unknown) => void,
    signal: AbortSignal,
  ): Promise<void>;
}

export interface ClientProbeResult {
  failed: boolean;
  /** The failed probe invalidated the client that was current when it began. */
  invalidated: boolean;
  error?: unknown;
}

/**
 * Owns the currently installed daemon client and its event stream as one
 * identity-bound generation. Async work started for an older client/controller
 * may finish later, but it is never allowed to clear a newer connection.
 */
export class DaemonClientLifecycle<T extends EventStreamClient> {
  private currentClient?: T;
  private eventsController?: AbortController;
  private eventsClient?: T;
  private lastEventFrameAt?: number;
  private terminated = false;
  private startupController = new AbortController();
  private startingClient?: T;
  private heldStopClients = new Set<T>();

  get client(): T | undefined {
    return this.currentClient;
  }

  startupScope(): { signal: AbortSignal; onReady(client: T): void } {
    const signal = this.startupController.signal;
    return {
      signal,
      onReady: client => {
        if (!signal.aborted && !this.terminated) {
          this.startingClient = client;
        }
      },
    };
  }

  clientsForStop(): T[] {
    return [this.currentClient, this.startingClient].filter((client): client is T => client !== undefined);
  }

  beginStop(): AbortSignal {
    for (const client of this.clientsForStop()) this.heldStopClients.add(client);
    this.reset();
    return this.startupController.signal;
  }

  heldClientsForStop(): T[] {
    return [...this.heldStopClients];
  }

  releaseStopClient(client: T): void {
    for (const held of this.heldStopClients) {
      if (held === client || (
        client.connectionGeneration !== undefined && held.connectionGeneration === client.connectionGeneration
      )) this.heldStopClients.delete(held);
    }
  }

  cancelStartup(): void {
    this.startupController.abort();
    this.startupController = new AbortController();
  }

  get hasEventStream(): boolean {
    return Boolean(
      this.eventsController
      && !this.eventsController.signal.aborted
      && this.eventsClient === this.currentClient,
    );
  }

  replaceClient(next: T | undefined): void {
    if (this.terminated) {
      return;
    }
    if (next) this.heldStopClients.clear();
    if (next && (next === this.startingClient || (
      next.connectionGeneration !== undefined && next.connectionGeneration === this.startingClient?.connectionGeneration
    ))) {
      this.startingClient = undefined;
    }
    if (this.currentClient === next) {
      return;
    }
    this.stopEvents();
    this.currentClient = next;
  }

  /** Clear only when the caller still owns the installed client generation. */
  clearClientIfCurrent(expected: T): boolean {
    if (this.terminated || this.currentClient !== expected) {
      return false;
    }
    this.replaceClient(undefined);
    return true;
  }

  /**
   * Run a liveness probe for a captured client. A late failure from a replaced
   * client is reported as non-invalidating, leaving the newer client and SSE
   * controller intact.
   */
  async probeCurrentClient(
    expected: T,
    probe: () => Promise<unknown>,
  ): Promise<ClientProbeResult> {
    try {
      await probe();
      return { failed: false, invalidated: false };
    } catch (error) {
      return {
        failed: true,
        invalidated: this.clearClientIfCurrent(expected),
        error,
      };
    }
  }

  startEvents(
    activeClient: T,
    onEvent: (event: string, data: unknown) => void,
    onStopped: (error: unknown) => void,
  ): void {
    if (this.terminated || this.currentClient !== activeClient) {
      return;
    }
    if (this.hasEventStream && this.eventsClient === activeClient) {
      return;
    }

    this.stopEvents();
    const controller = new AbortController();
    this.eventsController = controller;
    this.eventsClient = activeClient;
    this.lastEventFrameAt = Date.now();

    void activeClient.streamEvents((event, data) => {
      // A stream can deliver a buffered frame immediately after abort. Do not
      // dispatch data from a superseded client/controller generation.
      if (
        this.eventsController !== controller
        || this.eventsClient !== activeClient
        || controller.signal.aborted
      ) {
        return;
      }
      this.lastEventFrameAt = Date.now();
      onEvent(event, data);
    }, controller.signal).catch(error => {
      // Its own controller is the ownership token. An old stream may reject
      // after a newer controller was installed; it must not clear that stream.
      if (
        this.eventsController !== controller
        || this.eventsClient !== activeClient
        || controller.signal.aborted
      ) {
        return;
      }
      this.eventsController = undefined;
      this.eventsClient = undefined;
      this.lastEventFrameAt = undefined;
      onStopped(error);
    });
  }

  stopEvents(): void {
    const controller = this.eventsController;
    this.eventsController = undefined;
    this.eventsClient = undefined;
    this.lastEventFrameAt = undefined;
    controller?.abort();
  }

  /** Release the connection so a later start can install another client. */
  reset(): void {
    this.cancelStartup();
    this.startingClient = undefined;
    this.replaceClient(undefined);
  }

  /** Permanently reject late refresh completions after extension shutdown. */
  terminate(): void {
    if (this.terminated) {
      return;
    }
    this.terminated = true;
    this.startupController.abort(WINDOW_CLOSED);
    this.startingClient = undefined;
    this.heldStopClients.clear();
    this.stopEvents();
    this.currentClient = undefined;
  }

  eventStreamIsStale(now: number, thresholdMs: number): boolean {
    return this.hasEventStream
      && this.lastEventFrameAt !== undefined
      && now - this.lastEventFrameAt > thresholdMs;
  }
}

/**
 * `getClient` waits only when no client is installed. The panel fan-out launched
 * by lifecycle work additionally holds a permit to read the in-progress client
 * without requesting a refresh at all: it is the recursive edge that would
 * otherwise await its own refresh drain. The permit is available only while the
 * direct fan-out call is being made; it deliberately does not flow to detached
 * async descendants, which must go through the ordinary wait.
 */
export class ScopedClientProvider<T> {
  private readonly pendingPermits: Array<{ claimed: boolean }> = [];

  constructor(
    private readonly currentClient: () => T | undefined,
    private readonly requestRefresh: () => Promise<void>,
  ) {}

  async getClient(): Promise<T | undefined> {
    const permit = this.pendingPermits.at(-1);
    if (permit && !permit.claimed) {
      permit.claimed = true;
      return this.currentClient();
    }
    // Only the absence of a client is worth waiting for. Lifecycle activity is
    // not: during a restart the installed client is the incumbent, which is the
    // best available answer until its replacement lands, and during an ordinary
    // refresh the installed client is not being replaced at all. Blocking on
    // either is what made the whole UI unresponsive for the duration of a
    // restart. A daemon being superseded keeps serving its own valid token until
    // it notices the new lockfile, so a request that outlives it fails at the
    // connection rather than with a 401; callers own that failure.
    if (!this.currentClient()) {
      await this.requestRefresh();
    }
    return this.currentClient();
  }

  runPanelFanout<R>(run: () => Promise<R> | R): Promise<R> {
    const permit = { claimed: false };
    this.pendingPermits.push(permit);
    try {
      return Promise.resolve(run());
    } finally {
      const current = this.pendingPermits.pop();
      if (current !== permit) {
        throw new Error("OpenPhysics panel client-provider permits lost stack order.");
      }
    }
  }
}

/**
 * Serializes refresh work while retaining one request that arrives during an
 * active run. A burst is therefore collapsed to the active run plus at most
 * one follow-up run, and every requester settles only after the queue drains.
 *
 * Callers inside `task` must not await `request()` recursively: that would wait
 * on the drain that is waiting on the caller. The extension's `getClient`
 * explicitly returns the current client while this runner is active.
 */
export class CoalescingTaskRunner {
  private requested = false;
  private inFlight?: Promise<void>;
  private cancelled = false;

  constructor(private readonly task: () => Promise<void>) {}

  get running(): boolean {
    return this.inFlight !== undefined;
  }

  request(): Promise<void> {
    if (this.cancelled) {
      return this.inFlight ?? Promise.resolve();
    }
    this.requested = true;
    if (!this.inFlight) {
      // Install the shared promise before invoking task. Besides making every
      // caller observe the same drain, the microtask boundary prevents a task
      // that synchronously triggers another request from starting a second
      // drain before this one is visible.
      this.inFlight = Promise.resolve().then(() => this.drain());
    }
    return this.inFlight;
  }

  async waitForIdle(): Promise<void> {
    const active = this.inFlight;
    if (active) {
      await active;
    }
  }

  discardQueued(): void {
    this.requested = false;
  }

  cancel(): void {
    this.cancelled = true;
    this.requested = false;
  }

  private async drain(): Promise<void> {
    try {
      while (!this.cancelled && this.requested) {
        this.requested = false;
        await this.task();
      }
    } finally {
      this.inFlight = undefined;
    }
  }
}

/**
 * Coordinates the extension's two connection-state operations. Ordinary
 * refreshes coalesce; a restart waits for the current refresh and defers new
 * refresh requests until it releases the lifecycle lock. Its required
 * post-spawn refresh bypasses that deferment. A newer start supersedes one
 * already in flight and runs once the previous operation settles.
 */
type RestartTask<T> = (
  refreshAfterRestart: (connection?: DaemonConnection) => Promise<void>,
  isRestartActive: () => boolean,
) => Promise<T>;

export class LifecycleTaskRunner<T> {
  private readonly refreshRunner: CoalescingTaskRunner;
  private restartOperation?: Promise<T>;
  private cancelled = false;

  private discovery?: AbortController;

  constructor(private readonly refreshTask: (connection?: DaemonConnection, discovery?: AbortSignal) => Promise<void>) {
    this.refreshRunner = new CoalescingTaskRunner(async () => {
      this.discovery = new AbortController();
      try {
        await refreshTask(undefined, this.discovery.signal);
      } finally {
        this.discovery = undefined;
      }
    });
  }

  get refreshing(): boolean {
    return this.refreshRunner.running;
  }

  get restarting(): boolean {
    return this.restartOperation !== undefined;
  }

  async requestRefresh(): Promise<void> {
    while (!this.cancelled && this.restartOperation) {
      await this.restartOperation.catch(() => undefined);
    }
    if (!this.cancelled) await this.refreshRunner.request();
  }

  runRestart(task: RestartTask<T>, interruptDiscovery = false): Promise<T> {
    if (this.cancelled) {
      return Promise.reject(new Error("OpenPhysics lifecycle has been cancelled."));
    }
    const previous = this.restartOperation;
    if (interruptDiscovery) {
      this.refreshRunner.discardQueued();
      this.discovery?.abort();
    }
    const isActive = () => !this.cancelled && this.restartOperation === operation;
    const operation: Promise<T> = Promise.resolve().then(async () => {
      await previous?.catch(() => undefined);
      await this.refreshRunner.waitForIdle();
      return task(
        async connection => {
          if (isActive()) {
            await (connection ? this.refreshTask(connection) : this.refreshRunner.request());
          }
        },
        isActive,
      );
    });
    this.restartOperation = operation;
    const clear = () => {
      if (this.restartOperation === operation) this.restartOperation = undefined;
    };
    operation.then(clear, clear);
    return operation;
  }

  cancel(): void {
    this.cancelled = true;
    this.refreshRunner.cancel();
  }
}

async function safeFetch<T>(
  load: () => Promise<T>,
  appendLine: (line: string) => void,
  label: string,
  fallback?: T
): Promise<FetchOutcome<T>> {
  let failure: unknown;
  try {
    return { value: await load(), fellBack: false };
  } catch (error) {
    if (isPreInitConflict(error, fallback)) {
      return { value: fallback, fellBack: false };
    }
    failure = error;
  }
  // An aborted read is a deadline, not an answer: a cold engine (a first start,
  // a virus scanner walking the venv) can lose the race with the transport
  // timeout while it is still coming up. Ask once more before settling for the
  // fallback, so one slow start doesn't strand the panels on an empty snapshot.
  if (isTransportAbort(failure)) {
    appendLine(`${label} timed out; retrying once.`);
    try {
      return { value: await load(), fellBack: false };
    } catch (error) {
      if (isPreInitConflict(error, fallback)) {
        return { value: fallback, fellBack: false };
      }
      failure = error;
    }
  }
  appendLine(`${label} failed: ${formatError(failure)}`);
  return { value: fallback, fellBack: true };
}

/** 409 on a fallback-carrying read is the engine answering "no project yet" —
 *  the fallback IS the answer, not a degraded read. */
function isPreInitConflict(error: unknown, fallback: unknown): boolean {
  return fallback !== undefined && error instanceof BackendHttpError && error.status === 409;
}

/** The client arms an AbortController per request and aborts it when the
 *  transport deadline expires; fetch then rejects with an `AbortError`. */
function isTransportAbort(error: unknown): boolean {
  return error instanceof Error && (error.name === "AbortError" || error.name === "TimeoutError");
}

/** How long after a degraded refresh the single follow-up read runs. Short
 *  enough to beat the heartbeat, long enough for a cold engine to finish
 *  starting. */
export const DEGRADED_FOLLOWUP_DELAY_MS = 4000;

type Schedule = (run: () => void, delayMs: number) => unknown;
type CancelSchedule = (handle: unknown) => void;

/**
 * Arms one follow-up refresh after a refresh came back degraded.
 *
 * Single-shot by construction: only one follow-up can be pending, and the
 * follow-up's own refresh cannot arm another. An engine that keeps failing is
 * left to the heartbeat rather than turned into a fast retry loop.
 */
export class DegradedRefreshFollowUp {
  private armed = false;
  private inFollowUp = false;
  private disposed = false;
  private scheduledHandle: unknown;

  constructor(
    private readonly delayMs: number = DEGRADED_FOLLOWUP_DELAY_MS,
    private readonly schedule: Schedule = (run, ms) => {
      return setTimeout(run, ms);
    },
    private readonly cancelSchedule: CancelSchedule = (handle) => {
      clearTimeout(handle as NodeJS.Timeout);
    },
  ) {}

  /** Returns true when this call armed the follow-up. */
  consider(snapshot: ExtensionSnapshot, refresh: () => Promise<void>): boolean {
    if (this.disposed || !snapshot.degraded || this.armed || this.inFollowUp) {
      return false;
    }
    this.armed = true;
    this.scheduledHandle = this.schedule(() => {
      this.scheduledHandle = undefined;
      this.armed = false;
      if (this.disposed) {
        return;
      }
      this.inFollowUp = true;
      void refresh()
        .catch(() => undefined)
        .finally(() => {
          this.inFollowUp = false;
        });
    }, this.delayMs);
    return true;
  }

  dispose(): void {
    if (this.disposed) {
      return;
    }
    this.disposed = true;
    this.armed = false;
    if (this.scheduledHandle !== undefined) {
      this.cancelSchedule(this.scheduledHandle);
      this.scheduledHandle = undefined;
    }
  }
}
