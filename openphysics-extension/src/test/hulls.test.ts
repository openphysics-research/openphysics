import { strict as assert } from "node:assert";
import { describe, it } from "node:test";
import * as fs from "node:fs";
import * as path from "node:path";

import { geomOf } from "../webview/graph/fold";
import { assignColorSlots, bandExtents, bandOutlinePath } from "../webview/graph/hulls";

const fixture = JSON.parse(
  fs.readFileSync(path.join(process.cwd(), "src", "test", "fixtures", "graph-fold.json"), "utf8"),
);

// hull extents are recorded in render coordinates over the post-solver layout
const xRender = new Map<string, number>(
  Object.entries(fixture.expected.xs).map(([n, x]) => [
    n,
    (x as number) - fixture.expected.minX + 20,
  ]),
);
const layerOf = (n: string): number => fixture.expected.layers[n];
const xOf = (n: string): number => xRender.get(n)!;
const halfW = (n: string): number => geomOf(n).w / 2;

describe("band extents vs golden fixture", () => {
  it("reproduces cluster extents (pad 20)", () => {
    for (const cluster of fixture.scenario.clusters) {
      const got = bandExtents(cluster.members, layerOf, xOf, halfW, 20);
      assert.equal(got.length, cluster.extents.length, cluster.id);
      cluster.extents.forEach(([layer, x0, x1]: [number, number, number], i: number) => {
        assert.equal(got[i].layer, layer, `${cluster.id} row ${i}`);
        assert.ok(Math.abs(got[i].x0 - x0) < 0.06, `${cluster.id} L${layer} x0 ${got[i].x0} vs ${x0}`);
        assert.ok(Math.abs(got[i].x1 - x1) < 0.06, `${cluster.id} L${layer} x1 ${got[i].x1} vs ${x1}`);
      });
    }
  });

  it("reproduces target extents (pad 14)", () => {
    for (const target of fixture.scenario.targets) {
      const got = bandExtents(target.members, layerOf, xOf, halfW, 14);
      assert.equal(got.length, target.extents.length, target.id);
      target.extents.forEach(([layer, x0, x1]: [number, number, number], i: number) => {
        assert.equal(got[i].layer, layer);
        assert.ok(Math.abs(got[i].x0 - x0) < 0.06, `${target.id} L${layer} x0`);
        assert.ok(Math.abs(got[i].x1 - x1) < 0.06, `${target.id} L${layer} x1`);
      });
    }
  });

  it("interpolates member-free strata linearly", () => {
    const layers = new Map([["A", 0], ["B", 3]]);
    const xs = new Map([["A", 100], ["B", 400]]);
    const got = bandExtents(
      ["A", "B"],
      (n) => layers.get(n)!,
      (n) => xs.get(n)!,
      () => 50,
      10,
    );
    assert.equal(got.length, 4);
    assert.equal(got[1].layer, 1);
    assert.ok(Math.abs(got[1].x0 - (40 + (340 - 40) / 3)) < 0.06);
    assert.ok(Math.abs(got[2].x1 - (160 + ((460 - 160) * 2) / 3)) < 0.06);
  });
});

describe("map painting", () => {
  it("reproduces the fixture's color slots", () => {
    const regions = fixture.scenario.targets.map((t: any) => ({
      id: t.id,
      extents: t.extents.map(([layer, x0, x1]: [number, number, number]) => ({ layer, x0, x1 })),
    }));
    const slots = assignColorSlots(regions);
    for (const t of fixture.scenario.targets) {
      assert.equal(slots.get(t.id), t.colorSlot, t.id);
    }
  });

  it("never paints two adjacent bands the same when three colors suffice", () => {
    for (const t of fixture.scenario.targets) {
      for (const u of fixture.scenario.targets) {
        if (t.id === u.id) continue;
        const [a0, a1] = [t.extents[0][0], t.extents[t.extents.length - 1][0]];
        const [b0, b1] = [u.extents[0][0], u.extents[u.extents.length - 1][0]];
        if (!(b1 + 1 < a0 || a1 + 1 < b0)) {
          assert.notEqual(t.colorSlot, u.colorSlot, `${t.id} vs ${u.id}`);
        }
      }
    }
  });
});

describe("band outline", () => {
  const yLayer = (l: number) => 2016 - l * 96;

  it("emits a closed path of filleted corners", () => {
    const ext = fixture.scenario.clusters[0].extents.map(
      ([layer, x0, x1]: [number, number, number]) => ({ layer, x0, x1 }),
    );
    const d = bandOutlinePath(ext, yLayer, 96);
    assert.ok(d.startsWith("M "));
    assert.ok(d.endsWith(" Z"));
    assert.ok(d.includes("Q "));
  });

  it("coalesces near-equal widths into one soft edge", () => {
    const stair = [
      { layer: 0, x0: 0, x1: 100 },
      { layer: 1, x0: 4, x1: 104 }, // within 16px: merged, no step
      { layer: 2, x0: 200, x1: 300 }, // a real step survives
    ];
    const d = bandOutlinePath(stair, yLayer, 96);
    const corners = (d.match(/Q /g) ?? []).length;
    const flat = bandOutlinePath(
      [
        { layer: 0, x0: 0, x1: 100 },
        { layer: 1, x0: 0, x1: 100 },
        { layer: 2, x0: 200, x1: 300 },
      ],
      yLayer,
      96,
    );
    assert.equal(corners, (flat.match(/Q /g) ?? []).length);
  });
});
