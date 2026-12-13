// Install the vscode runtime double before loading the panel under test.
import { recorded, resetVscodeMock } from "./vscodeMock";
import { ClusterGraphPanel } from "../panels/clusterGraphPanel";

import { strict as assert } from "node:assert";
import { test } from "node:test";
import { JSDOM } from "jsdom";
import * as vscode from "vscode";
import { installKatexStub, mathSources } from "./katexStub";
import { installSmartFieldRuntime } from "./smartFieldRuntime";
import { TypedEventRegistry } from "../api/typedEvents";
import type { ClusterGraph } from "../types";
import type { WorkflowPanelDeps } from "../panels/_workflowShared";

function clusterGraph(clusters: Array<Record<string, unknown>>): ClusterGraph {
  return { clusters } as unknown as ClusterGraph;
}

/** Mount the cluster-graph panel's own HTML and run its inline script against
 *  it, then hand it the state the host posted — markup and runtime as a pair. */
async function mountClusterGraph(clusters: Array<Record<string, unknown>>) {
  resetVscodeMock();
  const deps = {
    context: { extensionUri: vscode.Uri.file("/ext") } as unknown as vscode.ExtensionContext,
    clientProvider: async () => ({ clusters: async () => ({ cluster_graphs: [clusterGraph(clusters)] }) }),
    snapshotProvider: () => ({}),
    refresh: async () => undefined,
    appendLine: () => undefined,
  } as unknown as WorkflowPanelDeps;
  const panel = new ClusterGraphPanel(deps, new TypedEventRegistry());
  await panel.open();
  await recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });

  const html = String(recorded.webviewPanels.at(-1)!.webview.html);
  const dom = new JSDOM(html, { runScripts: "outside-only" });
  (dom.window as unknown as Record<string, unknown>).acquireVsCodeApi = () => ({
    postMessage: () => undefined,
    getState: () => undefined,
    setState: () => undefined,
  });
  installSmartFieldRuntime(dom);
  installKatexStub(dom);
  for (const script of dom.window.document.querySelectorAll("script")) {
    if (script.textContent && script.textContent.trim()) {
      dom.window.eval(script.textContent);
    }
  }
  const state = recorded.posted.filter(
    (value): value is Record<string, unknown> => (value as { type?: string })?.type === "state",
  );
  dom.window.dispatchEvent(new dom.window.MessageEvent("message", { data: state.at(-1) }));
  return { doc: dom.window.document, close: () => dom.window.close() };
}

test("a cluster's label and summary render their math", async () => {
  const { doc, close } = await mountClusterGraph([
    {
      cluster_id: "c1",
      label: "The $\\beta$ sector",
      summary: "collects the results resting on $g_s \\ll 1$",
      member_ids: ["a-node"],
    },
  ]);
  try {
    assert.deepEqual(mathSources(doc), ["\\beta", "g_s \\ll 1"]);
    assert.match(doc.querySelector(".card b")!.textContent!, /The/);
    assert.match(doc.querySelector(".card .muted")!.textContent!, /collects the results/);
  } finally {
    close();
  }
});

test("markup in a cluster's label or summary stays literal", async () => {
  const { doc, close } = await mountClusterGraph([
    { cluster_id: "c1", label: "<b>plain</b>", summary: "<i>also plain</i>", member_ids: ["a-node"] },
  ]);
  try {
    const label = doc.querySelector(".card b")!;
    const summary = doc.querySelector(".card .muted")!;
    // The mounts themselves are the <b> and the <div>; nothing inside them is markup.
    assert.equal(label.querySelector("b"), null);
    assert.equal(summary.querySelector("i"), null);
    assert.equal(label.textContent, "<b>plain</b>");
    assert.equal(summary.textContent, "<i>also plain</i>");
  } finally {
    close();
  }
});

test("the empty state speaks to the user, not to an agent", async () => {
  const { doc, close } = await mountClusterGraph([]);
  try {
    const empty = doc.getElementById("emptyState")!;
    assert.equal(
      empty.textContent!.replace(/\s+/g, " ").trim(),
      "No clusters yet. The Cartographer builds them; ask the Orchestrator "
        + "to run it. This view updates on its own when it does.",
    );
    // No MCP tool name and no SSE event name: neither is something a user can act on.
    assert.equal(empty.querySelector("code"), null);
  } finally {
    close();
  }
});
