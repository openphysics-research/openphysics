import { strict as assert } from "node:assert";
import { describe, it } from "node:test";
import * as fs from "node:fs";
import * as path from "node:path";

import {
  Fold,
  FoldNodeInput,
  MIN_GAP,
  geomOf,
  wrapLabel,
} from "../webview/graph/fold";

interface FixtureNode {
  label: string;
  created_at: string;
  stage: number;
  deps: string[];
  lit: boolean;
}

interface Fixture {
  constants: Record<string, unknown>;
  inputs: { nodes: FixtureNode[]; edges: [string, string][] };
  expected: {
    layers: Record<string, number>;
    maxLayer: number;
    strands: Array<{
      idx: number;
      parent: number | null;
      lit: boolean;
      start: number;
      end: number;
      nodes: string[];
      lane: number;
    }>;
    strandOf: Record<string, number>;
    primParent: Record<string, string>;
    frozenOff: Record<string, number>;
    xsFold: Record<string, number>;
    xs: Record<string, number>;
    geom: Record<string, { w: number; h: number; lines: string[] }>;
    bumps: number;
    stageStats: Array<{ stage: number; added: number; maxDx: number; meanDx: number; maxDl: number }>;
    stages: Array<Record<string, [number, number]>>;
    edgeless: string[];
  };
}

const fixture: Fixture = JSON.parse(
  fs.readFileSync(path.join(process.cwd(), "src", "test", "fixtures", "graph-fold.json"), "utf8"),
);

function toInput(n: FixtureNode): FoldNodeInput {
  return { label: n.label, createdAt: n.created_at, deps: n.deps, lit: n.lit };
}

function stageBatches(): string[][] {
  const stages = [...new Set(fixture.inputs.nodes.map((n) => n.stage))].sort((a, b) => a - b);
  return stages.map((s) => fixture.inputs.nodes.filter((n) => n.stage === s).map((n) => n.label));
}

function replayFixture(): Fold {
  return Fold.replay(fixture.inputs.nodes.map(toInput), stageBatches());
}

describe("geometry", () => {
  it("wraps labels and sizes boxes exactly as the executable spec", () => {
    for (const [label, expected] of Object.entries(fixture.expected.geom)) {
      const g = geomOf(label);
      assert.deepEqual(g.lines, expected.lines, label);
      assert.equal(g.h, expected.h, label);
      assert.ok(Math.abs(g.w - expected.w) < 0.051, `${label}: w ${g.w} vs ${expected.w}`);
    }
  });

  it("middle-ellipsizes labels beyond three lines", () => {
    const lines = wrapLabel(Array.from({ length: 6 }, () => "AAAABBBBCCCC").join("_"));
    assert.equal(lines.length, 3);
    assert.ok(lines[2].startsWith("…"));
  });
});

describe("chronological fold vs golden fixture", () => {
  const fold = replayFixture();

  it("reproduces the strata exactly", () => {
    assert.equal(fold.maxLayer, fixture.expected.maxLayer);
    for (const [label, layer] of Object.entries(fixture.expected.layers)) {
      assert.equal(fold.layers.get(label), layer, label);
    }
  });

  it("reproduces strands, lanes, and continuations exactly", () => {
    assert.equal(fold.strands.length, fixture.expected.strands.length);
    for (const exp of fixture.expected.strands) {
      const st = fold.strands[exp.idx];
      assert.deepEqual(
        { idx: st.idx, parent: st.parent, lit: st.lit, start: st.start, end: st.end, nodes: st.nodes },
        { idx: exp.idx, parent: exp.parent, lit: exp.lit, start: exp.start, end: exp.end, nodes: exp.nodes },
      );
      assert.equal(fold.laneOf.get(exp.idx), exp.lane, `lane of strand ${exp.idx}`);
    }
    for (const [label, idx] of Object.entries(fixture.expected.strandOf)) {
      assert.equal(fold.strandOf.get(label)?.idx, idx, label);
    }
    assert.deepEqual(Object.fromEntries(fold.primParent), fixture.expected.primParent);
  });

  it("reproduces frozen lean and final positions", () => {
    for (const [label, off] of Object.entries(fixture.expected.frozenOff)) {
      assert.ok(Math.abs(fold.frozenOff.get(label)! - off) < 1e-3, label);
    }
    for (const [label, x] of Object.entries(fixture.expected.xsFold)) {
      assert.ok(
        Math.abs(fold.xs.get(label)! - x) <= 1e-3,
        `${label}: x ${fold.xs.get(label)} vs ${x}`,
      );
    }
  });

  it("reproduces growth stability: stats, zero bumps, zero rewires", () => {
    assert.equal(fold.bumps, fixture.expected.bumps);
    assert.equal(fold.bumps, 0);
    assert.equal(fold.stageStats.length, fixture.expected.stageStats.length);
    fixture.expected.stageStats.forEach((exp, i) => {
      const got = fold.stageStats[i];
      assert.equal(got.stage, exp.stage);
      assert.equal(got.added, exp.added);
      assert.equal(got.maxDl, exp.maxDl, `stage ${exp.stage} maxDl`);
      assert.ok(Math.abs(got.maxDx - exp.maxDx) < 0.06, `stage ${exp.stage} maxDx ${got.maxDx}`);
      assert.ok(Math.abs(got.meanDx - exp.meanDx) < 0.06, `stage ${exp.stage} meanDx`);
      assert.ok(got.maxDx <= 31, "bounded per-stage motion");
    });
  });

  it("keeps every stratum separated by the minimum gap", () => {
    const byLayer = new Map<number, string[]>();
    for (const [label, layer] of fold.layers) {
      byLayer.set(layer, [...(byLayer.get(layer) ?? []), label]);
    }
    for (const ns of byLayer.values()) {
      ns.sort((a, b) => fold.xs.get(a)! - fold.xs.get(b)!);
      for (let i = 0; i + 1 < ns.length; i++) {
        const a = ns[i];
        const b = ns[i + 1];
        const gap =
          fold.xs.get(b)! - fold.geom.get(b)!.w / 2 - (fold.xs.get(a)! + fold.geom.get(a)!.w / 2);
        assert.ok(gap >= MIN_GAP, `${a} | ${b}: gap ${gap}`);
      }
    }
  });

  it("reports the edgeless node set", () => {
    assert.deepEqual(fold.edgeless(), fixture.expected.edgeless);
  });
});

describe("per-stage replay snapshots", () => {
  it("matches every intermediate stage of the recorded history", () => {
    const byLabel = new Map(fixture.inputs.nodes.map((n) => [n.label, toInput(n)]));
    const fold = new Fold();
    stageBatches().forEach((batch, i) => {
      fold.insertBatch(batch.map((label) => byLabel.get(label)!));
      const snap = fixture.expected.stages[i];
      for (const [label, [x, layer]] of Object.entries(snap)) {
        assert.equal(fold.layers.get(label), layer, `stage ${i + 1}: layer of ${label}`);
        assert.ok(
          Math.abs(fold.xs.get(label)! - x) <= 1e-3,
          `stage ${i + 1}: x of ${label}: ${fold.xs.get(label)} vs ${x}`,
        );
      }
    });
  });
});

describe("fold state machine", () => {
  it("incremental insertion equals whole-history replay", () => {
    const byLabel = new Map(fixture.inputs.nodes.map((n) => [n.label, toInput(n)]));
    const batches = stageBatches();
    const whole = replayFixture();
    const partial = Fold.replay(
      batches.slice(0, 4).flatMap((b) => b.map((label) => byLabel.get(label)!)),
      batches.slice(0, 4),
    );
    for (const batch of batches.slice(4)) {
      partial.insertBatch(batch.map((label) => byLabel.get(label)!));
    }
    assert.deepEqual(partial.serialize(), whole.serialize());
    assert.deepEqual([...partial.xs], [...whole.xs]);
  });

  it("created_at replay batching is deterministic", () => {
    const inputs = fixture.inputs.nodes.map(toInput);
    const a = Fold.replay(inputs);
    const b = Fold.replay(inputs);
    assert.deepEqual(a.serialize(), b.serialize());
    assert.deepEqual([...a.xs], [...b.xs]);
    assert.equal(a.bumps, 0);
  });

  it("serialize → deserialize is the identity, and folding continues identically", () => {
    const byLabel = new Map(fixture.inputs.nodes.map((n) => [n.label, toInput(n)]));
    const batches = stageBatches();
    const live = Fold.replay(
      batches.slice(0, 6).flatMap((b) => b.map((label) => byLabel.get(label)!)),
      batches.slice(0, 6),
    );
    const revived = Fold.deserialize(
      JSON.parse(JSON.stringify(live.serialize())),
      batches.slice(0, 6).flatMap((b) => b.map((label) => byLabel.get(label)!)),
    );
    assert.deepEqual([...revived.layers], [...live.layers]);
    assert.deepEqual([...revived.xs], [...live.xs]);
    for (const batch of batches.slice(6)) {
      live.insertBatch(batch.map((label) => byLabel.get(label)!));
      revived.insertBatch(batch.map((label) => byLabel.get(label)!));
    }
    assert.deepEqual(revived.serialize(), live.serialize());
    assert.deepEqual([...revived.xs], [...live.xs]);
  });

  it("removal drops the node, keeps every frozen assignment, recomputes strata", () => {
    const fold = replayFixture();
    const before = fold.serialize();
    const victim = "ANNODE_SYMBOL_FUNCTION_PARAMETER_CLASSIFICATION"; // a leaf
    assert.ok(fold.nodes.has(victim));
    const victimStrand = fold.strandOf.get(victim)!.idx;
    fold.removeNodes([victim]);
    assert.ok(!fold.nodes.has(victim));
    assert.ok(!fold.strandOf.has(victim));
    assert.ok(!fold.frozenOff.has(victim));
    assert.ok(!fold.xs.has(victim));
    const after = fold.serialize();
    for (const st of after.strands) {
      const beforeSt = before.strands[st.idx];
      if (st.idx === victimStrand) {
        assert.deepEqual(st.nodes, beforeSt.nodes.filter((n) => n !== victim));
      } else {
        assert.deepEqual(st.nodes, beforeSt.nodes);
      }
    }
    assert.deepEqual(after.laneOf, before.laneOf);
    for (const [label, off] of Object.entries(after.frozenOff)) {
      assert.equal(off, before.frozenOff[label]);
    }
  });

  it("removing a whole strand releases its lane interval for reuse", () => {
    const fold = replayFixture();
    const solo = fold.strands.find((s) => s.nodes.length === 1)!;
    const slot = fold.laneOf.get(solo.idx)!;
    fold.removeNodes([...solo.nodes]);
    assert.ok(fold.lanes[slot].every(([, , idx]) => idx !== solo.idx));
  });

  it("dependency edits on a node placed with known deps never revise strand, lane, or lean", () => {
    const fold = replayFixture();
    const before = fold.serialize();
    const label = "ACNODE_2024_X2_PRODUCT_MAP_ESTIMATE_TERM";
    const newDeps = [...fold.nodes.get(label)!.deps, "BANODESA_VECTOR_MAP_ESTIMATE_FUNCTION_COEFFICIENT"];
    fold.setDependencies(label, newDeps);
    const after = fold.serialize();
    assert.deepEqual(after.laneOf, before.laneOf);
    assert.deepEqual(after.frozenOff, before.frozenOff);
    assert.deepEqual(after.contChild, before.contChild);
    assert.deepEqual(after.primParent, before.primParent);
    after.strands.forEach((st, i) => assert.deepEqual(st.nodes, before.strands[i].nodes));
    // layers and separation recompute; the invariant that matters is no overlap
    const byLayer = new Map<number, string[]>();
    for (const [n, l] of fold.layers) byLayer.set(l, [...(byLayer.get(l) ?? []), n]);
    for (const ns of byLayer.values()) {
      ns.sort((a, b) => fold.xs.get(a)! - fold.xs.get(b)!);
      for (let i = 0; i + 1 < ns.length; i++) {
        const gap =
          fold.xs.get(ns[i + 1])! -
          fold.geom.get(ns[i + 1])!.w / 2 -
          (fold.xs.get(ns[i])! + fold.geom.get(ns[i])!.w / 2);
        assert.ok(gap >= MIN_GAP - 1e-9);
      }
    }
  });

  it("a dependency edit that deepens the strand grows its interval", () => {
    const fold = replayFixture();
    // repoint a single-node strand at a deep leaf (a leaf has no dependents,
    // so the edit cannot create a cycle)
    const label = "BINODE_LEMMA_BOUND_COROLLARY_MAP_FUNCTION_PROPOSITION_SYMBOL";
    const deepLeaf = "ANNODE_SYMBOL_FUNCTION_PARAMETER_CLASSIFICATION";
    const st = fold.strandOf.get(label)!;
    const endBefore = st.end;
    fold.setDependencies(label, [deepLeaf]);
    assert.equal(fold.layers.get(label), fold.layers.get(deepLeaf)! + 1);
    assert.ok(st.end > endBefore);
    assert.ok(st.end >= fold.layers.get(label)!);
  });

  // A node minted ahead of its still-prenode deps arrives dependency-less
  // (the live path stable-filters dep lists at insertion): it founds a solo
  // parentless strand at the base stratum. When the deps materialize, the
  // placement re-freezes once against them — otherwise the layer recompute
  // floats the node to the top of a far lane with nothing beneath it.
  it("first-deps edit re-homes a solo dependency-less strand (join)", () => {
    const t = (i: number) => `2026-01-0${i}T00:00:00Z`;
    const fold = Fold.replay([
      { label: "A", createdAt: t(1), deps: [], lit: false },
      { label: "B", createdAt: t(2), deps: ["A"], lit: false },
    ]);
    fold.insertBatch([{ label: "X", createdAt: t(3), deps: [], lit: false }]);
    const soloIdx = fold.strandOf.get("X")!.idx;
    assert.notEqual(soloIdx, fold.strandOf.get("B")!.idx);
    assert.equal(fold.layers.get("X"), 0);
    // a hand-added first edge (no rehome flag) keeps the §2.2 no-teleport rule
    fold.setDependencies("X", ["B"]);
    assert.equal(fold.strandOf.get("X")!.idx, soloIdx);
    fold.setDependencies("X", []);
    fold.setDependencies("X", ["B"], true);
    // B had no continuation, so X joins B's strand as its cont child
    assert.equal(fold.strandOf.get("X")!.idx, fold.strandOf.get("B")!.idx);
    assert.equal(fold.contChild.get("B"), "X");
    assert.equal(fold.primParent.get("X"), "B");
    assert.equal(fold.layers.get("X"), 2);
    assert.deepEqual(fold.strands[soloIdx].nodes, []);
    const releasedSlot = fold.laneOf.get(soloIdx);
    if (releasedSlot !== undefined) {
      assert.ok(fold.lanes[releasedSlot].every(([, , idx]) => idx !== soloIdx));
    }
  });

  it("first-deps edit re-homes to a branch strand when the parent has a continuation", () => {
    const t = (i: number) => `2026-01-0${i}T00:00:00Z`;
    const fold = Fold.replay([
      { label: "A", createdAt: t(1), deps: [], lit: false },
      { label: "B", createdAt: t(2), deps: ["A"], lit: false },
      { label: "C", createdAt: t(3), deps: ["B"], lit: false },
    ]);
    fold.insertBatch([{ label: "X", createdAt: t(4), deps: [], lit: false }]);
    fold.setDependencies("X", ["B"], true);
    // B's continuation is C, so X founds a branch strand parented on B's
    const home = fold.strandOf.get("X")!;
    assert.notEqual(home.idx, fold.strandOf.get("B")!.idx);
    assert.equal(home.parent, fold.strandOf.get("B")!.idx);
    assert.deepEqual(home.nodes, ["X"]);
    assert.equal(fold.layers.get("X"), 2);
    assert.equal(home.start, 2);
    assert.equal(home.end, 2);
    // the lane sits in the parent-relative candidate window, not the far edge
    const parentSlot = fold.laneOf.get(fold.strandOf.get("B")!.idx)!;
    const homeSlot = fold.laneOf.get(home.idx)!;
    assert.ok(Math.abs(homeSlot - parentSlot) <= 4);
  });
});
