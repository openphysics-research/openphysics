// Install the VS Code double before importing the panel, which imports vscode.
import { recorded, resetVscodeMock, vscodeMock } from "./vscodeMock";
import { SkillWorkshopPanel } from "../panels/skillWorkshopPanel";

import { strict as assert } from "node:assert";
import { test } from "node:test";
import { JSDOM } from "jsdom";
import type * as vscode from "vscode";
import type { BackendClient } from "../backendClient";
import type { WorkflowPanelDeps } from "../panels/_workflowShared";
import type { SkillDiagnostics } from "../types";

function workshopClient(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    skillManifests: async () => [],
    skillSourceBlocks: async () => ({ skill_blocks: [], fragments: {} }),
    skillStateSubscriptions: async () => [],
    skillSubstitutions: async () => [],
    composeSkills: async () => ({ ok: true }),
    ...over,
  };
}

function makeDeps(client: Record<string, unknown>, refresh: () => Promise<void> = async () => undefined): WorkflowPanelDeps {
  return {
    context: {} as vscode.ExtensionContext,
    clientProvider: async () => client as unknown as BackendClient,
    snapshotProvider: () => ({}) as never,
    refresh,
    appendLine: () => undefined,
    getBackendUpdateAvailable: () => false,
    getBackendVersionState: () => undefined,
  };
}

function diagnostics(message: string): SkillDiagnostics {
  return {
    ok: false,
    source_validation: [{ severity: "error", code: "TEST", message }],
    current: { diagnostics: [] },
    stale_summary: {},
  };
}

async function settle(): Promise<void> {
  await new Promise<void>((resolve) => setImmediate(resolve));
  await new Promise<void>((resolve) => setImmediate(resolve));
}

test("workshop fast refresh excludes diagnostics and publishers reject superseded scopes", async () => {
  resetVscodeMock();
  let diagnosticReads = 0;
  const panel = new SkillWorkshopPanel(makeDeps(workshopClient({
    skillDiagnostics: async () => {
      diagnosticReads += 1;
      return diagnostics("should not be fetched");
    },
  })));

  await panel.open();
  recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });

  const scope = panel.currentDiagnosticsScope();
  const fast = recorded.posted.find((entry): entry is Record<string, unknown> =>
    (entry as { type?: string }).type === "fastState",
  );
  assert.ok(fast, "fast state is sent once the webview is ready");
  assert.equal(diagnosticReads, 0, "fast state does not read diagnostics");
  assert.equal(fast.viewEpoch, scope.viewEpoch);
  assert.equal(fast.mode, scope.mode);
  assert.equal(fast.projectRoot, scope.projectRoot);
  assert.equal(panel.publishDiagnosticsResult(scope, diagnostics("current")), true);

  panel.setMode("preview");
  assert.equal(panel.publishDiagnosticsResult(scope, diagnostics("stale")), false);
  assert.equal(panel.publishDiagnosticsLoading(panel.currentDiagnosticsScope()), true);
});

test("compose delegates the one global refresh without a second workshop refresh", async () => {
  resetVscodeMock();
  let metadataReads = 0;
  let composed = 0;
  let globalRefreshes = 0;
  const panel = new SkillWorkshopPanel(makeDeps(
    workshopClient({
      skillManifests: async () => {
        metadataReads += 1;
        return [];
      },
      composeSkills: async () => {
        composed += 1;
        return { ok: true };
      },
    }),
    async () => {
      globalRefreshes += 1;
    },
  ));

  await panel.open();
  const initialMetadataReads = metadataReads;
  recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });
  recorded.webviewPanels.at(-1)!.__receive({ type: "compose" });
  await settle();

  assert.equal(composed, 1);
  assert.equal(globalRefreshes, 1);
  assert.equal(metadataReads, initialMetadataReads, "compose does not run a duplicate panel refresh");
});

test("workshop webview keeps same-scope diagnostics across fast state and rejects stale scope messages", async (t) => {
  resetVscodeMock();
  const panel = new SkillWorkshopPanel(makeDeps(workshopClient()));
  await panel.open();
  const view = recorded.webviewPanels.at(-1)!;
  const dom = new JSDOM(String(view.webview.html), { runScripts: "outside-only" });
  t.after(() => {
    view.dispose();
    dom.window.close();
  });
  (dom.window as unknown as Record<string, unknown>).acquireVsCodeApi = () => ({
    postMessage: (message: unknown) => view.__receive(message),
  });
  view.webview.postMessage = (message: unknown) => {
    dom.window.dispatchEvent(new dom.window.MessageEvent("message", { data: message }));
    return Promise.resolve(true);
  };
  for (const script of dom.window.document.querySelectorAll("script")) {
    if (script.textContent?.trim()) {
      dom.window.eval(script.textContent);
    }
  }
  await settle();

  const scope = panel.currentDiagnosticsScope();
  const send = (message: Record<string, unknown>) =>
    dom.window.dispatchEvent(new dom.window.MessageEvent("message", { data: message }));
  const scoped = (type: string, payload: Record<string, unknown> = {}) => ({
    type,
    viewEpoch: scope.viewEpoch,
    mode: scope.mode,
    projectRoot: scope.projectRoot,
    ...payload,
  });

  send(scoped("diagnosticsResult", { diagnostics: diagnostics("kept result") }));
  send(scoped("fastState", { manifests: [], substitutions: [], previewOnly: false }));
  assert.match(dom.window.document.getElementById("sourceValidation")!.textContent!, /kept result/);

  send({
    ...scoped("diagnosticsResult", { diagnostics: diagnostics("stale result") }),
    mode: scope.mode === "authoring" ? "preview" : "authoring",
  });
  send({
    ...scoped("diagnosticsResult", { diagnostics: diagnostics("wrong root") }),
    projectRoot: "/another/project",
  });
  assert.match(dom.window.document.getElementById("sourceValidation")!.textContent!, /kept result/);
  assert.doesNotMatch(dom.window.document.getElementById("sourceValidation")!.textContent!, /stale result/);
  assert.doesNotMatch(dom.window.document.getElementById("sourceValidation")!.textContent!, /wrong root/);
});

test("workshop reads the fixture matrix only for an opened fixture-matrix section", async (t) => {
  resetVscodeMock();
  const fixtureReads: Array<Record<string, unknown> | undefined> = [];
  const panel = new SkillWorkshopPanel(makeDeps(workshopClient({
    skillDiagnostics: async (
      _projectRoot?: string,
      options?: { includeFixtureMatrix?: boolean },
    ) => {
      fixtureReads.push(options);
      return {
        ...diagnostics("fixtures requested"),
        fixture_matrix: [{ fixture_id: "calculator_on_main", ok: true }],
      };
    },
  })));
  await panel.open();
  const view = recorded.webviewPanels.at(-1)!;
  const dom = new JSDOM(String(view.webview.html), { runScripts: "outside-only" });
  t.after(() => {
    view.dispose();
    dom.window.close();
  });
  (dom.window as unknown as Record<string, unknown>).acquireVsCodeApi = () => ({
    postMessage: (message: unknown) => view.__receive(message),
  });
  view.webview.postMessage = (message: unknown) => {
    dom.window.dispatchEvent(new dom.window.MessageEvent("message", { data: message }));
    return Promise.resolve(true);
  };
  for (const script of dom.window.document.querySelectorAll("script")) {
    if (script.textContent?.trim()) {
      dom.window.eval(script.textContent);
    }
  }
  await settle();

  const scope = panel.currentDiagnosticsScope();
  const pre = dom.window.document.getElementById("fixtureMatrix")!;
  dom.window.dispatchEvent(new dom.window.MessageEvent("message", {
    data: {
      type: "diagnosticsResult",
      viewEpoch: scope.viewEpoch,
      mode: scope.mode,
      projectRoot: scope.projectRoot,
      diagnostics: diagnostics("no fixtures on the polled read"),
    },
  }));
  await settle();

  assert.equal(fixtureReads.length, 0, "a diagnostics result composes no fixtures");
  assert.match(pre.textContent!, /Open to compose the staffing fixtures/);

  const section = dom.window.document.getElementById("fixtureMatrixSection") as HTMLDetailsElement;
  section.open = true;
  section.dispatchEvent(new dom.window.Event("toggle"));
  await settle();

  assert.ok(fixtureReads.length >= 1, "opening the section asks the daemon for the matrix");
  assert.deepEqual(fixtureReads[0], { includeFixtureMatrix: true });
  assert.match(pre.textContent!, /calculator_on_main/);
});
