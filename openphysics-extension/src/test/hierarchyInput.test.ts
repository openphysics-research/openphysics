import { strict as assert } from "node:assert";
import { describe, it } from "node:test";

import {
  GraphHierarchyPayloadV1,
  HierarchyLayoutInput,
} from "../webview/graph/hierarchyTypes";
import {
  HierarchyInputError,
  HierarchyWireNode,
  buildHierarchyLayoutInput,
} from "../webview/graph/hierarchyInput";

function product(label: string, sort_order: number) {
  return { label, label_snapshot: `${label} snapshot`, sort_order };
}

function home(
  label: string,
  origin_stage_handle: string | null,
  stage_handles: string[],
  update_stage_handles: string[] = [],
  pre_origin_stage_handles: string[] = [],
  target_id: string | null = "goal",
) {
  return {
    label,
    target_id,
    stage_handles,
    origin_stage_handle,
    origin_stage_method: origin_stage_handle ? "origin-report-match" as const : "no-stage-membership" as const,
    origin_stage_ambiguous: false,
    origin_stage_candidate_handles: origin_stage_handle ? [origin_stage_handle] : [],
    update_stage_handles,
    pre_origin_stage_handles,
  };
}

function fixture(): { hierarchy: GraphHierarchyPayloadV1; nodes: HierarchyWireNode[] } {
  return {
    hierarchy: {
      schema_version: 1,
      identity: "hierarchy-test-1",
      goals: [
        {
          id: "goal",
          label: "A goal",
          state: "active",
          active: true,
          dependencies: [],
          created_at: "2026-01-01T00:00:00Z",
          updated_at: "2026-01-02T00:00:00Z",
        },
      ],
      stages: [
        {
          handle: "stage-a",
          description: "first stage",
          state: "resolved",
          target_id: "goal",
          created_at: "2026-01-03T00:00:00Z",
          updated_at: "2026-01-04T00:00:00Z",
          resolved_at: "2026-01-05T00:00:00Z",
          products: [product("node-b", 2), product("node-a", 1)],
          update_products: [],
          pre_origin_products: [],
          unclassified_products: [],
        },
        {
          handle: "stage-b",
          description: "second stage",
          state: "open",
          target_id: "goal",
          created_at: "2026-01-06T00:00:00Z",
          updated_at: "2026-01-07T00:00:00Z",
          resolved_at: null,
          products: [product("node-c", 1)],
          update_products: [product("node-a", 2)],
          pre_origin_products: [],
          unclassified_products: [],
        },
      ],
      node_homes: [
        home("node-a", "stage-a", ["stage-a", "stage-b"], ["stage-b"]),
        home("node-b", "stage-a", ["stage-a"]),
        home("node-c", "stage-b", ["stage-b"]),
        home("node-stageless", null, [], [], [], null),
      ],
    },
    nodes: [
      {
        label: "node-c",
        status: "stable",
        dependencies: ["node-a"],
        created_at: "2026-01-08T00:00:00Z",
        paper_references: [],
        target_id: "goal",
      },
      {
        label: "draft:queued",
        status: "prenode",
        dependencies: ["node-a"],
        paper_references: [],
        target_id: null,
      },
      {
        label: "node-stageless",
        status: "locked",
        dependencies: ["draft:queued"],
        created_at: "2026-01-09T00:00:00Z",
        paper_references: [],
        target_id: null,
      },
      {
        label: "node-a",
        status: "stable",
        dependencies: ["node-b", "draft:queued"],
        created_at: "2026-01-10T00:00:00Z",
        paper_references: ["paper:one:1"],
        target_id: "goal",
      },
      {
        label: "node-b",
        status: "stable",
        dependencies: [],
        created_at: "2026-01-11T00:00:00Z",
        paper_references: [],
        target_id: "goal",
      },
    ],
  };
}

function reordered<T>(items: readonly T[]): T[] {
  return [...items].reverse();
}

describe("hierarchy wire input", () => {
  it("filters prenodes, keeps exact stable dependencies, and preserves node facts", () => {
    const { hierarchy, nodes } = fixture();
    const input = buildHierarchyLayoutInput(hierarchy, nodes);

    assert.deepEqual(input.nodes.map((node) => node.label), ["node-a", "node-b", "node-c", "node-stageless"]);
    assert.deepEqual(input.nodes.find((node) => node.label === "node-a"), {
      label: "node-a",
      createdAt: "2026-01-10T00:00:00Z",
      dependencies: ["node-b"],
      literature: true,
      goalId: "goal",
      originStageHandle: "stage-a",
    });
    assert.deepEqual(input.nodes.find((node) => node.label === "node-stageless")?.dependencies, []);
    assert.deepEqual(input.stages.find((stage) => stage.handle === "stage-a")?.memberLabels, ["node-a", "node-b"]);
    assert.deepEqual(input.stages.find((stage) => stage.handle === "stage-b")?.memberLabels, ["node-c"]);
  });

  it("canonicalizes all reorderings, including product order and call order", () => {
    const { hierarchy, nodes } = fixture();
    const reorderedHierarchy: GraphHierarchyPayloadV1 = {
      ...hierarchy,
      goals: reordered(hierarchy.goals),
      stages: reordered(hierarchy.stages).map((stage) => ({
        ...stage,
        products: reordered(stage.products),
        update_products: reordered(stage.update_products),
        pre_origin_products: reordered(stage.pre_origin_products),
        unclassified_products: reordered(stage.unclassified_products),
      })),
      node_homes: reordered(hierarchy.node_homes),
    };
    const expected = buildHierarchyLayoutInput(hierarchy, nodes);
    const actual = buildHierarchyLayoutInput(reordered(nodes), reorderedHierarchy);
    assert.deepEqual(actual, expected);
  });

  it("accepts an explicit stageless synthetic batch", () => {
    const { hierarchy, nodes } = fixture();
    const input = buildHierarchyLayoutInput(hierarchy, nodes);
    const synthetic = input.nodes.find((node) => node.label === "node-stageless")!;
    assert.equal(synthetic.originStageHandle, null);
    assert.equal(synthetic.goalId, null);
  });

  it("accepts backend ambiguity when multiple candidates select a member origin", () => {
    const base = fixture();
    const hierarchy: GraphHierarchyPayloadV1 = {
      ...base.hierarchy,
      node_homes: base.hierarchy.node_homes.map((nodeHome) =>
        nodeHome.label === "node-a"
          ? {
            ...nodeHome,
            origin_stage_method: "creation-window-fallback",
            origin_stage_ambiguous: true,
            origin_stage_candidate_handles: ["stage-a", "stage-b"],
          }
          : nodeHome,
      ),
    };
    assert.doesNotThrow(() => buildHierarchyLayoutInput(hierarchy, base.nodes));
  });

  it("keeps predating nodes stageless while retaining update history and ignores unclassified deleted rows", () => {
    const base = fixture();
    const hierarchy: GraphHierarchyPayloadV1 = {
      ...base.hierarchy,
      stages: base.hierarchy.stages.map((stage) => stage.handle === "stage-b" ? {
        ...stage,
        update_products: [...stage.update_products, product("node-old", 3)],
        unclassified_products: [product("DELETED_SNAPSHOT", 4)],
      } : stage),
      node_homes: [
        ...base.hierarchy.node_homes,
        {
          label: "node-old",
          target_id: "goal",
          stage_handles: ["stage-b"],
          origin_stage_handle: null,
          origin_stage_method: "predates-all-membership-stages",
          origin_stage_ambiguous: false,
          origin_stage_candidate_handles: [],
          update_stage_handles: ["stage-b"],
          pre_origin_stage_handles: [],
        },
      ],
    };
    const nodes = [
      ...base.nodes,
      {
        label: "node-old",
        status: "locked",
        dependencies: [],
        created_at: "2020-01-01T00:00:00Z",
        paper_references: [],
        target_id: "goal",
      },
    ];
    const adapted = buildHierarchyLayoutInput(hierarchy, nodes);
    const old = adapted.nodes.find((node) => node.label === "node-old")!;
    assert.equal(old.originStageHandle, null);
    assert.ok(!adapted.stages.some((stage) => stage.memberLabels.includes("node-old")));
    assert.ok(!adapted.stages.some((stage) => stage.memberLabels.includes("DELETED_SNAPSHOT")));
  });

  it("rejects duplicate, dangling, and coherent-but-wrong membership", () => {
    const base = fixture();
    const cases: Array<[string, () => void]> = [
      ["duplicate node home", () => {
        const hierarchy = { ...base.hierarchy, node_homes: [...base.hierarchy.node_homes, base.hierarchy.node_homes[0]] };
        buildHierarchyLayoutInput(hierarchy, base.nodes);
      }],
      ["dangling product", () => {
        const hierarchy = {
          ...base.hierarchy,
          stages: base.hierarchy.stages.map((stage) =>
            stage.handle === "stage-a" ? { ...stage, products: [...stage.products, product("missing", 9)] } : stage,
          ),
        };
        buildHierarchyLayoutInput(hierarchy, base.nodes);
      }],
      ["wrong node target", () => {
        const nodes = base.nodes.map((node) => node.label === "node-a" ? { ...node, target_id: null } : node);
        buildHierarchyLayoutInput(base.hierarchy, nodes);
      }],
      ["wrong canonical origin", () => {
        const hierarchy = {
          ...base.hierarchy,
          node_homes: base.hierarchy.node_homes.map((nodeHome) =>
            nodeHome.label === "node-a"
              ? { ...nodeHome, origin_stage_handle: "stage-b", stage_handles: ["stage-a", "stage-b"] }
              : nodeHome,
          ),
        };
        buildHierarchyLayoutInput(hierarchy, base.nodes);
      }],
      ["unreconciled update set", () => {
        const hierarchy = {
          ...base.hierarchy,
          node_homes: base.hierarchy.node_homes.map((nodeHome) =>
            nodeHome.label === "node-a" ? { ...nodeHome, update_stage_handles: [] } : nodeHome,
          ),
        };
        buildHierarchyLayoutInput(hierarchy, base.nodes);
      }],
      ["invalid node timestamp", () => {
        const nodes = base.nodes.map((node) => node.label === "node-a"
          ? { ...node, created_at: "not-a-timestamp" }
          : node);
        buildHierarchyLayoutInput(base.hierarchy, nodes);
      }],
      ["invalid goal timestamp", () => {
        const hierarchy = {
          ...base.hierarchy,
          goals: base.hierarchy.goals.map((goal) => ({ ...goal, updated_at: "NaN" })),
        };
        buildHierarchyLayoutInput(hierarchy, base.nodes);
      }],
      ["invalid stage timestamp", () => {
        const hierarchy = {
          ...base.hierarchy,
          stages: base.hierarchy.stages.map((stage) => stage.handle === "stage-a"
            ? { ...stage, resolved_at: "not-a-timestamp" }
            : stage),
        };
        buildHierarchyLayoutInput(hierarchy, base.nodes);
      }],
      ["origin is not an origin candidate", () => {
        const hierarchy = {
          ...base.hierarchy,
          node_homes: base.hierarchy.node_homes.map((nodeHome) =>
            nodeHome.label === "node-a"
              ? { ...nodeHome, origin_stage_candidate_handles: [] }
              : nodeHome,
          ),
        };
        buildHierarchyLayoutInput(hierarchy, base.nodes);
      }],
      ["origin is not a stage member", () => {
        const hierarchy = {
          ...base.hierarchy,
          node_homes: base.hierarchy.node_homes.map((nodeHome) =>
            nodeHome.label === "node-stageless"
              ? {
                ...nodeHome,
                origin_stage_handle: "stage-a",
                origin_stage_method: "origin-report-match" as const,
                origin_stage_candidate_handles: ["stage-a"],
              }
              : nodeHome,
          ),
        };
        buildHierarchyLayoutInput(hierarchy, base.nodes);
      }],
      ["origin-bearing method omits origin", () => {
        const hierarchy = {
          ...base.hierarchy,
          node_homes: base.hierarchy.node_homes.map((nodeHome) =>
            nodeHome.label === "node-stageless"
              ? { ...nodeHome, origin_stage_method: "origin-report-match" as const }
              : nodeHome,
          ),
        };
        buildHierarchyLayoutInput(hierarchy, base.nodes);
      }],
      ["ambiguous flag disagrees with one candidate", () => {
        const hierarchy = {
          ...base.hierarchy,
          node_homes: base.hierarchy.node_homes.map((nodeHome) =>
            nodeHome.label === "node-a"
              ? { ...nodeHome, origin_stage_ambiguous: true }
              : nodeHome,
          ),
        };
        buildHierarchyLayoutInput(hierarchy, base.nodes);
      }],
      ["ambiguous candidates are marked unambiguous", () => {
        const hierarchy = {
          ...base.hierarchy,
          node_homes: base.hierarchy.node_homes.map((nodeHome) =>
            nodeHome.label === "node-a"
              ? {
                ...nodeHome,
                origin_stage_candidate_handles: ["stage-a", "stage-b"],
              }
              : nodeHome,
          ),
        };
        buildHierarchyLayoutInput(hierarchy, base.nodes);
      }],
    ];
    for (const [name, call] of cases) {
      assert.throws(call, (error: unknown) => error instanceof HierarchyInputError, name);
    }
  });

  it("supports the reversed compatibility call shape", () => {
    const { hierarchy, nodes } = fixture();
    const forward: HierarchyLayoutInput = buildHierarchyLayoutInput(hierarchy, nodes);
    assert.deepEqual(buildHierarchyLayoutInput(nodes, hierarchy), forward);
    assert.deepEqual(buildHierarchyLayoutInput({ hierarchy, nodes }), forward);
  });
});
