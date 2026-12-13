/**
 * Growth regressions: ordinary one-node-at-a-time growth must stay on the warm
 * path. The cold backstop is the net for a state that drifted out of its own
 * geometry, not the ordinary outcome of adding a node to a graph that is a few
 * dozen nodes large.
 */
import { strict as assert } from "node:assert";
import { describe, it } from "node:test";

import { buildHierarchyLayout } from "../webview/graph/hierarchyLayout";
import { buildHierarchyLayoutInput } from "../webview/graph/hierarchyInput";
import { HierarchyFoldStateV2, HierarchyLayoutInput } from "../webview/graph/hierarchyTypes";
import { fixturePayload } from "./graphFixture";

/**
 * Replay a growing graph one step at a time, feeding each build the state the
 * previous build persisted, exactly as the panel does across refreshes.
 */
function replayGrowth(steps: readonly HierarchyLayoutInput[]): void {
  let state: HierarchyFoldStateV2 | null = null;
  steps.forEach((step, index) => {
    const result = buildHierarchyLayout(step, state);
    if (index > 0) {
      assert.equal(
        result.diagnostics.reorganizedFromWarmFailure,
        false,
        `step ${index + 1}/${steps.length} (${result.diagnostics.nodeCount} nodes) fell to the cold backstop: ` +
        `${result.diagnostics.warmFailureMessage ?? ""}`,
      );
      assert.equal(result.diagnostics.coldReplay, false, `step ${index + 1} replayed cold`);
    }
    state = structuredClone(result.state);
  });
}

/** The 37-node golden fixture, grown one stable node at a time. */
function fixtureGrowthSteps(): HierarchyLayoutInput[] {
  const payload = fixturePayload();
  const stable = payload.nodes.filter((node) => node.status !== "prenode");
  return stable.map((_, index) => {
    const keep = new Set(stable.slice(0, index + 1).map((node) => node.label));
    const nodes = payload.nodes
      .filter((node) => keep.has(node.label))
      .map((node) => ({ ...node, dependencies: (node.dependencies ?? []).filter((label) => keep.has(label)) }));
    const hierarchy = {
      ...payload.hierarchy,
      node_homes: payload.hierarchy.node_homes.filter((home) => keep.has(home.label)),
    };
    return buildHierarchyLayoutInput(hierarchy, nodes);
  });
}

const growthTime = (minutes: number): string => new Date(Date.UTC(2026, 0, 1) + minutes * 60_000).toISOString();

/**
 * A Goal that accumulates sibling batches on the same two layers: every batch
 * becomes a Stage that shares its rows with every other, which is the
 * arrangement the Stage gutter rule governs.
 */
function siblingStageSteps(batches: number, goals: number): HierarchyLayoutInput[] {
  const nodes = [{
    label: "ROOT_NODE_ZERO",
    createdAt: growthTime(0),
    dependencies: [] as string[],
    literature: false,
    goalId: "goal:0",
    originStageHandle: null,
  }];
  for (let index = 0; index < batches; index++) {
    const goalId = `goal:${index % goals}`;
    const minute = (index + 1) * 10;
    nodes.push({
      label: `BRANCH_${index}_FIRST_PRODUCT`,
      createdAt: growthTime(minute),
      dependencies: ["ROOT_NODE_ZERO"],
      literature: false,
      goalId,
      originStageHandle: null,
    });
    nodes.push({
      label: `BRANCH_${index}_SECOND_PRODUCT`,
      createdAt: growthTime(minute + 0.5),
      dependencies: [`BRANCH_${index}_FIRST_PRODUCT`],
      literature: false,
      goalId,
      originStageHandle: null,
    });
  }
  return nodes.map((_, index) => {
    const grown = nodes.slice(0, index + 1);
    const keep = new Set(grown.map((node) => node.label));
    return {
      hierarchyIdentity: `sibling-stages-${goals}-${index + 1}`,
      goals: [...new Set(grown.map((node) => node.goalId))].sort().map((id) => ({
        id,
        label: id,
        state: "active",
        active: true,
        dependencies: [],
        createdAt: growthTime(0),
        updatedAt: growthTime(0),
      })),
      stages: [],
      nodes: grown.map((node) => ({
        ...node,
        dependencies: node.dependencies.filter((label) => keep.has(label)),
      })),
    };
  });
}

describe("hierarchy growth", () => {
  it("keeps the warm path across every step of the golden fixture's growth", () => {
    replayGrowth(fixtureGrowthSteps());
  });

  it("keeps the warm path while one Goal accumulates sibling Stages", () => {
    replayGrowth(siblingStageSteps(12, 1));
  });

  it("keeps the warm path while two Goals accumulate sibling Stages", () => {
    replayGrowth(siblingStageSteps(12, 2));
  });

  it("keeps the warm path along a deepening chain with shortcut edges", () => {
    const labels = Array.from({ length: 24 }, (_, index) => `CHAIN_NODE_${index}`);
    const steps = labels.map((_, index) => {
      const keep = new Set(labels.slice(0, index + 1));
      return {
        hierarchyIdentity: `chain-shortcuts-${index + 1}`,
        goals: [{
          id: "goal:0",
          label: "goal:0",
          state: "active",
          active: true,
          dependencies: [],
          createdAt: growthTime(0),
          updatedAt: growthTime(0),
        }],
        stages: [],
        nodes: labels.slice(0, index + 1).map((label, position) => ({
          label,
          createdAt: growthTime(position * 10),
          dependencies: [labels[position - 1], labels[position - 4]]
            .filter((dependency): dependency is string => dependency !== undefined && keep.has(dependency)),
          literature: false,
          goalId: "goal:0",
          originStageHandle: null,
        })),
      };
    });
    replayGrowth(steps);
  });
});
