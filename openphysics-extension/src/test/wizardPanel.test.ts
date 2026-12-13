// Importing the vscode double first installs the `require("vscode")` hook before
// wizardPanel (which imports vscode) loads below.
import {
  recorded,
  resetVscodeMock,
  responses,
  vscodeMock,
} from "./vscodeMock";
import {
  WizardPanel,
  capabilityEnabledFromSettings,
  codexHooksFromWizardState,
  importLanding,
} from "../panels/wizardPanel";
import { tmpDir } from "./backendFixture";

import { strict as assert } from "node:assert";
import { test, type TestContext } from "node:test";
import { JSDOM } from "jsdom";
import type * as vscode from "vscode";
import { BackendHttpError } from "../backendClient";
import type { BackendClient } from "../backendClient";
import type { HostStateMutationDependencies } from "../extensionCore";
import type { WizardPanelDeps } from "../panels/wizardPanel";
import type { CodexHooksState, ExtensionSnapshot, WizardStatePayload } from "../types";
import { installSmartFieldRuntime } from "./smartFieldRuntime";
import { Engine, named, row } from "./guidanceEngine";
import { GUIDANCE_SAVE_TEXT } from "../guidanceSaves";

// ---- the Codex hook gate, host + webview driven as one -----------------------
//
// The gate stands at the head of Step 2 and holds Finish Setup. It spans both
// halves — the webview owns the branch it shows and the button lock, the host
// owns the daemon calls — so the harness below bridges them: what the mounted
// script posts reaches the real panel, and what the panel posts back reaches the
// mounted script. Tests walk the wizard the way it actually runs (pick a
// provider, Initialize Project, land on Step 2) rather than poking at state.

const HOOKS_REGISTERED_TEXT =
  "OpenPhysics requires hooks to function normally. In Codex these need to be " +
  "approved manually: open the Codex settings from its sidebar and approve them under Hooks. We cannot approve them for you. OpenPhysics " +
  "can run with a degraded feature-set in sequential mode.";
const HOOKS_UNREGISTERED_TEXT =
  "OpenPhysics requires hooks to function normally. This requires a 2-step " +
  "one-time setup process. OpenPhysics can run with a degraded feature-set in " +
  "sequential mode.";

function hooks(over: Partial<CodexHooksState> = {}): CodexHooksState {
  return {
    registered: true,
    approved: 3,
    total: 3,
    verdict: "trusted",
    sequential_active: false,
    ...over,
  };
}

function wizardState(codexHooks?: CodexHooksState | null): WizardStatePayload {
  return {
    wizard_active: true,
    ...(codexHooks ? { codex_hooks: codexHooks } : {}),
  };
}

/** Serve one wizard-state reading per call, holding the last one thereafter —
 *  so a test can say "unregistered, then registered" and let the flow walk it. */
function servingStates(...states: Array<WizardStatePayload | Error>) {
  const queue = [...states];
  return async (): Promise<WizardStatePayload> => {
    const next = queue.length > 1 ? queue.shift()! : queue[0];
    if (next instanceof Error) {
      throw next;
    }
    return next;
  };
}

/** The reads Step 1 and Step 2 make around the gate, so a test only has to say
 *  what the hook state is. */
function baseClient(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    getSettingsResolved: async () => ({ effective: {} }),
    initializeProject: async () => ({ ok: true }),
    getLiteratureState: async () => ({ enabled: true, papers: [], count: 0, files: [], transcripts: [] }),
    listTargets: async () => [],
    projectGuidance: async () => ({ entries: [] }),
    listNodeLabels: async () => [],
    ...over,
  };
}

function makeDeps(
  client: Record<string, unknown>,
  over: Partial<WizardPanelDeps> = {},
): WizardPanelDeps {
  return {
    context: {
      extensionUri: vscodeMock.Uri.file(tmpDir()),
    } as unknown as vscode.ExtensionContext,
    clientProvider: async () => client as unknown as BackendClient,
    workspaceRoot: "/work/project",
    appendLine: () => undefined,
    ...over,
  };
}

function hostState(over: Partial<ExtensionSnapshot["host"]> = {}): ExtensionSnapshot["host"] {
  return {
    connectionGeneration: "test",
    applicability: { initializedResearchProject: true, authoringMode: false },
    epoch: 1,
    loading: false,
    current: false,
    stale: false,
    disconnected: false,
    ...over,
  };
}

function hostDependencies(
  current: () => ExtensionSnapshot["host"],
  ensure: () => Promise<unknown> = async () => undefined,
  invalidate: () => void = () => undefined,
  schedule: () => void = () => undefined,
): HostStateMutationDependencies {
  return {
    hostStateProvider: current,
    ensureHostState: async () => ensure() as any,
    rescanHostState: async () => undefined,
    invalidateHostState: invalidate,
    scheduleHostState: schedule,
  };
}

/** Let the host's awaits (client reads, then the post back) drain. The ready
 *  handshake starts `onReady` without awaiting it, so a plain await on the
 *  handshake is not enough. */
async function settle(): Promise<void> {
  for (let i = 0; i < 25; i += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
}

function deferred<T>(): {
  promise: Promise<T>;
  resolve(value: T): void;
  reject(error: unknown): void;
} {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  return {
    promise: new Promise<T>((nextResolve, nextReject) => {
      resolve = nextResolve;
      reject = nextReject;
    }),
    resolve: (value) => resolve(value),
    reject: (error) => reject(error),
  };
}

interface MountedWizard {
  panel: WizardPanel;
  doc: Document;
  win: Window;
  posted: Array<Record<string, unknown>>;
}

/**
 * Mount the wizard's own HTML, run its inline scripts, and wire the two
 * directions of the message pipe to the live panel. Teardown is registered on
 * the test context, not left to the test body: the panel arms a daemon
 * keepalive interval that would hold the runner open past a failed assertion.
 */
async function mountWizard(
  t: TestContext,
  client: Record<string, unknown>,
  step?: 1 | 2,
  depsOver: Partial<WizardPanelDeps> = {},
): Promise<MountedWizard> {
  resetVscodeMock();
  const panel = new WizardPanel(makeDeps(client, depsOver));
  await panel.open(step);
  const view = recorded.webviewPanels.at(-1)!;
  const dom = new JSDOM(String(view.webview.html), { runScripts: "outside-only" });
  t.after(() => {
    view.dispose();
    dom.window.close();
  });
  const posted: Array<Record<string, unknown>> = [];
  (dom.window as unknown as Record<string, unknown>).acquireVsCodeApi = () => ({
    postMessage: (m: unknown) => {
      posted.push({ ...(m as Record<string, unknown>) });
      void view.__receive(m);
    },
    getState: () => undefined,
    setState: () => undefined,
  });
  // Host → webview. The base class posts through `webview.postMessage`; keep the
  // recording the double does and hand the message to the mounted script too.
  view.webview.postMessage = (m: unknown) => {
    recorded.posted.push(m);
    dom.window.dispatchEvent(new dom.window.MessageEvent("message", { data: m }));
    return Promise.resolve(true);
  };
  installSmartFieldRuntime(dom);
  for (const script of dom.window.document.querySelectorAll("script")) {
    if (script.textContent && script.textContent.trim()) {
      dom.window.eval(script.textContent);
    }
  }
  // The script's own `ready` post rode the bridge above, so `onReady` is already
  // running; wait for its hydrate to land.
  await settle();
  return {
    panel,
    doc: dom.window.document,
    win: dom.window as unknown as Window,
    posted,
  };
}

function box(doc: Document): HTMLElement {
  return doc.getElementById("codexHooks") as HTMLElement;
}

/** Finish Setup — the control the gate holds. */
function finalize(doc: Document): HTMLButtonElement {
  return doc.getElementById("submit2") as HTMLButtonElement;
}

/** Initialize Project — Step 1's proceed, which the gate no longer touches. */
function stepOneProceed(doc: Document): HTMLButtonElement {
  return doc.getElementById("submit1") as HTMLButtonElement;
}

function header(doc: Document): string | null {
  const el = box(doc).querySelector(".hooks-header");
  return el ? el.textContent : null;
}

function actionLabels(doc: Document): string[] {
  return [...box(doc).querySelectorAll("[data-hooks-act]")].map((b) => b.textContent!);
}

function action(doc: Document, act: string): HTMLButtonElement {
  return box(doc).querySelector(`[data-hooks-act="${act}"]`) as HTMLButtonElement;
}

function onStepTwo(doc: Document): boolean {
  return doc.getElementById("step2")!.classList.contains("active");
}

/** Walk Step 1 → Step 2 the way the wizard runs: pick the provider, then hit
 *  Initialize Project and let the host's `step2_open` land. */
async function initializeWith(doc: Document, provider: string): Promise<void> {
  (doc.getElementById("provider") as HTMLSelectElement).value = provider;
  stepOneProceed(doc).click();
  await settle();
}

// ---- the pure reader ---------------------------------------------------------

test("the wizard-state reader takes the hook block and reads its absence as null", () => {
  assert.deepEqual(
    codexHooksFromWizardState(wizardState(hooks({ approved: 1, total: 4 }))),
    { registered: true, approved: 1, total: 4, verdict: "trusted", sequential_active: false },
  );
  assert.equal(codexHooksFromWizardState(wizardState()), null, "a non-codex provider serves none");
  assert.equal(codexHooksFromWizardState(undefined), null);
});

test("the wizard-state reader floors a malformed count so the gate cannot open on it", () => {
  const malformed = codexHooksFromWizardState({
    wizard_active: true,
    codex_hooks: {
      registered: true,
      approved: "nonsense",
      total: null,
      verdict: "sideways",
      sequential_active: 0,
    },
  } as unknown as WizardStatePayload)!;

  assert.deepEqual(malformed, {
    registered: true,
    approved: 0,
    total: 0,
    verdict: "unknown",
    sequential_active: false,
  });
});

// ---- shared host-state Step-2 adapter ---------------------------------------

const CAPABILITY_REPORT = {
  capability_id: "git",
  display_name: "Git",
  enabled: true,
  available: true,
  description: "Track project history.",
};

test("Step 1 invalidates and schedules reinitialization even with current applicability", async (t) => {
  const order: string[] = [];
  const host = hostState({ current: true, capabilities: [CAPABILITY_REPORT] });
  const deps = hostDependencies(
    () => host,
    async () => { order.push("ensure"); },
    () => { order.push("invalidate"); },
    () => { order.push("schedule"); },
  );
  const { doc } = await mountWizard(
    t,
    baseClient({
      initializeProject: async () => {
        order.push("initialize");
        return { ok: true };
      },
    }),
    undefined,
    {
      hostDependencies: deps,
      onInitialized: async () => { order.push("onInitialized"); },
    },
  );

  await initializeWith(doc, "codex");

  assert.deepEqual(order, ["initialize", "invalidate", "onInitialized", "schedule"]);
});

test("a failed Step-1 initialization does not dirty or schedule host state", async (t) => {
  let invalidations = 0;
  let schedules = 0;
  const { doc } = await mountWizard(
    t,
    baseClient({ initializeProject: async () => { throw new Error("init failed"); } }),
    undefined,
    {
      hostDependencies: hostDependencies(
        () => hostState({ current: true }),
        async () => undefined,
        () => { invalidations += 1; },
        () => { schedules += 1; },
      ),
    },
  );

  await initializeWith(doc, "codex");

  assert.equal(invalidations, 0);
  assert.equal(schedules, 0);
});

test("Step 2 reads capability rows only from shared host state", async (t) => {
  let directCapabilityCalls = 0;
  const host = hostState({ current: true, capabilities: [CAPABILITY_REPORT] });
  const { doc } = await mountWizard(
    t,
    baseClient({
      capabilities: async () => {
        directCapabilityCalls += 1;
        throw new Error("Wizard must not call this route");
      },
    }),
    2,
    { hostDependencies: hostDependencies(() => host) },
  );

  assert.equal(directCapabilityCalls, 0);
  assert.equal((doc.getElementById("cap_git") as HTMLInputElement).checked, true);
});

test("an unresolved host probe does not block fast Step-2 entities or fields", async (t) => {
  const pending = deferred<void>();
  const host = hostState({ loading: true });
  const { doc } = await mountWizard(
    t,
    baseClient({
      getSettingsResolved: async () => ({
        effective: { research_question: "Does the model converge?", conventions: ["c = 1"] },
      }),
      listTargets: async () => [{ id: "target-1", label: "Fast target", type: "other", state: "draft" }],
    }),
    2,
    { hostDependencies: hostDependencies(() => host, async () => pending.promise) },
  );

  assert.equal(onStepTwo(doc), true, "the fast Step-2 hydrate reached the view");
  assert.match(doc.getElementById("targetBoard")!.textContent ?? "", /Fast target/);
  assert.equal(doc.getElementById("capStatus")!.textContent, "Checking capability availability…");
});

test("fast enabled settings preserve host rows, and a refresh leaves them usable", async (t) => {
  let host: ExtensionSnapshot["host"] = hostState({
    current: true,
    capabilities: [CAPABILITY_REPORT],
  });
  const client = baseClient({
    getSettingsResolved: async () => ({ effective: { capabilities: { git: { enabled: false } } } }),
  });
  const { panel, doc } = await mountWizard(
    t,
    client,
    2,
    { hostDependencies: hostDependencies(() => host) },
  );

  assert.ok(doc.getElementById("cap_git"), "the shared host row is rendered");
  await panel.onProjectFieldsChanged();
  const afterFast = doc.getElementById("cap_git") as HTMLInputElement;
  assert.equal(afterFast.checked, false, "resolved settings own the persisted toggle value");

  host = hostState({ loading: true, stale: true });
  panel.publishHostState(host);
  const retained = doc.getElementById("cap_git") as HTMLInputElement;
  assert.ok(retained, "a host-loading event without rows does not erase prior rows");
  assert.equal(retained.disabled, false, "a refresh in flight does not take the control away");
  assert.equal(
    doc.getElementById("capStatus")!.textContent,
    "Refreshing capability availability…",
  );

  host = hostState({ disconnected: true });
  panel.publishHostState(host);
  assert.equal(doc.getElementById("cap_git"), null, "confirmed disconnect clears prior-generation rows");
  assert.match(doc.getElementById("capStatus")!.textContent ?? "", /disconnected/);
});

test("a non-stale non-current host transition clears rows from the prior generation", async (t) => {
  let host = hostState({ current: true, capabilities: [CAPABILITY_REPORT] });
  const { panel, doc } = await mountWizard(
    t,
    baseClient(),
    2,
    { hostDependencies: hostDependencies(() => host) },
  );
  assert.ok(doc.getElementById("cap_git"));

  host = hostState({
    connectionGeneration: "next-connection",
    loading: true,
    current: false,
    stale: false,
  });
  panel.publishHostState(host);

  assert.equal(doc.getElementById("cap_git"), null);
});

test("a successful capability toggle invalidates before its fast refresh", async (t) => {
  const order: string[] = [];
  const host = hostState({ current: true, capabilities: [CAPABILITY_REPORT] });
  const { doc } = await mountWizard(
    t,
    baseClient({
      patchSetting: async () => { order.push("patch"); },
      getSettingsResolved: async () => {
        order.push("settings");
        return { effective: { capabilities: { git: { enabled: false } } } };
      },
    }),
    2,
    {
      hostDependencies: hostDependencies(
        () => host,
        async () => { order.push("ensure"); },
        () => { order.push("invalidate"); },
        () => { order.push("schedule"); },
      ),
    },
  );
  order.length = 0;

  const box = doc.getElementById("cap_git") as HTMLInputElement;
  box.checked = false;
  box.dispatchEvent(new doc.defaultView!.Event("change"));
  await settle();

  assert.deepEqual(order, ["patch", "invalidate", "settings", "schedule"]);
  assert.ok(order.indexOf("settings") > order.indexOf("invalidate"));
});

test("a capability write schedules replacement work after the panel closes", async (t) => {
  const write = deferred<void>();
  let invalidations = 0;
  let schedules = 0;
  const host = hostState({ current: true, capabilities: [CAPABILITY_REPORT] });
  const { panel } = await mountWizard(
    t,
    baseClient({
      patchSetting: async () => write.promise,
    }),
    2,
    {
      hostDependencies: hostDependencies(
        () => host,
        async () => undefined,
        () => { invalidations += 1; },
        () => { schedules += 1; },
      ),
    },
  );

  const mutation = (panel as unknown as {
    handleMessage(message: unknown): Promise<void>;
  }).handleMessage({ type: "set-capability", capabilityId: "git", enabled: false });
  await new Promise((resolve) => setImmediate(resolve));
  recorded.webviewPanels.at(-1)!.dispose();
  write.resolve();
  await mutation;
  await settle();

  assert.equal(invalidations, 1, "the confirmed write dirties the shared result once");
  assert.equal(schedules, 1, "replacement work is still scheduled without an open panel or SSE");
});

test("a stale host state does not hold a capability toggle", async (t) => {
  const paths: string[] = [];
  const host = hostState({
    loading: true,
    stale: true,
    capabilities: [CAPABILITY_REPORT],
  });
  const { panel } = await mountWizard(
    t,
    baseClient({ patchSetting: async (path: string) => { paths.push(path); } }),
    2,
    { hostDependencies: hostDependencies(() => host) },
  );

  await (panel as unknown as { handleMessage(message: unknown): Promise<void> }).handleMessage({
    type: "set-capability",
    capabilityId: "git",
    enabled: false,
  });

  assert.deepEqual(paths, ["capabilities.git.enabled"]);
});

test("a toggle carrying no capability still writes nothing", async (t) => {
  // The one thing the host can decide on its own: a message with no row behind
  // it names no config path, so there is nothing to write.
  let patches = 0;
  const { panel } = await mountWizard(
    t,
    baseClient({ patchSetting: async () => { patches += 1; } }),
    2,
    { hostDependencies: hostDependencies(() => hostState({ current: true })) },
  );

  await (panel as unknown as { handleMessage(message: unknown): Promise<void> }).handleMessage({
    type: "set-capability",
    capabilityId: "",
    enabled: true,
  });

  assert.equal(patches, 0);
});

test("a late host result after disposal is not published", async (t) => {
  const pending = deferred<void>();
  let host = hostState({ loading: true });
  await mountWizard(
    t,
    baseClient(),
    2,
    { hostDependencies: hostDependencies(() => host, async () => pending.promise) },
  );
  const view = recorded.webviewPanels.at(-1)!;
  view.dispose();
  const postCount = recorded.posted.length;

  host = hostState({ current: true, capabilities: [CAPABILITY_REPORT] });
  pending.resolve();
  await settle();

  assert.equal(
    recorded.posted.slice(postCount).filter((message: any) => String(message.type).startsWith("host-")).length,
    0,
  );
});

test("a late Step-2 hook check cannot publish after Back and a fresh Step 2", async (t) => {
  const olderRead = deferred<WizardStatePayload>();
  let hookReads = 0;
  const { doc } = await mountWizard(
    t,
    baseClient({
      getWizardState: async () => {
        hookReads += 1;
        return hookReads === 1
          ? olderRead.promise
          : wizardState(hooks({ approved: 3, total: 3 }));
      },
    }),
  );

  await initializeWith(doc, "codex");
  assert.equal(box(doc).textContent, "checking codex hook settings");

  (doc.getElementById("back2") as HTMLButtonElement).click();
  await settle();
  await initializeWith(doc, "codex");
  assert.equal(box(doc).textContent, "✓ Hooks approved.");

  olderRead.resolve(wizardState(hooks({ approved: 1, total: 3, verdict: "untrusted" })));
  await settle();
  assert.equal(box(doc).textContent, "✓ Hooks approved.", "the old view's result is suppressed");
});

test("an old Step-2 entity refresh cannot repaint a fresh Step 2 after Back", async (t) => {
  const olderEntities = deferred<Array<Record<string, unknown>>>();
  let targetReads = 0;
  const { panel, doc } = await mountWizard(
    t,
    baseClient({
      listTargets: async () => {
        targetReads += 1;
        if (targetReads === 2) {
          return olderEntities.promise as any;
        }
        return targetReads >= 3
          ? [{ id: "fresh", label: "Fresh target", type: "other", state: "draft" }]
          : [];
      },
    }),
    2,
  );

  const oldRefresh = panel.onEntitiesChanged();
  await new Promise((resolve) => setImmediate(resolve));
  (doc.getElementById("back2") as HTMLButtonElement).click();
  await settle();
  await initializeWith(doc, "codex");
  assert.match(doc.getElementById("targetBoard")!.textContent ?? "", /Fresh target/);

  olderEntities.resolve([{ id: "old", label: "Old target", type: "other", state: "draft" }]);
  await oldRefresh;
  await settle();
  const board = doc.getElementById("targetBoard")!.textContent ?? "";
  assert.match(board, /Fresh target/);
  assert.doesNotMatch(board, /Old target/);
});

test("newer same-view settings reads win when their promises resolve in reverse", async (t) => {
  const oldRead = deferred<Record<string, unknown>>();
  const newRead = deferred<Record<string, unknown>>();
  let reads = 0;
  const { panel } = await mountWizard(
    t,
    baseClient({
      getSettingsResolved: async () => {
        reads += 1;
        if (reads === 2) return oldRead.promise;
        if (reads === 3) return newRead.promise;
        return { effective: {} };
      },
    }),
    2,
  );
  const before = recorded.posted.length;

  const oldRefresh = panel.onProjectFieldsChanged();
  await new Promise((resolve) => setImmediate(resolve));
  const newRefresh = panel.onProjectFieldsChanged();
  await new Promise((resolve) => setImmediate(resolve));
  newRead.resolve({ effective: { research_question: "new question" } });
  await newRefresh;
  oldRead.resolve({ effective: { research_question: "old question" } });
  await oldRefresh;
  await settle();

  const fields = recorded.posted.slice(before).filter((message: any) => message.type === "project_fields");
  assert.deepEqual(fields.map((message: any) => message.projectFields), [{ research_question: "new question" }]);
});

test("newer same-view entity reads win when their promises resolve in reverse", async (t) => {
  const oldRead = deferred<Array<Record<string, unknown>>>();
  const newRead = deferred<Array<Record<string, unknown>>>();
  let reads = 0;
  const { panel } = await mountWizard(
    t,
    baseClient({
      listTargets: async () => {
        reads += 1;
        if (reads === 2) return oldRead.promise as any;
        if (reads === 3) return newRead.promise as any;
        return [];
      },
    }),
    2,
  );
  const before = recorded.posted.length;

  const oldRefresh = panel.onEntitiesChanged();
  await new Promise((resolve) => setImmediate(resolve));
  const newRefresh = panel.onEntitiesChanged();
  await new Promise((resolve) => setImmediate(resolve));
  newRead.resolve([{ id: "new", label: "New target", type: "other", state: "draft" }]);
  await newRefresh;
  oldRead.resolve([{ id: "old", label: "Old target", type: "other", state: "draft" }]);
  await oldRefresh;
  await settle();

  const entities = recorded.posted.slice(before).filter((message: any) => message.type === "entities") as Array<any>;
  assert.equal(entities.length, 1);
  assert.deepEqual(entities[0].entities.targets.map((target: any) => target.id), ["new"]);
});

test("newer same-view hook checks win when their promises resolve in reverse", async (t) => {
  const oldRead = deferred<WizardStatePayload>();
  const newRead = deferred<WizardStatePayload>();
  let reads = 0;
  const { panel } = await mountWizard(
    t,
    baseClient({
      getWizardState: async () => {
        reads += 1;
        if (reads === 1) return oldRead.promise;
        return newRead.promise;
      },
    }),
    2,
  );
  const before = recorded.posted.length;

  const oldCheck = (panel as unknown as {
    handleMessage(message: unknown): Promise<void>;
  }).handleMessage({ type: "codex-hooks-check" });
  await new Promise((resolve) => setImmediate(resolve));
  const newCheck = (panel as unknown as {
    handleMessage(message: unknown): Promise<void>;
  }).handleMessage({ type: "codex-hooks-check" });
  await new Promise((resolve) => setImmediate(resolve));
  newRead.resolve(wizardState(hooks({ approved: 3, total: 3 })));
  await newCheck;
  oldRead.resolve(wizardState(hooks({ approved: 1, total: 3, verdict: "untrusted" })));
  await oldCheck;
  await settle();

  const hookPosts = recorded.posted.slice(before).filter((message: any) => message.type === "codex_hooks") as Array<any>;
  assert.equal(hookPosts.length, 1);
  assert.deepEqual(hookPosts[0].hooks, hooks({ approved: 3, total: 3 }));
});

test("a held aggregate hydrate cannot republish an older settings surface", async (t) => {
  const heldEntities = deferred<Array<Record<string, unknown>>>();
  let settingsReads = 0;
  const { panel } = await mountWizard(
    t,
    baseClient({
      listTargets: async () => heldEntities.promise as any,
      getSettingsResolved: async () => {
        settingsReads += 1;
        return settingsReads === 1
          ? { effective: { provider: "claude", research_question: "old question" } }
          : { effective: { research_question: "new question" } };
      },
    }),
    2,
  );
  const before = recorded.posted.length;

  await panel.onProjectFieldsChanged();
  heldEntities.resolve([{ id: "fresh", label: "Fresh target", type: "other", state: "draft" }]);
  await settle();

  const messages = recorded.posted.slice(before) as Array<any>;
  const hydrate = messages.find((message) => message.type === "hydrate");
  assert.deepEqual(
    messages.filter((message) => message.type === "project_fields").map((message) => message.projectFields),
    [{ research_question: "new question" }],
  );
  assert.equal(Object.hasOwn(hydrate, "projectFields"), false);
  assert.equal(hydrate.wizardCommand, "openphysics-wizard", "a stale aggregate settings read cannot mutate draft provider");
});

test("a held Step-2 aggregate cannot republish an older settings surface", async (t) => {
  const heldEntities = deferred<Array<Record<string, unknown>>>();
  let settingsReads = 0;
  const { panel, doc } = await mountWizard(
    t,
    baseClient({
      listTargets: async () => heldEntities.promise as any,
      getSettingsResolved: async () => {
        settingsReads += 1;
        if (settingsReads === 1) return { effective: {} }; // Step-1 consent
        return settingsReads === 2
          ? { effective: { research_question: "old question" } }
          : { effective: { research_question: "new question" } };
      },
    }),
  );

  await initializeWith(doc, "codex");
  const before = recorded.posted.length;
  await panel.onProjectFieldsChanged();
  heldEntities.resolve([{ id: "fresh", label: "Fresh target", type: "other", state: "draft" }]);
  await settle();

  const messages = recorded.posted.slice(before) as Array<any>;
  const step2Open = messages.find((message) => message.type === "step2_open");
  assert.deepEqual(
    messages.filter((message) => message.type === "project_fields").map((message) => message.projectFields),
    [{ research_question: "new question" }],
  );
  assert.equal(Object.hasOwn(step2Open, "projectFields"), false);
});

test("a successful Step-2 commit invalidates before completion and schedules afterward", async (t) => {
  const order: string[] = [];
  const { panel } = await mountWizard(
    t,
    baseClient({
      commitWizardStep2: async () => { order.push("commit"); return { ok: true }; },
    }),
    2,
    {
      hostDependencies: hostDependencies(
        () => hostState({ current: true }),
        async () => undefined,
        () => { order.push("invalidate"); },
        () => { order.push("schedule"); },
      ),
      onCompleted: async () => { order.push("completed"); },
    },
  );
  order.length = 0;

  await (panel as unknown as { handleMessage(message: unknown): Promise<void> }).handleMessage({
    type: "submit_step2",
  });

  assert.deepEqual(order, ["commit", "invalidate", "completed", "schedule"]);
});

test("Finish Setup draws its own pending initialization progress", async (t) => {
  const held = deferred<{ ok: boolean }>();
  let requestId: string | undefined;
  const { panel, doc } = await mountWizard(t, baseClient({
    commitWizardStep2: ({ client_request_id }: { client_request_id?: string }) => {
      requestId = client_request_id;
      return held.promise;
    },
    initializeProgress: async () => ({
      active: true, stage: "provider_setup", client_request_id: requestId,
    }),
  }), 2, { initPollIntervalMs: 1 });

  const submit = (panel as unknown as {
    handleMessage(message: unknown): Promise<void>;
  }).handleMessage({ type: "submit_step2" });
  try {
    await settleInit(10);
    assert.ok(requestId);
    assert.match(doc.querySelector("#status2")?.textContent ?? "", /^Wiring OpenPhysics into /);
  } finally {
    held.resolve({ ok: true });
    await submit;
  }
});

test("Finish Setup reads its completed outcome after losing the response", async (t) => {
  let requestId: string | undefined;
  let completed = false;
  const { panel } = await mountWizard(t, baseClient({
    commitWizardStep2: async ({ client_request_id }: { client_request_id?: string }) => {
      requestId = client_request_id;
      throw new Error("connection reset");
    },
    initializeProgress: async () => ({
      active: false, outcome: { ok: true }, client_request_id: requestId,
    }),
  }), 2, {
    initPollIntervalMs: 1,
    onCompleted: async () => { completed = true; },
  });

  await (panel as unknown as {
    handleMessage(message: unknown): Promise<void>;
  }).handleMessage({ type: "submit_step2" });

  assert.ok(completed);
});

test("a closed Step-2 commit still schedules its confirmed host replacement", async (t) => {
  const completed = deferred<void>();
  const order: string[] = [];
  const { panel } = await mountWizard(
    t,
    baseClient({
      commitWizardStep2: async () => { order.push("commit"); return { ok: true }; },
    }),
    2,
    {
      hostDependencies: hostDependencies(
        () => hostState({ current: true }),
        async () => undefined,
        () => { order.push("invalidate"); },
        () => { order.push("schedule"); },
      ),
      onCompleted: async () => {
        order.push("completed");
        await completed.promise;
      },
    },
  );
  order.length = 0;

  const submit = (panel as unknown as {
    handleMessage(message: unknown): Promise<void>;
  }).handleMessage({ type: "submit_step2" });
  await new Promise((resolve) => setImmediate(resolve));
  recorded.webviewPanels.at(-1)!.dispose();
  completed.resolve();
  await submit;

  assert.deepEqual(order, ["commit", "invalidate", "completed", "schedule"]);
});

test("failed Wizard commits do not dirty or schedule host state", async (t) => {
  let invalidations = 0;
  let schedules = 0;
  const { panel } = await mountWizard(
    t,
    baseClient({ commitWizardStep2: async () => ({ ok: false, errors: [] }) }),
    2,
    {
      hostDependencies: hostDependencies(
        () => hostState({ current: true }),
        async () => undefined,
        () => { invalidations += 1; },
        () => { schedules += 1; },
      ),
    },
  );

  await (panel as unknown as { handleMessage(message: unknown): Promise<void> }).handleMessage({
    type: "submit_step2",
  });

  assert.equal(invalidations, 0);
  assert.equal(schedules, 0);
});

test("capability enabled extraction ignores malformed fast values", () => {
  assert.deepEqual(
    capabilityEnabledFromSettings({
      effective: { capabilities: { git: { enabled: false }, legacy: true, broken: { enabled: "yes" } } },
    }),
    { git: false, legacy: true },
  );
});

// ---- where the gate does and does not stand ---------------------------------

test("Step 1 never carries the box, and Initialize Project is never gated on it", async (t) => {
  const { doc } = await mountWizard(
    t,
    baseClient({
      getWizardState: servingStates(wizardState(hooks({ registered: false, approved: 0, total: 0 }))),
    }),
  );

  // Step 1, before anything: the box belongs to Step 2 and starts out of the page.
  assert.equal(doc.getElementById("step1")!.classList.contains("active"), true);
  assert.equal(box(doc).closest("#step2")?.id, "step2", "the box is anchored inside Step 2");
  assert.equal(box(doc).hidden, true);
  assert.equal(stepOneProceed(doc).disabled, false);

  await initializeWith(doc, "codex");

  // Landed on the unregistered branch — and Step 1's proceed is still untouched.
  assert.equal(onStepTwo(doc), true);
  assert.equal(header(doc), "hooks need to be registered");
  assert.equal(finalize(doc).disabled, true, "Finish Setup is what the gate holds");
  assert.equal(stepOneProceed(doc).disabled, false, "Initialize Project stays ungated");
});

test("the box stands at the head of Step 2, above the project form", async (t) => {
  const { doc } = await mountWizard(
    t,
    baseClient({ getWizardState: servingStates(wizardState(hooks({ approved: 1, total: 3 }))) }),
  );
  await initializeWith(doc, "codex");

  const step2 = doc.getElementById("step2")!;
  assert.equal(step2.firstElementChild!.id, "codexHooks", "it is the first thing on the page");
  const research = step2.querySelector('[data-field="research_question"]')!;
  const FOLLOWING = doc.defaultView!.Node.DOCUMENT_POSITION_FOLLOWING;
  assert.equal(
    box(doc).compareDocumentPosition(research) & FOLLOWING,
    FOLLOWING,
    "the research-question field comes after it",
  );
});

test("a non-codex provider shows no box and leaves Finish Setup live", async (t) => {
  const { doc, posted } = await mountWizard(
    t,
    baseClient({
      // A claude_code project serves no hook block at all.
      getWizardState: servingStates(wizardState()),
    }),
  );

  await initializeWith(doc, "claude_code");

  assert.equal(onStepTwo(doc), true);
  assert.equal(box(doc).hidden, true, "the box stays out of the flow");
  assert.equal(box(doc).innerHTML, "");
  assert.equal(finalize(doc).disabled, false, "nothing to gate on");
  assert.deepEqual(
    posted.filter((m) => String(m.type).startsWith("codex-hooks")),
    [],
    "no daemon read is made for a provider that has no hooks",
  );
});

test("a project whose committed provider is not codex withdraws the gate", async (t) => {
  // The dropdown said codex but the daemon serves no block: the daemon wins.
  const { doc } = await mountWizard(t, baseClient({ getWizardState: servingStates(wizardState()) }));

  await initializeWith(doc, "codex");

  assert.equal(box(doc).hidden, true);
  assert.equal(finalize(doc).disabled, false);
});

// ---- checking ----------------------------------------------------------------

test("arriving on Step 2 shows a spinner and the checking line while the read is out", async (t) => {
  const { doc, posted } = await mountWizard(
    t,
    baseClient({
      // Never settles: the box is caught mid-check.
      getWizardState: () => new Promise<WizardStatePayload>(() => undefined),
    }),
  );

  await initializeWith(doc, "codex");

  assert.equal(box(doc).hidden, false);
  assert.equal(box(doc).textContent, "checking codex hook settings");
  assert.equal(box(doc).querySelectorAll(".spinner").length, 1, "the panel spinner is reused");
  assert.ok(
    box(doc).querySelector(".info"),
    "the checking line carries the muted style the panels use",
  );
  assert.equal(finalize(doc).disabled, true, "an unresolved gate holds Finish Setup");
  assert.equal(
    posted.filter((m) => m.type === "codex-hooks-check").length,
    1,
    "arriving on Step 2 asks the host once",
  );
});

// ---- resolved states ---------------------------------------------------------

test("all hooks approved resolves to the faded check line and frees Finish Setup", async (t) => {
  const { doc } = await mountWizard(
    t,
    baseClient({ getWizardState: servingStates(wizardState(hooks({ approved: 3, total: 3 }))) }),
  );

  await initializeWith(doc, "codex");

  assert.equal(box(doc).hidden, false);
  assert.equal(box(doc).textContent, "✓ Hooks approved.");
  assert.ok(box(doc).querySelector(".info"), "the resolved line is faded, not red");
  assert.equal(box(doc).querySelector(".errors"), null);
  assert.equal(actionLabels(doc).length, 0, "a resolved gate offers nothing to click");
  assert.equal(finalize(doc).disabled, false);
});

test("a re-open onto Step 2 with sequential mode already on resolves without a click", async (t) => {
  const { doc } = await mountWizard(
    t,
    baseClient({
      // The Step-2 reopen reads the committed provider back out of config.
      getSettingsResolved: async () => ({ effective: { provider: "codex" } }),
      getWizardState: servingStates(
        wizardState(hooks({ registered: false, approved: 0, total: 3, sequential_active: true })),
      ),
    }),
    2,
  );

  assert.equal(onStepTwo(doc), true);
  assert.equal(box(doc).textContent, "Sequential mode active.");
  assert.ok(box(doc).querySelector(".info"), "sequential mode reads as resolved, not as a fault");
  assert.equal(finalize(doc).disabled, false);
});

// ---- unresolved: registered but unapproved ----------------------------------

test("registered-but-unapproved hooks give the red text, the count, and both actions", async (t) => {
  const { doc } = await mountWizard(
    t,
    baseClient({
      getWizardState: servingStates(
        wizardState(hooks({ registered: true, approved: 2, total: 3, verdict: "untrusted" })),
      ),
    }),
  );

  await initializeWith(doc, "codex");

  assert.equal(box(doc).querySelector(".hooks-text")!.textContent, HOOKS_REGISTERED_TEXT);
  assert.equal(header(doc), "2 of 3 required hooks approved");
  assert.deepEqual(actionLabels(doc), ["Check hooks now", "Use sequential mode"]);
  assert.equal(finalize(doc).disabled, true, "a partial approval does not open the gate");
});

// ---- unresolved: not registered ---------------------------------------------

test("unregistered hooks give the two-step red text and the register action", async (t) => {
  const { doc } = await mountWizard(
    t,
    baseClient({
      getWizardState: servingStates(wizardState(hooks({ registered: false, approved: 0, total: 0 }))),
    }),
  );

  await initializeWith(doc, "codex");

  assert.equal(box(doc).querySelector(".hooks-text")!.textContent, HOOKS_UNREGISTERED_TEXT);
  assert.equal(header(doc), "hooks need to be registered");
  assert.deepEqual(actionLabels(doc), ["Register hooks", "Use sequential mode"]);
  assert.equal(finalize(doc).disabled, true);
});

test("a hook read the daemon refuses lands on the register branch, not a dead end", async (t) => {
  const { doc } = await mountWizard(
    t,
    baseClient({ getWizardState: servingStates(new Error("engine is not connected")) }),
  );

  await initializeWith(doc, "codex");

  assert.equal(header(doc), "hooks need to be registered");
  assert.equal(box(doc).querySelector(".hooks-fail")!.textContent, "engine is not connected");
  assert.ok(action(doc, "sequential"), "the way out stays on the board");
});

test("a 409 from a project that vanished withdraws the gate rather than locking Step 2", async (t) => {
  // Unreachable in the real flow — Step 2 only exists after init — but the
  // backstop must not strand Finish Setup if the project goes away underneath.
  const { doc } = await mountWizard(
    t,
    baseClient({
      getWizardState: async () => {
        throw new BackendHttpError(409, "OpenPhysics project not initialized");
      },
    }),
  );

  await initializeWith(doc, "codex");

  assert.equal(box(doc).hidden, true, "no box while there is nothing it can act on");
  assert.equal(finalize(doc).disabled, false, "Finish Setup stays reachable");
});


// ---- Check hooks now ---------------------------------------------------------

test("Check hooks now refreshes the count, then flips to approved when the counts meet", async (t) => {
  const { doc } = await mountWizard(
    t,
    baseClient({
      getWizardState: servingStates(
        wizardState(hooks({ approved: 1, total: 3 })),
        wizardState(hooks({ approved: 2, total: 3 })),
        wizardState(hooks({ approved: 3, total: 3 })),
      ),
    }),
  );

  await initializeWith(doc, "codex");
  assert.equal(header(doc), "1 of 3 required hooks approved");

  action(doc, "check").click();
  await settle();
  assert.equal(header(doc), "2 of 3 required hooks approved", "the count moved with the daemon");
  assert.deepEqual(actionLabels(doc), ["Check hooks now", "Use sequential mode"]);
  assert.equal(finalize(doc).disabled, true);

  action(doc, "check").click();
  await settle();
  assert.equal(box(doc).textContent, "✓ Hooks approved.");
  assert.equal(finalize(doc).disabled, false, "the gate opens on the last approval");
});

test("the acted button locks while its read is out, and Use sequential mode does not", async (t) => {
  let served = false;
  const { doc, posted } = await mountWizard(
    t,
    baseClient({
      getWizardState: async (): Promise<WizardStatePayload> => {
        if (served) {
          // Second call onward: hang, so the click is caught in flight.
          return new Promise<WizardStatePayload>(() => undefined);
        }
        served = true;
        return wizardState(hooks({ approved: 1, total: 3 }));
      },
    }),
  );

  await initializeWith(doc, "codex");
  action(doc, "check").click();
  await settle();

  assert.equal(action(doc, "check").disabled, true, "the acted button is out of play");
  assert.equal(action(doc, "sequential").disabled, false, "the escape hatch stays clickable");
  action(doc, "check").click();
  await settle();
  assert.equal(
    posted.filter((m) => m.type === "codex-hooks-check").length,
    2,
    "the Step-2 arrival and the first click; the double-click is swallowed",
  );
});

// ---- back and return ---------------------------------------------------------

test("going Back and returning to Step 2 re-reads the hooks as they now stand", async (t) => {
  const { doc, posted } = await mountWizard(
    t,
    baseClient({
      getWizardState: servingStates(
        wizardState(hooks({ approved: 1, total: 3 })),
        // The user approved the rest in Codex while away from the wizard.
        wizardState(hooks({ approved: 3, total: 3 })),
      ),
    }),
  );

  await initializeWith(doc, "codex");
  assert.equal(header(doc), "1 of 3 required hooks approved");
  assert.equal(finalize(doc).disabled, true);

  (doc.getElementById("back2") as HTMLButtonElement).click();
  await settle();
  assert.equal(doc.getElementById("step1")!.classList.contains("active"), true, "back on Step 1");

  await initializeWith(doc, "codex");

  assert.equal(box(doc).textContent, "✓ Hooks approved.", "the return re-read, not the stale DOM");
  assert.equal(finalize(doc).disabled, false);
  assert.equal(
    posted.filter((m) => m.type === "codex-hooks-check").length,
    2,
    "one read per arrival on Step 2",
  );
});

// ---- Register hooks ----------------------------------------------------------

test("Register hooks runs the setup action and lands on the approval branch at 0 of N", async (t) => {
  const setupCalls: string[] = [];
  const order: string[] = [];
  let hookReads = 0;
  const { doc } = await mountWizard(
    t,
    baseClient({
      runProviderSetupAction: async (actionId: string) => {
        setupCalls.push(actionId);
        order.push("setup");
        return {};
      },
      getWizardState: async () => {
        hookReads += 1;
        order.push("hooks");
        return hookReads === 1
          ? wizardState(hooks({ registered: false, approved: 0, total: 0 }))
          // What the real daemon serves once the action has registered the handlers.
          : wizardState(hooks({ registered: true, approved: 0, total: 6, verdict: "unknown" }));
      },
    }),
    undefined,
    {
      hostDependencies: hostDependencies(
        () => hostState(),
        async () => undefined,
        () => { order.push("invalidate"); },
        () => { order.push("schedule"); },
      ),
    },
  );

  await initializeWith(doc, "codex");
  assert.equal(header(doc), "hooks need to be registered");
  order.length = 0;

  action(doc, "register").click();
  await settle();

  assert.deepEqual(
    setupCalls,
    ["codex.fix_mcp_routing"],
    "the existing Codex setup action does the write",
  );
  assert.deepEqual(order, ["setup", "invalidate", "hooks", "schedule"]);
  assert.equal(box(doc).querySelector(".hooks-text")!.textContent, HOOKS_REGISTERED_TEXT);
  assert.equal(header(doc), "0 of 6 required hooks approved");
  assert.deepEqual(actionLabels(doc), ["Check hooks now", "Use sequential mode"]);
  assert.equal(finalize(doc).disabled, true, "registering is not approving");
});

test("a register the daemon refuses shows the reason, escaped, and holds the branch", async (t) => {
  const refusal = 'Cannot merge <config.toml> & "hooks" already set';
  const { doc } = await mountWizard(
    t,
    baseClient({
      runProviderSetupAction: async () => {
        throw new Error(refusal);
      },
      getWizardState: servingStates(wizardState(hooks({ registered: false, approved: 0, total: 0 }))),
    }),
  );

  await initializeWith(doc, "codex");
  action(doc, "register").click();
  await settle();

  const failure = box(doc).querySelector(".hooks-fail")!;
  assert.equal(failure.textContent, refusal, "the daemon's words read back exactly");
  assert.equal(failure.querySelectorAll("*").length, 0, "the angle brackets never became markup");
  assert.equal(header(doc), "hooks need to be registered", "the flow stays where it was");
  assert.ok(action(doc, "register"), "and the action is live again for a retry");
  assert.equal(finalize(doc).disabled, true);
});

// ---- Use sequential mode -----------------------------------------------------

test("accepting the sequential-mode confirm patches serial dispatch and resolves the gate", async (t) => {
  const patches: Array<[string, unknown, string]> = [];
  const order: string[] = [];
  let hookReads = 0;
  const { doc } = await mountWizard(
    t,
    baseClient({
      patchSetting: async (path: string, value: unknown, scope: string) => {
        patches.push([path, value, scope]);
        order.push("patch");
        return {};
      },
      getWizardState: async () => {
        hookReads += 1;
        order.push("hooks");
        return hookReads === 1
          ? wizardState(hooks({ registered: true, approved: 1, total: 3 }))
          : wizardState(hooks({ registered: true, approved: 1, total: 3, sequential_active: true }));
      },
    }),
    undefined,
    {
      hostDependencies: hostDependencies(
        () => hostState(),
        async () => undefined,
        () => { order.push("invalidate"); },
        () => { order.push("schedule"); },
      ),
    },
  );

  await initializeWith(doc, "codex");
  order.length = 0;
  // Queued after the mount: `mountWizard` resets the double.
  responses.showWarningMessage.push("Use sequential mode");
  action(doc, "sequential").click();
  await settle();

  const [prompt, options] = recorded.showWarningMessage.at(-1) as [string, { modal: boolean }];
  assert.equal(
    prompt,
    "Are you sure you want to use sequential mode? Some OpenPhysics features will not function in this mode.",
  );
  assert.equal(options.modal, true, "the confirm is the host-side modal, not a corner toast");
  assert.deepEqual(patches, [["integration.serial_dispatch", true, "project"]]);
  assert.deepEqual(order, ["patch", "invalidate", "hooks", "schedule"]);
  assert.equal(box(doc).textContent, "Sequential mode active.");
  assert.ok(box(doc).querySelector(".info"));
  assert.equal(finalize(doc).disabled, false);
});

test("declining the sequential-mode confirm writes nothing and leaves the branch standing", async (t) => {
  const patches: string[] = [];
  const { doc } = await mountWizard(
    t,
    baseClient({
      patchSetting: async (path: string) => {
        patches.push(path);
        return {};
      },
      getWizardState: servingStates(wizardState(hooks({ registered: true, approved: 1, total: 3 }))),
    }),
  );

  await initializeWith(doc, "codex");
  // Dismissing the modal answers undefined, which is what an empty queue serves.
  responses.showWarningMessage.push(undefined);
  action(doc, "sequential").click();
  await settle();

  assert.equal(recorded.showWarningMessage.length, 1, "the confirm was put to the user");
  assert.deepEqual(patches, [], "a declined confirm writes no config");
  assert.equal(header(doc), "1 of 3 required hooks approved", "the branch is where it was");
  assert.deepEqual(actionLabels(doc), ["Check hooks now", "Use sequential mode"]);
  assert.equal(action(doc, "sequential").disabled, false, "and its button is live again");
  assert.equal(finalize(doc).disabled, true, "declining does not open the gate");
});

// ---- a registration that throws, and its retry -------------------------------
//
// Codex's registration can raise after it has written the machine's hooks (its
// project entry refused), so the panel reads the hooks again after a throw, and
// holds the registration's error beside every reply until a registration
// succeeds or Step 2 is arrived at again. The box draws one error line, never
// two, and offers the registration again while that error stands.

const REGISTERED_UNAPPROVED = hooks({ registered: true, approved: 0, total: 6, verdict: "unknown" });
const UNREGISTERED = hooks({ registered: false, approved: 0, total: 0, verdict: "unknown" });
const REFUSED = "the project entry in .codex/config.toml was refused";
const RETRY = ["Check hooks now", "Register hooks", "Use sequential mode"];
const NO_RETRY = ["Check hooks now", "Use sequential mode"];

type Served<T> = T | Error | Promise<T>;

/** A daemon double whose hook reads and registrations are served from queues
 *  the test fills, each call taking the next; every call is recorded in order. */
function hookDaemon() {
  const reads: Array<Served<WizardStatePayload>> = [];
  const setups: Array<Served<unknown>> = [];
  const patches: Array<Served<unknown>> = [];
  const order: string[] = [];
  const take = async <T>(queue: Array<Served<T>>, what: string): Promise<T> => {
    if (queue.length === 0) {
      throw new Error(`unexpected ${what}`);
    }
    const next = queue.shift()!;
    if (next instanceof Error) {
      throw next;
    }
    return await next;
  };
  const client = baseClient({
    getWizardState: async () => {
      order.push("read");
      return take(reads, "hook read");
    },
    runProviderSetupAction: async () => {
      order.push("setup");
      return take(setups, "registration");
    },
    patchSetting: async () => {
      order.push("patch");
      return take(patches, "settings patch");
    },
  });
  const dependencies = hostDependencies(
    () => hostState(),
    async () => undefined,
    () => { order.push("invalidate"); },
    () => { order.push("schedule"); },
  );
  return { client, dependencies, reads, setups, patches, order };
}

async function mountHooks(t: TestContext, daemon: ReturnType<typeof hookDaemon>, first: CodexHooksState) {
  daemon.reads.push(wizardState(first));
  const mounted = await mountWizard(t, daemon.client, undefined, { hostDependencies: daemon.dependencies });
  await initializeWith(mounted.doc, "codex");
  return mounted;
}

function hookErrors(doc: Document): string[] {
  return [...box(doc).querySelectorAll(".hooks-fail")].map((el) => el.textContent ?? "");
}

function hooksNote(doc: Document): HTMLElement | null {
  return box(doc).querySelector(".hooks-note");
}

async function click(doc: Document, act: string): Promise<void> {
  action(doc, act).click();
  await settle();
}

/** From an unregistered reading, a registration that throws and is followed
 *  by a reading of registered, unapproved hooks: the retry's state. */
async function failedRegistration(
  t: TestContext,
  daemon = hookDaemon(),
): Promise<MountedWizard & { daemon: ReturnType<typeof hookDaemon> }> {
  const mounted = await mountHooks(t, daemon, UNREGISTERED);
  daemon.setups.push(new Error(REFUSED));
  daemon.reads.push(wizardState(REGISTERED_UNAPPROVED));
  await click(mounted.doc, "register");
  return { ...mounted, daemon };
}

test("a registration that throws is followed by invalidate, read and schedule, and the fresh count shows beside its error", async (t) => {
  const daemon = hookDaemon();
  const { doc } = await mountHooks(t, daemon, UNREGISTERED);
  daemon.order.length = 0;
  daemon.setups.push(new Error(REFUSED));
  daemon.reads.push(wizardState(REGISTERED_UNAPPROVED));

  await click(doc, "register");

  assert.deepEqual(daemon.order, ["setup", "invalidate", "read", "schedule"]);
  assert.equal(box(doc).querySelector(".hooks-text")!.textContent, HOOKS_REGISTERED_TEXT);
  assert.equal(header(doc), "0 of 6 required hooks approved");
  assert.deepEqual(hookErrors(doc), [REFUSED]);
  assert.deepEqual(actionLabels(doc), RETRY);
  assert.equal(finalize(doc).disabled, true);
});

test("a re-read after a failed registration that throws, or serves no hook block, leaves the box with the registration's error", async (t) => {
  for (const reread of [new Error("the engine went away"), wizardState(null)]) {
    const daemon = hookDaemon();
    const { doc } = await mountHooks(t, daemon, UNREGISTERED);
    daemon.setups.push(new Error(REFUSED));
    daemon.reads.push(reread);

    await click(doc, "register");

    assert.equal(box(doc).hidden, false);
    assert.equal(header(doc), "hooks need to be registered");
    assert.deepEqual(hookErrors(doc), [REFUSED], String(reread));
    assert.deepEqual(actionLabels(doc), ["Register hooks", "Use sequential mode"]);
    assert.equal(action(doc, "register").disabled, false, "the retry is live");
  }
});

test("a re-read after a failed registration that resolves the gate shows its line with the error under it", async (t) => {
  const daemon = hookDaemon();
  const { doc } = await mountHooks(t, daemon, UNREGISTERED);
  daemon.setups.push(new Error(REFUSED));
  daemon.reads.push(wizardState(hooks({ approved: 6, total: 6 })));

  await click(doc, "register");

  assert.equal(box(doc).querySelector(".info")!.textContent, "✓ Hooks approved.");
  assert.deepEqual(hookErrors(doc), [REFUSED]);
  assert.equal(box(doc).textContent, "✓ Hooks approved." + REFUSED);
  assert.deepEqual(actionLabels(doc), []);
  assert.equal(finalize(doc).disabled, false);
});

test("the retry stands through a declined confirm and through checks that find nothing new", async (t) => {
  const { doc, daemon } = await failedRegistration(t);
  assert.deepEqual(actionLabels(doc), RETRY);
  assert.deepEqual(hookErrors(doc), [REFUSED]);

  responses.showWarningMessage.push(undefined);
  await click(doc, "sequential");
  assert.deepEqual(actionLabels(doc), RETRY, "a declined confirm leaves the retry");
  assert.deepEqual(hookErrors(doc), [REFUSED]);

  for (let i = 0; i < 3; i += 1) {
    daemon.reads.push(wizardState(REGISTERED_UNAPPROVED));
    await click(doc, "check");
    assert.deepEqual(actionLabels(doc), RETRY, `check ${i + 1}`);
    assert.deepEqual(hookErrors(doc), [REFUSED], `check ${i + 1}`);
    assert.ok(hooksNote(doc), `check ${i + 1} found nothing new`);
    assert.ok(
      hooksNote(doc)!.compareDocumentPosition(box(doc).querySelector(".hooks-fail")!)
        & doc.defaultView!.Node.DOCUMENT_POSITION_FOLLOWING,
      "the note stands above the error",
    );
  }
});

test("a check's own error replaces the registration's for its reply, and the next reading brings the registration's back", async (t) => {
  const { doc, daemon } = await failedRegistration(t);

  daemon.reads.push(new Error("the hooks could not be read"));
  await click(doc, "check");
  assert.deepEqual(hookErrors(doc), ["the hooks could not be read"]);
  assert.equal(hooksNote(doc), null);
  assert.deepEqual(actionLabels(doc), RETRY);

  responses.showWarningMessage.push(undefined);
  await click(doc, "sequential");
  assert.deepEqual(hookErrors(doc), ["the hooks could not be read"], "a reply with neither leaves it");

  daemon.reads.push(wizardState(REGISTERED_UNAPPROVED));
  await click(doc, "check");
  assert.deepEqual(hookErrors(doc), [REFUSED]);
  assert.deepEqual(actionLabels(doc), RETRY);
});

test("a check that finds the gate resolved shows its line, the registration's error under it, and no button", async (t) => {
  const { doc, daemon } = await failedRegistration(t);
  daemon.reads.push(wizardState(hooks({ approved: 6, total: 6 })));

  await click(doc, "check");

  assert.equal(box(doc).textContent, "✓ Hooks approved." + REFUSED);
  assert.deepEqual(hookErrors(doc), [REFUSED]);
  assert.deepEqual(actionLabels(doc), []);
});

test("a confirmed sequential-mode write keeps the registration's error under its line; a failed one shows its own until the next reading", async (t) => {
  {
    const { doc, daemon } = await failedRegistration(t);
    daemon.patches.push({});
    daemon.reads.push(wizardState(REGISTERED_UNAPPROVED));
    responses.showWarningMessage.push("Use sequential mode");
    await click(doc, "sequential");

    assert.equal(box(doc).textContent, "Sequential mode active." + REFUSED);
    assert.deepEqual(hookErrors(doc), [REFUSED]);
    assert.deepEqual(actionLabels(doc), []);
  }
  {
    const { doc, daemon } = await failedRegistration(t);
    daemon.patches.push(new Error("serial dispatch could not be written"));
    responses.showWarningMessage.push("Use sequential mode");
    await click(doc, "sequential");

    assert.deepEqual(hookErrors(doc), ["serial dispatch could not be written"]);
    assert.deepEqual(actionLabels(doc), RETRY);

    daemon.reads.push(wizardState(REGISTERED_UNAPPROVED));
    await click(doc, "check");
    assert.deepEqual(hookErrors(doc), [REFUSED]);
    assert.deepEqual(actionLabels(doc), RETRY);
  }
});

test("a registration that succeeds ends the error and the retry, whatever its read does", async (t) => {
  {
    const { doc, daemon } = await failedRegistration(t);
    daemon.setups.push({});
    daemon.reads.push(wizardState(REGISTERED_UNAPPROVED));
    await click(doc, "register");

    assert.deepEqual(hookErrors(doc), []);
    assert.deepEqual(actionLabels(doc), NO_RETRY);
  }
  {
    const { doc, daemon } = await failedRegistration(t);
    daemon.setups.push({});
    daemon.reads.push(new Error("the hooks could not be read"));
    await click(doc, "register");

    assert.deepEqual(hookErrors(doc), ["the hooks could not be read"], "the read's error, for that reply");
    assert.deepEqual(actionLabels(doc), NO_RETRY);

    daemon.reads.push(wizardState(REGISTERED_UNAPPROVED));
    await click(doc, "check");
    assert.deepEqual(hookErrors(doc), [], "gone at the next check");
    assert.deepEqual(actionLabels(doc), NO_RETRY, "and the registration is not offered again");
  }
});

test("Back and a return to Step 2 end the registration's error and the retry", async (t) => {
  const { doc, daemon, posted } = await failedRegistration(t);

  (doc.getElementById("back2") as HTMLButtonElement).click();
  await settle();
  daemon.reads.push(wizardState(REGISTERED_UNAPPROVED));
  await initializeWith(doc, "codex");

  assert.deepEqual(hookErrors(doc), []);
  assert.deepEqual(actionLabels(doc), NO_RETRY);
  assert.deepEqual(
    posted.filter((m) => m.type === "codex-hooks-check").map((m) => m.arrival),
    [true, true],
    "each arrival's first read says it is one",
  );
});

test("a check whose read throws, with no registration's error standing, offers no registration", async (t) => {
  const daemon = hookDaemon();
  const { doc } = await mountHooks(t, daemon, REGISTERED_UNAPPROVED);
  daemon.reads.push(new Error("the hooks could not be read"));

  await click(doc, "check");

  assert.deepEqual(hookErrors(doc), ["the hooks could not be read"]);
  assert.deepEqual(actionLabels(doc), NO_RETRY);
});

test("a registration's reply the request fence dropped is made good by the reply of the check that superseded it", async (t) => {
  const { doc, daemon } = await failedRegistration(t);
  const retry = deferred<unknown>();
  const checkRead = deferred<WizardStatePayload>();
  daemon.setups.push(retry.promise);
  daemon.reads.push(checkRead.promise, wizardState(REGISTERED_UNAPPROVED));

  await click(doc, "register");
  await click(doc, "check");
  retry.reject(new Error("the second refusal"));
  await settle();
  assert.deepEqual(hookErrors(doc), [REFUSED], "the retry's own reply was superseded");

  checkRead.resolve(wizardState(REGISTERED_UNAPPROVED));
  await settle();
  assert.deepEqual(hookErrors(doc), ["the second refusal"]);
  assert.deepEqual(actionLabels(doc), RETRY);
});

test("a check answering while the retry is in flight leaves the retry and the error", async (t) => {
  const { doc, daemon } = await failedRegistration(t);
  const retry = deferred<unknown>();
  daemon.setups.push(retry.promise);
  daemon.reads.push(wizardState(REGISTERED_UNAPPROVED));

  await click(doc, "register");
  await click(doc, "check");

  assert.deepEqual(actionLabels(doc), RETRY);
  assert.deepEqual(hookErrors(doc), [REFUSED]);
});

test("a retry that succeeds after a check superseded it leaves that check's reply with no error and no retry", async (t) => {
  const { doc, daemon } = await failedRegistration(t);
  const retry = deferred<unknown>();
  const checkRead = deferred<WizardStatePayload>();
  daemon.setups.push(retry.promise);
  daemon.reads.push(checkRead.promise, wizardState(REGISTERED_UNAPPROVED));

  await click(doc, "register");
  await click(doc, "check");
  retry.resolve({});
  await settle();
  checkRead.resolve(wizardState(REGISTERED_UNAPPROVED));
  await settle();

  assert.deepEqual(hookErrors(doc), []);
  assert.deepEqual(actionLabels(doc), NO_RETRY);
});

// ---- the recheck's note ------------------------------------------------------
//
// "Check hooks now" that finds the reading the box already showed says so,
// with the time its reply arrived: a muted line of its own between the count
// and the buttons, gone at the next click.

const TIME_FORMAT = { hour: "numeric", minute: "2-digit", second: "2-digit" } as const;

/** Set the mounted window's clock to a local wall time. */
function setClock(win: Window, hours: number, minutes: number, seconds: number): string {
  const host = win as unknown as { Date: DateConstructor; __realDate?: DateConstructor };
  const RealDate = host.__realDate ?? host.Date;
  host.__realDate = RealDate;
  const at = new RealDate(2026, 10, 30, hours, minutes, seconds);
  const now = at.getTime();
  host.Date = class extends RealDate {
    constructor(...args: unknown[]) {
      if (args.length === 0) {
        super(now);
      } else {
        super(...(args as [number]));
      }
    }
    static now(): number {
      return now;
    }
  } as unknown as DateConstructor;
  return `No new approval on record (checked ${at.toLocaleTimeString(undefined, TIME_FORMAT)}).`;
}

function sideChildren(doc: Document): string[] {
  const side = box(doc).querySelector(".hooks-side")!;
  return [...side.children].map((el) => el.className);
}

test("three rechecks of one count each say so, with the time of their reply, between the count and the buttons", async (t) => {
  const daemon = hookDaemon();
  const reading = hooks({ registered: true, approved: 2, total: 6, verdict: "untrusted" });
  const { doc, win } = await mountHooks(t, daemon, reading);
  const notes: string[] = [];
  const times: Array<[number, number, number]> = [[14, 2, 7], [14, 5, 31], [15, 9, 58]];

  for (const [i, [h, m, s]] of times.entries()) {
    const read = deferred<WizardStatePayload>();
    daemon.reads.push(read.promise);
    setClock(win, 9, 0, i); // the click's time, which the note must not take
    await click(doc, "check");
    assert.equal(action(doc, "check").disabled, true, `check ${i + 1}: the clicked button stays locked`);
    assert.equal(hooksNote(doc), null, `check ${i + 1}: no note between the click and its reply`);
    assert.equal(header(doc), "2 of 6 required hooks approved");

    const expected = setClock(win, h, m, s);
    read.resolve(wizardState(reading));
    await settle();
    const note = hooksNote(doc);
    assert.ok(note, `check ${i + 1}: the note`);
    assert.equal(note!.textContent, expected);
    assert.equal(note!.classList.contains("info"), true, "in the muted text");
    assert.equal(note!.classList.contains("errors"), false, "not the count's red");
    assert.deepEqual(sideChildren(doc), ["errors hooks-header", "info hooks-note", "hooks-actions"]);
    assert.equal(header(doc), "2 of 6 required hooks approved", "the count's element holds the count alone");
    assert.equal(action(doc, "check").disabled, false);
    notes.push(note!.textContent!);
  }
  assert.equal(new Set(notes).size, 3, "three different times");
});

test("a click takes the note out at once and leaves the clicked button locked", async (t) => {
  const daemon = hookDaemon();
  const reading = hooks({ registered: true, approved: 1, total: 6 });
  const { doc } = await mountHooks(t, daemon, reading);
  daemon.reads.push(wizardState(reading));
  await click(doc, "check");
  assert.ok(hooksNote(doc));

  responses.showWarningMessage.push(new Promise(() => undefined));
  action(doc, "sequential").click();
  assert.equal(hooksNote(doc), null, "the note left with the click");
  assert.equal(action(doc, "sequential").disabled, true, "and the clicked button is still locked");
  assert.equal(header(doc), "1 of 6 required hooks approved");
});

test("no note where the count moved, where the reply carries an error, or where the reading resolves the gate", async (t) => {
  const daemon = hookDaemon();
  const { doc } = await mountHooks(t, daemon, hooks({ registered: true, approved: 1, total: 6 }));

  daemon.reads.push(wizardState(hooks({ registered: true, approved: 2, total: 6 })));
  await click(doc, "check");
  assert.equal(hooksNote(doc), null, "the count moved");

  daemon.reads.push(new Error("the hooks could not be read"));
  await click(doc, "check");
  assert.equal(hooksNote(doc), null, "a reply with an error");

  daemon.reads.push(wizardState(hooks({ registered: true, approved: 6, total: 6 })));
  await click(doc, "check");
  assert.equal(hooksNote(doc), null, "a reading that resolves the gate");
  assert.equal(box(doc).textContent, "✓ Hooks approved.");
});

test("no note on the first reading of the gate, nor on the first after Back and a return that followed a note", async (t) => {
  const daemon = hookDaemon();
  const reading = hooks({ registered: true, approved: 1, total: 6 });
  const { doc } = await mountHooks(t, daemon, reading);
  assert.equal(hooksNote(doc), null, "the first reading");

  daemon.reads.push(wizardState(reading));
  await click(doc, "check");
  assert.ok(hooksNote(doc));

  (doc.getElementById("back2") as HTMLButtonElement).click();
  await settle();
  daemon.reads.push(wizardState(reading));
  await initializeWith(doc, "codex");
  assert.equal(header(doc), "1 of 6 required hooks approved");
  assert.equal(hooksNote(doc), null, "the first reading after the return");
});

test("no note where Register hooks is answered by the reading the box showed", async (t) => {
  {
    const daemon = hookDaemon();
    const { doc } = await mountHooks(t, daemon, UNREGISTERED);
    daemon.setups.push({});
    daemon.reads.push(wizardState(UNREGISTERED));
    await click(doc, "register");
    assert.equal(header(doc), "hooks need to be registered");
    assert.equal(hooksNote(doc), null, "the same unregistered reading");
  }
  {
    const { doc, daemon } = await failedRegistration(t);
    daemon.setups.push({});
    daemon.reads.push(wizardState(REGISTERED_UNAPPROVED));
    await click(doc, "register");
    assert.equal(header(doc), "0 of 6 required hooks approved");
    assert.equal(hooksNote(doc), null, "the retry answered by the same registered reading");
  }
});

test("no note where a check in flight is followed by Register hooks answered by the same reading", async (t) => {
  const { doc, daemon } = await failedRegistration(t);
  const checkRead = deferred<WizardStatePayload>();
  daemon.reads.push(checkRead.promise, wizardState(REGISTERED_UNAPPROVED));
  daemon.setups.push({});

  await click(doc, "check");
  await click(doc, "register");
  assert.equal(hooksNote(doc), null, "the later click is the one recorded");
  assert.deepEqual(hookErrors(doc), []);

  checkRead.resolve(wizardState(REGISTERED_UNAPPROVED));
  await settle();
  assert.equal(hooksNote(doc), null);
});

test("no note where a check is followed at once by a declined sequential-mode confirm", async (t) => {
  const daemon = hookDaemon();
  const reading = hooks({ registered: true, approved: 1, total: 6 });
  const { doc } = await mountHooks(t, daemon, reading);
  const checkRead = deferred<WizardStatePayload>();
  daemon.reads.push(checkRead.promise);

  await click(doc, "check");
  responses.showWarningMessage.push(undefined);
  await click(doc, "sequential");
  checkRead.resolve(wizardState(reading));
  await settle();

  assert.equal(hooksNote(doc), null);
  assert.equal(header(doc), "1 of 6 required hooks approved");
});

// ---- per-target write errors on the Step-2 editor ----------------------------
//
// A refusal is state the host holds and the card model carries, so the editor
// renders it wherever it rebuilds the card. These drive the real panel through
// the mounted script — a click posts, the host writes, the entity set comes
// back — and read the answer off the DOM the panel's own template built.

/** A target row the Step-2 editor can render, defaulting to a draft (the state
 *  whose Accept button drives the transition path). */
function wizardTarget(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: "target-1",
    label: "Converge the model",
    type: "other",
    state: "draft",
    deliverables: ["a closed-form result"],
    suggested_stages: [],
    suggested_nodes: [],
    suggested_artifacts: [],
    one_off_instructions: [],
    make_plan_if_none_present: false,
    dependencies: [],
    ...over,
  };
}

/** The Step-2 client with one target on the board. */
function editorClient(over: Record<string, unknown> = {}, target = wizardTarget()) {
  return baseClient({
    listTargets: async () => [target],
    ...over,
  });
}

function targetCard(doc: Document, id = "target-1"): HTMLElement {
  const card = doc.querySelector(`#targetBoard .target-card[data-id="${id}"]`);
  assert.ok(card, `the Step-2 editor rendered a card for ${id}`);
  return card as HTMLElement;
}

/** The by-the-button error text the card is currently showing. */
function cardError(doc: Document, id = "target-1"): string {
  const span = targetCard(doc, id).querySelector("[data-target-error]");
  return span ? (span.textContent ?? "") : "";
}

/** Open the card so its detail body — which holds the lifecycle buttons and the
 *  error span beside them — is rendered. The toggle flips, and the editor keeps
 *  the disclosure across repaints, so this only clicks a card that is shut. */
function openCard(doc: Document, id = "target-1"): void {
  const card = targetCard(doc, id);
  if (card.classList.contains("open")) {
    return;
  }
  (card.querySelector('[data-act="toggle"]') as HTMLElement).click();
}

test("a target write the daemon refuses shows its reason by the card's buttons", async (t) => {
  const { doc } = await mountWizard(
    t,
    editorClient({
      postTargetUpdate: async () => ({
        ok: false,
        errors: [{ message: "unknown dependency label: 'nowhere'" }],
      }),
    }),
    2,
  );

  openCard(doc);
  assert.equal(cardError(doc), "", "a clean card says nothing");
  (targetCard(doc).querySelector("[data-edit-type]") as HTMLSelectElement).value = "essential";
  (targetCard(doc).querySelector("[data-edit-type]") as HTMLSelectElement)
    .dispatchEvent(new (doc.defaultView as unknown as Window & typeof globalThis).Event("change"));
  await settle();

  assert.match(cardError(doc), /unknown dependency label/);
});

test("a write that throws surfaces at the card rather than vanishing", async (t) => {
  const { doc } = await mountWizard(
    t,
    editorClient({
      postTargetUpdate: async () => {
        throw new Error("the target moved under the edit");
      },
    }),
    2,
  );

  openCard(doc);
  (targetCard(doc).querySelector("[data-edit-type]") as HTMLSelectElement).value = "essential";
  (targetCard(doc).querySelector("[data-edit-type]") as HTMLSelectElement)
    .dispatchEvent(new (doc.defaultView as unknown as Window & typeof globalThis).Event("change"));
  await settle();

  assert.match(cardError(doc), /moved under the edit/);
});

test("an incomplete draft is refused on Accept without the daemon being asked", async (t) => {
  let transitions = 0;
  const { doc } = await mountWizard(
    t,
    editorClient(
      {
        transitionTarget: async () => {
          transitions += 1;
          return { ok: true, target: wizardTarget({ state: "ready" }) };
        },
      },
      // No deliverables: exactly what the pre-check refuses.
      wizardTarget({ deliverables: [] }),
    ),
    2,
  );

  openCard(doc);
  (targetCard(doc).querySelector('[data-transition="ready"]') as HTMLButtonElement).click();
  await settle();

  assert.equal(transitions, 0, "the pre-check refuses before the daemon is asked");
  assert.ok(cardError(doc), `the summary reached the card; got "${cardError(doc)}"`);
});

test("a transition the daemon refuses at the backstop shows its reason", async (t) => {
  const { doc } = await mountWizard(
    t,
    editorClient({
      transitionTarget: async () => ({
        ok: false,
        errors: [{ message: "target 'target-1' cannot leave draft yet" }],
      }),
    }),
    2,
  );

  openCard(doc);
  (targetCard(doc).querySelector('[data-transition="ready"]') as HTMLButtonElement).click();
  await settle();

  assert.match(cardError(doc), /cannot leave draft yet/);
});

test("a successful transition clears the error the refused one left", async (t) => {
  let refuse = true;
  const { doc } = await mountWizard(
    t,
    editorClient({
      transitionTarget: async () => {
        if (refuse) {
          return { ok: false, errors: [{ message: "target 'target-1' cannot leave draft yet" }] };
        }
        return { ok: true, target: wizardTarget({ state: "ready" }) };
      },
    }),
    2,
  );

  openCard(doc);
  (targetCard(doc).querySelector('[data-transition="ready"]') as HTMLButtonElement).click();
  await settle();
  assert.match(cardError(doc), /cannot leave draft yet/);

  refuse = false;
  openCard(doc);
  (targetCard(doc).querySelector('[data-transition="ready"]') as HTMLButtonElement).click();
  await settle();
  openCard(doc);
  assert.equal(cardError(doc), "", "the transition that landed cleared it");
});

test("a refreshed entity set reproduces a standing error instead of wiping it", async (t) => {
  const { panel, doc } = await mountWizard(
    t,
    editorClient({
      postTargetUpdate: async () => ({
        ok: false,
        errors: [{ message: "unknown dependency label: 'nowhere'" }],
      }),
    }),
    2,
  );

  openCard(doc);
  (targetCard(doc).querySelector("[data-edit-type]") as HTMLSelectElement).value = "essential";
  (targetCard(doc).querySelector("[data-edit-type]") as HTMLSelectElement)
    .dispatchEvent(new (doc.defaultView as unknown as Window & typeof globalThis).Event("change"));
  await settle();
  assert.match(cardError(doc), /unknown dependency label/);

  // The SSE-driven refresh that rebuilds the board. It rebuilds the card from
  // the same state, so the refusal comes back with it — this repaint is what
  // used to wipe the message.
  await panel.onEntitiesChanged();
  await settle();
  openCard(doc);
  assert.match(
    cardError(doc),
    /unknown dependency label/,
    "the error is reproduced from state, not lost to the repaint"
  );
});

test("an error for a target that leaves the editor is not kept", async (t) => {
  let targets = [wizardTarget()];
  const { panel, doc } = await mountWizard(
    t,
    baseClient({
      listTargets: async () => targets,
      postTargetUpdate: async () => ({
        ok: false,
        errors: [{ message: "unknown dependency label: 'nowhere'" }],
      }),
    }),
    2,
  );

  openCard(doc);
  (targetCard(doc).querySelector("[data-edit-type]") as HTMLSelectElement).value = "essential";
  (targetCard(doc).querySelector("[data-edit-type]") as HTMLSelectElement)
    .dispatchEvent(new (doc.defaultView as unknown as Window & typeof globalThis).Event("change"));
  await settle();
  assert.match(cardError(doc), /unknown dependency label/);

  // The target is deleted elsewhere and the editor re-reads.
  targets = [];
  await panel.onEntitiesChanged();
  await settle();
  assert.equal(doc.querySelector('#targetBoard .target-card'), null, "the card is gone");

  // Its error goes with it: a target arriving under that id starts clean.
  targets = [wizardTarget()];
  await panel.onEntitiesChanged();
  await settle();
  openCard(doc);
  assert.equal(cardError(doc), "", "the refusal did not outlive the card it belonged to");
});

// ---- Step 1 as a state machine over the daemon's progress -------------------
//
// The init request is long and its outcome may be unknown to the client that
// asked for it. These walk the panel through the four ways that ends: the
// response arrives, another run is already going, the transport gives up and
// the daemon's own record answers, or nothing answers at all.

const ENGINE_STOPPED_COPY =
  "The OpenPhysics engine stopped before the project finished initializing. " +
  "Check the OpenPhysics output channel for details, then press Initialize " +
  "Project to try again — initialization resumes safely.";
const INSTALL_STATE_COPY =
  `OpenPhysics isn't fully installed yet. Run "OpenPhysics: Install or ` +
  `Update" from the Command Palette, then initialize again.`;

/** The reads Step 1 makes around the init call, all answering "nothing is
 *  running and the project is live" unless a test says otherwise. */
function initClient(over: Record<string, unknown> = {}): Record<string, unknown> {
  return baseClient({
    health: async () => ({ initialized: true }),
    initializeProgress: async () => ({ active: false }),
    getWizardState: async () => wizardState(),
    ...over,
  });
}

/** Serve one reading per call, holding the last one thereafter. */
function serving<T>(...values: T[]) {
  const queue = [...values];
  return async (): Promise<T> => (queue.length > 1 ? queue.shift()! : queue[0]);
}

/** Real time, not just microtasks: the poll loops sleep between reads. */
async function settleInit(rounds = 60): Promise<void> {
  for (let i = 0; i < rounds; i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 1));
  }
}

/** Drive the host-side file picker the way the page-2 zone does. */
async function pickFiles(paths: string[]): Promise<void> {
  responses.showOpenDialog.push(paths.map((path) => vscodeMock.Uri.file(path)));
  const view = recorded.webviewPanels.at(-1)!;
  await (view.__receive as (m: unknown) => Promise<void> | void)({ type: "pick_files" });
  await settleInit(10);
}

async function pasteShareLink(url: string): Promise<void> {
  const view = recorded.webviewPanels.at(-1)!;
  await (view.__receive as (m: unknown) => Promise<void> | void)({ type: "add_share_link", url });
  await settleInit(10);
}

async function submitStepOne(doc: Document, provider = "claude_code"): Promise<void> {
  (doc.getElementById("provider") as HTMLSelectElement).value = provider;
  stepOneProceed(doc).click();
  await settleInit();
}

function errorLines(doc: Document): string[] {
  return [...doc.getElementById("errors1")!.children].map((el) => el.textContent ?? "");
}

function loadingStage(doc: Document): string {
  return doc.getElementById("loadingStage")!.textContent ?? "";
}

function bannerVisible(doc: Document): boolean {
  return !(doc.getElementById("loadingBanner") as HTMLElement).hidden;
}

async function mountForInit(
  t: TestContext,
  client: Record<string, unknown>,
  over: Partial<WizardPanelDeps> = {},
): Promise<MountedWizard> {
  return mountWizard(t, client, undefined, { initPollIntervalMs: 1, ...over });
}

test("a run already going is attached to, not started a second time", async (t) => {
  let started = 0;
  const { doc } = await mountForInit(
    t,
    initClient({
      initializeProject: async () => {
        started += 1;
        return { ok: true };
      },
      initializeProgress: serving(
        { active: true, stage: "onboarding", done_items: 2, total_items: 4, client_request_id: "other-window" },
        { active: false, outcome: { ok: true }, client_request_id: "other-window" },
      ),
    }),
  );

  await submitStepOne(doc);

  assert.equal(started, 0, "the panel posted over a run already in flight");
  assert.equal(onStepTwo(doc), true, "the attached run's completion opened Step 2");
});

test("an abandoned request lands on the outcome the daemon kept for it", async (t) => {
  let ourId: string | undefined;
  const { doc } = await mountForInit(
    t,
    initClient({
      initializeProject: async (payload: { client_request_id?: string }) => {
        ourId = payload.client_request_id;
        throw new Error("This operation was aborted");
      },
      initializeProgress: async () =>
        ourId === undefined
          ? { active: false }
          : { active: false, outcome: { ok: true }, client_request_id: ourId },
    }),
  );

  await submitStepOne(doc);

  assert.ok(ourId, "the panel stamped its request with an id");
  assert.equal(onStepTwo(doc), true);
  assert.deepEqual(errorLines(doc), []);
});

test("the recovery banner shows while the run is read out", async (t) => {
  let ourId: string | undefined;
  const { doc } = await mountForInit(
    t,
    initClient({
      initializeProject: async (payload: { client_request_id?: string }) => {
        ourId = payload.client_request_id;
        throw new Error("aborted");
      },
      // Still running, and staying that way: the banner must be up while it is.
      initializeProgress: async () =>
        ourId === undefined ? { active: false } : { active: true, stage: "composing" },
    }),
  );

  await submitStepOne(doc);

  assert.equal(bannerVisible(doc), true);
  assert.equal(loadingStage(doc), "Composing agent roles and skills…");
});

test("an engine that stopped is reported as stopped, not as a lost request", async (t) => {
  const { doc } = await mountForInit(
    t,
    initClient({
      initializeProject: async () => {
        throw new Error("socket hang up");
      },
      health: async () => {
        throw new Error("connection refused");
      },
    }),
  );

  await submitStepOne(doc);

  assert.equal(onStepTwo(doc), false);
  assert.deepEqual(errorLines(doc), [ENGINE_STOPPED_COPY]);
});

test("a run that answers nothing for long enough is given up on", async (t) => {
  let reads = 0;
  const { doc } = await mountForInit(
    t,
    initClient({
      initializeProject: async () => {
        throw new Error("aborted");
      },
      initializeProgress: async () => {
        reads += 1;
        if (reads === 1) {
          return { active: true, stage: "composing" };
        }
        throw new Error("no answer");
      },
    }),
  );

  await submitStepOne(doc);

  assert.deepEqual(errorLines(doc), [ENGINE_STOPPED_COPY]);
});

test("a foreign outcome is adopted once the project is initialized", async (t) => {
  const { doc } = await mountForInit(
    t,
    initClient({
      initializeProject: async () => {
        throw new Error("aborted");
      },
      initializeProgress: serving(
        { active: false },
        { active: false, outcome: { ok: true }, client_request_id: "another-window" },
      ),
    }),
  );

  await submitStepOne(doc);

  assert.equal(onStepTwo(doc), true, "an initialized project is the whole answer");
});

test("a foreign outcome over a project that never initialized is an engine that stopped", async (t) => {
  const { doc } = await mountForInit(
    t,
    initClient({
      initializeProject: async () => {
        throw new Error("aborted");
      },
      health: async () => ({ initialized: false }),
      initializeProgress: serving(
        { active: false },
        { active: false, outcome: { ok: true }, client_request_id: "another-window" },
      ),
    }),
  );

  await submitStepOne(doc);

  assert.equal(onStepTwo(doc), false);
  assert.deepEqual(errorLines(doc), [ENGINE_STOPPED_COPY]);
});

test("the init carries the preferences alone", async (t) => {
  let payload: Record<string, unknown> | undefined;
  const { doc } = await mountForInit(
    t,
    initClient({
      initializeProject: async (sent: Record<string, unknown>) => {
        payload = sent;
        return { ok: true };
      },
    }),
  );

  await submitStepOne(doc);

  assert.equal(onStepTwo(doc), true);
  assert.ok(payload, "the init was submitted");
  assert.ok(!("onboard_paths" in payload!), "no material rides the init");
  assert.ok(!("onboard_share_links" in payload!));
  assert.equal(payload!.provider, "claude_code");
});

test("an incomplete install says so and names its remedy", async (t) => {
  const missing = new Error("openphysics.daemon.pythonPath is not set");
  missing.name = "MissingPythonPathError";
  const { doc } = await mountForInit(t, initClient(), {
    clientProvider: async () => {
      throw missing;
    },
  });

  await submitStepOne(doc);

  assert.deepEqual(errorLines(doc), [INSTALL_STATE_COPY, missing.message]);
  assert.equal(
    doc.querySelector("#errors1 .error-detail")!.textContent,
    missing.message,
    "the underlying message rides beneath the remedy",
  );
});

test("the staged lines name each stage the daemon reports", async (t) => {
  const { doc } = await mountForInit(t, initClient());
  const view = recorded.webviewPanels.at(-1)!;
  (doc.getElementById("provider") as HTMLSelectElement).value = "claude_code";
  const stage = (payload: Record<string, unknown>) =>
    void view.webview.postMessage({ type: "step1_progress", ...payload });

  void view.webview.postMessage({ type: "step1_pending" });
  assert.equal(loadingStage(doc), "⟳ Starting the OpenPhysics engine…");

  stage({ stage: "creating" });
  assert.equal(loadingStage(doc), "Creating .openphysics/ — project database and configuration…");
  assert.ok(doc.querySelector("#loadingStage code"), "the path reads as a path");

  stage({ stage: "capabilities" });
  assert.equal(
    loadingStage(doc),
    "Detecting installed capabilities (computer algebra, LaTeX, literature)…",
  );

  stage({ stage: "provider_setup" });
  assert.equal(loadingStage(doc), "Wiring OpenPhysics into Claude Code…");

  stage({ stage: "composing" });
  assert.equal(loadingStage(doc), "Composing agent roles and skills…");

  stage({ stage: "finalize" });
  assert.equal(loadingStage(doc), "Finishing up…");

  // A retry starts from "nothing has run yet", not from where the last one got.
  void view.webview.postMessage({ type: "step1_pending" });
  assert.equal(loadingStage(doc), "⟳ Starting the OpenPhysics engine…");
});

test("the progress poll stops when the view it was drawing goes away", async (t) => {
  const held = deferred<{ ok: boolean }>();
  await mountForInit(
    t,
    initClient({
      initializeProject: () => held.promise,
      initializeProgress: async () => ({ active: true, stage: "composing" }),
    }),
  );
  const view = recorded.webviewPanels.at(-1)!;
  const ticks = () =>
    recorded.posted.filter(
      (m) => (m as { type?: string }).type === "step1_progress",
    ).length;

  (view.__receive as (m: unknown) => void)({
    type: "submit_step1",
    draft: { provider: "claude_code" },
  });
  await settleInit(10);
  assert.ok(ticks() > 0, "the poll was drawing before the view went away");

  view.dispose();
  const settled = ticks();
  await settleInit(20);

  assert.equal(ticks(), settled, "a fenced poll kept posting into a dead view");
  held.resolve({ ok: true });
  await settleInit(5);
});

test("a run the daemon reports as active outlives a failed health probe", async (t) => {
  let ourId: string | undefined;
  let reads = 0;
  const { doc } = await mountForInit(
    t,
    initClient({
      initializeProject: async (payload: { client_request_id?: string }) => {
        ourId = payload.client_request_id;
        throw new Error("aborted");
      },
      health: async () => {
        throw new Error("connection refused");
      },
      initializeProgress: async () => {
        if (ourId === undefined) {
          return { active: false };
        }
        reads += 1;
        return reads <= 2
          ? { active: true, stage: "onboarding", done_items: 1, total_items: 2 }
          : { active: false, outcome: { ok: true }, client_request_id: ourId };
      },
    }),
  );

  await submitStepOne(doc);

  assert.ok(reads >= 3, "the recovery gave up on a daemon that was plainly working");
  assert.equal(onStepTwo(doc), true);
  assert.deepEqual(errorLines(doc), []);
});

test("the progress poll stops when the view moves on to Step 2", async (t) => {
  const held = deferred<{ ok: boolean }>();
  const { panel } = await mountForInit(
    t,
    initClient({
      initializeProject: () => held.promise,
      initializeProgress: async () => ({ active: true, stage: "composing" }),
    }),
  );
  const view = recorded.webviewPanels.at(-1)!;
  const ticks = () =>
    recorded.posted.filter(
      (m) => (m as { type?: string }).type === "step1_progress",
    ).length;

  (view.__receive as (m: unknown) => void)({
    type: "submit_step1",
    draft: { provider: "claude_code" },
  });
  await settleInit(10);
  assert.ok(ticks() > 0, "the poll was drawing before the view moved on");

  await panel.open(2);
  const settled = ticks();
  await settleInit(20);

  assert.equal(ticks(), settled, "a poll fenced by the epoch posted into the new view");
  held.resolve({ ok: true });
  await settleInit(5);
});

test("a recorded outcome is adopted even when the health probe fails", async (t) => {
  let ourId: string | undefined;
  const { doc } = await mountForInit(
    t,
    initClient({
      initializeProject: async (payload: { client_request_id?: string }) => {
        ourId = payload.client_request_id;
        throw new Error("aborted");
      },
      health: async () => {
        throw new Error("connection refused");
      },
      initializeProgress: async () =>
        ourId === undefined
          ? { active: false }
          : {
              active: false,
              outcome: { ok: true },
              client_request_id: ourId,
            },
    }),
  );

  await submitStepOne(doc);

  assert.equal(onStepTwo(doc), true, "a known answer was discarded over a health hiccup");
  assert.deepEqual(errorLines(doc), []);
});

// ---- the page-2 import list --------------------------------------------------
//
// Imports live on Step 2. Every pick or pasted link is its own request: the row
// appears at once, draws the copy as the files land, and settles into the
// manifest row the daemon holds. Removing a row is the one delete in the
// wizard, and it is confirmed by name first.

function importClient(over: Record<string, unknown> = {}): Record<string, unknown> {
  return initClient({
    importProgress: async () => ({ active: false }),
    ...over,
  });
}

function importRows(doc: Document): HTMLElement[] {
  return [...doc.querySelectorAll("#step2 [data-import-key]")] as HTMLElement[];
}

function importKeys(doc: Document): string[] {
  return importRows(doc).map((row) => row.dataset.importKey ?? "");
}

function pendingRows(doc: Document): HTMLElement[] {
  return [...doc.querySelectorAll("#step2 [data-pending-key]")] as HTMLElement[];
}

function pendingKeys(doc: Document): string[] {
  return pendingRows(doc).map((row) => row.dataset.pendingKey ?? "");
}

function removeControl(row: HTMLElement): HTMLButtonElement {
  return row.querySelector(".op-row-remove") as HTMLButtonElement;
}

test("the landing reader keys a row the way the list keys it", () => {
  assert.deepEqual(
    importLanding(
      { key: "/home/a/notes.md", kind: "file" },
      { files: [{ path: "openphysics-imports/notes.md", build_policy: "do_not_build" }], skipped: [], transcripts: [] },
    ),
    { kind: "document", key: "openphysics-imports/notes.md" },
  );
  assert.equal(
    importLanding(
      { key: "/home/a/gone.md", kind: "file" },
      { files: [], skipped: [{ path: "/home/a/gone.md", error: "path does not exist" }], transcripts: [] },
    ),
    "path does not exist",
  );
  assert.deepEqual(
    importLanding(
      { key: "https://chat.openai.com/share/x", kind: "link" },
      {
        files: [],
        transcripts: [
          { share_url: "https://chatgpt.com/share/x", input_url: "https://chat.openai.com/share/x", status: "failed", error: "revoked" },
        ],
      },
    ),
    { kind: "transcript", key: "https://chatgpt.com/share/x" },
    "a failed link landed as a manifest row carrying its reason",
  );
  assert.equal(
    importLanding(
      { key: "https://chatgpt.com/share/x", kind: "link" },
      {
        files: [],
        transcripts: [
          { share_url: "https://chatgpt.com/share/x", input_url: "https://chatgpt.com/share/x", status: "duplicate", error: "This conversation is already imported." },
        ],
      },
    ),
    "This conversation is already imported.",
  );
});

test("a picked file imports on the spot and lands as the daemon's row", async (t) => {
  const calls: Array<Record<string, unknown>> = [];
  let manifest: Array<{ path: string; build_policy: "buildable" | "do_not_build" }> = [];
  const { doc } = await mountWizard(
    t,
    importClient({
      importLiteratureMaterial: async (payload: Record<string, unknown>) => {
        calls.push(payload);
        manifest = [{ path: "openphysics-imports/notes.md", build_policy: "do_not_build" }];
        return { files: manifest, skipped: [], transcripts: [] };
      },
      getLiteratureState: async () => ({
        enabled: true, papers: [], count: 0, files: manifest, transcripts: [],
      }),
    }),
    2,
    { initPollIntervalMs: 1 },
  );
  assert.deepEqual(importKeys(doc), [], "nothing imported yet");

  await pickFiles(["/home/a/notes.md"]);

  assert.equal(calls.length, 1, "one pick, one request");
  assert.deepEqual(calls[0].paths, [{ path: "/home/a/notes.md", build_policy: "do_not_build" }]);
  assert.equal(typeof calls[0].client_request_id, "string");
  assert.deepEqual(importKeys(doc), ["openphysics-imports/notes.md"], "the row is the manifest's, not the pick's");
  assert.ok(importRows(doc)[0].classList.contains("op-flash"), "the landed row flashes once");
  assert.equal(removeControl(importRows(doc)[0]).title, "Remove from project…");
});

test("the copy draws its row as the files land", async (t) => {
  const importing = deferred<Record<string, unknown>>();
  let requestId: string | undefined;
  let manifest: Array<{ path: string; build_policy: "buildable" | "do_not_build" }> = [];
  const { doc } = await mountWizard(
    t,
    importClient({
      importLiteratureMaterial: async (payload: { client_request_id?: string }) => {
        requestId = payload.client_request_id;
        return importing.promise;
      },
      importProgress: async () =>
        requestId
          ? { active: true, client_request_id: requestId, path: "/home/a/derivations", done_items: 1, total_items: 4 }
          : { active: false },
      getLiteratureState: async () => ({
        enabled: true, papers: [], count: 0, files: manifest, transcripts: [],
      }),
    }),
    2,
    { initPollIntervalMs: 1 },
  );

  await pickFiles(["/home/a/derivations"]);
  await settleInit(10);

  const row = pendingRows(doc).find((r) => r.dataset.pendingKey === "/home/a/derivations");
  assert.ok(row, "the pick is listed while it copies");
  assert.ok(row!.classList.contains("op-row-fill"), "the row is its own progress bar");
  assert.equal(row!.style.getPropertyValue("--op-fill"), "25%");

  manifest = [{ path: "openphysics-imports/derivations", build_policy: "do_not_build" }];
  importing.resolve({ files: manifest, skipped: [], transcripts: [] });
  await settleInit(10);

  assert.deepEqual(importKeys(doc), ["openphysics-imports/derivations"]);
});

test("a file the daemon could not copy stays listed with its reason until dismissed", async (t) => {
  const { doc } = await mountWizard(
    t,
    importClient({
      importLiteratureMaterial: async () => ({
        files: [],
        skipped: [{ path: "/home/a/gone.md", error: "path does not exist" }],
        transcripts: [],
      }),
    }),
    2,
    { initPollIntervalMs: 1 },
  );

  await pickFiles(["/home/a/gone.md"]);

  const [row] = pendingRows(doc);
  assert.equal(row.dataset.pendingKey, "/home/a/gone.md");
  assert.equal(row.querySelector(".op-row-error")!.textContent, "path does not exist");

  removeControl(row).click();
  await settleInit(5);

  assert.deepEqual(pendingKeys(doc), []);
  assert.deepEqual(importKeys(doc), []);
});

test("a queued import outlives Back and lands when its turn comes", async (t) => {
  const calls: string[] = [];
  const first = deferred<Record<string, unknown>>();
  let manifest: Array<{ path: string; build_policy: "buildable" | "do_not_build" }> = [];
  const { doc } = await mountWizard(
    t,
    importClient({
      importLiteratureMaterial: async (payload: { paths?: Array<{ path: string }> }) => {
        const path = payload.paths![0].path;
        calls.push(path);
        if (calls.length === 1) {
          return first.promise;
        }
        const row = { path: "openphysics-imports/" + path.split("/").pop(), build_policy: "do_not_build" as const };
        manifest = [...manifest, row];
        return { files: [row], skipped: [], transcripts: [] };
      },
      getLiteratureState: async () => ({
        enabled: true, papers: [], count: 0, files: manifest, transcripts: [],
      }),
    }),
    2,
    { initPollIntervalMs: 1 },
  );

  await pickFiles(["/home/a/one.md", "/home/a/two.md"]);
  assert.deepEqual(calls, ["/home/a/one.md"], "the second pick waits its turn");
  assert.deepEqual(pendingKeys(doc), ["/home/a/one.md", "/home/a/two.md"]);

  (doc.getElementById("back2") as HTMLButtonElement).click();
  await settleInit(5);
  manifest = [{ path: "openphysics-imports/one.md", build_policy: "do_not_build" }];
  first.resolve({ files: manifest, skipped: [], transcripts: [] });
  await settleInit(10);

  assert.deepEqual(calls, ["/home/a/one.md", "/home/a/two.md"], "Back did not strand the queued import");

  await submitStepOne(doc);
  assert.deepEqual(importKeys(doc), ["openphysics-imports/one.md", "openphysics-imports/two.md"]);
  assert.deepEqual(pendingKeys(doc), []);
});

test("an import list that cannot be read still renders its empty state", async (t) => {
  const { doc } = await mountWizard(
    t,
    importClient({
      getLiteratureState: async () => {
        throw new Error("connection refused");
      },
    }),
    2,
    { initPollIntervalMs: 1 },
  );

  assert.equal(doc.getElementById("onboardList")!.textContent, "No files added yet.");
});

test("a pasted link imports on the spot, and a repeat is told it is already in", async (t) => {
  const url = "https://chatgpt.com/share/x";
  const calls: Array<Record<string, unknown>> = [];
  let transcripts: Array<Record<string, unknown>> = [];
  const { doc } = await mountWizard(
    t,
    importClient({
      importLiteratureMaterial: async (payload: Record<string, unknown>) => {
        calls.push(payload);
        if (transcripts.length) {
          return {
            files: [],
            skipped: [],
            transcripts: [
              { share_url: url, input_url: url, status: "duplicate", error: "This conversation is already imported." },
            ],
          };
        }
        transcripts = [
          { share_url: url, input_url: url, status: "imported", title: "A chat", source: "chatgpt", build_policy: "do_not_build" },
        ];
        return { files: [], skipped: [], transcripts };
      },
      getLiteratureState: async () => ({
        enabled: true, papers: [], count: 0, files: [], transcripts,
      }),
    }),
    2,
    { initPollIntervalMs: 1 },
  );

  await pasteShareLink(url);

  assert.deepEqual(calls[0].share_links, [{ url, build_policy: "do_not_build" }]);
  const [landed] = importRows(doc);
  assert.equal(landed.dataset.importKey, url);
  assert.equal(landed.querySelector(".op-row-title")!.textContent, "A chat");
  assert.ok(landed.querySelector(".op-switch"), "an imported transcript carries its stance");

  await pasteShareLink(url);

  assert.equal(calls.length, 2, "the daemon decides what is a duplicate");
  const [note] = pendingRows(doc);
  assert.equal(note.querySelector(".op-row-error")!.textContent, "This conversation is already imported.");
  assert.deepEqual(importKeys(doc), [url], "the landed row keeps its own key space");
});

test("removing an import asks by name and deletes only on confirm", async (t) => {
  const removed: string[] = [];
  let manifest: Array<{ path: string; build_policy: "buildable" | "do_not_build" }> = [
    { path: "openphysics-imports/notes.md", build_policy: "do_not_build" },
  ];
  const { doc } = await mountWizard(
    t,
    importClient({
      getLiteratureState: async () => ({
        enabled: true, papers: [], count: 0, files: manifest, transcripts: [],
      }),
      removeImportedMaterial: async (kind: string, key: string) => {
        removed.push(`${kind}:${key}`);
        manifest = [];
        return { kind, key, target: "deleted" };
      },
    }),
    2,
    { initPollIntervalMs: 1 },
  );
  assert.deepEqual(importKeys(doc), ["openphysics-imports/notes.md"], "an open on page 2 lists what is there");

  responses.showWarningMessage.push(undefined);
  removeControl(importRows(doc)[0]).click();
  await settleInit(5);

  const [prompt, options] = recorded.showWarningMessage.at(-1) as [string, { modal: boolean }];
  assert.ok(prompt.includes('"openphysics-imports/notes.md"'), "the prompt names the item");
  assert.ok(prompt.includes("original file is untouched"));
  assert.equal(options.modal, true);
  assert.deepEqual(removed, [], "a dismissed prompt deletes nothing");
  assert.deepEqual(importKeys(doc), ["openphysics-imports/notes.md"]);

  responses.showWarningMessage.push("Remove");
  removeControl(importRows(doc)[0]).click();
  await settleInit(5);

  assert.deepEqual(removed, ["document:openphysics-imports/notes.md"]);
  assert.deepEqual(importKeys(doc), []);
});

test("an imported row's stance flips through the material-policy route", async (t) => {
  const flips: string[] = [];
  const { doc } = await mountWizard(
    t,
    importClient({
      getLiteratureState: async () => ({
        enabled: true,
        papers: [],
        count: 0,
        files: [{ path: "openphysics-imports/notes.md", build_policy: "do_not_build" }],
        transcripts: [],
      }),
      setImportedMaterialPolicy: async (kind: string, key: string, policy: string) => {
        flips.push(`${kind}:${key}:${policy}`);
        return {};
      },
    }),
    2,
    { initPollIntervalMs: 1 },
  );

  (importRows(doc)[0].querySelector(".op-switch") as HTMLElement).click();
  await settleInit(5);

  assert.deepEqual(flips, ["document:openphysics-imports/notes.md:buildable"]);
});

// ---- capability toggles are live writes, not host-freshness-gated ------------
//
// The daemon owns the value and answers in milliseconds. What the host report
// says about availability decides whether a capability *can* run here; it never
// decides whether the user may choose.

function capBox(doc: Document, id = "git"): HTMLInputElement {
  return doc.getElementById(`cap_${id}`) as HTMLInputElement;
}

function clickCap(doc: Document, id = "git"): void {
  const box = capBox(doc, id);
  box.checked = !box.checked;
  box.dispatchEvent(
    new (doc.defaultView as unknown as Window & typeof globalThis).Event("change"),
  );
}

test("Cartography is absent from wizard controls while other capability toggles still work", async (t) => {
  const cartography = { capability_id: "cartography", display_name: "Cartography", available: true, enabled: false };
  let host = hostState({
    current: true,
    capabilities: [CAPABILITY_REPORT, cartography],
  });
  const writes: Array<[string, unknown]> = [];
  const { panel, doc } = await mountWizard(
    t,
    baseClient({
      patchSetting: async (path: string, value: unknown) => {
        writes.push([path, value]);
      },
    }),
    2,
    { hostDependencies: hostDependencies(() => host) },
  );

  assert.equal(capBox(doc, "cartography"), null);

  clickCap(doc, "git");
  await settle();
  assert.deepEqual(writes, [["capabilities.git.enabled", false]]);

  await recorded.webviewPanels.at(-1)!.__receive({ type: "set-capability", capabilityId: "cartography", enabled: true });
  assert.deepEqual(writes, [["capabilities.git.enabled", false]]);

  host = hostState({
    current: true,
    capabilities: [CAPABILITY_REPORT, { ...cartography, enabled: true }],
  });
  panel.publishHostState(host);
  assert.equal(capBox(doc, "cartography"), null, "the control stays absent when the capability report changes");
});

test("an unavailable capability is the only row a refresh may take away", async (t) => {
  let host = hostState({
    current: true,
    capabilities: [
      CAPABILITY_REPORT,
      { ...CAPABILITY_REPORT, capability_id: "mathematica", display_name: "Mathematica", available: false },
    ],
  });
  const { panel, doc } = await mountWizard(t, baseClient(), 2, {
    hostDependencies: hostDependencies(() => host),
  });

  assert.equal(capBox(doc).disabled, false);
  assert.equal(capBox(doc, "mathematica").disabled, true, "this machine cannot run it");

  host = hostState({ loading: true, stale: true });
  panel.publishHostState(host);

  assert.equal(capBox(doc).disabled, false, "a refresh is not a reason to lock the row");
  assert.equal(capBox(doc, "mathematica").disabled, true, "availability still decides");
});

test("rapid toggles each reach the daemon without waiting on a refresh", async (t) => {
  const writes: Array<[string, unknown]> = [];
  const host = hostState({ loading: true, stale: true, capabilities: [CAPABILITY_REPORT] });
  const { doc } = await mountWizard(
    t,
    baseClient({
      patchSetting: async (path: string, value: unknown) => {
        writes.push([path, value]);
      },
    }),
    2,
    { hostDependencies: hostDependencies(() => host) },
  );

  clickCap(doc);
  clickCap(doc);
  clickCap(doc);
  await settle();

  assert.deepEqual(writes, [
    ["capabilities.git.enabled", false],
    ["capabilities.git.enabled", true],
    ["capabilities.git.enabled", false],
  ]);
});

test("the checkbox shows the click at once and holds it until the daemon agrees", async (t) => {
  const write = deferred<void>();
  let host = hostState({ current: true, capabilities: [CAPABILITY_REPORT] });
  const { panel, doc } = await mountWizard(
    t,
    baseClient({ patchSetting: async () => write.promise }),
    2,
    { hostDependencies: hostDependencies(() => host) },
  );

  assert.equal(capBox(doc).checked, true);
  clickCap(doc);
  assert.equal(capBox(doc).checked, false, "the row answers the click immediately");

  // A host result still carrying the pre-click value must not undo the click.
  panel.publishHostState(host);
  assert.equal(capBox(doc).checked, false, "a repaint mid-write did not revert the row");

  // The daemon confirms; the optimistic value retires into the server's own.
  write.resolve();
  host = hostState({
    current: true,
    capabilities: [{ ...CAPABILITY_REPORT, enabled: false }],
  });
  panel.publishHostState(host);
  await settle();
  assert.equal(capBox(doc).checked, false);

  // With nothing pending, the server value is what the row shows.
  host = hostState({ current: true, capabilities: [CAPABILITY_REPORT] });
  panel.publishHostState(host);
  assert.equal(capBox(doc).checked, true, "the reconciled row follows the daemon again");
});

test("a refused write puts the row back and says so in the log", async (t) => {
  const lines: string[] = [];
  const host = hostState({ current: true, capabilities: [CAPABILITY_REPORT] });
  const { doc } = await mountWizard(
    t,
    baseClient({
      patchSetting: async () => {
        throw new Error("config is locked");
      },
    }),
    2,
    {
      hostDependencies: hostDependencies(() => host),
      appendLine: (line: string) => lines.push(line),
    },
  );

  assert.equal(capBox(doc).checked, true);
  clickCap(doc);
  assert.equal(capBox(doc).checked, false, "optimistic while the write is out");
  await settle();

  assert.equal(capBox(doc).checked, true, "the click did not become a value");
  assert.deepEqual(lines, ["Capability toggle failed: config is locked"]);
});

test("the wizard's add-folder control carries the label the Literature panel carries", async (t) => {
  const { doc } = await mountWizard(
    t,
    importClient({
      getLiteratureState: async () => ({
        enabled: true, papers: [], count: 0, files: [], transcripts: [],
      }),
    }),
    2,
    { initPollIntervalMs: 1 },
  );

  assert.equal(doc.getElementById("pickFolder")!.textContent, "+ Add folders…");
  assert.equal(doc.getElementById("pickFiles")!.textContent, "+ Add files…");
});

test("the guide commands take the served prefix only for the drafted provider", async (t) => {
  let servedProvider: string | null = "opencode";
  const { panel } = await mountWizard(t, baseClient(), 1, {
    providerCapabilities: () => ({
      provider: servedProvider,
      capabilities: { skill_command_prefix: "/" },
      setup_actions: [],
    }),
  });
  const wizard = panel as unknown as {
    draft: { provider?: string };
    wizardCommand(): string;
    newUserCommand(): string;
  };
  wizard.draft.provider = "opencode";
  assert.equal(wizard.wizardCommand(), "/openphysics-wizard");
  assert.equal(wizard.newUserCommand(), "/openphysics-new-user");
  servedProvider = "codex";
  assert.equal(wizard.wizardCommand(), "@openphysics-wizard");
});

// ---- the guidance step's saves ---------------------------------------------------
//
// The step saves as the Project Guidance panel does (`guidanceSaves.ts`): each
// save names what the person did, one behind the other, against a list that
// came with `named_saves`; after a save that failed or was refused, the list is
// read again and shown.

async function guidanceStep(t: TestContext, engine: Engine): Promise<MountedWizard> {
  const mounted = await mountWizard(
    t,
    baseClient({
      projectGuidance: engine.client.projectGuidance,
      updateProjectGuidance: engine.client.updateProjectGuidance,
    }),
    2,
  );
  // JSDOM has no layout: a new entry's card is scrolled to.
  (mounted.win as unknown as typeof globalThis).HTMLElement.prototype.scrollIntoView = () => undefined;
  return mounted;
}

function guidanceCard(doc: Document, id: string): HTMLElement | undefined {
  return [...doc.querySelectorAll<HTMLElement>("#guidanceEntries [data-gid]")].find((el) => el.getAttribute("data-gid") === id);
}

function guidanceIds(doc: Document): string[] {
  return [...doc.querySelectorAll("#guidanceEntries [data-gid]")].map((el) => el.getAttribute("data-gid")!);
}

async function guidanceAct(doc: Document, id: string, act: string): Promise<void> {
  guidanceCard(doc, id)!.querySelector<HTMLElement>(`[data-gact="${act}"]`)!.click();
  await settle();
}

/** Type into a guidance entry's field and leave it, which saves it. */
async function typeGuidance(doc: Document, id: string, field: string, value: string): Promise<HTMLElement> {
  const host = guidanceCard(doc, id)!.querySelector<HTMLElement>(`[data-sf-id="guidance:${id}:${field}"]`)!;
  const editor = host.querySelector<HTMLTextAreaElement>(".op-sf-input")!;
  editor.focus();
  editor.value = value;
  editor.dispatchEvent(new (doc.defaultView as unknown as typeof globalThis).Event("input", { bubbles: true }));
  editor.blur();
  await settle();
  return host;
}

function fieldStatus(doc: Document, id: string, field: string): string {
  return guidanceCard(doc, id)!.querySelector(`[data-sf-id="guidance:${id}:${field}"] .op-sf-status`)!.textContent ?? "";
}

test("the guidance step sends its saves one behind the other, each naming what it changed", async (t) => {
  const engine = new Engine([row("a"), row("b"), row("c")]);
  const { doc } = await guidanceStep(t, engine);
  assert.deepEqual(guidanceIds(doc), ["a", "b", "c"]);
  engine.held.add("save");
  await guidanceAct(doc, "a", "enabled");
  await guidanceAct(doc, "b", "delete");
  await guidanceAct(doc, "c", "up");
  assert.equal(engine.of("save").length, 1, "the second waits for the first");
  while (engine.of("save").some((c) => !c.answered)) {
    engine.next("save").answer();
    await settle();
  }
  assert.deepEqual(engine.of("save").map((c) => c.body), [
    { entries: [{ id: "a", enabled: false }] },
    { delete: ["b"] },
    { order: ["c", "a"] },
  ]);
  assert.deepEqual(engine.rows.map((r) => [r.id, r.enabled]), [["c", true], ["a", false]]);
  assert.deepEqual(guidanceIds(doc), ["c", "a"]);
});

test("the guidance step sends a new entry whole with its first content, and a field alone after", async (t) => {
  const engine = new Engine([row("a")]);
  const { doc } = await guidanceStep(t, engine);
  doc.getElementById("addGuidance")!.click();
  await settle();
  const id = guidanceIds(doc)[1];
  await typeGuidance(doc, id, "content", "Use SI units.");
  await typeGuidance(doc, id, "title", "Units");
  assert.deepEqual(engine.of("save").map((c) => c.body), [
    { entries: [{ id, title: "", content: "Use SI units.", enabled: true }] },
    { entries: [{ id, title: "Units" }] },
  ]);
  assert.deepEqual([engine.saved(id)!.title, engine.saved(id)!.content], ["Units", "Use SI units."]);
});

test("the guidance step saves nothing against a list without named_saves, and says the engine is older", async (t) => {
  const engine = new Engine([row("a")]);
  engine.namedSaves = false;
  const { doc } = await guidanceStep(t, engine);
  await guidanceAct(doc, "a", "enabled");
  assert.equal(recorded.showErrorMessage.at(-1)![0], GUIDANCE_SAVE_TEXT.olderEngine);
  await typeGuidance(doc, "a", "content", "Edited.");
  assert.equal(fieldStatus(doc, "a", "content"), GUIDANCE_SAVE_TEXT.olderEngine);
  assert.equal(engine.of("save").length, 0);
  assert.equal(engine.saved("a")!.enabled, true);
});

test("the guidance step saves nothing where no list was read, and says the entries could not be read", async (t) => {
  const engine = new Engine([]);
  const { doc, win } = await mountWizard(
    t,
    baseClient({
      projectGuidance: async () => { throw new Error("engine busy"); },
      updateProjectGuidance: engine.client.updateProjectGuidance,
    }),
    2,
  );
  (win as unknown as typeof globalThis).HTMLElement.prototype.scrollIntoView = () => undefined;
  doc.getElementById("addGuidance")!.click();
  await settle();
  const [id] = guidanceIds(doc);
  await typeGuidance(doc, id, "content", "Use SI units.");
  assert.equal(fieldStatus(doc, id, "content"), GUIDANCE_SAVE_TEXT.noList);
  assert.equal(engine.of("save").length, 0);
  assert.ok(guidanceCard(doc, id), "the new entry stays");
});

test("the guidance step shows a refused save, reads the list again, and keeps a new entry whose first save was refused", async (t) => {
  const engine = new Engine([row("a"), row("b")]);
  const { doc } = await guidanceStep(t, engine);
  engine.refuse = (body) => (named(body, "a")?.enabled === false ? "disk full" : null);
  const reads = engine.of("read").length;
  engine.rows = engine.rows.map((r) => (r.id === "b" ? { ...r, content: "b changed elsewhere" } : r));
  await guidanceAct(doc, "a", "enabled");
  assert.equal(recorded.showErrorMessage.at(-1)![0], "OpenPhysics Project Guidance action failed: disk full");
  assert.equal(engine.of("read").length, reads + 1, "read again");
  assert.ok(guidanceCard(doc, "b")!.textContent!.includes("b changed elsewhere"));
  assert.equal(guidanceCard(doc, "a")!.querySelector<HTMLInputElement>('[data-gact="enabled"]')!.checked, true);

  doc.getElementById("addGuidance")!.click();
  await settle();
  const id = guidanceIds(doc)[2];
  let refusals = 0;
  engine.refuse = (body) => (named(body, id) && refusals++ === 0 ? "disk full" : null);
  await typeGuidance(doc, id, "content", "Use SI units.");
  assert.equal(fieldStatus(doc, id, "content"), "disk full");
  assert.equal(engine.saved(id), undefined);
  assert.ok(guidanceCard(doc, id)!.textContent!.includes("Use SI units."), "still there after the read, its text kept");
  await guidanceAct(doc, "b", "enabled");
  assert.deepEqual(engine.of("save").at(-1)!.body, {
    entries: [{ id: "b", enabled: false }, { id, title: "", content: "Use SI units.", enabled: true }],
  });
  assert.equal(engine.saved(id)!.content, "Use SI units.");
});

test("the guidance step refuses an emptied content in the field and sends nothing", async (t) => {
  const engine = new Engine([row("a", { content: "Stored text." })]);
  const { doc } = await guidanceStep(t, engine);
  await typeGuidance(doc, "a", "content", "");
  assert.equal(fieldStatus(doc, "a", "content"), GUIDANCE_SAVE_TEXT.emptiedContent);
  assert.equal(engine.of("save").length, 0);
  assert.equal(engine.saved("a")!.content, "Stored text.");
});

test("the guidance step ends a refused field's error once a later save stores the entry with the field's text", async (t) => {
  const engine = new Engine([row("a"), row("b")]);
  const { doc } = await guidanceStep(t, engine);
  doc.getElementById("addGuidance")!.click();
  await settle();
  const id = guidanceIds(doc)[2];
  let refusals = 0;
  engine.refuse = (body) => (named(body, id) && refusals++ === 0 ? "disk full" : null);
  await typeGuidance(doc, id, "content", "Use SI units.");
  assert.equal(fieldStatus(doc, id, "content"), "disk full");
  await guidanceAct(doc, "b", "enabled");
  assert.equal(engine.saved(id)!.content, "Use SI units.");
  assert.equal(fieldStatus(doc, id, "content"), "");
});

test("the guidance step keeps a refused field's typed text and its error across a later draw", async (t) => {
  const engine = new Engine([row("a", { content: "stored" }), row("b")]);
  engine.refuse = (body) => (named(body, "a")?.content === "typed" ? "disk full" : null);
  const { panel, doc } = await guidanceStep(t, engine);
  await typeGuidance(doc, "a", "content", "typed");
  assert.equal(fieldStatus(doc, "a", "content"), "disk full");
  engine.rows = engine.rows.map((r) => (r.id === "b" ? { ...r, content: "b changed elsewhere" } : r));
  await panel.onEntitiesChanged();
  await settle();
  assert.ok(guidanceCard(doc, "b")!.textContent!.includes("b changed elsewhere"), "drawn again");
  assert.ok(guidanceCard(doc, "a")!.textContent!.includes("typed"));
  assert.equal(fieldStatus(doc, "a", "content"), "disk full");
});

test("the guidance step says in its error message, by itself, that an entry another writer deleted was not saved", async (t) => {
  const engine = new Engine([row("a"), row("b")]);
  const { panel, doc } = await guidanceStep(t, engine);
  engine.rows = engine.rows.filter((r) => r.id !== "b");
  // The step reads the list; the page, its card being edited, keeps it.
  const editor = guidanceCard(doc, "b")!.querySelector<HTMLTextAreaElement>('[data-sf-id="guidance:b:content"] .op-sf-input')!;
  editor.focus();
  await panel.onEntitiesChanged();
  await settle();
  editor.value = "typed";
  editor.dispatchEvent(new (doc.defaultView as unknown as typeof globalThis).Event("input", { bubbles: true }));
  editor.blur();
  await settle();
  const reply = (recorded.posted as Array<Record<string, unknown>>)
    .filter((m) => typeof m.type === "string" && String(m.type).startsWith("smartfield:") && m.fieldId === "guidance:b:content")
    .at(-1);
  assert.deepEqual(reply, { type: "smartfield:error", fieldId: "guidance:b:content", message: GUIDANCE_SAVE_TEXT.notHeld });
  assert.deepEqual(recorded.showErrorMessage.at(-1), [GUIDANCE_SAVE_TEXT.notHeld]);
  assert.equal(guidanceCard(doc, "b"), undefined, "the entry's card has left the page");
  assert.equal(engine.of("save").length, 0);
  assert.equal(engine.saved("b"), undefined);
});

test("the guidance step takes the marker of a read it drops for a later one", async (t) => {
  const engine = new Engine([row("a"), row("b")]);
  const { panel, doc } = await guidanceStep(t, engine);
  // An older engine answers from here on; two reads are asked, the first
  // dropped for the second.
  engine.namedSaves = false;
  engine.held.add("read");
  void panel.onEntitiesChanged();
  await settle();
  void panel.onEntitiesChanged();
  await settle();
  engine.next("read").answer();
  await settle();
  await guidanceAct(doc, "b", "delete");
  // The step reads the list again after the refusal; let every read answer.
  engine.held.delete("read");
  for (const call of engine.of("read").filter((c) => !c.answered)) {
    call.answer();
  }
  await settle();
  assert.equal(engine.of("save").length, 0, "no Delete goes out after an answer without the marker");
  assert.equal(recorded.showErrorMessage.at(-1)![0], GUIDANCE_SAVE_TEXT.olderEngine);
  assert.deepEqual(engine.rows.map((r) => r.id), ["a", "b"]);
});

test("the guidance step lays no refusal of an earlier text over a later one", async (t) => {
  const engine = new Engine([row("a")]);
  const { doc } = await guidanceStep(t, engine);
  doc.getElementById("addGuidance")!.click();
  await settle();
  const id = guidanceIds(doc)[1];
  engine.held.add("save");
  let refusals = 0;
  engine.refuse = (body) => (named(body, id)?.content === "A" && refusals++ === 0 ? "disk full" : null);
  // Two saves of the field are out at once (the page's field mounted anew
  // while the first is unanswered), sent to the step as the page sends them.
  const host = recorded.webviewPanels.at(-1)!;
  void host.__receive({ type: "smartfield:save", fieldId: `guidance:${id}:content`, value: "A" });
  await settle();
  void host.__receive({ type: "smartfield:save", fieldId: `guidance:${id}:content`, value: "B" });
  await settle();
  engine.next("save").answer();
  await settle();
  await guidanceAct(doc, "a", "enabled");
  while (engine.of("save").some((c) => !c.answered)) {
    engine.next("save").answer();
    await settle();
  }
  assert.equal(engine.saved(id)!.content, "B");
});

test("the guidance step names no lesson that arrived after its read, and creates no entry another writer deleted", async (t) => {
  const engine = new Engine([row("a"), row("b"), row("c")]);
  const { doc } = await guidanceStep(t, engine);
  engine.rows = [
    ...engine.rows.filter((r) => r.id !== "b"),
    row("L", { enabled: false, author_kind: "agent", content: "a lesson" }),
  ];
  await guidanceAct(doc, "a", "enabled");
  await guidanceAct(doc, "c", "up");
  await typeGuidance(doc, "a", "content", "a edited");
  for (const save of engine.of("save")) {
    assert.equal(named(save.body, "L"), undefined);
    assert.equal(named(save.body, "b"), undefined);
    assert.equal((save.body!.delete ?? []).includes("L"), false);
  }
  assert.equal(engine.saved("b"), undefined);
  assert.equal(engine.saved("L")!.content, "a lesson");
  assert.deepEqual(engine.rows.map((r) => [r.id, r.enabled, r.content]), [
    ["c", true, "c content"],
    ["a", false, "a edited"],
    ["L", false, "a lesson"],
  ]);
});

test("the guidance step does not send a queued save once a read has come back without the marker", async (t) => {
  const engine = new Engine([row("a"), row("b")]);
  const { panel, doc } = await guidanceStep(t, engine);
  engine.held.add("save");
  await guidanceAct(doc, "a", "enabled");
  await guidanceAct(doc, "b", "delete");
  engine.namedSaves = false;
  await panel.onEntitiesChanged();
  await settle();
  engine.next("save").fail("connect ECONNREFUSED");
  await settle();
  assert.equal(engine.of("save").length, 1, "the queued delete was not sent");
  assert.equal(recorded.showErrorMessage.at(-1)![0], GUIDANCE_SAVE_TEXT.olderEngine);
  assert.deepEqual(engine.rows.map((r) => r.id), ["a", "b"]);
});

test("the wizard shows the actual start refusal when its client cannot connect", async t => {
  const reason = "The engine (PID 456, port 789) is still running after its record changed.";
  const { doc } = await mountForInit(t, initClient(), {
    clientProvider: async () => { throw new Error(reason); },
  });
  await submitStepOne(doc);
  assert.deepEqual(errorLines(doc), [reason]);
});
