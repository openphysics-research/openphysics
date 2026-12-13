import { strict as assert } from "node:assert";
import { describe, it } from "node:test";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawnSync } from "node:child_process";
import { buildSync } from "esbuild";

import { nativeEdgeAppearance, nativeEdgePoints, sceneGeometryChanged } from "../webview/graph/adapter";
import type { EdgeView } from "../webview/graph/policy";
import type { Scene, SceneEdge, SceneNode } from "../webview/graph/scene";

const tokens = {
  "--edge": "#112233", "--edge-soft": "#445566", "--pin-lo": "#336699",
  "--pin-hi": "#ff0000", "--hov-lo": "#669933", "--hov-hi": "#339966", "--bad": "#cc00cc",
};
function node(label: string, x: number, y: number, layer: number): SceneNode {
  return {
    label, x, y, layer, w: 60, h: 40, lines: [label], status: "provisional", reviewState: null,
    flagged: false, flagSource: null, flagSourceLabel: null, flagReason: null, description: "",
    contentPreview: "", tags: [], lit: false, litKey: null, targetId: null, clusterIds: [],
    deps: label === "child" ? ["dep"] : [], dependents: label === "dep" ? ["child"] : [],
    edgeless: false, pendingProposals: [],
  };
}
const points = [{ x: 100, y: 60 }, { x: 100, y: 140 }, { x: 240, y: 140 }, { x: 300, y: 220 }];
function scene(): Scene {
  return {
    nodes: new Map([node("dep", 100, 40, 0), node("child", 300, 240, 1)].map((n) => [n.label, n])),
    edges: [{ dep: "dep", child: "child", kind: "cont", tension: [0.2, 0.2], points }],
    hierarchy: { layoutIdentity: "native:1", hierarchyIdentity: "native:1", stages: [], goals: [] },
    regions: [], drafts: [], maxLayer: 1,
    width: 400, height: 300, bounds: { x0: 0, y0: 0, x1: 400, y1: 300 }, laneLabels: [],
  };
}
const dynamic = (overrides: Partial<EdgeView> = {}): EdgeView => ({
  cone: null, bright: false, dimmed: false, route: false, tinted: false, ...overrides,
});

describe("native Canvas edges", () => {
  it("preserves every corner, diagonal and coincident endpoint while removing duplicate samples", () => {
    const edge = scene().edges[0];
    assert.deepEqual(nativeEdgePoints({ ...edge, points: [points[0], ...points, points.at(-1)!] }), points);
    const loop = [...points, points[0]];
    assert.deepEqual(nativeEdgePoints({ ...edge, points: loop }), loop);
    assert.throws(() => nativeEdgePoints({ ...edge, points: [] }), /no drawable segment/);
    assert.throws(() => nativeEdgePoints({ ...edge, points: [points[0], points[0]] }), /no drawable segment/);
    assert.throws(() => nativeEdgePoints({ ...edge, points: [points[0], { x: NaN, y: 2 }] }), /non-finite/);
  });

  it("treats route-only changes as a structural geometry swap", () => {
    const first = scene();
    const second = scene();
    second.edges = [{ ...first.edges[0], points: points.map((point, i) => i === 1 ? { ...point, x: 120 } : point) }];
    assert.equal(sceneGeometryChanged(first, second), true);
    assert.equal(sceneGeometryChanged(first, { ...first, edges: [{ ...first.edges[0], kind: "ref" }] }), false);
  });

  it("preserves edge style precedence for reference spans, trust, cones, routes and flag tint", () => {
    const s = scene();
    const dep = s.nodes.get("dep")!;
    const child = { ...s.nodes.get("child")!, layer: 5 };
    const edge: SceneEdge = { ...s.edges[0], kind: "ref" };
    const appearance = (view: EdgeView | undefined, field = false) => nativeEdgeAppearance(edge, dep, child, view, field, tokens);
    assert.equal(appearance(undefined).width, 0.9);
    assert.equal(appearance(undefined).opacity, 0.12);
    assert.equal(nativeEdgeAppearance(edge, { ...dep, status: "locked" }, { ...child, status: "verified" }, undefined, false, tokens).color, tokens["--edge-soft"]);
    assert.equal(appearance(dynamic({ dimmed: true })).opacity, 0.08);
    assert.equal(appearance(dynamic(), true).opacity, 0.12);
    assert.deepEqual(appearance(dynamic({ cone: "pin", bright: true, dimmed: true })), {
      color: tokens["--pin-hi"], width: 1.8, opacity: 1, zIndex: 40,
      socketRadius: Math.max(Math.pow(1.8 * 13.37, 0.9), 29) * 0.8 * 0.15,
    });
    assert.deepEqual(appearance(dynamic({ cone: "hover", bright: false }), true), appearance(undefined));
    assert.equal(appearance(dynamic({ cone: "hover", bright: true, route: true })).width, 1.8);
    const tintedRoute = appearance(dynamic({ route: true, tinted: true }));
    assert.equal(tintedRoute.color, tokens["--bad"]);
    assert.equal(tintedRoute.width, 1.6);
    assert.equal(tintedRoute.opacity, 0.55);
    assert.equal(tintedRoute.zIndex, 44);
  });

  it("leaves deeper dependencies at their standing appearance while unrelated wires fade", () => {
    const s = scene();
    const dep = s.nodes.get("dep")!;
    const child = s.nodes.get("child")!;
    for (const cone of ["pin", "hover"] as const) {
      for (const kind of ["cont", "ref"] as const) {
        for (const trusted of [false, true]) {
          const source = { ...dep, status: trusted ? "locked" as const : dep.status };
          const target = { ...child, status: trusted ? "verified" as const : child.status };
          const edge = { ...s.edges[0], kind };
          const appearance = (view: EdgeView | undefined, field = false) => nativeEdgeAppearance(edge, source, target, view, field, tokens);
          assert.deepEqual(appearance(dynamic({ cone }), true), appearance(undefined));
          assert.equal(appearance(dynamic(), true).opacity, 0.12);
          assert.equal(appearance(dynamic({ cone, bright: true }), true).color, tokens[cone === "pin" ? "--pin-hi" : "--hov-hi"]);
          assert.equal(appearance(dynamic({ cone, dimmed: true }), true).opacity, 0.08);
        }
      }
    }
  });
});

/** Optional real Chromium proof. The caller supplies a local Electron binary;
 * no download, graphical desktop or product dependency is needed. */
it("draws exact native paths and atomically replaces them in Chromium", {
  skip: !process.env.OPENPHYSICS_CHROMIUM_ELECTRON,
  timeout: 30000,
}, () => {
  const directory = mkdtempSync(join(tmpdir(), "openphysics-native-canvas-"));
  const initial = scene();
  const serialized = { ...initial, nodes: [...initial.nodes] };
  try {
    const entry = `
      import cytoscape from "cytoscape";
      import { createRenderer } from ${JSON.stringify(resolve("src/webview/graph/adapter.ts"))};
      import { initialState, computeView } from ${JSON.stringify(resolve("src/webview/graph/policy.ts"))};
      window.__nativePathResult = (async () => {
        const check = (ok, message) => { if (!ok) throw new Error(message); };
        const s = ${JSON.stringify(serialized)};
        s.nodes = new Map(s.nodes);
        const palette = ${JSON.stringify(tokens)};
        const host = document.getElementById("graph");
        const renderer = createRenderer(host, palette, { minimapCollapsed: true });
        const scratch = cytoscape({ elements: [] });
        const prototype = Object.getPrototypeOf(scratch.nodes());
        scratch.destroy();
        const originalAnimate = prototype.animate;
        let positionalAnimations = 0;
        prototype.animate = function(options, ...rest) {
          if (options && options.position) positionalAnimations++;
          return originalAnimate.call(this, options, ...rest);
        };
        renderer.setScene(s);
        renderer.setCamera({ x: 200, y: 150 }, 1);
        renderer.applyView(computeView(s, { ...initialState(), lens: "structure" }));
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        const canvas = host.querySelector("canvas");
        const ctx = canvas.getContext("2d");
        const pixelAt = (x, y) => [...ctx.getImageData(x + 200, y + 150, 1, 1).data];
        const hasInk = (x, y) => {
          for (let dx = -1; dx <= 1; dx++) for (let dy = -1; dy <= 1; dy++) if (pixelAt(x + dx, y + dy)[3]) return true;
          return false;
        };
        check(hasInk(100, 60) && hasInk(300, 220), "exact native ports missing");
        check(hasInk(100, 140) && hasInk(240, 140) && hasInk(270, 180), "native corners or diagonal missing");
        check(!hasInk(200, 90), "renderer invented a diagonal shortcut");
        check(renderer.counts().edges === 1, "native edges lost from renderer counts");
        const basePixel = pixelAt(150, 140);
        renderer.setScene({ ...s, edges: [{ ...s.edges[0], points: [s.edges[0].points[0], s.edges[0].points.at(-1)] }] });
        check(hasInk(200, 140) && !hasInk(100, 100), "two-point native path was rerouted");
        renderer.setScene(s);
        const pinned = { ...initialState(), lens: "structure", selection: ["child"] };
        renderer.applyView(computeView(s, pinned));
        check(pixelAt(150, 140)[0] === 255 && pixelAt(150, 140)[1] === 0, "native pin style missing");
        renderer.setTheme({ ...palette, "--pin-hi": "#00ff00" });
        check(pixelAt(150, 140)[1] === 255, "native theme update missing");
        const moved = { ...s, edges: s.edges.map(e => ({ ...e, points: e.points.map(p => ({ x: p.x + 80, y: p.y })) })) };
        moved.nodes = new Map([...s.nodes].map(([id, n]) => [id, { ...n, x: n.x + 80 }]));
        await renderer.applyDelta(moved, { added: [], changed: [], removed: [] });
        check(!hasInk(100, 100) && hasInk(180, 100), "native route retained old geometry");
        check(positionalAnimations === 0, "boxes animated independently of native wires");
        let rejected = false;
        try { renderer.setScene({ ...moved, edges: [{ ...moved.edges[0], points: [] }] }); } catch { rejected = true; }
        check(rejected && hasInk(180, 100) && renderer.counts().nodes === 2, "invalid scene partially replaced valid geometry");
        await renderer.morph(s);
        check(hasInk(100, 100) && !hasInk(180, 100), "native morph was not atomic");
        const screenshot = canvas.toDataURL();
        renderer.destroy();
        prototype.animate = originalAnimate;

        // Establish why the bounded segments prototype was rejected: all
        // interior corners survive, but public circle markers move the ports.
        const engineHost = document.createElement("div");
        engineHost.style.cssText = "width:800px;height:600px;position:absolute";
        document.body.append(engineHost);
        const path = s.edges[0].points, first = path[0], last = path.at(-1);
        const dx = last.x - first.x, dy = last.y - first.y, length = Math.hypot(dx, dy);
        const weights = path.slice(1, -1).map(p => ((p.x-first.x)*dx+(p.y-first.y)*dy)/(length*length));
        const distances = path.slice(1, -1).map(p => ((p.x-first.x)*-dy+(p.y-first.y)*dx)/length);
        const cy = cytoscape({ container: engineHost, elements: [
          ...[...s.nodes.values()].map(n => ({ data: { id:n.label }, position:{x:n.x,y:n.y} })),
          { data:{id:"wire",source:"dep",target:"child",weights,distances} }
        ], layout:{name:"preset"}, style:[
          {selector:"node",style:{width:60,height:40}},
          {selector:"edge",style:{"curve-style":"segments","segment-weights":"data(weights)","segment-distances":"data(distances)","edge-distances":"endpoints","source-endpoint":"0 20","target-endpoint":"0 -20","source-arrow-shape":"circle","target-arrow-shape":"circle","arrow-scale":0.8,width:1.6}}
        ] });
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        const edge = cy.getElementById("wire");
        const corners = edge.segmentPoints();
        check(corners.length === 2 && Math.abs(corners[0].x-100) < 1e-8 && Math.abs(corners[0].y-140) < 1e-8
          && Math.abs(corners[1].x-240) < 1e-8 && Math.abs(corners[1].y-140) < 1e-8, "segments corner prototype failed");
        const sourceEndpoint = edge.sourceEndpoint();
        check(Math.abs(sourceEndpoint.y-first.y) > 1, "expected circle-marker port adjustment absent");
        const shiftedSourceEndpoint = { ...sourceEndpoint };
        cy.destroy();
        return { userAgent:navigator.userAgent, basePixel, shiftedSourceEndpoint, screenshot, positionalAnimations };
      })();
    `;
    buildSync({ stdin: { contents: entry, resolveDir: process.cwd(), loader: "js" }, bundle: true, outfile: join(directory, "browser.js"), platform: "browser" });
    writeFileSync(join(directory, "index.html"), '<!doctype html><body style="margin:0"><div id="graph" style="width:800px;height:600px"></div><script src="browser.js"></script>');
    writeFileSync(join(directory, "run.cjs"), `
      const { app, BrowserWindow } = require("electron");
      app.commandLine.appendSwitch("ozone-platform", "headless");
      app.commandLine.appendSwitch("disable-gpu");
      app.commandLine.appendSwitch("disable-dev-shm-usage");
      app.commandLine.appendSwitch("no-sandbox");
      app.whenReady().then(async () => {
        const window = new BrowserWindow({ show:false, width:800, height:600,
          webPreferences:{offscreen:true,backgroundThrottling:false,sandbox:false,contextIsolation:false} });
        await window.loadFile(${JSON.stringify(join(directory, "index.html"))});
        const result = await window.webContents.executeJavaScript("window.__nativePathResult");
        require("fs").writeFileSync(${JSON.stringify(join(directory, "result.json"))}, JSON.stringify(result));
        window.destroy(); app.quit();
      }).catch(error => { console.error(String(error.message).slice(0, 1000)); app.exit(1); });
      setTimeout(() => app.exit(2), 25000).unref();
    `);
    const environment = { ...process.env };
    delete environment.ELECTRON_RUN_AS_NODE;
    const browser = spawnSync(process.env.OPENPHYSICS_CHROMIUM_ELECTRON!, [join(directory, "run.cjs")], { env: environment, encoding: "utf8", timeout: 28000 });
    assert.equal(browser.status, 0, `${browser.stdout}\n${browser.stderr}`);
    const result = JSON.parse(readFileSync(join(directory, "result.json"), "utf8"));
    assert.match(result.userAgent, /Chrome\//);
    assert.ok(result.basePixel.slice(0, 3).every((channel: number, i: number) => Math.abs(channel - [17, 34, 51][i]) <= 1), "native stroke color changed beyond Canvas antialiasing round-off");
    assert.ok(result.basePixel[3] > 0);
    assert.equal(result.positionalAnimations, 0);
    if (process.env.OPENPHYSICS_NATIVE_PATH_SCREENSHOT) {
      writeFileSync(process.env.OPENPHYSICS_NATIVE_PATH_SCREENSHOT, Buffer.from(result.screenshot.split(",")[1], "base64"));
    }
  } finally {
    if (process.env.OPENPHYSICS_NATIVE_PATH_KEEP_ARTIFACTS) console.log(`Native path browser artifacts: ${directory}`);
    else rmSync(directory, { recursive: true, force: true });
  }
});
