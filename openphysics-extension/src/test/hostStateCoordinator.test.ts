import assert from "node:assert/strict";
import test from "node:test";
import {
  createHostStateCoordinator,
  HOST_STATE_COMPLETION_TTL_MS,
  HostStateApplicability,
  HostStateClientSnapshot,
  HostStateEvent,
  HostStateReadinessLoadOptions,
  HostStateResultEvent,
} from "../hostStateCoordinator";
import type { CapabilityReport, ReadinessResponse } from "../types";

interface FakeClient {
  readonly id: string;
}

interface Deferred<T> {
  readonly promise: Promise<T>;
  resolve(value: T): void;
  reject(error: unknown): void;
}

interface ReadinessRequest {
  readonly client: FakeClient;
  readonly options: HostStateReadinessLoadOptions | undefined;
  readonly response: Deferred<ReadinessResponse>;
}

interface CapabilitiesRequest {
  readonly client: FakeClient;
  readonly response: Deferred<CapabilityReport[]>;
}

function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

function readiness(id: string): ReadinessResponse {
  return {
    project_root: `/workspace/${id}`,
    provider: null,
    overall_status: "ready",
    checks: [],
    setup_actions: [],
  };
}

function capability(id: string): CapabilityReport {
  return {
    capability_id: id,
    display_name: id,
    enabled: true,
    available: true,
  };
}

function applicability(
  initializedResearchProject = true,
  authoringMode = false,
): HostStateApplicability {
  return { initializedResearchProject, authoringMode };
}

function harness(initial?: Partial<HostStateClientSnapshot<FakeClient>>) {
  let snapshot: HostStateClientSnapshot<FakeClient> = {
    client: { id: "client-1" },
    connectionGeneration: 1,
    applicability: applicability(),
    ...initial,
  };
  let now = 0;
  let activeRequests = 0;
  let maximumActiveRequests = 0;
  let publishCallback: ((event: HostStateEvent) => void) | undefined;
  const readinessRequests: ReadinessRequest[] = [];
  const capabilitiesRequests: CapabilitiesRequest[] = [];
  const events: HostStateEvent[] = [];
  const order: string[] = [];

  const coordinator = createHostStateCoordinator<FakeClient>({
    current: () => snapshot,
    now: () => now,
    loadReadiness: async (client, options) => {
      const response = deferred<ReadinessResponse>();
      readinessRequests.push({ client, options, response });
      order.push(`readiness:${client.id}`);
      activeRequests += 1;
      maximumActiveRequests = Math.max(maximumActiveRequests, activeRequests);
      try {
        return await response.promise;
      } finally {
        activeRequests -= 1;
      }
    },
    loadCapabilities: async client => {
      const response = deferred<CapabilityReport[]>();
      capabilitiesRequests.push({ client, response });
      order.push(`capabilities:${client.id}`);
      activeRequests += 1;
      maximumActiveRequests = Math.max(maximumActiveRequests, activeRequests);
      try {
        return await response.promise;
      } finally {
        activeRequests -= 1;
      }
    },
    publish: event => {
      events.push(event);
      publishCallback?.(event);
    },
  });

  return {
    coordinator,
    readinessRequests,
    capabilitiesRequests,
    events,
    order,
    get snapshot() {
      return snapshot;
    },
    setSnapshot(next: HostStateClientSnapshot<FakeClient>) {
      snapshot = next;
    },
    setNow(value: number) {
      now = value;
    },
    setPublishCallback(callback: ((event: HostStateEvent) => void) | undefined) {
      publishCallback = callback;
    },
    get activeRequests() {
      return activeRequests;
    },
    get maximumActiveRequests() {
      return maximumActiveRequests;
    },
  };
}

async function waitFor(predicate: () => boolean, message: string): Promise<void> {
  for (let turn = 0; turn < 60; turn += 1) {
    if (predicate()) {
      return;
    }
    await Promise.resolve();
  }
  assert.ok(predicate(), message);
}

async function completeRequest(
  h: ReturnType<typeof harness>,
  index: number,
  id: string,
): Promise<void> {
  const capabilitiesIndex = h.capabilitiesRequests.length;
  h.readinessRequests[index].response.resolve(readiness(id));
  await waitFor(
    () => h.capabilitiesRequests.length === capabilitiesIndex + 1,
    `capabilities request after readiness ${index} starts`,
  );
  h.capabilitiesRequests[capabilitiesIndex].response.resolve([capability(id)]);
}

function resultEvents(events: HostStateEvent[]): HostStateResultEvent[] {
  return events.filter((event): event is HostStateResultEvent => event.type === "result");
}

test("many schedules and ensures share one strictly sequential composite load", async () => {
  const h = harness();

  h.coordinator.schedule();
  h.coordinator.schedule();
  const first = h.coordinator.ensure();
  const second = h.coordinator.ensure();
  await waitFor(() => h.readinessRequests.length === 1, "one readiness request starts");
  assert.equal(h.capabilitiesRequests.length, 0, "capabilities never starts in parallel");
  assert.equal(h.readinessRequests[0].options, undefined);

  await completeRequest(h, 0, "cold");
  const values = await Promise.all([first, second]);
  assert.deepEqual(values.map(value => value?.readiness.project_root), [
    "/workspace/cold",
    "/workspace/cold",
  ]);
  assert.deepEqual(h.order, ["readiness:client-1", "capabilities:client-1"]);
  assert.equal(h.maximumActiveRequests, 1);
  assert.equal(h.readinessRequests.length, 1);
  assert.equal(h.capabilitiesRequests.length, 1);
  assert.deepEqual(h.events.map(event => event.type), ["loading", "result"]);
});

test("invalidation between readiness and capabilities skips the stale half and retains one latest rerun", async () => {
  const h = harness();
  const ensured = h.coordinator.ensure();
  await waitFor(() => h.readinessRequests.length === 1, "epoch zero readiness starts");

  h.coordinator.invalidate();
  h.coordinator.invalidate();
  h.readinessRequests[0].response.resolve(readiness("obsolete"));
  await waitFor(() => h.readinessRequests.length === 2, "one latest-epoch rerun starts");
  assert.equal(h.capabilitiesRequests.length, 0, "obsolete readiness starts no capabilities call");

  await completeRequest(h, 1, "fresh");
  assert.equal((await ensured)?.readiness.project_root, "/workspace/fresh");
  assert.equal(h.readinessRequests.length, 2);
  assert.equal(h.capabilitiesRequests.length, 1);
  assert.deepEqual(
    h.events.filter(event => event.type === "loading").map(event => event.epoch),
    [0, 2],
  );
  assert.deepEqual(resultEvents(h.events).map(event => event.epoch), [2]);
  assert.equal(h.maximumActiveRequests, 1);
});

test("a current transport failure has no automatic retry and retains last-good as display-only", async () => {
  const h = harness();
  const initial = h.coordinator.ensure();
  await waitFor(() => h.readinessRequests.length === 1, "initial request starts");
  await completeRequest(h, 0, "good");
  assert.equal((await initial)?.readiness.project_root, "/workspace/good");

  h.coordinator.invalidate();
  const failed = h.coordinator.ensure();
  await waitFor(() => h.readinessRequests.length === 2, "invalidated request starts");
  const expected = new Error("transport deadline");
  h.readinessRequests[1].response.reject(expected);
  assert.equal(await failed, undefined, "stale display data is not returned as current");
  for (let turn = 0; turn < 10; turn += 1) {
    await Promise.resolve();
  }
  assert.equal(h.readinessRequests.length, 2, "failure does not retry itself");
  assert.equal(h.capabilitiesRequests.length, 1, "readiness failure starts no capabilities call");

  const error = h.events.filter(event => event.type === "error").at(-1);
  assert.equal(error?.type, "error");
  if (error?.type === "error") {
    assert.equal(error.error, expected);
    assert.equal(error.stale, true);
    assert.equal(error.lastGood?.value.readiness.project_root, "/workspace/good");
  }

  const explicitRetry = h.coordinator.ensure();
  await waitFor(() => h.readinessRequests.length === 3, "a later ensure may retry");
  await completeRequest(h, 2, "recovered");
  assert.equal((await explicitRetry)?.readiness.project_root, "/workspace/recovered");
});

test("invalidation during a failing request suppresses its error and reruns the latest epoch", async () => {
  const h = harness();
  const ensured = h.coordinator.ensure();
  await waitFor(() => h.readinessRequests.length === 1, "first request starts");
  h.coordinator.invalidate();
  h.coordinator.invalidate();
  h.readinessRequests[0].response.reject(new Error("obsolete failure"));

  await waitFor(() => h.readinessRequests.length === 2, "latest epoch survives the failure");
  assert.equal(h.events.some(event => event.type === "error"), false);
  await completeRequest(h, 1, "latest");
  assert.equal((await ensured)?.readiness.project_root, "/workspace/latest");
  assert.equal(h.readinessRequests.length, 2);
  assert.equal(h.capabilitiesRequests.length, 1);
});

test("same-generation wrapper replacement stays valid but generation drift suppresses and reruns", async () => {
  const h = harness();
  const first = h.coordinator.ensure();
  await waitFor(() => h.readinessRequests.length === 1, "captured wrapper starts");
  h.setSnapshot({
    client: { id: "same-generation-wrapper" },
    connectionGeneration: 1,
    applicability: applicability(),
  });
  await completeRequest(h, 0, "same-generation");
  assert.equal((await first)?.readiness.project_root, "/workspace/same-generation");
  assert.equal(h.capabilitiesRequests[0].client.id, "client-1");

  h.coordinator.invalidate();
  const rotated = h.coordinator.ensure();
  await waitFor(() => h.readinessRequests.length === 2, "pre-rotation request starts");
  h.setSnapshot({
    client: { id: "rotated-client" },
    connectionGeneration: "credential-hash-2",
    applicability: applicability(),
  });
  h.readinessRequests[1].response.resolve(readiness("obsolete-generation"));
  await waitFor(() => h.readinessRequests.length === 3, "new generation reruns once");
  assert.equal(h.capabilitiesRequests.length, 1, "old generation skips capabilities");
  assert.equal(h.readinessRequests[2].client.id, "rotated-client");
  await completeRequest(h, 2, "rotated");
  assert.equal((await rotated)?.readiness.project_root, "/workspace/rotated");

  const rotatedLoading = h.events.filter(event => event.type === "loading").at(-1);
  assert.equal(rotatedLoading?.connectionGeneration, "credential-hash-2");
  assert.equal(
    h.events.some(
      event => event.type === "result"
        && event.value.readiness.project_root === "/workspace/obsolete-generation",
    ),
    false,
  );
});

test("pre-init ensure is explicit, initialization suppresses it, and authoring starts no probes", async () => {
  const h = harness({ applicability: applicability(false, false) });
  h.coordinator.schedule();
  await Promise.resolve();
  assert.equal(h.readinessRequests.length, 0, "ambient pre-init scheduling is suppressed");

  const preInit = h.coordinator.ensure();
  await waitFor(() => h.readinessRequests.length === 1, "explicit Wizard-style ensure may load");
  h.setSnapshot({
    ...h.snapshot,
    applicability: applicability(true, false),
  });
  h.readinessRequests[0].response.resolve(readiness("pre-init-obsolete"));
  await waitFor(() => h.readinessRequests.length === 2, "initialization changes applicability");
  assert.equal(h.capabilitiesRequests.length, 0);
  await completeRequest(h, 1, "initialized");
  assert.equal((await preInit)?.readiness.project_root, "/workspace/initialized");

  h.setSnapshot({
    ...h.snapshot,
    applicability: applicability(true, true),
  });
  h.coordinator.schedule();
  assert.equal(await h.coordinator.ensure(), undefined);
  for (let turn = 0; turn < 10; turn += 1) {
    await Promise.resolve();
  }
  assert.equal(h.readinessRequests.length, 2, "authoring transition starts no ambient or explicit probe");
  const scopeChange = h.events.filter(event => event.type === "stale").at(-1);
  assert.equal(scopeChange?.type, "stale");
  if (scopeChange?.type === "stale") {
    assert.equal(scopeChange.reason, "scope-changed");
    assert.equal(scopeChange.lastGood, undefined, "research result is cleared across applicability");
  }
});

test("temporary client absence is dormant and same-generation replacement plus schedule resumes", async () => {
  const h = harness();
  let settled = false;
  const ensured = h.coordinator.ensure().then(value => {
    settled = true;
    return value;
  });
  await waitFor(() => h.readinessRequests.length === 1, "request starts before restart gap");
  h.setSnapshot({ ...h.snapshot, client: undefined });
  h.readinessRequests[0].response.resolve(readiness("obsolete"));
  await waitFor(() => h.activeRequests === 0, "obsolete readiness settles");
  for (let turn = 0; turn < 10; turn += 1) {
    await Promise.resolve();
  }
  assert.equal(settled, false);
  assert.equal(h.readinessRequests.length, 1, "absent client causes no spin");
  assert.equal(h.capabilitiesRequests.length, 0);

  h.setSnapshot({
    ...h.snapshot,
    client: { id: "replacement-wrapper" },
  });
  h.coordinator.schedule();
  await waitFor(() => h.readinessRequests.length === 2, "external schedule wakes dormant work");
  await completeRequest(h, 1, "after-gap");
  assert.equal((await ensured)?.readiness.project_root, "/workspace/after-gap");
  assert.equal(h.readinessRequests.length, 2);
});

test("disconnect is recoverable at the same generation and clears cache and active waiters", async () => {
  const h = harness();
  const initial = h.coordinator.ensure();
  await waitFor(() => h.readinessRequests.length === 1, "initial request starts");
  await completeRequest(h, 0, "cached-before-disconnect");
  await initial;

  h.coordinator.invalidate();
  const active = h.coordinator.ensure();
  await waitFor(() => h.readinessRequests.length === 2, "active request starts");
  h.coordinator.disconnect();
  assert.equal(await active, undefined);
  assert.equal(h.events.filter(event => event.type === "disconnected").at(-1)?.type, "disconnected");
  h.readinessRequests[1].response.resolve(readiness("late"));
  await waitFor(() => h.activeRequests === 0, "late request settles without publication");
  assert.equal(h.capabilitiesRequests.length, 1);

  h.setSnapshot({ ...h.snapshot, client: { id: "same-generation-reconnected" } });
  const recovered = h.coordinator.ensure();
  await waitFor(() => h.readinessRequests.length === 3, "same-generation reconnect reloads");
  await completeRequest(h, 2, "recovered");
  assert.equal((await recovered)?.readiness.project_root, "/workspace/recovered");
  assert.equal(
    resultEvents(h.events).some(
      event => event.value.readiness.project_root === "/workspace/late",
    ),
    false,
  );
});

test("fresh cache hits republish, and completion-age expiry advances exactly once", async () => {
  const h = harness();
  const initial = h.coordinator.ensure();
  await waitFor(() => h.readinessRequests.length === 1, "initial request starts");
  await completeRequest(h, 0, "cached");
  await initial;

  h.setNow(HOST_STATE_COMPLETION_TTL_MS - 1);
  assert.equal((await h.coordinator.ensure())?.readiness.project_root, "/workspace/cached");
  assert.equal(h.readinessRequests.length, 1);
  assert.equal(resultEvents(h.events).at(-1)?.cacheHit, true, "a new panel receives a result event");

  h.setNow(HOST_STATE_COMPLETION_TTL_MS);
  const expiredA = h.coordinator.ensure();
  const expiredB = h.coordinator.ensure();
  h.coordinator.schedule();
  await waitFor(() => h.readinessRequests.length === 2, "expiry starts one replacement load");
  assert.equal(
    h.events.filter(event => event.type === "stale" && event.reason === "expired").length,
    1,
  );
  await completeRequest(h, 1, "after-expiry");
  assert.deepEqual(
    (await Promise.all([expiredA, expiredB])).map(value => value?.readiness.project_root),
    ["/workspace/after-expiry", "/workspace/after-expiry"],
  );
  assert.equal(h.readinessRequests.length, 2);
  assert.equal(h.capabilitiesRequests.length, 2);
});

test("completed and republished values are defensive deeply frozen copies", async () => {
  const h = harness();
  const loaderReadiness = readiness("loader-owned");
  loaderReadiness.checks.push({
    id: "check",
    label: "Check",
    status: "ready",
    severity: "info",
    message: "original check",
  });
  loaderReadiness.setup_actions.push({
    id: "setup",
    label: "Original setup",
    provider: "provider",
    requires_confirmation: false,
  });
  const nestedDefinition = { children: [{ label: "original child" }], optional: undefined };
  const loaderCapabilities: CapabilityReport[] = [{
    ...capability("loader-capability"),
    definition: nestedDefinition,
    readiness_checks: [{
      id: "capability-check",
      label: "Capability check",
      status: "ready",
      severity: "info",
      message: "original capability check",
    }],
  }];

  const ensured = h.coordinator.ensure();
  await waitFor(() => h.readinessRequests.length === 1, "readiness starts");
  h.readinessRequests[0].response.resolve(loaderReadiness);
  await waitFor(() => h.capabilitiesRequests.length === 1, "capabilities starts");
  h.capabilitiesRequests[0].response.resolve(loaderCapabilities);
  const value = await ensured;
  assert.ok(value);

  loaderReadiness.project_root = "/workspace/mutated";
  loaderReadiness.checks[0].message = "mutated check";
  loaderReadiness.checks.push({ ...loaderReadiness.checks[0], id: "extra" });
  loaderReadiness.setup_actions[0].label = "Mutated setup";
  loaderCapabilities[0].display_name = "mutated capability";
  loaderCapabilities[0].readiness_checks![0].message = "mutated capability check";
  nestedDefinition.children[0].label = "mutated child";
  nestedDefinition.children.push({ label: "extra child" });

  const republished = await h.coordinator.ensure();
  assert.equal(h.readinessRequests.length, 1, "republish performs no loader request");
  assert.equal(republished, value, "cache republishes the same immutable composite");
  assert.equal(republished?.readiness.project_root, "/workspace/loader-owned");
  assert.equal(republished?.readiness.checks.length, 1);
  assert.equal(republished?.readiness.checks[0].message, "original check");
  assert.equal(republished?.readiness.setup_actions[0].label, "Original setup");
  assert.equal(republished?.capabilities[0].display_name, "loader-capability");
  assert.equal(
    republished?.capabilities[0].readiness_checks?.[0].message,
    "original capability check",
  );
  const cachedDefinition = republished?.capabilities[0].definition as
    | { children: Array<{ label: string }>; optional?: undefined }
    | undefined;
  assert.deepEqual(cachedDefinition, {
    children: [{ label: "original child" }],
    optional: undefined,
  });
  assert.equal(Object.isFrozen(republished), true);
  assert.equal(Object.isFrozen(republished?.readiness), true);
  assert.equal(Object.isFrozen(republished?.readiness.checks), true);
  assert.equal(Object.isFrozen(republished?.readiness.checks[0]), true);
  assert.equal(Object.isFrozen(republished?.readiness.setup_actions), true);
  assert.equal(Object.isFrozen(republished?.capabilities), true);
  assert.equal(Object.isFrozen(republished?.capabilities[0]), true);
  assert.equal(Object.isFrozen(republished?.capabilities[0].readiness_checks), true);
  assert.equal(Object.isFrozen(cachedDefinition?.children), true);
  assert.equal(Object.isFrozen(cachedDefinition?.children[0]), true);
});

test("rescan callers before and during dispatch coalesce one revalidating epoch", async () => {
  const h = harness();
  const first = h.coordinator.rescan();
  const second = h.coordinator.rescan();
  await waitFor(() => h.readinessRequests.length === 1, "one forced readiness starts");
  const third = h.coordinator.rescan();
  h.coordinator.schedule();
  assert.deepEqual(h.readinessRequests[0].options, { revalidate: true });
  await completeRequest(h, 0, "rescanned");
  assert.deepEqual(
    (await Promise.all([first, second, third])).map(value => value?.readiness.project_root),
    ["/workspace/rescanned", "/workspace/rescanned", "/workspace/rescanned"],
  );
  assert.equal(h.readinessRequests.length, 1);
  assert.equal(h.capabilitiesRequests.length, 1);

  const laterA = h.coordinator.rescan();
  const laterB = h.coordinator.rescan();
  await waitFor(() => h.readinessRequests.length === 2, "a later boundary gets one new forced epoch");
  assert.deepEqual(h.readinessRequests[1].options, { revalidate: true });
  await completeRequest(h, 1, "rescanned-again");
  await Promise.all([laterA, laterB]);
  assert.equal(h.readinessRequests.length, 2);
  assert.equal(h.capabilitiesRequests.length, 2);
});

test("loading and result hooks are guarded against synchronous scope and disposal changes", async () => {
  const h = harness();
  h.setPublishCallback(event => {
    if (event.type === "loading" && event.connectionGeneration === 1) {
      h.setSnapshot({
        ...h.snapshot,
        client: { id: "generation-2" },
        connectionGeneration: 2,
      });
    }
  });
  const ensured = h.coordinator.ensure();
  await waitFor(() => h.readinessRequests.length === 1, "only replacement generation reaches load");
  assert.equal(h.readinessRequests[0].client.id, "generation-2");
  assert.deepEqual(
    h.events.filter(event => event.type === "loading").map(event => event.connectionGeneration),
    [1, 2],
  );

  h.setPublishCallback(event => {
    if (event.type === "result") {
      h.coordinator.dispose();
    }
  });
  await completeRequest(h, 0, "disposed-in-result-hook");
  assert.equal(await ensured, undefined);
  h.coordinator.schedule();
  assert.equal(await h.coordinator.ensure(), undefined);
  assert.equal(h.readinessRequests.length, 1);
});

test("dispose is terminal and suppresses late success and error publication", async () => {
  const h = harness();
  const active = h.coordinator.ensure();
  await waitFor(() => h.readinessRequests.length === 1, "request starts before disposal");
  h.coordinator.dispose();
  assert.equal(await active, undefined);
  h.readinessRequests[0].response.reject(new Error("late failure"));
  await waitFor(() => h.activeRequests === 0, "late failure settles internally");

  h.coordinator.invalidate();
  h.coordinator.schedule();
  assert.equal(await h.coordinator.ensure(), undefined);
  assert.equal(await h.coordinator.rescan(), undefined);
  assert.equal(h.readinessRequests.length, 1);
  assert.equal(h.events.some(event => event.type === "error"), false);
});

test("the completion window matches the daemon envelope it polls against", () => {
  // The daemon serves both host reports from one 90 s cache. A shorter window
  // here spends a request and a log row on the same envelope it already holds;
  // the events that can actually change host readiness invalidate explicitly
  // and do not wait for this to expire.
  assert.equal(HOST_STATE_COMPLETION_TTL_MS, 90_000);
});
