import { strict as assert } from "node:assert";
import { describe, it } from "node:test";
import type { HierarchyPlacedGoal, HierarchyPlacedStage, HierarchyRect } from "../webview/graph/hierarchyTypes";
import {
  hierarchyEmphasis, hierarchyTitleSize, hierarchyTitleWeight, hierarchyTitleWorldSize,
  nodeEmphasis, prepareHierarchyScales, wireEmphasis, type HierarchyScale,
} from "../webview/graph/hierarchyEmphasis";
import { prepareViewportContext, viewportContext } from "../webview/graph/viewportContext";

const rect = (width: number, height: number): HierarchyRect => ({ x0: 0, y0: 0, x1: width, y1: height });
const surface = (width: number, height: number) => ({ bounds: rect(width, height), pieces: [rect(width, height)], outlines: [] });
const goal = (id: string, width: number, height: number): HierarchyPlacedGoal => ({
  id, title: id, state: "active", stageIds: [], memberLabels: [], layer0: 0, layer1: 0, leafCount: 0,
  surface: surface(width, height), headerBounds: rect(width, 36),
});
const stage = (id: string, goalId: string | null, width: number, height: number): HierarchyPlacedStage => ({
  id, presentationId: id, goalId, title: id, state: "active", memberLabels: [], layer0: 0, layer1: 0, leafCount: 0,
  surface: surface(width, height), headerBounds: rect(width, 36),
});

describe("hierarchy emphasis", () => {
  it("prepares full short sides and each Goal's average child span", () => {
    const scales = prepareHierarchyScales([goal("large", 2000, 400), goal("empty", 90, 700)], [
      stage("tower", "large", 120, 2000), stage("wide", "large", 300, 280), stage("unattached", null, 1000, 1000),
    ]);
    assert.deepEqual(scales.get("goal:large"), { kind: "goal", childSpan: 200 });
    assert.deepEqual(scales.get("stage:tower"), { kind: "stage", span: 120 });
    assert.deepEqual(scales.get("goal:empty"), { kind: "goal", childSpan: 90 },
      "a Goal without Stages uses its own scale rather than an undefined average");
    assert.equal(scales.size, 5);
  });

  it("yields a Goal when its children become readable, independent of parent width", () => {
    const narrowGoal: HierarchyScale = { kind: "goal", childSpan: 120 };
    const compactChildren: HierarchyScale = { kind: "goal", childSpan: 24 };
    const overview = hierarchyEmphasis(narrowGoal, 0.1);
    const close = hierarchyEmphasis(narrowGoal, 1);
    assert.ok(overview.prominence > close.prominence);
    assert.equal(close.prominence, 0, "readable children can carry the view without a parent short-side gate");
    assert.ok(hierarchyEmphasis(compactChildren, 1).prominence > close.prominence,
      "child size, rather than the Goal's own dimensions, controls when it yields");
    assert.ok(hierarchyEmphasis({ kind: "goal", childSpan: 80 }, 0.3).prominence >
      hierarchyEmphasis(narrowGoal, 0.3).prominence, "different sized children blend at different camera scales");
  });

  it("brings Stages forward before yielding to readable nodes", () => {
    const scale: HierarchyScale = { kind: "stage", span: 160 };
    const overview = hierarchyEmphasis(scale, 0.05);
    const intermediate = hierarchyEmphasis(scale, 0.6);
    const close = hierarchyEmphasis(scale, 1.5);
    assert.ok(intermediate.prominence > overview.prominence);
    assert.ok(intermediate.prominence > close.prominence);
    assert.equal(close.prominence, 0, "a Stage can yield fully once its nodes are readable");
    assert.ok(hierarchyEmphasis({ ...scale, span: 240 }, 0.35).prominence >
      hierarchyEmphasis({ ...scale, span: 60 }, 0.35).prominence,
    "projected surface size, rather than zoom alone, controls Stage visibility");
  });

  it("retains modest body, rim and header contrast after an enclosure yields", () => {
    assert.deepEqual(hierarchyEmphasis({ kind: "goal", childSpan: 100 }, 1), {
      prominence: 0, bodyStrength: 0.7, borderAlpha: 0.45, headerAlpha: 0.25,
    });
    assert.deepEqual(hierarchyEmphasis({ kind: "goal", childSpan: 16 }, 1), {
      prominence: 1, bodyStrength: 1, borderAlpha: 0.9, headerAlpha: 1,
    });
    assert.deepEqual(hierarchyEmphasis({ kind: "goal", childSpan: 66 }, 1),
      hierarchyEmphasis({ kind: "goal", childSpan: 132 }, 0.5),
      "the same projected child size produces the same enclosure emphasis");
  });

  it("restores active enclosures to full emphasis independently of scale", () => {
    for (const scale of [{ kind: "goal", childSpan: 120 }, { kind: "stage", span: 160 }] as const) {
      for (const zoom of [0.05, 3]) {
        assert.deepEqual(hierarchyEmphasis(scale, zoom, true), {
          prominence: 1, bodyStrength: 1, borderAlpha: 0.9, headerAlpha: 1,
        });
        assert.deepEqual(hierarchyEmphasis(scale, zoom, false), hierarchyEmphasis(scale, zoom),
          "clearing activity restores the ordinary scale policy");
      }
    }
  });

  it("keeps every paint channel bounded and blends continuously across scales", () => {
    const scales: HierarchyScale[] = [
      { kind: "goal", childSpan: 20 },
      { kind: "goal", childSpan: 120 },
      { kind: "stage", span: 48 },
      { kind: "stage", span: 600 },
    ];
    for (const scale of scales) {
      let previous = hierarchyEmphasis(scale, 0);
      for (let step = 1; step <= 3000; step++) {
        const current = hierarchyEmphasis(scale, step / 1000);
        for (const key of ["prominence", "bodyStrength", "borderAlpha", "headerAlpha"] as const) {
          assert.ok(Number.isFinite(current[key]) && current[key] >= 0 && current[key] <= 1, `${scale.kind} ${key}`);
          assert.ok(Math.abs(current[key] - previous[key]) < 0.05, `${scale.kind} ${key} jumped between nearby zooms`);
        }
        assert.ok(current.bodyStrength >= 0.7 && current.borderAlpha >= 0.45 && current.headerAlpha >= 0.25,
          "body, rim and header retain visible contrast even at zero prominence");
        previous = current;
      }
    }
  });

  it("brings nodes from a visible floor to full contrast as their short side becomes readable", () => {
    for (const projectedSize of [0, 2, 18]) assert.equal(nodeEmphasis(projectedSize, 1), 0.4);
    assert.equal(nodeEmphasis(27, 1), 0.7, "the recognition interval has a smooth midpoint");
    for (const projectedSize of [36, 80, 400]) assert.equal(nodeEmphasis(projectedSize, 1), 1);
    assert.equal(nodeEmphasis(27, 1), nodeEmphasis(108, 0.25),
      "screen size, rather than world size or zoom alone, controls contrast");
    assert.ok(nodeEmphasis(100, 0.3) > nodeEmphasis(40, 0.3), "larger nodes become readable sooner");
    assert.ok(nodeEmphasis(100, 0.3) > nodeEmphasis(100, 0.1), "zooming makes the same node more readable");
  });

  it("hands compact native Stages over to nodes across the readable range", () => {
    const stage: HierarchyScale = { kind: "stage", span: 96 };
    assert.ok(hierarchyEmphasis(stage, 0.5).prominence > 0.9,
      "Gaia's common compact Stage has time to become prominent before nodes take over");
    assert.ok(nodeEmphasis(48, 0.5) < 0.6);
    assert.ok(nodeEmphasis(48, 0.65) > 0.85);
    assert.equal(nodeEmphasis(48, 0.75), 1);
    assert.ok(hierarchyEmphasis(stage, 0.8).prominence < 0.01);
  });

  it("blends node contrast continuously and monotonically across both recognition boundaries", () => {
    let previous = nodeEmphasis(100, 0);
    for (let step = 1; step <= 1000; step++) {
      const current = nodeEmphasis(100, step / 1000);
      assert.ok(Number.isFinite(current) && current >= 0.4 && current <= 1);
      assert.ok(current >= previous, "node contrast cannot decrease as projected size grows");
      assert.ok(current - previous < 0.006, "nearby zooms keep the transition gradual");
      previous = current;
    }
    for (const boundary of [18, 36]) {
      assert.ok(Math.abs(nodeEmphasis(boundary - 0.001, 1) - nodeEmphasis(boundary + 0.001, 1)) < 0.000001,
        "crossing a recognition boundary does not change contrast abruptly");
    }
  });

  it("lets ordinary wires follow the quieter endpoint while active wires retain full emphasis", () => {
    const small = nodeEmphasis(8, 1);
    const readable = nodeEmphasis(42, 1);
    assert.equal(wireEmphasis(small, readable, false), 0.4);
    assert.equal(wireEmphasis(readable, small, false), 0.4, "wire direction does not change emphasis");
    assert.equal(wireEmphasis(readable, readable, false), 1);
    assert.equal(wireEmphasis(small, small, true), 1, "focused or flagged wires keep their standing contrast");
    assert.equal(wireEmphasis(small, readable, true), 1);
  });

  it("uses shared title sizes for original-header fit and attached labels", () => {
    assert.ok(hierarchyTitleSize("goal") > hierarchyTitleSize("stage"));
    assert.ok(hierarchyTitleWeight("goal") > hierarchyTitleWeight("stage"));
    for (const kind of ["goal", "stage"] as const) for (const zoom of [1, 2, 3]) {
      const fontSize = hierarchyTitleSize(kind);
      const measuredWidth = 5 * fontSize;
      const titleWorldWidth = 5 * hierarchyTitleWorldSize(kind, zoom);
      assert.equal(hierarchyTitleWorldSize(kind, zoom) * zoom, fontSize, "close titles stop growing on screen");
      const source = {
        id: kind, kind, title: "Title", surface: { pieces: [{ x0: 20, y0: 20, x1: 780, y1: 580 }] },
        headerBounds: { x0: 20, y0: 20, x1: 30 + titleWorldWidth + 0.01, y1: 56 },
      };
      const measuredKinds: string[] = [];
      const prepare = () => prepareViewportContext([source], (_text, measuredKind) => {
        measuredKinds.push(measuredKind);
        return measuredWidth;
      });
      const prepared = prepare();
      assert.deepEqual(measuredKinds, [kind], "publication requests metrics for the actual title kind");
      assert.equal(prepared[0].width, measuredWidth + 20, "attached label includes measured text and padding");
      const camera = { zoom, pan: { x: 0, y: 0 } };
      assert.equal(viewportContext(prepared, camera, { width: 2400, height: 1800 }).labels.length, 0,
        "a header that fits the painted title keeps the original");
      source.headerBounds.x1 -= 0.02;
      assert.equal(viewportContext(prepare(), camera, { width: 2400, height: 1800 }).labels.length, 1,
        "a header just narrower than the painted title needs its attached replacement");
    }
  });
});
