// Install the vscode runtime double before loading the editor-coupled panel.
import { makeWebviewPanel, recorded, resetVscodeMock, vscodeMock } from "./vscodeMock";
import { SettingsPanel } from "../panels/settingsPanel";

import { JSDOM } from "jsdom";
import { installKatexStub } from "./katexStub";
import { installSmartFieldRuntime } from "./smartFieldRuntime";
import { stagedSettingEntries } from "../stagedSettings";
import type { BackendClient } from "../backendClient";
import type { HostStateMutationDependencies } from "../extensionCore";
import type { ExtensionSnapshot } from "../types";

type HostState = ExtensionSnapshot["host"];

/**
 * DOM harness for the Settings webview.
 *
 * The panel's rendering and wiring live in a template-literal client script, so
 * the only way to test them is to run them. This mounts the real `settingsHtml`
 * output in jsdom, evaluates its inline scripts, and hands back the three
 * things assertions need: a `dispatch` for host->webview frames, the live
 * document, and a `postMessage` spy recording every webview->host frame.
 *
 * The default `renderTexInto` double passes text through. Tests of rendered
 * math load the shipped runtime, which tokenizes the value.
 *
 * `smartField: "real"` installs the shipped runtime and a KaTeX stand-in
 * instead, for an assertion about what a surface actually renders.
 */

export interface SettingsDom {
  dom: JSDOM;
  /** The panel whose rendered page is mounted. */
  panel: SettingsPanel;
  /** Send a host->webview frame, exactly as the panel's postMessage would. */
  dispatch(data: Record<string, unknown>): void;
  /** The `#rows` container the panel renders every group into. */
  rows(): HTMLElement;
  /** Every webview->host frame posted since mount, in order. */
  posted: Array<Record<string, unknown>>;
  /** Frames of one `type`, in order. */
  postedOf(type: string): Array<Record<string, unknown>>;
  query<T extends Element = Element>(selector: string): T | null;
  /** Like `query`, but throws with the selector when nothing matches. */
  need<T extends Element = Element>(selector: string): T;
  click(selector: string): void;
  /**
   * Set a control's value/checked and fire `change`, as a user edit does.
   * Throws on a disabled control: a real browser suppresses user-initiated
   * events there, but a programmatic `dispatchEvent` in jsdom still reaches the
   * handler — so driving one would assert behavior no user can reach.
   */
  edit(selector: string, value: string | boolean): void;
  /** Whether a control is disabled — the browser-honored write guard. */
  disabled(selector: string): boolean;
  close(): void;
}

export function host(overrides: Partial<HostState> = {}): HostState {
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

export function deps(overrides: Partial<HostState> = {}): HostStateMutationDependencies {
  const current = host(overrides);
  return {
    hostStateProvider: () => current,
    ensureHostState: async () => undefined,
    rescanHostState: async () => undefined,
    invalidateHostState: () => undefined,
    scheduleHostState: () => undefined,
  };
}

export function stubClient(resolved: unknown): BackendClient {
  return {
    url: "http://openphysics.test",
    getSettingsResolved: async () => resolved,
    authoringRoles: async () => [],
    providerCapabilities: async () => ({ provider: "codex", capabilities: {} }),
    getPendingConfigEdit: async () => null,
  } as unknown as BackendClient;
}

/**
 * A `host-result` frame carrying current host data. The panel's webview reducer
 * only assigns availability/overrides/children/identity for keys actually
 * present, so each is spelled out here rather than left to a partial.
 */
export function hostResult(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    type: "host-result",
    hostCurrent: true,
    hostLoading: false,
    hostStale: false,
    availability: {},
    overrides: {},
    children: {},
    identity: {},
    ...overrides,
  };
}

/**
 * Open a real SettingsPanel, mount its rendered HTML in jsdom, and settle the
 * initial `settings-fast` + host frames so the caller starts from a rendered
 * panel rather than "Loading…".
 */
export async function openSettingsDom(options: {
  resolved: unknown;
  hostFrame?: Record<string, unknown>;
  dependencies?: HostStateMutationDependencies;
  client?: BackendClient;
  smartField?: "stub" | "real";
  /** `"none"` mounts the page with no frame dispatched into it, as it stands
   *  before the settings read and the first host message. */
  frames?: "settled" | "none";
} ): Promise<SettingsDom> {
  resetVscodeMock();
  const client = options.client ?? stubClient(options.resolved);
  const panel = new SettingsPanel(
    { extensionUri: vscodeMock.Uri.file("/extension") } as never,
    async () => client,
    () => undefined,
    options.dependencies ?? deps(),
  );
  await panel.open();
  const view: ReturnType<typeof makeWebviewPanel> = recorded.webviewPanels.at(-1)!;
  await view.__receive({ type: "ready" });

  const posted: Array<Record<string, unknown>> = [];
  const dom = new JSDOM(String(view.webview.html), { runScripts: "outside-only" });
  const window = dom.window as unknown as Record<string, unknown>;
  window.acquireVsCodeApi = () => ({
    // Re-create each frame in this realm. A message object built inside jsdom
    // has that realm's Object prototype, which `deepStrictEqual` treats as a
    // different type — so assertions would fail on identical payloads.
    postMessage: (message: Record<string, unknown>) => {
      posted.push(JSON.parse(JSON.stringify(message)) as Record<string, unknown>);
    },
    getState: () => undefined,
    setState: () => undefined,
  });
  if (options.smartField === "real") {
    installSmartFieldRuntime(dom);
    installKatexStub(dom);
  } else {
    dom.window.eval(`
      window.OPSmartField = {
        init: function () {},
        // Text as text — enough for an assertion about a value, and never
        // mistakable for what the shipped renderer produces.
        renderTexInto: function (el, text) { el.textContent = text == null ? '' : String(text); },
      };
    `);
  }
  for (const script of dom.window.document.querySelectorAll("script")) {
    if (script.textContent?.trim()) {
      dom.window.eval(script.textContent);
    }
  }

  const api: SettingsDom = {
    dom,
    panel,
    dispatch(data) {
      dom.window.dispatchEvent(new dom.window.MessageEvent("message", { data }));
    },
    rows() {
      return dom.window.document.getElementById("rows") as unknown as HTMLElement;
    },
    posted,
    postedOf(type) {
      return posted.filter((message) => message.type === type);
    },
    query<T extends Element = Element>(selector: string): T | null {
      return dom.window.document.querySelector(selector) as unknown as T | null;
    },
    need<T extends Element = Element>(selector: string): T {
      const found = api.query<T>(selector);
      if (!found) {
        throw new Error(`no element matched ${selector}`);
      }
      return found;
    },
    click(selector) {
      (api.need(selector) as unknown as { click(): void }).click();
    },
    disabled(selector) {
      return Boolean((api.need(selector) as unknown as { disabled?: boolean }).disabled);
    },
    edit(selector, value) {
      if (api.disabled(selector)) {
        throw new Error(`refusing to drive the disabled control ${selector}`);
      }
      const control = api.need(selector) as unknown as {
        value: string;
        checked: boolean;
        dispatchEvent(event: Event): boolean;
      };
      if (typeof value === "boolean") {
        control.checked = value;
      } else {
        control.value = value;
      }
      control.dispatchEvent(new dom.window.Event("change"));
    },
    close() {
      dom.window.close();
    },
  };

  if (options.frames === "none") {
    return api;
  }
  api.dispatch({
    type: "settings-fast",
    resolved: options.resolved,
    stagedSettings: [],
    editToken: null,
    mustBeMain: [],
    daemonUrl: "http://openphysics.test",
    modelCandidates: [],
    effortCandidates: [],
    activeProvider: "codex",
  });
  api.dispatch(options.hostFrame ?? hostResult());
  return api;
}

/** Open the Capabilities group, then the named capability's detail pane. */
export function openCapability(view: SettingsDom, capabilityId: string): void {
  view.click('[data-group="capabilities"]');
  view.click(`[data-cap="${capabilityId}"]`);
}


/** Turn served fields into a proposal frame for tests of the page's rendering. */
export function proposalFrame(fields: Record<string, unknown>, editToken: string | null = "tok-shown") {
  return {
    type: "settings-fast",
    stagedSettings: stagedSettingEntries(fields).filter(entry => entry.panel === "settings"),
    editToken,
  };
}
