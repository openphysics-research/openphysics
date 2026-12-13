import * as path from "node:path";
import test from "node:test";
import assert from "node:assert/strict";
import { tmpDir } from "./backendFixture";
import { DaemonManager, projectFingerprint } from "../daemonManager";
import {
  activationRoute,
  classifyRestartFailure,
  CoalescingTaskRunner,
  currentHostStateClientSnapshot,
  DaemonClientLifecycle,
  DegradedRefreshFollowUp,
  ExtensionEventPolicyController,
  LifecycleTaskRunner,
  PROJECT_INITIALIZED_CONTEXT_KEY,
  publishProjectInitialized,
  refreshExtensionState,
  shouldPublishHostDisconnect,
  ScopedClientProvider,
  wizardClientRoute,
} from "../extensionCore";

test("activation: a project mid-setup comes online like a finished one; only a non-project defers", () => {
  assert.equal(activationRoute({ authoring: false, project: false, setupInProgress: false }), "defer");
  assert.equal(activationRoute({ authoring: false, project: false, setupInProgress: true }), "defer");
  // Step 1 landed, Step 2 never committed: initialized, engine recorded on
  // disk, so the startup sequence for initialized projects applies.
  assert.equal(activationRoute({ authoring: false, project: true, setupInProgress: true }), "resume");
  assert.equal(activationRoute({ authoring: false, project: true, setupInProgress: false }), "activate");
  assert.equal(activationRoute({ authoring: true, project: false, setupInProgress: false }), "activate");
});

test("the wizard's client refreshes only once activation completed, and connects directly before", () => {
  assert.equal(wizardClientRoute({ hasClient: true, activationCompleted: false, canConnect: false }), "current");
  assert.equal(wizardClientRoute({ hasClient: false, activationCompleted: true, canConnect: true }), "refresh");
  // A wizard revived before activation: the shared refresh has no manager to
  // drive, so the engine recorded on disk is reached directly.
  assert.equal(wizardClientRoute({ hasClient: false, activationCompleted: false, canConnect: true }), "connect");
  assert.equal(wizardClientRoute({ hasClient: false, activationCompleted: false, canConnect: false }), "none");
});
import { ExtensionState } from "../state";

test("extension refresh smoke reads graph state from daemon URL override", async () => {
  const root = workspace();
  const restoreFetch = mockFetch(root);
  try {
    const state = new ExtensionState();
    const result = await refreshExtensionState(makeManager(root), state, () => undefined);
    const snapshot = state.snapshot();

    assert.equal(result.initialized, true);
    assert.equal(snapshot.connected, true);
    assert.equal(snapshot.graphCounts?.nodes, 3);
    assert.equal(snapshot.graphCounts?.edges, 2);
    assert.equal(snapshot.graphCounts?.byStatus.prenode, 1);
    assert.equal(snapshot.provider?.provider, "codex");
    assert.equal(snapshot.degraded, false);
  } finally {
    restoreFetch();
  }
});

test("fast lifecycle does not request slow host routes or erase their published state", async () => {
  const root = workspace();
  const requested: string[] = [];
  const restoreFetch = mockFetch(root, (key) => {
    requested.push(key);
    return undefined;
  });
  try {
    const state = new ExtensionState();
    state.publishHostState({
      type: "result",
      connectionGeneration: "generation-1",
      applicability: {
        initializedResearchProject: true,
        authoringMode: false,
      },
      epoch: 1,
      value: {
        readiness: {
          project_root: root,
          provider: "codex",
          overall_status: "ready",
          checks: [{
            id: "host",
            label: "Host",
            status: "ready",
            severity: "info",
            message: "ready",
          }],
          setup_actions: [],
        },
        capabilities: [{
          capability_id: "host-capability",
          display_name: "Host capability",
          enabled: true,
          available: true,
        }],
      },
      completedAt: 10,
      cacheHit: false,
    });

    const result = await refreshExtensionState(makeManager(root), state, () => undefined);

    assert.equal(result.initialized, true);
    assert.equal(state.snapshot().degraded, false);
    assert.equal(state.snapshot().host.current, true);
    assert.equal(state.snapshot().readiness[0]?.id, "host");
    assert.equal(state.snapshot().capabilities[0]?.capability_id, "host-capability");
    assert.equal(requested.includes("/readiness"), false);
    assert.equal(requested.includes("/capabilities"), false);
    assert.deepEqual(requested.sort(), [
      "/graph",
      "/health",
      "/health",
      "/provider/capabilities",
      "/settings",
      "/skills/manifests?limit=5",
    ]);
  } finally {
    restoreFetch();
  }
});

test("a state read that keeps failing falls back and marks the snapshot degraded", async () => {
  const root = workspace();
  const lines: string[] = [];
  const restoreFetch = mockFetch(root, (key) => {
    if (key === "/settings") {
      throw abortError();
    }
    return undefined;
  });
  try {
    const state = new ExtensionState();
    await refreshExtensionState(makeManager(root), state, (line) => lines.push(line));
    const snapshot = state.snapshot();

    assert.equal(snapshot.settings, undefined, "the failed read has no value");
    assert.equal(snapshot.degraded, true);
    assert.equal(snapshot.graphCounts?.nodes, 3, "the reads that landed are still kept");
    assert.ok(lines.some((l) => l.startsWith("GET /settings failed:")));
  } finally {
    restoreFetch();
  }
});

// ---- projectInitialized context key -------------------------------------------

/** Capture what `publishProjectInitialized` would hand `setContext`. */
function publishInto(state: ExtensionState): Array<[string, boolean]> {
  const written: Array<[string, boolean]> = [];
  publishProjectInitialized(state.snapshot(), (key, value) => written.push([key, value]));
  return written;
}

test("a state read of an initialized project publishes projectInitialized true", async () => {
  const root = workspace();
  const restoreFetch = mockFetch(root);
  try {
    const state = new ExtensionState();
    await refreshExtensionState(makeManager(root), state, () => undefined);
    assert.deepEqual(publishInto(state), [[PROJECT_INITIALIZED_CONTEXT_KEY, true]]);
  } finally {
    restoreFetch();
  }
});

test("a state read of an uninitialized project publishes projectInitialized false", async () => {
  const root = workspace();
  const salt = "0123456789abcdef0123456789abcdef";
  const restoreFetch = mockFetch(root, (key) =>
    key === "/health"
      ? json({
          ok: true,
          initialized: false,
          fingerprint_salt: salt,
          project_fingerprint: projectFingerprint(root, salt),
        })
      : undefined
  );
  try {
    const state = new ExtensionState();
    const result = await refreshExtensionState(makeManager(root), state, () => undefined);
    assert.equal(result.initialized, false);
    assert.deepEqual(publishInto(state), [[PROJECT_INITIALIZED_CONTEXT_KEY, false]]);
  } finally {
    restoreFetch();
  }
});

test("projectInitialized is false before any state read has landed", () => {
  assert.deepEqual(publishInto(new ExtensionState()), [[PROJECT_INITIALIZED_CONTEXT_KEY, false]]);
});

test("host applicability is synchronous and excludes authoring health", () => {
  const client = { connectionGeneration: "generation-1" };
  const research = currentHostStateClientSnapshot(
    client,
    {
      ...new ExtensionState().snapshot(),
      health: { ok: true, initialized: true, fingerprint_salt: "salt", project_fingerprint: "fp" },
    },
    false,
  );
  assert.deepEqual(research, {
    client,
    connectionGeneration: "generation-1",
    applicability: { initializedResearchProject: true, authoringMode: false },
  });

  assert.deepEqual(
    currentHostStateClientSnapshot(
      client,
      {
        ...new ExtensionState().snapshot(),
        health: { ok: true, initialized: true, fingerprint_salt: "salt", project_fingerprint: "fp" },
      },
      true,
    ).applicability,
    { initializedResearchProject: false, authoringMode: true },
  );
});

test("a failed restart keeps a still-healthy incumbent connection", () => {
  // A spawn failure is not evidence the daemon the user was using has died.
  // Tearing it down turned a failed restart into a dead UI.
  assert.deepEqual(
    classifyRestartFailure(true, true),
    { retainIncumbent: true, publishDisconnect: false },
  );
  assert.deepEqual(
    classifyRestartFailure(true, false),
    { retainIncumbent: false, publishDisconnect: true },
    "an incumbent that fails its probe is not worth keeping",
  );
  assert.deepEqual(
    classifyRestartFailure(false, false),
    { retainIncumbent: false, publishDisconnect: true },
    "with no incumbent this is the ordinary disconnect path",
  );
  assert.deepEqual(
    classifyRestartFailure(false, true),
    { retainIncumbent: false, publishDisconnect: true },
    "health cannot resurrect an absent incumbent",
  );
});

test("retaining an incumbent must reinstall it, because the heartbeat can clear it mid-restart", async () => {
  // The heartbeat is not serialized against restart. A probe that fails while a
  // spawn is in flight clears the installed client; the restart failure path
  // then re-probes its captured incumbent, finds it healthy, and reports "still
  // connected". Without an explicit reinstall that claim is false.
  const lifecycle = new DaemonClientLifecycle<{ id: string } & { streamEvents: () => Promise<void> }>();
  const incumbent = { id: "incumbent", streamEvents: async () => undefined };
  lifecycle.replaceClient(incumbent);

  // An unrelated heartbeat probe fails transiently and invalidates the client.
  const heartbeat = await lifecycle.probeCurrentClient(incumbent, async () => {
    throw new Error("transient");
  });
  assert.equal(heartbeat.invalidated, true);
  assert.equal(lifecycle.client, undefined);

  // The restart failure path re-probes the same captured client, which answers.
  const restartProbe = await lifecycle.probeCurrentClient(incumbent, async () => ({ ok: true }));
  assert.deepEqual(
    classifyRestartFailure(true, restartProbe.failed === false),
    { retainIncumbent: true, publishDisconnect: false },
  );
  assert.equal(lifecycle.client, undefined, "a healthy probe does not reinstall on its own");

  lifecycle.replaceClient(incumbent);
  assert.equal(lifecycle.client, incumbent, "the retain branch must restore what it claims to keep");
});

test("host disconnect policy emits one boundary for restart success, failure, and client loss", () => {
  const research = {
    initializedResearchProject: true,
    authoringMode: false,
  };
  const disconnected = {
    client: undefined,
    connectionGeneration: "disconnected",
    applicability: research,
  };
  const firstClient = { id: "first" };
  const active = {
    client: firstClient,
    connectionGeneration: "generation-1",
    applicability: research,
  };

  // Restart no longer clears the client before spawning, so there is no
  // pre-start boundary: the incumbent stays installed and the single boundary
  // comes from the generation change the post-spawn refresh observes.
  let successfulRestartBoundaries = 0;
  const replacement = {
    client: { id: "replacement" },
    connectionGeneration: "generation-2",
    applicability: research,
  };
  if (shouldPublishHostDisconnect(active, replacement, false)) {
    successfulRestartBoundaries += 1;
  }
  assert.equal(
    successfulRestartBoundaries,
    1,
    "replacing the incumbent publishes exactly one boundary",
  );

  // A failed restart that keeps a healthy incumbent changes no generation, so
  // it publishes nothing; only a genuinely lost client does.
  assert.equal(
    shouldPublishHostDisconnect(active, active, false),
    false,
    "retaining the incumbent after a failed restart publishes no boundary",
  );

  let clientLossBoundaries = 0;
  if (shouldPublishHostDisconnect(active, disconnected, false)) {
    clientLossBoundaries += 1;
  }
  if (shouldPublishHostDisconnect(disconnected, disconnected, true)) {
    clientLossBoundaries += 1;
  }
  assert.equal(clientLossBoundaries, 1, "steady disconnected refresh does not republish loss");

  assert.equal(
    shouldPublishHostDisconnect(active, {
      client: { id: "replacement" },
      connectionGeneration: "generation-2",
      applicability: research,
    }, false),
    true,
    "a true active-generation transition still clears",
  );
  assert.equal(
    shouldPublishHostDisconnect(active, {
      ...active,
      applicability: { ...research, initializedResearchProject: false },
    }, false),
    true,
    "an active applicability transition still clears",
  );
});

test("typed event policy invalidates exact scopes before fast prep and schedules after", async () => {
  const order: string[] = [];
  const settingsFast = deferred<void>();
  const skillFast = deferred<void>();
  let nextFast: Promise<void> = settingsFast.promise;
  const controller = new ExtensionEventPolicyController({
    scheduleAmbientRefresh: () => order.push("ambient:fast"),
    invalidateHostState: () => order.push("host:invalidate"),
    scheduleHostState: () => order.push("host:schedule"),
    invalidateAmbientDiagnostics: () => order.push("diagnostics:ambient:invalidate"),
    invalidateAllDiagnostics: () => order.push("diagnostics:all:invalidate"),
    scheduleAmbientDiagnostics: () => order.push("diagnostics:ambient:schedule"),
    scheduleAllDiagnostics: () => order.push("diagnostics:all:schedule"),
    prepareSettingsFast: async () => {
      order.push("settings:fast:start");
      await nextFast;
      order.push("settings:fast:done");
    },
    prepareSkillLibraryFast: async () => {
      order.push("skills:fast:start");
      await nextFast;
      order.push("skills:fast:done");
    },
  });

  controller.stateChanged();
  assert.deepEqual(order, ["ambient:fast"], "ambient state dirties neither slow subsystem");
  // A bare lifecycle completion — the shell suppresses the one its own ambient
  // refresh reaches (see the ambient-origin test below); every other caller's
  // still schedules.
  controller.fastLifecycleCompleted();
  assert.deepEqual(order, [
    "ambient:fast",
    "host:schedule",
    "diagnostics:all:schedule",
  ]);

  order.length = 0;
  controller.settingsChanged();
  assert.deepEqual(order, [
    "host:invalidate",
    "diagnostics:ambient:invalidate",
    "settings:fast:start",
  ]);
  controller.fastLifecycleCompleted();
  assert.equal(order.includes("host:schedule"), false, "ambient fast fan-out cannot jump the event barrier");
  settingsFast.resolve();
  await new Promise<void>(resolve => setImmediate(resolve));
  assert.deepEqual(order, [
    "host:invalidate",
    "diagnostics:ambient:invalidate",
    "settings:fast:start",
    "settings:fast:done",
    "host:schedule",
    "diagnostics:ambient:schedule",
    "diagnostics:all:schedule",
  ]);

  order.length = 0;
  nextFast = skillFast.promise;
  controller.skillLibraryReloaded();
  assert.deepEqual(order, [
    "host:invalidate",
    "diagnostics:all:invalidate",
    "skills:fast:start",
  ]);
  skillFast.resolve();
  await new Promise<void>(resolve => setImmediate(resolve));
  assert.deepEqual(order, [
    "host:invalidate",
    "diagnostics:all:invalidate",
    "skills:fast:start",
    "skills:fast:done",
    "host:schedule",
    "diagnostics:all:schedule",
  ]);
});

test("Wizard lifecycle suppression leaves one post-fast host schedule per mutation attempt", async () => {
  const order: string[] = [];
  let hostSchedules = 0;
  let diagnosticSchedules = 0;
  const invalidateHostState = (): void => { order.push("host:invalidate"); };
  const scheduleHostState = (): void => {
    hostSchedules += 1;
    order.push("host:schedule");
  };
  const controller = new ExtensionEventPolicyController({
    scheduleAmbientRefresh: () => undefined,
    invalidateHostState,
    scheduleHostState,
    invalidateAmbientDiagnostics: () => undefined,
    invalidateAllDiagnostics: () => undefined,
    scheduleAmbientDiagnostics: () => undefined,
    scheduleAllDiagnostics: () => {
      diagnosticSchedules += 1;
      order.push("diagnostics:schedule");
    },
    prepareSettingsFast: () => undefined,
    prepareSkillLibraryFast: () => undefined,
  });

  const wizardMutation = async (label: string, fail = false): Promise<void> => {
    invalidateHostState();
    try {
      await controller.runWithLifecycleHostScheduleSuppressed(async () => {
        order.push(`${label}:fast`);
        controller.fastLifecycleCompleted();
        if (fail) {
          throw new Error(`${label} failed`);
        }
      });
    } finally {
      // Mirrors WizardPanel.invalidateHostAfterMutation's sole final schedule.
      scheduleHostState();
    }
  };

  for (const label of ["initialize", "reinitialize", "commit"]) {
    const schedulesBefore = hostSchedules;
    const start = order.length;
    await wizardMutation(label);
    assert.equal(hostSchedules - schedulesBefore, 1, `${label} schedules host exactly once`);
    const attempt = order.slice(start);
    assert.ok(attempt.indexOf(`${label}:fast`) < attempt.indexOf("host:schedule"));
  }

  const beforeFailure = hostSchedules;
  await assert.rejects(wizardMutation("failed-initialize", true), /failed-initialize failed/);
  assert.equal(hostSchedules - beforeFailure, 1, "failed preparation still has one final schedule");
  const beforeRetry = hostSchedules;
  await wizardMutation("initialize-retry");
  assert.equal(hostSchedules - beforeRetry, 1, "retry is not doubled by lifecycle scheduling");
  assert.equal(diagnosticSchedules, 5, "suppression never suppresses lifecycle diagnostics");
});

test("overlapping lifecycle suppression transactions retain independent ownership", async () => {
  let hostSchedules = 0;
  let diagnosticSchedules = 0;
  const first = deferred<void>();
  const second = deferred<void>();
  const controller = new ExtensionEventPolicyController({
    scheduleAmbientRefresh: () => undefined,
    invalidateHostState: () => undefined,
    scheduleHostState: () => { hostSchedules += 1; },
    invalidateAmbientDiagnostics: () => undefined,
    invalidateAllDiagnostics: () => undefined,
    scheduleAmbientDiagnostics: () => undefined,
    scheduleAllDiagnostics: () => { diagnosticSchedules += 1; },
    prepareSettingsFast: () => undefined,
    prepareSkillLibraryFast: () => undefined,
  });

  const firstOwner = controller.runWithLifecycleHostScheduleSuppressed(async () => {
    controller.fastLifecycleCompleted();
    await first.promise;
  });
  const secondOwner = controller.runWithLifecycleHostScheduleSuppressed(async () => {
    controller.fastLifecycleCompleted();
    await second.promise;
  });
  assert.equal(hostSchedules, 0);
  assert.equal(diagnosticSchedules, 2);

  first.resolve();
  await firstOwner;
  controller.fastLifecycleCompleted();
  assert.equal(hostSchedules, 0, "releasing one owner cannot release the other");

  second.resolve();
  await secondOwner;
  assert.equal(hostSchedules, 0, "suppressed schedules are not replayed on release");
  controller.fastLifecycleCompleted();
  assert.equal(hostSchedules, 1, "later independent lifecycle work schedules normally");
  assert.equal(diagnosticSchedules, 4);
});

test("Wizard suppression owns the complete coalesced lifecycle drain", async () => {
  let hostSchedules = 0;
  let diagnosticSchedules = 0;
  let refreshRuns = 0;
  const firstRefreshStarted = deferred<void>();
  const releaseFirstRefresh = deferred<void>();
  const scheduleHostState = (): void => { hostSchedules += 1; };
  const controller = new ExtensionEventPolicyController({
    scheduleAmbientRefresh: () => undefined,
    invalidateHostState: () => undefined,
    scheduleHostState,
    invalidateAmbientDiagnostics: () => undefined,
    invalidateAllDiagnostics: () => undefined,
    scheduleAmbientDiagnostics: () => undefined,
    scheduleAllDiagnostics: () => { diagnosticSchedules += 1; },
    prepareSettingsFast: () => undefined,
    prepareSkillLibraryFast: () => undefined,
  });
  const lifecycle = new LifecycleTaskRunner<void>(async () => {
    refreshRuns += 1;
    controller.fastLifecycleCompleted();
    if (refreshRuns === 1) {
      firstRefreshStarted.resolve();
      await releaseFirstRefresh.promise;
    }
  });

  const wizardOwnedRefresh = controller.runWithLifecycleHostScheduleSuppressed(
    () => lifecycle.requestRefresh(),
  );
  await firstRefreshStarted.promise;
  const coalescedConcurrentRefresh = lifecycle.requestRefresh();
  releaseFirstRefresh.resolve();
  await Promise.all([wizardOwnedRefresh, coalescedConcurrentRefresh]);

  assert.equal(refreshRuns, 2, "the concurrent request is retained as a follow-up read");
  assert.equal(hostSchedules, 0, "both lifecycle completions remain Wizard-owned");
  assert.equal(diagnosticSchedules, 2, "both lifecycle completions still schedule diagnostics");
  scheduleHostState();
  assert.equal(hostSchedules, 1, "the Wizard helper is the sole post-drain scheduler");
});

test("a late old-client health failure cannot clear a client and SSE installed by refresh", async () => {
  const lifecycle = new DaemonClientLifecycle<FakeLifecycleClient>();
  const oldClient = new FakeLifecycleClient();
  const newClient = new FakeLifecycleClient();
  const health = deferred<void>();
  const failure = new Error("old daemon stopped");
  lifecycle.replaceClient(oldClient);
  lifecycle.startEvents(oldClient, () => undefined, () => undefined);
  const oldProbe = lifecycle.probeCurrentClient(oldClient, () => health.promise);

  lifecycle.replaceClient(newClient);
  lifecycle.startEvents(newClient, () => undefined, () => undefined);
  health.reject(failure);

  const probe = await oldProbe;
  assert.equal(probe.failed, true);
  assert.equal(probe.invalidated, false);
  assert.equal(probe.error, failure);
  assert.equal(lifecycle.client, newClient);
  assert.equal(lifecycle.hasEventStream, true, "the replacement SSE remains tracked");
});

test("a rejected old SSE stream cannot clear a newer controller or dispatch stale frames", async () => {
  const lifecycle = new DaemonClientLifecycle<FakeLifecycleClient>();
  const oldClient = new FakeLifecycleClient();
  const newClient = new FakeLifecycleClient();
  const received: string[] = [];
  lifecycle.replaceClient(oldClient);
  lifecycle.startEvents(oldClient, (event) => received.push(event), () => undefined);

  lifecycle.replaceClient(newClient);
  lifecycle.startEvents(newClient, (event) => received.push(event), () => undefined);
  oldClient.emit("old_frame");
  oldClient.stream.reject(new Error("old stream ended"));
  await new Promise((resolve) => setImmediate(resolve));
  newClient.emit("new_frame");

  assert.equal(lifecycle.client, newClient);
  assert.equal(lifecycle.hasEventStream, true, "the newer SSE controller survives");
  assert.deepEqual(received, ["new_frame"]);
});

test("a failed heartbeat on the installed client clears its SSE so refresh can recover", async () => {
  const lifecycle = new DaemonClientLifecycle<FakeLifecycleClient>();
  const installedClient = new FakeLifecycleClient();
  const replacementClient = new FakeLifecycleClient();
  lifecycle.replaceClient(installedClient);
  lifecycle.startEvents(installedClient, () => undefined, () => undefined);

  const failure = await lifecycle.probeCurrentClient(
    installedClient,
    async () => { throw new Error("new daemon stopped"); },
  );

  assert.equal(failure.failed, true);
  assert.equal(failure.invalidated, true);
  assert.equal(lifecycle.client, undefined);
  assert.equal(lifecycle.hasEventStream, false, "the failed heartbeat also closes its SSE");

  lifecycle.replaceClient(replacementClient);
  lifecycle.startEvents(replacementClient, () => undefined, () => undefined);
  assert.equal(lifecycle.client, replacementClient);
  assert.equal(lifecycle.hasEventStream, true, "the replacement connection can subscribe again");
});

test("terminal shutdown prevents a late refresh from reinstalling client or SSE state", async () => {
  const lifecycle = new DaemonClientLifecycle<FakeLifecycleClient>();
  const liveClient = new FakeLifecycleClient();
  const lateClient = new FakeLifecycleClient();
  const lateRefresh = deferred<void>();
  lifecycle.replaceClient(liveClient);
  lifecycle.startEvents(liveClient, () => undefined, () => undefined);
  const installLateClient = lateRefresh.promise.then(() => {
    lifecycle.replaceClient(lateClient);
    lifecycle.startEvents(lateClient, () => undefined, () => undefined);
  });

  lifecycle.terminate();
  lateRefresh.resolve();
  await installLateClient;

  assert.equal(liveClient.signal?.aborted, true, "shutdown aborts the live stream");
  assert.equal(lifecycle.client, undefined);
  assert.equal(lifecycle.hasEventStream, false);
});

test("only the refresh fan-out can read an in-progress client without waiting", async () => {
  const refreshStarted = deferred<void>();
  const releaseRefresh = deferred<void>();
  let current: string | undefined;
  let runs = 0;
  const runner = new LifecycleTaskRunner<void>(async () => {
    runs += 1;
    if (runs === 1) {
      refreshStarted.resolve();
      await releaseRefresh.promise;
      current = "settled client";
    }
  });
  const provider = new ScopedClientProvider(
    () => current,
    () => runner.requestRefresh(),
  );

  const activeRefresh = runner.requestRefresh();
  await refreshStarted.promise;
  assert.equal(
    await provider.runPanelFanout(() => provider.getClient()),
    undefined,
    "the nested panel edge does not await its own refresh drain",
  );

  let independentSettled = false;
  const independent = provider.getClient().then(value => {
    independentSettled = true;
    return value;
  });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(
    independentSettled,
    false,
    "with no client installed an unrelated command waits for one to arrive",
  );

  releaseRefresh.resolve();
  assert.equal(await independent, "settled client");
  await activeRefresh;
  assert.equal(runs, 2, "the independent request is retained as the coalesced follow-up");
});

test("an installed client is handed out during lifecycle work rather than withheld", async () => {
  // The reported symptom: every command blocked for the whole restart because
  // getClient waited on lifecycle activity even when a usable client existed.
  const releaseRefresh = deferred<void>();
  const refreshStarted = deferred<void>();
  let refreshRequests = 0;
  const runner = new LifecycleTaskRunner<void>(async () => {
    refreshStarted.resolve();
    await releaseRefresh.promise;
  });
  const provider = new ScopedClientProvider(
    () => "incumbent client",
    () => {
      refreshRequests += 1;
      return runner.requestRefresh();
    },
  );

  const activeRefresh = runner.requestRefresh();
  await refreshStarted.promise;
  assert.equal(runner.refreshing, true);

  assert.equal(await provider.getClient(), "incumbent client");
  assert.equal(refreshRequests, 0, "a usable client is returned without requesting a refresh");

  releaseRefresh.resolve();
  await activeRefresh;
});

test("an installed client is handed out during a restart as well as an ordinary refresh", async () => {
  const releaseRestart = deferred<void>();
  const restartStarted = deferred<void>();
  let refreshRequests = 0;
  const runner = new LifecycleTaskRunner<boolean>(async () => undefined as never);
  const provider = new ScopedClientProvider(
    () => "incumbent client",
    () => {
      refreshRequests += 1;
      return Promise.resolve();
    },
  );

  const restart = runner.runRestart(async () => {
    restartStarted.resolve();
    await releaseRestart.promise;
    return true;
  });
  await restartStarted.promise;
  assert.equal(runner.restarting, true);

  assert.equal(await provider.getClient(), "incumbent client");
  assert.equal(refreshRequests, 0, "the incumbent serves callers while its replacement boots");

  releaseRestart.resolve();
  await restart;
});

test("a detached panel refresh descendant cannot inherit the nested client bypass", async () => {
  const refreshStarted = deferred<void>();
  const releaseRefresh = deferred<void>();
  let current: string | undefined;
  let runs = 0;
  const runner = new LifecycleTaskRunner<void>(async () => {
    runs += 1;
    if (runs === 1) {
      refreshStarted.resolve();
      await releaseRefresh.promise;
      current = "settled client";
    }
  });
  const provider = new ScopedClientProvider(
    () => current,
    () => runner.requestRefresh(),
  );

  const activeRefresh = runner.requestRefresh();
  await refreshStarted.promise;
  let detached!: Promise<string | undefined>;
  assert.equal(
    await provider.runPanelFanout(() => {
      const direct = provider.getClient();
      detached = Promise.resolve().then(() => provider.getClient());
      return direct;
    }),
    undefined,
  );

  let detachedSettled = false;
  void detached.then(() => { detachedSettled = true; });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(
    detachedSettled,
    false,
    "a detached descendant holds no permit, so it waits for a client like any other caller",
  );

  releaseRefresh.resolve();
  assert.equal(await detached, "settled client");
  await activeRefresh;
  assert.equal(runs, 2, "the detached refresh is retained as an independent follow-up");
});

test("a refresh requested during an active refresh is coalesced into one awaited follow-up", async () => {
  const firstStarted = deferred<void>();
  const releaseFirst = deferred<void>();
  const secondStarted = deferred<void>();
  const releaseSecond = deferred<void>();
  let runs = 0;
  const runner = new CoalescingTaskRunner(async () => {
    runs += 1;
    if (runs === 1) {
      firstStarted.resolve();
      await releaseFirst.promise;
    } else {
      secondStarted.resolve();
      await releaseSecond.promise;
    }
  });

  const initial = runner.request();
  await firstStarted.promise;
  const queued = runner.request();
  const alsoQueued = runner.request();
  releaseFirst.resolve();
  await secondStarted.promise;

  assert.equal(runs, 2, "the active run plus one follow-up service the burst");
  assert.equal(runner.running, true);
  let queuedSettled = false;
  void queued.then(() => { queuedSettled = true; });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(queuedSettled, false, "requesters wait for the follow-up, not only the active run");

  releaseSecond.resolve();
  await Promise.all([initial, queued, alsoQueued]);
  assert.equal(runner.running, false);
});

test("the latest restart waits for active refresh and excludes ambient refresh", async () => {
  const firstRefreshStarted = deferred<void>();
  const releaseFirstRefresh = deferred<void>();
  const restartStarted = deferred<void>();
  const releaseRestart = deferred<void>();
  let refreshes = 0;
  let restarts = 0;
  const runner = new LifecycleTaskRunner<boolean>(async () => {
    refreshes += 1;
    if (refreshes === 1) {
      firstRefreshStarted.resolve();
      await releaseFirstRefresh.promise;
    }
  });
  const restart = () => runner.runRestart(async (refreshAfterRestart, isActive) => {
    if (!isActive()) return false;
    restarts += 1;
    restartStarted.resolve();
    await releaseRestart.promise;
    await refreshAfterRestart();
    return true;
  });

  const initialRefresh = runner.requestRefresh();
  await firstRefreshStarted.promise;
  const first = restart();
  const second = restart();
  let restartBegan = false;
  void restartStarted.promise.then(() => { restartBegan = true; });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(restartBegan, false, "restart waits for the old refresh to settle");

  releaseFirstRefresh.resolve();
  await restartStarted.promise;
  const ambientRefresh = runner.requestRefresh();
  assert.notEqual(first, second);
  assert.equal(restarts, 1);
  assert.equal(refreshes, 1, "no ambient refresh races the daemon spawn");

  releaseRestart.resolve();
  assert.deepEqual(
    await Promise.all([first, second, ambientRefresh, initialRefresh]),
    [false, true, undefined, undefined],
  );
  assert.equal(refreshes, 3, "the ambient request receives a coalesced post-restart refresh");
  assert.equal(runner.restarting, false);

  assert.equal(await restart(), true, "a later explicit restart can run normally");
  assert.equal(restarts, 2);
  assert.equal(refreshes, 4);
});

test("a refresh arriving after the restart snapshot but before panel fanout gets a second read", async () => {
  const snapshotInstalled = deferred<void>();
  const releaseFanout = deferred<void>();
  let refreshes = 0;
  const runner = new LifecycleTaskRunner<boolean>(async () => {
    refreshes += 1;
    if (refreshes === 1) {
      snapshotInstalled.resolve();
      await releaseFanout.promise;
    }
  });
  const restart = runner.runRestart(async (refreshAfterRestart) => {
    await refreshAfterRestart();
    return true;
  });

  await snapshotInstalled.promise;
  const requestedDuringFanout = runner.requestRefresh();
  releaseFanout.resolve();

  assert.deepEqual(await Promise.all([restart, requestedDuringFanout]), [true, undefined]);
  assert.equal(refreshes, 2, "the request is not claimed by a snapshot that had already landed");
});

test("a refresh requested during a failed restart is serviced after the failure", async () => {
  const restartStarted = deferred<void>();
  const releaseRestart = deferred<void>();
  let refreshes = 0;
  const runner = new LifecycleTaskRunner<boolean>(async () => {
    refreshes += 1;
  });
  const restart = runner.runRestart(async () => {
    restartStarted.resolve();
    await releaseRestart.promise;
    return false; // Matches doStartFreshDaemon's caught startup failure path.
  });

  await restartStarted.promise;
  const pendingRefresh = runner.requestRefresh();
  releaseRestart.resolve();

  assert.equal(await restart, false);
  await pendingRefresh;
  assert.equal(refreshes, 1, "the request was not discarded with the failed restart");
});

test("lifecycle cancellation drains the active refresh but discards queued and later work", async () => {
  const started = deferred<void>();
  const release = deferred<void>();
  let refreshes = 0;
  const runner = new LifecycleTaskRunner<void>(async () => {
    refreshes += 1;
    started.resolve();
    await release.promise;
  });

  const active = runner.requestRefresh();
  await started.promise;
  const queued = runner.requestRefresh();
  runner.cancel();
  release.resolve();
  await Promise.all([active, queued, runner.requestRefresh()]);

  assert.equal(refreshes, 1, "shutdown does not admit a queued or new refresh");
});

test("active restart cancellation suppresses late post-spawn state and success transitions", async () => {
  const spawnStarted = deferred<void>();
  const releaseSpawn = deferred<void>();
  let stateWrites = 0;
  let successMessages = 0;
  const spawnRunner = new LifecycleTaskRunner<boolean>(async () => undefined);
  const cancelledDuringSpawn = spawnRunner.runRestart(async (_refreshAfterRestart, isRestartActive) => {
    spawnStarted.resolve();
    await releaseSpawn.promise; // Models manager.startDaemon().
    if (!isRestartActive()) {
      return false;
    }
    stateWrites += 1;
    successMessages += 1;
    return true;
  });

  await spawnStarted.promise;
  spawnRunner.cancel();
  releaseSpawn.resolve();
  assert.equal(await cancelledDuringSpawn, false);
  assert.equal(stateWrites, 0, "a late daemon start cannot publish state after shutdown");
  assert.equal(successMessages, 0);

  const refreshStarted = deferred<void>();
  const releaseRefresh = deferred<void>();
  const refreshRunner = new LifecycleTaskRunner<boolean>(async () => {
    refreshStarted.resolve();
    await releaseRefresh.promise; // Models post-spawn refresh/fanout.
  });
  const cancelledDuringRefresh = refreshRunner.runRestart(async (refreshAfterRestart, isRestartActive) => {
    stateWrites += 1;
    await refreshAfterRestart();
    if (!isRestartActive()) {
      return false;
    }
    successMessages += 1;
    return true;
  });

  await refreshStarted.promise;
  refreshRunner.cancel();
  releaseRefresh.resolve();
  assert.equal(await cancelledDuringRefresh, false);
  assert.equal(stateWrites, 1, "state had already landed before cancellation");
  assert.equal(successMessages, 0, "a cancelled post-refresh restart cannot announce success");
});

test("a degraded refresh arms exactly one follow-up, and the follow-up arms none", async () => {
  const pending: Array<() => void> = [];
  const followUp = new DegradedRefreshFollowUp(1000, (run) => pending.push(run));
  const state = new ExtensionState();
  state.update({ degraded: true });

  let refreshes = 0;
  let armedInsideFollowUp: boolean | undefined;
  const refresh = async (): Promise<void> => {
    refreshes += 1;
    armedInsideFollowUp = followUp.consider(state.snapshot(), refresh);
  };

  assert.equal(followUp.consider(state.snapshot(), refresh), true, "a degraded refresh arms one");
  assert.equal(followUp.consider(state.snapshot(), refresh), false, "a second one does not stack");
  assert.equal(pending.length, 1);

  pending.shift()!();
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(refreshes, 1, "the follow-up refreshed once");
  assert.equal(armedInsideFollowUp, false, "a still-degraded follow-up does not arm another");
  assert.equal(pending.length, 0, "no retry loop is left running");
  assert.equal(
    followUp.consider(state.snapshot(), refresh),
    true,
    "a later degraded refresh (the heartbeat's) can arm again"
  );
});

test("a refresh that read everything arms no follow-up", () => {
  const pending: Array<() => void> = [];
  const followUp = new DegradedRefreshFollowUp(1000, (run) => pending.push(run));
  const state = new ExtensionState();
  state.update({ degraded: false });

  assert.equal(followUp.consider(state.snapshot(), async () => undefined), false);
  assert.equal(pending.length, 0);
});

test("disposing a degraded-refresh follow-up cancels its timer and ignores a late callback", async () => {
  const pending: Array<() => void> = [];
  const cancelled: unknown[] = [];
  const followUp = new DegradedRefreshFollowUp(
    1000,
    (run) => {
      pending.push(run);
      return "timer-handle";
    },
    (handle) => cancelled.push(handle),
  );
  const state = new ExtensionState();
  state.update({ degraded: true });
  let refreshes = 0;

  assert.equal(followUp.consider(state.snapshot(), async () => { refreshes += 1; }), true);
  followUp.dispose();
  assert.deepEqual(cancelled, ["timer-handle"]);
  pending.shift()!();
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(refreshes, 0, "a callback that raced cancellation cannot refresh after shutdown");
  assert.equal(followUp.consider(state.snapshot(), async () => undefined), false);
});

function deferred<T>(): {
  promise: Promise<T>;
  resolve: (value: T | PromiseLike<T>) => void;
  reject: (reason?: unknown) => void;
} {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

class FakeLifecycleClient {
  readonly stream = deferred<void>();
  private onEvent?: (event: string, data: unknown) => void;
  signal?: AbortSignal;

  streamEvents(
    onEvent: (event: string, data: unknown) => void,
    _signal: AbortSignal,
  ): Promise<void> {
    this.onEvent = onEvent;
    this.signal = _signal;
    return this.stream.promise;
  }

  emit(event: string): void {
    this.onEvent?.(event, {});
  }
}

function workspace(): string {
  return tmpDir("openphysics-extension-core-test-");
}

function makeManager(root: string): DaemonManager {
  return new DaemonManager({
    workspaceRoot: root,
    config: {
      urlOverride: "http://127.0.0.1:4567",
      // urlOverride bypasses spawn, so pythonPath is unused; supply
      // process.execPath as a known-existing placeholder to satisfy
      // the type rather than because anything reads it here.
      pythonPath: process.execPath,
      startupTimeoutMs: 1000,
      idleTimeoutSeconds: 900
    },
    fetchImpl: fetch
  });
}

/** What fetch rejects with when a request's transport deadline aborts it: a
 *  DOMException named AbortError, carrying "This operation was aborted". */
function abortError(): Error {
  const error = new Error("This operation was aborted");
  error.name = "AbortError";
  return error;
}

/** Answer a request before the default routes see it; throwing here fails that
 *  attempt. `attempt` counts calls to the same route within one mock. */
type Intercept = (key: string, attempt: number) => Response | undefined;

function mockFetch(root: string, intercept?: Intercept): () => void {
  const original = globalThis.fetch;
  const attempts = new Map<string, number>();
  globalThis.fetch = async (input: string | URL | Request) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const pathName = new URL(url).pathname;
    const search = new URL(url).search;
    const key = `${pathName}${search}`;
    const attempt = (attempts.get(key) ?? 0) + 1;
    attempts.set(key, attempt);
    const intercepted = intercept?.(key, attempt);
    if (intercepted) {
      return intercepted;
    }
    switch (key) {
      case "/health": {
        const salt = "0123456789abcdef0123456789abcdef";
        return json({
          ok: true,
          initialized: true,
          fingerprint_salt: salt,
          project_fingerprint: projectFingerprint(root, salt),
          db_path: ".openphysics/graph.db"
        });
      }
      case "/graph":
        return json({
          nodes: [
            { label: "BASE", status: "verified", flagged: false, dependencies: [] },
            { label: "DERIVED", status: "provisional", flagged: true, dependencies: ["BASE"] },
            {
              label: "draft:SCRATCH",
              status: "prenode",
              flagged: false,
              dependencies: ["BASE"],
              draft_handle: "draft:SCRATCH",
              draft_resolution_state: "open",
              draft_target_labels: []
            }
          ],
          edges: [
            { label: "DERIVED", depends_on: "BASE" },
            { label: "draft:SCRATCH", depends_on: "BASE" }
          ]
        });
      case "/readiness":
        return json([]);
      case "/settings":
        return json({ provider: "codex" });
      case "/provider/capabilities":
        return json({ provider: "codex", capabilities: {}, setup_actions: [] });
      case "/capabilities":
        return json([]);
      case "/skills/manifests?limit=5":
        return json([]);
      default:
        return json({ detail: "missing" }, 404);
    }
  };
  return () => {
    globalThis.fetch = original;
  };
}

function json(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), { status });
}

test("an ambient-origin refresh drains the lifecycle without loading host state", async () => {
  // The shell's `state_changed` handler runs its refresh under the lifecycle
  // suppression and schedules nothing afterwards: mtime movement on the graph
  // cannot change what the host has installed, and the events that can
  // invalidate the composite themselves. Without this, every write an agent
  // makes put readiness + capabilities back on the wire ~30 s later, forever.
  const order: string[] = [];
  let hostSchedules = 0;
  const controller: ExtensionEventPolicyController = new ExtensionEventPolicyController({
    scheduleAmbientRefresh: () => {
      void controller.runWithLifecycleHostScheduleSuppressed(async () => {
        order.push("refresh");
        controller.fastLifecycleCompleted();
      });
    },
    invalidateHostState: () => order.push("host:invalidate"),
    scheduleHostState: () => { hostSchedules += 1; order.push("host:schedule"); },
    invalidateAmbientDiagnostics: () => undefined,
    invalidateAllDiagnostics: () => undefined,
    scheduleAmbientDiagnostics: () => undefined,
    scheduleAllDiagnostics: () => order.push("diagnostics:schedule"),
    prepareSettingsFast: () => undefined,
    prepareSkillLibraryFast: () => undefined,
  });

  controller.stateChanged();
  await new Promise<void>(resolve => setImmediate(resolve));

  assert.equal(hostSchedules, 0, "an ambient tick loads no host state");
  assert.deepEqual(order, ["refresh", "diagnostics:schedule"]);

  // An explicit invalidation still gets its load: it does not travel through
  // the lifecycle completion at all.
  controller.settingsChanged();
  await new Promise<void>(resolve => setImmediate(resolve));
  assert.equal(hostSchedules, 1, "settings_changed still reloads the composite");
});

test("Restart ends active discovery and discards the queued discovery it supersedes", async () => {
  const entered = deferred<void>();
  const stop = deferred<void>();
  let ordinary = 0;
  let observed: AbortSignal | undefined;
  const runner = new LifecycleTaskRunner<void>(async (_connection, signal) => {
    ordinary++;
    observed = signal;
    entered.resolve();
    signal?.addEventListener("abort", () => stop.resolve(), { once: true });
    await stop.promise;
  });
  const first = runner.requestRefresh();
  await entered.promise;
  const queued = runner.requestRefresh();
  const restart = runner.runRestart(async () => undefined, true);
  try {
    assert.ok(observed?.aborted);
  } finally {
    stop.resolve();
    await Promise.all([first, queued, restart]);
  }
  assert.equal(ordinary, 1);
});
