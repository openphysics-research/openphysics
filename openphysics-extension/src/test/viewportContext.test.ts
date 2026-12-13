import { strict as assert } from "node:assert";
import { describe, it } from "node:test";
import type { HierarchyRect } from "../webview/graph/hierarchyTypes";
import { contextOverflowBounds, prepareViewportContext, viewportContext, type ViewportContextSource } from "../webview/graph/viewportContext";

const rect = (x0: number, y0: number, x1: number, y1: number): HierarchyRect => ({ x0, y0, x1, y1 });
const camera = { zoom: 1, pan: { x: 0, y: 0 } };
const size = { width: 800, height: 600 };
const source = (id: string, pieces: HierarchyRect[], kind: "goal" | "stage" = "goal", header = rect(0, -100, 200, -64)): ViewportContextSource =>
  ({ id, kind, title: kind === "goal" ? `Test ${id}` : `TEST_${id}`, surface: { pieces }, headerBounds: header });
const prepare = (items: ViewportContextSource[]) => prepareViewportContext(items, (text) => text.length * 6.6);
const overlaps = (a: HierarchyRect, b: HierarchyRect) =>
  a.x0 < b.x1 && a.x1 > b.x0 && a.y0 < b.y1 && a.y1 > b.y0;

/** Test every cell formed by the actual union's edges and label bounds. */
function assertCovered(label: HierarchyRect, pieces: HierarchyRect[]): void {
  const xs = [...new Set([label.x0, label.x1, ...pieces.flatMap((p) => [p.x0, p.x1])
    .filter((x) => x > label.x0 && x < label.x1)])].sort((a, b) => a - b);
  const ys = [...new Set([label.y0, label.y1, ...pieces.flatMap((p) => [p.y0, p.y1])
    .filter((y) => y > label.y0 && y < label.y1)])].sort((a, b) => a - b);
  for (let x = 1; x < xs.length; x++) for (let y = 1; y < ys.length; y++) {
    const px = (xs[x - 1] + xs[x]) / 2, py = (ys[y - 1] + ys[y]) / 2;
    assert.ok(pieces.some((p) => p.x0 <= px && px <= p.x1 && p.y0 <= py && py <= p.y1),
      `label crossed empty surface at ${px}, ${py}`);
  }
}

describe("hierarchy viewport context", () => {
  it("suppresses duplicate readable headers and restores context when clipped or too small", () => {
    const item = source("goal", [rect(20, 20, 780, 580)], "goal", rect(20, 20, 780, 56));
    assert.deepEqual(viewportContext(prepare([item]), camera, size), { labels: [], overflow: [] });
    const clipped = viewportContext(prepare([item]), { zoom: 1, pan: { x: 0, y: -40 } }, size);
    assert.equal(clipped.labels.length, 1);
    assert.equal(clipped.labels[0].text, "Test goal");
    const small = viewportContext(prepare([item]), { zoom: 0.5, pan: { x: 0, y: 0 } }, size);
    assert.equal(small.labels.length, 1, "a visible but unreadably small original title needs context");
    assert.equal(small.labels[0].bounds.y1 - small.labels[0].bounds.y0, 24, "orientation text stays in CSS pixels");
    item.title = "A_very_long_title_that_does_not_fit_inside_its_header";
    item.headerBounds = rect(20, 20, 100, 56);
    assert.equal(viewportContext(prepare([item]), camera, size).labels.length, 1);
  });

  it("keeps a readable original title when only the rest of its header lies behind the reader", () => {
    const item = source("visible", [rect(20, 20, 1000, 580)], "goal", rect(20, 20, 1000, 56));
    assert.deepEqual(viewportContext(prepare([item]), camera, size, { right: 350 }), { labels: [], overflow: [] });
    item.title = "Visible CASE and Acronym XYZ";
    assert.deepEqual(viewportContext(prepare([item]), camera, size, { right: 350 }), { labels: [], overflow: [] });
    assert.equal(prepare([item])[0].text, "Visible CASE and Acronym XYZ", "Goal titles remain authored prose");
  });

  it("uses title-only text and measures it once at publication", () => {
    const goal = { ...source("goal", [rect(20, 20, 300, 300)]), title: "Authored_CASE and XYZ" };
    const stage = { ...source("stage", [rect(20, 20, 300, 300)], "stage"), title: "CANONICAL_STAGE_NAME" };
    const unnamed = { ...source("unnamed", [rect(20, 20, 300, 300)]), title: " " };
    const measured: string[] = [];
    const prepared = prepareViewportContext([goal, stage, unnamed], (text) => {
      measured.push(text);
      return text.length * 6.6;
    });
    assert.deepEqual(measured, ["Authored_CASE and XYZ", "Canonical stage name", "unnamed"]);
    assert.deepEqual(prepared.map((item) => item.text), ["Authored_CASE and XYZ", "unnamed", "Canonical stage name"]);
    viewportContext(prepared, camera, size);
    viewportContext(prepared, { zoom: 0.5, pan: { x: 0, y: 0 } }, size);
    assert.equal(measured.length, 3, "camera frames reuse publication metrics");
  });

  it("fits short names at their natural width and keeps a legible minimum for long names", () => {
    const short = { ...source("short", [rect(20, 20, 72, 60)]), title: "QED" };
    const long = { ...source("long", [rect(100, 20, 152, 60)]), title: "A long name ".repeat(10) };
    const prepared = prepare([short, long]);
    assert.equal(prepared.find((item) => item.id === "short")!.width, 40);
    assert.equal(prepared.find((item) => item.id === "long")!.width, 260);
    const result = viewportContext(prepared, camera, size);
    assert.deepEqual(result.labels.map((label) => label.id), ["short"]);
    assert.equal(result.labels[0].bounds.x1 - result.labels[0].bounds.x0, 40);
    assert.deepEqual(result.overflow.map((item) => item.id), ["long"]);
  });

  it("fits replacement names beside every readable original title, including later items", () => {
    const attached = { ...source("attached", [rect(20, 20, 240, 44)]), title: "A long name ".repeat(10) };
    const original = { ...source("original", [rect(30, 20, 350, 120)], "stage", rect(30, 20, 350, 56)), title: "ORIGINAL_TITLE" };
    const result = viewportContext(prepare([attached, original]), camera, size);
    assert.deepEqual(result.labels.map((label) => label.id), ["attached"]);
    assert.deepEqual(result.overflow, []);
    const titleBounds = rect(40, 27, 40 + "Original title".length * 6.6, 40);
    assert.equal(overlaps(result.labels[0].bounds, titleBounds), false);
    assert.equal(result.labels[0].bounds.y0, 20, "the remaining header space can still hold a replacement");
    assert.ok(result.labels[0].bounds.x0 >= titleBounds.x1 + 4);
    const width = result.labels[0].bounds.x1 - result.labels[0].bounds.x0;
    assert.ok(width >= 80 && width < 260, "a long name can shrink to the available collision-free strip");
    assertCovered(result.labels[0].bounds, attached.surface.pieces);
    const blocked = { ...attached, surface: { pieces: [rect(20, 20, 140, 44)] } };
    const crowded = viewportContext(prepare([blocked, original]), camera, size);
    assert.deepEqual(crowded.labels, []);
    assert.deepEqual(crowded.overflow.map((item) => item.id), ["attached"], "an original title that leaves no usable strip forces overflow");
  });

  it("limits overflow to visible names whose replacement cannot fit", () => {
    const narrow = source("narrow", [rect(20, 200, 70, 300)]);
    const readable = source("readable", [rect(100, 40, 350, 100)], "stage", rect(100, 40, 350, 76));
    const fitted = source("fitted", [rect(20, 110, 200, 180)]);
    const offscreen = source("offscreen", [rect(-300, -300, -100, -100)]);
    const covered = source("covered", [rect(500, 20, 700, 300)]);
    const result = viewportContext(prepare([narrow, readable, fitted, offscreen, covered]), camera, size, { right: 350 });
    assert.deepEqual(result.labels.map((label) => label.id), ["fitted"]);
    assert.deepEqual(result.overflow.map((item) => item.id), ["narrow"]);
  });

  it("anchors to exact concave pieces and ignores empty bounding-box intersections", () => {
    const pieces = [rect(-300, -100, -200, 600), rect(-300, 450, 500, 600)];
    const item = source("concave", pieces);
    const labels = viewportContext(prepare([item]), camera, size).labels;
    assert.equal(labels.length, 1);
    assert.ok(labels[0].bounds.y0 >= 450, "empty upper-right part of the bounds cannot own a label");
    assertCovered(labels[0].bounds, pieces);
    assert.deepEqual(viewportContext(prepare([item]), camera, { width: 400, height: 400 }),
      { labels: [], overflow: [] }, "bounding-box intersection alone does not count as visible context");
  });

  it("can span adjacent pieces without bridging a notch or interior hole", () => {
    const joined = [rect(20, 20, 85, 60), rect(85, 20, 170, 60)];
    const result = viewportContext(prepare([source("joined", joined)]), camera, size);
    assert.equal(result.labels.length, 1, "the union is wide enough although neither piece is");
    assertCovered(result.labels[0].bounds, joined);
    const notched = [rect(20, 20, 85, 60), rect(85, 40, 170, 80)];
    const notchResult = viewportContext(prepare([source("notched", notched)]), camera, size);
    assert.equal(notchResult.labels.length, 1);
    assertCovered(notchResult.labels[0].bounds, notched);
    const hole = [rect(20, 20, 200, 30), rect(20, 70, 200, 80), rect(20, 30, 40, 70), rect(180, 30, 200, 70)];
    const holeResult = viewportContext(prepare([source("hole", hole)]), camera, size);
    assert.equal(holeResult.labels.length, 0, "a bounding box may fit while every actual strip is too narrow");
    assert.equal(holeResult.overflow.length, 1);
  });

  it("shows multiple Goals and Stages independently, in deterministic collision-free positions", () => {
    const inputs = [source("right", [rect(420, -100, 790, 590)]),
      source("left", [rect(10, -100, 390, 590)]),
      source("inside", [rect(30, -80, 370, 500)], "stage")];
    const result = viewportContext(prepare(inputs), camera, size);
    assert.deepEqual(result, viewportContext(prepare([...inputs].reverse()), camera, size));
    assert.equal(result.labels.length, 3);
    assert.deepEqual(new Set(result.labels.map((label) => label.kind)), new Set(["goal", "stage"]));
    for (const label of result.labels) assertCovered(label.bounds, inputs.find((item) => item.id === label.id)!.surface.pieces);
    for (let i = 0; i < result.labels.length; i++) for (let j = i + 1; j < result.labels.length; j++)
      assert.equal(overlaps(result.labels[i].bounds, result.labels[j].bounds), false);
    assert.equal(viewportContext(prepare(inputs), { zoom: 1, pan: { x: -400, y: 0 } }, size).labels.some((label) => label.id === "left"), false);
  });

  it("keeps transformed labels within the right and bottom reader insets", () => {
    const input = source("large", [rect(-1000, -1000, 2000, 2000)]);
    for (const zoom of [0.25, 1, 3]) {
      const result = viewportContext(prepare([input]), { zoom, pan: { x: 50, y: -80 } }, size, { right: 350, bottom: 180 });
      assert.equal(result.labels.length, 1);
      for (const { bounds } of result.labels) {
        assert.ok(bounds.x0 >= 8 && bounds.x1 <= 442);
        assert.ok(bounds.y0 >= 8 && bounds.y1 <= 412);
      }
    }
    const behindReader = source("hidden", [rect(500, 100, 700, 500)]);
    assert.deepEqual(viewportContext(prepare([behindReader]), camera, size, { right: 350 }), { labels: [], overflow: [] });
  });

  it("bounds visible labels and exposes every remaining useful container in overflow", () => {
    const inputs = Array.from({ length: 40 }, (_, i) => source(`goal-${String(i).padStart(2, "0")}`, [rect(0, 0, 800, 600)]));
    const result = viewportContext(prepare(inputs), camera, size);
    assert.equal(result.labels.length, 12);
    assert.equal(result.overflow.length, 28);
    const allIds = [...result.labels, ...result.overflow].map((item) => item.id);
    assert.equal(new Set(allIds).size, inputs.length);
    const overflowControl = contextOverflowBounds(size, { right: 0 });
    assert.deepEqual(overflowControl, rect(592, 568, 792, 592), "overflow avoids the existing lower-left graph controls");
    assert.equal(contextOverflowBounds(size, { right: 500 }).y0, 8, "a narrow remaining canvas uses the top corner");
    for (const label of result.labels) assert.equal(overlaps(label.bounds, overflowControl), false);
    assert.deepEqual(viewportContext(prepare(inputs), camera, { width: 70, height: 100 }).labels, []);
  });
});
