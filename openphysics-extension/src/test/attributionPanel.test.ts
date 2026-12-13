import "./vscodeMock";
import { makeWebviewPanel, recorded, resetVscodeMock, vscodeMock } from "./vscodeMock";

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { JSDOM } from "jsdom";
import type { BackendClient } from "../backendClient";
import { AttributionPanel } from "../panels/attributionPanel";
import type { HostStateMutationDependencies } from "../extensionCore";
import type { ExtensionSnapshot } from "../types";

type HostState = ExtensionSnapshot["host"];

function deferred<T>(): {
  promise: Promise<T>;
  resolve(value: T): void;
  reject(error: unknown): void;
} {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function host(overrides: Partial<HostState> = {}): HostState {
  return {
    connectionGeneration: "generation-1",
    applicability: { initializedResearchProject: true, authoringMode: false },
    epoch: 1,
    loading: false,
    current: true,
    stale: false,
    disconnected: false,
    readiness: {
      project_root: "/workspace",
      provider: "codex",
      overall_status: "warning",
      checks: [{
        id: "hook_approval",
        label: "Attribution hook",
        status: "warning",
        severity: "warning",
        message: "Hook approval is missing.",
      }],
      setup_actions: [],
    },
    capabilities: [],
    ...overrides,
  };
}

function client(overrides: Partial<Record<string, unknown>> = {}): BackendClient {
  return {
    openBindings: async () => ({ open_bindings: [] }),
    getSettingsResolved: async () => ({ effective: { integration: { serial_dispatch: true } } }),
    reapBinding: async () => ({ ok: true, reaped: true, open_bindings: [] }),
    patchSetting: async () => ({}),
    ...overrides,
  } as unknown as BackendClient;
}

function posts(type: string): Array<Record<string, unknown>> {
  return recorded.posted.filter(
    (message): message is Record<string, unknown> => (message as { type?: string })?.type === type,
  );
}

async function flushMicrotasks(): Promise<void> {
  for (let index = 0; index < 8; index += 1) {
    await Promise.resolve();
  }
}

function mountWebview(view: ReturnType<typeof makeWebviewPanel>): JSDOM {
  const dom = new JSDOM(String(view.webview.html), { runScripts: "outside-only" });
  (dom.window as unknown as Record<string, unknown>).acquireVsCodeApi = () => ({
    postMessage: () => undefined,
    getState: () => undefined,
    setState: () => undefined,
  });
  for (const script of dom.window.document.querySelectorAll("script")) {
    if (script.textContent?.trim()) {
      dom.window.eval(script.textContent);
    }
  }
  return dom;
}

async function openPanel(
  dependencies: HostStateMutationDependencies,
  panelClient: BackendClient = client(),
): Promise<{ panel: AttributionPanel; view: ReturnType<typeof makeWebviewPanel> }> {
  resetVscodeMock();
  const panel = new AttributionPanel({
    clientProvider: async () => panelClient,
    appendLine: () => undefined,
    hostDependencies: dependencies,
  });
  await panel.open();
  const view = recorded.webviewPanels.at(-1)!;
  await view.__receive({ type: "ready" });
  return { panel, view };
}

test("fast attribution state settles while host ensure is deferred, then publishes its result", async () => {
  const slow = deferred<void>();
  let current = host({ loading: true, current: false, stale: false });
  let ensureCount = 0;
  const dependencies: HostStateMutationDependencies = {
    hostStateProvider: () => current,
    ensureHostState: () => {
      ensureCount += 1;
      return slow.promise.then(() => undefined);
    },
    rescanHostState: async () => undefined,
    invalidateHostState: () => undefined,
    scheduleHostState: () => undefined,
  };

  const { panel } = await openPanel(dependencies);
  assert.equal(ensureCount, 1);
  assert.equal(posts("fast-state").length, 1);
  assert.equal(posts("fast-state")[0].serial_dispatch, true);
  assert.equal(posts("host-loading").length, 1);
  assert.equal(posts("host-result").length, 0);

  current = host({ epoch: 2 });
  slow.resolve();
  await new Promise<void>((resolve) => queueMicrotask(resolve));
  assert.equal(posts("host-result").length, 1);
  assert.equal((posts("host-result")[0].hook as { id: string }).id, "hook_approval");
  assert.equal(panel.isOpen, true);
});

test("fast and host messages retain separate state, including stale hook/provider display", async () => {
  const dependencies: HostStateMutationDependencies = {
    hostStateProvider: () => host(),
    ensureHostState: async () => undefined,
    rescanHostState: async () => undefined,
    invalidateHostState: () => undefined,
    scheduleHostState: () => undefined,
  };
  const { view } = await openPanel(dependencies);
  const dom = mountWebview(view);
  const dispatch = (data: Record<string, unknown>) => dom.window.dispatchEvent(
    new dom.window.MessageEvent("message", { data }),
  );

  dispatch({
    type: "host-result",
    hostCurrent: true,
    hostLoading: false,
    hostStale: false,
    hostDisconnected: false,
    provider: "codex",
    hook: { label: "Attribution hook", status: "warning", message: "Missing approval." },
  });
  dispatch({ type: "fast-state", bindings: [], serial_dispatch: false });
  assert.match(dom.window.document.getElementById("hook")!.textContent!, /Missing approval/);
  assert.equal((dom.window.document.getElementById("serial") as HTMLInputElement).checked, false);

  dispatch({
    type: "host-loading",
    hostCurrent: false,
    hostLoading: true,
    hostStale: true,
    hostDisconnected: false,
    provider: "codex",
    hook: { label: "Attribution hook", status: "warning", message: "Missing approval." },
  });
  assert.match(dom.window.document.getElementById("hook")!.textContent!, /display-only/);

  dispatch({
    type: "host-error",
    hostCurrent: false,
    hostLoading: false,
    hostStale: false,
    hostDisconnected: false,
    provider: null,
    hook: null,
    message: "Probe failed",
  });
  const unknown = dom.window.document.getElementById("hook")!.textContent!;
  assert.match(unknown, /status unknown/);
  assert.doesNotMatch(unknown, /No attribution-hook problem reported/);
  dom.window.close();
});

test("refresh reuses the host ensure contract without forcing a rescan", async () => {
  let ensureCount = 0;
  let current = host();
  const dependencies: HostStateMutationDependencies = {
    hostStateProvider: () => current,
    ensureHostState: async () => {
      ensureCount += 1;
      return undefined;
    },
    rescanHostState: async () => undefined,
    invalidateHostState: () => undefined,
    scheduleHostState: () => undefined,
  };
  const { panel } = await openPanel(dependencies);
  assert.equal(ensureCount, 1);
  current = host({ epoch: 2 });
  await panel.refresh();
  assert.equal(ensureCount, 2);
  assert.equal(posts("host-result").length >= 2, true);
});

test("refreshFast repeats only fast requests while ensure is held; open and manual refresh ensure once each", async () => {
  const heldEnsure = deferred<void>();
  let ensureCount = 0;
  let fastRequests = 0;
  const panelClient = client({
    openBindings: async () => {
      fastRequests += 1;
      return { open_bindings: [] };
    },
    getSettingsResolved: async () => {
      fastRequests += 1;
      return { effective: { integration: { serial_dispatch: true } } };
    },
  });
  const dependencies: HostStateMutationDependencies = {
    hostStateProvider: () => host({ loading: true, current: false }),
    ensureHostState: () => {
      ensureCount += 1;
      return heldEnsure.promise.then(() => undefined);
    },
    rescanHostState: async () => undefined,
    invalidateHostState: () => undefined,
    scheduleHostState: () => undefined,
  };
  const { panel } = await openPanel(dependencies, panelClient);
  assert.equal(ensureCount, 1, "open attaches to one host ensure");
  assert.equal(fastRequests, 2);

  await panel.refreshFast();
  await panel.refreshFast();
  assert.equal(fastRequests, 6, "each refreshFast performs only bindings/settings work");
  assert.equal(ensureCount, 1, "refreshFast must not attach another host ensure");

  heldEnsure.resolve();
  await flushMicrotasks();
  await panel.refresh();
  assert.equal(ensureCount, 2, "manual full refresh attaches exactly one additional ensure");
  assert.equal(fastRequests, 8);
});

test("late host resolution is suppressed after disposal and reopen", async () => {
  const first = deferred<void>();
  const second = deferred<void>();
  let calls = 0;
  let current = host({ loading: true, current: false });
  const dependencies: HostStateMutationDependencies = {
    hostStateProvider: () => current,
    ensureHostState: () => {
      calls += 1;
      return (calls === 1 ? first : second).promise.then(() => undefined);
    },
    rescanHostState: async () => undefined,
    invalidateHostState: () => undefined,
    scheduleHostState: () => undefined,
  };
  const { panel, view: firstView } = await openPanel(dependencies);
  firstView.dispose();
  await panel.open();
  const secondView = recorded.webviewPanels.at(-1)!;
  await secondView.__receive({ type: "ready" });
  const resultsBeforeLateFirst = posts("host-result").length;

  current = host({ epoch: 3 });
  first.resolve();
  await new Promise<void>((resolve) => queueMicrotask(resolve));
  assert.equal(posts("host-result").length, resultsBeforeLateFirst);

  second.resolve();
  await new Promise<void>((resolve) => queueMicrotask(resolve));
  assert.equal(posts("host-result").length, resultsBeforeLateFirst + 1);
});

test("each refresh resolves the current provider client and suppresses a late old-client resolution", async () => {
  const oldProvider = deferred<BackendClient>();
  let providerCalls = 0;
  let oldBindings = 0;
  let newBindings = 0;
  const oldClient = client({
    openBindings: async () => {
      oldBindings += 1;
      return { open_bindings: [] };
    },
  });
  const newClient = client({
    openBindings: async () => {
      newBindings += 1;
      return { open_bindings: [] };
    },
  });
  const provider = (): Promise<BackendClient> => {
    if (providerCalls === 0) {
      providerCalls += 1;
      return Promise.resolve(oldClient);
    }
    if (providerCalls === 1) {
      providerCalls += 1;
      return oldProvider.promise;
    }
    providerCalls += 1;
    return Promise.resolve(newClient);
  };

  resetVscodeMock();
  const panel = new AttributionPanel({ clientProvider: provider, appendLine: () => undefined });
  await panel.open();
  const firstView = recorded.webviewPanels.at(-1)!;
  await firstView.__receive({ type: "ready" });
  assert.equal(oldBindings, 1);

  const lateRefresh = panel.refresh();
  firstView.dispose();
  await panel.open();
  const secondView = recorded.webviewPanels.at(-1)!;
  await secondView.__receive({ type: "ready" });
  oldProvider.resolve(oldClient);
  await lateRefresh;

  assert.equal(oldBindings, 1, "the detached refresh must not call the old endpoint");
  assert.equal(newBindings, 1, "the reopened panel must use the provider's current client");
});

test("successful serial toggle invalidates before fast refresh, schedules once after it, and schedules after close without SSE", async () => {
  const events: string[] = [];
  const settingsPending = deferred<{ effective: { integration: { serial_dispatch: boolean } } }>();
  let settingsCalls = 0;
  const panelClient = client({
    openBindings: async () => {
      events.push("bindings");
      return { open_bindings: [] };
    },
    getSettingsResolved: async () => {
      events.push("settings");
      settingsCalls += 1;
      if (settingsCalls === 1) {
        return { effective: { integration: { serial_dispatch: true } } };
      }
      return settingsPending.promise;
    },
    patchSetting: async () => {
      events.push("patch");
    },
  });
  let invalidations = 0;
  let schedules = 0;
  let ensures = 0;
  const dependencies: HostStateMutationDependencies = {
    hostStateProvider: () => host(),
    ensureHostState: async () => {
      ensures += 1;
      return undefined;
    },
    rescanHostState: async () => undefined,
    invalidateHostState: () => {
      invalidations += 1;
      events.push("invalidate");
    },
    scheduleHostState: () => {
      schedules += 1;
      events.push("schedule");
    },
  };
  const { panel, view } = await openPanel(dependencies, panelClient);
  events.length = 0;
  // The open path owns the only full-refresh ensure; mutation fast preparation
  // must not attach another one.
  ensures = 0;
  const fastPostsBeforeToggle = posts("fast-state").length;

  view.__receive({ type: "toggle-serial", value: false });
  await flushMicrotasks();
  assert.deepEqual(events.slice(0, 1), ["patch"]);
  assert.equal(invalidations, 1);
  assert.equal(schedules, 0);
  assert.equal(ensures, 0);
  assert.ok(events.indexOf("invalidate") < events.indexOf("settings"));

  // Close while the targeted fast refresh is still waiting. Scheduling is a
  // coordinator concern, so it still occurs even though this view cannot post.
  view.dispose();
  settingsPending.resolve({ effective: { integration: { serial_dispatch: false } } });
  await flushMicrotasks();
  assert.equal(invalidations, 1);
  assert.equal(schedules, 1);
  assert.equal(ensures, 0);
  assert.ok(events.indexOf("settings") < events.indexOf("schedule"));
  assert.equal(posts("fast-state").length, fastPostsBeforeToggle);
  assert.equal(panel.isOpen, false);
});

test("failed serial toggle refreshes fast state but never invalidates or schedules host work", async () => {
  const events: string[] = [];
  const panelClient = client({
    patchSetting: async () => {
      events.push("patch");
      throw new Error("rejected");
    },
  });
  let invalidations = 0;
  let schedules = 0;
  const dependencies: HostStateMutationDependencies = {
    hostStateProvider: () => host(),
    ensureHostState: async () => undefined,
    rescanHostState: async () => undefined,
    invalidateHostState: () => { invalidations += 1; },
    scheduleHostState: () => { schedules += 1; },
  };
  const { view } = await openPanel(dependencies, panelClient);
  view.__receive({ type: "toggle-serial", value: false });
  await flushMicrotasks();
  assert.equal(invalidations, 0);
  assert.equal(schedules, 0);
  assert.deepEqual(events, ["patch"]);
});

test("Attribution does not call readiness directly; the coordinator is its only slow-state source", () => {
  const source = fs.readFileSync(path.resolve(__dirname, "../../src/panels/attributionPanel.ts"), "utf8");
  assert.doesNotMatch(source, /(?:this\.|client\.)readiness\s*\(/);
  assert.match(source, /clientProvider: \(\) => Promise<BackendClient>/);
  assert.match(source, /hostDependencies\?: HostStateMutationDependencies/);
  assert.match(source, /async refreshFast\(\): Promise<void>/);
  assert.match(source, /public publishHostState\(/);
  assert.doesNotMatch(source, /setClient\(/);
});
