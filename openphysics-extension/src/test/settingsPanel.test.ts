// Install the vscode runtime double before loading the editor-coupled panel.
import { makeWebviewPanel, recorded, resetVscodeMock, responses, vscodeMock } from "./vscodeMock";
import { openSettingsDom, proposalFrame } from "./settingsPanelDom";
import { mathSources } from "./katexStub";
import { flagClearingResetEffect } from "../panels/flagClearingConfirmation";
import { readinessFocus, SettingsPanel } from "../panels/settingsPanel";

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { JSDOM } from "jsdom";
import type { BackendClient } from "../backendClient";
import type { HostStateMutationDependencies } from "../extensionCore";
import type { ExtensionSnapshot } from "../types";
import { installSmartFieldRuntime } from "./smartFieldRuntime";

type HostState = ExtensionSnapshot["host"];

const resolved = {
  effective: { provider: "codex", capabilities: { git: { enabled: true } } },
  layers: {},
  provenance: {},
};

function host(overrides: Partial<HostState> = {}): HostState {
  return {
    connectionGeneration: "generation-1",
    applicability: { initializedResearchProject: true, authoringMode: false },
    epoch: 1,
    loading: false,
    current: true,
    stale: false,
    disconnected: false,
    ...overrides,
  };
}

function deferred<T>(): { promise: Promise<T>; resolve(value: T): void; reject(error: unknown): void } {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function fastClient(events: string[] = []): BackendClient {
  return {
    url: "http://openphysics.test",
    getSettingsResolved: async () => {
      events.push("fast-settings");
      return resolved;
    },
    authoringRoles: async () => [],
    providerCapabilities: async () => ({ provider: "codex", capabilities: {} }),
    getPendingConfigEdit: async () => null,
  } as unknown as BackendClient;
}

function deps(overrides: Partial<HostState> = {}, events: string[] = []): HostStateMutationDependencies {
  let current = host(overrides);
  return {
    hostStateProvider: () => current,
    ensureHostState: async () => undefined,
    rescanHostState: async () => { events.push("rescan"); return undefined; },
    invalidateHostState: () => { events.push("invalidate"); },
    scheduleHostState: () => { events.push("schedule"); },
  };
}

async function openPanel(
  client: BackendClient = fastClient(),
  dependencies: HostStateMutationDependencies = deps(),
  appendLine: (line: string) => void = () => undefined,
): Promise<{ panel: SettingsPanel; view: ReturnType<typeof makeWebviewPanel> }> {
  resetVscodeMock();
  const panel = new SettingsPanel(
    {
      extensionUri: vscodeMock.Uri.file("/extension"),
    } as never,
    async () => client,
    appendLine,
    dependencies,
  );
  await panel.open();
  const view = recorded.webviewPanels.at(-1)!;
  await view.__receive({ type: "ready" });
  return { panel, view };
}

function posts(type: string): Array<Record<string, unknown>> {
  return recorded.posted.filter(
    (message): message is Record<string, unknown> => (message as { type?: string })?.type === type,
  );
}

function mountWebview(view: ReturnType<typeof makeWebviewPanel>): JSDOM {
  const dom = new JSDOM(String(view.webview.html), { runScripts: "outside-only" });
  (dom.window as unknown as Record<string, unknown>).acquireVsCodeApi = () => ({
    postMessage: () => undefined,
    getState: () => undefined,
    setState: () => undefined,
  });
  installSmartFieldRuntime(dom);
  for (const script of dom.window.document.querySelectorAll("script")) {
    if (script.textContent?.trim()) {
      dom.window.eval(script.textContent);
    }
  }
  return dom;
}

test("fast Settings settles while an unresolved host ensure remains detached", async () => {
  const slow = deferred<unknown>();
  let hostValue = host({ loading: true, current: false, stale: false });
  const dependencies: HostStateMutationDependencies = {
    hostStateProvider: () => hostValue,
    ensureHostState: () => slow.promise as Promise<never>,
    rescanHostState: async () => undefined,
    invalidateHostState: () => undefined,
    scheduleHostState: () => undefined,
  };
  const { panel } = await openPanel(fastClient(), dependencies);

  assert.equal(posts("settings-fast").length, 1);
  assert.equal(posts("host-loading").length, 1);
  assert.equal(posts("host-result").length, 0);

  hostValue = host({ loading: false, current: true, capabilities: [] });
  slow.resolve(undefined);
  await new Promise<void>((resolve) => queueMicrotask(resolve));
  assert.equal(posts("host-result").length, 1);
  assert.equal(panel.isOpen, true);
});

test("host publication maps stale data separately and fast messages carry no slow fields", async () => {
  const { panel } = await openPanel();
  const stale = host({
    current: false,
    stale: true,
    readiness: { checks: [], overall_status: "ready" } as never,
    capabilities: [{ capability_id: "git", identity: { inheritable_present: true } }] as never,
  });
  panel.publishHostState(stale);
  const loading = posts("host-loading").at(-1)!;
  assert.equal(loading.hostCurrent, false);
  assert.equal(loading.hostStale, true);
  assert.ok(loading.identity);
  const fast = posts("settings-fast").at(-1)!;
  assert.equal("availability" in fast, false);
  assert.equal("identity" in fast, false);
  assert.equal("overrides" in fast, false);
});

test("fast and host webview state retain the other surface in both directions", async () => {
  const { view } = await openPanel();
  const dom = mountWebview(view);
  const dispatch = (data: Record<string, unknown>) => dom.window.dispatchEvent(
    new dom.window.MessageEvent("message", { data }),
  );
  dispatch({
    type: "settings-fast",
    resolved,
    mustBeMain: [],
    daemonUrl: "http://openphysics.test",
    modelCandidates: [],
    effortCandidates: [],
    activeProvider: "codex",
  });
  dispatch({
    type: "host-result",
    hostCurrent: true,
    hostLoading: false,
    hostStale: false,
    availability: { maple: { available: false, message: "missing", notes: [] } },
    overrides: {},
    children: {},
    identity: {},
  });
  (dom.window.document.querySelector('[data-group="capabilities"]') as HTMLElement).click();
  assert.match(dom.window.document.getElementById("rows")!.textContent!, /not detected/);

  // Fast settings update leaves the host availability visible.
  dispatch({ type: "settings-fast", resolved: { ...resolved, effective: { provider: "codex" } } });
  assert.match(dom.window.document.getElementById("rows")!.textContent!, /not detected/);

  // A host loading frame without a replacement result leaves the fast model
  // and retained slow display intact in the webview reducer.
  dispatch({ type: "host-loading", hostCurrent: false, hostLoading: true, hostStale: true });
  assert.match(dom.window.document.getElementById("rows")!.textContent!, /not detected/);
  (dom.window.document.querySelector('[data-group="staffing"]') as HTMLElement).click();
  assert.equal(dom.window.document.querySelector<HTMLSelectElement>('[data-field="provider"]')?.value, "codex");

  // Confirmed disconnect clears host-derived display but does not erase fast
  // resolved settings.
  dispatch({ type: "host-disconnected" });
  (dom.window.document.querySelector('[data-group="capabilities"]') as HTMLElement).click();
  assert.doesNotMatch(dom.window.document.getElementById("rows")!.textContent!, /not detected/);
  (dom.window.document.querySelector('[data-group="staffing"]') as HTMLElement).click();
  assert.equal(dom.window.document.querySelector<HTMLSelectElement>('[data-field="provider"]')?.value, "codex");
  dom.window.close();
});

test("the capability pill names an executable the host could not access", async () => {
  const { panel, view } = await openPanel();
  const dom = mountWebview(view);
  dom.window.dispatchEvent(new dom.window.MessageEvent("message", {
    data: posts("settings-fast").at(-1),
  }));
  const message = "Maple executable: /locked/maple could not be accessed (Permission denied).";
  panel.publishHostState(host({
    readiness: {
      checks: [
        { id: "capability_maple_executable", status: "blocking", message },
        { id: "capability_julia_executable", status: "blocking", message: "missing" },
      ],
      overall_status: "blocked",
    } as never,
  }));
  dom.window.dispatchEvent(new dom.window.MessageEvent("message", {
    data: posts("host-result").at(-1),
  }));
  const document = dom.window.document;
  (document.querySelector('[data-group="capabilities"]') as HTMLElement).click();

  const pill = document.querySelector('[data-cap="maple"] .pill');
  assert.equal(pill?.textContent, "could not be accessed");
  assert.equal(pill?.getAttribute("title"), message);
  assert.equal(document.querySelector('[data-cap="julia"] .pill')?.textContent, "not detected");
  dom.window.close();
});

test("a non-stale host scope transition clears prior host data and gates its actions", async () => {
  let installs = 0;
  let patches = 0;
  const initialHost = host({
    readiness: {
      checks: [{ id: "capability_python_executable", status: "blocking", message: "missing" }],
      overall_status: "blocked",
    } as never,
    capabilities: [
      {
        capability_id: "python",
        children: [{
          id: "sympy",
          display_name: "SymPy",
          active: false,
          available: false,
          venv_available: false,
          install_control: "install",
          install_state: null,
          install_message: "",
          env_probe_error: false,
          installable: true,
        }],
      },
      {
        capability_id: "git",
        identity: {
          inheritable_present: true,
          effective_name: "Ada",
          effective_email: "ada@example.test",
        },
      },
    ] as never,
  });
  let currentHost = initialHost;
  const dependencies: HostStateMutationDependencies = {
    hostStateProvider: () => currentHost,
    ensureHostState: async () => undefined,
    rescanHostState: async () => undefined,
    invalidateHostState: () => undefined,
    scheduleHostState: () => undefined,
  };
  const client = {
    ...fastClient(),
    installCapability: async () => { installs += 1; return { ok: true, message: "Installing" }; },
    patchSetting: async () => { patches += 1; return resolved; },
  } as unknown as BackendClient;
  const { panel, view } = await openPanel(client, dependencies);
  panel.publishHostState(initialHost);
  const prior = posts("host-result").at(-1)!;

  currentHost = host({
    connectionGeneration: "generation-2",
    epoch: 2,
    loading: true,
    current: false,
    stale: false,
    readiness: undefined,
    capabilities: undefined,
  });
  panel.publishHostState(currentHost);
  const transition = posts("host-loading").at(-1)!;
  assert.deepEqual(transition.availability, {});
  assert.deepEqual(transition.overrides, {});
  assert.deepEqual(transition.children, {});
  assert.deepEqual(transition.identity, {});

  const dom = mountWebview(view);
  const dispatch = (data: Record<string, unknown>) => dom.window.dispatchEvent(
    new dom.window.MessageEvent("message", { data }),
  );
  const rows = () => dom.window.document.getElementById("rows")!;
  dispatch({ type: "settings-fast", resolved, mustBeMain: [] });
  dispatch(prior);
  (dom.window.document.querySelector('[data-group="capabilities"]') as HTMLElement).click();
  (rows().querySelector('[data-cap="python"]') as HTMLElement).click();
  assert.ok(rows().querySelector('[data-install="sympy"]'));

  dispatch(transition);
  assert.match(rows().textContent!, /Host availability is unknown/);
  assert.equal(rows().querySelector('[data-install="sympy"]'), null);
  (rows().querySelector('[data-bc]') as HTMLElement).click();
  (rows().querySelector('[data-cap="git"]') as HTMLElement).click();
  assert.equal(rows().querySelector('[data-field="capabilities.git.use_global_identity"]'), null);

  await view.__receive({ type: "install_capability", capabilityId: "sympy" });
  await view.__receive({
    type: "patch",
    path: "capabilities.git.use_global_identity",
    value: true,
  });
  assert.equal(installs, 0);
  assert.equal(patches, 0);
  dom.window.close();
});

test("cold, loading/error, disconnected, and stale host rendering is neutral and gates host actions", async () => {
  const { view } = await openPanel();
  const dom = mountWebview(view);
  const dispatch = (data: Record<string, unknown>) => dom.window.dispatchEvent(
    new dom.window.MessageEvent("message", { data }),
  );
  const rows = () => dom.window.document.getElementById("rows")!;
  const capabilityList = () => (dom.window.document.querySelector('[data-group="capabilities"]') as HTMLElement).click();
  dispatch({ type: "settings-fast", resolved, mustBeMain: [] });

  // Cold/absent availability is explicitly unknown; the old available:true
  // fallback must never make an unprobed capability look usable.
  capabilityList();
  assert.match(rows().textContent!, /Host availability is unknown/);
  assert.equal(rows().querySelector('[role="status"][aria-live="polite"]')?.textContent?.length! > 0, true);
  assert.match(rows().textContent!, /availability unknown/);
  (rows().querySelector('[data-cap="mathematica"]') as HTMLElement).click();
  assert.match(rows().textContent!, /no capability is assumed available/);

  dispatch({ type: "host-error", hostCurrent: false, hostLoading: false, hostStale: false, message: "probe timed out" });
  assert.match(rows().textContent!, /could not be refreshed: probe timed out/);
  assert.equal(rows().querySelector('[role="status"][aria-live="polite"]')?.textContent?.length! > 0, true);

  const currentHost = {
    type: "host-result",
    hostCurrent: true,
    hostLoading: false,
    hostStale: false,
    availability: {},
    overrides: {},
    children: {
      python: [{
        id: "sympy",
        label: "SymPy",
        enablePath: "capabilities.sympy.enabled",
        active: false,
        available: false,
        venvAvailable: false,
        installControl: "install",
        installState: null,
        installMessage: "",
        envProbeError: false,
        installable: true,
      }],
    },
    identity: {
      git: { inheritablePresent: true, effectiveName: "Ada", effectiveEmail: "ada@example.test" },
    },
  };
  dispatch(currentHost);
  capabilityList();
  (rows().querySelector('[data-cap="python"]') as HTMLElement).click();
  assert.equal((rows().querySelector('[data-install="sympy"]') as HTMLButtonElement).disabled, false);

  dispatch({ type: "host-loading", hostCurrent: false, hostLoading: true, hostStale: true });
  assert.match(rows().textContent!, /Retained results are display-only/);
  const staleInstall = rows().querySelector('button.secondary') as HTMLButtonElement | null;
  assert.ok(staleInstall);
  assert.equal(staleInstall.disabled, true);

  // Restore the retained report, then exercise Git's other host-derived action
  // under a fresh stale transition.
  dispatch(currentHost);
  (rows().querySelector('[data-bc]') as HTMLElement).click();
  (rows().querySelector('[data-cap="git"]') as HTMLElement).click();
  assert.equal(
    (rows().querySelector('[data-field="capabilities.git.use_global_identity"]') as HTMLInputElement).disabled,
    false,
  );

  dispatch({ type: "host-loading", hostCurrent: false, hostLoading: true, hostStale: true });
  assert.match(rows().textContent!, /Retained results are display-only/);
  assert.equal(
    (rows().querySelector('[data-field="capabilities.git.use_global_identity"]') as HTMLInputElement).disabled,
    true,
  );
  dispatch({ type: "host-disconnected" });
  assert.match(rows().textContent!, /engine is disconnected/);
  assert.equal(rows().querySelector('[role="status"][aria-live="polite"]')?.textContent?.length! > 0, true);
  dom.window.close();
});

test("install and global identity actions are fail-closed while host state is stale", async () => {
  let installs = 0;
  let patches = 0;
  const client = {
    ...fastClient(),
    installCapability: async () => { installs += 1; return { ok: true }; },
    patchSetting: async () => { patches += 1; return resolved; },
  } as unknown as BackendClient;
  const dependencies = deps({ current: false, stale: true });
  const { view } = await openPanel(client, dependencies);
  await view.__receive({ type: "install_capability", capabilityId: "sympy" });
  await view.__receive({
    type: "patch",
    path: "capabilities.git.use_global_identity",
    value: true,
  });
  assert.equal(installs, 0);
  assert.equal(patches, 0);
});

test("rescan delegates exactly once and does not issue a fast refresh", async () => {
  const events: string[] = [];
  const dependencies = deps({}, events);
  const { view } = await openPanel(fastClient(events), dependencies);
  events.length = 0;
  await view.__receive({ type: "rescan" });
  assert.deepEqual(events, ["rescan"]);
});

test("local host-affecting mutations invalidate, prepare fast state, and schedule without SSE", async () => {
  const events: string[] = [];
  const client = {
    ...fastClient(events),
    patchSetting: async () => { events.push("patch"); return resolved; },
    updateProvider: async () => { events.push("set-provider"); return resolved; },
  } as unknown as BackendClient;
  const { view } = await openPanel(client, deps({}, events));
  const cases = [
    "capabilities.python.enabled",
    "capabilities.git.use_global_identity",
    "integration.transcript_reading",
    "digester.notes_enabled",
  ];
  for (const path of cases) {
    events.length = 0;
    await view.__receive({ type: "patch", path, value: true });
    assert.deepEqual(events, ["patch", "invalidate", "fast-settings", "schedule"], path);
  }

  // The Provider row takes the switch route rather than the generic patch, and
  // is a host mutation on the same terms.
  events.length = 0;
  await view.__receive({ type: "patch", path: "provider", value: "codex" });
  assert.deepEqual(events, ["set-provider", "invalidate", "fast-settings", "schedule"]);

  // The panel follows the backend's concrete path matrix, so ordinary settings
  // do not turn into unrelated slow host work.
  events.length = 0;
  await view.__receive({ type: "patch", path: "logging.profile", value: "verbose" });
  assert.deepEqual(events, ["patch"]);
});

function autonomyClient(
  events: string[],
  overrides: {
    entries?: Array<Record<string, unknown>>;
    workflow?: Record<string, unknown>;
    settingsFails?: boolean;
  } = {},
): BackendClient {
  return {
    ...fastClient(events),
    patchSetting: async (path: string, value: unknown) => {
      events.push(`patch:${path}=${String(value)}`);
      return resolved;
    },
    projectGuidance: async () => ({
      guidance_id: "guidance",
      rendered_path: "",
      entries: overrides.entries ?? [],
    }),
    settings: async () => {
      if (overrides.settingsFails) {
        throw new Error("engine unreachable");
      }
      return { workflow: overrides.workflow ?? {} };
    },
  } as unknown as BackendClient;
}

const agentLesson = (id: string, enabled: boolean) => ({
  id, content: "c", enabled, author_kind: "agent",
});

test("auto-enabling guidance confirms first, and the confirmed write proceeds", async () => {
  const events: string[] = [];
  const { view } = await openPanel(autonomyClient(events), deps({}, events));
  responses.showWarningMessage.push("Enable");

  events.length = 0;
  await view.__receive({ type: "patch", path: "workflow.auto_guidance", value: true });

  const [title, options] = recorded.showWarningMessage.at(-1) as [string, { modal: boolean; detail: string }];
  assert.equal(title, "Auto-enable agent guidance?");
  assert.equal(options.modal, true);
  assert.equal(
    options.detail,
    "New lessons agents propose will take effect immediately, without your approval. Lessons already pending are not activated by this switch — enable them in the guidance panel.",
  );
  assert.deepEqual(events, ["patch:workflow.auto_guidance=true"]);
});

test("cancelling the guidance confirm writes nothing and restores the shown settings", async () => {
  const events: string[] = [];
  const { view } = await openPanel(autonomyClient(events), deps({}, events));
  responses.showWarningMessage.push(undefined);

  events.length = 0;
  await view.__receive({ type: "patch", path: "workflow.auto_guidance", value: true });

  assert.deepEqual(events, ["fast-settings"], "re-fetch only; the leaf never moved");
});

test("the guidance confirm counts the lessons the switch does not activate", async () => {
  const events: string[] = [];
  const one = autonomyClient(events, { entries: [agentLesson("a", false)] });
  const { view: single } = await openPanel(one, deps({}, events));
  responses.showWarningMessage.push("Enable");
  await single.__receive({ type: "patch", path: "workflow.auto_guidance", value: true });
  assert.match(
    (recorded.showWarningMessage.at(-1) as [string, { detail: string }])[1].detail,
    / 1 proposed lesson is currently pending\.$/,
  );

  const many = autonomyClient(events, {
    entries: [
      agentLesson("a", false),
      agentLesson("b", false),
      // Neither an enabled lesson nor the user's own guidance is pending.
      agentLesson("c", true),
      { id: "d", content: "c", enabled: false, author_kind: "human" },
    ],
  });
  const { view: plural } = await openPanel(many, deps({}, events));
  responses.showWarningMessage.push("Enable");
  await plural.__receive({ type: "patch", path: "workflow.auto_guidance", value: true });
  assert.match(
    (recorded.showWarningMessage.at(-1) as [string, { detail: string }])[1].detail,
    / 2 proposed lessons are currently pending\.$/,
  );

  const none = autonomyClient(events, { entries: [agentLesson("c", true)] });
  const { view: empty } = await openPanel(none, deps({}, events));
  responses.showWarningMessage.push("Enable");
  await empty.__receive({ type: "patch", path: "workflow.auto_guidance", value: true });
  assert.doesNotMatch(
    (recorded.showWarningMessage.at(-1) as [string, { detail: string }])[1].detail,
    /pending\.$/,
  );
});

test("turning on full-auto warns about the sweep it triggers, and confirming writes", async () => {
  const events: string[] = [];
  const { view } = await openPanel(autonomyClient(events), deps({}, events));
  responses.showWarningMessage.push("Enable and sweep");

  events.length = 0;
  await view.__receive({ type: "patch", path: "workflow.full_auto", value: true });

  const [title, options, button] = recorded.showWarningMessage.at(-1) as
    [string, { modal: boolean; detail: string }, string];
  assert.equal(title, "Turn on full-auto?");
  assert.equal(options.modal, true);
  assert.equal(
    options.detail,
    "(Slop warning) This option is intended primarily for tests and is likely to create"
      + " lower-quality results than human-in-the-loop work.\n"
      + "With this option on, agents may promote targets, enable newly proposed guidance"
      + " (lessons already pending are not activated), edit flagged verified nodes, clear"
      + " own flags, resume blocked or completed targets, accept a blocked result or an"
      + " incomplete report's remainder, edit targets without your accept, and mark any"
      + " target completed. Across this project, enabling agent flag clearing clears each own flag"
      + " whose current concern has a passing review. Nodes may promote where their remaining flags and dependencies allow.",
  );
  assert.equal(button, "Enable and sweep");
  assert.deepEqual(events, [
    "patch:workflow.full_auto=true",
    "invalidate",
    "fast-settings",
    "schedule",
  ]);
});

test("cancelling the full-auto confirm writes nothing and restores the shown settings", async () => {
  const events: string[] = [];
  const { view } = await openPanel(autonomyClient(events), deps({}, events));
  responses.showWarningMessage.push(undefined);

  events.length = 0;
  await view.__receive({ type: "patch", path: "workflow.full_auto", value: true });

  assert.deepEqual(events, ["fast-settings"]);
});

test("full-auto skips the sweep warning when clearing is already effective", async () => {
  const events: string[] = [];
  const client = autonomyClient(events, { workflow: { auto_flag_clearing: true } });
  const { view } = await openPanel(client, deps({}, events));

  events.length = 0;
  await view.__receive({ type: "patch", path: "workflow.full_auto", value: true });

  assert.equal(recorded.showWarningMessage.length, 0, "nothing new to warn about");
  assert.deepEqual(events, [
    "patch:workflow.full_auto=true",
    "invalidate",
    "fast-settings",
    "schedule",
  ]);
});

test("enabling the agent-clearing leaf under full-auto does not promise a sweep", async () => {
  const events: string[] = [];
  const client = autonomyClient(events, { workflow: { full_auto: true, auto_flag_clearing: false } });
  const { view } = await openPanel(client, deps({}, events));
  events.length = 0;
  await view.__receive({ type: "patch", path: "workflow.auto_flag_clearing", value: true });
  assert.equal(recorded.showWarningMessage.length, 0);
  assert.ok(events.includes("patch:workflow.auto_flag_clearing=true"));
});

test("a settings read that fails still warns before full-auto sweeps", async () => {
  // The patch does not depend on this read, and the server sweeps on the real
  // effective rise regardless of it — so a read blip must not be the thing
  // that turns a bulk graph sweep silent.
  const events: string[] = [];
  const client = autonomyClient(events, { settingsFails: true });
  const { view } = await openPanel(client, deps({}, events));
  responses.showWarningMessage.push("Enable and sweep");

  events.length = 0;
  await view.__receive({ type: "patch", path: "workflow.full_auto", value: true });

  assert.equal(recorded.showWarningMessage.length, 1, "the unreadable state still warns");
  assert.equal((recorded.showWarningMessage[0] as [string])[0], "Turn on full-auto?");
  assert.deepEqual(
    events,
    ["patch:workflow.full_auto=true", "invalidate", "fast-settings", "schedule"],
    "confirming still writes",
  );
});

test("the autonomy confirms fire only on the rise, never on turning a knob off", async () => {
  const events: string[] = [];
  const { view } = await openPanel(autonomyClient(events), deps({}, events));

  events.length = 0;
  await view.__receive({ type: "patch", path: "workflow.auto_guidance", value: false });
  await view.__receive({ type: "patch", path: "workflow.full_auto", value: false });

  assert.equal(recorded.showWarningMessage.length, 0);
  assert.deepEqual(events, [
    "patch:workflow.auto_guidance=false",
    // The umbrella affects readiness in either direction; the guidance leaf
    // affects it in neither.
    "patch:workflow.full_auto=false",
    "invalidate",
    "fast-settings",
    "schedule",
  ]);
});

test("the autonomy umbrella invalidates readiness exactly as the leaf it raises does", async () => {
  const events: string[] = [];
  const client = {
    ...fastClient(events),
    patchSetting: async (path: string) => { events.push(`patch:${path}`); return resolved; },
  } as unknown as BackendClient;
  const { view } = await openPanel(client, deps({}, events));
  responses.showWarningMessage.push("Enable and sweep", "Enable and sweep");

  const trail = ["invalidate", "fast-settings", "schedule"];
  events.length = 0;
  await view.__receive({ type: "patch", path: "workflow.auto_flag_clearing", value: true });
  assert.deepEqual(events, ["patch:workflow.auto_flag_clearing", ...trail]);

  events.length = 0;
  await view.__receive({ type: "patch", path: "workflow.full_auto", value: true });
  assert.deepEqual(events, ["patch:workflow.full_auto", ...trail]);
});

test("a reset that sweeps shows the notice a write that sweeps shows", async () => {
  const swept = { ...resolved, agent_flag_clearing_sweep: { cleared: ["A", "B"] } };
  const client = {
    ...fastClient(),
    patchSetting: async () => swept,
    resetSetting: async () => swept,
  } as unknown as BackendClient;
  const { view } = await openPanel(client, deps());
  responses.showWarningMessage.push("Enable and sweep");

  await view.__receive({ type: "patch", path: "workflow.full_auto", value: true });
  await view.__receive({ type: "reset", path: "workflow.full_auto", scope: "project" });

  assert.deepEqual(recorded.showInformationMessage, [
    ["Cleared 2 flag(s) from standing review judgments: A, B"],
    ["Cleared 2 flag(s) from standing review judgments: A, B"],
  ]);
});

test("a reset that sweeps nothing shows no notice", async () => {
  const client = {
    ...fastClient(),
    resetSetting: async () => ({ ...resolved, agent_flag_clearing_sweep: { cleared: [] } }),
  } as unknown as BackendClient;
  const { view } = await openPanel(client, deps());

  await view.__receive({ type: "reset", path: "workflow.full_auto", scope: "project" });
  await view.__receive({ type: "reset", path: "workflow.max_rounds", scope: "project" });

  assert.deepEqual(recorded.showInformationMessage, []);
});

test("staffing and AO writes schedule readiness convergence without SSE", async () => {
  const events: string[] = [];
  const client = {
    ...fastClient(events),
    patchSetting: async (path: string) => { events.push(`patch:${path}`); return resolved; },
    setAssistantOrchestrator: async () => { events.push("assistant-orchestrator"); return resolved; },
  } as unknown as BackendClient;
  const { view } = await openPanel(client, deps({}, events));

  events.length = 0;
  await view.__receive({ type: "staff-patch", patch: { calculator: { model: "opus" } } });
  assert.deepEqual(events, ["patch:staff", "invalidate", "fast-settings", "schedule"]);

  events.length = 0;
  await view.__receive({ type: "assistant-orchestrator", value: "joint" });
  assert.deepEqual(events, ["assistant-orchestrator", "invalidate", "fast-settings", "schedule"]);
});

test("the Provider row runs the switch, not the generic patch", async () => {
  // The generic patch writes the leaf alone: the outgoing harness keeps its
  // artifacts and the incoming one is never configured.
  const calls: unknown[] = [];
  const client = {
    ...fastClient(),
    patchSetting: async (path: string, value: unknown) => {
      calls.push({ call: "patchSetting", path, value });
      return resolved;
    },
    updateProvider: async (provider: string) => {
      calls.push({ call: "updateProvider", provider });
      return resolved;
    },
  } as unknown as BackendClient;
  const { view } = await openPanel(client, deps());

  await view.__receive({ type: "patch", path: "provider", value: "opencode" });
  assert.deepEqual(calls, [{ call: "updateProvider", provider: "opencode" }]);
});

test("a failed provider switch reports the daemon's error and re-renders", async () => {
  const events: string[] = [];
  const client = {
    ...fastClient(events),
    updateProvider: async () => {
      events.push("updateProvider");
      throw new Error("the outgoing harness's artifacts are locked");
    },
  } as unknown as BackendClient;
  const { view } = await openPanel(client, deps({}, events));

  events.length = 0;
  await view.__receive({ type: "patch", path: "provider", value: "opencode" });
  assert.deepEqual(events, ["updateProvider", "fast-settings"]);
  assert.deepEqual(recorded.showErrorMessage.map(args => args[0]), [
    "Failed to set the OpenPhysics provider: the outgoing harness's artifacts are locked",
  ]);
});

test("a provider switch shows its setup's result as soon as it answers, ahead of the refresh", async () => {
  const events: string[] = [];
  const client = {
    ...fastClient(events),
    updateProvider: async () => {
      events.push("updateProvider");
      return {
        ...resolved.effective,
        provider_setup: {
          results: [{
            action_id: "configure_opencode",
            message: "Configured OpenCode for this project.",
            changed_files: ["/project/.opencode/opencode.json"],
            metadata: {},
          }],
          error: null,
        },
      };
    },
  } as unknown as BackendClient;
  const lines: string[] = [];
  const { view } = await openPanel(client, deps({}, events), (line) => lines.push(line));
  const window = vscodeMock.window as unknown as Record<string, (...args: unknown[]) => unknown>;
  const info = window.showInformationMessage;
  window.showInformationMessage = (...args) => { events.push("notification"); return info(...args); };
  try {
    events.length = 0;
    await view.__receive({ type: "patch", path: "provider", value: "opencode" });
  } finally {
    window.showInformationMessage = info;
  }
  assert.deepEqual(events, ["updateProvider", "notification", "invalidate", "fast-settings", "schedule"]);
  assert.deepEqual(recorded.showInformationMessage, [["Configured OpenCode for this project.", "Open details"]]);
  assert.deepEqual(lines, [
    "OpenPhysics provider setup action configure_opencode: Configured OpenCode for this project.",
    "Files written or removed:",
    "  /project/.opencode/opencode.json",
  ]);
});

test("a provider switch whose setup did not complete warns and appends its line, ahead of the refresh", async () => {
  const events: string[] = [];
  const client = {
    ...fastClient(events),
    updateProvider: async () => {
      events.push("updateProvider");
      return { ...resolved.effective, provider_setup: { results: [], error: ".mcp.json is not JSON." } };
    },
  } as unknown as BackendClient;
  const lines: string[] = [];
  const { view } = await openPanel(client, deps({}, events), (line) => lines.push(line));
  const window = vscodeMock.window as unknown as Record<string, (...args: unknown[]) => unknown>;
  const warning = window.showWarningMessage;
  window.showWarningMessage = (...args) => { events.push("notification"); return warning(...args); };
  try {
    events.length = 0;
    await view.__receive({ type: "patch", path: "provider", value: "claude_code" });
  } finally {
    window.showWarningMessage = warning;
  }
  assert.deepEqual(events, ["updateProvider", "notification", "invalidate", "fast-settings", "schedule"]);
  assert.deepEqual(recorded.showWarningMessage, [[
    "The provider changed, but its setup did not complete: .mcp.json is not JSON.",
  ]]);
  assert.deepEqual(lines, ["OpenPhysics provider switch: the setup did not complete: .mcp.json is not JSON."]);
});

test("a fresh OpenCode subagent row offers the free-text model input", async () => {
  // No candidate list and nothing stored: the input is the whole surface, so
  // it renders anyway. Effort has no control at all — OpenCode's renderer
  // omits it.
  const staff = [
    { uid: "main-1", slot: "main", enabled: true, roles: ["assistant", "orchestrator"], model: null, effort: null },
    { uid: "sub-scout", slot: "subagent", enabled: true, roles: ["scout"], model: null, effort: null },
  ];
  const staffed = { ...resolved, effective: { ...resolved.effective, staff } };
  const view = await openSettingsDom({ resolved: staffed });
  view.dispatch({
    type: "settings-fast",
    resolved: staffed,
    mustBeMain: [],
    modelCandidates: [],
    effortCandidates: [],
    activeProvider: "opencode",
  });
  view.click('[data-group="staffing"]');

  const input = view.need<HTMLInputElement>('[data-uid="sub-scout"] input[data-staff="model"]');
  assert.equal(input.value, "");
  assert.equal(view.query('[data-uid="sub-scout"] [data-staff-select="effort"]'), null);
  assert.equal(view.query('[data-uid="sub-scout"] [data-staff="effort"]'), null);
  assert.doesNotMatch(view.need('[data-uid="sub-scout"]').textContent!, /effort/);

  view.edit('[data-uid="sub-scout"] input[data-staff="model"]', "anthropic/claude-opus-5");
  assert.deepEqual(view.postedOf("staff-patch").map(message => message.patch), [
    { scout: { model: "anthropic/claude-opus-5" } },
  ]);
  view.close();
});

test("a staffing write carries the member patch and nothing else", async () => {
  const sent: unknown[] = [];
  const client = {
    ...fastClient(),
    patchSetting: async (path: string, value: unknown, scope: string) => {
      sent.push({ path, value, scope });
      return resolved;
    },
  } as unknown as BackendClient;
  const { view } = await openPanel(client, deps());

  await view.__receive({ type: "staff-patch", patch: { curator: { effort: "high" } } });
  assert.deepEqual(sent, [{ path: "staff", value: { curator: { effort: "high" } }, scope: "project" }]);
});

test("a failed staffing write resyncs the cache the webview has already moved", async () => {
  const events: string[] = [];
  const client = {
    ...fastClient(events),
    patchSetting: async () => { events.push("patch"); throw new Error("daemon refused"); },
  } as unknown as BackendClient;
  const { view } = await openPanel(client, deps({}, events));

  events.length = 0;
  await view.__receive({ type: "staff-patch", patch: { curator: { effort: "high" } } });
  // The refresh, and no host-state invalidation: nothing was written.
  assert.deepEqual(events, ["patch", "fast-settings"]);
});

test("two staffing commits before any refresh post two patches and both stick", async () => {
  // The lost-update regression: `commitStaff` used to rebuild the whole roster
  // from a cache only `settings-fast` refreshes, so the second commit resubmitted
  // the first knob's old value.
  const staff = [
    { uid: "main-1", slot: "main", enabled: true, roles: ["assistant", "orchestrator"], model: null, effort: null },
    { uid: "sub-calc", slot: "subagent", enabled: true, roles: ["calculator"], model: null, effort: null },
    { uid: "sub-curator", slot: "subagent", enabled: true, roles: ["curator"], model: null, effort: null },
  ];
  const staffed = { ...resolved, effective: { ...resolved.effective, provider: "claude_code", staff } };
  const view = await openSettingsDom({ resolved: staffed });
  // The harness's own frame carries no dropdown candidates; a staffing row
  // renders a control only for a dimension the provider advertises.
  view.dispatch({
    type: "settings-fast",
    resolved: staffed,
    mustBeMain: [],
    modelCandidates: ["opus", "fable"],
    effortCandidates: ["low", "high"],
    activeProvider: "claude_code",
  });
  view.click('[data-group="staffing"]');

  view.edit('[data-uid="sub-calc"] [data-staff-select="model"]', "fable");
  view.edit('[data-uid="sub-curator"] [data-staff-select="effort"]', "high");

  assert.deepEqual(
    view.postedOf("staff-patch").map(message => message.patch),
    [{ calculator: { model: "fable" } }, { curator: { effort: "high" } }],
  );

  // The cache moved with each commit, so a re-render with no `settings-fast` in
  // between shows both edits.
  view.click('[data-group="workflow"]');
  view.click('[data-group="staffing"]');
  assert.equal(view.need<HTMLSelectElement>('[data-uid="sub-calc"] [data-staff-select="model"]').value, "fable");
  assert.equal(view.need<HTMLSelectElement>('[data-uid="sub-curator"] [data-staff-select="effort"]').value, "high");
  view.close();
});

test("capability install start invalidates, prepares fast state, and schedules without SSE", async () => {
  const events: string[] = [];
  const client = {
    ...fastClient(events),
    installCapability: async () => { events.push("install"); return { ok: true, started: true, message: "Installing" }; },
  } as unknown as BackendClient;
  const { view } = await openPanel(client, deps({}, events));
  events.length = 0;
  await view.__receive({ type: "install_capability", capabilityId: "sympy" });
  assert.deepEqual(events, ["install", "invalidate", "fast-settings", "schedule"]);
});

test("successful pending acceptance conservatively schedules despite a replaced pending edit", async () => {
  const events: string[] = [];
  let fields: Record<string, unknown> = { "logging.profile": "verbose" };
  const client = {
    ...fastClient(events),
    getPendingConfigEdit: async () => {
      events.push(`pending:${Object.keys(fields)[0]}`);
      return { pending_edit: { fields } };
    },
    resolvePendingConfigEdit: async () => {
      events.push("resolve");
      // Another writer can replace the staged patch after any hypothetical
      // pre-read. The response has no applied-path list, so success must not
      // rely on the observed snapshot.
      fields = { "capabilities.git.user_email": "ada@example.test" };
      return { ok: true, accepted: true };
    },
  } as unknown as BackendClient;
  const { view } = await openPanel(client, deps({}, events));

  events.length = 0;
  await view.__receive({ type: "resolve-pending-edit", accept: true, editToken: "tok-shown", paths: ["logging.profile"] });
  assert.deepEqual(events, [
    "resolve",
    "invalidate",
    "fast-settings",
    "pending:capabilities.git.user_email",
    "schedule",
  ]);
});

test("successful pending acceptance still schedules when the post-accept pending read fails", async () => {
  const events: string[] = [];
  const client = {
    ...fastClient(events),
    getPendingConfigEdit: async () => {
      events.push("pending-failed");
      throw new Error("transient pending read failure");
    },
    resolvePendingConfigEdit: async () => {
      events.push("resolve");
      return { ok: true, accepted: true };
    },
  } as unknown as BackendClient;
  const { view } = await openPanel(client, deps({}, events));
  events.length = 0;
  await view.__receive({ type: "resolve-pending-edit", accept: true, editToken: "tok-shown", paths: ["logging.profile"] });
  assert.deepEqual(events, ["resolve", "invalidate", "fast-settings", "pending-failed", "schedule"]);
});

test("Accept and Reject name the setting and token the block was drawn with", async () => {
  const view = await openSettingsDom({ resolved });
  view.dispatch(proposalFrame({ "workflow.max_rounds": 6 }));
  view.click('[data-group="workflow"]');
  view.click('[data-pending="accept"]');
  const [accept] = view.postedOf("resolve-pending-edit");
  view.dispatch({ type: "resolve-ended", requestId: accept.requestId });
  view.click('[data-pending="reject"]');
  const messages = view.postedOf("resolve-pending-edit");
  assert.deepEqual(messages.map(({ requestId, ...message }) => message), [
    { type: "resolve-pending-edit", accept: true, editToken: "tok-shown", paths: ["workflow.max_rounds"] },
    { type: "resolve-pending-edit", accept: false, editToken: "tok-shown", paths: ["workflow.max_rounds"] },
  ]);
  assert.equal(typeof messages[0].requestId, "string");
  assert.notEqual(messages[0].requestId, messages[1].requestId);
  view.close();
});

test("a refused accept or reject of the staged edit is shown and the edit is read again", async () => {
  const events: string[] = [];
  const sent: unknown[][] = [];
  const client = {
    ...fastClient(events),
    getPendingConfigEdit: async () => {
      events.push("pending");
      return { pending_edit: { fields: { "workflow.max_rounds": 7 }, edit_token: "tok-later" } };
    },
    resolvePendingConfigEdit: async (...args: unknown[]) => {
      sent.push(args);
      return { ok: false, errors: ["The staged settings changed since they were shown."] };
    },
  } as unknown as BackendClient;
  const { view } = await openPanel(client, deps({}, events));

  for (const accept of [true, false]) {
    events.length = 0;
    await view.__receive({ type: "resolve-pending-edit", accept, editToken: "tok-shown", paths: ["workflow.max_rounds"], requestId: String(accept) });
    assert.deepEqual(posts("resolve-ended").at(-1), { type: "resolve-ended", requestId: String(accept) });
    assert.ok(events.includes("pending"), "the staged edit is read again");
    assert.equal(events.includes("invalidate"), false, "nothing was applied");
  }
  assert.deepEqual(sent, [[true, "tok-shown", ["workflow.max_rounds"]], [false, "tok-shown", ["workflow.max_rounds"]]]);
  assert.deepEqual(recorded.showWarningMessage.slice(-2).map((args) => args[0]), [
    "Could not apply the proposed change: The staged settings changed since they were shown.",
    "Could not reject the proposed change: The staged settings changed since they were shown.",
  ]);
});

test("same-view fast refresh publication is owned by the latest request", async () => {
  const older = deferred<typeof resolved>();
  const newer = deferred<typeof resolved>();
  let calls = 0;
  const client = {
    ...fastClient(),
    getSettingsResolved: async () => {
      calls += 1;
      if (calls === 1) {
        return resolved;
      }
      return calls === 2 ? older.promise : newer.promise;
    },
  } as unknown as BackendClient;
  const { panel } = await openPanel(client);
  const before = posts("settings-fast").length;

  const first = panel.refresh();
  await new Promise<void>((resolve) => queueMicrotask(resolve));
  const second = panel.refresh();
  newer.resolve({
    ...resolved,
    effective: { ...resolved.effective, provider: "newer" },
  });
  await second;
  older.resolve({
    ...resolved,
    effective: { ...resolved.effective, provider: "older" },
  });
  await first;

  const updates = posts("settings-fast").slice(before);
  assert.equal(updates.length, 1);
  assert.equal((updates[0].resolved as { effective: { provider: string } }).effective.provider, "newer");
});

test("late fast results are suppressed after panel disposal", async () => {
  const slow = deferred<typeof resolved>();
  const client = {
    ...fastClient(),
    getSettingsResolved: async () => slow.promise,
  } as unknown as BackendClient;
  resetVscodeMock();
  const panel = new SettingsPanel(
    { extensionUri: vscodeMock.Uri.file("/extension") } as never,
    async () => client,
    () => undefined,
    deps(),
  );
  const opening = panel.open();
  const view = recorded.webviewPanels.at(-1)!;
  view.dispose();
  slow.resolve(resolved);
  await opening;
  assert.equal(posts("settings-fast").length, 0);
});

test("late host results are suppressed after panel disposal", async () => {
  const slow = deferred<unknown>();
  resetVscodeMock();
  const panel = new SettingsPanel(
    { extensionUri: vscodeMock.Uri.file("/extension") } as never,
    async () => fastClient(),
    () => undefined,
    {
      hostStateProvider: () => host({ loading: true, current: false }),
      ensureHostState: () => slow.promise as Promise<never>,
      rescanHostState: async () => undefined,
      invalidateHostState: () => undefined,
      scheduleHostState: () => undefined,
    },
  );
  const opening = panel.open();
  const view = recorded.webviewPanels.at(-1)!;
  view.dispose();
  slow.resolve(undefined);
  await opening;
  assert.equal(posts("host-result").length, 0);
  assert.equal(posts("host-loading").length, 0);
});

test("Settings has no direct slow HTTP calls and exposes the shell publication contract", () => {
  const source = fs.readFileSync(
    path.join(process.cwd(), "src", "panels", "settingsPanel.ts"),
    "utf8",
  );
  assert.doesNotMatch(source, /client\.readiness\s*\(/);
  assert.doesNotMatch(source, /client\.capabilities\s*\(/);
  assert.match(source, /public publishHostState\(/);
  assert.match(source, /settings-fast/);
  assert.match(source, /host-loading/);
  assert.match(source, /host-result/);
  assert.match(source, /host-error/);
  assert.match(source, /host-disconnected/);
});

test("the Automation group renders its autonomy leaves under one subsection heading", async () => {
  const { view } = await openPanel();
  const dom = mountWebview(view);
  dom.window.dispatchEvent(new dom.window.MessageEvent("message", {
    data: { type: "settings-fast", resolved, mustBeMain: [] },
  }));
  (dom.window.document.querySelector('[data-group="automation"]') as HTMLElement).click();

  const rows = dom.window.document.getElementById("rows")!;
  const headings = [...rows.querySelectorAll(".subsection")].map(el => el.textContent);
  assert.deepEqual(headings, ["Autonomy"], "one heading, opened once for the run");

  // The heading precedes the five leaves and nothing else follows them, so the
  // family reads as a block rather than as knobs scattered through the group.
  const order = [...rows.children].map(el =>
    el.classList.contains("subsection") ? "#" : el.getAttribute("data-path"),
  );
  assert.deepEqual(order.slice(order.indexOf("#")), [
    "#",
    "workflow.auto_target",
    "workflow.auto_guidance",
    "workflow.auto_node_edits",
    "workflow.auto_flag_clearing",
    "workflow.full_auto",
  ]);

  // The curation threshold leads the group, above the heading: it tunes a
  // suggestion, not a decision delegated.
  assert.deepEqual(order.slice(0, order.indexOf("#")), ["curator.poke_when_approved_prenodes_exceeds"]);

  // The flag-repair row sits with the workflow settings, beside the Digester's
  // switches: it is a scope on one flagged node, not a decision delegated.
  (dom.window.document.querySelector('[data-group="workflow"]') as HTMLElement).click();
  const workflowPaths = [...rows.children].map(el => el.getAttribute("data-path"));
  assert.equal(rows.querySelectorAll(".subsection").length, 0);
  assert.ok(workflowPaths.includes("workflow.flag_repair_mode"));
  assert.ok(workflowPaths.includes("digester.notes_enabled"));
  assert.ok(workflowPaths.includes("digester.emit_prenodes"));
});

test("the rail lists the groups in order and offers no empty group", async () => {
  const { view } = await openPanel();
  const dom = mountWebview(view);
  dom.window.dispatchEvent(new dom.window.MessageEvent("message", {
    data: { type: "settings-fast", resolved, mustBeMain: [] },
  }));
  const rail = [...dom.window.document.querySelectorAll("#rail [data-group]")].map(el => el.getAttribute("data-group"));
  assert.equal(dom.window.document.querySelector("#group-title")?.textContent, "Staffing");
  assert.deepEqual(rail, [
    "staffing", "workflow", "capabilities", "integration", "automation", "readiness", "diagnostics", "advanced",
  ]);
});

test("the auto-target switch says every sign-off it delegates", async () => {
  const { view } = await openPanel();
  const dom = mountWebview(view);
  dom.window.dispatchEvent(new dom.window.MessageEvent("message", {
    data: { type: "settings-fast", resolved, mustBeMain: [] },
  }));
  (dom.window.document.querySelector('[data-group="automation"]') as HTMLElement).click();

  const help = dom.window.document.querySelector('[data-path="workflow.auto_target"] .help');
  assert.equal(
    help?.textContent,
    "— Agents may ready and activate draft targets themselves, resume a blocked or"
      + " completed target, accept a blocked result or an incomplete report's remainder,"
      + " mark any target completed (leaving its confirmation to you), and edit a target"
      + " without your accept; these decisions are otherwise yours.",
  );
});

test("the agent-node-edits switch says what it lets an agent delete", async () => {
  const { view } = await openPanel();
  const dom = mountWebview(view);
  dom.window.dispatchEvent(new dom.window.MessageEvent("message", {
    data: { type: "settings-fast", resolved, mustBeMain: [] },
  }));
  (dom.window.document.querySelector('[data-group="automation"]') as HTMLElement).click();

  const help = dom.window.document.querySelector('[data-path="workflow.auto_node_edits"] .help');
  assert.ok(
    help?.textContent?.includes(
      "A repair delete removes the dependency from each dependent and adds an own flag to direct stable dependents that lack one.",
    ),
    help?.textContent ?? "no help on the agent-node-edits row",
  );
});

test("the round budget's row says what 0 does", async () => {
  const { view } = await openPanel();
  const dom = mountWebview(view);
  dom.window.dispatchEvent(new dom.window.MessageEvent("message", {
    data: { type: "settings-fast", resolved, mustBeMain: [] },
  }));
  (dom.window.document.querySelector('[data-group="workflow"]') as HTMLElement).click();

  const help = dom.window.document.querySelector('[data-path="workflow.max_rounds"] .help');
  assert.equal(
    help?.textContent,
    "— The most Author–Critic rounds a loop can run. At 0, the loop skips Critic"
      + " rounds and the target completes when marked completed. Unjudged results can"
      + " then be curated. A standing failing verdict still blocks curation.",
  );
});

test("the curation poke's label counts the prenodes awaiting curation", async () => {
  const { view } = await openPanel();
  const dom = mountWebview(view);
  dom.window.dispatchEvent(new dom.window.MessageEvent("message", {
    data: { type: "settings-fast", resolved, mustBeMain: [] },
  }));
  (dom.window.document.querySelector('[data-group="automation"]') as HTMLElement).click();

  const label = dom.window.document.querySelector(
    '[data-path="curator.poke_when_approved_prenodes_exceeds"] .label',
  );
  assert.equal(label?.textContent, "Curation: suggest when prenodes awaiting curation exceed");
});

test("staffing model note shows only when a dropdown is actually offered", async () => {
  const { view } = await openPanel();
  const dom = mountWebview(view);
  const dispatch = (data: Record<string, unknown>) => dom.window.dispatchEvent(
    new dom.window.MessageEvent("message", { data }),
  );
  const rows = () => dom.window.document.getElementById("rows")!;
  const modelNote = () => Array.from(rows().querySelectorAll("p.muted")).find(
    (paragraph) => paragraph.textContent ===
      "Select a model from the dropdown list or select Other… to write any model string your provider accepts.",
  );
  const staff = [
    { uid: "main-1", slot: "main", enabled: true, roles: ["assistant"], model: null, effort: null },
    { uid: "sub-1", slot: "subagent", enabled: true, roles: ["curator"], model: null, effort: null },
  ];
  const staffed = { ...resolved, effective: { ...resolved.effective, provider: "claude_code", staff } };

  // Candidates present + a subagent row: the note accompanies the dropdown.
  dispatch({
    type: "settings-fast",
    resolved: staffed,
    mustBeMain: [],
    modelCandidates: ["opus", "fable"],
    effortCandidates: [],
    activeProvider: "claude_code",
  });
  (dom.window.document.querySelector('[data-group="staffing"]') as HTMLElement).click();
  assert.equal(modelNote()?.querySelector("em")?.textContent, "Other…");

  // No candidates (Codex): no dropdown, so no note about one.
  dispatch({
    type: "settings-fast",
    resolved: { ...staffed, effective: { ...staffed.effective, provider: "codex" } },
    mustBeMain: [],
    modelCandidates: [],
    effortCandidates: [],
    activeProvider: "codex",
  });
  assert.equal(modelNote(), undefined);

  // Candidates but no subagent row: nowhere the note applies.
  dispatch({
    type: "settings-fast",
    resolved: { ...resolved, effective: { ...resolved.effective, provider: "claude_code", staff: [staff[0]] } },
    mustBeMain: [],
    modelCandidates: ["opus"],
    effortCandidates: [],
    activeProvider: "claude_code",
  });
  assert.equal(modelNote(), undefined);
  dom.window.close();
});

test("effort dropdown follows the row's model where the provider lists efforts per model", async () => {
  const staff = [
    { uid: "main-1", slot: "main", enabled: true, roles: ["assistant", "orchestrator"], model: null, effort: null },
    { uid: "sub-calc", slot: "subagent", enabled: true, roles: ["calculator"], model: "gpt-5.5", effort: null },
    { uid: "sub-curator", slot: "subagent", enabled: true, roles: ["curator"], model: null, effort: null },
  ];
  const staffed = { ...resolved, effective: { ...resolved.effective, staff } };
  const view = await openSettingsDom({ resolved: staffed });
  view.dispatch({
    type: "settings-fast",
    resolved: staffed,
    mustBeMain: [],
    modelCandidates: ["gpt-6-astra", "gpt-5.5"],
    effortCandidates: ["low", "medium", "high", "xhigh"],
    effortCandidatesByModel: {
      "gpt-6-astra": ["low", "medium", "high", "xhigh", "max", "ultra"],
      "gpt-5.5": ["low", "medium", "high", "xhigh"],
    },
    activeProvider: "codex",
  });
  view.click('[data-group="staffing"]');
  const options = (uid: string) =>
    Array.from(view.need<HTMLSelectElement>(`[data-uid="${uid}"] [data-staff-select="effort"]`).options).map(o => o.value);

  // A listed model offers its own levels; an inherited model offers the flat list.
  assert.deepEqual(options("sub-calc"), ["", "low", "medium", "high", "xhigh"]);
  assert.deepEqual(options("sub-curator"), ["", "low", "medium", "high", "xhigh"]);

  // Switching the model re-renders the row so the effort list follows at once.
  view.edit('[data-uid="sub-calc"] [data-staff-select="model"]', "gpt-6-astra");
  assert.deepEqual(options("sub-calc"), ["", "low", "medium", "high", "xhigh", "max", "ultra"]);
  assert.deepEqual(view.postedOf("staff-patch").map(message => message.patch), [{ calculator: { model: "gpt-6-astra" } }]);
  view.close();
});

test("staffing preset select applies a whole layout and reflects the roster's match", async () => {
  const staff = [
    { uid: "main-1", slot: "main", enabled: true, roles: ["assistant", "orchestrator"], model: null, effort: null },
    { uid: "sub-calc", slot: "subagent", enabled: true, roles: ["calculator"], model: null, effort: null },
  ];
  const staffed = { ...resolved, effective: { ...resolved.effective, staff } };
  const view = await openSettingsDom({ resolved: staffed });
  const presets = [
    { id: "economy", label: "Economy", description: "cheap", assignments: { calculator: { model: "gpt-5.6-sol", effort: "high" } } },
    { id: "balanced", label: "Balanced", assignments: { calculator: { model: "gpt-6-astra", effort: "high" } } },
  ];
  view.dispatch({
    type: "settings-fast",
    resolved: staffed,
    mustBeMain: [],
    modelCandidates: ["gpt-6-astra", "gpt-5.6-sol"],
    effortCandidates: ["low", "medium", "high", "xhigh"],
    staffingPresets: presets,
    staffingPresetCurrent: null,
    activeProvider: "codex",
  });
  view.click('[data-group="staffing"]');
  const select = () => view.need<HTMLSelectElement>("[data-staff-preset]");
  assert.deepEqual(Array.from(select().options).map(o => o.value), ["", "economy", "balanced"]);
  assert.equal(select().value, "", "a seeded roster matches no preset");

  view.edit("[data-staff-preset]", "balanced");
  assert.deepEqual(view.postedOf("staff-preset").map(message => message.preset), ["balanced"]);

  // The daemon reports the match; the select follows it on the next fast frame.
  view.dispatch({
    type: "settings-fast",
    resolved: staffed,
    mustBeMain: [],
    staffingPresets: presets,
    staffingPresetCurrent: "balanced",
    activeProvider: "codex",
  });
  view.click('[data-group="staffing"]');
  assert.equal(select().value, "balanced");
  view.close();
});


test("a staffing row carries a chip saying how the harness treats each value", async () => {
  const staff = [
    { uid: "main-1", slot: "main", enabled: true, roles: ["assistant", "orchestrator"], model: null, effort: null },
    { uid: "sub-calc", slot: "subagent", enabled: true, roles: ["calculator"], model: "sonnet", effort: "high" },
    { uid: "sub-coder", slot: "subagent", enabled: true, roles: ["coder"], model: "openai/gpt-5", effort: null },
  ];
  const staffed = { ...resolved, effective: { ...resolved.effective, provider: "opencode", staff } };
  const view = await openSettingsDom({ resolved: staffed });
  view.dispatch({
    type: "settings-fast",
    resolved: staffed,
    mustBeMain: [],
    modelCandidates: [],
    effortCandidates: [],
    activeProvider: "opencode",
    providerLabel: "OpenCode",
    modelEffortResolution: {
      "sub-calc": {
        slot: "subagent",
        roles: ["calculator"],
        model: { requested: "sonnet", status: "invalid", note: "a bare id." },
        effort: { requested: "high", status: "unsupported", note: "reaches nothing." },
      },
      "sub-coder": {
        slot: "subagent",
        roles: ["coder"],
        model: { requested: "openai/gpt-5", status: "exact", note: "verbatim." },
        effort: { requested: null, status: "unsupported", note: "reaches nothing." },
      },
    },
  });
  view.click('[data-group="staffing"]');
  const chip = (uid: string, field: string) =>
    view.query(`[data-uid="${uid}"] [data-compat="${field}"]`);

  assert.equal(chip("sub-calc", "model")?.textContent, "OpenCode cannot read this value");
  // A stored effort stays in view, so it can be cleared, and says it reaches nothing.
  assert.equal(view.need<HTMLInputElement>('[data-uid="sub-calc"] input[data-staff="effort"]').value, "high");
  assert.equal(chip("sub-calc", "effort")?.textContent, "no such setting in OpenCode");
  // `exact` renders no chip; a row with none is honoured exactly.
  assert.equal(chip("sub-coder", "model"), null);
  // An effort nobody set requests nothing: no control and no chip.
  assert.equal(chip("sub-coder", "effort"), null);
  assert.equal(view.query('[data-uid="sub-coder"] [data-staff="effort"]'), null);
  // The adapters' own `note` strings are diagnostics and are never rendered.
  assert.ok(!view.dom.window.document.body.innerHTML.includes("reaches nothing."));
  assert.match(
    view.need("#rows").textContent!,
    /A chip says how this harness treats the value\. A row with no chip is honoured exactly\./
  );
  view.close();
});

test("a value left at inherit carries no chip, and the chip key shows only beside a chip", async () => {
  const staff = [
    { uid: "main-1", slot: "main", enabled: true, roles: ["assistant", "orchestrator"], model: null, effort: null },
    { uid: "sub-a", slot: "subagent", enabled: true, roles: ["calculator"], model: null, effort: null },
  ];
  const staffed = { ...resolved, effective: { ...resolved.effective, provider: "claude_code", staff } };
  const view = await openSettingsDom({ resolved: staffed });
  view.dispatch({
    type: "settings-fast",
    resolved: staffed,
    mustBeMain: [],
    modelCandidates: ["opus"],
    effortCandidates: ["high"],
    activeProvider: "claude_code",
    providerLabel: "Claude Code",
    modelEffortResolution: {
      // A grade on a value nobody requested describes nothing on screen.
      "sub-a": {
        model: { requested: null, status: "advisory_only", note: "" },
        effort: { requested: null, status: "unsupported", note: "" },
      },
    },
  });
  view.click('[data-group="staffing"]');

  assert.equal(view.query('[data-uid="sub-a"] [data-staff-select="effort"]')?.tagName, "SELECT");
  assert.equal(view.query("[data-compat]"), null);
  assert.doesNotMatch(view.need("#rows").textContent!, /A chip says/);
  view.close();
});

test("the remaining chips render, and a base-default entry shape does not throw", async () => {
  const staff = [
    { uid: "main-1", slot: "main", enabled: true, roles: ["assistant", "orchestrator"], model: null, effort: null },
    { uid: "sub-a", slot: "subagent", enabled: true, roles: ["calculator"], model: "m", effort: "high" },
    { uid: "sub-b", slot: "subagent", enabled: true, roles: ["coder"], model: "m", effort: "high" },
  ];
  const staffed = { ...resolved, effective: { ...resolved.effective, staff } };
  const view = await openSettingsDom({ resolved: staffed });
  view.dispatch({
    type: "settings-fast",
    resolved: staffed,
    mustBeMain: [],
    modelCandidates: [],
    effortCandidates: [],
    activeProvider: "codex",
    providerLabel: "Codex",
    modelEffortResolution: {
      // The base default emits no `slot` and no `roles`; keying off either
      // would crash every harness that has not overridden resolve_model_effort.
      "sub-a": {
        model: { requested: "m", status: "advisory_only", note: "" },
        effort: { requested: "high", status: "approximate", note: "" },
      },
      "sub-b": {
        model: { requested: "m", status: "exact", note: "" },
        effort: { requested: "high", status: "exact", note: "" },
      },
    },
  });
  view.click('[data-group="staffing"]');
  const chip = (uid: string, field: string) =>
    view.query(`[data-uid="${uid}"] [data-compat="${field}"]`);

  assert.equal(chip("sub-a", "model")?.textContent, "advisory — written down, not enforced");
  assert.equal(chip("sub-a", "effort")?.textContent, "close match, not exact");
  assert.equal(chip("sub-b", "model"), null);
  assert.equal(chip("sub-b", "effort"), null);
  view.close();
});


test("the Python capability carries its own Rebuild environment control", async () => {
  let rebuilds = 0;
  let installs = 0;
  const pythonHost = (environment: Record<string, unknown>) =>
    host({
      readiness: { checks: [], overall_status: "ready" } as never,
      capabilities: [
        {
          capability_id: "python",
          environment,
          children: [{
            id: "sympy",
            display_name: "SymPy",
            active: false,
            available: false,
            venv_available: false,
            install_control: "install",
            install_state: null,
            install_message: "",
            env_probe_error: false,
            installable: true,
          }],
        },
      ] as never,
    });
  const client = {
    ...fastClient(),
    installCapability: async () => { installs += 1; return { ok: true, message: "Installing" }; },
    rebuildProjectEnvironment: async () => {
      rebuilds += 1;
      return { ok: true, started: true, message: "Rebuilding…" };
    },
  } as unknown as BackendClient;
  const { panel, view } = await openPanel(client);

  panel.publishHostState(
    pythonHost({ rebuildable: true, rebuild_state: "", rebuild_message: "" }),
  );
  const dom = mountWebview(view);
  const dispatch = (data: Record<string, unknown>) => dom.window.dispatchEvent(
    new dom.window.MessageEvent("message", { data }),
  );
  const rows = () => dom.window.document.getElementById("rows")!;
  dispatch({ type: "settings-fast", resolved, mustBeMain: [] });
  dispatch(posts("host-result").at(-1)!);
  (dom.window.document.querySelector('[data-group="capabilities"]') as HTMLElement).click();
  (rows().querySelector('[data-cap="python"]') as HTMLElement).click();

  // Its own control, beside Install and never folded into it.
  assert.ok(rows().querySelector("[data-rebuild-environment]"));
  assert.ok(rows().querySelector('[data-install="sympy"]'));

  await view.__receive({ type: "rebuild_environment" });
  assert.equal(rebuilds, 1);
  assert.equal(installs, 0, "the rebuild is not an install");

  // While it runs the button stays visible and disabled, so the state survives
  // a panel reopen.
  panel.publishHostState(
    pythonHost({ rebuildable: true, rebuild_state: "running", rebuild_message: "" }),
  );
  dispatch(posts("host-result").at(-1)!);
  assert.equal(rows().querySelector("[data-rebuild-environment]"), null);
  assert.match(rows().textContent!, /rebuilding/);

  // A failure names its own message.
  panel.publishHostState(
    pythonHost({
      rebuildable: true,
      rebuild_state: "failed",
      rebuild_message: "Rebuilt the project's Python environment. 1 package(s) could not be reinstalled: nowheel==2.0.0. The recorded list is at /p/.openphysics/venv-rebuild-packages.txt.",
    }),
  );
  dispatch(posts("host-result").at(-1)!);
  assert.match(rows().textContent!, /1 package\(s\) could not be reinstalled/);

  // Nothing to rebuild: no control, and Install is the one that applies.
  panel.publishHostState(
    pythonHost({ rebuildable: false, rebuild_state: "", rebuild_message: "" }),
  );
  dispatch(posts("host-result").at(-1)!);
  assert.equal(rows().querySelector("[data-rebuild-environment]"), null);
  assert.ok(rows().querySelector('[data-install="sympy"]'));
  dom.window.close();
});

test("a capability with no environment block renders no rebuild control", async () => {
  const { panel, view } = await openPanel();
  panel.publishHostState(
    host({
      readiness: { checks: [], overall_status: "ready" } as never,
      capabilities: [{ capability_id: "python" }] as never,
    }),
  );
  const dom = mountWebview(view);
  const dispatch = (data: Record<string, unknown>) => dom.window.dispatchEvent(
    new dom.window.MessageEvent("message", { data }),
  );
  const rows = () => dom.window.document.getElementById("rows")!;
  dispatch({ type: "settings-fast", resolved, mustBeMain: [] });
  dispatch(posts("host-result").at(-1)!);
  (dom.window.document.querySelector('[data-group="capabilities"]') as HTMLElement).click();
  (rows().querySelector('[data-cap="python"]') as HTMLElement).click();
  assert.equal(rows().querySelector("[data-rebuild-environment]"), null);
  dom.window.close();
});

// ---- the Readiness group ------------------------------------------------------

const FIX_ROUTING = {
  id: "codex.fix_mcp_routing",
  label: "Fix MCP Routing",
  provider: "codex",
  requires_confirmation: true,
};
const DISMISS = {
  id: "opencode.dismiss_coexistence",
  label: "Dismiss the OpenCode coexistence warnings",
  provider: "opencode",
  requires_confirmation: false,
};
const ROUTING_CHECK = {
  id: "mcp_routing",
  label: "MCP routing",
  status: "blocking",
  severity: "error",
  message: "Codex MCP entry points at another project.",
  setup_action_id: FIX_ROUTING.id,
  remedy: "Run Fix MCP Routing.",
};

function envelope(overrides: Record<string, unknown> = {}): never {
  return {
    project_root: "/project",
    provider: "codex",
    overall_status: "blocking",
    checks: [ROUTING_CHECK],
    setup_actions: [FIX_ROUTING, DISMISS],
    ...overrides,
  } as never;
}

function runs(): unknown[][] {
  return recorded.executeCommand.filter(([command]) => command === "openphysics.runProviderSetupAction");
}

function ends(): number {
  return posts("readiness-action-ended").length;
}

test("the host payload carries the envelope's checks and actions while current or stale, and none after a change of connection", async () => {
  const { panel } = await openPanel();
  panel.publishHostState(host({ readiness: envelope() }));
  const result = posts("host-result").at(-1)!;
  assert.deepEqual(result.readinessChecks, [ROUTING_CHECK]);
  assert.deepEqual(result.setupActions, [FIX_ROUTING, DISMISS]);

  panel.publishHostState(host({ current: false, stale: true, readiness: envelope() }));
  const stale = posts("host-loading").at(-1)!;
  assert.deepEqual(stale.readinessChecks, [ROUTING_CHECK]);
  assert.deepEqual(stale.setupActions, [FIX_ROUTING, DISMISS]);

  panel.publishHostState(host({
    connectionGeneration: "generation-2",
    epoch: 2,
    loading: true,
    current: false,
    stale: false,
    readiness: undefined,
  }));
  const transition = posts("host-loading").at(-1)!;
  assert.deepEqual(transition.readinessChecks, []);
  assert.deepEqual(transition.setupActions, []);

  panel.publishHostState(host({ readiness: { project_root: "/project", provider: "codex", overall_status: "ready" } as never }));
  const bare = posts("host-result").at(-1)!;
  assert.deepEqual(bare.readinessChecks, []);
  assert.deepEqual(bare.setupActions, []);
});

test("opens post readiness or setting focus before reads and send no setting focus for Project fields", async () => {
  const reads: number[][] = [];
  const client = {
    ...fastClient(),
    getSettingsResolved: async () => {
      reads.push([posts("focus-readiness").length, posts("focus-setting").length]);
      return resolved;
    },
  } as unknown as BackendClient;
  const { panel } = await openPanel(client);
  reads.length = 0;

  await panel.open(readinessFocus("mcp_routing"));
  assert.deepEqual(posts("focus-readiness"), [{ type: "focus-readiness", checkId: "mcp_routing" }]);
  await panel.open(readinessFocus());
  assert.deepEqual(posts("focus-readiness").at(-1), { type: "focus-readiness" });
  await panel.open("workflow.max_rounds");
  assert.deepEqual(posts("focus-setting"), [
    { type: "focus-setting", name: "workflow.max_rounds", group: "workflow", capabilityId: undefined },
  ]);
  await panel.open('"research_question"');
  assert.deepEqual(reads, [[1, 0], [2, 0], [2, 1], [2, 1]]);
});

test("a failed settings read still publishes Readiness and starts its host read while a side read waits", async () => {
  resetVscodeMock();
  let ensures = 0;
  const pending = deferred<undefined>();
  const sideRead = deferred<null>();
  const panel = new SettingsPanel(
    { extensionUri: vscodeMock.Uri.file("/extension") } as never,
    async () => ({
      ...fastClient(),
      getSettingsResolved: async () => { throw new Error("settings read failed"); },
      getPendingConfigEdit: () => sideRead.promise,
    } as unknown as BackendClient),
    () => undefined,
    {
      hostStateProvider: () => host({ readiness: envelope() }),
      ensureHostState: () => { ensures += 1; return pending.promise; },
      rescanHostState: async () => undefined,
      invalidateHostState: () => undefined,
      scheduleHostState: () => undefined,
    },
  );
  await assert.rejects(panel.open(), /settings read failed/);
  await recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });
  const hostPosts = recorded.posted.filter((m) => /^host-/.test(String((m as { type?: string }).type)));
  assert.equal(hostPosts.length, 1);
  assert.deepEqual((hostPosts[0] as Record<string, unknown>).readinessChecks, [ROUTING_CHECK]);
  assert.equal(ensures, 1);
  sideRead.resolve(null);
  pending.resolve(undefined);
});

async function readinessPanel(
  hostOverrides: Partial<HostState> = {},
  options: { noClient?: boolean } = {},
): Promise<{ panel: SettingsPanel; view: ReturnType<typeof makeWebviewPanel> }> {
  resetVscodeMock();
  const client = options.noClient ? undefined : fastClient();
  const panel = new SettingsPanel(
    { extensionUri: vscodeMock.Uri.file("/extension") } as never,
    async () => client,
    () => undefined,
    deps({ readiness: envelope(), ...hostOverrides }),
  );
  await panel.open();
  const view = recorded.webviewPanels.at(-1)!;
  await view.__receive({ type: "ready" });
  return { panel, view };
}

test("a run message for an offered action on a current state runs the command with its id", async () => {
  const { view } = await readinessPanel();
  await view.__receive({ type: "readiness-run-action", actionId: DISMISS.id });
  assert.deepEqual(runs(), [["openphysics.runProviderSetupAction", DISMISS.id]]);
  // Not marked as needing a confirmation: nothing is asked.
  assert.equal(recorded.showWarningMessage.length, 0);
  assert.equal(ends(), 1);
});

test("a run message is dropped, and answered at once, for an action not offered or a state not current", async () => {
  for (const [name, overrides, actionId] of [
    ["not offered", {}, "codex.not_offered"],
    ["no string", {}, 7],
    ["stale", { current: false, stale: true }, DISMISS.id],
    ["loading", { current: false, loading: true }, DISMISS.id],
  ] as Array<[string, Partial<HostState>, unknown]>) {
    const { view } = await readinessPanel(overrides);
    await view.__receive({ type: "readiness-run-action", actionId });
    assert.deepEqual(runs(), [], name);
    assert.equal(recorded.showWarningMessage.length, 0, name);
    assert.equal(ends(), 1, name);
  }
});

test("a run message is dropped while one runs and while the question of one is open", async () => {
  const { view } = await readinessPanel();
  const command = deferred<undefined>();
  responses.executeCommand.push(() => command.promise);
  const first = view.__receive({ type: "readiness-run-action", actionId: DISMISS.id });
  await new Promise<void>((resolve) => setImmediate(resolve));
  assert.equal(runs().length, 1);
  assert.equal(ends(), 0, "the run's end waits for the command");

  await view.__receive({ type: "readiness-run-action", actionId: DISMISS.id });
  assert.equal(runs().length, 1);
  assert.equal(ends(), 1, "the dropped message is answered at once");
  command.resolve(undefined);
  await first;
  assert.equal(ends(), 2);

  const question = deferred<string | undefined>();
  responses.showWarningMessage.push(question.promise);
  const asking = view.__receive({ type: "readiness-run-action", actionId: FIX_ROUTING.id });
  await new Promise<void>((resolve) => setImmediate(resolve));
  assert.equal(recorded.showWarningMessage.length, 1);
  await view.__receive({ type: "readiness-run-action", actionId: DISMISS.id });
  assert.equal(recorded.showWarningMessage.length, 1, "no second question");
  assert.equal(runs().length, 1, "nothing ran beside the open question");
  assert.equal(ends(), 3);
  question.resolve(undefined);
  await asking;
  assert.equal(ends(), 4);
});

test("with no client to be had, a run message still runs", async () => {
  const { view } = await readinessPanel({}, { noClient: true });
  await view.__receive({ type: "readiness-run-action", actionId: DISMISS.id });
  assert.deepEqual(runs(), [["openphysics.runProviderSetupAction", DISMISS.id]]);
  assert.equal(ends(), 1);
});

test("an action marked as needing confirmation asks a modal question naming it, and runs nothing when dismissed", async () => {
  const { view } = await readinessPanel();
  await view.__receive({ type: "readiness-run-action", actionId: FIX_ROUTING.id });
  assert.deepEqual(recorded.showWarningMessage, [["Run “Fix MCP Routing”?", { modal: true }, "Run"]]);
  assert.deepEqual(runs(), []);
  assert.equal(ends(), 1, "the end follows a dismissal");

  responses.showWarningMessage.push("Run");
  await view.__receive({ type: "readiness-run-action", actionId: FIX_ROUTING.id });
  assert.deepEqual(runs(), [["openphysics.runProviderSetupAction", FIX_ROUTING.id]]);
  assert.equal(ends(), 2);
});

test("a run's end follows a command that throws, and the next click runs", async () => {
  const { view } = await readinessPanel();
  responses.executeCommand.push(new Error("setup failed"));
  await view.__receive({ type: "readiness-run-action", actionId: DISMISS.id });
  assert.equal(runs().length, 1);
  assert.equal(ends(), 1);

  await view.__receive({ type: "readiness-run-action", actionId: DISMISS.id });
  assert.equal(runs().length, 2);
  assert.equal(ends(), 2);
});

test("a panel opened again during a run answers its page at once, and the run's end reaches it", async () => {
  const { panel, view } = await readinessPanel();
  const command = deferred<undefined>();
  responses.executeCommand.push(() => command.promise);
  const first = view.__receive({ type: "readiness-run-action", actionId: DISMISS.id });
  await new Promise<void>((resolve) => setImmediate(resolve));
  assert.equal(runs().length, 1);

  view.dispose();
  await panel.open();
  const reopened = recorded.webviewPanels.at(-1)!;
  assert.notEqual(reopened, view);
  await reopened.__receive({ type: "ready" });
  const from = recorded.posted.length;
  const endsSince = () => (recorded.posted.slice(from) as Array<{ type?: string }>)
    .filter((m) => m.type === "readiness-action-ended").length;

  await reopened.__receive({ type: "readiness-run-action", actionId: DISMISS.id });
  assert.equal(runs().length, 1);
  assert.equal(endsSince(), 1, "the new page is answered at once");

  command.resolve(undefined);
  await first;
  assert.equal(endsSince(), 2, "the run's own end reaches the new page");

  await reopened.__receive({ type: "readiness-run-action", actionId: DISMISS.id });
  assert.equal(runs().length, 2);
});

test("a panel opened cold with a focus delivers it, once ready, ahead of the first settings frame", async () => {
  resetVscodeMock();
  const panel = new SettingsPanel(
    { extensionUri: vscodeMock.Uri.file("/extension") } as never,
    async () => fastClient(),
    () => undefined,
    deps(),
  );
  await panel.open(readinessFocus("alpha"));
  await recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });
  const types = recorded.posted.map((m) => (m as { type: string }).type);
  assert.deepEqual(posts("focus-readiness"), [{ type: "focus-readiness", checkId: "alpha" }]);
  assert.ok(types.indexOf("focus-readiness") < types.indexOf("settings-fast"));
});

test("an open with a focus naming a check marks the host state stale before its reads, and no other open does", async () => {
  const events: string[] = [];
  const { panel } = await openPanel(fastClient(events), deps({}, events));
  events.length = 0;
  await panel.open(readinessFocus("mcp_routing"));
  assert.deepEqual(events.slice(0, 2), ["invalidate", "fast-settings"]);
  assert.equal(events.filter((event) => event === "invalidate").length, 1);

  for (const target of [readinessFocus(), "workflow.max_rounds", undefined]) {
    events.length = 0;
    await panel.open(target);
    assert.equal(events.filter((event) => event === "invalidate").length, 0, String(target));
  }
});

test("an open given null is an open with no target", async () => {
  const { panel } = await openPanel();
  const before = posts("focus-readiness").length;
  await panel.open(null);
  assert.equal(posts("focus-readiness").length, before);
});

test("the Readiness group's question carries the action's description as its detail", async () => {
  const described = { ...FIX_ROUTING, description: "Writes this project's .codex/config.toml." };
  const { view } = await readinessPanel({ readiness: envelope({ setup_actions: [described, DISMISS] }) });
  responses.showWarningMessage.push("Run");
  await view.__receive({ type: "readiness-run-action", actionId: FIX_ROUTING.id });
  assert.deepEqual(recorded.showWarningMessage, [
    ["Run “Fix MCP Routing”?", { modal: true, detail: described.description }, "Run"],
  ]);
  assert.deepEqual(runs(), [["openphysics.runProviderSetupAction", FIX_ROUTING.id]]);
});

test("an action that does not say it needs no confirmation is confirmed", async () => {
  const unmarked = { id: "codex.unmarked", label: "Unmarked", provider: "codex" };
  const { view } = await readinessPanel({ readiness: envelope({ setup_actions: [unmarked] }) });
  await view.__receive({ type: "readiness-run-action", actionId: unmarked.id });
  assert.deepEqual(recorded.showWarningMessage, [["Run “Unmarked”?", { modal: true }, "Run"]]);
  assert.deepEqual(runs(), []);
  assert.equal(ends(), 1);
});

test("the proposal lock survives redraws and only its current request can end it after a token change", async t => {
  const view = await openSettingsDom({ resolved });
  t.after(() => view.close());
  const fields = { "workflow.max_rounds": 7, "workflow.labels_locked": true };
  const proposalButtons = () => [...view.rows().querySelectorAll<HTMLButtonElement>("[data-pending]")];
  const checkLock = (locked: boolean) => {
    const buttons = proposalButtons();
    assert.equal(buttons.length, 4);
    assert.ok(buttons.every(button => button.disabled === locked));
  };
  view.dispatch(proposalFrame(fields, "first"));
  view.click('[data-group="workflow"]');
  checkLock(false);
  proposalButtons()[0].click();
  checkLock(true);
  proposalButtons()[2].click();
  assert.equal(view.postedOf("resolve-pending-edit").length, 1);
  view.dispatch({ type: "settings-fast", resolved });
  checkLock(true);
  view.dispatch(proposalFrame(fields, "first"));
  checkLock(true);
  const first = view.postedOf("resolve-pending-edit")[0];
  view.dispatch(proposalFrame(fields, "second"));
  checkLock(false);
  proposalButtons()[3].click();
  const second = view.postedOf("resolve-pending-edit")[1];
  view.dispatch({ type: "resolve-ended", requestId: first.requestId });
  checkLock(true);
  view.dispatch({ type: "resolve-ended", requestId: second.requestId });
  checkLock(false);
  proposalButtons()[0].click();
  view.dispatch({ type: "host-disconnected" });
  checkLock(false);
});

test("an ended message from another Settings page cannot release the current lock", async t => {
  const request = async () => {
    const page = await openSettingsDom({ resolved });
    t.after(() => page.close());
    page.dispatch(proposalFrame({ "workflow.max_rounds": 7 }));
    page.click('[data-group="workflow"]');
    page.click('[data-pending="accept"]');
    return { page, id: page.postedOf("resolve-pending-edit")[0].requestId };
  };
  const older = await request();
  const current = await request();
  assert.notEqual(older.id, current.id);
  current.page.dispatch({ type: "resolve-ended", requestId: older.id });
  assert.equal(current.page.disabled('[data-pending="accept"]'), true);
  current.page.dispatch({ type: "resolve-ended", requestId: current.id });
  assert.equal(current.page.disabled('[data-pending="accept"]'), false);
});

test("throwing, malformed and disconnected resolves always answer resolve-ended", async () => {
  const logs: string[] = [];
  let connected = true;
  let calls = 0;
  const client = {
    ...fastClient(),
    resolvePendingConfigEdit: async () => { calls++; throw new Error("transport lost"); },
  } as unknown as BackendClient;
  resetVscodeMock();
  const panel = new SettingsPanel(
    { extensionUri: vscodeMock.Uri.file("/extension") } as never,
    async () => connected ? client : undefined,
    line => logs.push(line),
    deps(),
  );
  await panel.open();
  const view = recorded.webviewPanels.at(-1)!;
  await view.__receive({ type: "ready" });
  const base = { type: "resolve-pending-edit", accept: true, editToken: "token" };
  for (const [requestId, payload] of [
    ["throw", { paths: ["workflow.max_rounds"] }],
    ["no-paths", {}],
    ["null-paths", { paths: null }],
    ["empty-paths", { paths: [] }],
    ["bad-key", { paths: [42] }],
    ["bad-token", { editToken: 42, paths: ["workflow.max_rounds"] }],
    ["empty-token", { editToken: "", paths: ["workflow.max_rounds"] }],
    ["bad-choice", { accept: "true", paths: ["workflow.max_rounds"] }],
  ] as const) {
    await view.__receive({ ...base, ...payload, requestId });
    assert.deepEqual(posts("resolve-ended").at(-1), { type: "resolve-ended", requestId });
  }
  connected = false;
  await view.__receive({ ...base, paths: ["workflow.max_rounds"], requestId: "offline" });
  assert.deepEqual(posts("resolve-ended").at(-1), { type: "resolve-ended", requestId: "offline" });
  assert.equal(calls, 1);
  assert.deepEqual(logs, ["OpenPhysics pending-edit resolve failed: transport lost"]);
  assert.deepEqual(recorded.showWarningMessage, []);
});

for (const order of ["patch first", "resolve first", "failed patch first"]) {
  test(`ordered Settings writes: ${order}`, async () => {
    const held = deferred<void>();
    const started = deferred<void>();
    const events: string[] = [];
    const patchFirst = order !== "resolve first";
    const client = {
      ...fastClient(),
      patchSetting: async () => {
        events.push("patch");
        if (patchFirst) { started.resolve(); await held.promise; }
        return resolved;
      },
      resolvePendingConfigEdit: async () => {
        events.push("resolve");
        if (!patchFirst) { started.resolve(); await held.promise; }
        return { ok: true };
      },
    } as unknown as BackendClient;
    const { view } = await openPanel(client);
    const patch = { type: "patch", path: "logging.profile", value: "verbose" };
    const resolve = { type: "resolve-pending-edit", accept: true, editToken: "token", paths: ["logging.profile"], requestId: "resolve" };
    const first = view.__receive(patchFirst ? patch : resolve);
    await started.promise;
    const second = view.__receive(patchFirst ? resolve : patch);
    await new Promise<void>(done => setImmediate(done));
    assert.deepEqual(events, [patchFirst ? "patch" : "resolve"]);
    if (order === "failed patch first") {
      held.reject(new Error("write failed"));
    } else {
      held.resolve();
    }
    await Promise.all([first, second]);
    assert.deepEqual(events, patchFirst ? ["patch", "resolve"] : ["resolve", "patch"]);
    assert.deepEqual(posts("resolve-ended").at(-1), { type: "resolve-ended", requestId: "resolve" });
    if (order === "failed patch first") {
      assert.equal(recorded.showErrorMessage[0][0], "OpenPhysics settings action failed: write failed");
    }
  });
}

test("the host classifies legacy keys by decoded name and leaves Project proposals to their page", async t => {
  const keys = ["staff", "workflow.auto_target", "capabilities.maple.maple_path", "logging.profile", "research_question", "conventions"]
    .map(name => JSON.stringify(name));
  const fields = Object.fromEntries(keys.map((key, index) => [key, [
    { calculator: { model: "haiku" } }, true, "/opt/*tools*/$x/bin", "signature $x$", "question", ["conventions"],
  ][index]]));
  const sent: unknown[][] = [];
  const client = {
    ...fastClient(),
    getPendingConfigEdit: async () => ({ pending_edit: { fields, edit_token: "legacy" } }),
    resolvePendingConfigEdit: async (...args: unknown[]) => { sent.push(args); return { ok: true }; },
  } as unknown as BackendClient;
  const view = await openSettingsDom({ resolved, client, smartField: "real" });
  t.after(() => view.close());
  const frame = posts("settings-fast").at(-1)!;
  assert.equal("pendingEdit" in frame, false);
  assert.deepEqual((frame.stagedSettings as Array<{key: string}>).map(entry => entry.key), keys.slice(0, 4));
  view.dispatch(frame);
  const cases = [
    ["staffing", "staff"], ["automation", "workflow.auto_target"],
    ["capabilities", "capabilities.maple.maple_path"], ["diagnostics", "logging.profile"],
  ];
  for (const [index, [group, name]] of cases.entries()) {
    assert.equal(view.need(`[data-group="${group}"] .pill`).textContent, "1");
    view.click(`[data-group="${group}"]`);
    if (group === "capabilities") {
      view.click('[data-cap="maple"]');
    }
    const block = view.need(`[data-staged-name="${name}"]`);
    assert.equal(block.getAttribute("data-staged-key"), keys[index]);
    if (group === "staffing") {
      assert.match(block.textContent!, /calculator: model inherit → haiku/);
    } else if (group === "automation") {
      assert.equal(block.parentElement?.getAttribute("data-path"), name);
      assert.equal(block.querySelector(".pending-edit-value")?.textContent, "on");
    } else if (group === "capabilities") {
      assert.equal(block.querySelector(".pending-edit-value")?.textContent, "/opt/*tools*/$x/bin");
    } else {
      assert.deepEqual(mathSources(block), ["x"]);
    }
    view.click('[data-pending="reject"]');
    const message = view.postedOf("resolve-pending-edit").at(-1)!;
    await recorded.webviewPanels.at(-1)!.__receive(message);
    view.dispatch(posts("resolve-ended").at(-1)!);
  }
  assert.deepEqual(sent, keys.slice(0, 4).map(key => [false, "legacy", [key]]));
  assert.equal(view.dom.window.document.querySelectorAll("#rail .pill").length, 4);
  view.click('[data-group="advanced"]');
  assert.equal(view.query("[data-staged-name]"), null);
});

test("failed side reads log independently and retain only display data that still applies", async t => {
  const logs: string[] = [];
  let provider = "codex";
  let listsProvider = "codex";
  let rolesFailed = false;
  let providerFailed = false;
  let pendingFailed = false;
  let hasLists = true;
  let pending: Record<string, unknown> | null = {
    pending_edit: { fields: { "workflow.max_rounds": 7 }, edit_token: "waiting" },
  };
  const roles = ["assistant", "orchestrator", "calculator"];
  const staff = [
    { uid: "main", slot: "main", roles, enabled: true },
    { uid: "sub", slot: "subagent", roles: ["curator"], enabled: true, model: "model-a", effort: "high" },
  ];
  const settings = () => ({ ...resolved, effective: { ...resolved.effective, provider, staff } });
  const client = {
    ...fastClient(),
    getSettingsResolved: async () => settings(),
    authoringRoles: async () => {
      if (rolesFailed) { throw new Error("role catalog unavailable"); }
      return roles.map(role_id => ({ role_id, must_be_main: true }));
    },
    providerCapabilities: async () => {
      if (providerFailed) { throw new Error("provider timed out"); }
      return {
        provider: listsProvider,
        capabilities: hasLists ? {
          model_candidates: ["model-a"],
          effort_candidates: ["low", "high"],
          effort_candidates_by_model: { "model-a": ["high"] },
          staffing_presets: [{ id: "balanced", label: "Balanced" }],
        } : {},
        staffing_preset_current: hasLists ? "balanced" : null,
        model_effort_resolution: hasLists ? { sub: { model: { status: "approximate" } } } : {},
      };
    },
    getPendingConfigEdit: async () => {
      if (pendingFailed) { throw new Error("pending read unavailable"); }
      return pending;
    },
  } as unknown as BackendClient;
  const { panel } = await openPanel(client, deps(), line => logs.push(line));
  // Capture host frames independently of the webview harness, whose mount
  // resets the VS Code double.
  const currentFrame = posts("settings-fast").at(-1)!;
  const view = await openSettingsDom({ resolved: settings() });
  t.after(() => view.close());
  const frame = async () => {
    await panel.refresh();
    const update = posts("settings-fast").at(-1)!;
    view.dispatch(update);
    return update;
  };
  const note = "Your provider's model and preset lists could not be loaded.";
  const dropdowns = () => view.rows().querySelectorAll("[data-staff-select]").length;
  const preset = () => view.query<HTMLSelectElement>("[data-staff-preset]");
  const mode = () => view.need<HTMLSelectElement>("[data-assistant-orchestrator]").value;
  view.dispatch(currentFrame);
  assert.equal(dropdowns(), 2);
  assert.equal(preset()?.value, "balanced");
  assert.ok(view.query("[data-compat]"));
  assert.equal(mode(), "joint");
  assert.equal(logs.length, 0);

  providerFailed = rolesFailed = pendingFailed = true;
  const failed = await frame();
  assert.equal(failed.providerListsFailed, true);
  for (const key of ["mustBeMain", "stagedSettings", "editToken", "modelCandidates", "effortCandidates",
    "effortCandidatesByModel", "staffingPresets", "staffingPresetCurrent", "modelEffortResolution", "activeProvider", "providerLabel"]) {
    assert.equal(key in failed, false, key);
  }
  assert.deepEqual(logs, [
    "OpenPhysics settings side read failed (roles): role catalog unavailable",
    "OpenPhysics settings side read failed (provider lists): provider timed out",
    "OpenPhysics settings side read failed (pending edit): pending read unavailable",
  ]);
  assert.equal(dropdowns(), 2);
  assert.equal(preset()?.selectedOptions[0].textContent, "custom");
  assert.equal(view.query("[data-compat]"), null);
  assert.equal(view.rows().textContent!.includes(note), false);
  assert.equal(mode(), "joint");
  view.click('[data-group="workflow"]');
  assert.equal(view.need(".pending-edit-value").textContent, "7");
  assert.equal(view.need(".pending-edit").getAttribute("data-edit-token"), "waiting");

  provider = "opencode";
  view.click('[data-group="staffing"]');
  await frame();
  assert.equal(dropdowns(), 0);
  assert.ok(view.query('[data-staff="model"]'));
  assert.ok(view.query('[data-staff="effort"]'));
  assert.equal(preset(), null);
  assert.ok(view.rows().textContent!.includes(note));

  providerFailed = rolesFailed = pendingFailed = false;
  pending = null;
  logs.length = 0;
  const mismatched = await frame();
  assert.equal(mismatched.activeProvider, "codex");
  assert.equal(mismatched.providerListsFailed, false);
  assert.equal(dropdowns(), 0);
  assert.equal(preset(), null);
  assert.equal(view.query("[data-compat]"), null);
  assert.equal(view.rows().textContent!.includes(note), false);
  assert.deepEqual(mismatched.stagedSettings, []);
  assert.equal(mismatched.editToken, null);
  assert.deepEqual(logs, []);

  listsProvider = "opencode";
  hasLists = false;
  pending = { pending_edit: null };
  const empty = await frame();
  assert.equal(dropdowns(), 0);
  assert.equal(view.rows().textContent!.includes(note), false);
  assert.deepEqual(empty.stagedSettings, []);
  assert.equal(empty.editToken, null);
  assert.deepEqual(logs, []);
});

test("a resolved-only write acknowledgement leaves existing proposals on screen", async t => {
  const view = await openSettingsDom({ resolved });
  t.after(() => view.close());
  view.dispatch(proposalFrame({ "workflow.max_rounds": 7 }));
  view.click('[data-group="workflow"]');
  const current = view.need(".pending-edit").outerHTML;
  view.dispatch({ type: "settings-fast", resolved });
  assert.equal(view.need(".pending-edit").outerHTML, current);
});

function recordSettingScrolls(view: Awaited<ReturnType<typeof openSettingsDom>>) {
  const calls: Array<{ name: string | null; target: string; block?: ScrollLogicalPosition }> = [];
  const prototype = (view.dom.window as unknown as { HTMLElement: typeof HTMLElement }).HTMLElement.prototype;
  prototype.scrollIntoView = function (options?: ScrollIntoViewOptions) {
    const path = this.getAttribute("data-path");
    calls.push({
      name: path ?? this.getAttribute("data-staged-name"),
      target: path === null ? "proposal" : "row",
      block: options?.block,
    });
  };
  return calls;
}

test("opening Workflow scrolls to the row, preserves keyboard focus and rescrolls after later frames", async t => {
  const view = await openSettingsDom({ resolved });
  t.after(() => view.close());
  const scrolls = recordSettingScrolls(view);
  const search = view.need<HTMLInputElement>("#search");
  search.focus();
  search.value = "staff";
  search.dispatchEvent(new view.dom.window.Event("input"));
  await view.panel.open("workflow.max_rounds");
  const focus = posts("focus-setting").at(-1)!;
  view.dispatch(focus);
  assert.equal(view.need("#group-title").textContent, "Workflow");
  assert.equal(search.value, "");
  assert.equal(view.dom.window.document.activeElement, search);
  assert.deepEqual(scrolls, [{ name: "workflow.max_rounds", target: "row", block: "center" }]);

  view.dispatch(proposalFrame({ "workflow.max_rounds": 7 }));
  assert.ok(view.query('[data-path="workflow.max_rounds"] > [data-staged-name]'));
  assert.equal(view.dom.window.document.activeElement, search);
  assert.equal(view.need('[data-path="workflow.max_rounds"]').hasAttribute("tabindex"), false);
  assert.deepEqual(scrolls, Array(2).fill({ name: "workflow.max_rounds", target: "row", block: "center" }));
});

test("capture-phase interactions, a rail click and a search each drop an open's setting target", async t => {
  const view = await openSettingsDom({ resolved });
  t.after(() => view.close());
  const scrolls = recordSettingScrolls(view);
  const target = { type: "focus-setting", name: "workflow.max_rounds", group: "workflow" };
  for (const event of ["pointerdown", "keydown", "wheel", "click"]) {
    view.dispatch(target);
    const count = scrolls.length;
    const search = view.need<HTMLInputElement>("#search");
    // Prevent the event from reaching any bubbling listener.
    search.addEventListener(event, e => e.stopPropagation(), { once: true });
    search.dispatchEvent(new view.dom.window.Event(event, { bubbles: true }));
    view.dispatch({ type: "settings-fast", resolved });
    assert.equal(scrolls.length, count, event);
  }
  view.dispatch(target);
  view.click('[data-group="diagnostics"]');
  view.dispatch({ type: "settings-fast", resolved });
  assert.equal(view.need("#group-title").textContent, "Diagnostics");
  view.dispatch(target);
  const count = scrolls.length;
  const search = view.need<HTMLInputElement>("#search");
  search.value = "max";
  search.dispatchEvent(new view.dom.window.Event("input"));
  view.dispatch({ type: "settings-fast", resolved });
  assert.equal(scrolls.length, count);
  assert.equal(view.need("#group-title").textContent, "Search");
});

test("setting focus expires three seconds after its first settings draw and each new open starts its own window", async t => {
  const view = await openSettingsDom({ resolved, frames: "none" });
  t.after(() => view.close());
  const scrolls = recordSettingScrolls(view);
  let now = 100;
  view.dom.window.Date.now = () => now;
  const target = { type: "focus-setting", name: "workflow.max_rounds", group: "workflow" };
  view.dispatch(target);
  assert.equal(scrolls.length, 0);
  now = 5000;
  view.dispatch({ type: "settings-fast", resolved });
  assert.equal(scrolls.length, 1);
  now = 7999;
  view.dispatch({ type: "settings-fast", resolved });
  assert.equal(scrolls.length, 2);
  now = 8001;
  view.dispatch({ type: "settings-fast", resolved });
  assert.equal(scrolls.length, 2);
  now = 70000;
  view.dispatch(target);
  assert.equal(scrolls.length, 3);
  view.dispatch({ type: "settings-fast", resolved });
  assert.equal(scrolls.length, 4);
});

test("a cold Maple open posts focus first and scrolls to the path when the host report adds its row", async t => {
  resetVscodeMock();
  const settings = { ...resolved, effective: { ...resolved.effective, capabilities: {
    ...resolved.effective.capabilities, maple: { operating_mode: "binary" },
  } } };
  const panel = new SettingsPanel(
    { extensionUri: vscodeMock.Uri.file("/extension") } as never,
    async () => ({ ...fastClient(), getSettingsResolved: async () => settings }) as unknown as BackendClient,
    () => undefined,
    deps(),
  );
  await panel.open("capabilities.maple.maple_path");
  const editor = recorded.webviewPanels.at(-1)!;
  assert.equal(posts("focus-setting").length, 0);
  await editor.__receive({ type: "ready" });
  const messages = recorded.posted as Array<Record<string, unknown>>;
  assert.deepEqual(messages[0], {
    type: "focus-setting", name: "capabilities.maple.maple_path", group: "capabilities", capabilityId: "maple",
  });
  assert.equal(messages[1].type, "settings-fast");

  const dom = mountWebview(editor);
  t.after(() => dom.window.close());
  const document = dom.window.document;
  const scrolls: Array<string | null> = [];
  const proto = (dom.window as unknown as { HTMLElement: typeof HTMLElement }).HTMLElement.prototype;
  proto.scrollIntoView = function () { scrolls.push(this.getAttribute("data-path")); };
  const dispatch = (data: Record<string, unknown>) => dom.window.dispatchEvent(new dom.window.MessageEvent("message", { data }));
  messages.forEach(dispatch);
  assert.match(document.querySelector(".breadcrumb")?.textContent ?? "", /Maple/);
  assert.deepEqual(scrolls, []);
  dispatch({
    type: "host-result", hostCurrent: true,
    overrides: { maple: {
      modePath: "capabilities.maple.operating_mode", binaryPath: "capabilities.maple.maple_path", binaryLabel: "Maple",
    } },
  });
  assert.deepEqual(scrolls, ["capabilities.maple.maple_path"]);
  assert.equal(document.activeElement, document.body);
});

test("opening a quoted listed setting and a staffing proposal scrolls by decoded name", async t => {
  const view = await openSettingsDom({ resolved });
  t.after(() => view.close());
  const scrolls = recordSettingScrolls(view);
  const served = '"integration.uv_path"';
  view.dispatch(proposalFrame({ [served]: "/usr/bin/uv", '"staff"': { calculator: { model: "haiku" } } }));
  for (const target of [served, '"staff"']) {
    await view.panel.open(target);
    view.dispatch(posts("focus-setting").at(-1)!);
  }
  assert.deepEqual(scrolls, [
    { name: "integration.uv_path", target: "proposal", block: "center" },
    { name: "staff", target: "proposal", block: "center" },
  ]);
});

test("a warm focus-setting ends a row edit and scrolls immediately even if the following read fails", async t => {
  let failing = false;
  const client = {
    ...fastClient(),
    getSettingsResolved: async () => {
      if (failing) { throw new Error("fast read failed"); }
      return resolved;
    },
  } as unknown as BackendClient;
  const view = await openSettingsDom({ resolved, client });
  t.after(() => view.close());
  const scrolls = recordSettingScrolls(view);
  view.click('[data-group="diagnostics"]');
  const input = view.need<HTMLInputElement>('[data-field="logging.profile"]');
  input.focus();
  // JSDOM does not synthesize change for edits on blur.
  input.addEventListener("blur", () => view.edit('[data-field="logging.profile"]', "verbose"));
  failing = true;
  await assert.rejects(view.panel.open("workflow.max_rounds"), /fast read failed/);
  view.dispatch(posts("focus-setting").at(-1)!);
  assert.deepEqual(scrolls, [{ name: "workflow.max_rounds", target: "row", block: "center" }]);
  assert.equal(view.postedOf("patch").at(-1)?.path, "logging.profile");
});

test("Accept waits for the flag-clearing question, replies on decline or acceptance, and reports a sweep", async t => {
  const name = "workflow.auto_flag_clearing";
  const writes: unknown[][] = [];
  const client = {
    ...fastClient(),
    settings: async () => ({ workflow: { auto_flag_clearing: false } }),
    getPendingConfigEdit: async () => ({ pending_edit: { fields: { [name]: true }, edit_token: "before" } }),
    resolvePendingConfigEdit: async (...args: unknown[]) => {
      writes.push(args);
      return { ok: true, agent_flag_clearing_sweep: { cleared: ["A", "B"] } };
    },
  } as unknown as BackendClient;
  const page = await openSettingsDom({ resolved, client });
  t.after(() => page.close());
  const editor = recorded.webviewPanels.at(-1)!;
  page.dispatch(posts("settings-fast").at(-1)!);
  page.click('[data-group="automation"]');
  for (const [index, response] of [undefined, "Enable and sweep"].entries()) {
    page.click('[data-pending="accept"]');
    const message = page.postedOf("resolve-pending-edit").at(-1)!;
    const question = deferred<string | undefined>();
    responses.showWarningMessage.push(question.promise);
    const resolving = editor.__receive(message);
    await new Promise<void>(done => setImmediate(done));
    assert.deepEqual(recorded.showWarningMessage[index], [
      "Allow agents to clear flags?",
      { modal: true, detail: "Across this project, enabling agent flag clearing clears each own flag whose current concern has a passing review. Nodes may promote where their remaining flags and dependencies allow." },
      "Enable and sweep",
    ]);
    assert.deepEqual(writes, []);
    assert.equal(page.disabled('[data-pending="accept"]'), true);
    assert.equal(posts("resolve-ended").length, index);
    question.resolve(response);
    await resolving;
    const ended = posts("resolve-ended").at(-1)!;
    assert.deepEqual(ended, { type: "resolve-ended", requestId: message.requestId });
    page.dispatch(ended);
    assert.equal(page.disabled('[data-pending="accept"]'), false);
  }
  assert.deepEqual(writes, [[true, "before", [name]]]);
  assert.deepEqual(recorded.showInformationMessage, [["Cleared 2 flag(s) from standing review judgments: A, B"]]);
});

const LEAF = "workflow.auto_flag_clearing";
const UMBRELLA = "workflow.full_auto";
const stagedConfirmCases = [
  { title: "staged false asks nothing", key: LEAF, value: false },
  { title: "Full auto uses its own dialog", key: UMBRELLA, dialog: "Turn on full-auto?" },
  { title: "clearing already effective asks nothing", key: LEAF, workflow: { full_auto: true } },
  { title: "a changed token asks even when the current proposal is off", key: LEAF, stale: true, value: false, dialog: "Allow agents to clear flags?" },
  { title: "a legacy quoted key asks about its decoded setting", key: JSON.stringify(LEAF), dialog: "Allow agents to clear flags?" },
  { title: "a failed read of the pending edit still asks", key: LEAF, readFails: true, dialog: "Allow agents to clear flags?" },
];

for (const options of stagedConfirmCases) {
  test(`staged flag-clearing accept: ${options.title}`, async () => {
    const calls: unknown[][] = [];
    const dialogCounts: number[] = [];
    let workflowReads = 0;
    const client = {
      ...fastClient(),
      settings: async () => { workflowReads++; return { workflow: options.workflow ?? {} }; },
      getPendingConfigEdit: async () => {
        if (options.readFails) { throw new Error("pending read failed"); }
        return {
          pending_edit: { fields: { [options.key]: options.value ?? true }, edit_token: options.stale ? "new" : "shown" },
        };
      },
      resolvePendingConfigEdit: async (...args: unknown[]) => {
        calls.push(args);
        dialogCounts.push(recorded.showWarningMessage.length);
        return options.stale ? { ok: false, errors: ["Edit changed."] } : { ok: true };
      },
    } as unknown as BackendClient;
    const { view } = await openPanel(client);
    if (options.dialog) { responses.showWarningMessage.push("Enable and sweep"); }
    await view.__receive({
      type: "resolve-pending-edit", accept: true, editToken: "shown", paths: [options.key], requestId: "click",
    });
    assert.deepEqual(calls, [[true, "shown", [options.key]]]);
    assert.deepEqual(dialogCounts, [options.dialog ? 1 : 0]);
    assert.equal(workflowReads, !options.stale && options.value === false ? 0 : 1);
    assert.deepEqual(recorded.showWarningMessage.map(args => args[0]), [
      ...(options.dialog ? [options.dialog] : []),
      ...(options.stale ? ["Could not apply the proposed change: Edit changed."] : []),
    ]);
    assert.deepEqual(posts("resolve-ended"), [{ type: "resolve-ended", requestId: "click" }]);
  });
}

test("a later Settings patch waits for the earlier Accept's confirmation", async () => {
  const calls: string[] = [];
  const client = {
    ...fastClient(),
    settings: async () => ({ workflow: {} }),
    getPendingConfigEdit: async () => ({ pending_edit: { fields: { [LEAF]: true }, edit_token: "shown" } }),
    resolvePendingConfigEdit: async () => { calls.push("resolve"); return { ok: true }; },
    patchSetting: async () => { calls.push("patch"); return resolved; },
  } as unknown as BackendClient;
  const { view } = await openPanel(client);
  const question = deferred<string>();
  responses.showWarningMessage.push(question.promise);
  const accept = view.__receive({ type: "resolve-pending-edit", accept: true, editToken: "shown", paths: [LEAF] });
  const patch = view.__receive({ type: "patch", path: "logging.profile", value: "verbose" });
  await new Promise<void>(done => setImmediate(done));
  assert.equal(recorded.showWarningMessage.length, 1);
  assert.deepEqual(calls, []);
  question.resolve("Enable and sweep");
  await Promise.all([accept, patch]);
  assert.deepEqual(calls, ["resolve", "patch"]);
});

function workflowLayers(
  project: Record<string, boolean>,
  user: Record<string, boolean> = {},
  defaults = { auto_flag_clearing: false, full_auto: false },
) {
  return {
    ...resolved,
    layers: { default: { workflow: defaults }, user: { workflow: user }, project: { workflow: project } },
    effective: { ...resolved.effective, workflow: { ...defaults, ...user, ...project } },
  };
}

test("reset effects respect the scoped layer, the fallback and the umbrella", () => {
  const base = workflowLayers({ auto_flag_clearing: false }, { auto_flag_clearing: true });
  assert.deepEqual(flagClearingResetEffect(base, LEAF, "project"), { before: false, after: true });
  assert.deepEqual(flagClearingResetEffect(base, LEAF, "user"), { before: false, after: false });
  const toDefault = workflowLayers({}, { full_auto: false }, { auto_flag_clearing: false, full_auto: true });
  assert.deepEqual(flagClearingResetEffect(toDefault, UMBRELLA, "user"), { before: false, after: true });
  const umbrella = workflowLayers({ full_auto: true, auto_flag_clearing: false }, { auto_flag_clearing: true });
  assert.deepEqual(flagClearingResetEffect(umbrella, LEAF, "project"), { before: true, after: true });
  const off = workflowLayers({ full_auto: true });
  assert.deepEqual(flagClearingResetEffect(off, UMBRELLA, "project"), { before: true, after: false });
});

const resetConfirmCases = [
  {
    title: "project reset exposes user true, and declining preserves the displayed settings",
    snapshot: workflowLayers({ auto_flag_clearing: false }, { auto_flag_clearing: true }),
    path: LEAF, scope: "project", dialog: "Allow agents to clear flags?", decline: true,
  },
  {
    title: "project reset exposes false, with no question",
    snapshot: workflowLayers({ auto_flag_clearing: true }, { auto_flag_clearing: false }),
    path: LEAF, scope: "project",
  },
  {
    title: "user reset under a project override asks nothing",
    snapshot: workflowLayers({ auto_flag_clearing: false }, { auto_flag_clearing: false }, { auto_flag_clearing: true, full_auto: false }),
    path: LEAF, scope: "user",
  },
  {
    title: "Full auto reset uses its own dialog",
    snapshot: workflowLayers({ full_auto: false }, { full_auto: true }),
    path: UMBRELLA, scope: "project", dialog: "Turn on full-auto?",
  },
  {
    title: "reset while clearing is already in force asks nothing",
    snapshot: workflowLayers({ full_auto: true, auto_flag_clearing: false }, { auto_flag_clearing: true }),
    path: LEAF, scope: "project",
  },
  {
    title: "a failed read still asks, and a decline writes nothing",
    snapshot: workflowLayers({}),
    path: LEAF, scope: "project", dialog: "Allow agents to clear flags?", decline: true, readFails: true,
  },
];

for (const options of resetConfirmCases) {
  test(`flag-clearing reset: ${options.title}`, async () => {
    const writeCalls: unknown[][] = [];
    let failRead = false;
    const client = {
      ...fastClient(),
      getSettingsResolved: async () => {
        if (failRead) {
          failRead = false;
          throw new Error("settings read failed");
        }
        return options.snapshot;
      },
      resetSetting: async (...args: unknown[]) => {
        writeCalls.push(args);
        assert.equal(recorded.showWarningMessage.length, options.dialog ? 1 : 0);
        return options.snapshot;
      },
    } as unknown as BackendClient;
    const { view } = await openPanel(client);
    const frames = posts("settings-fast").length;
    failRead = options.readFails === true;
    if (options.dialog && !options.decline) { responses.showWarningMessage.push("Enable and sweep"); }
    await view.__receive({ type: "reset", path: options.path, scope: options.scope });
    assert.deepEqual(recorded.showWarningMessage.map(args => args[0]), options.dialog ? [options.dialog] : []);
    assert.deepEqual(writeCalls, options.decline ? [] : [[options.path, options.scope]]);
    if (options.decline) {
      const updates = posts("settings-fast").slice(frames);
      assert.equal(updates.length, 1);
      assert.deepEqual(updates[0].resolved, options.snapshot);
      assert.deepEqual(updates[0].stagedSettings, []);
    }
  });
}

for (const outcome of ["success", "refused", "failed"] as const) {
  test(`staffing stays disabled until the ${outcome} provider switch is answered and read back`, async t => {
    const staff = [{ uid: "sub", slot: "subagent", roles: ["calculator"], model: "model-a", effort: "high" }];
    const state = (provider: string) => ({ ...resolved, effective: { ...resolved.effective, provider, staff } });
    const answer = deferred<unknown>();
    const readback = deferred<ReturnType<typeof state>>();
    const reading = deferred<void>();
    let provider = "codex";
    let answered = false;
    const client = {
      ...fastClient(),
      updateProvider: async (target: string) => {
        await answer.promise;
        if (outcome !== "success") {
          throw new Error(outcome === "refused" ? "Provider refused" : "Transport failed");
        }
        provider = target;
        return { provider };
      },
      getSettingsResolved: async () => {
        if (!answered) { return state(provider); }
        reading.resolve();
        return readback.promise;
      },
      providerCapabilities: async () => ({
        provider,
        capabilities: {
          model_candidates: ["model-a", "model-b"],
          effort_candidates: ["low", "high"],
          staffing_presets: [{ id: "balanced" }],
        },
      }),
    } as unknown as BackendClient;
    const page = await openSettingsDom({ resolved: state(provider), client });
    t.after(() => page.close());
    const editor = recorded.webviewPanels.at(-1)!;
    let next = 0;
    const drain = () => {
      for (const message of editor.__posts.slice(next)) { page.dispatch(message); }
      next = editor.__posts.length;
    };
    drain();
    const controls = () => [...page.rows().querySelectorAll<HTMLInputElement | HTMLSelectElement>(
      "[data-staff], [data-staff-select], [data-staff-preset]",
    )];
    const checkDisabled = (disabled: boolean) => {
      assert.equal(controls().length, 4);
      assert.ok(controls().every(control => control.disabled === disabled));
    };
    checkDisabled(false);
    page.edit('[data-field="provider"]', "opencode");
    checkDisabled(true);
    const message = page.postedOf("patch")[0];
    const switching = editor.__receive(message);

    await page.panel.refresh();
    drain();
    checkDisabled(true);
    for (const control of controls()) {
      control.value = control.tagName === "SELECT" ? (control as HTMLSelectElement).options[1].value : "model-b";
      control.dispatchEvent(new page.dom.window.Event("change"));
    }
    assert.deepEqual(page.postedOf("staff-patch"), []);
    assert.deepEqual(page.postedOf("staff-preset"), []);

    answered = true;
    answer.resolve(undefined);
    await reading.promise;
    drain();
    assert.deepEqual(posts("provider-switch-ended"), [
      { type: "provider-switch-ended", requestId: message.requestId, skipped: false },
    ]);
    checkDisabled(true);

    readback.resolve(state(provider));
    await switching;
    drain();
    checkDisabled(false);
    assert.equal(page.need<HTMLSelectElement>('[data-field="provider"]').value,
      outcome === "success" ? "opencode" : "codex");
    page.edit("[data-staff-preset]", "balanced");
    assert.deepEqual(page.postedOf("staff-preset"), [{ type: "staff-preset", preset: "balanced" }]);
  });
}

test("a provider request skipped with no client releases only its own staffing lock", async t => {
  const staff = [{ uid: "sub", slot: "subagent", roles: ["calculator"], model: "model-a" }];
  const page = await openSettingsDom({ resolved: {
    ...resolved, effective: { ...resolved.effective, staff },
  } });
  t.after(() => page.close());
  page.edit('[data-field="provider"]', "opencode");
  const input = '[data-staff="model"]';
  const requestId = page.postedOf("patch")[0].requestId;
  assert.equal(page.disabled(input), true);
  page.dispatch({ type: "provider-switch-ended", requestId: "older", skipped: true });
  assert.equal(page.disabled(input), true);

  const panel = new SettingsPanel(
    { extensionUri: vscodeMock.Uri.file("/extension") } as never,
    async () => undefined,
    () => undefined,
  );
  await panel.open();
  const editor = recorded.webviewPanels.at(-1)!;
  await editor.__receive({ type: "ready" });
  await editor.__receive(page.postedOf("patch")[0]);
  const ended = posts("provider-switch-ended").at(-1)!;
  assert.deepEqual(ended, { type: "provider-switch-ended", requestId, skipped: true });
  page.dispatch(ended);
  assert.equal(page.disabled(input), false);
});

test("a resolve's held readback leaves the next write free and delays only resolve-ended", async () => {
  const reading = deferred<void>();
  const readback = deferred<typeof resolved>();
  const calls: string[] = [];
  let readingAfterResolve = false;
  const client = {
    ...fastClient(),
    resolvePendingConfigEdit: async () => {
      calls.push("resolve");
      readingAfterResolve = true;
      return { ok: true };
    },
    getSettingsResolved: async () => {
      if (!readingAfterResolve) { return resolved; }
      reading.resolve();
      return readback.promise;
    },
    patchSetting: async () => {
      calls.push("patch");
      return resolved;
    },
  } as unknown as BackendClient;
  const { view } = await openPanel(client);
  const deciding = view.__receive({
    type: "resolve-pending-edit", accept: true, editToken: "shown", paths: ["logging.profile"], requestId: "decision",
  });
  await reading.promise;
  const patching = view.__receive({ type: "patch", path: "logging.profile", value: "verbose" });
  await new Promise<void>(done => setImmediate(done));
  assert.deepEqual(calls, ["resolve", "patch"]);
  assert.deepEqual(posts("resolve-ended"), []);
  readback.resolve(resolved);
  await Promise.all([deciding, patching]);
  assert.deepEqual(posts("resolve-ended"), [{ type: "resolve-ended", requestId: "decision" }]);
});

test("a queued patch writes after the page closes without posting to a reopened page", async () => {
  const started = deferred<void>();
  const finish = deferred<void>();
  const writes: unknown[][] = [];
  const client = {
    ...fastClient(),
    patchSetting: async (...args: unknown[]) => {
      writes.push(args);
      if (writes.length === 1) {
        started.resolve();
        await finish.promise;
      }
      return resolved;
    },
  } as unknown as BackendClient;
  const { view, panel } = await openPanel(client);
  const first = view.__receive({ type: "patch", path: "logging.profile", value: "debug" });
  await started.promise;
  const second = view.__receive({ type: "patch", path: "logging.profile", value: "info" });
  view.dispose();
  await panel.open();
  const reopened = recorded.webviewPanels.at(-1)!;
  await reopened.__receive({ type: "ready" });
  assert.equal(writes.length, 1);
  const before = posts("settings-fast").length;
  finish.resolve();
  await Promise.all([first, second]);
  assert.deepEqual(writes, [
    ["logging.profile", "debug", "project"], ["logging.profile", "info", "project"],
  ]);
  assert.equal(posts("settings-fast").length, before);
});

test("declining a reset refreshes without painting the pre-dialog settings over a newer frame", async t => {
  const original = workflowLayers({ auto_flag_clearing: false }, { auto_flag_clearing: true });
  const newer = { ...original, effective: { ...original.effective, workflow: {
    ...original.effective.workflow, auto_guidance: true,
  } } };
  let snapshot = original;
  const question = deferred<undefined>();
  const client = {
    ...fastClient(),
    getSettingsResolved: async () => snapshot,
    resetSetting: async () => assert.fail("a declined reset wrote"),
  } as unknown as BackendClient;
  const page = await openSettingsDom({ resolved: original, client });
  t.after(() => page.close());
  page.click('[data-group="automation"]');
  responses.showWarningMessage.push(question.promise);
  const editor = recorded.webviewPanels.at(-1)!;
  const resetting = editor.__receive({ type: "reset", path: LEAF, scope: "project" });
  await new Promise<void>(done => setImmediate(done));
  assert.equal(recorded.showWarningMessage.length, 1);

  snapshot = newer;
  await page.panel.refresh();
  page.dispatch(posts("settings-fast").at(-1)!);
  const guidance = () => page.need<HTMLInputElement>('[data-field="workflow.auto_guidance"]').checked;
  assert.equal(guidance(), true);

  const before = posts("settings-fast").length;
  question.resolve(undefined);
  await resetting;
  const updates = posts("settings-fast").slice(before);
  assert.equal(updates.length, 1);
  for (const frame of updates) {
    assert.deepEqual(frame.resolved, newer);
    page.dispatch(frame);
    assert.equal(guidance(), true);
  }
  assert.deepEqual(recorded.showErrorMessage, []);
});
