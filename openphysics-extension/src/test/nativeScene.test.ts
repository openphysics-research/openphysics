import { strict as assert } from "node:assert";
import { describe, it } from "node:test";
import { buildNativeScene, type NativeSceneContext } from "../webview/graph/nativeScene";
import { nodeClasses } from "../webview/graph/adapter";
import type { NativeDisplayObject, NativeLayoutSnapshot, NativeSourceNode } from "../webview/graph/nativeTypes";

function box(x: number, y: number, width: number, height: number, present = true): NativeDisplayObject {
  return { x: String(x), y: String(y), width: String(width), height: String(height), present };
}

function node(id: string, label: string): NativeSourceNode {
  return { id, label, status: "accepted", description: `Description ${label}`, review_state: "unreviewed",
    flagged: false, flag_reason: null, flag_source: null, flag_source_label: null,
    dependencies: [], tags: [], created_at: null, updated_at: null, paper_references: [],
    content_preview: `Preview ${label}`, pending_proposals: [], target_id: "target",
    stage_id: "aS:stage-uid", goal_id: "aG:target" };
}

function snapshot(): NativeLayoutSnapshot {
  const a = node("node-a", "ALPHA"), b = node("node-b", "BETA");
  a.flagged = true; a.flag_source = "inherited"; a.flag_source_label = "SOURCE";
  a.flag_reason = "Reason"; a.tags = ["physics"]; a.pending_proposals = [3];
  a.paper_references = ["paper:article.tex:12"]; a.target_id = "independent-target";
  b.dependencies = ["ALPHA", "outside-native-graph"]; b.review_state = "trusted";
  return { status: "ready", revision: 7, generation: "1", fingerprint: "paired-fingerprint",
    updating: false, error: null, presentation: { stage_header: "24", goal_header: "32" },
    scene: {
      nodes: [a, b],
      stages: [{ id: "aS:stage-uid", uid: "stage-uid", handle: "draft:STAGE", description: "Paired Stage prose",
        state: "resolved", target_id: "target", goal_id: "aG:target", created_at: null, updated_at: null,
        resolved_at: null, unlisted: false, stale: true,
        stale_products: [{ uid: "node-a", label: "ALPHA", label_snapshot: "OLD", reason: "moved" }] }],
      goals: [{ id: "aG:target", target_id: "target", label: "Paired Goal", state: "active", active: true,
        dependencies: [], created_at: null, updated_at: null, unlisted: false }],
      edges: [{ bottom: "node-a", top: "node-b" }],
    },
    geometry: { generation: "1", nodeCount: 2, stageCount: 1, goalCount: 1, edgeCount: 1,
      objects: [box(140, 240, 120, 40), box(240, 360, 100, 50), box(120, 220, 320, 260),
        box(100, 200, 360, 330), box(80, 180, 420, 380)],
      edgeOffsets: [0, 4], points: [{ x: "200", y: "280" }, { x: "200", y: "320" },
        { x: "290", y: "340" }, { x: "290", y: "360" }],
    } };
}

function translate(input: NativeLayoutSnapshot, dx: bigint, dy: bigint): void {
  for (const object of input.geometry!.objects) if (object.present) {
    object.x = String(BigInt(object.x) + dx); object.y = String(BigInt(object.y) + dy);
  }
  for (const point of input.geometry!.points) {
    point.x = String(BigInt(point.x) + dx); point.y = String(BigInt(point.y) + dy);
  }
}

function emptySnapshot(presentRoot = false): NativeLayoutSnapshot {
  const input = snapshot(); input.scene = { nodes: [], stages: [], goals: [], edges: [] };
  input.geometry = { generation: "1", nodeCount: 0, stageCount: 0, goalCount: 0, edgeCount: 0,
    objects: [box(0, 0, 0, 0, presentRoot)], edgeOffsets: [0], points: [] };
  return input;
}

describe("native paired scene projection", () => {
  it("carries both flags into the rendered scene and falls back on legacy payloads", () => {
    const input = snapshot();
    let node = buildNativeScene(input).nodes.get("ALPHA")!;
    assert.ok(nodeClasses(node).includes("flag-inherited"));
    assert.ok(!nodeClasses(node).includes("flag-tip"));
    Object.assign(input.scene!.nodes[0], {
      flag_source: "direct", flag_source_label: null, flag_inherited_from: "SOURCE",
    });
    node = buildNativeScene(input).nodes.get("ALPHA")!;
    assert.equal(Reflect.get(node, "flagInheritedFrom"), "SOURCE");
    assert.ok(nodeClasses(node).includes("flag-tip"));
    assert.ok(nodeClasses(node).includes("flag-inherited"));
  });
  it("preserves rectangles and all route bends under one y inversion and origin", () => {
    const input = snapshot(), before = structuredClone(input);
    const scene = buildNativeScene(input);
    const a = scene.nodes.get("ALPHA")!, b = scene.nodes.get("BETA")!;
    assert.deepEqual([a.x, a.y, a.w, a.h], [120, 300, 120, 40]);
    assert.deepEqual([b.x, b.y, b.w, b.h], [210, 175, 100, 50]);
    assert.deepEqual(scene.edges[0].points, [{ x: 120, y: 280 }, { x: 120, y: 240 },
      { x: 210, y: 220 }, { x: 210, y: 200 }]);
    assert.equal(scene.edges[0].dep, "ALPHA"); assert.equal(scene.edges[0].child, "BETA");
    const stage = scene.hierarchy.stages[0], goal = scene.hierarchy.goals[0];
    assert.deepEqual(stage.surface.bounds, { x0: 40, y0: 80, x1: 360, y1: 340 });
    assert.deepEqual(stage.surface.pieces, [stage.surface.bounds]);
    assert.deepEqual(stage.surface.outlines[0].points, [{ x: 40, y: 80 }, { x: 360, y: 80 },
      { x: 360, y: 340 }, { x: 40, y: 340 }]);
    assert.deepEqual(stage.headerBounds, { x0: 40, y0: 80, x1: 360, y1: 104 });
    assert.deepEqual(goal.surface.bounds, { x0: 20, y0: 30, x1: 380, y1: 360 });
    assert.deepEqual(goal.headerBounds, { x0: 20, y0: 30, x1: 380, y1: 62 });
    assert.deepEqual(scene.bounds, { x0: 0, y0: 0, x1: 420, y1: 380 });
    assert.deepEqual([scene.width, scene.height], [460, 420]);
    assert.equal(a.layer, 0); assert.equal(b.layer, 1);
    assert.deepEqual(input, before);
  });

  it("retains stable IDs, metadata, hierarchy membership, and authored action IDs", () => {
    const scene = buildNativeScene(snapshot());
    const a = scene.nodes.get("ALPHA")!, b = scene.nodes.get("BETA")!;
    assert.equal(a.id, "node-a"); assert.equal(a.description, "Description ALPHA");
    assert.equal(a.contentPreview, "Preview ALPHA"); assert.equal(a.flagged, true);
    assert.equal(a.flagSource, "inherited"); assert.equal(a.flagSourceLabel, "SOURCE");
    assert.equal(a.flagReason, "Reason"); assert.deepEqual(a.tags, ["physics"]);
    assert.deepEqual(a.pendingProposals, [3]); assert.equal(a.targetId, "independent-target");
    assert.equal(a.reviewState, null); assert.equal(b.reviewState, "trusted");
    assert.equal(a.lit, true); assert.equal(a.litKey, "paper");
    assert.deepEqual(scene.laneLabels, [{ x: 120, y: 300, text: "⧉ paper" }]);
    assert.deepEqual(a.dependents, ["BETA"]); assert.deepEqual(b.deps, ["ALPHA"]);
    assert.equal(a.edgeless, false); assert.equal(b.edgeless, false);
    const stage = scene.hierarchy.stages[0], goal = scene.hierarchy.goals[0];
    assert.equal(stage.id, "aS:stage-uid"); assert.equal(stage.presentationId, "draft:STAGE");
    assert.equal(stage.prenodeLabel, "draft:STAGE"); assert.equal(stage.title, "STAGE");
    assert.equal(stage.description, "Paired Stage prose"); assert.equal(stage.stale, true);
    assert.deepEqual(stage.staleProducts, [{ uid: "node-a", label: "ALPHA", label_snapshot: "OLD", reason: "moved" }]);
    assert.deepEqual(stage.memberLabels, ["ALPHA", "BETA"]); assert.equal(stage.leafCount, 2);
    assert.equal(stage.goalId, "aG:target"); assert.equal(goal.title, "Paired Goal");
    assert.deepEqual(goal.stageIds, ["aS:stage-uid"]);
    assert.equal(scene.regions[0].id, "aG:target"); assert.equal(scene.regions[0].targetId, "target");
  });

  it("subtracts huge signed integer offsets before Number conversion", () => {
    const shifted = snapshot(), expected = buildNativeScene(snapshot());
    const dx = 9007199254741997n, dy = -9007199254751999n;
    translate(shifted, dx, dy);
    const { nativeOrigin, ...actual } = buildNativeScene(shifted);
    const { nativeOrigin: initialOrigin, ...original } = expected;
    assert.deepEqual(initialOrigin, { x: "80", y: "560" });
    assert.deepEqual(nativeOrigin, { x: String(80n + dx), y: String(560n + dy) });
    assert.deepEqual(actual, original);
  });

  it("keeps unchanged nodes, surfaces, and routes fixed while the root grows upward", () => {
    const first = buildNativeScene(snapshot()), grown = snapshot();
    grown.generation = grown.geometry!.generation = "2";
    grown.geometry!.objects[4].height = "480";
    const next = buildNativeScene(grown, undefined, first.nativeOrigin);
    assert.deepEqual(next.nativeOrigin, first.nativeOrigin);
    assert.deepEqual(next.nodes, first.nodes); assert.deepEqual(next.edges, first.edges);
    assert.deepEqual(next.hierarchy.stages, first.hierarchy.stages);
    assert.deepEqual(next.hierarchy.goals, first.hierarchy.goals);
    assert.deepEqual(next.bounds, { x0: 0, y0: -100, x1: 420, y1: 380 });
  });

  it("keeps native bounds independent of uncurated drafts as the structure grows", () => {
    const first = buildNativeScene(snapshot()), grown = snapshot();
    grown.geometry!.objects[4].x = "60"; grown.geometry!.objects[4].height = "480";
    const context: NativeSceneContext = { nodes: [{ label: "draft:new", status: "prenode" }], clusters: [], targets: [] };
    const next = buildNativeScene(grown, context, first.nativeOrigin);
    assert.deepEqual(next.nodes, first.nodes); assert.deepEqual(next.edges, first.edges);
    assert.deepEqual(next.bounds, { x0: -20, y0: -100, x1: 400, y1: 380 });
    assert.deepEqual([next.width, next.height], [460, 520]);
    assert.deepEqual(next.drafts, [{ handle: "draft:new", description: "", deps: [] }]);
    context.nodes[0].dependencies = ["ALPHA"];
    const anchored = buildNativeScene(grown, context, first.nativeOrigin);
    assert.deepEqual(anchored.bounds, next.bounds);
    assert.deepEqual(anchored.drafts[0].deps, ["ALPHA"]);
  });

  it("leaves an initial empty scene origin unset, including a present zero-sized root", () => {
    const context: NativeSceneContext = { nodes: [{ label: "draft:new", status: "prenode" }], clusters: [], targets: [] };
    for (const presentRoot of [false, true]) {
      const empty = buildNativeScene(emptySnapshot(presentRoot), context);
      assert.equal(empty.nativeOrigin, undefined);
      const populated = snapshot();
      translate(populated, -(1n << 63n) + 1000n, (1n << 63n) - 1000n);
      const next = buildNativeScene(populated, context, empty.nativeOrigin);
      assert.deepEqual(next.nodes, buildNativeScene(snapshot()).nodes);
      assert.ok(next.nativeOrigin);
    }
  });

  it("retains large origins across growth and later empty generations", () => {
    const input = snapshot(), dx = -(1n << 63n) + 1000n, dy = (1n << 63n) - 501n;
    translate(input, dx, dy);
    const first = buildNativeScene(input);
    // The upper edge may exceed i64 even though y and height separately fit.
    assert.ok(BigInt(first.nativeOrigin!.y) > (1n << 63n) - 1n);
    input.geometry!.objects[4].height = "480";
    const next = buildNativeScene(input, undefined, first.nativeOrigin);
    assert.deepEqual(next.nodes, first.nodes); assert.deepEqual(next.edges, first.edges);
    assert.deepEqual(next.nativeOrigin, first.nativeOrigin);
    const empty = buildNativeScene(emptySnapshot(true), undefined, next.nativeOrigin);
    assert.deepEqual(empty.nativeOrigin, first.nativeOrigin);
    assert.deepEqual(empty.bounds, { x0: 0, y0: 0, x1: 0, y1: 0 });
  });

  it("preserves exact half-integer centers for odd dimensions", () => {
    const input = snapshot(); input.geometry!.objects[0].width = "121";
    const a = buildNativeScene(input).nodes.get("ALPHA")!;
    assert.equal(a.x, 120.5); assert.equal(a.x - a.w / 2, 60); assert.equal(a.x + a.w / 2, 181);
  });

  it("uses accepted header parameters without changing container bounds", () => {
    const input = snapshot(); input.presentation = { stage_header: "11", goal_header: "17" };
    const scene = buildNativeScene(input);
    assert.equal(scene.hierarchy.stages[0].headerBounds.y1, 91);
    assert.equal(scene.hierarchy.goals[0].headerBounds.y1, 47);
    assert.deepEqual(scene.hierarchy.stages[0].surface.bounds, { x0: 40, y0: 80, x1: 360, y1: 340 });
  });

  it("preserves wire order and multiplicity and deduplicates only adjacent equal points", () => {
    const input = snapshot(), display = input.geometry!;
    input.scene!.edges.push({ bottom: "node-b", top: "node-a" }, { bottom: "node-a", top: "node-b" });
    const route = display.points.map((point) => ({ ...point }));
    display.edgeCount = 3; display.points = [...route, ...[...route].reverse(), ...route];
    display.edgeOffsets = [0, 4, 8, 12];
    display.points.splice(1, 0, { ...display.points[0] });
    display.edgeOffsets = [0, 5, 9, 13];
    const edges = buildNativeScene(input).edges;
    assert.deepEqual(edges.map((edge) => [edge.dep, edge.child]), [["ALPHA", "BETA"], ["BETA", "ALPHA"], ["ALPHA", "BETA"]]);
    assert.deepEqual(edges[0].points, edges[2].points);
    assert.deepEqual(edges[1].points, [...edges[0].points!].reverse());
  });

  it("uses context for prenodes and clusters while retaining paired stable metadata", () => {
    const context: NativeSceneContext = { nodes: [
      { label: "ALPHA", status: "locked", description: "Newer stable prose", dependencies: ["BETA"] },
      { label: "draft:INSPECTOR", draft_handle: "draft:STAGE", status: "prenode", description: "Newer Stage prose",
        content_preview: "Prenode preview", dependencies: ["ALPHA"], pending_proposals: [9], stale: false },
    ], clusters: [{ cluster_id: "cluster", label: "Cluster", summary: "Summary", member_ids: ["ALPHA", "BETA", "future"] }],
    targets: [{ id: "target", label: "Newer Goal", state: "done", deliverables: ["Newer inventory"] }] };
    const scene = buildNativeScene(snapshot(), context), a = scene.nodes.get("ALPHA")!;
    assert.equal(a.status, "accepted"); assert.equal(a.description, "Description ALPHA");
    assert.deepEqual(a.deps, []); assert.deepEqual(a.clusterIds, ["cluster"]);
    assert.equal(scene.hierarchy.stages[0].prenodeLabel, "draft:INSPECTOR");
    assert.equal(scene.hierarchy.stages[0].description, "Paired Stage prose");
    assert.equal(scene.hierarchy.stages[0].contentPreview, "Prenode preview");
    assert.deepEqual(scene.hierarchy.stages[0].pendingProposals, [9]); assert.equal(scene.hierarchy.stages[0].stale, true);
    assert.equal(scene.hierarchy.goals[0].title, "Paired Goal"); assert.equal(scene.hierarchy.goals[0].state, "active");
    assert.deepEqual(scene.regions.find((region) => region.kind === "target")!.deliverables, ["Newer inventory"]);
    assert.deepEqual(scene.regions.find((region) => region.kind === "cluster")!.members, ["ALPHA", "BETA"]);
    assert.deepEqual(scene.drafts, [{ handle: "draft:STAGE", description: "Newer Stage prose", deps: ["ALPHA"] }]);
    assert.deepEqual(scene.edges[0].points, buildNativeScene(snapshot()).edges[0].points);
  });

  it("renders synthetic Unlisted containers without forging authored actions", () => {
    const input = snapshot(), source = input.scene!;
    const goal = source.goals[0], stage = source.stages[0];
    goal.id = "urn:openphysics:layout:v2:unlisted-goal"; goal.target_id = null;
    goal.label = "Unlisted"; goal.state = null; goal.unlisted = true;
    stage.id = "urn:openphysics:layout:v2:unlisted-stage:goal"; stage.goal_id = goal.id;
    stage.handle = null; stage.uid = null; stage.target_id = null; stage.state = null; stage.unlisted = true;
    for (const node of source.nodes) { node.stage_id = stage.id; node.goal_id = goal.id; node.target_id = null; }
    const scene = buildNativeScene(input);
    assert.equal(scene.hierarchy.stages[0].title, "Unlisted");
    assert.equal(scene.hierarchy.stages[0].prenodeLabel, null); assert.equal(scene.regions[0].targetId, null);
    assert.equal(scene.hierarchy.goals[0].id, goal.id); assert.equal(scene.hierarchy.goals[0].state, "");
    assert.deepEqual(scene.hierarchy.goals[0].stageIds, [stage.id]);
  });

  it("skips absent empty surfaces while retaining their stable inventory IDs", () => {
    const input = snapshot();
    input.scene!.stages.push({ ...input.scene!.stages[0], id: "aS:empty", uid: "empty", handle: "draft:EMPTY", stale: false });
    input.geometry!.stageCount = 2; input.geometry!.objects.splice(3, 0, box(0, 0, 0, 0, false));
    const scene = buildNativeScene(input);
    assert.equal(scene.hierarchy.stages.length, 1);
    assert.deepEqual(scene.hierarchy.goals[0].stageIds, ["aS:stage-uid", "aS:empty"]);
  });

  it("keeps an empty graph's native bounds unchanged when an uncurated draft is present", () => {
    const input = emptySnapshot();
    const empty = buildNativeScene(input);
    assert.equal(empty.nodes.size, 0); assert.deepEqual(empty.hierarchy.stages, []);
    assert.deepEqual([empty.width, empty.height], [40, 40]);
    const scene = buildNativeScene(input, { nodes: [{ label: "draft:new", status: "prenode" }], clusters: [], targets: [] });
    assert.deepEqual(scene.bounds, { x0: 0, y0: 0, x1: 0, y1: 0 });
    assert.deepEqual([scene.width, scene.height], [40, 40]);
    assert.deepEqual(scene.drafts, [{ handle: "draft:new", description: "", deps: [] }]);
    assert.equal(scene.nodes.size, 0);
  });

  it("fits label lines within fixed extents without resizing nodes", () => {
    const input = snapshot(); input.scene!.nodes[0].label = "VERY_LONG_NODE_LABEL_THAT_WOULD_EXCEED_THE_NATIVE_BOX";
    const a = buildNativeScene(input).nodes.get(input.scene!.nodes[0].label)!;
    assert.deepEqual([a.w, a.h], [120, 40]); assert.equal(a.lines.length, 2);
    assert.ok(a.lines.every((line) => Array.from(line).length <= Math.floor((a.w - 24) / 7)));
    assert.ok(a.lines[1].endsWith("…"));
  });

  it("wraps at word boundaries before splitting a long token", () => {
    const input = snapshot(); input.scene!.nodes[0].label = "ALPHA_BETA_GAMMA";
    assert.deepEqual(buildNativeScene(input).nodes.get("ALPHA_BETA_GAMMA")!.lines, ["ALPHA BETA", "GAMMA"]);
    input.scene!.nodes[0].label = "ABCDEFGHIJKLMNOP";
    assert.deepEqual(buildNativeScene(input).nodes.get("ABCDEFGHIJKLMNOP")!.lines, ["ABCDEFGHIJKLM", "NOP"]);
  });

  it("preserves BOM and opaque stable IDs without normalization", () => {
    const input = snapshot(); input.scene!.nodes[0].id = "\uFEFFnode-e\u0301";
    input.scene!.edges[0].bottom = input.scene!.nodes[0].id;
    assert.equal(buildNativeScene(input).nodes.get("ALPHA")!.id, "\uFEFFnode-e\u0301");
  });
});

describe("native response rejection", () => {
  const malformed: Array<[string, (input: NativeLayoutSnapshot) => void]> = [
    ["missing source", (s) => { s.scene = null; }],
    ["missing geometry", (s) => { s.geometry = null; }],
    ["missing header metrics", (s) => { delete s.presentation; }],
    ["negative header", (s) => { s.presentation!.stage_header = "-1"; }],
    ["oversized header", (s) => { s.presentation!.stage_header = "261"; }],
    ["mismatched generation", (s) => { s.geometry!.generation = "2"; }],
    ["zero generation", (s) => { s.generation = "0"; }],
    ["generation overflow", (s) => { s.generation = "18446744073709551616"; }],
    ["mismatched count", (s) => { s.geometry!.nodeCount = 3; }],
    ["fractional count", (s) => { s.geometry!.nodeCount = 2.5; }],
    ["negative count", (s) => { s.geometry!.edgeCount = -1; }],
    ["truncated objects", (s) => { s.geometry!.objects.pop(); }],
    ["absent node", (s) => { s.geometry!.objects[0] = box(0, 0, 0, 0, false); }],
    ["absent nonempty Stage", (s) => { s.geometry!.objects[2] = box(0, 0, 0, 0, false); }],
    ["absent nonempty Goal", (s) => { s.geometry!.objects[3] = box(0, 0, 0, 0, false); }],
    ["absent root", (s) => { s.geometry!.objects[4] = box(0, 0, 0, 0, false); }],
    ["nonzero absent object", (s) => { s.geometry!.objects[2].present = false; }],
    ["negative size", (s) => { s.geometry!.objects[0].width = "-1"; }],
    ["unsafe dimension", (s) => { s.geometry!.objects[0].width = "9007199254740992"; }],
    ["i64 overflow", (s) => { s.geometry!.objects[0].x = "9223372036854775808"; }],
    ["exponent coordinate", (s) => { s.geometry!.points[0].x = "1e2"; }],
    ["fractional coordinate", (s) => { s.geometry!.points[0].x = "1.5"; }],
    ["leading-zero coordinate", (s) => { s.geometry!.points[0].x = "010"; }],
    ["unsafe coordinate span", (s) => { s.geometry!.points[0].x = "9007199254741072"; }],
    ["incorrect first offset", (s) => { s.geometry!.edgeOffsets[0] = 1; }],
    ["incorrect final offset", (s) => { s.geometry!.edgeOffsets[1] = 3; }],
    ["missing offset", (s) => { s.geometry!.edgeOffsets.pop(); }],
    ["collapsed route", (s) => { s.geometry!.points.fill({ x: "200", y: "280" }); }],
    ["coincident endpoints", (s) => { s.geometry!.points[3] = { ...s.geometry!.points[0] }; }],
    ["unknown edge node", (s) => { s.scene!.edges[0].bottom = "unknown"; }],
    ["self edge", (s) => { s.scene!.edges[0].top = "node-a"; }],
    ["duplicate stable ID", (s) => { s.scene!.nodes[1].id = "node-a"; }],
    ["duplicate label", (s) => { s.scene!.nodes[1].label = "ALPHA"; }],
    ["NUL ID", (s) => { s.scene!.nodes[1].id = "node\0id"; }],
    ["invalid surrogate ID", (s) => { s.scene!.nodes[1].id = "node\uD800"; }],
    ["oversized ID", (s) => { s.scene!.nodes[1].id = "é".repeat(2049); }],
    ["unknown Stage", (s) => { s.scene!.nodes[0].stage_id = "unknown"; }],
    ["unknown Goal", (s) => { s.scene!.stages[0].goal_id = "unknown"; }],
    ["node Goal mismatch", (s) => { s.scene!.nodes[0].goal_id = "unknown"; }],
    ["synthetic authored action", (s) => { s.scene!.goals[0].unlisted = true; }],
    ["invalid Stage identity", (s) => { s.scene!.stages[0].handle = null; }],
    ["invalid flag source", (s) => { (s.scene!.nodes[0] as unknown as Record<string, unknown>).flag_source = "other"; }],
    ["invalid tags", (s) => { (s.scene!.nodes[0] as unknown as Record<string, unknown>).tags = null; }],
    ["invalid proposals", (s) => { s.scene!.nodes[0].pending_proposals = [1.5]; }],
    ["stale product uid that is not text", (s) => {
      (s.scene!.stages[0].stale_products![0] as unknown as Record<string, unknown>).uid = 7;
    }],
    ["stale product label that is neither text nor null", (s) => {
      (s.scene!.stages[0].stale_products![0] as unknown as Record<string, unknown>).label = 7;
    }],
  ];
  for (const [name, mutate] of malformed) it(`rejects ${name}`, () => {
    const input = snapshot(); mutate(input);
    assert.throws(() => buildNativeScene(input), /Native layout:/);
  });

  it("accepts and copies a vanished stale product with no current label", () => {
    const input = snapshot();
    const vanished = { uid: "node-gone", label: null, label_snapshot: "GONE", reason: "vanished" as const };
    input.scene!.stages[0].stale_products = [vanished];
    const stage = buildNativeScene(input).hierarchy.stages[0];
    assert.deepEqual(stage.staleProducts, [vanished]);
    assert.notEqual(stage.staleProducts[0], vanished);
  });

  it("rejects a half-integer center that Number would round", () => {
    const input = snapshot();
    input.geometry!.objects[4].x = "0"; input.geometry!.objects[4].width = "9007199254740941";
    input.geometry!.objects[0].x = "9007199254740931"; input.geometry!.objects[0].width = "1";
    assert.throws(() => buildNativeScene(input), /node center x cannot be represented exactly/);
  });

  it("rejects malformed or unrepresentable retained frames", () => {
    assert.throws(() => buildNativeScene(snapshot(), undefined, { x: "1.5", y: "560" }), /decimal integer/);
    assert.throws(() => buildNativeScene(snapshot(), undefined, { x: "-9223372036854775808", y: "560" }), /exact canvas integer range/);
  });
});
