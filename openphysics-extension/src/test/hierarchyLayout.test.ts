import { strict as assert } from "node:assert";
import { describe, it } from "node:test";

import { buildHierarchyLayout } from "../webview/graph/hierarchyLayout";
import { HierarchyLayoutInput, HierarchyLayoutResult } from "../webview/graph/hierarchyTypes";

function input(): HierarchyLayoutInput {
  return {
    hierarchyIdentity: "synthetic-hierarchy-v1",
    goals: [
      {
        id: "goal:a",
        label: "First goal",
        state: "active",
        active: true,
        dependencies: [],
        createdAt: "2026-01-01T00:00:00Z",
        updatedAt: "2026-01-01T00:00:00Z",
      },
      {
        id: "goal:b",
        label: "Second goal",
        state: "active",
        active: true,
        dependencies: ["goal:a"],
        createdAt: "2026-01-02T00:00:00Z",
        updatedAt: "2026-01-02T00:00:00Z",
      },
    ],
    stages: [
      {
        handle: "draft:first",
        description: "First Stage",
        state: "resolved",
        goalId: "goal:a",
        createdAt: "2026-01-01T00:00:00Z",
        updatedAt: "2026-01-01T01:00:00Z",
        resolvedAt: "2026-01-01T01:00:00Z",
        memberLabels: ["A", "B"],
      },
      {
        handle: "draft:second",
        description: "Second Stage",
        state: "resolved",
        goalId: "goal:b",
        createdAt: "2026-01-02T00:00:00Z",
        updatedAt: "2026-01-02T01:00:00Z",
        resolvedAt: "2026-01-02T01:00:00Z",
        memberLabels: ["C", "D"],
      },
    ],
    nodes: [
      {
        label: "A",
        createdAt: "2026-01-01T00:10:00Z",
        dependencies: [],
        literature: true,
        goalId: "goal:a",
        originStageHandle: "draft:first",
      },
      {
        label: "B",
        createdAt: "2026-01-01T00:20:00Z",
        dependencies: ["A"],
        literature: false,
        goalId: "goal:a",
        originStageHandle: "draft:first",
      },
      {
        label: "C",
        createdAt: "2026-01-02T00:10:00Z",
        dependencies: ["B"],
        literature: false,
        goalId: "goal:b",
        originStageHandle: "draft:second",
      },
      {
        label: "D",
        createdAt: "2026-01-02T00:20:00Z",
        dependencies: ["C"],
        literature: false,
        goalId: "goal:b",
        originStageHandle: "draft:second",
      },
    ],
  };
}

function looseInput(labels: readonly string[]): HierarchyLayoutInput {
  const times: Record<string, string> = {
    A: "2025-12-31T20:00:00Z",
    B: "2026-01-01T01:00:00Z",
    C: "2026-01-01T03:00:00Z",
    C_NEAR_B: "2026-01-01T01:00:30Z",
    D: "2026-01-01T03:00:00Z",
    FRACTIONAL_LABEL_WIDTH: "2026-01-01T05:00:00Z",
  };
  return {
    hierarchyIdentity: `loose:${labels.join(",")}`,
    goals: [{
      id: "goal:loose",
      label: "Loose results",
      state: "active",
      active: true,
      dependencies: [],
      createdAt: "2025-12-31T00:00:00Z",
      updatedAt: "2026-01-02T00:00:00Z",
    }],
    stages: [],
    nodes: labels.map((label) => ({
      label,
      createdAt: times[label],
      dependencies: [],
      literature: false,
      goalId: "goal:loose",
      originStageHandle: null,
    })),
  };
}

const driftTime = (day: number, hour = 0): string => new Date(Date.UTC(2026, 0, day, hour)).toISOString();

function driftGoal(id: string, day: number) {
  return { id, label: id, state: "active", active: true, dependencies: [], createdAt: driftTime(day), updatedAt: driftTime(day) };
}

function driftStage(handle: string, goalId: string, day: number, memberLabels: string[]) {
  return {
    handle,
    description: handle,
    state: "resolved",
    goalId,
    createdAt: driftTime(day),
    updatedAt: driftTime(day, 1),
    resolvedAt: driftTime(day, 1),
    memberLabels,
  };
}

function driftNode(label: string, dependencies: string[], goalId: string, originStageHandle: string, day: number, hour: number) {
  return { label, createdAt: driftTime(day, hour), dependencies, literature: false, goalId, originStageHandle };
}

/** Two stacked Stages under `goal:a`, with `goal:b` pinned immediately east. */
function neighbourInput(identity: string, options: { extraStage?: boolean; liftA3?: boolean } = {}): HierarchyLayoutInput {
  const nodes = [
    driftNode("A1", [], "goal:a", "draft:a1", 1, 1),
    driftNode("A2", ["A1"], "goal:a", "draft:a1", 1, 2),
    driftNode("A3", options.liftA3 ? ["A5"] : ["A1"], "goal:a", "draft:a1", 1, 3),
    driftNode("A4", ["A2"], "goal:a", "draft:a2", 2, 1),
    driftNode("A5", ["A4"], "goal:a", "draft:a2", 2, 2),
    driftNode("B1", ["A5"], "goal:b", "draft:b1", 3, 1),
    driftNode("B2", ["B1"], "goal:b", "draft:b1", 3, 2),
    driftNode("B3", ["B1"], "goal:b", "draft:b1", 3, 3),
  ];
  const stages = [
    driftStage("draft:a1", "goal:a", 1, ["A1", "A2", "A3"]),
    driftStage("draft:a2", "goal:a", 2, ["A4", "A5"]),
    driftStage("draft:b1", "goal:b", 3, ["B1", "B2", "B3"]),
  ];
  if (options.extraStage) {
    const members = ["A6", "A7", "A8", "A9", "A10"];
    for (const [index, label] of members.entries()) {
      nodes.push(driftNode(label, ["A2"], "goal:a", "draft:a3", 4, index + 1));
    }
    stages.push(driftStage("draft:a3", "goal:a", 4, members));
  }
  return { hierarchyIdentity: identity, goals: [driftGoal("goal:a", 1), driftGoal("goal:b", 3)], stages, nodes };
}

/** Three chained Goals; `goal:d` anchors on `goal:a` and splices mid-array. */
function spliceInput(identity: string, withInsertedGoal: boolean): HierarchyLayoutInput {
  const goals = [driftGoal("goal:a", 1), driftGoal("goal:b", 2), driftGoal("goal:c", 3)];
  const stages = [
    driftStage("draft:a1", "goal:a", 1, ["A1", "A2"]),
    driftStage("draft:b1", "goal:b", 2, ["B1", "B2"]),
    driftStage("draft:c1", "goal:c", 3, ["C1", "C2"]),
  ];
  const nodes = [
    driftNode("A1", [], "goal:a", "draft:a1", 1, 1),
    driftNode("A2", ["A1"], "goal:a", "draft:a1", 1, 2),
    driftNode("B1", ["A2"], "goal:b", "draft:b1", 2, 1),
    driftNode("B2", ["B1"], "goal:b", "draft:b1", 2, 2),
    driftNode("C1", ["B2"], "goal:c", "draft:c1", 3, 1),
    driftNode("C2", ["C1"], "goal:c", "draft:c1", 3, 2),
  ];
  if (withInsertedGoal) {
    goals.push(driftGoal("goal:d", 4));
    stages.push(driftStage("draft:d1", "goal:d", 4, ["D1", "D2", "D3", "D4"]));
    nodes.push(
      driftNode("D1", ["A2"], "goal:d", "draft:d1", 4, 1),
      driftNode("D2", ["D1"], "goal:d", "draft:d1", 4, 2),
      driftNode("D3", ["D2"], "goal:d", "draft:d1", 4, 3),
      driftNode("D4", ["D2"], "goal:d", "draft:d1", 4, 4),
    );
  }
  return { hierarchyIdentity: identity, goals, stages, nodes };
}

/** Three chained Goals; the cold build pins each away from its column origin. */
function pinnedGoalInput(
  identity: string,
  options: { extraStage?: boolean; newGoal?: boolean; newGoalSecond?: boolean } = {},
): HierarchyLayoutInput {
  const goals = [driftGoal("goal:a", 1), driftGoal("goal:b", 2), driftGoal("goal:c", 3)];
  const stages = [
    driftStage("draft:a1", "goal:a", 1, ["A1", "A2"]),
    driftStage("draft:b1", "goal:b", 2, ["B1", "B2"]),
    driftStage("draft:c1", "goal:c", 3, ["C1", "C2"]),
  ];
  const nodes = [
    driftNode("A1", [], "goal:a", "draft:a1", 1, 1),
    driftNode("A2", ["A1"], "goal:a", "draft:a1", 1, 2),
    driftNode("B1", ["A2"], "goal:b", "draft:b1", 2, 1),
    driftNode("B2", ["B1"], "goal:b", "draft:b1", 2, 2),
    driftNode("C1", ["B2"], "goal:c", "draft:c1", 3, 1),
    driftNode("C2", ["C1"], "goal:c", "draft:c1", 3, 2),
  ];
  if (options.extraStage) {
    stages.push(driftStage("draft:c2", "goal:c", 4, ["C3", "C4"]));
    nodes.push(driftNode("C3", ["C2"], "goal:c", "draft:c2", 4, 1), driftNode("C4", ["C3"], "goal:c", "draft:c2", 4, 2));
  }
  if (options.newGoal || options.newGoalSecond) {
    goals.push(driftGoal("goal:d", 5));
    stages.push(driftStage("draft:d1", "goal:d", 5, ["D1", "D2"]));
    nodes.push(driftNode("D1", ["A2"], "goal:d", "draft:d1", 5, 1), driftNode("D2", ["D1"], "goal:d", "draft:d1", 5, 2));
  }
  if (options.newGoalSecond) {
    stages.push(driftStage("draft:d2", "goal:d", 6, ["D3", "D4"]));
    nodes.push(driftNode("D3", ["D2"], "goal:d", "draft:d2", 6, 1), driftNode("D4", ["D3"], "goal:d", "draft:d2", 6, 2));
  }
  return { hierarchyIdentity: identity, goals, stages, nodes };
}

/** The tenant offset `goalId` is pinned at in a published address space. */
function pinOf(result: HierarchyLayoutResult, goalId: string): number {
  const tenant = result.state.columns
    .flatMap((column) => column.tenants)
    .find((candidate) => candidate.goalId === goalId)!;
  return tenant.horizontalOffset;
}

/**
 * Every member of `stageId` sits inside the frame box its Goal reserved. Box
 * and member offsets are both addressed from the Goal's pin, which published
 * geometry states exactly: a member's `x` less its own persisted offset.
 */
function assertInsideFrameBox(result: HierarchyLayoutResult, stageId: string): void {
  const frame = result.state.frames.find((candidate) => candidate.key === stageId)!;
  assert.ok(frame, `${stageId} is a persisted frame`);
  const pin = result.nodes.get(frame.memberLabels[0])!.x - result.state.nodeOffsets[frame.memberLabels[0]];
  const x0 = pin + frame.relativeX, x1 = x0 + frame.width;
  for (const label of frame.memberLabels) {
    const node = result.nodes.get(label)!;
    assert.ok(node.x - node.width / 2 >= x0 - 1e-6, `${label} hangs west of ${stageId}'s frame box`);
    assert.ok(node.x + node.width / 2 <= x1 + 1e-6, `${label} hangs east of ${stageId}'s frame box`);
  }
}

function assertDisjointGoals(result: HierarchyLayoutResult): void {
  for (let i = 0; i < result.goals.length; i++) {
    for (let j = i + 1; j < result.goals.length; j++) {
      const a = result.goals[i].surface.bounds, b = result.goals[j].surface.bounds;
      const overlaps = Math.min(a.x1, b.x1) > Math.max(a.x0, b.x0) && Math.min(a.y1, b.y1) > Math.max(a.y0, b.y0);
      assert.equal(overlaps, false, `${result.goals[i].id} and ${result.goals[j].id} overlap`);
    }
  }
}

/** The x offset every member of `goal` moved by; fails unless the move was rigid. */
function rigidShift(before: HierarchyLayoutResult, after: HierarchyLayoutResult, goal: string): number {
  const shifts: number[] = [];
  for (const [label, node] of before.nodes) {
    if (node.goalId !== goal) continue;
    const moved = after.nodes.get(label)!;
    assert.equal(moved.y, node.y, `${label}.y`);
    shifts.push(moved.x - node.x);
  }
  assert.ok(shifts.length > 0, `${goal} has members`);
  const spread = Math.max(...shifts) - Math.min(...shifts);
  assert.ok(spread < 1e-9, `${goal} translated rigidly (spread ${spread})`);
  return shifts[0];
}

describe("hierarchy layout", () => {
  it("places nodes once and materializes containing Stage and Goal surfaces", () => {
    const result = buildHierarchyLayout(input());
    assert.equal(result.nodes.size, 4);
    assert.equal(result.stages.length, 2);
    assert.equal(result.goals.length, 2);
    assert.equal(result.diagnostics.coldReplay, true);
    assert.equal(result.diagnostics.insertedBatchCount, 2);
    for (const stage of result.stages) {
      const goal = result.goals.find((candidate) => candidate.id === stage.goalId)!;
      assert.ok(goal);
      assert.ok(stage.surface.outlines.length > 0);
      assert.ok(stage.headerBounds.y1 <= stage.surface.bounds.y1);
      assert.ok(stage.surface.bounds.x0 >= goal.surface.bounds.x0);
      assert.ok(stage.surface.bounds.x1 <= goal.surface.bounds.x1);
      assert.ok(stage.surface.bounds.y0 >= goal.surface.bounds.y0);
      assert.ok(stage.surface.bounds.y1 <= goal.surface.bounds.y1);
    }
  });

  it("restores semantic state without changing the resulting layout", () => {
    const cold = buildHierarchyLayout(input());
    const warm = buildHierarchyLayout(input(), JSON.parse(JSON.stringify(cold.state)));
    assert.equal(warm.diagnostics.coldReplay, false);
    assert.equal(warm.diagnostics.insertedBatchCount, 0);
    assert.equal(warm.layoutIdentity, cold.layoutIdentity);
    assert.deepEqual([...warm.nodes], [...cold.nodes]);
    assert.deepEqual(warm.stages, cold.stages);
    assert.deepEqual(warm.goals, cold.goals);
  });

  it("is invariant to semantic input ordering", () => {
    const canonical = input();
    const reordered: HierarchyLayoutInput = {
      ...canonical,
      nodes: [...canonical.nodes].reverse(),
      stages: [...canonical.stages].reverse().map((stage) => ({
        ...stage,
        memberLabels: [...stage.memberLabels].reverse(),
      })),
      goals: [...canonical.goals].reverse(),
    };
    const a = buildHierarchyLayout(canonical);
    const b = buildHierarchyLayout(reordered);
    assert.equal(b.layoutIdentity, a.layoutIdentity);
    assert.deepEqual([...b.nodes], [...a.nodes]);
    assert.deepEqual(b.stages, a.stages);
    assert.deepEqual(b.goals, a.goals);
  });

  it("reuses exact placement state across hierarchy metadata edits", () => {
    const before = input();
    const cold = buildHierarchyLayout(before);
    const metadata: HierarchyLayoutInput = {
      ...before,
      hierarchyIdentity: "metadata-only-wire-identity",
      stages: before.stages.map((stage) => ({
        ...stage,
        description: `${stage.description} renamed`,
        state: stage.state === "resolved" ? "reviewed" : stage.state,
      })),
      goals: before.goals.map((goal) => ({
        ...goal,
        label: `${goal.label} renamed`,
        state: goal.state === "active" ? "completed" : goal.state,
        active: !goal.active,
      })),
    };
    const result = buildHierarchyLayout(metadata, cold.state);
    assert.equal(result.diagnostics.coldReplay, false);
    assert.equal(result.diagnostics.insertedBatchCount, 0);
    assert.equal(result.state.sourceHierarchyIdentity, cold.state.sourceHierarchyIdentity);
    assert.equal(result.layoutIdentity, cold.layoutIdentity);
    assert.deepEqual([...result.nodes], [...cold.nodes]);
  });

  it("adds a new Stage batch through the restored address space", () => {
    const before = input();
    const cold = buildHierarchyLayout(before);
    const grown: HierarchyLayoutInput = {
      hierarchyIdentity: "synthetic-hierarchy-v2",
      goals: before.goals,
      stages: [
        ...before.stages,
        {
          handle: "draft:third",
          description: "Third Stage",
          state: "resolved",
          goalId: "goal:b",
          createdAt: "2026-01-03T00:00:00Z",
          updatedAt: "2026-01-03T01:00:00Z",
          resolvedAt: "2026-01-03T01:00:00Z",
          memberLabels: ["E"],
        },
      ],
      nodes: [
        ...before.nodes,
        {
          label: "E",
          createdAt: "2026-01-03T00:10:00Z",
          dependencies: ["D"],
          literature: false,
          goalId: "goal:b",
          originStageHandle: "draft:third",
        },
      ],
    };
    const result = buildHierarchyLayout(grown, cold.state);
    assert.equal(result.diagnostics.coldReplay, false);
    assert.equal(result.diagnostics.insertedBatchCount, 1);
    assert.ok(result.nodes.has("E"));
    assert.ok(result.stages.some((stage) => stage.id === "draft:third"));
    assert.match(result.state.sourceHierarchyIdentity, /^hierarchy-layout-source-v1:/);
  });

  it("keeps the vertical origin stable across an ordinary dependency edit", () => {
    const before = input();
    const cold = buildHierarchyLayout(before);
    const edited: HierarchyLayoutInput = {
      ...before,
      hierarchyIdentity: "synthetic-dependency-edit",
      nodes: before.nodes.map((node) => node.label === "D"
        ? { ...node, dependencies: ["B"] }
        : node),
    };
    const result = buildHierarchyLayout(edited, cold.state);
    assert.equal(result.state.verticalOrigin, cold.state.verticalOrigin);
    for (const label of ["A", "B", "C"]) {
      assert.equal(result.nodes.get(label)?.y, cold.nodes.get(label)?.y, label);
    }
  });

  it("removes a Stage member without discarding unrelated semantic addresses", () => {
    const before = input();
    const cold = buildHierarchyLayout(before);
    const reduced: HierarchyLayoutInput = {
      ...before,
      hierarchyIdentity: "synthetic-hierarchy-v3",
      nodes: before.nodes.filter((node) => node.label !== "D"),
      stages: before.stages.map((stage) => stage.handle === "draft:second"
        ? { ...stage, memberLabels: ["C"] }
        : stage),
    };
    const result = buildHierarchyLayout(reduced, cold.state);
    assert.equal(result.diagnostics.coldReplay, false);
    assert.equal(result.diagnostics.insertedBatchCount, 0);
    assert.ok(!result.nodes.has("D"));
    assert.deepEqual(result.stages.find((stage) => stage.id === "draft:second")?.memberLabels, ["C"]);
    for (const label of ["A", "B", "C"]) {
      assert.equal(result.nodes.get(label)?.x, cold.nodes.get(label)?.x, label);
    }
  });

  it("prunes a deleted Goal column without moving surviving Goals", () => {
    const before = input();
    const cold = buildHierarchyLayout(before);
    const reduced: HierarchyLayoutInput = {
      ...before,
      hierarchyIdentity: "synthetic-without-goal-b",
      nodes: before.nodes.filter((node) => node.goalId !== "goal:b"),
      stages: before.stages.filter((stage) => stage.goalId !== "goal:b"),
      goals: before.goals.filter((goal) => goal.id !== "goal:b"),
    };
    const result = buildHierarchyLayout(reduced, cold.state);
    assert.equal(result.state.columns.length, 1);
    assert.equal(result.goals.length, 1);
    for (const label of ["A", "B"]) {
      assert.equal(result.nodes.get(label)?.x, cold.nodes.get(label)?.x, label);
    }
  });

  it("treats fractional touching frame edges as non-overlapping on cold and warm builds", () => {
    const source = looseInput(["B", "C", "FRACTIONAL_LABEL_WIDTH"]);
    const cold = buildHierarchyLayout(source);
    const warm = buildHierarchyLayout(source, structuredClone(cold.state));
    assert.equal(cold.nodes.size, 3);
    assert.equal(warm.diagnostics.coldReplay, false);
    assert.equal(warm.diagnostics.insertedBatchCount, 0);
    assert.deepEqual([...warm.nodes], [...cold.nodes]);
  });

  it("preserves unaffected loose-frame addresses across earlier insertion and removal", () => {
    const base = looseInput(["B", "C"]);
    const cold = buildHierarchyLayout(base);
    const grown = buildHierarchyLayout(looseInput(["A", "B", "C"]), cold.state);
    assert.equal(grown.diagnostics.coldReplay, false);
    assert.equal(grown.diagnostics.insertedBatchCount, 1);
    for (const label of ["B", "C"]) {
      assert.equal(grown.nodes.get(label)?.x, cold.nodes.get(label)?.x, `insert ${label}`);
      assert.equal(grown.nodes.get(label)?.stageId, cold.nodes.get(label)?.stageId, `insert ${label}.stageId`);
    }

    const reduced = buildHierarchyLayout(base, grown.state);
    assert.equal(reduced.diagnostics.coldReplay, false);
    assert.equal(reduced.diagnostics.insertedBatchCount, 0);
    for (const label of ["B", "C"]) {
      assert.equal(reduced.nodes.get(label)?.x, grown.nodes.get(label)?.x, `remove ${label}`);
      assert.equal(reduced.nodes.get(label)?.stageId, grown.nodes.get(label)?.stageId, `remove ${label}.stageId`);
    }
  });

  it("keeps the world origin stable when an incremental literature batch opens west", () => {
    const before = input();
    const cold = buildHierarchyLayout(before);
    const grown: HierarchyLayoutInput = {
      ...before,
      hierarchyIdentity: "synthetic-west-insertion",
      nodes: [...before.nodes, {
        label: "NEW_LITERATURE_RESULT",
        createdAt: "2026-02-01T00:00:00Z",
        dependencies: [],
        literature: true,
        goalId: null,
        originStageHandle: null,
      }],
    };
    const result = buildHierarchyLayout(grown, cold.state);
    assert.equal(result.state.horizontalOrigin, cold.state.horizontalOrigin);
    for (const [label, expected] of cold.nodes) {
      assert.equal(result.nodes.get(label)?.x, expected.x, `${label}.x`);
      assert.equal(result.nodes.get(label)?.y, expected.y, `${label}.y`);
    }
  });

  it("preserves a loose frame and later addresses when its anchor member is deleted", () => {
    const before = looseInput(["B", "C_NEAR_B", "D"]);
    const cold = buildHierarchyLayout(before);
    const after = looseInput(["C_NEAR_B", "D"]);
    const reduced = buildHierarchyLayout(after, cold.state);
    assert.equal(reduced.diagnostics.coldReplay, false);
    assert.equal(reduced.diagnostics.insertedBatchCount, 0);
    for (const label of ["C_NEAR_B", "D"]) {
      assert.equal(reduced.nodes.get(label)?.x, cold.nodes.get(label)?.x, label);
      assert.equal(reduced.nodes.get(label)?.stageId, cold.nodes.get(label)?.stageId, `${label}.stageId`);
    }
  });

  it("cold-initializes the first node restored from an empty project", () => {
    const empty = buildHierarchyLayout({
      hierarchyIdentity: "empty",
      goals: [],
      stages: [],
      nodes: [],
    });
    const first = looseInput(["B"]);
    const cold = buildHierarchyLayout(first);
    const restored = buildHierarchyLayout(first, empty.state);
    assert.equal(restored.diagnostics.coldReplay, true);
    assert.deepEqual([...restored.nodes], [...cold.nodes]);
    assert.deepEqual(restored.stages, cold.stages);
    assert.deepEqual(restored.goals, cold.goals);
  });

  it("slides an overrun neighbour Goal east when a warm insertion widens a column", () => {
    const cold = buildHierarchyLayout(neighbourInput("neighbour-v1"));
    const warm = buildHierarchyLayout(neighbourInput("neighbour-v2", { extraStage: true }), structuredClone(cold.state));
    assert.equal(warm.diagnostics.coldReplay, false);
    assert.equal(warm.diagnostics.reorganizedFromWarmFailure, false);
    assert.equal(warm.diagnostics.insertedBatchCount, 1);
    assert.equal(warm.diagnostics.pinBumps, 1);
    assert.ok(rigidShift(cold, warm, "goal:b") > 0, "goal:b slid east");
    assert.equal(rigidShift(cold, warm, "goal:a"), 0);
    assertDisjointGoals(warm);
  });

  it("keeps a neighbour Goal rigid when frame-collision resolution widens a column", () => {
    const cold = buildHierarchyLayout(neighbourInput("collision-v1"));
    const warm = buildHierarchyLayout(neighbourInput("collision-v2", { liftA3: true }), structuredClone(cold.state));
    assert.equal(warm.diagnostics.coldReplay, false);
    assert.equal(warm.diagnostics.reorganizedFromWarmFailure, false);
    assert.equal(warm.diagnostics.insertedBatchCount, 0);
    assert.ok(warm.diagnostics.frameBumps > 0, "the layer change relocates a frame");
    assert.ok(warm.state.columns[0].width > cold.state.columns[0].width, "the relocation widens the column");
    assert.ok(rigidShift(cold, warm, "goal:b") > 0, "goal:b slid east");
    assertDisjointGoals(warm);
  });

  it("leaves retained addresses untouched when a new Goal column splices mid-array", () => {
    const before = buildHierarchyLayout(spliceInput("splice-v1", false));
    const after = buildHierarchyLayout(spliceInput("splice-v2", true), structuredClone(before.state));
    assert.equal(after.diagnostics.coldReplay, false);
    assert.equal(after.diagnostics.reorganizedFromWarmFailure, false);
    assert.equal(after.diagnostics.insertedBatchCount, 1);
    const inserted = after.state.columns.findIndex((column) => column.tenants.some((tenant) => tenant.goalId === "goal:d"));
    const retainedB = after.state.columns.findIndex((column) => column.tenants.some((tenant) => tenant.goalId === "goal:b"));
    const retainedC = after.state.columns.findIndex((column) => column.tenants.some((tenant) => tenant.goalId === "goal:c"));
    assert.ok(retainedB < inserted && inserted < retainedC, "the new column splices between retained columns");
    for (const goal of ["goal:a", "goal:b", "goal:c"]) {
      assert.equal(rigidShift(before, after, goal), 0, goal);
    }
    const order = (result: HierarchyLayoutResult): string[] => result.goals
      .filter((goal) => goal.id !== "goal:d")
      .sort((a, b) => a.surface.bounds.x0 - b.surface.bounds.x0)
      .map((goal) => goal.id);
    assert.deepEqual(order(after), order(before));
    assertDisjointGoals(after);
  });

  it("places a warm-inserted batch inside the frame box its Goal reserved", () => {
    const cold = buildHierarchyLayout(pinnedGoalInput("pinned-v1"));
    assert.notEqual(pinOf(cold, "goal:c"), 0, "goal:c is pinned away from its column origin");
    const warm = buildHierarchyLayout(pinnedGoalInput("pinned-v2", { extraStage: true }), structuredClone(cold.state));
    assert.equal(warm.diagnostics.coldReplay, false);
    assert.equal(warm.diagnostics.reorganizedFromWarmFailure, false);
    assert.equal(warm.diagnostics.insertedBatchCount, 1);
    assertInsideFrameBox(warm, "draft:c2");
    for (const goal of ["goal:a", "goal:b"]) assert.equal(rigidShift(cold, warm, goal), 0, goal);
    const replayed = buildHierarchyLayout(pinnedGoalInput("pinned-v2", { extraStage: true }), structuredClone(warm.state));
    assert.equal(replayed.diagnostics.insertedBatchCount, 0);
    assertInsideFrameBox(replayed, "draft:c2");
    assertDisjointGoals(replayed);
  });

  it("keeps a later batch inside the frame box of a Goal opened by an earlier warm replay", () => {
    const cold = buildHierarchyLayout(pinnedGoalInput("opened-v1"));
    const opened = buildHierarchyLayout(pinnedGoalInput("opened-v2", { newGoal: true }), structuredClone(cold.state));
    assert.equal(opened.diagnostics.insertedBatchCount, 1);
    assert.notEqual(pinOf(opened, "goal:d"), 0, "the new Goal is homed away from its column origin");
    const grown = buildHierarchyLayout(pinnedGoalInput("opened-v3", { newGoalSecond: true }), structuredClone(opened.state));
    assert.equal(grown.diagnostics.coldReplay, false);
    assert.equal(grown.diagnostics.reorganizedFromWarmFailure, false);
    assert.equal(grown.diagnostics.insertedBatchCount, 1);
    assertInsideFrameBox(grown, "draft:d1");
    assertInsideFrameBox(grown, "draft:d2");
    assertDisjointGoals(grown);
  });

  it("rebuilds cold once when a restored address space breaks the surface invariants", () => {
    const cold = buildHierarchyLayout(input());
    const poisoned = structuredClone(cold.state);
    poisoned.nodeOffsets["A"] = poisoned.nodeOffsets["A"] + 5000;
    const recovered = buildHierarchyLayout(input(), poisoned);
    assert.equal(recovered.diagnostics.coldReplay, true);
    assert.equal(recovered.diagnostics.reorganizedFromWarmFailure, true);
    // The rebuild is visible to the user; the assertion that forced it is what
    // an operator reading the log afterwards has to go on.
    assert.ok(
      (recovered.diagnostics.warmFailureMessage ?? "").length > 0,
      "the reorganization carries the warm replay's message",
    );
    assert.deepEqual([...recovered.nodes], [...cold.nodes]);
    assert.deepEqual(recovered.goals, cold.goals);
    assertDisjointGoals(recovered);
    const replayed = buildHierarchyLayout(input(), recovered.state);
    assert.equal(replayed.diagnostics.reorganizedFromWarmFailure, false);
    assert.equal(replayed.diagnostics.warmFailureMessage, undefined);
  });
});
