import { strict as assert } from "node:assert";
import { describe, it } from "node:test";
import { JSDOM } from "jsdom";
import cytoscape from "cytoscape";

import { createRenderer, nativeEdgeAppearance, sceneGeometryChanged, ZOOM_MIN } from "../webview/graph/adapter";
import type { Scene, SceneEdge, SceneNode, SceneStage } from "../webview/graph/scene";
import type {
  HierarchyOrthogonalLoop,
  HierarchyPlacedGoal,
  HierarchyRect,
} from "../webview/graph/hierarchyTypes";
import { computeView, initialState } from "../webview/graph/policy";
import { toWorld } from "../webview/graph/minimap";
import { GRAPH_LABEL_FONT_FAMILY, TOKENS_DARK } from "../webview/graph/tokens";
import {
  hierarchyEmphasis, hierarchyTitleFont, hierarchyTitleSize, hierarchyTitleWeight, hierarchyTitleWorldSize,
  prepareHierarchyScales,
} from "../webview/graph/hierarchyEmphasis";

interface PaintSnapshot {
  positions: Map<string, { x: number; y: number }>;
  pathPoints: Array<Array<[number, number]>>;
  path: unknown;
  alpha: number;
  fillStyle: string;
}

interface DomProbe {
  host: HTMLElement;
  paintSnapshots: PaintSnapshot[];
  paintedText: string[];
  textPaints: Array<{ text: string; font: string; alpha: number }>;
  textMeasurements: Array<{ text: string; font: string }>;
  nodeLabelPaints: Array<{ text: string; font: string; alpha: number; color: string; x: number; y: number }>;
  nodeLabelMeasurements: Array<{ text: string; font: string }>;
  rectangleFills: Array<{ color: string; alpha: number; width: number; height: number }>;
  pathStrokes: Array<{ path: unknown; alpha: number; color: string; width: number }>;
  markStrokes: Array<{
    role: string;
    width: number;
    color: string | CanvasGradient | CanvasPattern;
    dash: number[];
    offset: number;
    composite: GlobalCompositeOperation;
    path: unknown;
  }>;
  restore(): void;
}

/** Small DOM plus a canvas recorder; Cytoscape itself is used as the fake seam. */
function installDom(positions: Map<string, { x: number; y: number }>, reducedMotion = false): DomProbe {
  const dom = new JSDOM("<body><div id='renderer-host'></div></body>");
  const globals = globalThis as Record<string, unknown>;
  const previous = new Map<string, unknown>();
  const remember = (key: string): void => {
    previous.set(key, globals[key]);
  };
  const assign = (key: string, value: unknown): void => {
    Object.defineProperty(globals, key, { configurable: true, writable: true, value });
  };
  for (const key of [
    "window",
    "document",
    "navigator",
    "HTMLElement",
    "HTMLCanvasElement",
    "Element",
    "Node",
    "Path2D",
    "requestAnimationFrame",
    "cancelAnimationFrame",
    "getComputedStyle",
  ]) remember(key);

  const paintSnapshots: PaintSnapshot[] = [];
  const paintedText: string[] = [];
  const textPaints: DomProbe["textPaints"] = [];
  const textMeasurements: DomProbe["textMeasurements"] = [];
  const nodeLabelPaints: DomProbe["nodeLabelPaints"] = [];
  const nodeLabelMeasurements: DomProbe["nodeLabelMeasurements"] = [];
  const rectangleFills: DomProbe["rectangleFills"] = [];
  const pathStrokes: DomProbe["pathStrokes"] = [];
  const markStrokes: DomProbe["markStrokes"] = [];
  const states: Array<Pick<CanvasRenderingContext2D, "globalAlpha" | "font" | "fillStyle" | "strokeStyle" | "lineWidth">> = [];
  class FakePath2D {
    readonly points: Array<[number, number]> = [];
    constructor(readonly source?: string) {}
    moveTo(x: number, y: number): void { this.points.push([x, y]); }
    lineTo(x: number, y: number): void { this.points.push([x, y]); }
    closePath(): void {}
  }
  const context = {
    setTransform: () => undefined,
    translate: () => undefined,
    scale: () => undefined,
    clearRect: () => undefined,
    fillRect: (_x: number, _y: number, width: number, height: number) => {
      rectangleFills.push({ color: context.fillStyle as string, alpha: context.globalAlpha, width, height });
    },
    strokeRect: () => undefined,
    beginPath: () => undefined,
    moveTo: () => undefined,
    lineTo: () => undefined,
    closePath: () => undefined,
    stroke: (path?: unknown) => {
      if (path instanceof FakePath2D) pathStrokes.push({ path, alpha: context.globalAlpha,
        color: context.strokeStyle as string, width: context.lineWidth });
    },
    fill: (path?: unknown) => {
      if (path instanceof FakePath2D) {
        paintSnapshots.push({
          positions: new Map<string, { x: number; y: number }>(
            [...positions].map(([id, point]) => [id, { ...point }]),
          ),
          pathPoints: [path.points],
          path,
          alpha: context.globalAlpha,
          fillStyle: context.fillStyle as string,
        });
      }
    },
    save: () => { states.push({ globalAlpha: context.globalAlpha, font: context.font, fillStyle: context.fillStyle,
      strokeStyle: context.strokeStyle, lineWidth: context.lineWidth }); },
    restore: () => { const saved = states.pop(); if (saved) Object.assign(context, saved); },
    rect: () => undefined,
    clip: () => undefined,
    setLineDash: () => undefined,
    fillText: (text: string) => {
      paintedText.push(text);
      textPaints.push({ text, font: context.font, alpha: context.globalAlpha });
    },
    arc: () => undefined,
    arcTo: () => undefined,
    drawImage: () => undefined,
    isPointInPath: () => false,
    measureText: (value: string) => {
      textMeasurements.push({ text: value, font: context.font });
      return { width: value.length * 6 };
    },
    globalAlpha: 1,
    fillStyle: "",
    strokeStyle: "",
    lineWidth: 1,
    font: "",
    textAlign: "left",
    textBaseline: "alphabetic",
  } as unknown as CanvasRenderingContext2D;
  const markContexts = new WeakMap<HTMLCanvasElement, CanvasRenderingContext2D>();
  const nodeLabelContexts = new WeakMap<HTMLCanvasElement, CanvasRenderingContext2D>();
  Object.defineProperty(dom.window.HTMLCanvasElement.prototype, "getContext", {
    configurable: true,
    value(this: HTMLCanvasElement) {
      if (this.hasAttribute("data-graph-node-labels")) {
        const existing = nodeLabelContexts.get(this);
        if (existing) return existing;
        const saved: Array<{ font: string; alpha: number; color: string | CanvasGradient | CanvasPattern }> = [];
        const ctx = {
          ...context,
          fill: () => undefined,
          fillRect: () => undefined,
          stroke: () => undefined,
          save: () => { saved.push({ font: ctx.font, alpha: ctx.globalAlpha, color: ctx.fillStyle }); },
          restore: () => {
            const state = saved.pop()!;
            ctx.font = state.font;
            ctx.globalAlpha = state.alpha;
            ctx.fillStyle = state.color;
          },
          fillText: (text: string, x: number, y: number) => {
            nodeLabelPaints.push({ text, x, y, font: ctx.font, alpha: ctx.globalAlpha, color: String(ctx.fillStyle) });
          },
          measureText: (text: string) => {
            nodeLabelMeasurements.push({ text, font: ctx.font });
            const fontPx = Number(ctx.font.match(/([\d.]+)px/)?.[1] ?? 10.5);
            return { width: text.length * 6 * fontPx / 10.5 } as TextMetrics;
          },
        } as CanvasRenderingContext2D;
        nodeLabelContexts.set(this, ctx);
        return ctx;
      }
      if (!this.dataset.graphEmphasis) return context;
      const existing = markContexts.get(this);
      if (existing) return existing;
      let dash: number[] = [];
      const states: Array<{ composite: GlobalCompositeOperation }> = [];
      const ctx = {
        ...context,
        globalCompositeOperation: "source-over" as GlobalCompositeOperation,
        lineDashOffset: 0,
        fill: () => undefined,
        save: () => { states.push({ composite: ctx.globalCompositeOperation }); },
        restore: () => { ctx.globalCompositeOperation = states.pop()!.composite; },
        setLineDash: (value: number[]) => { dash = [...value]; },
        stroke: (path: unknown) => {
          markStrokes.push({ role: this.dataset.graphEmphasis!, width: ctx.lineWidth,
            color: ctx.strokeStyle, dash: [...dash], offset: ctx.lineDashOffset,
            composite: ctx.globalCompositeOperation, path });
        },
      } as CanvasRenderingContext2D;
      markContexts.set(this, ctx);
      return ctx;
    },
  });
  Object.defineProperty(dom.window, "matchMedia", {
    configurable: true,
    value: () => ({
      matches: reducedMotion,
      media: "(prefers-reduced-motion: reduce)",
      onchange: null,
      addListener: () => undefined,
      removeListener: () => undefined,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
      dispatchEvent: () => false,
    }),
  });
  const requestAnimationFrame = (callback: FrameRequestCallback): number =>
    setTimeout(() => callback(performance.now()), 0) as unknown as number;
  const cancelAnimationFrame = (handle: number): void => clearTimeout(handle);
  assign("window", dom.window);
  assign("document", dom.window.document);
  assign("navigator", dom.window.navigator);
  assign("HTMLElement", dom.window.HTMLElement);
  assign("HTMLCanvasElement", dom.window.HTMLCanvasElement);
  assign("Element", dom.window.Element);
  assign("Node", dom.window.Node);
  assign("Path2D", FakePath2D);
  assign("requestAnimationFrame", requestAnimationFrame);
  assign("cancelAnimationFrame", cancelAnimationFrame);
  assign("getComputedStyle", dom.window.getComputedStyle.bind(dom.window));
  Object.assign(dom.window, { Path2D: FakePath2D, requestAnimationFrame, cancelAnimationFrame });
  const host = dom.window.document.getElementById("renderer-host") as HTMLElement;
  Object.defineProperties(host, {
    clientWidth: { configurable: true, value: 800 },
    clientHeight: { configurable: true, value: 600 },
  });
  return {
    host,
    paintSnapshots,
    paintedText,
    textPaints,
    textMeasurements,
    nodeLabelPaints,
    nodeLabelMeasurements,
    rectangleFills,
    pathStrokes,
    markStrokes,
    restore: () => {
      for (const [key, value] of previous) {
        if (value === undefined) delete globals[key];
        else assign(key, value);
      }
      dom.window.close();
    },
  };
}

const rect = (x0: number, y0: number, x1: number, y1: number): HierarchyRect => ({ x0, y0, x1, y1 });

function rgbChannels(color: string): number[] {
  if (color.startsWith("#")) return [1, 3, 5].map(start => parseInt(color.slice(start, start + 2), 16));
  const channels = color.match(/^rgb\((\d+),\s*(\d+),\s*(\d+)\)$/);
  assert.ok(channels, `expected an opaque RGB colour, got ${color}`);
  return channels.slice(1).map(Number);
}

function colorDistance(first: string, second: string): number {
  const other = rgbChannels(second);
  return rgbChannels(first).reduce((sum, channel, index) => sum + Math.abs(channel - other[index]), 0);
}

function surface(offset: number): { bounds: HierarchyRect; pieces: HierarchyRect[]; outlines: HierarchyOrthogonalLoop[] } {
  const bounds = rect(offset, 0, offset + 160, 140);
  return {
    bounds,
    pieces: [bounds],
    outlines: [{ points: [
      { x: bounds.x0, y: bounds.y0 },
      { x: bounds.x1, y: bounds.y0 },
      { x: bounds.x1, y: bounds.y1 },
      { x: bounds.x0, y: bounds.y1 },
    ] }],
  };
}

function scene(offset: number, layoutIdentity: string): Scene {
  const stageSurface = surface(offset + 10);
  const goalSurface = surface(offset);
  const node: SceneNode = {
    label: "node:a",
    x: offset + 60,
    y: 85,
    w: 48,
    h: 24,
    lines: ["Node A"],
    layer: 0,
    status: "provisional",
    reviewState: null,
    flagged: false,
    flagSource: null,
    flagSourceLabel: null,
    flagReason: null,
    description: "Node A",
    contentPreview: "",
    tags: [],
    lit: false,
    litKey: null,
    targetId: "goal:a",
    clusterIds: [],
    deps: [],
    dependents: [],
    edgeless: true,
    pendingProposals: [],
  };
  const stage: SceneStage = {
    id: "stage:a",
    presentationId: "stage:a",
    goalId: "goal:a",
    title: "Stage A",
    state: "active",
    memberLabels: [node.label],
    layer0: 0,
    layer1: 0,
    leafCount: 1,
    surface: stageSurface,
    headerBounds: rect(stageSurface.bounds.x0, 0, stageSurface.bounds.x1, 36),
    prenodeLabel: "stage:a",
    description: "Stage A",
    contentPreview: "",
    pendingProposals: [],
    stale: false,
    staleProducts: [],
  };
  const goal: HierarchyPlacedGoal = {
    id: "goal:a",
    title: "Goal A",
    state: "active",
    stageIds: [stage.id],
    memberLabels: [node.label],
    layer0: 0,
    layer1: 0,
    leafCount: 1,
    surface: goalSurface,
    headerBounds: rect(goalSurface.bounds.x0, 0, goalSurface.bounds.x1, 36),
  };
  return {
    nodes: new Map([[node.label, node]]),
    edges: [],
    regions: [],
    hierarchy: {
      layoutIdentity,
      hierarchyIdentity: `hierarchy:${layoutIdentity}`,
      stages: [stage],
      goals: [goal],
    },
    drafts: [],
    maxLayer: 0,
    height: 140,
    width: 160,
    bounds: rect(offset, 0, offset + 160, 140),
    laneLabels: [],
  };
}

describe("adapter scene atomicity", () => {
  it("fits native-wire bounds below the ordinary zoom floor, including after resize", () => {
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(
      dom.host,
      new Proxy({}, { get: () => "#888888" }) as Record<string, string>,
      { minimapCollapsed: true },
    );
    try {
      const large = scene(0, "layout:large-native-bounds");
      const bounds = rect(0, 0, 4982, 83898);
      large.bounds = bounds;
      large.width = bounds.x1 - bounds.x0;
      large.height = bounds.y1 - bounds.y0;
      const route = [
        { x: 140, y: 120 },
        { x: 4982, y: 120 },
        { x: 4982, y: 83898 },
      ];
      large.edges = [{
        dep: "node:a", child: "node:a", kind: "cont", tension: [0.2, 0.2], points: route,
      } satisfies SceneEdge];
      renderer.setScene(large);
      renderer.fit();

      const cyHost = cytoscapeContainer(dom.host) as HTMLElement & { _cyreg: { cy: cytoscape.Core } };
      const cy = cyHost._cyreg.cy;
      const firstFit = 520 / (bounds.y1 - bounds.y0);
      assert.ok(firstFit < ZOOM_MIN);
      assert.ok(Math.abs(cy.zoom() - firstFit) < 1e-10, "Fit must use the native route's scene bounds");
      assert.ok(Math.abs(cy.pan().x - (400 - ((bounds.x0 + bounds.x1) / 2) * firstFit)) < 1e-8);
      assert.ok(Math.abs(cy.pan().y - (300 - ((bounds.y0 + bounds.y1) / 2) * firstFit)) < 1e-8);

      renderer.attachCamera();
      const view = dom.host.ownerDocument.defaultView!;
      cyHost.dispatchEvent(new view.WheelEvent("wheel", { deltaY: 1200, clientX: 0, clientY: 0 }));
      assert.ok(Math.abs(cy.zoom() - firstFit) < 1e-10, "wheel zoom must respect the scene-dependent fit floor");

      Object.defineProperties(dom.host, {
        clientWidth: { configurable: true, value: 420 },
        clientHeight: { configurable: true, value: 320 },
      });
      cy.resize();
      renderer.fit();
      const resizedFit = 240 / (bounds.y1 - bounds.y0);
      assert.ok(Math.abs(cy.zoom() - resizedFit) < 1e-10, "Fit must recompute its limit for the resized viewport");
      cyHost.dispatchEvent(new view.WheelEvent("wheel", { deltaY: 1200, clientX: 0, clientY: 0 }));
      assert.ok(Math.abs(cy.zoom() - resizedFit) < 1e-10);

      renderer.setScene(scene(0, "layout:ordinary-bounds"));
      renderer.fit();
      cyHost.dispatchEvent(new view.WheelEvent("wheel", { deltaY: 1200, clientX: 0, clientY: 0 }));
      assert.equal(cy.zoom(), ZOOM_MIN, "ordinary scenes retain the established 0.04 zoom floor");
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  it("paints anchored zoom once, while retaining pan and resize paints", () => {
    const dom = installDom(new Map());
    const renderer = createRenderer(
      dom.host,
      new Proxy({}, { get: () => "#888888" }) as Record<string, string>,
      { minimapCollapsed: true },
    );
    try {
      renderer.setScene(scene(0, "layout:a"));
      const cyHost = cytoscapeContainer(dom.host) as HTMLElement & { _cyreg: { cy: cytoscape.Core } };
      const cy = cyHost._cyreg.cy;
      dom.paintSnapshots.length = 0;
      cy.pan({ x: 10, y: 20 });
      const onePaint = dom.paintSnapshots.length;
      assert.ok(onePaint > 0, "pan must repaint hierarchy surfaces");

      dom.paintSnapshots.length = 0;
      cy.zoom({ level: 1.5, renderedPosition: { x: 300, y: 200 } });
      assert.equal(dom.paintSnapshots.length, onePaint, "anchored zoom must not paint twice");

      dom.paintSnapshots.length = 0;
      cy.resize();
      assert.equal(dom.paintSnapshots.length, onePaint, "resize must still repaint");
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  it("changes hierarchy paint with zoom, preserves it through clipping, and reuses cached paths", () => {
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(dom.host, TOKENS_DARK, { minimapCollapsed: true });
    try {
      const snapshot = scene(0, "layout:hierarchy-emphasis");
      const edge: SceneEdge = { dep: "node:a", child: "node:a", kind: "ref", tension: [0.2, 0.2],
        points: [{ x: 140, y: 100 }, { x: 180, y: 100 }, { x: 180, y: 120 }] };
      snapshot.edges = [edge];
      snapshot.laneLabels = [{ text: "Lane alpha probe", x: 200, y: 140 }];
      renderer.setScene(snapshot);
      dom.paintSnapshots.length = 0;
      dom.rectangleFills.length = 0;
      renderer.setCamera({ x: 80, y: 70 }, 0.2);
      // setCamera may publish both a camera event and an explicit final paint;
      // inspect the final complete surface pair, independent of frame count.
      const overview = dom.paintSnapshots.slice(-2);
      assert.equal(overview.length, 2, "both hierarchy surfaces must be painted");
      const bodyColors = [TOKENS_DARK["--hierarchy-goal-fill"], TOKENS_DARK["--hierarchy-stage-fill"]];
      const headerColors = [TOKENS_DARK["--hierarchy-goal-header-fill"], TOKENS_DARK["--hierarchy-stage-header-fill"]];
      const outlineColors = [TOKENS_DARK["--hierarchy-goal-outline"], TOKENS_DARK["--hierarchy-stage-outline"]];
      const headerFills = () => dom.rectangleFills.filter((paint) => headerColors.includes(paint.color)).slice(-2);
      const hierarchyRims = () => dom.pathStrokes.filter((paint) => outlineColors.includes(paint.color)).slice(-2);
      const overviewHeaders = headerFills();
      const overviewRims = hierarchyRims();
      assert.equal(overviewHeaders.length, 2, "both headers are painted");
      assert.equal(overviewRims.length, 2, "both hierarchy rims are painted");
      overview.forEach((paint, i) => {
        assert.equal(paint.alpha, 1, "flat hierarchy body fills remain opaque");
        const parent = i === 0 ? TOKENS_DARK["--canvas"] : overview[0].fillStyle;
        assert.notEqual(paint.fillStyle, parent, "the body remains distinct from its containing surface");
        assert.ok(colorDistance(paint.fillStyle, parent) <= colorDistance(bodyColors[i], parent),
          "quieting reduces the explicit theme colour's contrast against its parent");
      });

      const cyHost = cytoscapeContainer(dom.host) as HTMLElement & { _cyreg: { cy: cytoscape.Core } };
      dom.paintSnapshots.length = 0;
      dom.rectangleFills.length = 0;
      dom.pathStrokes.length = 0;
      cyHost._cyreg.cy.pan({ x: -10000, y: -10000 });
      const clipped = dom.paintSnapshots.slice(-2);
      const clippedHeaders = headerFills();
      const clippedRims = hierarchyRims();
      assert.equal(clipped.length, overview.length, "clipping does not remove full-surface paint information");
      clipped.forEach((paint, i) => {
        assert.equal(paint.alpha, overview[i].alpha, "pan and clipping must not change emphasis");
        assert.equal(paint.fillStyle, overview[i].fillStyle, "pan keeps body colors");
        assert.equal(paint.path, overview[i].path, "pan reuses the accepted geometry");
      });
      assert.deepEqual(clippedHeaders.map(({ color, alpha }) => ({ color, alpha })),
        overviewHeaders.map(({ color, alpha }) => ({ color, alpha })), "pan keeps header paint");
      assert.deepEqual(clippedRims.map(({ path, color, alpha }) => ({ path, color, alpha })),
        overviewRims.map(({ path, color, alpha }) => ({ path, color, alpha })), "pan keeps rim paint and paths");

      dom.paintSnapshots.length = 0;
      dom.rectangleFills.length = 0;
      dom.textPaints.length = 0;
      dom.pathStrokes.length = 0;
      renderer.setCamera({ x: 80, y: 70 }, 2);
      const close = dom.paintSnapshots.slice(-2);
      const closeHeaders = headerFills();
      const closeRims = hierarchyRims();
      const scales = prepareHierarchyScales(snapshot.hierarchy.goals, snapshot.hierarchy.stages);
      assert.equal(close.length, overview.length);
      close.forEach((paint, i) => {
        assert.equal(paint.path, overview[i].path, "zoom changes paint without recompiling contour paths");
        assert.equal(paint.alpha, 1, "zoom leaves the body opaque");
        assert.notEqual(paint.fillStyle, overview[i].fillStyle, "zoom changes the opaque body colour's contrast");
        const key = i === 0 ? "goal:goal:a" : "stage:stage:a";
        const emphasis = hierarchyEmphasis(scales.get(key)!, 2);
        const header = closeHeaders.find((item) => item.color === headerColors[i]);
        const rim = closeRims.find((item) => item.color === outlineColors[i]);
        assert.ok(header, "header fill is recorded");
        assert.ok(rim, "hierarchy rim is recorded");
        assert.equal(header.alpha, emphasis.headerAlpha, "header contrast follows zoom emphasis");
        assert.equal(rim.alpha, emphasis.borderAlpha, "rim contrast follows zoom emphasis");
        assert.equal(rim.width * 2, 1, "rim remains one CSS pixel at this zoom");
        assert.notEqual(header.alpha, overviewHeaders.find((item) => item.color === headerColors[i])!.alpha,
          "zoom changes header paint");
        assert.notEqual(rim.alpha, overviewRims.find((item) => item.color === outlineColors[i])!.alpha,
          "zoom changes rim paint");
      });
      assert.equal(dom.textPaints.find((paint) => paint.text === "Lane alpha probe")!.alpha, 1,
        "hierarchy alpha is restored before subsequent underlay annotations");
      for (const title of ["Goal A", "Stage a"]) {
        assert.equal(dom.textPaints.find((paint) => paint.text === title)!.alpha, 1,
          "hierarchy title text stays fully opaque across camera changes");
      }
      const node = snapshot.nodes.get("node:a")!;
      const wire = nativeEdgeAppearance(edge, node, node, undefined, false, TOKENS_DARK);
      const wirePaint = [...dom.pathStrokes].reverse().find((paint) => paint.color === wire.color);
      assert.ok(wirePaint, "native wire stroke is recorded");
      assert.equal(wirePaint.alpha, wire.opacity,
        "native wires retain their own semantic opacity");
      const camera = renderer.getCamera();
      const interactions: Array<[number, () => void, () => void]> = [
        [1, () => renderer.setReaderSubject({ kind: "stage", id: "stage:a" }), () => renderer.setReaderSubject(null)],
        [1, () => renderer.setReference("stage:a"), () => renderer.setReference(null)],
        [0, () => renderer.setPreview({ kind: "region", id: "goal:a" }), () => renderer.setPreview(null)],
      ];
      for (const [index, activate, clear] of interactions) {
        activate();
        const active = dom.paintSnapshots.slice(-2)[index];
        assert.equal(active.fillStyle, bodyColors[index].toLowerCase(), "an active enclosure regains its full opaque body colour");
        assert.equal(active.alpha, 1);
        assert.equal(active.path, close[index].path, "interaction reuses the enclosure's published contour");
        assert.equal(headerFills().find(paint => paint.color === headerColors[index])!.alpha, 1);
        assert.equal(hierarchyRims().find(paint => paint.color === outlineColors[index])!.alpha, 0.9);
        assert.deepEqual(renderer.getCamera(), camera, "restoring enclosure contrast needs no camera movement");
        clear();
        assert.deepEqual(dom.paintSnapshots.slice(-2).map(paint => paint.fillStyle), close.map(paint => paint.fillStyle),
          "clearing enclosure activity restores scale contrast at unchanged zoom");
      }
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  it("fades actual node colours by projected size while keeping opaque fills and standing-state grammar", () => {
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(dom.host, TOKENS_DARK, { minimapCollapsed: true });
    try {
      const snapshot = scene(0, "scale:node-colours");
      const first = snapshot.nodes.get("node:a")!;
      Object.assign(first, { status: "locked", flagged: true, flagSource: "inherited", pendingProposals: [1], edgeless: false });
      snapshot.nodes.set("node:b", { ...first, label: "node:b", x: 110, w: 100, h: 100 });
      snapshot.hierarchy.stages[0].memberLabels.push("node:b");
      snapshot.hierarchy.goals[0].memberLabels.push("node:b");
      renderer.setScene(snapshot);
      renderer.setCamera({ x: 80, y: 70 }, 0.5);
      const cy = (cytoscapeContainer(dom.host) as HTMLElement & { _cyreg: { cy: cytoscape.Core } })._cyreg.cy;
      const small = cy.getElementById("node:a");
      const large = cy.getElementById("node:b");
      const colours = (node: cytoscape.NodeSingular) => [node.style("background-color"), node.style("border-color")];
      const quiet = colours(small);
      const full = colours(large);
      assert.deepEqual(full, ["rgb(58,47,22)", "rgb(214,79,79)"], "a readable flagged node uses its full provisional fill and flag border");
      assert.notDeepEqual(quiet, full, "the smaller node quietens at the same camera scale");
      const parent = dom.paintSnapshots.at(-1)!.fillStyle;
      assert.ok(colorDistance(quiet[0], parent) < colorDistance(full[0], parent), "the fill quietens against its actual Stage colour");
      assert.ok(colorDistance(quiet[1], parent) < colorDistance(full[1], parent), "the status border quietens against the same Stage");
      for (const node of [small, large]) {
        for (const property of ["opacity", "background-opacity", "border-opacity"]) assert.equal(node.style(property), "1");
        for (const standingClass of ["locked", "has-proposal", "flag-inherited"]) assert.ok(node.hasClass(standingClass));
        assert.equal(node.hasClass("trusted"), false, "a flag still suspends the trusted fill");
        assert.equal(node.style("border-width"), "1.2px");
        assert.equal(node.style("border-style"), "dashed");
        assert.equal(node.style("overlay-opacity"), "0.18", "the proposal's secondary cue survives scale contrast");
      }
      const geometry = { position: { ...small.position() }, width: small.width(), height: small.height() };
      const paths = dom.paintSnapshots.slice(-2).map(paint => paint.path);
      cy.pan({ x: -10000, y: -10000 });
      assert.deepEqual(colours(small), quiet, "panning or clipping does not change node contrast");
      assert.deepEqual(dom.paintSnapshots.slice(-2).map(paint => paint.path), paths, "panning reuses surface paths");
      renderer.setCamera({ x: 80, y: 70 }, 2);
      assert.deepEqual(colours(small), full, "zooming the small node to a readable size restores its standing colours");
      assert.deepEqual({ position: { ...small.position() }, width: small.width(), height: small.height() }, geometry,
        "scale styling leaves layout and hit geometry fixed");
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  it("restores node contrast for hover, reader, reference and preview at unchanged zoom, then restores quiet colours", () => {
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(dom.host, TOKENS_DARK, { minimapCollapsed: true });
    try {
      const snapshot = scene(0, "scale:active-node");
      const first = snapshot.nodes.get("node:a")!;
      first.edgeless = false;
      snapshot.nodes.set("node:b", { ...first, label: "node:b", x: 120 });
      snapshot.hierarchy.stages[0].memberLabels.push("node:b");
      renderer.setScene(snapshot);
      const state = initialState();
      renderer.applyView(computeView(snapshot, state));
      renderer.setCamera({ x: 80, y: 70 }, 0.25);
      const cy = (cytoscapeContainer(dom.host) as HTMLElement & { _cyreg: { cy: cytoscape.Core } })._cyreg.cy;
      const node = cy.getElementById("node:a");
      const neighbour = cy.getElementById("node:b");
      const colours = (element: cytoscape.NodeSingular) => [element.style("background-color"), element.style("border-color")];
      const quiet = colours(node);
      const neighbourColours = colours(neighbour);
      const camera = renderer.getCamera();
      const full = ["rgb(58,47,22)", "rgb(201,133,0)"];
      assert.notDeepEqual(quiet, full);
      const interactions: Array<[string, () => void, () => void]> = [
        ["hover", () => { state.hovered = "node:a"; renderer.applyView(computeView(snapshot, state)); },
          () => { state.hovered = null; renderer.applyView(computeView(snapshot, state)); }],
        ["reader", () => renderer.setReaderSubject({ kind: "node", id: "node:a" }), () => renderer.setReaderSubject(null)],
        ["reference", () => renderer.setReference("node:a"), () => renderer.setReference(null)],
        ["preview", () => renderer.setPreview({ kind: "node", id: "node:a" }), () => renderer.setPreview(null)],
      ];
      for (const [name, activate, clear] of interactions) {
        activate();
        assert.deepEqual(colours(node), full, `${name} restores full standing colours without needing a zoom event`);
        assert.deepEqual(colours(neighbour), neighbourColours, `${name} leaves neighbouring node colours alone`);
        assert.deepEqual(renderer.getCamera(), camera, `${name} does not move the camera`);
        clear();
        assert.deepEqual(colours(node), quiet, `clearing ${name} restores scale contrast at the same zoom`);
        assert.equal(node.style("opacity"), "1", "contrast does not expose the contents behind the node");
      }
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  it("applies the same ordinary and active scale factor to native and legacy wires without rebuilding native paths", () => {
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(dom.host, TOKENS_DARK, { minimapCollapsed: true });
    try {
      const snapshot = scene(0, "scale:wire-parity");
      const child = snapshot.nodes.get("node:a")!;
      Object.assign(child, { layer: 6, deps: ["node:b"], edgeless: false });
      snapshot.nodes.set("node:b", { ...child, label: "node:b", layer: 0, x: 120, w: 100, h: 100, deps: [], dependents: ["node:a"] });
      const edge: SceneEdge = { child: "node:a", dep: "node:b", kind: "ref", tension: [0.2, 0.2] };
      snapshot.edges = [edge, { ...edge, points: [{ x: 84, y: 85 }, { x: 120, y: 85 }] }];
      renderer.setScene(snapshot);
      const state = initialState();
      renderer.applyView(computeView(snapshot, state));
      renderer.setCamera({ x: 80, y: 70 }, 0.25);
      const cy = (cytoscapeContainer(dom.host) as HTMLElement & { _cyreg: { cy: cytoscape.Core } })._cyreg.cy;
      assert.equal(cy.edges().length, 1, "the legacy twin supplies an independent rendering path");
      let legacy = cy.edges()[0];
      const native = () => dom.pathStrokes.at(-1)!;
      const assertParity = (expected: number): void => {
        assert.ok(Math.abs(native().alpha - expected) < 1e-12, "native opacity combines standing wire opacity and scale emphasis");
        assert.ok(Math.abs(Number(legacy.style("opacity")) - expected) < 1e-12, "legacy opacity matches the native wire");
      };
      assertParity(0.12 * 0.4);
      const path = native().path;
      cy.pan({ x: -10000, y: -10000 });
      assertParity(0.12 * 0.4);
      assert.equal(native().path, path, "panning reuses the native route");
      state.hovered = "node:a";
      renderer.applyView(computeView(snapshot, state));
      assertParity(1);
      assert.equal(native().color, TOKENS_DARK["--hov-hi"]);
      assert.equal(native().path, path, "focus changes wire paint without rebuilding its route");
      state.hovered = null;
      renderer.applyView(computeView(snapshot, state));
      assertParity(0.12 * 0.4);
      child.flagged = true;
      snapshot.nodes.get("node:b")!.flagged = true;
      renderer.setScene(snapshot);
      legacy = cy.edges()[0];
      state.lens = "flags";
      renderer.applyView(computeView(snapshot, state));
      assertParity(0.55);
      assert.equal(native().color, TOKENS_DARK["--bad"], "flagged propagation wires retain their standing tint and emphasis");
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  it("measures and paints hierarchy titles with their shared typography", () => {
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(dom.host, TOKENS_DARK, { minimapCollapsed: true });
    try {
      renderer.setScene(scene(0, "layout:shared-hierarchy-type"));
      for (const [kind, title] of [["goal", "Goal A"], ["stage", "Stage a"]] as const) {
        assert.ok(dom.textMeasurements.some((measure) => measure.text === title && measure.font === hierarchyTitleFont(kind)),
          `${kind} attached-title metrics use the same font as painting`);
      }
      for (const zoom of [1, 2]) {
        dom.textPaints.length = 0;
        renderer.setCamera({ x: 80, y: 70 }, zoom);
        for (const [kind, title] of [["goal", "Goal A"], ["stage", "Stage a"]] as const) {
          const painted = dom.textPaints.find((paint) => paint.text === title);
          assert.ok(painted, `${kind} original title should be visible`);
          assert.equal(painted.font, `${hierarchyTitleWeight(kind)} ${hierarchyTitleWorldSize(kind, zoom)}px ${GRAPH_LABEL_FONT_FAMILY}`);
        }
      }
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  it("does not animate nodes while hierarchy paint/hit geometry swaps", async () => {
    const positions = new Map<string, { x: number; y: number }>();
    const dom = installDom(positions);
    const scratch = cytoscape({ elements: [] });
    const collectionPrototype = Object.getPrototypeOf(scratch.nodes()) as {
      animate: (...args: unknown[]) => unknown;
      position: (...args: unknown[]) => unknown;
    };
    scratch.destroy();
    const originalAnimate = collectionPrototype.animate;
    const originalPosition = collectionPrototype.position;
    const positionalAnimations: unknown[] = [];
    collectionPrototype.animate = function (this: unknown[], options: unknown, ...rest: unknown[]): unknown {
      if (options && typeof options === "object" && "position" in options) positionalAnimations.push(options);
      return originalAnimate.call(this, options, ...rest);
    };
    collectionPrototype.position = function (this: unknown[], ...args: unknown[]): unknown {
      const result = originalPosition.call(this, ...args);
      const value = args[0];
      if (value && typeof value === "object" && "x" in value && "y" in value) {
        for (const element of this as Array<{ id(): string }>) {
          positions.set(element.id(), { x: Number(value.x), y: Number(value.y) });
        }
      }
      return result;
    };
    let renderer: ReturnType<typeof createRenderer> | undefined;
    try {
      const baseline = scene(0, "layout:a");
      const moved = scene(240, "layout:b");
      assert.equal(sceneGeometryChanged(baseline, moved), true);
      positions.set("node:a", { x: baseline.nodes.get("node:a")!.x, y: baseline.nodes.get("node:a")!.y });
      renderer = createRenderer(dom.host, new Proxy({}, { get: () => "#888888" }) as Record<string, string>, { minimapCollapsed: true });
      renderer.setScene(baseline);
      const firstPaint = dom.paintSnapshots.length;
      const delta = renderer.applyDelta(moved, { added: [], changed: ["node:a"], removed: [] });
      const immediateDeltaPaints = dom.paintSnapshots.slice(firstPaint);
      assert.ok(immediateDeltaPaints.length > 0, "structural delta must paint before metadata cascade settles");
      await delta;
      assert.equal(positionalAnimations.length, 0, "structural delta must not leave Cytoscape moving nodes");
      const deltaPaints = dom.paintSnapshots.slice(firstPaint);
      assert.ok(deltaPaints.length > 0, "structural delta did not repaint hierarchy surfaces");
      for (const paint of deltaPaints) {
        assert.deepEqual(paint.positions.get("node:a"), {
          x: moved.nodes.get("node:a")!.x,
          y: moved.nodes.get("node:a")!.y,
        });
        assert.ok(paint.pathPoints.some((points) => points.some(([x]) => x >= 240)));
      }

      const reflow = scene(480, "layout:c");
      const beforeReflowPaint = dom.paintSnapshots.length;
      await renderer.morph(reflow);
      assert.equal(positionalAnimations.length, 0, "reflow must swap structural geometry atomically");
      const reflowPaints = dom.paintSnapshots.slice(beforeReflowPaint);
      assert.ok(reflowPaints.length > 0);
      for (const paint of reflowPaints) {
        assert.deepEqual(paint.positions.get("node:a"), {
          x: reflow.nodes.get("node:a")!.x,
          y: reflow.nodes.get("node:a")!.y,
        });
        assert.ok(paint.pathPoints.some((points) => points.some(([x]) => x >= 480)));
      }
    } finally {
      renderer?.destroy();
      collectionPrototype.animate = originalAnimate;
      collectionPrototype.position = originalPosition;
      dom.restore();
    }
  });

  it("owns the graph chrome for exactly the renderer lifetime", () => {
    const positions = new Map<string, { x: number; y: number }>();
    const dom = installDom(positions);
    const renderer = createRenderer(
      dom.host,
      new Proxy({}, { get: () => "#888888" }) as Record<string, string>,
      { minimapCollapsed: true },
    );
    let destroyed = false;
    try {
      assert.ok(dom.host.querySelector(".graph-chrome"));
      assert.equal(
        dom.host.querySelector<HTMLButtonElement>("[aria-controls='graph-controls-help']")?.textContent,
        "Controls",
      );
      renderer.destroy();
      destroyed = true;
      assert.equal(dom.host.querySelector(".graph-chrome"), null);
      assert.equal(dom.host.querySelector("#graph-controls-help"), null);
    } finally {
      if (!destroyed) renderer.destroy();
      dom.restore();
    }
  });
});

describe("reader interaction outlines", () => {
  const palette = { "--ink": "#eeeeee", "--ink-soft": "#626262", "--pin-hi": "#3456aa", "--bad": "#bb2233" };

  it("preserves readable node appearance while selection, comparison, and reader outlines change", () => {
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(dom.host, TOKENS_DARK, { minimapCollapsed: true });
    try {
      const snapshot = scene(0, "reader:outline-selection");
      const first = snapshot.nodes.get("node:a")!;
      snapshot.nodes.set("node:b", { ...first, label: "node:b", x: 300, flagged: true, flagSource: "inherited", pendingProposals: [1] });
      snapshot.nodes.set("node:c", { ...first, label: "node:c", x: 420 });
      first.deps = ["node:b"];
      snapshot.edges = [{ child: "node:a", dep: "node:b", kind: "cont", tension: [0.2, 0.2] }];
      renderer.setScene(snapshot);
      renderer.setCamera({ x: 200, y: 70 }, 2);
      const cy = (cytoscapeContainer(dom.host) as HTMLElement & { _cyreg: { cy: cytoscape.Core } })._cyreg.cy;
      const appearance = () => cy.nodes().map((node) => [node.id(), ...[
        "background-color", "border-color", "border-width", "border-style", "overlay-color", "overlay-opacity", "opacity",
      ].map((property) => node.style(property))]);
      const baseline = appearance();
      const state = initialState();
      state.selection = ["node:a"];
      renderer.applyView(computeView(snapshot, state));
      renderer.setReaderSubject({ kind: "node", id: "node:a" });
      assert.deepEqual(appearance(), baseline, "opening preserves fills, statuses and surrounding-node opacity");
      assert.equal(cy.getElementById("node:a").style("outline-width"), "0px", "the reader Canvas owns the single active contour");
      state.selection.push("node:b");
      renderer.applyView(computeView(snapshot, state));
      const second = cy.getElementById("node:b");
      assert.ok(Number.parseFloat(second.style("outline-width")) > 0, "additional selection stays visibly marked");
      for (const zoom of [0.5, 2]) {
        renderer.setCamera({ x: 200, y: 70 }, zoom);
        assert.equal(Number.parseFloat(second.style("outline-width")) * zoom, 1.5);
        assert.equal(Number.parseFloat(second.style("outline-offset")) * zoom, 6);
        assert.equal(cy.getElementById("node:a").style("outline-width"), "0px");
      }
      renderer.setReaderSubject(null);
      assert.equal(Number.parseFloat(cy.getElementById("node:a").style("outline-width")) * cy.zoom(), 1.5,
        "closing the reader restores its independent copy-selection contour");
      state.selection = ["node:a"];
      state.compare = "node:b";
      renderer.applyView(computeView(snapshot, state));
      assert.equal(second.hasClass("compare-target"), true);
      assert.equal(second.hasClass("halo"), false);
      assert.ok(Number.parseFloat(second.style("outline-width")) > 0);
      assert.deepEqual(appearance(), baseline, "comparison leaves status appearances intact");
      state.selection = []; state.compare = null; state.hovered = "node:a";
      renderer.applyView(computeView(snapshot, state));
      assert.deepEqual(appearance(), baseline, "hover preserves fills, status borders, and neighbour appearances");
      const hovered = cy.getElementById("node:a");
      assert.ok(hovered.hasClass("pointer-hover"));
      assert.equal(Number.parseFloat(hovered.style("outline-width")) * cy.zoom(), 1.5);
      assert.equal(hovered.style("outline-color"), "rgb(58,208,190)");
      assert.equal(second.style("outline-width"), "0px");
      state.selection = ["node:a"];
      renderer.applyView(computeView(snapshot, state));
      assert.equal(hovered.style("outline-color"), "rgb(106,166,255)", "selected blue takes precedence over pointer hover");
      renderer.setReaderSubject({ kind: "node", id: "node:a" });
      assert.equal(hovered.style("outline-width"), "0px", "reader keeps its single stronger contour while hovered");
      renderer.setReaderSubject(null);
      state.selection = []; state.hovered = null;
      renderer.applyView(computeView(snapshot, state));
      assert.equal(hovered.style("outline-width"), "0px", "leaving the node clears pointer emphasis");
      renderer.setScene(snapshot);
      state.selection = ["node:b"];
      renderer.applyView(computeView(snapshot, state));
      assert.equal(Number.parseFloat(cy.getElementById("node:b").style("outline-width")) * cy.zoom(), 1.5,
        "replacement geometry initializes outline metrics on new elements");
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  it("retains reader and selection outlines through an animated status update", async () => {
    const dom = installDom(new Map());
    const renderer = createRenderer(dom.host, TOKENS_DARK, { minimapCollapsed: true });
    try {
      const before = scene(0, "reader:status-wave");
      renderer.setScene(before);
      const state = initialState();
      state.selection = ["node:a"];
      renderer.applyView(computeView(before, state));
      renderer.setReaderSubject({ kind: "node", id: "node:a" });
      const after = scene(0, "reader:status-wave");
      after.nodes.get("node:a")!.status = "verified";
      const finished = renderer.applyDelta(after, { added: [], removed: [], changed: ["node:a"] });
      renderer.applyView(computeView(after, state));
      await new Promise((resolve) => setTimeout(resolve, 20));
      const cy = (cytoscapeContainer(dom.host) as HTMLElement & { _cyreg: { cy: cytoscape.Core } })._cyreg.cy;
      const node = cy.getElementById("node:a");
      assert.ok(node.hasClass("reader-subject") && node.hasClass("halo") && node.hasClass("xfade"));
      assert.equal(node.style("outline-width"), "0px", "status animation must not stack a native contour over the reader");
      await finished;
      assert.ok(node.hasClass("reader-subject") && node.hasClass("halo"));
      assert.equal(node.hasClass("xfade"), false);
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  it("updates a moving marked node without repainting unrelated node or structural marks", () => {
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(dom.host, palette, { minimapCollapsed: true });
    try {
      const snapshot = scene(0, "reader:node-motion");
      snapshot.nodes.set("node:b", { ...snapshot.nodes.get("node:a")!, label: "node:b", x: 300 });
      renderer.setScene(snapshot);
      renderer.setReaderSubject({ kind: "node", id: "node:a" });
      renderer.setReference("stage:a");
      const cy = (cytoscapeContainer(dom.host) as HTMLElement & { _cyreg: { cy: cytoscape.Core } })._cyreg.cy;
      dom.markStrokes.length = 0;
      cy.getElementById("node:b").position({ x: 320, y: 90 });
      assert.equal(dom.markStrokes.length, 0, "unmarked node motion must not repaint any outline");
      cy.getElementById("node:a").position({ x: 100, y: 90 });
      assert.ok(dom.markStrokes.length > 0);
      assert.ok(dom.markStrokes.every((stroke) => stroke.role === "reader-subject"),
        "moving the subject must not repaint the structural reference");

      renderer.setReaderSubject({ kind: "region", id: "goal:a" });
      renderer.setReference("node:b");
      dom.markStrokes.length = 0;
      cy.getElementById("node:a").position({ x: 110, y: 90 });
      assert.equal(dom.markStrokes.length, 0);
      cy.getElementById("node:b").position({ x: 340, y: 90 });
      assert.ok(dom.markStrokes.length > 0);
      assert.ok(dom.markStrokes.every((stroke) => stroke.role === "reference"),
        "moving the reference must not repaint the structural subject");
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  it("keeps subject/reference marks outside status borders without changing selection or camera", () => {
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(dom.host, palette, { minimapCollapsed: true });
    try {
      const snapshot = scene(1200, "reader:status");
      Object.assign(snapshot.nodes.get("node:a")!, {
        flagged: true, flagSource: "inherited", pendingProposals: [1],
      });
      renderer.setScene(snapshot);
      const cy = (cytoscapeContainer(dom.host) as HTMLElement & { _cyreg: { cy: cytoscape.Core } })._cyreg.cy;
      const node = cy.getElementById("node:a");
      const classes = node.classes();
      const border = { style: node.style("border-style"), width: node.style("border-width") };
      const camera = renderer.getCamera();
      const paths = dom.paintSnapshots.slice(-2).map(paint => paint.path);
      renderer.setReaderSubject({ kind: "node", id: "node:a" });
      renderer.setReference("node:a");
      assert.deepEqual(renderer.getCamera(), camera, "mark-only preview must leave the camera untouched");
      assert.deepEqual(dom.paintSnapshots.slice(-2).map(paint => paint.path), paths, "restoring contrast reuses accepted hierarchy paths");
      assert.deepEqual(node.classes().filter((name) => name !== "reader-subject"), classes);
      assert.deepEqual({ style: node.style("border-style"), width: node.style("border-width") }, border);
      assert.equal(node.style("border-color"), "rgb(187,34,51)", "the active inherited flag regains its full standing colour");
      assert.equal(node.hasClass("wb-hl"), false);
      assert.equal(node.selected(), false);

      const subjectPaint = dom.markStrokes.find((stroke) => stroke.role === "reader-subject" && stroke.composite === "source-over")!;
      const referencePaint = dom.markStrokes.find((stroke) => stroke.role === "reference" && stroke.composite === "source-over")!;
      const referenceMask = dom.markStrokes.find((stroke) => stroke.role === "reference" && stroke.composite === "destination-out")!;
      assert.equal(subjectPaint.color, palette["--pin-hi"]);
      assert.deepEqual(subjectPaint.dash, []);
      assert.equal(referencePaint.color, palette["--pin-hi"]);
      assert.deepEqual(referencePaint.dash, [8, 5]);
      assert.ok(referenceMask.width > subjectPaint.width, "reference sits outside the subject outline");
      assert.ok(referenceMask.width > Number.parseFloat(border.width), "status border is inside the erased gap");
      assert.equal(renderer.interactionMarks().referenceAnimating, false, "reduced motion is static from the first paint");

      const state = initialState();
      state.selection = ["node:a"];
      renderer.applyView(computeView(snapshot, state));
      assert.deepEqual(renderer.interactionMarks(), {
        readerSubject: { kind: "node", id: "node:a" }, reference: "node:a", referenceAnimating: false,
        referenceSubject: { kind: "node", id: "node:a" }, preview: null, previewAnimating: false,
      }, "copy selection/view changes must not take ownership of reader marks");
      renderer.setReaderSubject({ kind: "stage", id: "stage:a" });
      renderer.setViewportInsets({ right: 400 });
      assert.equal(renderer.revealReference("node:a"), true);
      assert.ok(renderer.getCamera().pan.x < camera.pan.x, "explicit reveal makes the offscreen target visible");
      assert.ok(renderer.getCamera().zoom <= camera.zoom);
      assert.deepEqual(renderer.interactionMarks().readerSubject, { kind: "stage", id: "stage:a" });
      renderer.restoreCamera(camera);
      assert.deepEqual(renderer.getCamera(), camera, "history restores exact rendered pan and zoom");
      const copy = renderer.getCamera();
      copy.pan.x = 9999;
      assert.deepEqual(renderer.getCamera(), camera, "camera snapshots must not expose mutable engine state");
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  it("retains valid marks across scene/theme updates and clears missing subjects", async () => {
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(dom.host, palette, { minimapCollapsed: true });
    try {
      renderer.setScene(scene(0, "reader:before"));
      renderer.setReaderSubject({ kind: "region", id: "goal:a" });
      renderer.setReference("stage:a");
      assert.ok(dom.markStrokes.some((stroke) => stroke.role === "reader-subject"), "Goal subject must have an outline");
      assert.ok(dom.markStrokes.some((stroke) => stroke.role === "reference"), "Stage prenode reference must have an outline");
      const moved = scene(240, "reader:after");
      await renderer.applyDelta(moved, { added: [], changed: [], removed: [] });
      assert.equal(renderer.interactionMarks().reference, "stage:a");
      renderer.setTheme({ ...palette, "--ink-soft": "#abcdef", "--pin-hi": "#fedcba" });
      const current = dom.markStrokes.filter((stroke) => stroke.composite === "source-over").slice(-2);
      assert.deepEqual(current.map((stroke) => stroke.color), ["#fedcba", "#fedcba"]);
      assert.ok((current[0].path as { points: Array<[number, number]> }).points.some(([x]) => x >= 240),
        "the retained Goal outline must follow the newly committed geometry");

      moved.drafts = [{ handle: "draft:a", description: "Uncurated", deps: [] }];
      renderer.setScene(moved);
      const beforeDraft = dom.markStrokes.length;
      renderer.setReaderSubject({ kind: "draft", id: "draft:a" });
      assert.equal(dom.markStrokes.length, beforeDraft, "list-only draft has no invented canvas outline");
      assert.deepEqual(renderer.interactionMarks().readerSubject, { kind: "draft", id: "draft:a" });
      const removed = scene(0, "reader:removed");
      removed.hierarchy.stages = [];
      renderer.setScene(removed);
      assert.deepEqual(renderer.interactionMarks(), { readerSubject: null, reference: null, referenceAnimating: false,
        referenceSubject: null, preview: null, previewAnimating: false });
      renderer.setReference("missing");
      assert.equal(renderer.interactionMarks().reference, null);
    } finally {
      renderer.destroy();
      assert.equal(dom.host.querySelector("[data-graph-emphasis]"), null);
      dom.restore();
    }
  });

  it("previews temporarily over the persistent reference without moving camera, reader, or copy selection", () => {
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(dom.host, palette, { minimapCollapsed: true });
    try {
      const snapshot = scene(0, "reader:preview");
      snapshot.nodes.set("node:b", { ...snapshot.nodes.get("node:a")!, label: "node:b", x: 300 });
      snapshot.drafts = [{ handle: "draft:a", description: "No placement", deps: [] }];
      renderer.setScene(snapshot);
      const state = initialState();
      state.selection = ["node:a"];
      renderer.applyView(computeView(snapshot, state));
      renderer.setReaderSubject({ kind: "node", id: "node:a" });
      renderer.setReference("stage:a");
      const camera = renderer.getCamera();
      const cy = (cytoscapeContainer(dom.host) as HTMLElement & { _cyreg: { cy: cytoscape.Core } })._cyreg.cy;
      const classes = cy.getElementById("node:a").classes();
      const hierarchyPaths = dom.paintSnapshots.slice(-2).map(paint => paint.path);
      dom.markStrokes.length = 0;
      renderer.setPreview({ kind: "node", id: "node:b" });
      assert.deepEqual(renderer.interactionMarks().preview, { kind: "node", id: "node:b" });
      assert.deepEqual(renderer.interactionMarks().referenceSubject, { kind: "stage", id: "stage:a" });
      assert.equal(renderer.interactionMarks().reference, "stage:a");
      assert.ok((dom.markStrokes.at(-1)!.path as { source: string }).source.includes("M"), "preview uses the node's outer outline");
      assert.deepEqual(renderer.getCamera(), camera);
      assert.deepEqual(renderer.interactionMarks().readerSubject, { kind: "node", id: "node:a" });
      assert.deepEqual(cy.getElementById("node:a").classes(), classes);
      assert.deepEqual(dom.paintSnapshots.slice(-2).map(paint => paint.path), hierarchyPaths,
        "temporary contrast changes reuse the published hierarchy geometry");
      renderer.setPreview(null);
      assert.equal(renderer.interactionMarks().preview, null);
      assert.ok((dom.markStrokes.at(-1)!.path as { points: Array<[number, number]> }).points.length > 0,
        "clearing preview restores the hierarchy reference contour");
      renderer.setPreview({ kind: "draft", id: "draft:a" });
      const count = dom.markStrokes.length;
      assert.equal(renderer.revealSubject({ kind: "draft", id: "draft:a" }), false);
      assert.equal(dom.markStrokes.length, count, "unplaced drafts have no invented locate geometry");
      assert.deepEqual(renderer.getCamera(), camera);
      renderer.setPreview({ kind: "node", id: "node:b" });
      const removedPreview = scene(0, "reader:preview-removed");
      renderer.setScene(removedPreview);
      assert.equal(renderer.interactionMarks().preview, null);
      assert.deepEqual(renderer.interactionMarks().referenceSubject, { kind: "stage", id: "stage:a" });
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  it("reveals nodes, Stages, and Goals in unobscured space without taking over the reader", () => {
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(dom.host, palette, { minimapCollapsed: true });
    try {
      const snapshot = scene(1200, "reader:reveal-subject");
      renderer.setScene(snapshot);
      renderer.setReaderSubject({ kind: "node", id: "node:a" });
      renderer.setViewportInsets({ right: 400, bottom: 400 });
      const before = renderer.getCamera();
      for (const subject of [{ kind: "node", id: "node:a" }, { kind: "stage", id: "stage:a" },
        { kind: "region", id: "goal:a" }] as const) {
        assert.equal(renderer.revealSubject(subject), true);
        const camera = renderer.getCamera();
        assert.ok(camera.zoom <= before.zoom);
        assert.equal(renderer.interactionMarks().referenceSubject, null);
        assert.equal(renderer.hasReference(), false, "navigation does not create a reference indication");
        assert.deepEqual(renderer.interactionMarks().readerSubject, { kind: "node", id: "node:a" });
        if (subject.kind !== "node") {
          const bounds = subject.kind === "stage" ? snapshot.hierarchy.stages[0].surface.bounds : snapshot.hierarchy.goals[0].surface.bounds;
          assert.ok(bounds.x0 * camera.zoom + camera.pan.x >= 24);
          assert.ok(bounds.x1 * camera.zoom + camera.pan.x <= 376);
          assert.ok(bounds.y0 * camera.zoom + camera.pan.y >= 24);
          assert.ok(bounds.y1 * camera.zoom + camera.pan.y <= 176);
        }
      }
      const camera = renderer.getCamera();
      assert.equal(renderer.revealSubject({ kind: "node", id: "missing" }), false);
      assert.deepEqual(renderer.getCamera(), camera);
      renderer.setPreview({ kind: "node", id: "node:a" });
      renderer.setPreview(null);
      renderer.setReference("stage:a");
      assert.equal(renderer.hasReference(), true);
      renderer.revealSubject({ kind: "node", id: "node:a" });
      assert.deepEqual(renderer.interactionMarks().referenceSubject, { kind: "stage", id: "stage:a" },
        "camera framing does not own indication lifecycle");
      const readback = renderer.interactionMarks();
      readback.referenceSubject!.id = "mutated";
      assert.equal(renderer.interactionMarks().referenceSubject!.id, "stage:a");
      renderer.setReference(null);
      assert.equal(renderer.hasReference(), false);
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  it("reuses viewport label buttons through camera changes and exposes their rendered positions", () => {
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(dom.host, palette, { minimapCollapsed: true });
    try {
      renderer.setScene(scene(0, "reader:viewport-context"));
      renderer.setCamera({ x: 80, y: 150 }, 3);
      const first = renderer.viewportContextLabels();
      assert.ok(first.labels.some((label) => label.kind === "goal"));
      assert.ok(first.labels.some((label) => label.kind === "stage"));
      const goal = dom.host.querySelector<HTMLButtonElement>('button[data-context-kind="goal"]')!;
      assert.equal(goal.textContent, "Goal A", "authored name without an extra type prefix");
      const stage = dom.host.querySelector<HTMLButtonElement>('button[data-context-kind="stage"]')!;
      assert.notEqual(goal.style.fontSize, stage.style.fontSize, "hierarchy uses typography instead of extra title borders");
      assert.notEqual(goal.style.fontWeight, stage.style.fontWeight);
      for (const [kind, button] of [["goal", goal], ["stage", stage]] as const) {
        assert.equal(button.style.fontSize, `${hierarchyTitleSize(kind)}px`);
        assert.equal(button.style.fontWeight, String(hierarchyTitleWeight(kind)));
      }
      renderer.setReaderSubject({ kind: "region", id: "goal:a" });
      assert.equal(goal.style.color, "rgb(52, 86, 170)");
      renderer.setReaderSubject({ kind: "stage", id: "stage:a" });
      assert.notEqual(goal.style.color, "rgb(52, 86, 170)");
      assert.equal(stage.style.color, "rgb(52, 86, 170)");
      renderer.setReaderSubject(null);
      const events: unknown[] = [];
      renderer.on((event) => events.push(event));
      goal.click();
      assert.deepEqual(events, [{ kind: "click-hierarchy", surface: "goal", id: "goal:a",
        hitId: "hierarchy:goal:goal:a", shift: false, ctrl: false }]);
      renderer.setCamera({ x: 1000, y: 1000 }, 3);
      assert.equal(goal.hidden, true);
      renderer.setCamera({ x: 80, y: 150 }, 3);
      assert.equal(dom.host.querySelector('button[data-context-kind="goal"]'), goal, "camera frames reuse stable IDs' DOM");
      assert.equal(goal.hidden, false);
      const camera = renderer.getCamera();
      renderer.setViewportInsets({ right: 350, bottom: 180 });
      assert.deepEqual(renderer.getCamera(), camera, "docking/context alone never pans");
      for (const label of renderer.viewportContextLabels().labels) {
        assert.ok(label.bounds.x1 <= 442 && label.bounds.y1 <= 412);
      }
      const readback = renderer.viewportContextLabels();
      readback.labels[0].bounds.x0 = -999;
      assert.notEqual(renderer.viewportContextLabels().labels[0].bounds.x0, -999);
      renderer.setTheme({ ...palette, "--canvas": "#123456" });
      assert.equal(goal.style.background, "rgb(18, 52, 86)");
    } finally {
      renderer.destroy();
      assert.equal(dom.host.querySelector("[data-viewport-context]"), null);
      dom.restore();
    }
  });

  it("fades only attached-label backings and keeps overflow entries independent of zoom", async () => {
    const goalHeader = "rgba(17, 34, 51, 0.42)";
    const stageHeader = "rgba(68, 85, 102, 0.63)";
    const theme = { ...palette,
      "--hierarchy-goal-header-fill": goalHeader,
      "--hierarchy-stage-header-fill": stageHeader,
    };
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(dom.host, theme, { minimapCollapsed: true });
    try {
      const snapshot = scene(0, "reader:context-backing-emphasis");
      const baseGoal = snapshot.hierarchy.goals[0];
      snapshot.hierarchy.goals.push(...Array.from({ length: 12 }, (_, index) => ({
        ...baseGoal, id: `goal:overflow-${index}`, title: `Extra goal ${index}`, stageIds: [],
      })));
      snapshot.hierarchy.hierarchyIdentity = "reader:context-backing-emphasis:many-goals";
      renderer.setScene(snapshot);
      renderer.setCamera({ x: 80, y: 150 }, 3);

      const goal = dom.host.querySelector<HTMLButtonElement>('button[data-context-id="goal:a"]')!;
      const stage = dom.host.querySelector<HTMLButtonElement>('button[data-context-id="stage:a"]');
      assert.ok(goal && !goal.hidden, "the fitting Goal gets an attached label");
      assert.ok(stage, "the Stage label is also placed or retained for overflow");
      const labels = renderer.viewportContextLabels();
      assert.ok(labels.overflow.length > 0, "extra visible names are represented in overflow");

      const scales = prepareHierarchyScales(snapshot.hierarchy.goals, snapshot.hierarchy.stages);
      const goalStrength = String(hierarchyEmphasis(scales.get("goal:goal:a")!, 3).headerAlpha);
      assert.equal(goal.style.getPropertyValue("--context-header-ink"), goalHeader,
        "the attached backing retains the authored alpha color");
      assert.equal(goal.style.getPropertyValue("--context-header-strength"), goalStrength,
        "the backing strength follows the hierarchy header policy");
      const stageStrength = String(hierarchyEmphasis(scales.get("stage:stage:a")!, 3).headerAlpha);
      assert.equal(stage!.style.getPropertyValue("--context-header-ink"), stageHeader,
        "Stage backing keeps its own authored alpha color");
      assert.equal(stage!.style.getPropertyValue("--context-header-strength"), stageStrength,
        "Stage backing uses the same emphasis policy");
      assert.equal(goal.style.opacity, "", "the attached name itself keeps its normal text opacity");
      const contextCss = dom.host.querySelector("[data-viewport-context] > style")!.textContent!;
      assert.match(contextCss, /\[data-viewport-context\]\s*>\s*button::before/,
        "the emphasis rule applies to the attached-label backing");
      assert.match(contextCss, /background:\s*var\(--context-header-ink\);\s*opacity:\s*var\(--context-header-strength/,
        "alpha is applied to a separate backing layer");

      const firstTransform = goal.style.transform;
      renderer.setCamera({ x: 90, y: 160 }, 3);
      assert.equal(goal.hidden, false);
      assert.notEqual(goal.style.transform, firstTransform, "pan updates the label position");
      assert.equal(goal.style.getPropertyValue("--context-header-ink"), goalHeader);
      assert.equal(goal.style.getPropertyValue("--context-header-strength"), goalStrength,
        "pan does not change zoom emphasis");

      const disclosure = dom.host.querySelector<HTMLDetailsElement>("[data-viewport-context] details")!;
      disclosure.open = true;
      await new Promise((resolve) => setTimeout(resolve, 0));
      const overflowItem = renderer.viewportContextLabels().overflow[0];
      const overflowButton = [...disclosure.querySelectorAll<HTMLButtonElement>("button[data-context-id]")]
        .find((button) => button.dataset.contextId === overflowItem.id);
      assert.ok(overflowButton, "the overflow list exposes a hidden visible name");
      assert.equal(overflowButton.parentElement?.parentElement, disclosure,
        "overflow names remain inside the disclosure list");
      assert.equal(overflowButton.style.getPropertyValue("--context-header-ink"), "");
      assert.equal(overflowButton.style.getPropertyValue("--context-header-strength"), "",
        "overflow entries keep their ordinary menu presentation");
      assert.equal(overflowButton.style.opacity, "", "overflow text opacity is unchanged");
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  function overflowingContextScene(layoutIdentity: string): Scene {
    const snapshot = scene(0, layoutIdentity);
    const baseGoal = snapshot.hierarchy.goals[0];
    snapshot.hierarchy.goals.push(...Array.from({ length: 12 }, (_, index) => ({
      ...baseGoal, id: `goal:overflow-${index}`, title: `Extra goal ${index}`, stageIds: [],
    })));
    return snapshot;
  }

  it("previews overflow names on pointer and keyboard focus, restoring the external preview and reference", async () => {
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(dom.host, palette, { minimapCollapsed: true });
    try {
      const snapshot = overflowingContextScene("reader:overflow-preview");
      renderer.setScene(snapshot);
      renderer.setCamera({ x: 80, y: 150 }, 3);
      const state = initialState();
      state.selection = ["node:a"];
      renderer.applyView(computeView(snapshot, state));
      renderer.setReaderSubject({ kind: "node", id: "node:a" });
      renderer.setReference("stage:a");
      const referencePath = dom.markStrokes.at(-1)!.path;
      renderer.setPreview({ kind: "node", id: "node:a" });
      const externalPreviewPath = dom.markStrokes.at(-1)!.path;
      const camera = renderer.getCamera();
      const cy = (cytoscapeContainer(dom.host) as HTMLElement & { _cyreg: { cy: cytoscape.Core } })._cyreg.cy;
      const classes = cy.getElementById("node:a").classes();
      const disclosure = dom.host.querySelector<HTMLDetailsElement>("[data-viewport-context] details")!;
      disclosure.open = true;
      await new Promise((resolve) => setTimeout(resolve, 0));
      const view = dom.host.ownerDocument.defaultView!;
      const items = renderer.viewportContextLabels().overflow;
      const buttons = [...disclosure.querySelectorAll<HTMLButtonElement>("button[data-context-id]")];
      const goalItem = items.find((item) => item.kind === "goal")!;
      const goal = buttons.find((button) => button.dataset.contextId === goalItem.id)!;
      const stageItem = items.find((item) => item.kind === "stage")!;
      assert.ok(stageItem, "both levels remain available when the attached-label budget is full");
      const stage = buttons.find((button) => button.dataset.contextId === stageItem.id)!;

      goal.dispatchEvent(new view.Event("pointerenter"));
      assert.deepEqual(renderer.interactionMarks().preview, { kind: "region", id: goalItem.id });
      const mark = dom.markStrokes.at(-2)!;
      assert.equal(mark.role, "reference");
      assert.equal(mark.composite, "source-over");
      assert.deepEqual(mark.dash, [8 / camera.zoom, 5 / camera.zoom]);
      assert.notEqual(mark.path, externalPreviewPath);
      assert.ok((mark.path as { points: unknown[] }).points.length > 0, "the dashed mark follows the actual Goal contour");
      assert.deepEqual(renderer.interactionMarks().referenceSubject, { kind: "stage", id: "stage:a" });
      assert.equal(renderer.interactionMarks().reference, "stage:a");
      assert.deepEqual(renderer.interactionMarks().readerSubject, { kind: "node", id: "node:a" });
      assert.deepEqual(renderer.getCamera(), camera);
      assert.deepEqual(cy.getElementById("node:a").classes(), classes);

      goal.dispatchEvent(new view.Event("pointerleave"));
      assert.deepEqual(renderer.interactionMarks().preview, { kind: "node", id: "node:a" });
      assert.deepEqual(dom.markStrokes.at(-1)!.path, externalPreviewPath);
      stage.focus();
      assert.deepEqual(renderer.interactionMarks().preview, { kind: "stage", id: stageItem.id });
      goal.dispatchEvent(new view.Event("pointerleave"));
      assert.deepEqual(renderer.interactionMarks().preview, { kind: "stage", id: stageItem.id },
        "a delayed leave from another entry cannot clear the new preview");
      stage.blur();
      assert.deepEqual(renderer.interactionMarks().preview, { kind: "node", id: "node:a" });
      assert.deepEqual(dom.markStrokes.at(-1)!.path, externalPreviewPath);
      renderer.setPreview(null);
      assert.equal(renderer.interactionMarks().preview, null);
      assert.equal(dom.markStrokes.at(-1)!.path, referencePath, "the persistent reference survives both temporary preview owners");
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  it("clears overflow previews on closing, Escape and activation without moving the camera", async () => {
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(dom.host, palette, { minimapCollapsed: true });
    try {
      renderer.setScene(overflowingContextScene("reader:overflow-dismissal"));
      renderer.setCamera({ x: 80, y: 150 }, 3);
      renderer.setReference("node:a");
      const referencePath = dom.markStrokes.at(-1)!.path;
      const camera = renderer.getCamera();
      const disclosure = dom.host.querySelector<HTMLDetailsElement>("[data-viewport-context] details")!;
      const view = dom.host.ownerDocument.defaultView!;
      const open = async (): Promise<HTMLButtonElement> => {
        disclosure.open = true;
        await new Promise((resolve) => setTimeout(resolve, 0));
        const button = disclosure.querySelector<HTMLButtonElement>("button[data-context-id]:not([hidden])")!;
        button.dispatchEvent(new view.Event("pointerenter"));
        assert.ok(renderer.interactionMarks().preview);
        return button;
      };

      await open();
      disclosure.open = false;
      await new Promise((resolve) => setTimeout(resolve, 0));
      assert.equal(renderer.interactionMarks().preview, null);
      assert.deepEqual(dom.markStrokes.at(-1)!.path, referencePath);
      const focused = await open();
      focused.focus();
      focused.dispatchEvent(new view.KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
      assert.equal(disclosure.open, false);
      assert.equal(renderer.interactionMarks().preview, null);
      assert.equal(dom.host.ownerDocument.activeElement, disclosure.querySelector("summary"));
      assert.deepEqual(dom.markStrokes.at(-1)!.path, referencePath);

      const button = await open();
      const events: unknown[] = [];
      renderer.on((event) => {
        events.push(event);
        assert.equal(disclosure.open, false, "activation closes the disclosure before opening the reader");
        assert.equal(renderer.interactionMarks().preview, null, "activation clears its temporary preview before dispatch");
      });
      button.dispatchEvent(new view.MouseEvent("click", { bubbles: true, shiftKey: true, ctrlKey: true }));
      assert.deepEqual(events, [{ kind: "click-hierarchy", surface: button.dataset.contextKind,
        id: button.dataset.contextId, hitId: `hierarchy:${button.dataset.contextKind}:${button.dataset.contextId}`,
        shift: true, ctrl: true }]);
      assert.equal(renderer.interactionMarks().preview, null);
      assert.deepEqual(dom.markStrokes.at(-1)!.path, referencePath);
      assert.deepEqual(renderer.getCamera(), camera);
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  it("clears an overflow preview when panning or scene replacement removes its menu entry", async () => {
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(dom.host, palette, { minimapCollapsed: true });
    try {
      renderer.setScene(overflowingContextScene("reader:overflow-removal"));
      renderer.setCamera({ x: 80, y: 150 }, 3);
      renderer.setReference("node:a");
      renderer.setPreview({ kind: "stage", id: "stage:a" });
      const externalPath = dom.markStrokes.at(-1)!.path;
      const disclosure = dom.host.querySelector<HTMLDetailsElement>("[data-viewport-context] details")!;
      disclosure.open = true;
      await new Promise((resolve) => setTimeout(resolve, 0));
      const view = dom.host.ownerDocument.defaultView!;
      const button = disclosure.querySelector<HTMLButtonElement>('button[data-context-kind="goal"]:not([hidden])')!;
      button.dispatchEvent(new view.Event("pointerenter"));
      assert.deepEqual(renderer.interactionMarks().preview, { kind: "region", id: button.dataset.contextId });
      renderer.setCamera({ x: 1000, y: 1000 }, 3);
      assert.equal(renderer.viewportContextLabels().overflow.length, 0);
      assert.deepEqual(renderer.interactionMarks().preview, { kind: "stage", id: "stage:a" });
      assert.equal(dom.markStrokes.at(-1)!.path, externalPath);
      renderer.setCamera({ x: 80, y: 150 }, 3);
      assert.equal(button.hidden, false);
      button.dispatchEvent(new view.Event("pointerenter"));
      const replacement = overflowingContextScene("reader:overflow-item-removed");
      replacement.hierarchy.goals = replacement.hierarchy.goals.filter((goal) => goal.id !== button.dataset.contextId);
      renderer.setScene(replacement);
      assert.equal(button.isConnected, false);
      assert.equal(renderer.viewportContextLabels().overflow.some((item) => item.id === button.dataset.contextId), false);
      assert.deepEqual(renderer.interactionMarks().preview, { kind: "stage", id: "stage:a" });
      assert.deepEqual(renderer.interactionMarks().referenceSubject, { kind: "node", id: "node:a" });
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  it("replaces original titles in the same camera or reader-inset paint as their floating labels", () => {
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(dom.host, palette, { minimapCollapsed: true });
    try {
      renderer.setScene(scene(0, "reader:single-title"));
      const checkTitles = (change: () => void): void => {
        dom.paintedText.length = 0;
        change();
        const labels = renderer.viewportContextLabels().labels;
        for (const title of ["Goal A", "Stage a"]) {
          const floating = labels.some((item) => item.text === title);
          assert.equal(dom.paintedText.includes(title), !floating, `${title} must have exactly one title source`);
        }
      };
      checkTitles(() => renderer.setCamera({ x: 80, y: 70 }, 1));
      assert.equal(renderer.viewportContextLabels().labels.length, 0, "original headers fit at this camera");
      checkTitles(() => renderer.setCamera({ x: 80, y: 150 }, 3));
      assert.equal(renderer.viewportContextLabels().labels.length, 2, "both original headers are above the viewport");
      checkTitles(() => renderer.setCamera({ x: 80, y: 70 }, 1));
      checkTitles(() => renderer.setViewportInsets({ right: 420 }));
      checkTitles(() => renderer.setViewportInsets({ right: 0 }));
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  it("frames navigation and Fit inside either reader dock without moving on docking alone", () => {
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(dom.host, palette, { minimapCollapsed: true });
    try {
      const snapshot = scene(1200, "reader:docking-camera");
      renderer.setScene(snapshot);
      const node = snapshot.nodes.get("node:a")!;
      for (const insets of [{ right: 380, bottom: 0 }, { right: 0, bottom: 320 }]) {
        const before = renderer.getCamera();
        renderer.setViewportInsets(insets);
        assert.deepEqual(renderer.getCamera(), before);
        const center = { x: (800 - insets.right) / 2, y: (600 - insets.bottom) / 2 };
        renderer.focus(node.label);
        let camera = renderer.getCamera();
        assert.equal(node.x * camera.zoom + camera.pan.x, center.x);
        assert.equal(node.y * camera.zoom + camera.pan.y, center.y);
        renderer.setCamera({ x: 60, y: 90 }, 1);
        camera = renderer.getCamera();
        assert.deepEqual(camera.pan, { x: center.x - 60, y: center.y - 90 });
        renderer.fit();
        camera = renderer.getCamera();
        const bounds = snapshot.bounds;
        assert.ok(bounds.x0 * camera.zoom + camera.pan.x >= 39.99);
        assert.ok(bounds.x1 * camera.zoom + camera.pan.x <= 800 - insets.right - 39.99);
        assert.ok(bounds.y0 * camera.zoom + camera.pan.y >= 39.99);
        assert.ok(bounds.y1 * camera.zoom + camera.pan.y <= 600 - insets.bottom - 39.99);
      }
      // Small available canvases can shrink the map's CSS box; clicks still
      // use its intrinsic drawing space and target the uncovered canvas centre.
      const minimap = dom.host.querySelector<HTMLCanvasElement>("#graph-minimap")!;
      minimap.getBoundingClientRect = () => ({ x: 10, y: 20, left: 10, top: 20,
        right: 85, bottom: 105, width: 75, height: 85, toJSON() {} });
      const world = toWorld(snapshot, 100, 60);
      minimap.dispatchEvent(new window.MouseEvent("click", { clientX: 60, clientY: 50 }));
      const camera = renderer.getCamera();
      assert.ok(Math.abs(world.x * camera.zoom + camera.pan.x - 400) < 1e-6);
      assert.ok(Math.abs(world.y * camera.zoom + camera.pan.y - 140) < 1e-6);
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  it("paints full humanized titles with adaptive screen fonts through camera, scene, and theme updates", () => {
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(dom.host, palette, { minimapCollapsed: true });
    try {
      const snapshot = scene(0, "reader:label-metrics");
      const label = "FULL_HUMANIZED_NODE_TITLE";
      const node = { ...snapshot.nodes.get("node:a")!, label, lines: ["Prewrapped…"],
        x: 200, y: 150, w: 180, h: 52, edgeless: false };
      snapshot.nodes = new Map([[label, node]]);
      renderer.setScene(snapshot);
      const cy = (cytoscapeContainer(dom.host) as HTMLElement & { _cyreg: { cy: cytoscape.Core } })._cyreg.cy;
      const paint = () => {
        dom.nodeLabelPaints.length = 0;
        cy.emit("render");
        const labels = renderer.nodeLabels().labels;
        assert.deepEqual(dom.nodeLabelPaints.map((item) => item.text), labels.flatMap((item) => item.lines),
          "readback describes the latest actual label paint");
        return labels;
      };
      renderer.setCamera({ x: 200, y: 150 }, 2);
      const full = paint()[0];
      assert.equal(full.text, "Full humanized node title");
      assert.equal(full.lines.join(" "), full.text, "layout input comes from the complete title, not SceneNode.lines");
      assert.equal(full.truncated, false);
      assert.equal(full.fontPx, 12, "screen font stops growing at its maximum");
      assert.ok(dom.nodeLabelPaints.every((item) => item.font.includes(`12px ${GRAPH_LABEL_FONT_FAMILY}`)));
      assert.equal(cy.getElementById(label).style("label"), "", "native text cannot duplicate the overlay");
      renderer.setCamera({ x: 200, y: 150 }, 0.35);
      const short = paint()[0];
      assert.equal(short.fontPx, 9, "a fitting shortened title remains readable at the font floor");
      assert.equal(short.truncated, true);
      assert.ok(short.lines.length <= 2 && short.lines.at(-1)!.endsWith("…"));
      assert.ok(short.lines.every((line) => !line.includes("Prewrapped")));
      renderer.setCamera({ x: 200, y: 150 }, 0.2);
      assert.deepEqual(paint(), [], "a card too short for the minimum font paints no label");
      renderer.setCamera({ x: 200, y: 150 }, 1);
      renderer.setTheme({ ...palette, "--ink": "#123456" });
      paint();
      assert.ok(dom.nodeLabelPaints.length > 0);
      assert.ok(dom.nodeLabelPaints.every((item) => item.color === "#123456"), "theme changes reach the canvas paint");
      const expanded = { ...snapshot, nodes: new Map([[label, { ...node, w: 300 }]]) };
      renderer.applyDelta(expanded, { added: [], changed: [label], removed: [] });
      const updated = paint()[0];
      assert.equal(updated.bounds.x1 - updated.bounds.x0, 300, "delta geometry reaches label fit at unchanged camera");
      const copy = renderer.nodeLabels();
      copy.labels[0].lines[0] = "mutated";
      copy.labels[0].bounds.x0 = -999;
      assert.notEqual(renderer.nodeLabels().labels[0].lines[0], "mutated");
      assert.notEqual(renderer.nodeLabels().labels[0].bounds.x0, -999);
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  it("tracks current Cytoscape positions and opacity at the render boundary", () => {
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(dom.host, palette, { minimapCollapsed: true });
    try {
      const snapshot = scene(0, "reader:label-live-paint");
      const node = snapshot.nodes.get("node:a")!;
      node.w = 180;
      node.h = 52;
      node.edgeless = false;
      renderer.setScene(snapshot);
      renderer.setCamera({ x: 200, y: 150 }, 1);
      const cy = (cytoscapeContainer(dom.host) as HTMLElement & { _cyreg: { cy: cytoscape.Core } })._cyreg.cy;
      const element = cy.getElementById(node.label);
      element.position({ x: 320, y: 180 });
      element.style("opacity", 0.37);
      cy.emit("render");
      const actual = renderer.nodeLabels().labels[0];
      const camera = renderer.getCamera();
      assert.equal((actual.bounds.x0 + actual.bounds.x1) / 2, 320 * camera.zoom + camera.pan.x);
      assert.equal((actual.bounds.y0 + actual.bounds.y1) / 2, 180 * camera.zoom + camera.pan.y);
      assert.equal(actual.opacity, 0.37, "label opacity follows live insertion/fade opacity");
      assert.equal(dom.nodeLabelPaints.at(-1)!.alpha, 0.37);
      element.removeStyle("opacity");
      renderer.applyView(computeView(snapshot, { ...initialState(), lens: "flags" }));
      cy.emit("render");
      assert.equal(renderer.nodeLabels().labels[0].opacity, element.effectiveOpacity(), "view dimming reaches label paint");
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  it("reveals full hovered titles and restores reader-label contrast without a zoom event", () => {
    const dom = installDom(new Map(), true);
    const renderer = createRenderer(dom.host, palette, { minimapCollapsed: true });
    try {
      const snapshot = scene(0, "reader:label-tooltip");
      const label = "LONG_NODE_TITLE_WITH_A_COMPLETE_RETAINED_SUFFIX";
      snapshot.nodes = new Map([[label, { ...snapshot.nodes.get("node:a")!, label, lines: ["Long…"],
        w: 180, h: 52, edgeless: false, status: "verified" }]]);
      renderer.setScene(snapshot);
      renderer.setCamera({ x: 60, y: 85 }, 0.35);
      const cy = (cytoscapeContainer(dom.host) as HTMLElement & { _cyreg: { cy: cytoscape.Core } })._cyreg.cy;
      cy.emit("render");
      const resting = renderer.nodeLabels().labels[0];
      assert.ok(resting.truncated && resting.opacity > 0 && resting.opacity < 1);
      assert.equal(renderer.nodeLabels().tooltip, null);
      renderer.setReference(label);
      cy.emit("render");
      assert.equal(renderer.nodeLabels().labels[0].opacity, 1, "reference restores label contrast at unchanged zoom");
      renderer.setReference(null);
      renderer.setPreview({ kind: "node", id: label });
      cy.emit("render");
      assert.equal(renderer.nodeLabels().labels[0].opacity, 1, "preview restores label contrast at unchanged zoom");
      renderer.setPreview(null);
      cy.getElementById(label).emit("mouseover");
      renderer.applyView(computeView(snapshot, { ...initialState(), hovered: label }));
      cy.emit("render");
      const hovered = renderer.nodeLabels();
      assert.equal(hovered.labels[0].opacity, 1, "priority removes the reveal fade at unchanged zoom");
      assert.equal(hovered.tooltip?.text, "Long node title with a complete retained suffix");
      assert.equal(dom.host.querySelector("[data-graph-node-label-tooltip]")?.textContent, hovered.tooltip?.text);
      cy.pan({ x: cy.pan().x - 150, y: cy.pan().y - 180 });
      // Camera movement clears pointer hover; restore the actual hover on the
      // card partially visible beside the reader before changing only insets.
      cy.getElementById(label).emit("mouseover");
      renderer.setViewportInsets({ right: 550, bottom: 475 });
      cy.emit("render");
      const clamped = renderer.nodeLabels().tooltip;
      assert.ok(clamped && clamped.bounds.x1 <= 250 && clamped.bounds.y1 <= 125,
        "tooltip stays inside the visible canvas after a reader-inset change");
      renderer.setViewportInsets({ right: 0, bottom: 0 });
      cy.getElementById(label).emit("mouseout");
      renderer.applyView(computeView(snapshot, initialState()));
      renderer.setReaderSubject({ kind: "node", id: label });
      cy.emit("render");
      assert.equal(renderer.nodeLabels().labels[0].opacity, 1);
      assert.equal(dom.nodeLabelPaints.at(-1)!.color, palette["--pin-hi"], "reader title uses reader ink");
      assert.equal(renderer.nodeLabels().tooltip, null, "clearing hover removes the tooltip while retaining reader emphasis");
      renderer.setReaderSubject(null);
      cy.emit("render");
      assert.equal(renderer.nodeLabels().labels[0].opacity, resting.opacity);
    } finally {
      renderer.destroy();
      dom.restore();
    }
  });

  it("animates only the reference overlay for three seconds, then leaves a static outline", () => {
    const dom = installDom(new Map());
    const previousRaf = globalThis.requestAnimationFrame;
    const previousCancel = globalThis.cancelAnimationFrame;
    const previousNow = performance.now;
    let time = 100;
    let nextId = 0;
    const pending = new Map<number, FrameRequestCallback>();
    Object.defineProperty(performance, "now", { configurable: true, value: () => time });
    globalThis.requestAnimationFrame = (callback) => {
      pending.set(++nextId, callback);
      return nextId;
    };
    globalThis.cancelAnimationFrame = (id) => { pending.delete(id); };
    const renderer = createRenderer(dom.host, palette, { minimapCollapsed: true });
    const step = (at: number): void => {
      time = at;
      const callbacks = [...pending.values()];
      pending.clear();
      for (const callback of callbacks) callback(at);
    };
    try {
      renderer.setScene(scene(0, "reader:motion"));
      renderer.setReaderSubject({ kind: "node", id: "node:a" });
      renderer.setReference("stage:a");
      const hierarchyPaints = dom.paintSnapshots.length;
      const subjectPaints = dom.markStrokes.filter((stroke) => stroke.role === "reader-subject").length;
      assert.equal(renderer.interactionMarks().referenceAnimating, true);
      step(1500);
      assert.equal(renderer.interactionMarks().referenceAnimating, true);
      assert.ok(dom.markStrokes.some((stroke) => stroke.role === "reference" && stroke.offset !== 0));
      assert.equal(dom.paintSnapshots.length, hierarchyPaints, "reference frames must not repaint native wires/hierarchy");
      assert.equal(dom.markStrokes.filter((stroke) => stroke.role === "reader-subject").length, subjectPaints);
      step(3100);
      assert.equal(renderer.interactionMarks().referenceAnimating, false);
      assert.equal(renderer.interactionMarks().reference, "stage:a", "settling keeps the reference marked");
      const settledPaints = dom.markStrokes.length;
      step(5000);
      assert.equal(dom.markStrokes.length, settledPaints, "settled reference must not retain a repaint loop");
      renderer.setPreview({ kind: "region", id: "goal:a" });
      const previewPaints = dom.paintSnapshots.length;
      assert.equal(renderer.interactionMarks().referenceAnimating, false);
      assert.equal(renderer.interactionMarks().previewAnimating, true);
      step(6500);
      renderer.setPreview({ kind: "region", id: "goal:a" });
      step(8000);
      assert.equal(renderer.interactionMarks().previewAnimating, false, "repeating a preview must not restart its motion budget");
      assert.equal(dom.paintSnapshots.length, previewPaints, "preview animation frames repaint only the reference overlay");
      renderer.setPreview(null);
      assert.equal(renderer.interactionMarks().reference, "stage:a");
      assert.equal(renderer.interactionMarks().referenceAnimating, false, "restoring an old reference keeps its bounded motion elapsed");
      renderer.setReference("node:a");
      renderer.setReference(null);
      step(8100);
      assert.equal(renderer.interactionMarks().referenceAnimating, false);
      assert.equal(renderer.interactionMarks().reference, null);
    } finally {
      renderer.destroy();
      globalThis.requestAnimationFrame = previousRaf;
      globalThis.cancelAnimationFrame = previousCancel;
      Object.defineProperty(performance, "now", { configurable: true, value: previousNow });
      dom.restore();
    }
  });
});

interface CapturedHandler {
  events: string;
  selector?: string;
  handler: (event: unknown) => void;
}

/**
 * Record every `cy.on(...)` registration the renderer makes, so a hover can be
 * driven without a real pointer: jsdom has no layout, so cytoscape's own
 * hit-testing never fires the events these handlers hang off.
 */
function captureCyHandlers(): { captured: CapturedHandler[]; restore(): void } {
  const scratch = cytoscape({ elements: [] });
  const corePrototype = Object.getPrototypeOf(scratch) as {
    on: (...args: unknown[]) => unknown;
  };
  scratch.destroy();
  const originalOn = corePrototype.on;
  const captured: CapturedHandler[] = [];
  corePrototype.on = function (this: unknown, ...args: unknown[]): unknown {
    const [events, second, third] = args;
    const handler = typeof second === "function" ? second : third;
    if (typeof events === "string" && typeof handler === "function") {
      captured.push({
        events,
        selector: typeof second === "string" ? second : undefined,
        handler: handler as (event: unknown) => void,
      });
    }
    return originalOn.apply(this, args);
  };
  return {
    captured,
    restore: () => {
      corePrototype.on = originalOn;
    },
  };
}

function fire(captured: CapturedHandler[], events: string, selector?: string): void {
  const entry = captured.find((c) => c.events === events && c.selector === selector);
  assert.ok(entry, `no cytoscape handler registered for ${events} ${selector ?? ""}`);
  entry!.handler({
    target: { hasClass: () => false, id: () => "node:a" },
    position: { x: 0, y: 0 },
  });
}

/** The element cytoscape rendered into: the child of `host` holding its canvases. */
function cytoscapeContainer(host: HTMLElement): HTMLElement {
  const layer = host.querySelector("canvas[data-id]");
  assert.ok(layer, "cytoscape rendered no canvas layer — the fixture is stale");
  let element = layer!.parentElement!;
  while (element.parentElement && element.parentElement !== host) {
    element = element.parentElement;
  }
  return element;
}

function inlineCursors(host: HTMLElement): string[] {
  return [...host.querySelectorAll("*")]
    .map((element) => (element as HTMLElement).style?.cursor ?? "")
    .filter((cursor) => cursor !== "");
}

describe("adapter hover cursor", () => {
  // Regression shape: cytoscape observes its container's style attribute (a
  // MutationObserver feeding its debounced onResize), so a cursor write there
  // emitted a resize ~80 ms later and the pan/zoom/resize handler cleared the
  // hover it had just applied — the cursor alternated arrow/hand at entry. The
  // fix moved every cursor write to the outer host; nothing but a manual
  // headless-browser run pinned it. jsdom cannot observe the flicker, but it
  // can hold the property the flicker came from: the hover path leaves
  // cytoscape's container's style untouched.
  it("writes the hover cursor on the outer host, never inside it", () => {
    const dom = installDom(new Map());
    const probe = captureCyHandlers();
    let renderer: ReturnType<typeof createRenderer> | undefined;
    try {
      renderer = createRenderer(
        dom.host,
        new Proxy({}, { get: () => "#888888" }) as Record<string, string>,
        { minimapCollapsed: true },
      );
      const cyHost = cytoscapeContainer(dom.host);
      const before = cyHost.getAttribute("style");

      fire(probe.captured, "mouseover", "node");
      assert.equal(dom.host.style.cursor, "pointer");
      assert.equal(cyHost.getAttribute("style"), before);
      assert.deepEqual(inlineCursors(cyHost), []);

      fire(probe.captured, "mouseout", "node");
      assert.equal(dom.host.style.cursor, "");
      assert.equal(cyHost.getAttribute("style"), before);
      assert.deepEqual(inlineCursors(cyHost), []);

      // The clear path the resize used to reach: it must not write inside
      // either, or the loop closes again from the other side.
      fire(probe.captured, "mouseover", "node");
      fire(probe.captured, "viewport resize");
      assert.equal(dom.host.style.cursor, "");
      assert.equal(cyHost.getAttribute("style"), before);
      assert.deepEqual(inlineCursors(cyHost), []);
    } finally {
      probe.restore();
      renderer?.destroy();
      dom.restore();
    }
  });
});
