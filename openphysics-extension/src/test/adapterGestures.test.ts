import { strict as assert } from "node:assert";
import { describe, it } from "node:test";
import { JSDOM } from "jsdom";
import type cytoscape from "cytoscape";

import { createRenderer, type AdapterEvent } from "../webview/graph/adapter";
import { createGraphNavigator } from "../webview/graph/navigator";
import type { Scene, SceneNode } from "../webview/graph/scene";
import { TOKENS_DARK } from "../webview/graph/tokens";

/** Keep Cytoscape's native event state machine; only layout and paint are fake. */
function fixture(): {
  renderer: ReturnType<typeof createRenderer>;
  cy: cytoscape.Core;
  host: HTMLElement;
  cyHost: HTMLElement;
  events: AdapterEvent[];
  dom: JSDOM;
  restore(): void;
} {
  const dom = new JSDOM("<head><style>* { padding:0; border-width:0 }</style></head><body><div id='graph'></div></body>");
  const globals = globalThis as Record<string, unknown>;
  const previous = new Map<string, unknown>();
  const assign = (key: string, value: unknown): void => {
    previous.set(key, globals[key]);
    Object.defineProperty(globals, key, { configurable: true, writable: true, value });
  };
  class TestPath2D { moveTo(): void {} lineTo(): void {} closePath(): void {} }
  const context = new Proxy<Record<string, unknown>>({
    measureText: (text: string) => ({ width: text.length * 6 }),
    isPointInPath: () => false,
    getLineDash: () => [],
  }, { get: (target, key: string) => target[key] ?? (() => undefined) });
  Object.defineProperty(dom.window.HTMLCanvasElement.prototype, "getContext", { value: () => context });
  Object.defineProperties(dom.window.HTMLElement.prototype, {
    clientWidth: { configurable: true, get: () => 800 },
    clientHeight: { configurable: true, get: () => 600 },
    getBoundingClientRect: { configurable: true, value: () => ({ left: 0, top: 0, right: 800, bottom: 600, width: 800, height: 600 }) },
  });
  Object.defineProperty(dom.window, "matchMedia", { value: () => ({ matches: true }) });
  const raf = (callback: FrameRequestCallback): number => setTimeout(() => callback(performance.now()), 0) as unknown as number;
  const caf = (handle: number): void => clearTimeout(handle);
  for (const key of ["window", "document", "navigator", "HTMLElement", "HTMLCanvasElement", "Element", "Node"])
    assign(key, key === "window" ? dom.window : (dom.window as unknown as Record<string, unknown>)[key]);
  assign("Path2D", TestPath2D);
  assign("requestAnimationFrame", raf);
  assign("cancelAnimationFrame", caf);
  assign("getComputedStyle", dom.window.getComputedStyle.bind(dom.window));
  Object.assign(dom.window, { Path2D: TestPath2D, requestAnimationFrame: raf, cancelAnimationFrame: caf });
  const host = dom.window.document.getElementById("graph") as HTMLElement;
  const renderer = createRenderer(host, TOKENS_DARK, { minimapCollapsed: true });
  const node: SceneNode = {
    label: "node:a", x: 200, y: 180, w: 60, h: 40, lines: ["Node A"], layer: 0,
    status: "provisional", reviewState: null, flagged: false, flagSource: null,
    flagSourceLabel: null, flagReason: null, description: "Node A", contentPreview: "",
    tags: [], lit: false, litKey: null, targetId: "goal:a", clusterIds: [], deps: [],
    dependents: [], edgeless: true, pendingProposals: [],
  };
  const bounds = { x0: 20, y0: -100, x1: 700, y1: 500 };
  const scene: Scene = {
    nodes: new Map([[node.label, node], ["node:b", { ...node, label: "node:b", x: 260, y: 230 }]]),
    edges: [], regions: [], drafts: [], maxLayer: 0,
    width: 700, height: 600, bounds, laneLabels: [],
    hierarchy: {
      layoutIdentity: "gesture-fixture", hierarchyIdentity: "gesture-fixture", stages: [],
      goals: [{
        id: "goal:a", title: "Goal A", state: "active", stageIds: [], memberLabels: [node.label, "node:b"],
        layer0: 0, layer1: 0, leafCount: 2,
        headerBounds: { x0: 20, y0: -100, x1: 700, y1: -64 },
        surface: { bounds, pieces: [bounds], outlines: [{ points: [
          { x: 20, y: -100 }, { x: 700, y: -100 }, { x: 700, y: 500 }, { x: 20, y: 500 },
        ] }] },
      }],
    },
  };
  renderer.setScene(scene);
  renderer.restoreCamera({ zoom: 1, pan: { x: 0, y: 0 } });
  const canvas = host.querySelector("canvas[data-id]")!;
  const cyHost = canvas.parentElement!.parentElement!;
  // Cytoscape registers the core on its container so it can reject reuse.
  const cy = (cyHost as unknown as { _cyreg: { cy: cytoscape.Core } })._cyreg.cy;
  const events: AdapterEvent[] = [];
  renderer.on(event => events.push(event));
  return { renderer, cy, host, cyHost, events, dom, restore: () => {
    renderer.destroy();
    dom.window.close();
    for (const [key, value] of previous) {
      if (value === undefined) delete globals[key];
      else Object.defineProperty(globals, key, { configurable: true, writable: true, value });
    }
  } };
}

function mouse(f: ReturnType<typeof fixture>, type: string, x: number, y: number, shiftKey = false): void {
  const event = new f.dom.window.MouseEvent(type, { clientX: x, clientY: y, button: 0, buttons: type === "mouseup" ? 0 : 1, shiftKey, bubbles: true, cancelable: true });
  Object.defineProperty(event, "which", { value: 1 });
  const target = type === "mousedown" ? f.cyHost.querySelector("canvas[data-id]")! : f.dom.window;
  // Browsers dispatch pointerdown before the compatibility mousedown that
  // Cytoscape consumes. Include it so document-level UI dismissal also runs.
  if (type === "mousedown") target.dispatchEvent(new f.dom.window.Event("pointerdown", { bubbles: true }));
  target.dispatchEvent(event);
}

/** The runtime accepts event objects; the installed emit declaration only
 * exposes its string overload. Preserve bubbling through the real emitter. */
function emitAt(node: cytoscape.CollectionReturnValue, type: string, position: cytoscape.Position, originalEvent?: Record<string, unknown>): void {
  node.emit({ type, position, originalEvent } as unknown as string);
}

describe("graph native gestures", () => {
  it("keeps Outline open through native panning and closes it only on a committed canvas click", () => {
    const f = fixture();
    const controls = f.dom.window.document.createElement("div");
    controls.innerHTML = "<input><button>Outline</button><section></section>";
    f.host.before(controls);
    const outline = controls.querySelector("button")!;
    const navigator = createGraphNavigator(controls.querySelector("input")!, outline,
      controls.querySelector("section")!, {
        preview: (subject) => f.renderer.setPreview(subject),
        open: () => undefined,
        isCanvasTarget: (target) => f.renderer.isCanvasTarget(target),
      });
    f.renderer.on(event => { f.events.push(event); navigator.onGraphEvent(event); });
    try {
      const label = f.renderer.viewportContextLabels().labels[0];
      const starts = [
        { x: 760, y: 540 }, // Blank canvas.
        { x: 200, y: 180 }, // Node body.
        { x: (label.bounds.x0 + label.bounds.x1) / 2, y: (label.bounds.y0 + label.bounds.y1) / 2 },
      ];
      for (const { x, y } of starts) {
        f.renderer.restoreCamera({ zoom: 1, pan: { x: 0, y: 0 } });
        outline.click();
        mouse(f, "mousedown", x, y);
        assert.equal(navigator.isOpen(), true, "pointerdown preserves the canvas while the gesture is undecided");
        mouse(f, "mousemove", x + 20, y + 20);
        mouse(f, "mousemove", x + 40, y + 40);
        assert.equal(navigator.isOpen(), true, "panning retains Outline");
        mouse(f, "mouseup", 900, 700);
        assert.deepEqual(f.renderer.getCamera().pan, { x: 40, y: 40 });
        assert.equal(navigator.isOpen(), true, "release outside the canvas retains Outline after a pan");
        mouse(f, "mousedown", 760, 540);
        assert.equal(navigator.isOpen(), true);
        mouse(f, "mouseup", 760, 540);
        assert.equal(navigator.isOpen(), false, "an ordinary blank canvas click still dismisses Outline");
        assert.equal(f.events.at(-1)?.kind, "blank-click");
      }
      outline.click();
      const outside = f.dom.window.document.createElement("button");
      f.host.after(outside);
      outside.dispatchEvent(new f.dom.window.Event("pointerdown", { bubbles: true }));
      assert.equal(navigator.isOpen(), false, "other outside controls still dismiss on pointerdown");
    } finally { navigator.destroy(); f.restore(); }
  });

  it("pans from a node without moving it or emitting a click, and ends on release outside", () => {
    const f = fixture();
    try {
      const node = f.cy.getElementById("node:a");
      assert.equal(node.pannable(), true);
      const position = { ...node.position() };
      mouse(f, "mousedown", 200, 180);
      mouse(f, "mousemove", 220, 200);
      mouse(f, "mousemove", 240, 220);
      assert.deepEqual(f.renderer.getCamera().pan, { x: 40, y: 40 });
      assert.deepEqual(node.position(), position);
      mouse(f, "mouseup", 900, 700);
      mouse(f, "mousemove", 280, 260);
      assert.deepEqual(f.renderer.getCamera().pan, { x: 40, y: 40 });
      assert.equal(f.events.some(event => event.kind.startsWith("click-") || event.kind === "blank-click"), false);
    } finally { f.restore(); }
  });

  it("keeps node clicks and modifier rubber-band selection in the native gesture path", async () => {
    const f = fixture();
    try {
      mouse(f, "mousedown", 200, 180);
      mouse(f, "mouseup", 200, 180);
      assert.ok(f.events.some(event => event.kind === "click-node" && event.label === "node:a"));
      f.events.length = 0;
      mouse(f, "mousedown", 200, 180, true);
      mouse(f, "mousemove", 320, 300, true);
      mouse(f, "mouseup", 320, 300, true);
      await Promise.resolve();
      assert.deepEqual(f.renderer.getCamera().pan, { x: 0, y: 0 });
      assert.ok(f.events.some(event => event.kind === "box-select" && event.labels.includes("node:b")));
      assert.equal(f.events.some(event => event.kind === "click-node"), false);
    } finally { f.restore(); }
  });

  it("keeps attached titles transparent to gestures and gives their tap and hover precedence over nodes", () => {
    const f = fixture();
    try {
      f.renderer.restoreCamera({ zoom: 0.5, pan: { x: 80, y: 50 } });
      const title = f.host.querySelector<HTMLButtonElement>("button[data-context-id='goal:a']")!;
      assert.equal(title.style.pointerEvents, "none");
      const label = f.renderer.viewportContextLabels().labels[0];
      const position = { x: ((label.bounds.x0 + label.bounds.x1) / 2 - 80) / 0.5,
        y: ((label.bounds.y0 + label.bounds.y1) / 2 - 50) / 0.5 };
      const node = f.cy.getElementById("node:a");
      node.emit("mouseover"); // Semantic events remain usable without positions.
      assert.ok(f.events.some(event => event.kind === "hover-node" && event.label === "node:a"));
      f.events.length = 0;
      emitAt(node, "mousemove", position);
      assert.ok(f.events.some(event => event.kind === "hover-node" && event.label === null));
      assert.ok(f.events.some(event => event.kind === "hover-hierarchy" && event.id === "goal:a"));
      f.events.length = 0;
      emitAt(node, "tap", position, { shiftKey: true, metaKey: true });
      emitAt(node, "dbltap", position);
      assert.deepEqual(f.events, [{ kind: "click-hierarchy", surface: "goal", id: "goal:a", hitId: "hierarchy:goal:goal:a", shift: true, ctrl: true }]);
      f.events.length = 0;
      emitAt(node, "mousemove", node.position());
      assert.ok(f.events.some(event => event.kind === "hover-node" && event.label === "node:a"), "leaving a title restores the same native node without mouseover");
      f.events.length = 0;
      title.focus();
      title.click(); // Native keyboard activation dispatches this DOM click.
      assert.equal(f.dom.window.document.activeElement, title);
      assert.ok(f.events.some(event => event.kind === "click-hierarchy" && event.id === "goal:a"));
    } finally { f.restore(); }
  });

  it("pans from an attached title and suppresses its click after dragging", () => {
    const f = fixture();
    try {
      const label = f.renderer.viewportContextLabels().labels[0];
      const x = (label.bounds.x0 + label.bounds.x1) / 2, y = (label.bounds.y0 + label.bounds.y1) / 2;
      mouse(f, "mousedown", x, y);
      mouse(f, "mousemove", x + 20, y + 20);
      mouse(f, "mousemove", x + 40, y + 40);
      mouse(f, "mouseup", x + 40, y + 40);
      assert.deepEqual(f.renderer.getCamera().pan, { x: 40, y: 40 });
      assert.equal(f.events.some(event => event.kind.startsWith("click-") || event.kind === "blank-click"), false);
    } finally { f.restore(); }
  });
});
