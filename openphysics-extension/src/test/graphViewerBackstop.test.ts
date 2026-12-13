/**
 * The layout backstop, seen from the webview.
 *
 * A stored address space that no longer fits its own geometry replays cold and
 * the viewer says "layout was reorganized" — a note the user can act on and an
 * operator cannot. `hierarchyLayout.test.ts` pins that the cold retry keeps
 * the warm failure's text; this file pins that main.ts sends it to the host on
 * the `viewer-error` channel the panel mirrors into the daemon log, and that
 * the user-facing note is unchanged — from the initial build and from the
 * incremental rebuild alike.
 */
import { strict as assert } from "node:assert";
import { before, test } from "node:test";
import { JSDOM } from "jsdom";

import { buildHierarchyLayout } from "../webview/graph/hierarchyLayout";
import { buildHierarchyLayoutInput } from "../webview/graph/hierarchyInput";
import type {
  GraphHierarchyPayloadV1,
  HierarchyFoldStateV2,
} from "../webview/graph/hierarchyTypes";
import type { GraphPayloadNode, InitPayload } from "../webview/graph/scene";
import { fixturePayload } from "./graphFixture";

/** A fold state whose stored addresses no longer satisfy the surface invariants. */
function poisonedFoldState(payload: InitPayload): HierarchyFoldStateV2 {
  const cold = buildHierarchyLayout(buildHierarchyLayoutInput(payload.hierarchy, payload.nodes));
  const poisoned = structuredClone(cold.state);
  const [first] = Object.keys(poisoned.nodeOffsets);
  assert.ok(first, "the fixture places at least one node");
  poisoned.nodeOffsets[first] = poisoned.nodeOffsets[first] + 5000;
  return poisoned;
}

/**
 * A delta that moves a node from one goal to another: a structural change the
 * stored goal geometry cannot absorb, so the incremental rebuild falls to the
 * same cold backstop a drifted state does.
 */
function retargetDelta(payload: InitPayload): {
  changed: GraphPayloadNode[];
  hierarchy: GraphHierarchyPayloadV1;
} {
  const attributed = payload.hierarchy.node_homes.filter((home) => home.target_id !== null);
  const moved = attributed[0];
  assert.ok(moved, "the fixture attributes at least one node to a goal");
  const destination = attributed.find((home) => home.target_id !== moved.target_id)?.target_id;
  assert.ok(destination, "the fixture carries at least two goals");
  const node = payload.nodes.find((candidate) => candidate.label === moved.label);
  assert.ok(node, "the moved node is on the wire");
  return {
    changed: [{ ...node, target_id: destination }],
    hierarchy: {
      ...payload.hierarchy,
      node_homes: payload.hierarchy.node_homes.map((home) =>
        home.label === moved.label ? { ...home, target_id: destination } : home,
      ),
    },
  };
}

/** The delta path reports from the renderer transition's continuation, so the
 *  host channel is read once it has settled rather than on the next tick. */
async function postsOfType(
  posted: Array<Record<string, unknown>>,
  type: string,
): Promise<Array<Record<string, unknown>>> {
  const deadline = Date.now() + 5000;
  for (;;) {
    const hits = posted.filter((message) => message.type === type);
    if (hits.length > 0 || Date.now() > deadline) return hits;
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
}

interface DomHarness {
  window: JSDOM["window"];
  posted: Array<Record<string, unknown>>;
}

/**
 * The webview's runtime: a DOM, a canvas the adapter can paint into, and the
 * host message channel main.ts captures at module load. The runtime belongs to
 * the file rather than to a test — main.ts is a module with load-time side
 * effects, and the renderer's own timers outlive any single assertion. The
 * test runner gives each file its own process, which is what retires it.
 */
function installWebviewRuntime(): DomHarness {
  const dom = new JSDOM("<!doctype html><html><head></head><body></body></html>");
  const globals = globalThis as Record<string, unknown>;
  const assign = (key: string, value: unknown): void => {
    Object.defineProperty(globals, key, { configurable: true, writable: true, value });
  };

  class FakePath2D {
    constructor(readonly source?: string) {}
    moveTo(): void {}
    lineTo(): void {}
    closePath(): void {}
  }
  const context = new Proxy(
    { measureText: (value: string) => ({ width: value.length * 6 }), isPointInPath: () => false },
    {
      get: (targetObject: Record<string, unknown>, property: string) =>
        property in targetObject ? targetObject[property] : () => undefined,
      set: () => true,
    },
  ) as unknown as CanvasRenderingContext2D;
  Object.defineProperty(dom.window.HTMLCanvasElement.prototype, "getContext", {
    configurable: true,
    value: () => context,
  });
  Object.defineProperty(dom.window, "matchMedia", {
    configurable: true,
    value: () => ({
      matches: false,
      media: "",
      onchange: null,
      addListener: () => undefined,
      removeListener: () => undefined,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
      dispatchEvent: () => false,
    }),
  });
  // Frames are queued and never run: these tests read what `applyInit`
  // decides, and a paint landing after the DOM is torn down is only noise.
  let frameHandle = 0;
  const requestAnimationFrame = (_callback: FrameRequestCallback): number => (frameHandle += 1);
  const cancelAnimationFrame = (_handle: number): void => undefined;

  const posted: Array<Record<string, unknown>> = [];
  let persisted: unknown = {};
  assign("acquireVsCodeApi", () => ({
    postMessage: (message: unknown) => {
      if (typeof message === "object" && message !== null) posted.push(message as Record<string, unknown>);
    },
    getState: () => persisted,
    setState: (value: unknown) => {
      persisted = value;
    },
  }));
  assign("window", dom.window);
  assign("document", dom.window.document);
  assign("navigator", dom.window.navigator);
  assign("HTMLElement", dom.window.HTMLElement);
  assign("HTMLInputElement", dom.window.HTMLInputElement);
  assign("HTMLTextAreaElement", dom.window.HTMLTextAreaElement);
  assign("HTMLCanvasElement", dom.window.HTMLCanvasElement);
  assign("Element", dom.window.Element);
  assign("Node", dom.window.Node);
  assign("MutationObserver", dom.window.MutationObserver);
  assign("Path2D", FakePath2D);
  assign("requestAnimationFrame", requestAnimationFrame);
  assign("cancelAnimationFrame", cancelAnimationFrame);
  assign("getComputedStyle", dom.window.getComputedStyle.bind(dom.window));
  assign("innerWidth", dom.window.innerWidth);
  assign("innerHeight", dom.window.innerHeight);
  assign("devicePixelRatio", dom.window.devicePixelRatio);
  Object.assign(dom.window, { Path2D: FakePath2D, requestAnimationFrame, cancelAnimationFrame });

  return { window: dom.window, posted };
}

let harness: DomHarness;

before(async () => {
  harness = installWebviewRuntime();
  // main.ts builds its shell and captures the host channel at module load, so
  // it may not be imported before the runtime above exists.
  await import("../webview/graph/main");
});

test("uncurated reader and references work before the first layout publication", () => {
  const send = (data: unknown) => harness.window.dispatchEvent(new harness.window.MessageEvent("message", { data }));
  const doc = harness.window.document;
  send({ type: "graph-context", nodes: [
    { label: "RAW_FIRST", draft_handle: "draft:FIRST", status: "prenode", dependencies: [] },
    { label: "RAW_SECOND", draft_handle: "draft:SECOND", status: "prenode", dependencies: [] },
  ], clusters: [], targets: [] });
  assert.equal(doc.querySelector(".uncurated-list-toggle")?.textContent, "Uncurated (2)");
  (doc.querySelector('[data-draft-handle="draft:FIRST"]') as HTMLButtonElement).click();
  assert.equal(doc.querySelector<HTMLElement>(".wb.open .wb-title")?.dataset.copy, "RAW_FIRST");
  assert.ok(harness.posted.some((message) => message.type === "fetch-node" && message.label === "RAW_FIRST"));
  send({ type: "node-detail", label: "RAW_FIRST", detail: {
    content: "Read [the other prenode](draft:SECOND).", description: "First unplaced Stage.",
  } });
  const reference = doc.querySelector<HTMLAnchorElement>('.wb a[data-op-reference="draft:SECOND"]');
  assert.ok(reference, "the semantic catalog resolves references before there is any geometry");
  reference.click();
  assert.equal(doc.querySelector<HTMLElement>(".wb.open .wb-title")?.dataset.copy, "RAW_FIRST");
  assert.equal(doc.querySelector<HTMLElement>(".uncurated-list-panel")?.hidden, false);
  assert.equal(doc.querySelector<HTMLElement>(".is-revealed")?.dataset.draftHandle, "draft:SECOND");
  const clear = doc.getElementById("clear-selection") as HTMLButtonElement;
  assert.equal(clear.disabled, false, "unplaced references can be explicitly dismissed without a copy selection");
  doc.dispatchEvent(new harness.window.KeyboardEvent("keydown", { bubbles: true, cancelable: true, key: "Escape" }));
  assert.equal(clear.disabled, true, "the list's scoped Escape consumes its locator");
  reference.click();
  assert.equal(clear.disabled, false);
  clear.click();
  assert.equal(doc.querySelector(".is-revealed"), null);
  assert.equal(doc.querySelector<HTMLElement>(".wb.open .wb-title")?.dataset.copy, "RAW_FIRST");
  assert.ok(!harness.posted.some((message) => ["recompute-layout", "retry-layout"].includes(String(message.type))));
  (doc.querySelector(".wb-close") as HTMLButtonElement).click();
});

function graphInteraction() {
  return (harness.window as unknown as { __OPENPHYSICS_GRAPH_DIAGNOSTICS__: {
    inspect(): { selection: string[]; interaction: { reference: string | null; preview: { kind: string; id: string } | null;
      readerSubject: { kind: string; id: string } | null }; camera: unknown };
  } }).__OPENPHYSICS_GRAPH_DIAGNOSTICS__.inspect();
}

function graphCore(): import("cytoscape").Core {
  const elements = [...harness.window.document.querySelectorAll("#canvas-host > div")];
  const cy = elements.map((element) => (element as HTMLElement & { _cyreg?: { cy: import("cytoscape").Core } })._cyreg?.cy)
    .find((candidate) => candidate !== undefined);
  assert.ok(cy, "the product renderer must install its graph core");
  return cy;
}

function emitGraphInput(target: { emit(events: string): unknown }, event: {
  type: string; originalEvent?: MouseEvent; position?: { x: number; y: number };
}): void {
  // Cytoscape accepts explicit input events; its emit declaration accepts only names.
  (target.emit as unknown as (input: typeof event) => void).call(target, event);
}

test("references preserve the reader and yield to explicit graph selections and dismissal", async () => {
  const send = (data: unknown) => harness.window.dispatchEvent(new harness.window.MessageEvent("message", { data }));
  const doc = harness.window.document;
  const payload = fixturePayload();
  send({ type: "init", ...payload, foldState: null });
  const [a, b, c] = payload.nodes.filter((node) => node.status !== "prenode").slice(0, 3).map((node) => node.label);
  const cy = graphCore();
  const tap = (label: string, modifiers: MouseEventInit = {}) => emitGraphInput(cy.getElementById(label), {
    type: "tap", originalEvent: new harness.window.MouseEvent("click", modifiers),
  });
  const reveal = () => send({ type: "reveal-reference", label: b });
  tap(a);
  const body = doc.querySelector<HTMLElement>(".wb-body")!;
  body.scrollTop = 42;
  reveal();
  assert.equal(graphInteraction().interaction.reference, b);
  assert.deepEqual(graphInteraction().selection, [a]);
  assert.deepEqual(graphInteraction().interaction.readerSubject, { kind: "node", id: a });
  assert.equal(doc.querySelector(".wb-body"), body);
  assert.equal(body.scrollTop, 42);

  const search = doc.getElementById("search") as HTMLInputElement;
  search.value = c;
  search.dispatchEvent(new harness.window.Event("input", { bubbles: true }));
  const camera = graphInteraction().camera;
  search.dispatchEvent(new harness.window.KeyboardEvent("keydown", { bubbles: true, key: "ArrowDown" }));
  assert.deepEqual(graphInteraction().interaction.preview, { kind: "node", id: c });
  assert.deepEqual(graphInteraction().camera, camera);
  search.dispatchEvent(new harness.window.KeyboardEvent("keydown", { bubbles: true, key: "Escape" }));
  assert.equal(graphInteraction().interaction.preview, null);
  assert.equal(graphInteraction().interaction.reference, b, "cancelling Find restores the earlier locator");
  assert.deepEqual(graphInteraction().selection, [a]);

  tap(b);
  assert.equal(graphInteraction().interaction.reference, null, "opening the reference target consumes its locator");
  assert.deepEqual(graphInteraction().selection, [b]);
  tap(a);
  reveal();
  tap(b, { shiftKey: true });
  assert.equal(graphInteraction().interaction.reference, null);
  assert.deepEqual(graphInteraction().selection, [a, b], "Shift still builds an intentional group");
  reveal();
  tap(c, { ctrlKey: true });
  assert.equal(graphInteraction().interaction.reference, null);
  assert.deepEqual(graphInteraction().selection, [a, b], "comparison preserves its roots");
  assert.deepEqual(graphInteraction().interaction.readerSubject, { kind: "node", id: a });
  reveal();
  emitGraphInput(cy, { type: "tap", position: { x: -1e6, y: -1e6 },
    originalEvent: new harness.window.MouseEvent("click", { shiftKey: true }) });
  assert.equal(graphInteraction().interaction.reference, b, "a modified missed pick preserves locator and selection");
  assert.deepEqual(graphInteraction().selection, [a, b]);
  send({ type: "graph-context", nodes: payload.nodes, clusters: payload.clusters, targets: payload.targets });
  assert.equal(graphInteraction().interaction.reference, b, "metadata refresh preserves the locator");
  assert.deepEqual(graphInteraction().selection, [a, b], "metadata refresh preserves intentional node groups");

  for (const key of ["Escape", "n", "f"]) {
    reveal();
    doc.dispatchEvent(new harness.window.KeyboardEvent("keydown", { bubbles: true, key }));
    assert.equal(graphInteraction().interaction.reference, null, key);
  }
  tap(a);
  const currentBody = doc.querySelector(".wb-body");
  reveal();
  cy.emit("boxend");
  cy.getElementById(b).emit("box");
  await Promise.resolve();
  assert.equal(graphInteraction().interaction.reference, null);
  assert.deepEqual(graphInteraction().selection, [a, b]);
  reveal();
  emitGraphInput(cy, { type: "tap", position: { x: -1e6, y: -1e6 } });
  assert.equal(graphInteraction().interaction.reference, null);
  assert.deepEqual(graphInteraction().selection, []);
  reveal();
  const clear = doc.getElementById("clear-selection") as HTMLButtonElement;
  assert.equal(clear.disabled, false, "reference-only emphasis keeps Clear reachable");
  clear.click();
  assert.equal(graphInteraction().interaction.reference, null);
  assert.equal(clear.disabled, true);
  assert.equal(doc.querySelector(".wb-body"), currentBody, "selection and locator dismissal keep the passage open");
});

test("reader container opens, history, and Find commit select their own subject", () => {
  const send = (data: unknown) => harness.window.dispatchEvent(new harness.window.MessageEvent("message", { data }));
  const doc = harness.window.document;
  const payload = fixturePayload();
  send({ type: "init", ...payload, foldState: null });
  const a = payload.nodes.find((node) => node.status !== "prenode" && node.target_id)!.label;
  const b = payload.nodes.find((node) => node.status !== "prenode" && node.label !== a)!.label;
  const cy = graphCore();
  const tap = () => cy.getElementById(a).emit("tap");
  const reveal = () => send({ type: "reveal-reference", label: b });
  const crumb = (prefix: string) => [...doc.querySelectorAll<HTMLButtonElement>('[aria-label="Reader path"] button')]
    .find((button) => button.textContent!.startsWith(prefix))!;
  tap();
  reveal();
  crumb("Stage:").click();
  assert.deepEqual(graphInteraction().selection, []);
  assert.equal(graphInteraction().interaction.reference, null);
  reveal();
  doc.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!.click();
  assert.deepEqual(graphInteraction().selection, [a], "Back restores the visited node as the selected node");
  assert.equal(graphInteraction().interaction.reference, null);
  reveal();
  doc.querySelector<HTMLButtonElement>('[data-reader-history="forward"]')!.click();
  assert.deepEqual(graphInteraction().selection, [], "Forward to a Stage clears the previous node selection");
  assert.equal(graphInteraction().interaction.reference, null);
  tap();
  reveal();
  crumb("Goal:").click();
  assert.deepEqual(graphInteraction().selection, []);
  assert.equal(graphInteraction().interaction.reference, null);
  tap();
  reveal();
  const search = doc.getElementById("search") as HTMLInputElement;
  search.value = b;
  search.dispatchEvent(new harness.window.Event("input", { bubbles: true }));
  search.dispatchEvent(new harness.window.KeyboardEvent("keydown", { bubbles: true, key: "Enter" }));
  assert.deepEqual(graphInteraction().selection, [b]);
  assert.equal(graphInteraction().interaction.reference, null, "committed navigation must not recreate a locator");
  assert.deepEqual(graphInteraction().interaction.readerSubject, { kind: "node", id: b });
  const draft = { label: "UNPLACED_PLAN", draft_handle: "draft:UNPLACED", status: "prenode", dependencies: [] };
  send({ type: "graph-context", nodes: [...payload.nodes, draft], clusters: payload.clusters, targets: payload.targets });
  reveal();
  doc.querySelector<HTMLButtonElement>('[data-draft-handle="draft:UNPLACED"]')!.click();
  assert.deepEqual(graphInteraction().selection, []);
  assert.equal(graphInteraction().interaction.reference, null);
  assert.equal(doc.querySelector<HTMLElement>(".wb-title")!.dataset.copy, draft.label);
  reveal();
  const body = doc.querySelector<HTMLElement>(".wb-body")!;
  body.scrollTop = 37;
  send({ type: "graph-context", nodes: [...payload.nodes, { ...draft, description: "Updated plan" }],
    clusters: payload.clusters, targets: payload.targets });
  assert.equal(graphInteraction().interaction.reference, b, "draft refresh is not an explicit reader open");
  assert.deepEqual(graphInteraction().selection, []);
  assert.equal(doc.querySelector(".wb-body")!.scrollTop, 37);
  (doc.querySelector(".wb-close") as HTMLButtonElement).click();
});

test("dismissing an unresolved reference prevents later geometry from reviving it", () => {
  const send = (data: unknown) => harness.window.dispatchEvent(new harness.window.MessageEvent("message", { data }));
  const doc = harness.window.document;
  const payload = fixturePayload();
  send({ type: "init", ...payload, foldState: null });
  (doc.getElementById("clear-selection") as HTMLButtonElement).click();
  send({ type: "reveal-reference", label: "UNPUBLISHED_NODE" });
  const clear = doc.getElementById("clear-selection") as HTMLButtonElement;
  assert.equal(clear.disabled, false);
  clear.click();
  send({ type: "init", ...payload, nodes: [...payload.nodes,
    { label: "UNPUBLISHED_NODE", status: "verified", dependencies: [], created_at: "2026-01-01T00:00:00Z" }],
    hierarchy: { ...payload.hierarchy, node_homes: [...payload.hierarchy.node_homes,
      { ...payload.hierarchy.node_homes[0], label: "UNPUBLISHED_NODE", target_id: null }] }, foldState: null });
  assert.equal(graphInteraction().interaction.reference, null);
  assert.equal(clear.disabled, true);
});

test("the Regions lens follows cartography when a project setting changes", () => {
  const doc = harness.window.document;
  const menu = doc.querySelector<HTMLSelectElement>("#lens")!;
  function setCartography(enabled: boolean): void {
    const data = { type: "graph-context", nodes: [], clusters: [], targets: [], cartographyEnabled: enabled };
    harness.window.dispatchEvent(new harness.window.MessageEvent("message", { data }));
  }

  assert.equal(menu.querySelector('[value="regions"]'), null);
  setCartography(true);
  assert.ok(menu.querySelector('[value="regions"]'));
  menu.value = "regions";
  menu.dispatchEvent(new harness.window.Event("change"));
  setCartography(false);
  assert.equal(menu.querySelector('[value="regions"]'), null);
  assert.equal(menu.value, "structure");
});

test("the backstop reports its reason to the host and its note to the user", () => {
  const payload = fixturePayload();
  harness.posted.length = 0;
  harness.window.dispatchEvent(
    new harness.window.MessageEvent("message", {
      data: { type: "init", ...payload, foldState: poisonedFoldState(payload) },
    }),
  );

  const viewerErrors = harness.posted.filter((message) => message.type === "viewer-error");
  assert.equal(viewerErrors.length, 1, "one report per reorganized build");
  const reported = String(viewerErrors[0].message);
  assert.ok(
    reported.startsWith("layout reorganized after warm replay failed: "),
    `unexpected report: ${reported}`,
  );
  assert.ok(reported.length > "layout reorganized after warm replay failed: ".length);
  // The owner-authored status note is what the user reads; it is unchanged.
  assert.equal(harness.window.document.getElementById("status")?.textContent, "layout was reorganized");
});

test("an ordinary build reports nothing to the host", () => {
  const payload = fixturePayload();
  harness.posted.length = 0;
  harness.window.dispatchEvent(
    new harness.window.MessageEvent("message", { data: { type: "init", ...payload, foldState: null } }),
  );

  assert.deepEqual(
    harness.posted.filter((message) => message.type === "viewer-error"),
    [],
  );
  assert.notEqual(
    harness.window.document.getElementById("status")?.textContent,
    "layout was reorganized",
  );
});

test("an incremental rebuild reports the backstop the same way", async () => {
  const payload = fixturePayload();
  harness.window.dispatchEvent(
    new harness.window.MessageEvent("message", {
      data: { type: "init", ...payload, foldState: null },
    }),
  );

  const delta = retargetDelta(payload);
  harness.posted.length = 0;
  harness.window.dispatchEvent(
    new harness.window.MessageEvent("message", {
      data: {
        type: "graph-delta",
        added: [],
        changed: delta.changed,
        removed: [],
        hierarchy: delta.hierarchy,
        targets: payload.targets,
      },
    }),
  );

  const viewerErrors = await postsOfType(harness.posted, "viewer-error");
  assert.equal(viewerErrors.length, 1, "one report per reorganized build");
  const reported = String(viewerErrors[0].message);
  assert.ok(
    reported.startsWith("layout reorganized after warm replay failed: "),
    `unexpected report: ${reported}`,
  );
  assert.ok(reported.length > "layout reorganized after warm replay failed: ".length);
  // This path renders inside the renderer transition's continuation, so the
  // note has to outlive that render rather than be overwritten by it.
  assert.equal(harness.window.document.getElementById("status")?.textContent, "layout was reorganized");
});

test("native layout toolbar exposes recompute after a scene and posts it immediately", () => {
  const payload = fixturePayload();
  harness.window.dispatchEvent(
    new harness.window.MessageEvent("message", {
      data: { type: "init", ...payload, foldState: null },
    }),
  );
  const recompute = harness.window.document.getElementById("recompute-layout") as HTMLButtonElement;
  assert.equal(recompute.hidden, false);
  assert.equal(recompute.textContent, "Recompute layout");
  assert.match(recompute.title, /afresh.*may move/i);

  harness.posted.length = 0;
  // Retain the valid displayed scene while switching to native mode. This
  // deliberately malformed new pair is rejected, leaving the toolbar usable
  // against the last good scene.
  harness.window.dispatchEvent(
    new harness.window.MessageEvent("message", {
      data: { type: "native-layout", layout: {
        status: "updating", revision: 1, updating: true, error: null,
        generation: "1", scene: {}, geometry: {},
      } },
    }),
  );
  assert.equal(recompute.hidden, false);
  assert.equal(recompute.disabled, true, "an in-progress coordinator solve disables recompute");
  harness.window.dispatchEvent(
    new harness.window.MessageEvent("message", {
      data: { type: "native-layout", layout: {
        status: "ready", revision: 2, updating: false, error: null,
        generation: "1", scene: {}, geometry: {},
      } },
    }),
  );
  assert.equal(recompute.disabled, false);
  recompute.click();

  assert.equal(recompute.disabled, true, "the action disables itself before the host responds");
  const retry = harness.window.document.getElementById("retry-layout") as HTMLButtonElement;
  assert.equal(retry.disabled, true, "recompute also disables retry while its request is pending");
  assert.ok(harness.posted.some((message) => message.type === "recompute-layout"));
  assert.equal(retry.hidden, true, "retry remains separate and is exposed only for native layout errors");

  // A cached poll that finishes before the POST must not release the local
  // action lock; it represents coordinator state from before that action.
  harness.window.dispatchEvent(
    new harness.window.MessageEvent("message", { data: {
      type: "native-layout", layout: {
        status: "ready", revision: 2, updating: false, error: null,
        generation: "1", scene: {}, geometry: {},
      },
    } }),
  );
  assert.equal(recompute.disabled, true, "an older ready poll cannot re-enable a pending action");

  harness.window.dispatchEvent(
    new harness.window.MessageEvent("message", { data: {
      type: "native-layout-action-finished",
      error: "layout recompute failed: engine unavailable",
    } }),
  );
  assert.equal(recompute.disabled, false, "the host completion signal releases a failed request");
  assert.equal(retry.disabled, false);
  assert.match(harness.window.document.getElementById("status")?.textContent ?? "", /layout: .*engine unavailable/);

  harness.window.dispatchEvent(
    new harness.window.MessageEvent("message", {
      data: { type: "native-layout", layout: {
        status: "error", revision: 3, updating: false, error: "layout failed",
        generation: "1", scene: {}, geometry: {},
      } },
    }),
  );
  assert.equal(retry.hidden, false, "native layout errors expose a separate retry action");
  harness.posted.length = 0;
  retry.click();
  assert.equal(recompute.disabled, true, "retry also disables recompute while its request is pending");
  assert.equal(retry.disabled, true);
  assert.ok(harness.posted.some((message) => message.type === "retry-layout"));
});

test("the reader fetches its open passage again on every graph context, an unchanged one's too", () => {
  const send = (data: unknown) => harness.window.dispatchEvent(new harness.window.MessageEvent("message", { data }));
  const doc = harness.window.document;
  const context = {
    type: "graph-context",
    nodes: [{ label: "RAW_VERDICT", draft_handle: "draft:VERDICT", status: "prenode", dependencies: [] }],
    clusters: [],
    targets: [],
  };
  send(context);
  (doc.querySelector('[data-draft-handle="draft:VERDICT"]') as HTMLButtonElement).click();
  assert.equal(doc.querySelector<HTMLElement>(".wb.open .wb-title")?.dataset.copy, "RAW_VERDICT");
  const fetches = () => harness.posted.filter((message) => message.type === "fetch-node" && message.label === "RAW_VERDICT").length;
  for (let refresh = 1; refresh <= 2; refresh += 1) {
    const before = fetches();
    send(context);
    assert.equal(fetches(), before + 1, `context ${refresh}`);
  }
  (doc.querySelector(".wb-close") as HTMLButtonElement).click();
});
