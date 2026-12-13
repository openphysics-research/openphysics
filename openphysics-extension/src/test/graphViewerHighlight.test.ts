/**
 * The Node Inspector's "show my node" message, seen from the graph viewer.
 *
 * The inspector sends `highlight` when it opens and when it navigates. The
 * viewer selects the node and glides to it, and opens nothing: a reader open on
 * another subject stays on it, and the reader "inspector ↗" just closed stays
 * closed. A selection that already holds the node is left as it is, the camera
 * still gliding to the node; any other is replaced by the node through the
 * policy, the comparison and a reference indication cleared. A node the scene
 * does not hold changes nothing.
 *
 * The harness is the backstop file's, with one difference: its `matchMedia`
 * answers the reduced-motion query, so a glide moves the camera at once. The
 * renderer reads that query once, when it is made, and main.ts is one module
 * for the whole file, so the camera persists from test to test; each test closes
 * the reader and clears the selection at its end.
 */
import { strict as assert } from "node:assert";
import { afterEach, before, test } from "node:test";
import { JSDOM } from "jsdom";

import type { InitPayload } from "../webview/graph/scene";
import { fixturePayload } from "./graphFixture";

interface DomHarness {
  window: JSDOM["window"];
  posted: Array<Record<string, unknown>>;
}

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
    value: (query: string) => ({
      // Reduced motion: a glide lands at once rather than animating.
      matches: query === "(prefers-reduced-motion: reduce)",
      media: query,
      onchange: null,
      addListener: () => undefined,
      removeListener: () => undefined,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
      dispatchEvent: () => false,
    }),
  });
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
let payload: InitPayload;
let stable: string[];

before(async () => {
  harness = installWebviewRuntime();
  await import("../webview/graph/main");
  payload = fixturePayload();
  send({ type: "init", ...payload, foldState: null });
  stable = payload.nodes.filter((node) => node.status !== "prenode").map((node) => node.label);
  assert.ok(stable.length >= 8, "the fixture has nodes enough for the file");
});

afterEach(() => {
  const doc = harness.window.document;
  doc.querySelector<HTMLButtonElement>(".wb.open .wb-close")?.click();
  const clear = doc.getElementById("clear-selection") as HTMLButtonElement;
  if (!clear.disabled) clear.click();
});

function send(data: unknown): void {
  harness.window.dispatchEvent(new harness.window.MessageEvent("message", { data }));
}

function highlight(label: string): void {
  send({ type: "highlight", labels: [label] });
}

function inspect(): {
  selection: string[];
  reader: { open: boolean };
  interaction: { readerSubject: { kind: string; id: string } | null; reference: string | null };
  camera: { pan: { x: number; y: number }; zoom: number };
} {
  return (harness.window as unknown as { __OPENPHYSICS_GRAPH_DIAGNOSTICS__: { inspect(): never } })
    .__OPENPHYSICS_GRAPH_DIAGNOSTICS__.inspect();
}

function graphCore(): import("cytoscape").Core {
  const elements = [...harness.window.document.querySelectorAll("#canvas-host > div")];
  const cy = elements.map((element) => (element as HTMLElement & { _cyreg?: { cy: import("cytoscape").Core } })._cyreg?.cy)
    .find((candidate) => candidate !== undefined);
  assert.ok(cy, "the product renderer must install its graph core");
  return cy;
}

function tap(label: string, modifiers: MouseEventInit = {}): void {
  const target = graphCore().getElementById(label);
  const event = { type: "tap", originalEvent: new harness.window.MouseEvent("click", modifiers) };
  (target.emit as unknown as (input: typeof event) => void).call(target, event);
}

test("a clear refusal names its original subject on the statusline after the reader moves", () => {
  const [subject, other] = stable;
  tap(subject);
  tap(other);
  assert.equal(inspect().interaction.readerSubject?.id, other);
  send({ type: "action-ack", action: "clear-flag", label: subject, ok: false, error: "Review this flag before clearing." });
  assert.equal(harness.window.document.getElementById("status")?.textContent,
    `${subject}: Review this flag before clearing.`);
});

const routeCount = () => harness.window.document.getElementById("route-count")!;

test("after \"inspector ↗\" the inspector's highlight leaves the reader closed and the node selected", () => {
  const [a] = stable;
  tap(a);
  assert.equal(inspect().reader.open, true);
  harness.window.document.querySelector<HTMLButtonElement>(".wb.open [data-inspector]")!.click();
  assert.ok(harness.posted.some((message) => message.type === "open-inspector" && message.label === a));
  assert.equal(inspect().reader.open, false, "the pop-out closes the reader");

  highlight(a);

  assert.equal(inspect().reader.open, false, "the reader stays closed");
  assert.deepEqual(inspect().selection, [a]);
});

test("a highlight while the reader shows another node leaves the reader on it", () => {
  const [a, b] = stable;
  tap(a);
  assert.deepEqual(inspect().interaction.readerSubject, { kind: "node", id: a });

  highlight(b);

  assert.equal(inspect().reader.open, true);
  assert.deepEqual(inspect().interaction.readerSubject, { kind: "node", id: a });
  assert.deepEqual(inspect().selection, [b]);
});

test("a group built with shift is replaced by a node outside it and left whole by one of its own", () => {
  const [a, b, c] = stable;
  tap(a);
  tap(b, { shiftKey: true });
  assert.deepEqual(inspect().selection, [a, b]);

  highlight(a);
  assert.deepEqual(inspect().selection, [a, b], "a group holding the node stays as the user built it");

  highlight(c);
  assert.deepEqual(inspect().selection, [c], "any other selection is replaced by the node");
});

test("a comparison showing is cleared", () => {
  const [a, , , d] = stable;
  tap(a);
  tap(d, { ctrlKey: true });
  assert.equal(routeCount().style.display, "inline", "the comparison is showing");

  highlight(stable[4]);

  assert.equal(routeCount().style.display, "none");
  assert.deepEqual(inspect().selection, [stable[4]]);
});

test("the camera ends on a node no earlier test highlighted", () => {
  const label = stable[stable.length - 1];
  assert.ok(!stable.slice(0, 5).includes(label));
  const position = graphCore().getElementById(label).position();

  highlight(label);

  const { pan, zoom } = inspect().camera;
  assert.ok(zoom >= 0.9, `zoom ${zoom}`);
  // The jsdom host has no size, so the node centred is the pan its position
  // times the zoom, negated.
  assert.ok(Math.abs(pan.x + position.x * zoom) < 1e-6, `pan.x ${pan.x}`);
  assert.ok(Math.abs(pan.y + position.y * zoom) < 1e-6, `pan.y ${pan.y}`);
  assert.deepEqual(inspect().selection, [label]);
});

test("a highlight for a node the scene does not hold leaves a selection of two as it is", () => {
  const [a, b] = stable;
  tap(a);
  tap(b, { shiftKey: true });
  assert.deepEqual(inspect().selection, [a, b]);

  highlight("NOT_IN_THE_SCENE");

  assert.deepEqual(inspect().selection, [a, b]);
});

test("a highlight for a node the selection holds still moves the camera to it", () => {
  const [x, y] = [stable[5], stable[6]];
  const position = graphCore().getElementById(y).position();
  const centredOn = (): boolean => {
    const { pan, zoom } = inspect().camera;
    return Math.abs(pan.x + position.x * zoom) < 1e-6 && Math.abs(pan.y + position.y * zoom) < 1e-6;
  };
  tap(x, { shiftKey: true });
  tap(y, { shiftKey: true });
  assert.deepEqual(inspect().selection, [x, y]);
  assert.ok(!centredOn(), "the camera is elsewhere before the highlight");

  highlight(y);

  assert.ok(centredOn(), "the camera ends on the node");
  assert.deepEqual(inspect().selection, [x, y]);
});

test("a comparison showing stays where the selection holds the node", () => {
  const [a, , , d] = stable;
  tap(a);
  tap(d, { ctrlKey: true });
  assert.equal(routeCount().style.display, "inline", "the comparison is showing");
  const selection = inspect().selection;
  assert.ok(selection.includes(a));

  highlight(a);

  assert.equal(routeCount().style.display, "inline");
  assert.deepEqual(inspect().selection, selection);
});

test("a highlight that replaces the selection ends a reference indication shown before it", () => {
  const [a, b, c] = stable;
  tap(a, { shiftKey: true });
  send({ type: "reveal-reference", label: b });
  assert.equal(inspect().interaction.reference, b);

  highlight(c);

  assert.deepEqual(inspect().selection, [c]);
  assert.equal(inspect().interaction.reference, null);
});
