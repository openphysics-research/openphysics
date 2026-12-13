import { strict as assert } from "node:assert";
import { describe, it } from "node:test";
import { JSDOM } from "jsdom";

import { createGraphNavigator } from "../webview/graph/navigator";
import type { GraphPayloadNode, Scene, SceneNode, SceneRegion, SceneStage, TargetPayload } from "../webview/graph/scene";
import type { HierarchyPlacedGoal } from "../webview/graph/hierarchyTypes";
import type { ReaderSubject } from "../webview/graph/workbench";

function setup() {
  const dom = new JSDOM("<body><div id='toolbar'><input id='find' aria-label='Find in graph'><button id='outline'>Outline</button><section id='panel'></section></div><button id='outside'>Outside</button></body>", { pretendToBeVisual: true });
  const globals = globalThis as Record<string, unknown>;
  const previous = globals.document;
  globals.document = dom.window.document;
  const search = dom.window.document.getElementById("find") as HTMLInputElement;
  const outline = dom.window.document.getElementById("outline") as HTMLButtonElement;
  const panel = dom.window.document.getElementById("panel") as HTMLElement;
  const opened: ReaderSubject[] = [];
  const previews: Array<ReaderSubject | null> = [];
  const navigator = createGraphNavigator(search, outline, panel, {
    open: (subject) => opened.push(subject), preview: (subject) => previews.push(subject),
  });
  const find = (query: string): void => {
    navigator.focusFind();
    search.value = query;
    search.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  };
  const key = (key: string, target: HTMLElement = search): KeyboardEvent => {
    const event = new dom.window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true });
    target.dispatchEvent(event);
    return event;
  };
  const buttons = (): HTMLButtonElement[] => [...panel.querySelectorAll<HTMLButtonElement>(".graph-navigator-open")];
  const ids = (): string[] => buttons().map((button) => button.dataset.subjectId ?? "group");
  const expand = (id: string): HTMLButtonElement => [...panel.querySelectorAll<HTMLButtonElement>("[data-navigator-expand]")]
    .find((button) => button.dataset.navigatorExpand === id)!;
  const restore = (): void => {
    navigator.destroy();
    if (previous === undefined) delete globals.document;
    else globals.document = previous;
    dom.window.close();
  };
  return { dom, search, outline, panel, opened, previews, navigator, find, key, buttons, ids, expand, restore };
}

function node(name: string, x = 20, y = 20, extra: Partial<SceneNode> = {}): SceneNode {
  return { label: name, x, y, w: 20, h: 20, lines: [], layer: 0, status: "verified", reviewState: null,
    flagged: false, flagSource: null, flagSourceLabel: null, flagReason: null, description: "", contentPreview: "",
    tags: [], lit: false, litKey: null, targetId: null, clusterIds: [], deps: [], dependents: [], edgeless: true,
    pendingProposals: [], ...extra };
}

function stage(id: string, goalId: string | null, members: string[], x = 0, y = 0, extra: Partial<SceneStage> = {}): SceneStage {
  const bounds = { x0: x, y0: y, x1: x + 100, y1: y + 100 };
  return { id, presentationId: id, goalId, title: id, state: "curated", memberLabels: members,
    layer0: 0, layer1: 0, leafCount: members.length, surface: { bounds, pieces: [bounds], outlines: [] },
    headerBounds: bounds, prenodeLabel: null, description: "", contentPreview: "", pendingProposals: [], stale: false,
    staleProducts: [], ...extra };
}

function goal(id: string, stageIds: string[], x = 0, y = 0): HierarchyPlacedGoal {
  const bounds = { x0: x, y0: y, x1: x + 200, y1: y + 200 };
  return { id, title: id, state: "active", stageIds, memberLabels: [], layer0: 0, layer1: 0, leafCount: 0,
    surface: { bounds, pieces: [bounds], outlines: [] }, headerBounds: bounds };
}

function region(id: string, targetId = id, name = id): SceneRegion {
  return { id, targetId, kind: "target", label: name, summary: "Goal description", state: "active", deliverables: [],
    stageCount: 0, members: [], extents: [], colorSlot: 1, outlineD: "", labelX: 0, labelY: 0 };
}

function scene(nodes: SceneNode[] = [], stages: SceneStage[] = [], goals: HierarchyPlacedGoal[] = [], regions: SceneRegion[] = []): Scene {
  return { nodes: new Map(nodes.map((item) => [item.label, item])), edges: [], regions, drafts: [],
    hierarchy: { layoutIdentity: "layout", hierarchyIdentity: "semantic", stages, goals }, maxLayer: 0,
    height: 500, width: 500, bounds: { x0: 0, y0: 0, x1: 500, y1: 500 }, laneLabels: [] };
}

function draft(name: string, extra: Partial<GraphPayloadNode> = {}): GraphPayloadNode {
  return { label: name, status: "prenode", ...extra };
}

describe("graph Find and Outline", () => {
  it("names both flags in the Outline button's text", () => {
    const h = setup();
    try {
      h.navigator.update(scene([node("DUAL", 20, 20, {
        flagged: true, flagSource: "direct", flagInheritedFrom: "TIP",
      })]), [], []);
      h.outline.click();
      h.expand("group:unassigned").click();
      assert.match(h.buttons().find((button) => button.dataset.subjectId === "DUAL")!.textContent!,
        /Own flag.*Inherited flag from Tip/);
    } finally { h.restore(); }
  });

  it("finds humanized names, raw node IDs and tags while retaining canonical navigation IDs", () => {
    const h = setup();
    try {
      h.navigator.update(scene([node("RAW_NODE_NAME", 20, 20, { id: "node-uid-123", tags: ["renormalization"] })]), [], []);
      for (const query of ["raw node name", "RAW_NODE_NAME", "node-uid-123", "renormalization"]) {
        h.find(query);
        assert.deepEqual(h.ids(), ["RAW_NODE_NAME"]);
        assert.equal(h.panel.querySelector(".graph-navigator-label")?.textContent, "Raw node name");
      }
      h.key("ArrowDown");
      h.key("Enter");
      assert.deepEqual(h.opened, [{ kind: "node", id: "RAW_NODE_NAME" }]);
    } finally { h.restore(); }
  });

  it("merges semantic Goal and Stage aliases without duplicate results", () => {
    const h = setup();
    try {
      const stages = [stage("stage-uid", "goal-uid", [], 0, 0,
        { title: "draft:INTEGRATION_PLAN", presentationId: "draft:PLAN", prenodeLabel: "BACKEND_PLAN" })];
      const targets: TargetPayload[] = [{ id: "target-123", label: "QUANTUM_GOAL", state: "active" }];
      h.navigator.update(scene([], stages, [goal("goal-uid", ["stage-uid"])], [region("goal-uid", "target-123")]), [
        draft("BACKEND_PLAN", { draft_handle: "draft:PLAN", draft_resolution_state: "resolved", tags: ["method-tag"] }),
      ], targets);
      for (const query of ["draft:PLAN", "BACKEND_PLAN", "stage-uid", "method-tag"]) {
        h.find(query);
        assert.deepEqual(h.ids(), ["stage-uid"]);
        assert.equal(h.buttons()[0].dataset.subjectKind, "stage");
        assert.equal(h.panel.querySelector(".graph-navigator-label")?.textContent, "Integration plan");
      }
      for (const query of ["target-123", "goal-uid", "quantum goal"]) {
        h.find(query);
        assert.deepEqual(h.ids(), ["goal-uid"]);
        assert.equal(h.buttons()[0].dataset.subjectKind, "region");
      }
      h.find("");
      assert.equal(h.buttons().length, 2);
    } finally { h.restore(); }
  });

  it("preserves authored Goal prose and its expanded identity when geometry arrives", () => {
    const h = setup();
    try {
      const targets: TargetPayload[] = [{ id: "target", label: "Compute the QFT Ward identity", state: "active" }];
      const drafts = [draft("RAW_PLAN", { draft_handle: "draft:PLAN", target_id: "target" })];
      h.navigator.update(null, drafts, targets);
      h.outline.click();
      assert.equal(h.panel.querySelector(".graph-navigator-label")?.textContent, "Compute the QFT Ward identity");
      h.expand("goal:target").click();
      assert.deepEqual(h.ids(), ["target", "draft:PLAN"]);
      h.navigator.update(scene([], [], [goal("native-goal", [])], [region("native-goal", "target", targets[0].label)]), drafts, targets);
      assert.deepEqual(h.ids(), ["native-goal", "draft:PLAN"]);
      assert.equal(h.expand("goal:target").getAttribute("aria-expanded"), "true");
      assert.equal(h.panel.querySelector(".graph-navigator-label")?.textContent, "Compute the QFT Ward identity");
    } finally { h.restore(); }
  });

  it("orders siblings by rectangle top, left, and stable ID, with unplaced Goals last", () => {
    const h = setup();
    try {
      const nodes = [
        node("TOP_TALL", 20, 40, { id: "z", h: 100 }),
        node("SAME_B", 20, 20, { id: "b" }), node("SAME_A", 20, 20, { id: "a" }),
        node("RIGHT", 80, 20), node("BOTTOM", 0, 80),
      ];
      const stages = [stage("BOTTOM_STAGE", "BOTTOM_GOAL", [], 0, 80),
        stage("A_STAGE", "TOP_GOAL", nodes.map((item) => item.label), 0, 20),
        stage("Z_STAGE", "TOP_GOAL", [], 0, 20), stage("RIGHT_STAGE", "TOP_GOAL", [], 80, 20)];
      h.navigator.update(scene(nodes, stages, [goal("BOTTOM_GOAL", ["BOTTOM_STAGE"], 0, 80),
        goal("TOP_GOAL", ["Z_STAGE", "A_STAGE", "RIGHT_STAGE"], 0, 0)]), [], [
        { id: "UNPLACED_Z", label: "Z", state: "active" }, { id: "UNPLACED_A", label: "A", state: "active" },
      ]);
      h.outline.click();
      assert.deepEqual(h.ids(), ["TOP_GOAL", "BOTTOM_GOAL", "UNPLACED_A", "UNPLACED_Z"]);
      h.expand("goal:TOP_GOAL").click();
      assert.deepEqual(h.ids().slice(0, 4), ["TOP_GOAL", "A_STAGE", "Z_STAGE", "RIGHT_STAGE"]);
      h.expand("stage:A_STAGE").click();
      assert.deepEqual(h.ids().slice(2, 7), ["TOP_TALL", "SAME_A", "SAME_B", "RIGHT", "BOTTOM"]);
    } finally { h.restore(); }
  });

  it("supports missing geometry, missing Goals, unassigned and duplicate open prenodes", () => {
    const h = setup();
    try {
      h.navigator.update(null, [
        draft("RAW_ONE", { draft_handle: "draft:ONE", target_id: "MISSING_GOAL" }),
        draft("RAW_ONE", { draft_handle: "draft:ONE", target_id: "MISSING_GOAL" }),
        draft("RAW_TWO", { draft_handle: "draft:TWO" }),
        draft("CLOSED", { draft_resolution_state: "resolved" }),
      ], [{ id: "EMPTY_GOAL", label: "EMPTY_GOAL", state: "active" }]);
      h.find("draft:ONE");
      assert.deepEqual(h.ids(), ["draft:ONE"]);
      assert.match(h.buttons()[0].textContent!, /Open prenode · Unplaced · Goal: Missing goal/);
      assert.equal(h.panel.querySelector(".graph-navigator-label")?.textContent, "One");
      h.find("RAW_ONE");
      assert.deepEqual(h.ids(), ["draft:ONE"]);
      h.outline.click();
      assert.ok(h.ids().includes("EMPTY_GOAL"));
      h.expand("goal:MISSING_GOAL").click();
      h.expand("group:unassigned").click();
      assert.ok(h.ids().includes("draft:ONE"));
      assert.ok(h.ids().includes("draft:TWO"));
      assert.ok(!h.ids().includes("CLOSED"));
      h.buttons().find((button) => button.dataset.subjectId === "EMPTY_GOAL")!.click();
      assert.deepEqual(h.opened, [{ kind: "region", id: "EMPTY_GOAL" }]);
    } finally { h.restore(); }
  });

  it("previews keyboard and hover candidates and commits only on Enter or row click", () => {
    const h = setup();
    try {
      h.navigator.update(scene([node("ONE"), node("TWO", 40)]), [], []);
      h.find("");
      const down = h.key("ArrowDown");
      assert.equal(down.defaultPrevented, true);
      assert.equal(h.dom.window.document.activeElement, h.search);
      assert.deepEqual(h.previews.at(-1), { kind: "node", id: "ONE" });
      assert.equal(h.search.getAttribute("aria-activedescendant"), h.buttons()[0].id);
      h.key("ArrowDown");
      assert.deepEqual(h.previews.at(-1), { kind: "node", id: "TWO" });
      h.buttons()[0].dispatchEvent(new h.dom.window.Event("pointerenter"));
      assert.deepEqual(h.previews.at(-1), { kind: "node", id: "ONE" });
      assert.deepEqual(h.opened, []);
      h.panel.dispatchEvent(new h.dom.window.Event("pointerleave"));
      assert.equal(h.previews.at(-1), null);
      h.key("Enter");
      assert.deepEqual(h.opened, [{ kind: "node", id: "ONE" }]);
      assert.equal(h.navigator.isOpen(), false);
      assert.equal(h.dom.window.document.activeElement, h.search);
      h.find("TWO");
      h.buttons()[0].click();
      assert.deepEqual(h.opened.at(-1), { kind: "node", id: "TWO" });
      h.find("ONE");
      assert.equal(h.panel.querySelector(".graph-navigator-rows")?.getAttribute("role"), "listbox");
      h.key("Enter");
      assert.deepEqual(h.opened.at(-1), { kind: "node", id: "ONE" }, "Enter opens the first match before arrow selection");
    } finally { h.restore(); }
  });

  it("scopes Escape to its controls, clears preview, and restores the initiating control", () => {
    const h = setup();
    try {
      const outside = h.dom.window.document.getElementById("outside") as HTMLButtonElement;
      let graphEscapes = 0;
      h.dom.window.document.addEventListener("keydown", (event) => { if (event.key === "Escape") graphEscapes++; });
      h.navigator.update(scene([node("ONE")]), [], []);
      h.find("");
      h.key("ArrowDown");
      assert.equal(h.key("Escape").defaultPrevented, true);
      assert.equal(graphEscapes, 0);
      assert.equal(h.navigator.isOpen(), false);
      assert.equal(h.previews.at(-1), null);
      assert.equal(h.search.hasAttribute("aria-activedescendant"), false);
      h.key("ArrowDown");
      assert.equal(h.navigator.isOpen(), true, "ArrowDown reopens a dismissed Find input");
      h.key("Escape");
      h.outline.click();
      h.buttons()[0].focus();
      h.key("Escape", h.buttons()[0]);
      assert.equal(h.dom.window.document.activeElement, h.outline);
      assert.equal(h.navigator.isOpen(), false);
      h.outline.click();
      h.key("Escape", outside);
      assert.equal(graphEscapes, 1);
      assert.equal(h.navigator.isOpen(), true, "an outside control owns its Escape");
      outside.dispatchEvent(new h.dom.window.Event("pointerdown", { bubbles: true }));
      assert.equal(h.navigator.isOpen(), false);
    } finally { h.restore(); }
  });

  it("expands Outline separately from opening a subject and only builds expanded branches", () => {
    const h = setup();
    try {
      const nodes = Array.from({ length: 1000 }, (_, index) => node(`NODE_${index}`));
      h.navigator.update(scene(nodes, [stage("STAGE", "GOAL", nodes.map((item) => item.label))], [goal("GOAL", ["STAGE"])]), [], []);
      h.outline.click();
      assert.deepEqual(h.ids(), ["GOAL"]);
      assert.equal(h.panel.querySelectorAll("li").length, 1);
      h.expand("goal:GOAL").click();
      assert.deepEqual(h.ids(), ["GOAL", "STAGE"]);
      assert.deepEqual(h.opened, []);
      h.expand("stage:STAGE").click();
      assert.equal(h.buttons().length, 60);
      assert.match(h.panel.querySelector(".graph-navigator-pager")?.textContent!, /of 1002/);
      h.expand("stage:STAGE").click();
      assert.deepEqual(h.ids(), ["GOAL", "STAGE"]);
      h.buttons()[1].click();
      assert.deepEqual(h.opened, [{ kind: "stage", id: "STAGE" }]);
      assert.equal(h.dom.window.document.activeElement, h.outline);
    } finally { h.restore(); }
  });

  it("pages all matches and lets keyboard selection reach every result", () => {
    const h = setup();
    try {
      const nodes = Array.from({ length: 137 }, (_, index) => node(`RESULT_${String(index).padStart(3, "0")}`));
      h.navigator.update(scene(nodes), [], []);
      h.find("RESULT");
      const seen: string[] = [];
      while (true) {
        assert.ok(h.buttons().length <= 60);
        seen.push(...h.ids());
        const next = h.panel.querySelector<HTMLButtonElement>('[data-navigator-page="next"]')!;
        if (next.disabled) break;
        next.click();
      }
      assert.deepEqual(seen, nodes.map((item) => item.label));
      assert.equal(h.panel.querySelector('[data-navigator-page="next"]')?.getAttribute("disabled"), "");
      h.find("RESULT");
      h.key("ArrowUp");
      assert.deepEqual(h.previews.at(-1), { kind: "node", id: "RESULT_136" });
      assert.ok(h.ids().includes("RESULT_136"));
      assert.equal(h.dom.window.document.activeElement, h.search);
      h.key("Enter");
      assert.deepEqual(h.opened, [{ kind: "node", id: "RESULT_136" }]);
    } finally { h.restore(); }
  });

  it("preserves query, stable active identity and expanded branches through refresh", () => {
    const h = setup();
    try {
      const initial = scene([node("BEFORE", 20, 20, { id: "stable", tags: ["physics"] })],
        [stage("S", "G", ["BEFORE"])], [goal("G", ["S"])]);
      h.navigator.update(initial, [], []);
      h.find("physics");
      h.key("ArrowDown");
      const next = scene([node("AFTER", 20, 20, { id: "stable", tags: ["physics"] })],
        [stage("S", "G", ["AFTER"])], [goal("G", ["S"])]);
      h.navigator.update(next, [], []);
      assert.equal(h.search.value, "physics");
      assert.equal(h.dom.window.document.activeElement, h.search);
      assert.equal(h.buttons()[0].dataset.navigatorActive, "true");
      assert.deepEqual(h.previews.at(-1), { kind: "node", id: "AFTER" });
      h.outline.click();
      h.expand("goal:G").click();
      h.expand("stage:S").click();
      // A republished scene is a new object, and the rows are rebuilt from it.
      h.navigator.update({ ...next }, [], []);
      assert.deepEqual(h.ids(), ["G", "S", "AFTER"]);
      assert.equal(h.expand("goal:G").getAttribute("aria-expanded"), "true");
      assert.equal(h.dom.window.document.activeElement, h.expand("stage:S"));
      h.find("AFTER");
      h.key("ArrowDown");
      h.navigator.update(scene(), [], []);
      assert.equal(h.previews.at(-1), null);
      assert.equal(h.search.hasAttribute("aria-activedescendant"), false);
      h.key("Enter");
      assert.deepEqual(h.opened, []);
    } finally { h.restore(); }
  });

  it("leaves the rows standing when a refresh repeats the scene, drafts and targets", () => {
    const h = setup();
    try {
      const published = scene([node("ONE"), node("TWO", 40)], [stage("S", "G", ["ONE", "TWO"])], [goal("G", ["S"])]);
      const drafts = [draft("PLAN", { draft_handle: "draft:PLAN", target_id: "G" })];
      const targets: TargetPayload[] = [{ id: "G", label: "Goal", state: "active" }];
      h.navigator.update(published, drafts, targets);
      h.outline.click();
      h.expand("goal:G").click();
      const rows = h.buttons();
      assert.ok(rows.length > 1);
      // The host re-sends freshly parsed copies beside the scene it already published.
      h.navigator.update(published, drafts.map((item) => ({ ...item })), targets.map((item) => ({ ...item })));
      assert.equal(h.buttons().length, rows.length);
      assert.ok(h.buttons().every((button, index) => button === rows[index]));
      assert.equal(h.dom.window.document.activeElement, h.expand("goal:G"));

      h.navigator.update(published, [...drafts, draft("SECOND", { target_id: "G" })], targets);
      assert.notEqual(h.buttons()[0], rows[0]);
      assert.equal(h.buttons().length, rows.length + 1);
    } finally { h.restore(); }
  });

  it("takes an update again after it threw", () => {
    const h = setup();
    try {
      const malformed = { ...scene(), hierarchy: undefined } as unknown as Scene;
      assert.throws(() => h.navigator.update(malformed, [], []));
      assert.throws(() => h.navigator.update(malformed, [], []));
    } finally { h.restore(); }
  });

  it("renders safe empty states and removes wiring on destruction", () => {
    const h = setup();
    try {
      h.navigator.update(null, [], []);
      h.find("");
      assert.equal(h.panel.querySelector(".graph-navigator-empty")?.textContent, "No graph entries yet.");
      h.navigator.update(null, [draft("<img src=x onerror=alert(1)>")], []);
      h.find("<img");
      assert.equal(h.buttons().length, 1);
      assert.equal(h.panel.querySelector("img"), null);
      h.navigator.destroy();
      assert.equal(h.navigator.isOpen(), false);
      assert.equal(h.panel.children.length, 0);
      h.outline.click();
      assert.equal(h.navigator.isOpen(), false);
      h.navigator.update(scene([node("IGNORED")]), [], []);
      assert.equal(h.panel.children.length, 0);
    } finally { h.restore(); }
  });
});
