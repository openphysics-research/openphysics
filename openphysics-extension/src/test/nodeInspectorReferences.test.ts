import { recorded, resetVscodeMock, vscodeMock } from "./vscodeMock";

import { strict as assert } from "node:assert";
import test from "node:test";
import type * as vscode from "vscode";

import { NodeInspectorPanel } from "../panels/nodeInspectorPanel";

test("inspector draft fields use the human text amendment route and preserve the handle", async () => {
  resetVscodeMock();
  let content = "old draft statement";
  const writes: unknown[] = [];
  const client = {
    node: async () => ({ draft_handle: "draft:D", label: "draft:D", content, description: "draft description" }),
    blame: async () => undefined,
    nodeContext: async () => undefined,
    settings: async () => ({ workflow: {} }),
    listProposals: async () => [],
    updateNode: async () => { assert.fail("a draft edit is not a stable-node write"); },
    updateDraftText: async (handle: string, payload: { field: string; value: string }) => {
      writes.push({ handle, payload });
      content = payload.value;
      return { field: payload.field, value: content, detail: {} };
    },
  };
  const panel = new NodeInspectorPanel(
    { extensionUri: vscodeMock.Uri.file("/tmp") } as unknown as vscode.ExtensionContext,
    async () => client as never, () => undefined, () => undefined, () => undefined,
  );
  await panel.open("draft:D");
  const view = recorded.webviewPanels.at(-1)!;
  await view.__receive({ type: "ready" });
  await view.__receive({ type: "smartfield:save", fieldId: "node:draft:D:content", value: "new draft statement", baseRevision: null });
  assert.deepEqual(writes, [{ handle: "draft:D", payload: { field: "content", value: "new draft statement" } }]);
  const reply = recorded.posted.find((message: any) => message.type === "smartfield:saved");
  assert.deepEqual(reply, { type: "smartfield:saved", fieldId: "node:draft:D:content", revision: "new draft statement" });
  const nodeMessage = recorded.posted.filter((message: any) => message.type === "node").at(-1) as any;
  assert.equal(nodeMessage.detail.content, "new draft statement");
  view.dispose();
});

test("inspector validates references against graph membership and reveals without navigating", async () => {
  resetVscodeMock();
  const fetched: string[] = [];
  const focused: string[][] = [];
  const revealed: string[] = [];
  let graphReads = 0;
  let knownExists = true;
  const client = {
    node: async (label: string) => {
      fetched.push(label);
      return { node: { label, content: "[target](node:KNOWN)" } };
    },
    blame: async () => undefined,
    nodeContext: async () => undefined,
    settings: async () => ({ workflow: {} }),
    listProposals: async () => [],
    graph: async () => {
      graphReads += 1;
      return {
        nodes: [{ label: "INSPECTED" }, { label: knownExists ? "KNOWN" : "REPLACEMENT" }],
        hierarchy: { stages: [{ handle: "draft:STAGE" }] },
      };
    },
  };
  const panel = new NodeInspectorPanel(
    { extensionUri: vscodeMock.Uri.file("/tmp") } as unknown as vscode.ExtensionContext,
    async () => client as never,
    (labels) => focused.push(labels),
    () => undefined,
    () => undefined,
    (label) => { revealed.push(label); },
  );
  await panel.open("INSPECTED");
  await recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });
  const first = recorded.posted.find((message: any) => message.type === "node") as any;
  assert.deepEqual(first.referenceLabels, ["INSPECTED", "KNOWN", "draft:STAGE"]);
  await recorded.webviewPanels.at(-1)!.__receive({ type: "reveal-reference", label: "KNOWN" });
  await recorded.webviewPanels.at(-1)!.__receive({ type: "reveal-reference", label: "draft:STAGE" });
  await recorded.webviewPanels.at(-1)!.__receive({ type: "reveal-reference", label: "UNKNOWN" });
  assert.deepEqual(revealed, ["KNOWN", "draft:STAGE"]);
  assert.deepEqual(focused, [["INSPECTED"]], "a reference does not change inspector focus");

  await panel.refresh();
  assert.equal(graphReads, 1, "routine refresh uses the cached graph membership");
  knownExists = false;
  panel.invalidateReferences();
  await panel.refresh();
  assert.equal(graphReads, 2, "node changes renew exact membership");
  await recorded.webviewPanels.at(-1)!.__receive({ type: "reveal-reference", label: "KNOWN" });
  await recorded.webviewPanels.at(-1)!.__receive({ type: "reveal-reference", label: "REPLACEMENT" });
  assert.deepEqual(revealed, ["KNOWN", "draft:STAGE", "REPLACEMENT"]);
  assert.ok(fetched.every((label) => label === "INSPECTED"));
});

test("inspector sends registered literature keys and forwards citation clicks without moving its subject", async () => {
  resetVscodeMock();
  let content = "A statement without links.";
  let catalogReads = 0;
  let catalogUnavailable = false;
  const fetched: string[] = [];
  const focused: string[][] = [];
  const references: string[] = [];
  const logs: string[] = [];
  const client = {
    node: async (label: string) => {
      fetched.push(label);
      return { node: { label, content } };
    },
    blame: async () => undefined,
    nodeContext: async () => undefined,
    settings: async () => ({ workflow: {} }),
    listProposals: async () => [],
    getLiteratureState: async () => {
      catalogReads += 1;
      if (catalogUnavailable) throw new Error("catalog offline");
      return { papers: [{ paper_key: "Sahoo:2018lxl" }] };
    },
  };
  const panel = new NodeInspectorPanel(
    { extensionUri: vscodeMock.Uri.file("/tmp") } as unknown as vscode.ExtensionContext,
    async () => client as never,
    (labels) => focused.push(labels), () => undefined, (line) => logs.push(line),
    () => undefined, async (reference) => { references.push(reference); },
  );
  await panel.open("INSPECTED");
  const view = recorded.webviewPanels.at(-1)!;
  await view.__receive({ type: "ready" });
  const latest = () => recorded.posted.filter((message: any) => message.type === "node").at(-1) as any;
  assert.deepEqual(latest().literatureKeys, []);
  assert.equal(catalogReads, 0);
  content = "See [Sahoo 2018](Sahoo:2018lxl).";
  await panel.refresh();
  assert.deepEqual(latest().literatureKeys, ["Sahoo:2018lxl"]);
  await view.__receive({ type: "open-literature-reference", reference: "Sahoo:2018lxl:main.tex:18:eq:2" });
  await view.__receive({ type: "open-literature-reference", reference: {} });
  assert.deepEqual(references, ["Sahoo:2018lxl:main.tex:18:eq:2"]);
  assert.deepEqual(focused, [["INSPECTED"]]);
  assert.deepEqual(fetched, ["INSPECTED", "INSPECTED"]);
  catalogUnavailable = true;
  await panel.refresh();
  assert.deepEqual(latest().literatureKeys, []);
  assert.ok(logs.some((line) => line.includes("catalog offline")));
});
