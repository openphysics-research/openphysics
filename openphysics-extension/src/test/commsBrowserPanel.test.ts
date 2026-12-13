// Install the vscode runtime double before loading the editor-coupled panel.
import { makeWebviewPanel, recorded, resetVscodeMock } from "./vscodeMock";
import { CommsBrowserPanel } from "../panels/commsBrowserPanel";

import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";
import * as vscode from "vscode";
import { installKatexStub, mathSources } from "./katexStub";
import { installSmartFieldRuntime } from "./smartFieldRuntime";
import type { BackendClient } from "../backendClient";

/**
 * The judgments tab of the comms browser. A judgment row carries its feedback
 * inline — there is no body fetch behind it — so the expand affordance reveals
 * text the row already holds rather than requesting more.
 */

const LONG_FEEDBACK =
  "The derivation drops a factor of two between equations 4 and 5, and the " +
  "boundary condition at r=0 is asserted rather than derived; both need to be " +
  "addressed before this can pass review.";

function judgment(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    verdict: "SERIOUS",
    node_label_snapshot: "eq:field-strength",
    role_set: "critic",
    created_at: "2026-08-14T10:00:00Z",
    feedback: LONG_FEEDBACK,
    ...overrides,
  };
}

async function openJudgments(judgments: Array<Record<string, unknown>>) {
  resetVscodeMock();
  const client = {
    communications: async () => [],
    nodeReviewJudgments: async () => judgments,
    targets: async () => [],
  } as unknown as BackendClient;
  const panel = new CommsBrowserPanel({
    context: { extensionUri: vscode.Uri.file("/ext") } as unknown as vscode.ExtensionContext,
    clientProvider: async () => client,
    appendLine: () => undefined,
    openNodeInspector: () => undefined,
    openDashboardAtTarget: () => undefined,
  });
  await panel.open();
  const view: ReturnType<typeof makeWebviewPanel> = recorded.webviewPanels.at(-1)!;

  const posted: Array<Record<string, unknown>> = [];
  const dom = new JSDOM(String(view.webview.html), { runScripts: "outside-only" });
  (dom.window as unknown as Record<string, unknown>).acquireVsCodeApi = () => ({
    postMessage: (message: Record<string, unknown>) => {
      posted.push(JSON.parse(JSON.stringify(message)) as Record<string, unknown>);
    },
    getState: () => undefined,
    setState: () => undefined,
  });
  installSmartFieldRuntime(dom);
  installKatexStub(dom);
  for (const script of dom.window.document.querySelectorAll("script")) {
    if (script.textContent?.trim()) {
      dom.window.eval(script.textContent);
    }
  }
  dom.window.dispatchEvent(
    new dom.window.MessageEvent("message", {
      data: { type: "state", tab: "judgments", filter: {}, rows: [], judgments, targets: [] },
    }),
  );
  return { dom, posted, list: () => dom.window.document.getElementById("list")! };
}

test("a judgment row keeps its feedback, clamped, behind an expand affordance", async () => {
  const { dom, list } = await openJudgments([judgment()]);
  const summary = list().querySelector(".summary")!;
  // The feedback is present in full — a judgment row has no detail region to
  // hold it, so dropping it from the collapsed row would remove it from the UI.
  assert.match(summary.textContent!, /drops a factor of two/);
  assert.match(summary.className, /clamp/);
  assert.ok(list().querySelector("[data-toggle]"), "the row is expandable");
  assert.equal(list().querySelector("[data-chevron]")!.textContent, "▸");

  (list().querySelector(".row-head") as unknown as { click(): void }).click();
  assert.doesNotMatch(list().querySelector(".summary")!.className, /clamp/);
  assert.equal(list().querySelector("[data-chevron]")!.textContent, "▾");

  // Collapsing restores the clamp without losing the text.
  (list().querySelector(".row-head") as unknown as { click(): void }).click();
  assert.match(list().querySelector(".summary")!.className, /clamp/);
  assert.match(list().querySelector(".summary")!.textContent!, /drops a factor of two/);
  dom.window.close();
});

test("a judgment with no feedback offers no expand affordance", async () => {
  const { dom, list } = await openJudgments([judgment({ feedback: "" })]);
  assert.equal(list().querySelector("[data-toggle]"), null);
  assert.equal(list().querySelector("[data-chevron]"), null);
  assert.equal(list().querySelector(".summary"), null);
  dom.window.close();
});

test("the node chip still opens its node instead of expanding the row", async () => {
  const { dom, list, posted } = await openJudgments([judgment()]);
  (list().querySelector("[data-node]") as unknown as { click(): void }).click();
  assert.deepEqual(posted.at(-1), { type: "open-node", label: "eq:field-strength" });
  // The chip click must not have toggled the row it sits in.
  assert.match(list().querySelector(".summary")!.className, /clamp/);
  dom.window.close();
});

test("each judgment row expands independently", async () => {
  const { dom, list } = await openJudgments([
    judgment(),
    judgment({ node_label_snapshot: "eq:second", feedback: "A different problem entirely." }),
  ]);
  const heads = list().querySelectorAll(".row-head");
  assert.equal(heads.length, 2);
  (heads[1] as unknown as { click(): void }).click();
  const summaries = list().querySelectorAll(".summary");
  assert.match(summaries[0].className, /clamp/);
  assert.doesNotMatch(summaries[1].className, /clamp/);
  dom.window.close();
});

// ---- prose surfaces render TeX -------------------------------------------------

/** Open the comms tab against one communication whose body is `payload`, expand
 *  it (which fetches the body), and hand back the rendered detail region. */
async function openBody(payload: Record<string, unknown>) {
  resetVscodeMock();
  const row = { id: "c1", kind: "report", role_set: "calculator", created_at: "2026-08-14T10:00:00Z" };
  const client = {
    communications: async () => [row],
    communication: async () => ({ ...row, payload }),
    nodeReviewJudgments: async () => [],
    listTargets: async () => [],
  } as unknown as BackendClient;
  const panel = new CommsBrowserPanel({
    context: { extensionUri: vscode.Uri.file("/ext") } as unknown as vscode.ExtensionContext,
    clientProvider: async () => client,
    appendLine: () => undefined,
    openNodeInspector: () => undefined,
    openDashboardAtTarget: () => undefined,
  });
  await panel.open();
  const view = recorded.webviewPanels.at(-1)!;
  const dom = new JSDOM(String(view.webview.html), { runScripts: "outside-only" });
  (dom.window as unknown as Record<string, unknown>).acquireVsCodeApi = () => ({
    postMessage: (message: Record<string, unknown>) => {
      // The host answers a body request; route it back as the webview host does.
      void view.__receive(JSON.parse(JSON.stringify(message))).then(() => {
        const reply = recorded.posted
          .filter((m): m is Record<string, unknown> => (m as { type?: string })?.type === "body")
          .at(-1);
        if (reply) {
          dom.window.dispatchEvent(new dom.window.MessageEvent("message", { data: reply }));
        }
      });
    },
    getState: () => undefined,
    setState: () => undefined,
  });
  installSmartFieldRuntime(dom);
  installKatexStub(dom);
  for (const script of dom.window.document.querySelectorAll("script")) {
    if (script.textContent?.trim()) {
      dom.window.eval(script.textContent);
    }
  }
  const state = recorded.posted
    .filter((m): m is Record<string, unknown> => (m as { type?: string })?.type === "state")
    .at(-1);
  dom.window.dispatchEvent(new dom.window.MessageEvent("message", { data: state }));
  (dom.window.document.querySelector(".row-head") as unknown as { click(): void }).click();
  await new Promise((resolve) => setTimeout(resolve, 0));
  return { doc: dom.window.document, close: () => dom.window.close() };
}

test("a report body's section values and list items render their math", async () => {
  const { doc, close } = await openBody({
    summary: "the residue at $s = 0$ vanishes",
    next_actions: ["re-derive $\\Gamma(s)$", "check the contour"],
  });
  try {
    assert.deepEqual(mathSources(doc), ["s = 0", "\\Gamma(s)"]);
    assert.match(doc.querySelector(".body pre")!.textContent!, /the residue at/);
  } finally {
    close();
  }
});

test("markup in a report body stays literal", async () => {
  const { doc, close } = await openBody({ summary: "<b>not bold</b>" });
  try {
    const pre = doc.querySelector(".body pre")!;
    assert.equal(pre.querySelector("b"), null);
    assert.equal(pre.textContent, "<b>not bold</b>");
  } finally {
    close();
  }
});

test("a judgment's feedback renders its math on expand, not before", async () => {
  const { dom, list } = await openJudgments([judgment({ feedback: "the sign of $F_{\\mu\\nu}$ is wrong" })]);
  try {
    // The collapsed 200-row list is not typeset.
    assert.deepEqual(mathSources(dom.window.document), []);
    (list().querySelector(".row-head") as unknown as { click(): void }).click();
    assert.deepEqual(mathSources(dom.window.document), ["F_{\\mu\\nu}"]);
    assert.match(list().querySelector(".summary")!.textContent!, /the sign of/);
  } finally {
    dom.window.close();
  }
});

test("markup in a judgment's feedback stays literal once expanded", async () => {
  const { dom, list } = await openJudgments([judgment({ feedback: "<b>not bold</b>" })]);
  try {
    (list().querySelector(".row-head") as unknown as { click(): void }).click();
    const summary = list().querySelector(".summary")!;
    assert.equal(summary.querySelector("b"), null);
    assert.equal(summary.textContent, "<b>not bold</b>");
  } finally {
    dom.window.close();
  }
});
