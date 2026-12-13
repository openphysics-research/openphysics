import { strict as assert } from "node:assert";
import { describe, it } from "node:test";

import {
  assembleScene,
  buildScene,
  GraphPayloadNode,
  InitPayload,
  Scene,
} from "../webview/graph/scene";
import {
  computeView,
  coneDistances,
  deriveSets,
  initialState,
  transition,
} from "../webview/graph/policy";
import type {
  GraphHierarchyPayloadV1,
  HierarchyLayoutResult,
} from "../webview/graph/hierarchyTypes";

/**
 * This is deliberately a pure seam test.  The viewer's Scene owns the graph
 * nodes and the renderer-neutral hierarchy inventory, while the layout result
 * is retained by the scene builder for incremental updates.  Keeping both
 * values in this test lets the checks run without a DOM or Cytoscape while
 * exercising the contracts that composition must preserve.
 */
interface HierarchyBackedScene {
  graph: Scene;
  hierarchy: HierarchyLayoutResult;
}

const ROOT = "node:root";
const MID = "node:mid";
const TIP = "node:tip";
const ALPHA = "target:alpha";
const BETA = "target:beta";
const CLUSTER = "cluster:alpha";

function hierarchyPayload(
  metadata: { alphaLabel?: string; alphaState?: string; stageDescription?: string } = {},
): GraphHierarchyPayloadV1 {
  return {
    schema_version: 1,
    identity: "hierarchy-scene-smoke-1",
    goals: [
      {
        id: ALPHA,
        label: metadata.alphaLabel ?? "Alpha goal",
        state: metadata.alphaState ?? "active",
        active: true,
        dependencies: [],
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      },
      {
        id: BETA,
        label: "Beta goal",
        state: "active",
        active: true,
        dependencies: [],
        created_at: "2026-01-01T00:00:02Z",
        updated_at: "2026-01-01T00:00:02Z",
      },
    ],
    stages: [
      {
        handle: "stage:alpha",
        description: metadata.stageDescription ?? "Alpha stage",
        state: "active",
        target_id: ALPHA,
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
        resolved_at: null,
        products: [
          { label: ROOT, label_snapshot: ROOT, sort_order: 0 },
          { label: MID, label_snapshot: MID, sort_order: 1 },
        ],
        update_products: [],
        pre_origin_products: [],
        unclassified_products: [],
      },
      {
        handle: "stage:beta",
        description: "Beta stage",
        state: "active",
        target_id: BETA,
        created_at: "2026-01-01T00:00:02Z",
        updated_at: "2026-01-01T00:00:02Z",
        resolved_at: null,
        products: [{ label: TIP, label_snapshot: TIP, sort_order: 0 }],
        update_products: [],
        pre_origin_products: [],
        unclassified_products: [],
      },
    ],
    node_homes: [
      {
        label: ROOT,
        target_id: ALPHA,
        stage_handles: ["stage:alpha"],
        origin_stage_handle: "stage:alpha",
        origin_stage_method: "origin-report-match",
        origin_stage_ambiguous: false,
        origin_stage_candidate_handles: ["stage:alpha"],
        update_stage_handles: [],
        pre_origin_stage_handles: [],
      },
      {
        label: MID,
        target_id: ALPHA,
        stage_handles: ["stage:alpha"],
        origin_stage_handle: "stage:alpha",
        origin_stage_method: "origin-report-match",
        origin_stage_ambiguous: false,
        origin_stage_candidate_handles: ["stage:alpha"],
        update_stage_handles: [],
        pre_origin_stage_handles: [],
      },
      {
        label: TIP,
        target_id: BETA,
        stage_handles: ["stage:beta"],
        origin_stage_handle: "stage:beta",
        origin_stage_method: "origin-report-match",
        origin_stage_ambiguous: false,
        origin_stage_candidate_handles: ["stage:beta"],
        update_stage_handles: [],
        pre_origin_stage_handles: [],
      },
    ],
  };
}

function graphPayload(
  hierarchy: GraphHierarchyPayloadV1 = hierarchyPayload(),
): InitPayload {
  const nodes: GraphPayloadNode[] = [
    {
      label: ROOT,
      status: "verified",
      description: "trusted foundation",
      content_preview: "The foundation statement.",
      tags: ["foundation"],
      target_id: ALPHA,
      dependencies: [],
      created_at: "2026-01-01T00:00:00Z",
    },
    {
      label: MID,
      status: "provisional",
      review_state: null,
      description: "midpoint metadata needle",
      content_preview: "A statement carrying the workbench excerpt.",
      tags: ["algebra", "needle"],
      target_id: ALPHA,
      dependencies: [ROOT],
      created_at: "2026-01-01T00:00:01Z",
    },
    {
      label: TIP,
      status: "provisional",
      review_state: "local_verified",
      description: "terminal consequence",
      content_preview: "The pending terminal statement.",
      tags: ["algebra"],
      target_id: BETA,
      dependencies: [MID],
      created_at: "2026-01-01T00:00:02Z",
    },
    {
      label: "stage:alpha",
      status: "prenode",
      description: "Alpha stage prenode",
      content_preview: "The alpha Stage statement.",
      draft_handle: "stage:alpha",
      draft_resolution_state: "resolved",
      dependencies: [ROOT],
      created_at: "2026-01-01T00:00:00Z",
    },
    {
      label: "stage:beta",
      status: "prenode",
      description: "Beta stage prenode",
      content_preview: "The beta Stage statement.",
      draft_handle: "stage:beta",
      draft_resolution_state: "resolved",
      dependencies: [MID],
      created_at: "2026-01-01T00:00:02Z",
    },
  ];
  return {
    nodes,
    clusters: [
      {
        cluster_id: CLUSTER,
        label: "Alpha cluster",
        summary: "The alpha workface",
        member_ids: [ROOT, MID],
      },
    ],
    targets: [
      {
        id: ALPHA,
        label: "Alpha target",
        state: "active",
        deliverables: ["alpha deliverable"],
        stageCount: 1,
      },
      {
        id: BETA,
        label: "Beta target",
        state: "active",
        deliverables: ["beta deliverable"],
        stageCount: 1,
      },
    ],
    hierarchy,
  };
}

function hierarchyBackedScene(
  payload: InitPayload = graphPayload(),
): HierarchyBackedScene {
  const built = buildScene(payload);
  return {
    graph: built.scene,
    hierarchy: built.layout,
  };
}

function setSnapshot(scene: Scene): Record<string, string[]> {
  const sets = deriveSets(scene);
  return {
    trusted: [...sets.trusted].sort(),
    frontier: [...sets.frontier].sort(),
    pendingClosure: [...sets.pendingClosure].sort(),
    reviewBlockers: [...sets.reviewBlockers].sort(),
  };
}

function nodePositions(scene: Scene): Record<string, [number, number]> {
  return Object.fromEntries(
    [...scene.nodes.values()]
      .sort((left, right) => left.label.localeCompare(right.label))
      .map((node) => [node.label, [node.x, node.y]]),
  );
}

function hierarchyNodePositions(layout: HierarchyLayoutResult): Record<string, [number, number]> {
  return Object.fromEntries(
    [...layout.nodes.values()]
      .sort((left, right) => left.label.localeCompare(right.label))
      .map((node) => [node.label, [node.x, node.y]]),
  );
}

describe("hierarchy-backed Scene integration boundaries", () => {
  it("keeps selection, cones, regions, focus IDs, and workbench data on graph labels", () => {
    const backed = hierarchyBackedScene();
    const scene = backed.graph;

    // The hierarchy placer may add Stage/Goal surfaces, but it must not mint
    // replacement node IDs.  Renderer focus and graph policy both address the
    // same stable labels.
    assert.deepEqual([...scene.nodes.keys()].sort(), [...backed.hierarchy.nodes.keys()].sort());
    assert.deepEqual(
      [...backed.hierarchy.nodes.values()].map((node) => node.label),
      [...backed.hierarchy.nodes.keys()].sort(),
    );
    assert.equal(backed.hierarchy.stages.length, 2);
    assert.equal(backed.hierarchy.goals.length, 2);
    assert.ok(backed.hierarchy.stages.every((stage) => stage.surface.outlines.length > 0));
    assert.ok(backed.hierarchy.goals.every((goal) => goal.surface.outlines.length > 0));
    assert.equal(scene.hierarchy.layoutIdentity, backed.hierarchy.layoutIdentity);
    assert.deepEqual(
      scene.hierarchy.stages.map((stage) => stage.id),
      backed.hierarchy.stages.map((stage) => stage.id),
    );
    assert.deepEqual(
      scene.hierarchy.goals.map((goal) => goal.id),
      backed.hierarchy.goals.map((goal) => goal.id),
    );
    const alphaStage = scene.hierarchy.stages.find((stage) => stage.id === "stage:alpha")!;
    assert.equal(alphaStage.prenodeLabel, "stage:alpha");
    assert.equal(alphaStage.description, "Alpha stage prenode");
    assert.equal(alphaStage.contentPreview, "The alpha Stage statement.");
    for (const bound of [scene.bounds.x0, scene.bounds.y0, scene.bounds.x1, scene.bounds.y1]) {
      assert.ok(Number.isFinite(bound));
    }

    const regions = new Map(scene.regions.map((region) => [region.id, region]));
    assert.deepEqual(regions.get(CLUSTER)?.members, [ROOT, MID]);
    assert.deepEqual([...(regions.get(ALPHA)?.members ?? [])].sort(), [ROOT, MID].sort());
    assert.deepEqual(regions.get(BETA)?.members, [TIP]);
    assert.equal(regions.get(ALPHA)?.kind, "target");
    assert.equal(regions.get(BETA)?.kind, "target");
    assert.ok(regions.get(ALPHA)?.outlineD.startsWith("M "));

    const mid = scene.nodes.get(MID)!;
    // These are the fields consumed by workbench node mode.  Checking them at
    // the pure Scene boundary avoids DOM assertions while guarding against a
    // hierarchy projection that accidentally drops node metadata.
    assert.equal(mid.description, "midpoint metadata needle");
    assert.equal(mid.contentPreview, "A statement carrying the workbench excerpt.");
    assert.deepEqual(mid.tags, ["algebra", "needle"]);
    assert.equal(mid.targetId, ALPHA);
    assert.deepEqual(mid.clusterIds, [CLUSTER]);
    assert.deepEqual(mid.deps, [ROOT]);
    assert.deepEqual(mid.dependents, [TIP]);

    const picked = transition(initialState(), {
      type: "click-node",
      label: MID,
      shift: false,
      ctrl: false,
    }, scene).state;
    const grouped = transition(picked, {
      type: "click-node",
      label: TIP,
      shift: true,
      ctrl: false,
    }, scene).state;
    assert.deepEqual(grouped.selection, [MID, TIP]);
    assert.deepEqual([...coneDistances(scene, TIP, "upstream").keys()], [TIP, MID, ROOT]);
    const view = computeView(scene, grouped);
    assert.equal(view.nodes.get(MID)?.halo, true);
    assert.equal(view.nodes.get(TIP)?.halo, true);
    assert.equal(view.nodes.get(ROOT)?.cone, "pin");

    const opened = transition(initialState(), {
      type: "click-node", label: MID, shift: false, ctrl: false,
    }, scene);
    assert.ok(opened.effects.some(effect => effect.type === "open-workbench" && effect.label === MID));
  });

  it("keeps Stage/Goal records out of dependency and policy sets", () => {
    const baseline = hierarchyBackedScene();
    const metadataOnlyHierarchy = hierarchyBackedScene(
      graphPayload(
        hierarchyPayload({
          alphaLabel: "Renamed Alpha goal",
          alphaState: "completed",
          stageDescription: "A revised Stage description",
        }),
      ),
    );

    // Structural records are a second, renderer-facing layer.  They may carry
    // labels/states and surfaces, but they must not become graph dependencies
    // or participate in policy's trust/frontier closure.
    assert.deepEqual(setSnapshot(metadataOnlyHierarchy.graph), setSnapshot(baseline.graph));
    assert.deepEqual(
      baseline.graph.edges.map((edge) => [edge.child, edge.dep]),
      metadataOnlyHierarchy.graph.edges.map((edge) => [edge.child, edge.dep]),
    );
    for (const label of [ROOT, MID, TIP]) {
      assert.deepEqual(metadataOnlyHierarchy.graph.nodes.get(label)?.deps, baseline.graph.nodes.get(label)?.deps);
      assert.deepEqual(
        metadataOnlyHierarchy.graph.nodes.get(label)?.dependents,
        baseline.graph.nodes.get(label)?.dependents,
      );
    }
    // A Goal title is its target label as the researcher wrote it — case and all,
    // since target labels are prose and the viewer respects them.
    assert.equal(
      metadataOnlyHierarchy.graph.hierarchy.goals.find((goal) => goal.id === ALPHA)?.title,
      "Renamed Alpha goal",
    );
    // A Stage title tracks its handle, which is stable after creation, so
    // rewriting the description no longer rewrites the title. The description is
    // rendered on its own below the title rather than standing in for it.
    assert.equal(
      metadataOnlyHierarchy.graph.hierarchy.stages.find((stage) => stage.id === "stage:alpha")?.title,
      baseline.graph.hierarchy.stages.find((stage) => stage.id === "stage:alpha")?.title,
    );
  });

  it("preserves stable coordinates and IDs for delta/morph, while metadata-only changes remain visible", () => {
    const beforePayload = graphPayload();
    const before = hierarchyBackedScene(beforePayload);
    const afterPayload: InitPayload = {
      ...graphPayload(),
      nodes: graphPayload().nodes.map((node) =>
        node.label === MID
          ? {
              ...node,
              description: "updated midpoint metadata",
              content_preview: "updated workbench excerpt",
              tags: ["algebra", "updated"],
            }
          : node,
      ),
    };
    // This is the same metadata-only path used by the live delta handler: the
    // existing hierarchy layout remains authoritative while Scene metadata is
    // projected afresh.
    const after: HierarchyBackedScene = {
      graph: assembleScene(afterPayload, before.hierarchy),
      hierarchy: before.hierarchy,
    };

    // A metadata-only graph delta keeps every renderer identity and every
    // position.  Cytoscape can therefore use applyDelta; hierarchy morphing
    // is reserved for an actual structural reflow.
    assert.deepEqual([...after.graph.nodes.keys()].sort(), [...before.graph.nodes.keys()].sort());
    assert.deepEqual(
      before.graph.edges.map((edge) => `${edge.child}→${edge.dep}`),
      after.graph.edges.map((edge) => `${edge.child}→${edge.dep}`),
    );
    assert.deepEqual(nodePositions(after.graph), nodePositions(before.graph));
    for (const node of after.hierarchy.nodes.values()) {
      assert.ok(Number.isFinite(node.x) && Number.isFinite(node.y), node.label);
    }
    assert.deepEqual(hierarchyNodePositions(after.hierarchy), hierarchyNodePositions(before.hierarchy));
    assert.equal(after.graph.nodes.get(MID)?.description, "updated midpoint metadata");
    assert.equal(after.graph.nodes.get(MID)?.contentPreview, "updated workbench excerpt");
    assert.deepEqual(after.graph.nodes.get(MID)?.tags, ["algebra", "updated"]);

    // The selection and cone are label-addressed, so a renderer update can
    // retain them across the replacement Scene without translating IDs.
    const selected = transition(initialState(), {
      type: "click-node",
      label: MID,
      shift: false,
      ctrl: false,
    }, before.graph).state;
    assert.deepEqual(selected.selection, [MID]);
    assert.deepEqual([...coneDistances(after.graph, selected.selection[0], "upstream").keys()], [MID, ROOT]);
    assert.deepEqual(setSnapshot(after.graph), setSnapshot(before.graph));

    // Exact manual smoke checklist for the untested adapter/DOM seam:
    // 1. Run `npm test` in openphysics-extension (or `npm run build` then open
    //    the Graph Viewer) with a hierarchy containing two Goals and two Stages.
    // 2. Click, shift-click, search, press Enter, and double-click a node;
    //    verify selection/cone/focus/workbench remain on the same label.
    // 3. Toggle Structure/Targets/Regions and click each Stage/Goal surface;
    //    verify target/cluster hit regions open the expected workbench card.
    // 4. Edit only description/content/tags, refresh, and confirm the node
    //    morphs in place; then add/remove a node and confirm delta identities.
    // 5. Re-flow once and verify the explicit morph may move nodes while focus
    //    IDs and workbench navigation still resolve.
  });
});
