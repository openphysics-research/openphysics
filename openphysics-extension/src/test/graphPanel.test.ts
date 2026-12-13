// Install the vscode runtime double before loading the panel under test.
import { makeWebviewPanel, recorded, resetVscodeMock, responses } from "./vscodeMock";

import { strict as assert } from "node:assert";
import { test } from "node:test";
import * as vscode from "vscode";

import { BackendHttpError } from "../backendClient";
import type { BackendClient } from "../backendClient";
import { OVERRIDE_REVIEW_ACTION } from "../overrideReview";
import { GraphPanel } from "../panels/graphPanel";
import { ExtensionState } from "../state";
import { TypedEventRegistry } from "../api/typedEvents";
import type { GraphHierarchyPayloadV1 } from "../types";
import type { GraphNode, GraphResponse, GraphTargetSummary } from "../types";
import { makeMemento } from "./backendFixture";

const WORKBENCH_LAYOUT_KEY = "openphysics.graph.workbenchLayout";

function extensionContext(workspaceState: vscode.Memento = makeMemento()): vscode.ExtensionContext {
  return {
    extensionUri: vscode.Uri.file("/extension"),
    workspaceState,
  } as unknown as vscode.ExtensionContext;
}

function hierarchy(identity: string, goals: GraphHierarchyPayloadV1["goals"] = []): GraphHierarchyPayloadV1 {
  return { schema_version: 1, identity, goals, stages: [], node_homes: [] };
}

function node(label: string, extra: Partial<GraphNode> = {}): GraphNode {
  return { label, status: "provisional", dependencies: [], ...extra };
}

function graph(
  nodes: GraphNode[],
  identity: string,
  goals: GraphHierarchyPayloadV1["goals"] = [],
  targets: GraphTargetSummary[] = goals.map((item) => ({
    id: item.id,
    label: item.label,
    state: item.state,
    deliverables: [],
    stageCount: 0,
  })),
): GraphResponse {
  return { nodes, edges: [], hierarchy: hierarchy(identity, goals), targets };
}

function goal(id: string, label: string, state: string, active = true): GraphHierarchyPayloadV1["goals"][number] {
  return { id, label, state, active, dependencies: [], created_at: "", updated_at: "" };
}

async function settle(): Promise<void> {
  await new Promise<void>((resolve) => setTimeout(resolve, 0));
}

function posted(): Array<Record<string, unknown>> {
  return recorded.posted.filter(
    (message): message is Record<string, unknown> => typeof message === "object" && message !== null,
  );
}

function nativeSnapshot(revision = 1): Record<string, unknown> {
  return {
    status: "ready",
    revision,
    generation: String(revision),
    fingerprint: `fingerprint-${revision}`,
    scene: { generation: revision },
    geometry: { generation: revision, objects: [], points: [] },
    active_generation: String(revision),
    updating: false,
    error: null,
    timings_ms: {},
    counters: {},
  };
}

function nativeClient(
  snapshots: GraphResponse[],
  hooks: {
    get?: () => Record<string, unknown>;
    activate?: (clientId: string) => Record<string, unknown>;
    retry?: () => Record<string, unknown>;
    recompute?: () => Record<string, unknown> | Promise<Record<string, unknown>>;
    onDeactivate?: (clientId: string) => void;
  } = {},
): BackendClient {
  let lastGraph = snapshots.at(-1)!;
  return {
    connectionGeneration: "generation-1",
    graph: async () => (lastGraph = snapshots.shift() ?? lastGraph),
    clusters: async () => ({ cluster_graphs: [] }),
    getLiteratureState: async () => ({ papers: [] }),
    getNativeLayout: async () => hooks.get?.() ?? nativeSnapshot(),
    activateNativeLayout: async (clientId: string) => hooks.activate?.(clientId) ?? nativeSnapshot(),
    retryNativeLayout: async () => hooks.retry?.() ?? nativeSnapshot(),
    recomputeNativeLayout: async () => hooks.recompute?.() ?? nativeSnapshot(),
    deactivateNativeLayout: async (clientId: string) => {
      hooks.onDeactivate?.(clientId);
      return { ok: true };
    },
  } as unknown as BackendClient;
}

async function textSaveHarness(overrides: Partial<BackendClient>) {
  resetVscodeMock();
  const lines: string[] = [];
  const client = {
    ...nativeClient([graph([node("A")], "h1")]),
    blame: async () => null,
    settings: async () => ({ workflow: { auto_node_edits: true } }),
    ...overrides,
  } as BackendClient;
  const panel = new GraphPanel(
    extensionContext(), async () => client, () => ({}) as never,
    async () => undefined, async () => undefined,
    (line) => lines.push(line), new TypedEventRegistry(),
  );
  await panel.open();
  const view = recorded.webviewPanels.at(-1)!;
  await view.__receive({ type: "ready" });
  recorded.posted.length = 0;
  return { client, panel, view, lines };
}

function saveText(fieldId: string, value: string, baseRevision: string | null) {
  return { type: "smartfield:save", fieldId, value, baseRevision };
}

test("the graph forwards the displayed flag token and returns the complete receipt", async () => {
  const calls: unknown[][] = [];
  const clear = {
    outcome: "cleared" as const,
    flag_inherited_from: "TIP",
    released: ["B", "C", "D"],
    unflagged: ["B", "C"],
    reopened: ["B"],
  };
  const { view } = await textSaveHarness({
    unflagNode: async (...args) => {
      calls.push(args);
      return { clear };
    },
  });
  await view.__receive({ type: "action", action: "clear-flag", label: "A", flag_token: "painted" });
  assert.deepEqual(calls, [["A", undefined, "painted"]]);
  assert.deepEqual(posted().find((message) => message.type === "action-ack"),
    { type: "action-ack", action: "clear-flag", label: "A", ok: true, clear });
});

test("the graph publishes only the current detail when two reads for one node finish in reverse order", async () => {
  let releaseOld!: () => void;
  const old = new Promise<void>((resolve) => { releaseOld = resolve; });
  let reads = 0;
  const { view } = await textSaveHarness({
    node: async () => {
      if (++reads === 1) {
        await old;
        return { node: { ...node("A", { flagged: true, flag_reason: "OLD" }) }, flag_token: "older" };
      }
      return { node: { ...node("A", { flagged: true, flag_reason: "NEW" }) }, flag_token: "newer" };
    },
  });
  const first = view.__receive({ type: "fetch-node", label: "A" });
  await settle();
  await view.__receive({ type: "fetch-node", label: "A" });
  releaseOld();
  await first;
  const details = posted().filter((message) => message.type === "node-detail");
  assert.deepEqual(details.map((message) => (message.detail as { flag_token?: string }).flag_token), ["newer"]);
});

test("the workbench confirms the project-wide sweep only before agent clearing first becomes effective", async () => {
  const writes: boolean[] = [];
  let fullAuto = false;
  const { view } = await textSaveHarness({
    settings: async () => ({ workflow: { auto_flag_clearing: false, full_auto: fullAuto } }),
    updateAgentFlagClearing: async (enabled) => { writes.push(enabled); return {}; },
  });
  const click = { type: "action", action: "toggle-flag-clearing", label: "A" };
  await view.__receive(click);
  assert.deepEqual(writes, []);
  assert.deepEqual(recorded.showWarningMessage.at(-1), [
    "Allow agents to clear flags?",
    { modal: true, detail: "Across this project, enabling agent flag clearing clears each own flag whose current concern has a passing review. Nodes may promote where their remaining flags and dependencies allow." },
    "Enable and sweep",
  ]);
  responses.showWarningMessage.push("Enable and sweep");
  await view.__receive(click);
  assert.deepEqual(writes, [true]);
  fullAuto = true;
  await view.__receive(click);
  assert.deepEqual(writes, [true, true]);
  assert.equal(recorded.showWarningMessage.length, 2);
});

test("graph text saves use full field text and refresh detail with workflow settings", async () => {
  let content = "old complete statement";
  const writes: Array<{ label: string; payload: Record<string, unknown> }> = [];
  const { view } = await textSaveHarness({
    node: async () => ({ node: { label: "A", status: "verified", content, description: "changed elsewhere" } }),
    updateNode: async (label, payload) => {
      writes.push({ label, payload });
      content = String(payload.content);
    },
  });
  await view.__receive(saveText("node:A:content", "new complete statement", "old complete statement"));
  assert.deepEqual(writes, [{ label: "A", payload: { content: "new complete statement" } }]);
  assert.deepEqual(posted()[0], {
    type: "smartfield:saved", fieldId: "node:A:content", revision: "new complete statement",
  });
  const detailMessage = posted().find((message) => message.type === "node-detail")!;
  assert.equal(detailMessage.label, "A");
  const detail = detailMessage.detail as Record<string, any>;
  assert.equal(detail.node.content, "new complete statement");
  assert.deepEqual(detail.workflow_settings, {
    flag_repair_mode: false, auto_node_edits: true, auto_flag_clearing: false, full_auto: false,
  });
});

test("a graph field changed elsewhere returns a conflict without writing", async () => {
  let writes = 0;
  const { view } = await textSaveHarness({
    node: async () => ({ node: { label: "A", status: "provisional", description: "agent edit" } }),
    updateNode: async () => { writes += 1; },
  });
  await view.__receive(saveText("node:A:description", "human edit", ""));
  assert.equal(writes, 0);
  assert.deepEqual(posted(), [{
    type: "smartfield:conflict", fieldId: "node:A:description",
    serverValue: "agent edit", serverRevision: "agent edit",
  }]);
});

test("graph overwrite with a null revision remains an explicit unchecked write", async () => {
  const writes: unknown[] = [];
  const { view } = await textSaveHarness({
    node: async () => ({ node: { label: "A", status: "provisional", description: "human overwrite" } }),
    updateNode: async (_label, payload) => { writes.push(payload); },
  });
  await view.__receive(saveText("node:A:description", "human overwrite", null));
  assert.deepEqual(writes, [{ description: "human overwrite" }]);
  assert.equal(posted()[0].type, "smartfield:saved");
});

test("graph draft saves preserve the full handle and use the draft field check", async () => {
  const writes: unknown[] = [];
  const { view } = await textSaveHarness({
    node: async () => ({ draft_handle: "draft:PART:ONE", content: "new draft statement" }),
    updateNode: async () => { assert.fail("draft text must not be written as a stable node"); },
    updateDraftText: async (handle, payload) => {
      writes.push({ handle, payload });
      return { field: payload.field, value: "new draft statement", detail: {} };
    },
  });
  await view.__receive(saveText("node:draft:PART:ONE:content", "new draft statement", ""));
  assert.deepEqual(writes, [{
    handle: "draft:PART:ONE", payload: { field: "content", value: "new draft statement", expected_value: "" },
  }]);
  assert.deepEqual(posted()[0], {
    type: "smartfield:saved", fieldId: "node:draft:PART:ONE:content", revision: "new draft statement",
  });
  assert.equal(posted()[1].label, "draft:PART:ONE");
});

test("draft atomic conflicts refetch the current bare record for the field", async () => {
  const { view } = await textSaveHarness({
    node: async () => ({ draft_handle: "draft:D", description: "server draft description" }),
    updateDraftText: async () => { throw new BackendHttpError(409, "changed", "Draft changed"); },
  });
  await view.__receive(saveText("node:draft:D:description", "human edit", "old"));
  assert.deepEqual(posted(), [{
    type: "smartfield:conflict", fieldId: "node:draft:D:description",
    serverValue: "server draft description", serverRevision: "server draft description",
  }]);
});

test("same-field graph saves serialize the preflight with the write", async () => {
  let content = "old";
  const writes: string[] = [];
  const { view } = await textSaveHarness({
    node: async () => ({ node: { label: "A", status: "provisional", content } }),
    updateNode: async (_label, payload) => {
      await settle();
      content = String(payload.content);
      writes.push(content);
    },
  });
  await Promise.all([
    view.__receive(saveText("node:A:content", "first", "old")),
    view.__receive(saveText("node:A:content", "second", "old")),
  ]);
  assert.deepEqual(writes, ["first"]);
  assert.equal(posted().at(-1)!.type, "smartfield:conflict");
  assert.equal(posted().at(-1)!.serverValue, "first");
});

test("graph saves offer the inspector's deliberate review override", async () => {
  const writes: unknown[] = [];
  const { view } = await textSaveHarness({
    node: async () => ({ node: { label: "A", status: "provisional", content: "old" } }),
    updateNode: async (_label, payload) => {
      writes.push(payload);
      if (writes.length === 1) throw new BackendHttpError(400, "Pass override_review=true", "Pass override_review=true");
    },
  });
  responses.showWarningMessage.push(OVERRIDE_REVIEW_ACTION);
  await view.__receive(saveText("node:A:content", "replacement", "old"));
  assert.equal(recorded.showWarningMessage.length, 1);
  assert.deepEqual(writes, [{ content: "replacement" }, { content: "replacement", override_review: true }]);
  assert.equal(posted()[0].type, "smartfield:saved");
});

test("graph text write failures reach the field and allow a later retry", async () => {
  let fails = true;
  const { view, lines } = await textSaveHarness({
    node: async () => ({ node: { label: "A", status: "provisional", content: "old" } }),
    updateNode: async () => { if (fails) throw new Error("Node is locked"); },
  });
  await view.__receive(saveText("node:A:content", "replacement", "old"));
  assert.deepEqual(posted()[0], {
    type: "smartfield:error", fieldId: "node:A:content", message: "Node is locked",
  });
  assert.equal(lines.length, 1);
  fails = false;
  await view.__receive(saveText("node:A:content", "replacement", "old"));
  assert.ok(posted().some((message) => message.type === "smartfield:saved"));
});

test("a committed graph save remains acknowledged when detail refresh fails", async () => {
  const { view, lines } = await textSaveHarness({
    node: async () => { throw new Error("detail unavailable"); },
    updateNode: async () => undefined,
  });
  await view.__receive(saveText("node:A:content", "replacement", null));
  assert.deepEqual(posted(), [{ type: "smartfield:saved", fieldId: "node:A:content", revision: "replacement" }]);
  assert.match(lines[0], /detail refresh failed/);
});

test("unsupported graph fields return a field error without a daemon write", async () => {
  const { view } = await textSaveHarness({
    updateNode: async () => { assert.fail("unsupported field must not write"); },
  });
  await view.__receive(saveText("node:A:notes", "private notes", null));
  assert.equal(posted()[0].type, "smartfield:error");
  assert.equal(posted()[0].fieldId, "node:A:notes");
});

test("graph refresh posts native context and never emits legacy layout messages", async () => {
  resetVscodeMock();
  const snapshots = [
    graph([node("A")], "h1"),
    graph([node("A"), node("B", { target_id: "goal-1" })], "h2"),
    graph([node("A"), node("B", { target_id: "goal-1" })], "h3"),
  ];
  const client = nativeClient(snapshots, { activate: () => nativeSnapshot(7) });
  const panel = new GraphPanel(
    extensionContext(),
    async () => client,
    () => ({}) as never,
    async () => undefined,
    async () => undefined,
    () => undefined,
    new TypedEventRegistry(),
  );

  await panel.open();
  const webviewPanel = recorded.webviewPanels.at(-1)!;
  await webviewPanel.__receive({ type: "ready" });
  assert.equal(posted()[0].type, "graph-context");
  assert.deepEqual(posted()[0].nodes, [node("A")]);
  assert.equal(posted()[1].type, "native-layout");

  recorded.posted.length = 0;
  await panel.refresh();
  assert.equal(posted()[0].type, "graph-context");
  assert.equal(posted()[1].type, "native-layout");
  assert.equal(posted().some((message) => message.type === "init" || message.type === "graph-delta"), false);
});

test("the graph only reads saved clusters while cartography is enabled", async () => {
  resetVscodeMock();
  const state = new ExtensionState();
  state.update({ connected: true });
  const client = nativeClient([graph([node("A")], "h1")]);
  const cluster = {
    cluster_id: "cluster:old", label: "Saved", member_ids: ["A"], summary: "",
    parent_cluster_id: null, quality_warnings: [], computed_quality_warnings: [],
  };
  let reads = 0;
  client.clusters = async () => {
    reads++;
    return { cluster_graphs: [{ cluster_graph_id: "main", clusters: [cluster], edges: [] }] };
  };
  const panel = new GraphPanel(extensionContext(), async () => client, () => state.snapshot(),
    async () => undefined, async () => undefined, () => undefined, new TypedEventRegistry());
  await panel.open();
  const view = recorded.webviewPanels.at(-1)!;
  try {
    await view.__receive({ type: "ready" });
    const context = () => posted().filter((message) => message.type === "graph-context").at(-1)!;
    assert.deepEqual(context().clusters, []);
    assert.equal(reads, 0);

    state.update({ settings: { capabilities: { cartography: { enabled: true } } } });
    await panel.refresh();
    assert.equal(context().cartographyEnabled, true);
    assert.deepEqual(context().clusters, [cluster]);
    assert.equal(reads, 1);

    state.update({ settings: { capabilities: { cartography: { enabled: false } } } });
    await panel.refresh();
    assert.equal(context().cartographyEnabled, false);
    assert.deepEqual(context().clusters, []);
    assert.equal(reads, 1);
  } finally {
    view.dispose();
  }
});

test("layout events read cached native state without activation or graph fetch", async () => {
  resetVscodeMock();
  const snapshots = [graph([node("A")], "h1")];
  let graphCalls = 0;
  let activateCalls = 0;
  let getCalls = 0;
  const client = nativeClient(snapshots, {
    get: () => {
      getCalls += 1;
      return nativeSnapshot(2);
    },
    activate: () => {
      activateCalls += 1;
      return nativeSnapshot(1);
    },
  });
  const originalGraph = client.graph;
  client.graph = async () => {
    graphCalls += 1;
    return originalGraph();
  };
  const registry = new TypedEventRegistry();
  const panel = new GraphPanel(
    extensionContext(),
    async () => client,
    () => ({}) as never,
    async () => undefined,
    async () => undefined,
    () => undefined,
    registry,
  );

  await panel.open();
  const webviewPanel = recorded.webviewPanels.at(-1)!;
  await webviewPanel.__receive({ type: "ready" });
  recorded.posted.length = 0;
  assert.equal(activateCalls, 1);
  assert.equal(getCalls, 0);
  assert.equal(graphCalls, 1);

  registry.dispatch("layout_changed", { revision: 1 });
  await settle();
  assert.equal(getCalls, 1);
  assert.equal(activateCalls, 1);
  assert.equal(graphCalls, 1);
  assert.equal(posted()[0].type, "native-layout");
});

test("a cached read activates a changed daemon connection before hello", async () => {
  resetVscodeMock();
  const old = nativeClient([graph([node("A")], "h1")]);
  const nextActivated: string[] = [];
  const next = nativeClient([graph([node("A")], "h1")], {
    activate: (clientId) => {
      nextActivated.push(clientId);
      return nativeSnapshot(2);
    },
  });
  Object.defineProperty(next, "connectionGeneration", { value: "generation-2" });
  let current: BackendClient = old;
  const registry = new TypedEventRegistry();
  const panel = new GraphPanel(
    extensionContext(),
    async () => current,
    () => ({}) as never,
    async () => undefined,
    async () => undefined,
    () => undefined,
    registry,
  );

  await panel.open();
  const webviewPanel = recorded.webviewPanels.at(-1)!;
  await webviewPanel.__receive({ type: "ready" });
  recorded.posted.length = 0;

  current = next;
  registry.dispatch("layout_changed", { revision: 2 });
  await settle();
  await settle();
  assert.equal(nextActivated.length, 1);
  assert.equal(posted().at(-1)!.type, "native-layout");
});

test("a new client object for the same daemon connection keeps the native lease", async () => {
  resetVscodeMock();
  const activated: string[] = [];
  const deactivated: string[] = [];
  let reads = 0;
  // The lifecycle refresh builds a client per state read; the URL and token,
  // and so the generation, stay the daemon's.
  const build = (name: string): BackendClient => nativeClient([graph([node("A")], "h1")], {
    activate: (clientId) => {
      activated.push(clientId);
      return nativeSnapshot(1);
    },
    get: () => {
      reads += 1;
      return nativeSnapshot(2);
    },
    onDeactivate: (clientId) => deactivated.push(`${name}:${clientId}`),
  });
  let current = build("first");
  const registry = new TypedEventRegistry();
  const panel = new GraphPanel(
    extensionContext(),
    async () => current,
    () => ({}) as never,
    async () => undefined,
    async () => undefined,
    () => undefined,
    registry,
  );

  await panel.open();
  const webviewPanel = recorded.webviewPanels.at(-1)!;
  await webviewPanel.__receive({ type: "ready" });
  assert.equal(activated.length, 1);

  current = build("second");
  recorded.posted.length = 0;
  await panel.refresh();
  await settle();
  assert.deepEqual(deactivated, []);
  assert.deepEqual(activated, [activated[0], activated[0]]);
  assert.deepEqual(posted().map((message) => message.type), ["graph-context", "native-layout"]);

  // A cached read through the handed-over client still reaches the webview.
  recorded.posted.length = 0;
  registry.dispatch("layout_changed", { revision: 2 });
  await settle();
  assert.equal(reads, 1);
  assert.equal(activated.length, 2);
  assert.deepEqual(posted().map((message) => message.type), ["native-layout"]);

  // Closing the panel releases the carried id through the client it now holds.
  webviewPanel.dispose();
  await settle();
  assert.deepEqual(deactivated, [`second:${activated[0]}`]);
});

test("a changed connection falls back to cached GET when activation fails", async () => {
  resetVscodeMock();
  const old = nativeClient([graph([node("A")], "h1")]);
  let activationAttempts = 0;
  let getCalls = 0;
  const next = nativeClient([graph([node("A")], "h1")], {
    activate: () => {
      activationAttempts += 1;
      throw new Error("native executable unavailable");
    },
    get: () => {
      getCalls += 1;
      return nativeSnapshot(2);
    },
  });
  Object.defineProperty(next, "connectionGeneration", { value: "generation-2" });
  let current: BackendClient = old;
  const registry = new TypedEventRegistry();
  const panel = new GraphPanel(
    extensionContext(),
    async () => current,
    () => ({}) as never,
    async () => undefined,
    async () => undefined,
    () => undefined,
    registry,
  );

  await panel.open();
  const webviewPanel = recorded.webviewPanels.at(-1)!;
  await webviewPanel.__receive({ type: "ready" });
  recorded.posted.length = 0;

  current = next;
  registry.dispatch("layout_changed", { revision: 2 });
  await settle();
  await settle();
  assert.equal(activationAttempts, 1);
  assert.equal(getCalls, 1);
  assert.equal(posted().at(-1)!.type, "native-layout");
});

test("a revived panel starts the native lease when it becomes ready", async () => {
  resetVscodeMock();
  const workspaceState = makeMemento();
  await workspaceState.update(WORKBENCH_LAYOUT_KEY, { dock: "right", width: 512, height: 360 });
  const client = nativeClient([graph([node("A")], "h1")]);
  const panel = new GraphPanel(
    extensionContext(workspaceState),
    async () => client,
    () => ({}) as never,
    async () => undefined,
    async () => undefined,
    () => undefined,
    new TypedEventRegistry(),
  );
  const originalSetInterval = globalThis.setInterval;
  const delays: number[] = [];
  globalThis.setInterval = ((handler: any, timeout?: any) => {
    delays.push(Number(timeout));
    return originalSetInterval(handler, timeout);
  }) as typeof globalThis.setInterval;
  const revived = makeWebviewPanel();
  try {
    await panel.reviveWith(revived as any, () => panel.refresh({ activateNative: true }));
    assert.deepEqual(delays, []);
    await revived.__receive({ type: "ready" });
    await revived.__receive({ type: "ready" });
    assert.deepEqual(delays, [30_000]);
    assert.deepEqual(posted().filter((message) => message.type === "workbench-layout"), [{
      type: "workbench-layout", layout: { dock: "right", width: 512, height: 360 },
    }]);
  } finally {
    globalThis.setInterval = originalSetInterval;
    revived.dispose();
  }
});

test("retry-layout uses the explicit daemon retry endpoint", async () => {
  resetVscodeMock();
  let retryCalls = 0;
  const client = nativeClient([graph([node("A")], "h1")], {
    retry: () => {
      retryCalls += 1;
      return nativeSnapshot(3);
    },
  });
  const panel = new GraphPanel(
    extensionContext(),
    async () => client,
    () => ({}) as never,
    async () => undefined,
    async () => undefined,
    () => undefined,
    new TypedEventRegistry(),
  );

  await panel.open();
  const webviewPanel = recorded.webviewPanels.at(-1)!;
  await webviewPanel.__receive({ type: "ready" });
  recorded.posted.length = 0;

  await webviewPanel.__receive({ type: "retry-layout" });
  assert.equal(retryCalls, 1);
  assert.equal(posted().filter((message) => message.type === "native-layout").at(-1)?.type, "native-layout");
  assert.equal(posted().at(-1)!.type, "native-layout-action-finished");
});

test("recompute-layout uses the coordinator and coalesces duplicate host messages", async () => {
  resetVscodeMock();
  let recomputeCalls = 0;
  let release!: (snapshot: Record<string, unknown>) => void;
  const client = nativeClient([graph([node("A")], "h1")], {
    recompute: () => {
      recomputeCalls += 1;
      return new Promise<Record<string, unknown>>((resolve) => { release = resolve; });
    },
  });
  const panel = new GraphPanel(
    extensionContext(),
    async () => client,
    () => ({}) as never,
    async () => undefined,
    async () => undefined,
    () => undefined,
    new TypedEventRegistry(),
  );

  await panel.open();
  const webviewPanel = recorded.webviewPanels.at(-1)!;
  await webviewPanel.__receive({ type: "ready" });
  recorded.posted.length = 0;

  const first = webviewPanel.__receive({ type: "recompute-layout" });
  await settle();
  const duplicate = webviewPanel.__receive({ type: "recompute-layout" });
  await settle();
  assert.equal(recomputeCalls, 1);
  release(nativeSnapshot(4));
  await Promise.all([first, duplicate]);

  assert.equal(recomputeCalls, 1);
  const snapshot = posted().filter((message) => message.type === "native-layout").at(-1);
  assert.equal(snapshot?.type, "native-layout");
  assert.equal((snapshot?.layout as Record<string, unknown>).revision, 4);
  assert.equal(posted().at(-1)!.type, "native-layout-action-finished");
});

test("layout action completion survives an epoch change after refresh failure", async () => {
  resetVscodeMock();
  let recomputeCalls = 0;
  let release!: (snapshot: Record<string, unknown>) => void;
  const client = nativeClient([graph([node("A")], "h1")], {
    recompute: () => {
      recomputeCalls += 1;
      return new Promise<Record<string, unknown>>((resolve) => { release = resolve; });
    },
  });
  let graphCalls = 0;
  (client as unknown as { graph: () => Promise<GraphResponse> }).graph = async () => {
    graphCalls += 1;
    if (graphCalls > 1) throw new Error("refresh graph unavailable");
    return graph([node("A")], "h1");
  };
  const panel = new GraphPanel(
    extensionContext(),
    async () => client,
    () => ({}) as never,
    async () => undefined,
    async () => undefined,
    () => undefined,
    new TypedEventRegistry(),
  );

  await panel.open();
  const webviewPanel = recorded.webviewPanels.at(-1)!;
  await webviewPanel.__receive({ type: "ready" });
  recorded.posted.length = 0;
  const action = webviewPanel.__receive({ type: "recompute-layout" });
  await settle();
  assert.equal(recomputeCalls, 1);

  await panel.refresh({ activateNative: true });
  release(nativeSnapshot(5));
  await action;

  const completion = posted().at(-1)!;
  assert.equal(completion.type, "native-layout-action-finished");
  assert.equal(posted().some((message) => message.type === "native-layout"), false,
    "the obsolete epoch's snapshot remains discarded");
});

test("a failed layout action and cached snapshot read reports a recoverable error", async () => {
  resetVscodeMock();
  const client = nativeClient([graph([node("A")], "h1")], {
    get: () => { throw new Error("GET unavailable"); },
    recompute: () => { throw new Error("POST unavailable"); },
  });
  const panel = new GraphPanel(
    extensionContext(),
    async () => client,
    () => ({}) as never,
    async () => undefined,
    async () => undefined,
    () => undefined,
    new TypedEventRegistry(),
  );

  await panel.open();
  const webviewPanel = recorded.webviewPanels.at(-1)!;
  await webviewPanel.__receive({ type: "ready" });
  recorded.posted.length = 0;
  await webviewPanel.__receive({ type: "recompute-layout" });

  const completion = posted().at(-1)!;
  assert.equal(completion.type, "native-layout-action-finished");
  assert.equal("updating" in completion, false, "the webview derives this from its latest snapshot");
  assert.match(String(completion.error), /layout recompute failed: POST unavailable/);
  assert.match(String(completion.error), /cached layout status is unavailable: GET unavailable/);
});

test("disposal releases the native lease and reopen uses a new client id", async () => {
  resetVscodeMock();
  const activated: string[] = [];
  const deactivated: string[] = [];
  const client = nativeClient([graph([node("A")], "h1"), graph([node("A")], "h1")], {
    activate: (clientId) => {
      activated.push(clientId);
      return nativeSnapshot(1);
    },
    onDeactivate: (clientId) => deactivated.push(clientId),
  });
  const panel = new GraphPanel(
    extensionContext(),
    async () => client,
    () => ({}) as never,
    async () => undefined,
    async () => undefined,
    () => undefined,
    new TypedEventRegistry(),
  );

  await panel.open();
  const first = recorded.webviewPanels.at(-1)!;
  await first.__receive({ type: "ready" });
  first.dispose();
  await settle();
  assert.equal(deactivated.length, 1);

  await panel.open();
  const second = recorded.webviewPanels.at(-1)!;
  await second.__receive({ type: "ready" });
  assert.equal(activated.length, 2);
  assert.notEqual(activated[0], activated[1]);
  assert.equal(deactivated[0], activated[0]);
});

test("hello swaps a changed daemon client and renews only the new lease", async () => {
  resetVscodeMock();
  let current = nativeClient([graph([node("A")], "h1"), graph([node("A")], "h2")]);
  const oldDeactivated: string[] = [];
  const old = current;
  old.deactivateNativeLayout = async (clientId: string) => {
    oldDeactivated.push(clientId);
    return { ok: true };
  };
  const nextActivated: string[] = [];
  current = nativeClient([graph([node("A")], "h2")], {
    activate: (clientId) => {
      nextActivated.push(clientId);
      return nativeSnapshot(2);
    },
  });
  Object.defineProperty(current, "connectionGeneration", { value: "generation-2" });
  // Start on the old connection, then hand the provider the replacement on
  // the hello frame emitted by the new event stream.
  let providerClient: BackendClient = old;
  const registry = new TypedEventRegistry();
  const panel = new GraphPanel(
    extensionContext(),
    async () => providerClient,
    () => ({}) as never,
    async () => undefined,
    async () => undefined,
    () => undefined,
    registry,
  );
  await panel.open();
  const webviewPanel = recorded.webviewPanels.at(-1)!;
  await webviewPanel.__receive({ type: "ready" });
  recorded.posted.length = 0;

  providerClient = current;
  registry.dispatch("hello", { initialized: true });
  await settle();
  await settle();
  assert.equal(nextActivated.length, 1);
  assert.equal(oldDeactivated.length, 1);
  assert.equal(posted().at(-1)!.type, "native-layout");
});

test("workbench layout validates, persists per workspace, and restores across graph panel reopen", async () => {
  resetVscodeMock();
  const workspaceState = makeMemento();
  await workspaceState.update(WORKBENCH_LAYOUT_KEY, { dock: "bottom", width: 640.4, height: 320.6 });
  const snapshots = [graph([node("A")], "h1"), graph([node("A")], "h1")];
  const client = nativeClient(snapshots);
  const panel = new GraphPanel(
    extensionContext(workspaceState),
    async () => client,
    () => ({}) as never,
    async () => undefined,
    async () => undefined,
    () => undefined,
    new TypedEventRegistry(),
  );

  await panel.open();
  const firstWebview = recorded.webviewPanels.at(-1)!;
  await firstWebview.__receive({ type: "ready" });
  assert.deepEqual(posted().filter((message) => message.type === "workbench-layout"), [{
    type: "workbench-layout", layout: { dock: "bottom", width: 640, height: 321 },
  }]);

  await firstWebview.__receive({
    type: "set-workbench-layout", layout: { dock: "right", width: 812.6, height: 400.4 },
  });
  assert.deepEqual(workspaceState.get(WORKBENCH_LAYOUT_KEY), { dock: "right", width: 813, height: 400 });
  for (const layout of [
    { dock: "left", width: 700, height: 300 },
    { dock: "bottom", width: 700 },
    { dock: "auto", width: -4, height: 300 },
    { dock: "right", width: 700, height: Number.POSITIVE_INFINITY },
    null,
  ]) {
    await firstWebview.__receive({ type: "set-workbench-layout", layout });
  }
  assert.deepEqual(workspaceState.get(WORKBENCH_LAYOUT_KEY), { dock: "right", width: 813, height: 400 },
    "invalid layout objects leave the complete saved preference intact");

  firstWebview.dispose();
  recorded.posted.length = 0;
  await panel.open();
  const reopenedWebview = recorded.webviewPanels.at(-1)!;
  await reopenedWebview.__receive({ type: "ready" });
  assert.deepEqual(posted().filter((message) => message.type === "workbench-layout"), [{
    type: "workbench-layout", layout: { dock: "right", width: 813, height: 400 },
  }]);
});

// The workbench's repair levers flip the stored leaves, so the host sends the
// leaves as stored, plus the umbrella that can put a permission in force
// without setting one — the lever needs both to label itself honestly.
async function workflowSettingsFor(
  workflow: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  resetVscodeMock();
  const client = {
    ...nativeClient([graph([node("A")], "h1")]),
    node: async () => ({ node: { label: "A" } }),
    blame: async () => null,
    settings: async () => ({ workflow }),
  } as unknown as BackendClient;
  const panel = new GraphPanel(
    extensionContext(),
    async () => client,
    () => ({}) as never,
    async () => undefined,
    async () => undefined,
    () => undefined,
    new TypedEventRegistry(),
  );
  await panel.open();
  const webviewPanel = recorded.webviewPanels.at(-1)!;
  await webviewPanel.__receive({ type: "ready" });
  recorded.posted.length = 0;
  await webviewPanel.__receive({ type: "fetch-node", label: "A" });
  await settle();
  const detail = posted().find((message) => message.type === "node-detail")!.detail as Record<
    string,
    unknown
  >;
  return detail.workflow_settings as Record<string, unknown>;
}

test("the levers carry the leaves exactly as stored", async () => {
  assert.deepEqual(
    await workflowSettingsFor({
      flag_repair_mode: true,
      auto_node_edits: false,
      auto_flag_clearing: false,
    }),
    {
      flag_repair_mode: true,
      auto_node_edits: false,
      auto_flag_clearing: false,
      full_auto: false,
    },
  );
});

test("the umbrella rides along without being folded into any leaf", async () => {
  assert.deepEqual(
    await workflowSettingsFor({
      flag_repair_mode: false,
      auto_node_edits: false,
      auto_flag_clearing: false,
      full_auto: true,
    }),
    {
      flag_repair_mode: false,
      auto_node_edits: false,
      auto_flag_clearing: false,
      full_auto: true,
    },
  );
});

test("an absent workflow block reports everything off", async () => {
  assert.deepEqual(await workflowSettingsFor({}), {
    flag_repair_mode: false,
    auto_node_edits: false,
    auto_flag_clearing: false,
    full_auto: false,
  });
});

test("graph context supplies literature keys for every prose surface, independently of node details", async () => {
  resetVscodeMock();
  let content = "A statement without links.";
  let catalogReads = 0;
  let catalogUnavailable = false;
  const logs: string[] = [];
  const client = {
    ...nativeClient([graph([node("A")], "h1")]),
    node: async () => ({ node: { label: "A", content } }),
    blame: async () => null,
    settings: async () => ({ workflow: {} }),
    getLiteratureState: async () => {
      catalogReads += 1;
      if (catalogUnavailable) throw new Error("catalog offline");
      return { papers: [{ paper_key: "Sahoo:2018lxl" }] };
    },
  } as unknown as BackendClient;
  const panel = new GraphPanel(
    extensionContext(), async () => client, () => ({}) as never,
    async () => undefined, async () => undefined, (line) => logs.push(line), new TypedEventRegistry(),
  );
  await panel.open();
  const view = recorded.webviewPanels.at(-1)!;
  await view.__receive({ type: "ready" });
  const fetchDetail = async () => {
    recorded.posted.length = 0;
    await view.__receive({ type: "fetch-node", label: "A" });
    return posted().find((message) => message.type === "node-detail")!.detail as Record<string, unknown>;
  };
  assert.deepEqual(posted().find((message) => message.type === "graph-context")!.literatureKeys, ["Sahoo:2018lxl"]);
  const initialReads = catalogReads;
  assert.ok(initialReads > 0);
  await fetchDetail();
  content = "See [Sahoo 2018](Sahoo:2018lxl).";
  await fetchDetail();
  assert.equal(catalogReads, initialReads, "node clicks do not reread the shared catalog");
  catalogUnavailable = true;
  recorded.posted.length = 0;
  await panel.refresh();
  assert.deepEqual(posted().find((message) => message.type === "graph-context")!.literatureKeys, []);
  assert.ok(logs.some((line) => line.includes("catalog offline")));
});

test("a literature click forwards its destination without opening a node or target", async () => {
  resetVscodeMock();
  const opened: string[] = [];
  const references: string[] = [];
  const client = nativeClient([graph([node("A")], "h1")]);
  const panel = new GraphPanel(
    extensionContext(), async () => client, () => ({}) as never,
    async (label) => { opened.push(label); }, async (target) => { opened.push(target); },
    () => undefined, new TypedEventRegistry(), async (reference) => { references.push(reference); },
  );
  await panel.open();
  const view = recorded.webviewPanels.at(-1)!;
  await view.__receive({ type: "ready" });
  await view.__receive({ type: "open-literature-reference", reference: "Sahoo:2018lxl:main.tex:18:eq:2" });
  await view.__receive({ type: "open-literature-reference", reference: {} });
  assert.deepEqual(references, ["Sahoo:2018lxl:main.tex:18:eq:2"]);
  assert.deepEqual(opened, []);
});

// The Output channel is a live surface only: nothing keeps it, so a webview
// failure would leave no trace in the project's log. The panel mirrors each
// one into the daemon log, and the webview's recovery loop re-emitting the same
// text is what the mirror has to survive.
type ViewerErrorHarness = {
  lines: string[];
  webview: () => { __receive: (message: unknown) => Promise<void>; dispose: () => void };
  reopen: () => Promise<void>;
};

function viewerErrorHarness(
  logViewerError: (message: string) => Promise<unknown>,
): ViewerErrorHarness {
  resetVscodeMock();
  const lines: string[] = [];
  const client = {
    ...nativeClient([graph([node("A")], "h1")]),
    logViewerError,
  } as unknown as BackendClient;
  const panel = new GraphPanel(
    extensionContext(),
    async () => client,
    () => ({}) as never,
    async () => undefined,
    async () => undefined,
    (line: string) => lines.push(line),
    new TypedEventRegistry(),
  );
  const webview = () => recorded.webviewPanels.at(-1)!;
  const reopen = async () => {
    await panel.open();
    await webview().__receive({ type: "ready" });
  };
  return { lines, webview, reopen };
}

test("a viewer error reaches the daemon log exactly once per distinct message", async () => {
  const logged: string[] = [];
  const harness = viewerErrorHarness(async (message: string) => {
    logged.push(message);
    return { ok: true };
  });
  await harness.reopen();

  await harness.webview().__receive({ type: "viewer-error", message: "hierarchy payload absent" });
  assert.deepEqual(logged, ["hierarchy payload absent"]);
  assert.deepEqual(harness.lines, ["Graph viewer (webview): hierarchy payload absent"]);

  // The recovery loop re-enters the same failing build; only the first is news.
  await harness.webview().__receive({ type: "viewer-error", message: "hierarchy payload absent" });
  await harness.webview().__receive({ type: "viewer-error", message: "hierarchy payload absent" });
  assert.deepEqual(logged, ["hierarchy payload absent"], "consecutive repeats are suppressed");
  assert.equal(harness.lines.length, 3, "the Output channel still sees every occurrence");

  // Dedupe is consecutive-only: a different failure, then the first again, both log.
  await harness.webview().__receive({ type: "viewer-error", message: "layout state drifted" });
  await harness.webview().__receive({ type: "viewer-error", message: "hierarchy payload absent" });
  assert.deepEqual(logged, [
    "hierarchy payload absent",
    "layout state drifted",
    "hierarchy payload absent",
  ]);

  // A reopened panel is a new session; its first error is news again.
  harness.webview().dispose();
  await harness.reopen();
  await harness.webview().__receive({ type: "viewer-error", message: "hierarchy payload absent" });
  assert.equal(logged.length, 4);
  assert.equal(logged.at(-1), "hierarchy payload absent");
});

test("a message the webview omits still names something in the log", async () => {
  const logged: string[] = [];
  const harness = viewerErrorHarness(async (message: string) => {
    logged.push(message);
    return { ok: true };
  });
  await harness.reopen();

  await harness.webview().__receive({ type: "viewer-error" });
  assert.deepEqual(logged, ["unknown error"]);
});

test("a daemon that refuses the viewer-error log leaves the panel working", async () => {
  const logged: string[] = [];
  const harness = viewerErrorHarness(async (message: string) => {
    logged.push(message);
    throw new Error("connect ECONNREFUSED");
  });
  await harness.reopen();
  recorded.posted.length = 0;

  await harness.webview().__receive({ type: "viewer-error", message: "renderer threw" });
  assert.deepEqual(logged, ["renderer threw"], "the attempt was made");
  assert.deepEqual(harness.lines, ["Graph viewer (webview): renderer threw"]);

  // The rejection was swallowed rather than surfaced through handleError, and
  // the panel answers the next message normally.
  await harness.webview().__receive({ type: "request-full-init" });
  await settle();
  assert.deepEqual(harness.lines, ["Graph viewer (webview): renderer threw"]);
  assert.equal(posted().at(-1)!.type, "native-layout");
});

test("graph refresh posts the graph's context on every refresh, an unchanged graph's too", async () => {
  // A Critic round's closing changes no node the graph serves; the reader
  // learns of it only by fetching its passage again on this context.
  resetVscodeMock();
  const client = nativeClient([graph([node("A")], "h1")]);
  const panel = new GraphPanel(
    extensionContext(),
    async () => client,
    () => ({}) as never,
    async () => undefined,
    async () => undefined,
    () => undefined,
    new TypedEventRegistry(),
  );
  await panel.open();
  await recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });
  for (let refresh = 0; refresh < 2; refresh += 1) {
    recorded.posted.length = 0;
    await panel.refresh();
    const contexts = posted().filter((message) => message.type === "graph-context");
    assert.equal(contexts.length, 1, `refresh ${refresh + 1}`);
    assert.deepEqual(contexts[0].nodes, [node("A")]);
  }
});
