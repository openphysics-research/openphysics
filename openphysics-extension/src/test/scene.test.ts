import { strict as assert } from "node:assert";
import { describe, it } from "node:test";

import type { GraphHierarchyPayloadV1 } from "../webview/graph/hierarchyTypes";
import {
  GraphPayloadNode,
  InitPayload,
  buildScene,
  paperKey,
} from "../webview/graph/scene";

function product(label: string, sort_order: number) {
  return { label, label_snapshot: `${label} snapshot`, sort_order };
}

function home(label: string, stage: string | null, targetId: string | null) {
  return {
    label,
    target_id: targetId,
    stage_handles: stage ? [stage] : [],
    origin_stage_handle: stage,
    origin_stage_method: stage ? "origin-report-match" as const : "no-stage-membership" as const,
    origin_stage_ambiguous: false,
    origin_stage_candidate_handles: stage ? [stage] : [],
    update_stage_handles: [],
    pre_origin_stage_handles: [],
  };
}

function hierarchy(identity = "scene-hierarchy-v1"): GraphHierarchyPayloadV1 {
  return {
    schema_version: 1,
    identity,
    goals: [{
      id: "goal-a",
      label: "Primary goal",
      state: "active",
      active: true,
      dependencies: [],
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-04T00:00:00Z",
    }],
    stages: [
      {
        handle: "stage-root",
        description: "literature foundation",
        state: "resolved",
        target_id: "goal-a",
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
        resolved_at: "2026-01-01T00:01:00Z",
        products: [product("ROOT_LIT", 0)],
        update_products: [],
        pre_origin_products: [],
        unclassified_products: [],
      },
      {
        handle: "stage-mid",
        description: "first derivation",
        state: "open",
        target_id: "goal-a",
        created_at: "2026-01-02T00:00:00Z",
        updated_at: "2026-01-02T00:00:00Z",
        resolved_at: null,
        products: [product("MID", 0)],
        update_products: [],
        pre_origin_products: [],
        unclassified_products: [],
      },
      {
        handle: "stage-leaf",
        description: "terminal result",
        state: "open",
        target_id: "goal-a",
        created_at: "2026-01-03T00:00:00Z",
        updated_at: "2026-01-03T00:00:00Z",
        resolved_at: null,
        products: [product("LEAF", 0)],
        update_products: [],
        pre_origin_products: [],
        unclassified_products: [],
      },
    ],
    node_homes: [
      home("ROOT_LIT", "stage-root", "goal-a"),
      home("MID", "stage-mid", "goal-a"),
      home("LEAF", "stage-leaf", "goal-a"),
      home("FREE", null, null),
    ],
  };
}

function graphNodes(): GraphPayloadNode[] {
  return [
    {
      label: "ROOT_LIT",
      description: "literature root",
      status: "verified",
      dependencies: [],
      created_at: "2026-01-01T00:00:00Z",
      paper_references: ["sample2024:paper.tex:12"],
      tags: ["literature"],
      target_id: "goal-a",
    },
    {
      label: "MID",
      description: "middle result",
      status: "provisional",
      dependencies: ["ROOT_LIT"],
      created_at: "2026-01-02T00:00:00Z",
      paper_references: [],
      tags: ["derivation"],
      target_id: "goal-a",
    },
    {
      label: "LEAF",
      description: "terminal result",
      status: "locked",
      dependencies: ["MID"],
      created_at: "2026-01-03T00:00:00Z",
      paper_references: [],
      tags: ["derivation"],
      target_id: "goal-a",
    },
    {
      label: "FREE",
      description: "unconnected result",
      status: "provisional",
      dependencies: [],
      created_at: "2026-01-04T00:00:00Z",
      paper_references: [],
      tags: ["derivation"],
      target_id: null,
    },
    {
      label: "draft:SOMETHING",
      status: "prenode",
      dependencies: ["MID"],
      draft_handle: "draft:SOMETHING",
      draft_resolution_state: "open",
      description: "a queued draft",
    },
  ];
}

function payload(
  foldState?: InitPayload["foldState"],
  identity = "scene-hierarchy-v1",
): InitPayload {
  return {
    nodes: graphNodes(),
    hierarchy: hierarchy(identity),
    clusters: [{
      cluster_id: "cluster-results",
      label: "Results",
      summary: "terminal results",
      member_ids: ["MID", "LEAF"],
    }],
    targets: [{
      id: "goal-a",
      label: "Primary goal",
      state: "active",
      deliverables: ["a result"],
      stageCount: 3,
    }],
    foldState,
  };
}

describe("scene assembly", () => {
  const built = buildScene(payload());
  const { scene, layout } = built;

  it("projects hierarchy nodes exactly and excludes drafts from the graph", () => {
    assert.equal(scene.nodes.size, 4);
    assert.ok(!scene.nodes.has("draft:SOMETHING"));
    assert.equal(scene.drafts.length, 1);
    assert.equal(scene.drafts[0].handle, "draft:SOMETHING");
    assert.equal(scene.drafts[0].description, "a queued draft");
    assert.deepEqual(scene.drafts[0].deps, ["MID"]);
    for (const [label, placed] of layout.nodes) {
      const node = scene.nodes.get(label)!;
      assert.deepEqual(
        { x: node.x, y: node.y, w: node.w, h: node.h, lines: node.lines, layer: node.layer },
        { x: placed.x, y: placed.y, w: placed.width, h: placed.height, lines: placed.lines, layer: placed.layer },
      );
    }
  });

  it("retains every open draft as metadata without letting drafts change scene bounds", () => {
    const withDrafts = payload();
    withDrafts.nodes.push(...Array.from({ length: 10 }, (_, index) => ({
      label: `draft:UNPLACED_${index}`,
      draft_handle: `draft:UNPLACED_${index}`,
      status: "prenode",
      description: `Unplaced draft ${index}`,
      draft_resolution_state: "open",
    })));
    withDrafts.nodes.push({ label: "draft:RESOLVED", status: "prenode", draft_resolution_state: "resolved" });

    const withScene = buildScene(withDrafts).scene;
    const withoutDrafts = payload();
    withoutDrafts.nodes = withoutDrafts.nodes.filter((node) => node.status !== "prenode");
    const withoutScene = buildScene(withoutDrafts).scene;

    assert.equal(withScene.drafts.length, 11);
    assert.ok(withScene.drafts.every((draft) => draft.description.length > 0));
    assert.deepEqual(withScene.bounds, withoutScene.bounds);
    assert.equal(withScene.width, withoutScene.width);
    assert.equal(withScene.height, withoutScene.height);
  });

  it("preserves current dependency edge kinds and uses hierarchy tensions", () => {
    assert.deepEqual(scene.edges.map((edge) => [edge.child, edge.dep]), [
      ["MID", "ROOT_LIT"],
      ["LEAF", "MID"],
    ]);
    assert.ok(scene.edges.every((edge) => edge.kind === "cont"));
    for (const edge of scene.edges) {
      assert.deepEqual(
        edge.tension,
        layout.edgeTensions.get(`${edge.child}→${edge.dep}`) ?? [0.42, 0.42],
      );
    }
  });

  it("exposes Stage and Goal inventories and surfaces explicitly", () => {
    assert.equal(scene.hierarchy.layoutIdentity, layout.layoutIdentity);
    const looseStageId = layout.nodes.get("FREE")!.stageId;
    assert.deepEqual(scene.hierarchy.stages.map((stage) => stage.id), [
      looseStageId, "stage-leaf", "stage-mid", "stage-root",
    ].sort());
    assert.deepEqual(scene.hierarchy.goals.map((goal) => goal.id), ["__untargeted__", "goal-a"]);
    assert.deepEqual(scene.hierarchy.stages.find((stage) => stage.id === "stage-mid")?.memberLabels, ["MID"]);
    assert.deepEqual(scene.hierarchy.goals.find((goal) => goal.id === "goal-a")?.stageIds, [
      "stage-leaf", "stage-mid", "stage-root",
    ]);
    assert.ok(scene.hierarchy.goals.every((goal) => goal.surface.pieces.length > 0));
    assert.ok(scene.bounds.x0 <= layout.bounds.x0 && scene.bounds.x1 >= layout.bounds.x1);
    assert.ok(scene.bounds.y0 <= layout.bounds.y0 && scene.bounds.y1 >= layout.bounds.y1);
    assert.ok(scene.width >= scene.bounds.x1 && scene.height >= scene.bounds.y1);
  });

  it("keeps analytical cluster/target regions, edgeless nodes, and literature labels", () => {
    assert.equal(scene.regions.filter((region) => region.kind === "cluster").length, 1);
    assert.equal(scene.regions.filter((region) => region.kind === "target").length, 1);
    assert.equal(scene.regions.find((region) => region.kind === "target")!.stageCount, 3);
    assert.ok(scene.regions.every((region) => region.outlineD.startsWith("M ")));
    for (const region of scene.regions) {
      const last = region.extents.at(-1)!;
      const row = [...scene.nodes.values()].find((node) => node.layer === last.layer)!;
      assert.equal(region.labelX, last.x0 + 12);
      assert.equal(region.labelY, row.y - layout.diagnostics.rowPitch * 0.52 + 15);
    }
    assert.equal(scene.nodes.get("FREE")!.edgeless, true);
    assert.ok(scene.laneLabels.some((label) => label.text === "⧉ sample2024"));
  });
});

describe("hierarchy fold-state persistence", () => {
  it("restores a valid V2 semantic state with the same authoritative coordinates", () => {
    const fresh = buildScene(payload());
    const restored = buildScene(payload(JSON.parse(JSON.stringify(fresh.layout.state))));
    assert.equal(restored.layout.diagnostics.coldReplay, false);
    for (const [label, placed] of fresh.layout.nodes) {
      const actual = restored.scene.nodes.get(label)!;
      assert.equal(actual.x, placed.x, label);
      assert.equal(actual.y, placed.y, label);
      assert.equal(actual.layer, placed.layer, label);
    }
  });

  it("invalidates an old V1 state and replays hierarchy history", () => {
    const fresh = buildScene(payload());
    const oldV1 = {
      version: 1,
      strands: [{ idx: 99, nodes: ["FREE"], start: 0, end: 0 }],
      frozenOff: { FREE: 999999 },
      arbitraryLegacyPosition: { FREE: { x: -1000, y: -1000 } },
    };
    const cold = buildScene(payload(oldV1));
    assert.equal(cold.layout.diagnostics.coldReplay, true);
    for (const [label, placed] of fresh.layout.nodes) {
      const actual = cold.scene.nodes.get(label)!;
      assert.equal(actual.x, placed.x, label);
      assert.equal(actual.y, placed.y, label);
    }
  });

  it("reconciles compatible V2 state across hierarchy identity changes", () => {
    const fresh = buildScene(payload());
    const restored = buildScene(payload(fresh.layout.state, "different-hierarchy"));
    assert.equal(restored.layout.diagnostics.coldReplay, false);
    assert.equal(restored.layout.layoutIdentity, fresh.layout.layoutIdentity);
    for (const [label, placed] of fresh.layout.nodes) {
      const actual = restored.scene.nodes.get(label)!;
      assert.equal(actual.x, placed.x, label);
      assert.equal(actual.y, placed.y, label);
    }
  });
});

describe("paperKey", () => {
  it("strips file/line/eq suffixes while keeping colons inside the key", () => {
    assert.equal(paperKey("sample2024:paper.tex:12"), "sample2024");
    assert.equal(paperKey("arxiv:2404.01234:main.tex:7:eq3"), "arxiv:2404.01234");
    assert.equal(paperKey("noline"), "noline");
  });

  it("reads left to right, so a numeric equation label is not taken for the line", () => {
    assert.equal(paperKey("Dvali:2000hr:ind.tex:168:1"), "Dvali:2000hr");
    assert.equal(paperKey("Dvali:2000hr:ind.tex:168:eq1"), "Dvali:2000hr");
    assert.equal(paperKey("Dvali:2000hr:ind.tex:168:2.3"), "Dvali:2000hr");
    assert.equal(paperKey("Callebaut:2025uye:main.tex:309-312:action"), "Callebaut:2025uye");
  });

  it("keys a string with no reading by itself", () => {
    for (const ref of ["a::12", ":f:12", "Lee:2020ab:main\n.tex:12", "Lee:2020ab:main.tex:12:eq\r1"]) {
      assert.equal(paperKey(ref), ref);
    }
  });
});

describe("proposal and staleness normalization", () => {
  /** The base payload with a prenode standing in for `stage-mid`, so the
   *  prenode-to-Stage merge has something to carry. */
  function withPrenodeStage(over: Partial<GraphPayloadNode> = {}): InitPayload {
    const base = payload();
    return {
      ...base,
      nodes: [
        ...base.nodes,
        {
          label: "stage-mid",
          status: "prenode",
          dependencies: [],
          draft_handle: "stage-mid",
          draft_resolution_state: "open",
          description: "the mid Stage's prenode",
          ...over,
        },
      ],
    };
  }

  it("defaults pendingProposals to an empty list on a payload that carries none", () => {
    const { scene } = buildScene(payload());
    for (const node of scene.nodes.values()) {
      assert.deepEqual(node.pendingProposals, []);
    }
  });

  it("carries pending_proposals onto the SceneNode as its own array", () => {
    const base = payload();
    const ids = [4, 9];
    const { scene } = buildScene({
      ...base,
      nodes: base.nodes.map((node) =>
        node.label === "MID" ? { ...node, pending_proposals: ids } : node,
      ),
    });
    assert.deepEqual(scene.nodes.get("MID")!.pendingProposals, [4, 9]);
    assert.deepEqual(scene.nodes.get("LEAF")!.pendingProposals, []);
    // A copy, not the payload's array: a later mutation of the wire value must
    // not reach into a built scene.
    ids.push(11);
    assert.deepEqual(scene.nodes.get("MID")!.pendingProposals, [4, 9]);
  });

  it("merges a prenode's proposals and staleness onto its Stage", () => {
    const staleProducts = [
      { uid: "node-mid", label: "MID", label_snapshot: "MID_RECORDED", reason: "moved" as const },
      { uid: "node-gone", label: null, label_snapshot: "GONE", reason: "vanished" as const },
    ];
    const { scene } = buildScene(
      withPrenodeStage({ pending_proposals: [3], stale: true, stale_products: staleProducts }),
    );
    const stage = scene.hierarchy.stages.find((s) => s.prenodeLabel === "stage-mid")!;
    assert.ok(stage, "the Stage found its prenode");
    assert.deepEqual(stage.pendingProposals, [3]);
    assert.equal(stage.stale, true);
    assert.deepEqual(stage.staleProducts, staleProducts);
  });

  it("leaves a Stage with no stale prenode unmarked", () => {
    const { scene } = buildScene(withPrenodeStage());
    const stage = scene.hierarchy.stages.find((s) => s.prenodeLabel === "stage-mid")!;
    assert.equal(stage.stale, false);
    assert.deepEqual(stage.staleProducts, []);
    assert.deepEqual(stage.pendingProposals, []);
  });

  it("leaves a Stage with no prenode at all unmarked", () => {
    const { scene } = buildScene(payload());
    for (const stage of scene.hierarchy.stages) {
      assert.equal(stage.stale, false);
      assert.deepEqual(stage.staleProducts, []);
      assert.deepEqual(stage.pendingProposals, []);
    }
  });

  it("folds staleness into the hierarchy identity the renderer caches by", () => {
    const clean = buildScene(withPrenodeStage()).scene.hierarchy.hierarchyIdentity;
    const stale = buildScene(withPrenodeStage({ stale: true })).scene.hierarchy.hierarchyIdentity;
    assert.equal(clean, "scene-hierarchy-v1", "an unmarked hierarchy keeps the served identity");
    assert.notEqual(stale, clean, "a stale Stage paints differently, so it must recompile");
  });
});
