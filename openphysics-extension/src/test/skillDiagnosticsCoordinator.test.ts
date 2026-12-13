import test from "node:test";
import assert from "node:assert/strict";
import {
  createSkillDiagnosticsCoordinator,
  SkillDiagnosticsClientSnapshot,
  SkillDiagnosticsErrorEvent,
  SkillDiagnosticsEvent,
  SkillDiagnosticsResultEvent,
  SkillDiagnosticsScope,
} from "../skillDiagnosticsCoordinator";

interface FakeClient {
  readonly id: string;
}

interface Deferred<T> {
  readonly promise: Promise<T>;
  resolve(value: T): void;
  reject(error: unknown): void;
}

interface Request {
  readonly client: FakeClient;
  readonly scope: SkillDiagnosticsScope;
  readonly response: Deferred<string>;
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

function harness() {
  let snapshot: SkillDiagnosticsClientSnapshot<FakeClient> = {
    client: { id: "client-1" },
    generation: 1,
  };
  const needed = new Set<SkillDiagnosticsScope>();
  const requests: Request[] = [];
  const loading: SkillDiagnosticsEvent[] = [];
  const results: Array<SkillDiagnosticsResultEvent<string>> = [];
  const errors: SkillDiagnosticsErrorEvent[] = [];
  const disconnected: SkillDiagnosticsEvent[] = [];
  let resultCallback: ((event: SkillDiagnosticsResultEvent<string>) => void) | undefined;
  let activeRequests = 0;
  let maximumActiveRequests = 0;

  const coordinator = createSkillDiagnosticsCoordinator<FakeClient, string>({
    current: () => snapshot,
    isNeeded: scope => needed.has(scope),
    load: async (client, scope) => {
      const response = deferred<string>();
      requests.push({ client, scope, response });
      activeRequests += 1;
      maximumActiveRequests = Math.max(maximumActiveRequests, activeRequests);
      try {
        return await response.promise;
      } finally {
        activeRequests -= 1;
      }
    },
    loading: event => loading.push(event),
    result: event => {
      results.push(event);
      resultCallback?.(event);
    },
    error: event => errors.push(event),
    disconnected: event => disconnected.push(event),
  });

  return {
    coordinator,
    needed,
    requests,
    loading,
    results,
    errors,
    disconnected,
    get maximumActiveRequests() {
      return maximumActiveRequests;
    },
    get activeRequests() {
      return activeRequests;
    },
    setSnapshot(next: SkillDiagnosticsClientSnapshot<FakeClient>) {
      snapshot = next;
    },
    setResultCallback(callback: ((event: SkillDiagnosticsResultEvent<string>) => void) | undefined) {
      resultCallback = callback;
    },
  };
}

async function waitFor(predicate: () => boolean, message: string): Promise<void> {
  for (let turn = 0; turn < 40; turn += 1) {
    if (predicate()) {
      return;
    }
    await Promise.resolve();
  }
  assert.ok(predicate(), message);
}

test("diagnostics requests are globally serial and dirty scopes stay FIFO-fair", async () => {
  const h = harness();
  const rootA = "/workspace/a";
  const rootB = "/workspace/b";
  h.needed.add(rootA);
  h.needed.add(rootB);

  h.coordinator.invalidate(rootA);
  assert.equal(h.requests.length, 0, "invalidation alone leaves an idle scope idle");
  const ensuredA = h.coordinator.ensure(rootA);
  await waitFor(() => h.requests.length === 1, "the first A request starts");
  assert.equal(h.requests[0].scope, rootA);

  h.coordinator.schedule(rootB);
  h.coordinator.invalidate(rootA);
  h.coordinator.invalidate(rootA);
  assert.equal(h.requests.length, 1, "B and the retained A rerun wait behind active A");

  h.requests[0].response.resolve("obsolete-a");
  await waitFor(() => h.requests.length === 2, "B starts before the later-dirtied A rerun");
  assert.equal(h.requests[1].scope, rootB);
  assert.equal(h.results.length, 0, "the stale A result is not published");

  h.requests[1].response.resolve("b");
  await waitFor(() => h.requests.length === 3, "the coalesced A rerun starts after B");
  assert.equal(h.requests[2].scope, rootA);
  h.requests[2].response.resolve("fresh-a");

  assert.equal(await ensuredA, "fresh-a");
  assert.equal(h.maximumActiveRequests, 1);
  assert.deepEqual(h.requests.map(request => request.scope), [rootA, rootB, rootA]);
  assert.deepEqual(h.loading.map(event => event.epoch), [1, 0, 3]);
  assert.deepEqual(h.results.map(event => event.value), ["b", "fresh-a"]);
});

test("ensure coalesces waiters and caches by scope, generation, and epoch", async () => {
  const h = harness();
  h.needed.add(undefined);

  const first = h.coordinator.ensure(undefined);
  const second = h.coordinator.ensure(undefined);
  h.coordinator.schedule(undefined);
  await waitFor(() => h.requests.length === 1, "coalesced ambient request starts");
  h.requests[0].response.resolve("generation-1/epoch-0");
  assert.deepEqual(await Promise.all([first, second]), [
    "generation-1/epoch-0",
    "generation-1/epoch-0",
  ]);

  assert.equal(await h.coordinator.ensure(undefined), "generation-1/epoch-0");
  assert.equal(h.requests.length, 1, "a matching cache entry avoids another request");
  assert.deepEqual(
    h.results.map(event => event.value),
    ["generation-1/epoch-0", "generation-1/epoch-0"],
    "a later consumer receives the cached result through the guarded hook",
  );

  h.setResultCallback(event => {
    if (event.epoch === 0) {
      h.coordinator.invalidate(undefined);
    }
  });
  const afterInvalidation = h.coordinator.ensure(undefined);
  await waitFor(
    () => h.requests.length === 2,
    "cache-hook invalidation makes ensure await the new epoch",
  );
  h.requests[1].response.resolve("generation-1/epoch-1");
  assert.equal(await afterInvalidation, "generation-1/epoch-1");
  h.setResultCallback(undefined);

  h.setSnapshot({ client: { id: "client-2" }, generation: 2 });
  const afterGenerationChange = h.coordinator.ensure(undefined);
  await waitFor(() => h.requests.length === 3, "a new generation cannot use the old cache");
  h.requests[2].response.resolve("generation-2/epoch-1");
  assert.equal(await afterGenerationChange, "generation-2/epoch-1");
  assert.equal(h.requests.length, 3);

  h.setResultCallback(() => h.needed.delete(undefined));
  assert.equal(
    await h.coordinator.ensure(undefined),
    undefined,
    "cache-hook applicability loss does not return or reload the stale value",
  );
  assert.equal(h.requests.length, 3);
});

test("load failures publish once, settle ensures, and do not stop the FIFO drain", async () => {
  const h = harness();
  const rootA = "/workspace/failing";
  const rootB = "/workspace/follow-up";
  h.needed.add(rootA);
  h.needed.add(rootB);

  const failed = h.coordinator.ensure(rootA);
  const followed = h.coordinator.ensure(rootB);
  await waitFor(() => h.requests.length === 1, "the failing request starts");
  const expected = new Error("daemon unavailable");
  h.requests[0].response.reject(expected);

  assert.equal(await failed, undefined, "an expected load rejection settles inside the drain");
  assert.equal(h.errors.length, 1);
  assert.equal(h.errors[0].error, expected);
  await waitFor(() => h.requests.length === 2, "the next scope runs after the failure");
  h.requests[1].response.resolve("followed");
  assert.equal(await followed, "followed");
  assert.deepEqual(h.results.map(event => event.value), ["followed"]);
});

test("generation drift suppresses a late result and automatically requeues", async () => {
  const h = harness();
  const root = "/workspace/drift";
  h.needed.add(root);

  const ensured = h.coordinator.ensure(root);
  await waitFor(() => h.requests.length === 1, "the old-generation request starts");
  h.setSnapshot({ client: h.requests[0].client, generation: "replacement-generation-hash" });
  h.requests[0].response.resolve("old-generation");

  await waitFor(() => h.requests.length === 2, "generation drift requeues without an external trigger");
  assert.equal(h.requests[1].client, h.requests[0].client, "generation alone owns freshness");
  assert.equal(h.results.length, 0, "the old generation cannot publish");
  h.requests[1].response.resolve("new-generation");

  assert.equal(await ensured, "new-generation");
  assert.deepEqual(h.loading.map(event => event.generation), [
    1,
    "replacement-generation-hash",
  ]);
  assert.deepEqual(h.results.map(event => event.generation), ["replacement-generation-hash"]);
  assert.equal(h.requests.length, 2);
});

test("same-generation client wrapper replacement publishes without a rerun", async () => {
  const h = harness();
  const root = "/workspace/same-generation";
  h.needed.add(root);

  const ensured = h.coordinator.ensure(root);
  await waitFor(() => h.requests.length === 1, "the captured wrapper starts the request");
  h.setSnapshot({ client: { id: "replacement-wrapper" }, generation: 1 });
  h.requests[0].response.resolve("same-generation-result");

  assert.equal(await ensured, "same-generation-result");
  assert.equal(h.requests.length, 1, "wrapper identity does not trigger a rerun");
  assert.deepEqual(h.results.map(event => event.value), ["same-generation-result"]);
});

test("disconnect suppresses active work but is recoverable, even at the same generation", async () => {
  const h = harness();
  h.needed.add(undefined);

  const active = h.coordinator.ensure(undefined);
  await waitFor(() => h.requests.length === 1, "the active request starts");
  h.coordinator.disconnect();
  assert.equal(await active, undefined);
  assert.equal(h.disconnected.length, 1);
  assert.deepEqual(h.disconnected[0], { scope: undefined, generation: 1, epoch: 1 });

  h.requests[0].response.resolve("late");
  await waitFor(() => h.activeRequests === 0, "the late request settles");
  assert.equal(h.results.length, 0);

  h.setSnapshot({ client: { id: "client-reconnected" }, generation: 1 });
  const recovered = h.coordinator.ensure(undefined);
  await waitFor(() => h.requests.length === 2, "a reconnected client can load");
  h.requests[1].response.resolve("recovered");
  assert.equal(await recovered, "recovered");
  assert.deepEqual(h.results.map(event => event.value), ["recovered"]);
});

test("a transient restart gap retains work without publishing or spinning", async () => {
  const h = harness();
  const root = "/workspace/transient-restart";
  h.needed.add(root);

  let settled = false;
  const active = h.coordinator.ensure(root).then(value => {
    settled = true;
    return value;
  });
  await waitFor(() => h.requests.length === 1, "the pre-restart request starts");

  h.setSnapshot({ client: undefined, generation: "restart-gap" });
  h.requests[0].response.resolve("obsolete-before-restart");
  await waitFor(() => h.activeRequests === 0, "the obsolete request settles internally");
  for (let turn = 0; turn < 10; turn += 1) {
    await Promise.resolve();
  }

  assert.equal(settled, false, "the ensure remains dormant across the client gap");
  assert.equal(h.requests.length, 1, "the absent client does not cause a busy rerun loop");
  assert.equal(h.results.length, 0);
  assert.equal(h.errors.length, 0);
  assert.equal(h.disconnected.length, 0, "only explicit disconnect may publish this hook");

  h.setSnapshot({ client: { id: "replacement" }, generation: "after-restart" });
  h.coordinator.schedule(root);
  await waitFor(() => h.requests.length === 2, "external scheduling wakes the dormant scope");
  h.requests[1].response.resolve("fresh-after-restart");

  assert.equal(await active, "fresh-after-restart");
  assert.deepEqual(h.results.map(event => event.value), ["fresh-after-restart"]);
  assert.equal(h.disconnected.length, 0);
});

test("dispose is terminal and suppresses every late hook", async () => {
  const h = harness();
  const root = "/workspace/disposed";
  h.needed.add(root);

  const active = h.coordinator.ensure(root);
  await waitFor(() => h.requests.length === 1, "the request starts before disposal");
  h.coordinator.dispose();
  assert.equal(await active, undefined);
  h.requests[0].response.resolve("late");
  await Promise.resolve();
  await Promise.resolve();

  h.coordinator.invalidate(root);
  h.coordinator.schedule(root);
  assert.equal(await h.coordinator.ensure(root), undefined);
  assert.equal(h.requests.length, 1);
  assert.deepEqual(h.results, []);
  assert.deepEqual(h.errors, []);
  assert.deepEqual(h.disconnected, []);
});

test("hook publication rechecks applicability and the newest epoch", async () => {
  const root = "/workspace/publication";
  const client = { id: "client" };
  let needed = true;
  let coordinator!: ReturnType<typeof createSkillDiagnosticsCoordinator<FakeClient, string>>;
  const requests: Array<Deferred<string>> = [];
  const loadingEpochs: number[] = [];
  const resultEpochs: number[] = [];

  coordinator = createSkillDiagnosticsCoordinator({
    current: () => ({ client, generation: 1 }),
    isNeeded: () => needed,
    load: async () => {
      const response = deferred<string>();
      requests.push(response);
      return response.promise;
    },
    loading: event => {
      loadingEpochs.push(event.epoch);
      if (event.epoch === 0) {
        coordinator.invalidate(root);
      }
    },
    result: event => resultEpochs.push(event.epoch),
  });

  const ensured = coordinator.ensure(root);
  await waitFor(() => requests.length === 1, "only the newest epoch reaches load");
  assert.deepEqual(loadingEpochs, [0, 1]);
  requests[0].resolve("current");
  assert.equal(await ensured, "current");
  assert.deepEqual(resultEpochs, [1]);

  coordinator.invalidate(root);
  const suppressed = coordinator.ensure(root);
  await waitFor(() => requests.length === 2, "the next epoch starts");
  needed = false;
  requests[1].resolve("not-applicable");
  assert.equal(await suppressed, undefined);
  assert.deepEqual(resultEpochs, [1], "a no-longer-applicable scope cannot publish");
});

test("ambient and absolute-root scopes remain distinct and relative roots are rejected", async () => {
  const h = harness();
  const root = "/workspace/absolute";
  h.needed.add(undefined);
  h.needed.add(root);

  assert.throws(
    () => h.coordinator.schedule("relative/project"),
    /undefined or an absolute project root/,
  );
  const ambient = h.coordinator.ensure(undefined);
  const explicit = h.coordinator.ensure(root);
  await waitFor(() => h.requests.length === 1, "ambient request starts first");
  h.requests[0].response.resolve("ambient");
  await waitFor(() => h.requests.length === 2, "absolute-root request starts second");
  h.requests[1].response.resolve("explicit");
  assert.deepEqual(await Promise.all([ambient, explicit]), ["ambient", "explicit"]);
  assert.deepEqual(h.requests.map(request => request.scope), [undefined, root]);
});
