import { strict as assert } from "node:assert";
import { describe, it } from "node:test";

import {
  drawMinimap,
  minimapTransform,
  minimapWorldBounds,
  toWorld,
} from "../webview/graph/minimap";
import { hierarchyCanvasTokensFor } from "../webview/graph/adapter";
import type { Scene } from "../webview/graph/scene";

function scene(extra: Record<string, unknown> = {}): Scene {
  return {
    nodes: new Map(),
    edges: [],
    regions: [],
    drafts: [],
    maxLayer: 0,
    height: 240,
    width: 180,
    laneLabels: [],
    ...extra,
  } as unknown as Scene;
}

const surface = (x0: number, y0: number, x1: number, y1: number) => ({
  bounds: { x0, y0, x1, y1 },
  pieces: [{ x0, y0, x1, y1 }],
  outlines: [{ points: [{ x: x0, y: y0 }, { x: x1, y: y0 }, { x: x1, y: y1 }, { x: x0, y: y1 }] }],
});

describe("minimap world geometry", () => {
  it("uses nonzero and negative explicit bounds and round-trips through the transform", () => {
    const s = scene({ bounds: { x0: -80, y0: -120, x1: 220, y1: 330 } });
    const t = minimapTransform(s);
    assert.deepEqual(minimapWorldBounds(s), { x0: -80, y0: -120, x1: 220, y1: 330 });
    const point = { x: 37.25, y: -41.5 };
    const minimapPoint = { x: t.ox + point.x * t.scale, y: t.oy + point.y * t.scale };
    assert.ok(Math.abs(toWorld(s, minimapPoint.x, minimapPoint.y).x - point.x) < 1e-9);
    assert.ok(Math.abs(toWorld(s, minimapPoint.x, minimapPoint.y).y - point.y) < 1e-9);
  });

  it("keeps exact hierarchy surfaces, headers, and node boxes inside the extent", () => {
    const s = scene({
      hierarchy: {
        layoutIdentity: "test",
        bounds: { x0: -30, y0: -40, x1: 160, y1: 130 },
        goals: [{ surface: surface(-30, -20, 160, 120), headerBounds: { x0: -20, y0: -40, x1: 150, y1: -20 } }],
        stages: [{ surface: surface(-10, 10, 140, 100), headerBounds: { x0: 0, y0: 0, x1: 130, y1: 18 } }],
      },
      nodes: new Map([["n", { x: -120, y: -100, w: 196, h: 46 }]]),
    });
    assert.deepEqual(minimapWorldBounds(s), { x0: -218, y0: -123, x1: 160, y1: 130 });
  });

  it("uses the graph origin and dimensions when no explicit geometry is available", () => {
    const t = minimapTransform(scene());
    assert.deepEqual(minimapWorldBounds(scene()), { x0: 0, y0: 0, x1: 180, y1: 240 });
    assert.equal(t.ox, 8);
    assert.equal(t.oy, 8);
  });

  it("does not let uncurated draft metadata extend an empty native canvas", () => {
    const empty = scene({
      width: 40,
      height: 40,
      bounds: { x0: 0, y0: 0, x1: 0, y1: 0 },
      drafts: [{ handle: "draft:free", description: "unplaced", deps: [] }],
    });
    assert.deepEqual(minimapWorldBounds(empty), { x0: 0, y0: 0, x1: 0, y1: 0 });
  });

  it("paints exact hierarchy pieces/outlines before node dots", () => {
    const calls: string[] = [];
    const raw = {
      fillStyle: "",
      strokeStyle: "",
      setTransform: () => calls.push("transform"),
      clearRect: () => calls.push("clear"),
      fillRect: () => calls.push(`fillRect:${raw.fillStyle}`),
      strokeRect: () => calls.push("strokeRect"),
      beginPath: () => calls.push("begin"),
      moveTo: () => calls.push("move"),
      lineTo: () => calls.push("line"),
      closePath: () => calls.push("close"),
      stroke: () => calls.push("stroke"),
      arc: () => calls.push("arc"),
      fill: () => calls.push("dot"),
    };
    const ctx = raw as unknown as CanvasRenderingContext2D;
    const hierarchyTokens = hierarchyCanvasTokensFor({
      "--hierarchy-goal-fill": "#123456",
      "--hierarchy-stage-fill": "#654321",
      "--hierarchy-goal-outline": "goal-outline",
      "--hierarchy-stage-outline": "stage-outline",
      "--hierarchy-goal-header-fill": "goal-header",
      "--hierarchy-stage-header-fill": "stage-header",
    });
    const s = scene({
      bounds: { x0: 0, y0: 0, x1: 100, y1: 100 },
      hierarchy: {
        layoutIdentity: "test",
        goals: [{ surface: surface(10, 10, 90, 90), headerBounds: { x0: 15, y0: 15, x1: 85, y1: 25 } }],
        stages: [],
      },
      nodes: new Map([
        ["n", { x: 50, y: 50, w: 8, h: 8, flagged: false, status: "verified" }],
      ]),
    });
    drawMinimap(ctx, s, { x0: 0, y0: 0, x1: 1, y1: 1 }, {}, 1, hierarchyTokens);
    assert.ok(calls.findIndex((call) => call.startsWith("fillRect:")) < calls.indexOf("arc"));
    assert.ok(calls.indexOf("stroke") < calls.indexOf("arc"));
    assert.ok(calls.includes("fillRect:#123456"), "an explicit Goal fill must retain its authored opacity");
    assert.ok(calls.includes("fillRect:goal-header"), "minimap did not use resolved Goal header fill");
    assert.equal(calls.filter((call) => call === "dot").length, 1);
  });
});
