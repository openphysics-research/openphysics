import { strict as assert } from "node:assert";
import { describe, it } from "node:test";
import * as fs from "node:fs";
import * as path from "node:path";

import { Fold, FoldNodeInput, LANE_PITCH } from "../webview/graph/fold";
import {
  R_AIR,
  RoutingScene,
  TENSION_DEFAULT,
  edgeKey,
  edgeKinds,
  sampleEdge,
  socketY,
  solveAirGaps,
} from "../webview/graph/routing";

const fixture = JSON.parse(
  fs.readFileSync(path.join(process.cwd(), "src", "test", "fixtures", "graph-fold.json"), "utf8"),
);

function foldFromFixture(): Fold {
  const stages: number[] = [...new Set<number>(fixture.inputs.nodes.map((n: any) => n.stage))].sort(
    (a, b) => a - b,
  );
  const byStage = (s: number): FoldNodeInput[] =>
    fixture.inputs.nodes
      .filter((n: any) => n.stage === s)
      .map((n: any) => ({ label: n.label, createdAt: n.created_at, deps: n.deps, lit: n.lit }));
  const fold = new Fold();
  for (const s of stages) fold.insertBatch(byStage(s));
  return fold;
}

function sceneFromFold(fold: Fold): RoutingScene {
  const nodes = new Map();
  const hasDeps = new Set<string>();
  const hasDependents = new Set<string>();
  for (const [child, dep] of fixture.inputs.edges) {
    hasDeps.add(child);
    hasDependents.add(dep);
  }
  for (const label of [...fold.nodes.keys()].sort()) {
    const g = fold.geom.get(label)!;
    nodes.set(label, {
      label,
      x: fold.xs.get(label)!,
      layer: fold.layers.get(label)!,
      w: g.w,
      h: g.h,
      hasDeps: hasDeps.has(label),
      hasDependents: hasDependents.has(label),
      laneCenter: fold.laneOf.get(fold.strandOf.get(label)!.idx)! * LANE_PITCH,
    });
  }
  return { maxLayer: fold.maxLayer, nodes, edges: fixture.inputs.edges };
}

describe("air-gap solver vs golden fixture", () => {
  const fold = foldFromFixture();
  const scene = sceneFromFold(fold);
  const result = solveAirGaps(scene);

  it("counts the recorded violations and clears every one", () => {
    assert.equal(result.violationsBefore, fixture.expected.airGap.before);
    assert.equal(result.violationsAfter, fixture.expected.airGap.after);
    assert.equal(result.violationsAfter, 0);
  });

  it("never lets a sweep increase the violation count", () => {
    let prev = result.violationsBefore;
    for (const count of result.sweepTrace) {
      assert.ok(count <= prev, `sweep went ${prev} → ${count}`);
      prev = count;
    }
  });

  it("reproduces the tension menu choices exactly", () => {
    const expected = new Map<string, [number, number]>(
      fixture.expected.tension.map(([a, b, t]: [string, string, [number, number]]) => [
        edgeKey(a, b),
        t,
      ]),
    );
    for (const [key, t] of expected) {
      const got = result.tension.get(key);
      assert.ok(got, `missing tension for ${key}`);
      assert.ok(Math.abs(got![0] - t[0]) < 1e-9 && Math.abs(got![1] - t[1]) < 1e-9, key);
    }
    for (const [key, t] of result.tension) {
      if (Math.abs(t[0] - TENSION_DEFAULT[0]) < 1e-9 && Math.abs(t[1] - TENSION_DEFAULT[1]) < 1e-9) {
        continue; // explicit default entries are equivalent to absent ones
      }
      assert.ok(expected.has(key), `unexpected non-default tension for ${key}`);
    }
  });

  it("reproduces the solver's node nudges: final positions match the fixture", () => {
    for (const [label, x] of Object.entries(fixture.expected.xs)) {
      assert.ok(
        Math.abs(result.xs.get(label)! - (x as number)) <= 1e-3,
        `${label}: ${result.xs.get(label)} vs ${x}`,
      );
    }
  });
});

describe("edge geometry", () => {
  const fold = foldFromFixture();
  const scene = sceneFromFold(fold);

  it("anchors every curve at the canonical sockets with vertical tangents", () => {
    const [child, dep] = fixture.inputs.edges[0];
    const pts = sampleEdge(scene, child, dep, new Map());
    const dn = scene.nodes.get(dep)!;
    const cn = scene.nodes.get(child)!;
    assert.deepEqual(pts[0], [dn.x, socketY(scene, dn, "top")]);
    assert.deepEqual(pts[pts.length - 1], [cn.x, socketY(scene, cn, "bottom")]);
    // vertical end tangents: the first/last steps stay on the socket x
    assert.ok(Math.abs(pts[1][0] - dn.x) < 1.5);
    assert.ok(Math.abs(pts[pts.length - 2][0] - cn.x) < 1.5);
  });

  it("exempts an edge's own endpoints from the air-gap contract", () => {
    const nodes = new Map();
    const mk = (label: string, x: number, layer: number, deps: boolean, dependents: boolean) =>
      nodes.set(label, {
        label, x, layer, w: 100, h: 29,
        hasDeps: deps, hasDependents: dependents, laneCenter: x,
      });
    mk("TOP", 0, 1, true, false);
    mk("BOT", 0, 0, false, true);
    const tiny: RoutingScene = { maxLayer: 1, nodes, edges: [["TOP", "BOT"]] };
    // the curve necessarily passes through both of its own sockets
    const result = solveAirGaps(tiny);
    assert.equal(result.violationsBefore, 0);
    assert.equal(result.violationsAfter, 0);
  });
});

describe("edge kinds", () => {
  it("classifies every edge exactly as the fixture records", () => {
    const fold = foldFromFixture();
    const strandIdxOf = new Map<string, number>();
    for (const [label, st] of fold.strandOf) strandIdxOf.set(label, st.idx);
    const strandFirst = new Map<number, string>();
    const strandPos = new Map<string, number>();
    for (const st of fold.strands) {
      strandFirst.set(st.idx, st.nodes[0]);
      st.nodes.forEach((n, i) => strandPos.set(n, i));
    }
    const kinds = edgeKinds(fixture.inputs.edges, strandIdxOf, strandFirst, fold.primParent, strandPos);
    for (const [a, b, kind] of fixture.expected.edgeKinds) {
      assert.equal(kinds.get(edgeKey(a, b)), kind, `${a} → ${b}`);
    }
  });
});

describe("constants", () => {
  it("R_AIR keeps daylight around a dot under the widest line", () => {
    assert.ok(R_AIR >= 4.5 * 1.2 + 1.25);
  });
});
