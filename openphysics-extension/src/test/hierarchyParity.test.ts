import { createHash } from "node:crypto";
import { strict as assert } from "node:assert";
import { describe, it } from "node:test";
import * as fs from "node:fs";
import * as path from "node:path";

import { buildHierarchyLayout } from "../webview/graph/hierarchyLayout";
import type {
  HierarchyLayoutInput,
  HierarchyLayoutResult,
  HierarchyPlacedGoal,
  HierarchyPlacedNode,
  HierarchyPlacedStage,
  HierarchyRect,
  HierarchySurface,
} from "../webview/graph/hierarchyTypes";

/** Structural slice emitted by generateParityFixtures.mjs. */
export interface HierarchyParityFixture {
  id: string;
  inputIdentity: string;
  input: {
    nodes: Array<{
      label: string;
      createdAt: string;
      dependencies: string[];
      literature: boolean;
      goalId: string | null;
    }>;
    stages: Array<{
      handle: string;
      description: string;
      state: string;
      goalId: string | null;
      createdAt: string;
      updatedAt: string;
      resolvedAt: string | null;
      memberLabels: string[];
    }>;
    goals: Array<{
      id: string;
      label: string;
      state: string;
      active: boolean;
      dependencies: string[];
      createdAt: string;
      updatedAt: string;
    }>;
  };
  ordering: { nodes: string[]; stages: string[]; goals: string[] };
  expected: {
    nodes: Array<{
      label: string;
      x: number;
      y: number;
      width: number;
      height: number;
      layer: number;
      goalId: string | null;
      stageId: string;
    }>;
    stages: Array<{
      id: string;
      goalId: string | null;
      title: string;
      state: string;
      memberLabels: string[];
      layer0: number;
      layer1: number;
      leafCount: number;
      surface: {
        bounds: HierarchyRect;
        pieces: HierarchyRect[];
        outlines: Array<{ points: Array<{ x: number; y: number }> }>;
      };
      headerBounds: HierarchyRect;
    }>;
    goals: Array<{
      id: string;
      title: string;
      state: string;
      stageIds: string[];
      memberLabels: string[];
      layer0: number;
      layer1: number;
      leafCount: number;
      surface: {
        bounds: HierarchyRect;
        pieces: HierarchyRect[];
        outlines: Array<{ points: Array<{ x: number; y: number }> }>;
      };
      headerBounds: HierarchyRect;
      contentY0: number | null;
    }>;
    diagnostics: {
      nodeCount: number;
      stageCount: number;
      goalCount: number;
      maxLayer: number;
      rowPitch: number;
      sourceViewBox: HierarchyRect & { width: number; height: number };
    };
  };
}

interface FixtureFile {
  schemaVersion: number;
  provenance: {
    producer: string;
    command: string;
    configuration: {
      stageShape: string;
      stageCollision: string;
      stageMembers: string;
      routingSpacing: number;
      modelScale: number;
      coordinateQuantum: number;
    };
    excludes: string[];
  };
  fixture: HierarchyParityFixture;
}

const fixtureDirectory = path.join(process.cwd(), "src", "test", "fixtures", "hierarchy");
const fixtureFiles = ["synthetic", "maxwell", "test7"].map((id) =>
  JSON.parse(fs.readFileSync(path.join(fixtureDirectory, `${id}.json`), "utf8")) as FixtureFile,
);

const close = (actual: number, expected: number, message: string): void => {
  assert.ok(Math.abs(actual - expected) <= 0.001, `${message}: ${actual} ≠ ${expected}`);
};

const stableValue = (value: unknown): unknown => {
  if (Array.isArray(value)) return value.map(stableValue);
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.keys(value as Record<string, unknown>).sort().map((key) => [
      key,
      stableValue((value as Record<string, unknown>)[key]),
    ]));
  }
  return value;
};

/** Canonical identity intentionally ignores transport ordering. */
const canonicalInput = (input: HierarchyParityFixture["input"]): HierarchyParityFixture["input"] => ({
  nodes: [...input.nodes]
    .sort((a, b) => a.label < b.label ? -1 : a.label > b.label ? 1 : 0)
    .map((node) => ({ ...node, dependencies: [...node.dependencies].sort() })),
  stages: [...input.stages]
    .sort((a, b) => a.handle < b.handle ? -1 : a.handle > b.handle ? 1 : 0)
    .map((stage) => ({ ...stage, memberLabels: [...stage.memberLabels].sort() })),
  goals: [...input.goals]
    .sort((a, b) => a.id < b.id ? -1 : a.id > b.id ? 1 : 0)
    .map((goal) => ({ ...goal, dependencies: [...goal.dependencies].sort() })),
});

const inputIdentity = (input: HierarchyParityFixture["input"]): string => createHash("sha256")
  .update(JSON.stringify(stableValue(canonicalInput(input))))
  .digest("hex");

const mapBy = <T, K extends string>(values: readonly T[], key: (value: T) => K): Map<K, T> =>
  new Map(values.map((value) => [key(value), value]));

const lexical = (values: readonly string[]): string[] => [...values].sort();

const layoutInput = (fixture: HierarchyParityFixture): HierarchyLayoutInput => {
  const originStageByMember = new Map<string, string>();
  for (const stage of fixture.input.stages) {
    for (const label of stage.memberLabels) {
      assert.ok(!originStageByMember.has(label), `${fixture.id}:${label}: duplicate origin Stage`);
      originStageByMember.set(label, stage.handle);
    }
  }
  return {
    hierarchyIdentity: fixture.inputIdentity,
    nodes: fixture.input.nodes.map((node) => ({
      ...node,
      originStageHandle: originStageByMember.get(node.label) ?? null,
    })),
    stages: fixture.input.stages,
    goals: fixture.input.goals,
  };
};

const assertRect = (actual: HierarchyRect, expected: HierarchyRect, label: string): void => {
  close(actual.x0, expected.x0, `${label}.x0`);
  close(actual.y0, expected.y0, `${label}.y0`);
  close(actual.x1, expected.x1, `${label}.x1`);
  close(actual.y1, expected.y1, `${label}.y1`);
};

const assertSurface = (actual: HierarchySurface, expected: HierarchyParityFixture["expected"]["stages"][number]["surface"], label: string): void => {
  assertRect(actual.bounds, expected.bounds, `${label}.bounds`);
  assert.equal(actual.pieces.length, expected.pieces.length, `${label}.pieces.length`);
  expected.pieces.forEach((piece, index) => assertRect(actual.pieces[index], piece, `${label}.pieces[${index}]`));
  assert.equal(actual.outlines.length, expected.outlines.length, `${label}.outlines.length`);
  expected.outlines.forEach((outline, outlineIndex) => {
    assert.equal(actual.outlines[outlineIndex].points.length, outline.points.length, `${label}.outlines[${outlineIndex}]`);
    outline.points.forEach((point, pointIndex) => {
      close(actual.outlines[outlineIndex].points[pointIndex].x, point.x, `${label}.outlines[${outlineIndex}].points[${pointIndex}].x`);
      close(actual.outlines[outlineIndex].points[pointIndex].y, point.y, `${label}.outlines[${outlineIndex}].points[${pointIndex}].y`);
    });
  });
};

/** Compares only the frozen structural contract; cable output is out of scope. */
export function assertHierarchyLayoutParity(
  actual: Pick<HierarchyLayoutResult, "nodes" | "stages" | "goals">,
  fixture: HierarchyParityFixture,
): void {
  const expectedNodes = mapBy(fixture.expected.nodes, (node) => node.label);
  assert.equal(actual.nodes.size, expectedNodes.size, `${fixture.id}: node count`);
  for (const [label, expected] of expectedNodes) {
    const node = actual.nodes.get(label) as HierarchyPlacedNode | undefined;
    assert.ok(node, `${fixture.id}: missing node ${label}`);
    close(node.x, expected.x, `${fixture.id}:${label}.x`);
    close(node.y, expected.y, `${fixture.id}:${label}.y`);
    close(node.width, expected.width, `${fixture.id}:${label}.width`);
    close(node.height, expected.height, `${fixture.id}:${label}.height`);
    assert.equal(node.layer, expected.layer, `${fixture.id}:${label}.layer`);
    assert.equal(node.goalId, expected.goalId, `${fixture.id}:${label}.goalId`);
    const owningStage = actual.stages.find((stage) => stage.id === node.stageId);
    assert.equal(owningStage?.presentationId, expected.stageId, `${fixture.id}:${label}.stageId`);
  }

  const expectedStages = mapBy(fixture.expected.stages, (stage) => stage.id);
  const actualStages = mapBy(actual.stages, (stage) => stage.presentationId);
  assert.deepEqual([...actualStages.keys()].sort(), [...expectedStages.keys()].sort(), `${fixture.id}: stage IDs`);
  for (const [id, expected] of expectedStages) {
    const stage = actualStages.get(id) as HierarchyPlacedStage | undefined;
    assert.ok(stage, `${fixture.id}: missing stage ${id}`);
    assert.equal(stage.goalId, expected.goalId, `${fixture.id}:${id}.goalId`);
    assert.equal(stage.title, expected.title, `${fixture.id}:${id}.title`);
    assert.equal(stage.state, expected.state, `${fixture.id}:${id}.state`);
    assert.deepEqual(stage.memberLabels, expected.memberLabels, `${fixture.id}:${id}.memberLabels`);
    assert.equal(stage.layer0, expected.layer0, `${fixture.id}:${id}.layer0`);
    assert.equal(stage.layer1, expected.layer1, `${fixture.id}:${id}.layer1`);
    assert.equal(stage.leafCount, expected.leafCount, `${fixture.id}:${id}.leafCount`);
    assertSurface(stage.surface, expected.surface, `${fixture.id}:${id}.surface`);
    assertRect(stage.headerBounds, expected.headerBounds, `${fixture.id}:${id}.headerBounds`);
  }

  const expectedGoals = mapBy(fixture.expected.goals, (goal) => goal.id);
  const actualGoals = mapBy(actual.goals, (goal) => goal.id);
  assert.deepEqual([...actualGoals.keys()].sort(), [...expectedGoals.keys()].sort(), `${fixture.id}: goal IDs`);
  for (const [id, expected] of expectedGoals) {
    const goal = actualGoals.get(id) as HierarchyPlacedGoal | undefined;
    assert.ok(goal, `${fixture.id}: missing goal ${id}`);
    assert.equal(goal.title, expected.title, `${fixture.id}:${id}.title`);
    assert.equal(goal.state, expected.state, `${fixture.id}:${id}.state`);
    assert.deepEqual(
      goal.stageIds.map((stageId) => actual.stages.find((stage) => stage.id === stageId)?.presentationId).sort(),
      [...expected.stageIds].sort(),
      `${fixture.id}:${id}.stageIds`,
    );
    assert.deepEqual(goal.memberLabels, expected.memberLabels, `${fixture.id}:${id}.memberLabels`);
    assert.equal(goal.layer0, expected.layer0, `${fixture.id}:${id}.layer0`);
    assert.equal(goal.layer1, expected.layer1, `${fixture.id}:${id}.layer1`);
    assert.equal(goal.leafCount, expected.leafCount, `${fixture.id}:${id}.leafCount`);
    assertSurface(goal.surface, expected.surface, `${fixture.id}:${id}.surface`);
    assertRect(goal.headerBounds, expected.headerBounds, `${fixture.id}:${id}.headerBounds`);
  }
}

describe("hierarchy placement parity fixtures", () => {
  it("record the agreed non-cable producer configuration", () => {
    for (const file of fixtureFiles) {
      assert.equal(file.schemaVersion, 1);
      assert.equal(file.provenance.producer, "district_fold");
      assert.equal(file.provenance.configuration.stageShape, "boxy");
      assert.equal(file.provenance.configuration.stageCollision, "clean");
      assert.equal(file.provenance.configuration.stageMembers, "cards");
      assert.equal(file.provenance.configuration.routingSpacing, 52);
      assert.ok(file.provenance.excludes.some((value) => value.includes("cable")));
      assert.ok(file.provenance.excludes.some((value) => value.includes("routing")));
    }
  });

  for (const file of fixtureFiles) {
    const fixture = file.fixture;
    describe(fixture.id, () => {
      it("has stable identity and canonical ordering under input permutations", () => {
        assert.equal(inputIdentity(fixture.input), fixture.inputIdentity);
        assert.deepEqual(fixture.ordering.nodes, lexical(fixture.ordering.nodes));
        assert.deepEqual(fixture.ordering.stages, lexical(fixture.ordering.stages));
        assert.deepEqual(fixture.ordering.goals, lexical(fixture.ordering.goals));
        const reordered = structuredClone(fixture.input);
        reordered.nodes.reverse();
        reordered.stages.reverse();
        reordered.goals.reverse();
        for (const node of reordered.nodes) node.dependencies.reverse();
        for (const stage of reordered.stages) stage.memberLabels.reverse();
        for (const goal of reordered.goals) goal.dependencies.reverse();
        assert.equal(inputIdentity(reordered), fixture.inputIdentity);
      });

      it("keeps the structural slice internally coherent", () => {
        const nodes = mapBy(fixture.expected.nodes, (node) => node.label);
        const stages = mapBy(fixture.expected.stages, (stage) => stage.id);
        const goals = mapBy(fixture.expected.goals, (goal) => goal.id);
        assert.equal(fixture.expected.diagnostics.nodeCount, nodes.size);
        assert.equal(fixture.expected.diagnostics.stageCount, stages.size);
        assert.equal(fixture.expected.diagnostics.goalCount, goals.size);
        assert.equal(fixture.expected.diagnostics.maxLayer, Math.max(...[...nodes.values()].map((node) => node.layer)));
        for (const node of nodes.values()) {
          const stage = stages.get(node.stageId);
          assert.ok(stage, `${node.label}: stage ownership`);
          assert.ok(stage.memberLabels.includes(node.label), `${node.label}: stage membership`);
          const goal = goals.get(node.goalId ?? "__untargeted__");
          assert.ok(goal, `${node.label}: goal ownership`);
          assert.ok(goal.memberLabels.includes(node.label), `${node.label}: goal membership`);
          assert.ok(node.layer >= stage.layer0 && node.layer <= stage.layer1, `${node.label}: stage layer range`);
        }
        for (const stage of stages.values()) {
          assert.deepEqual(stage.memberLabels, lexical(stage.memberLabels), `${stage.id}: member ordering`);
          assert.ok(stage.layer0 <= stage.layer1, `${stage.id}: layer range`);
          assert.ok(stage.surface.pieces.length > 0, `${stage.id}: surface pieces`);
          assert.ok(stage.surface.outlines.length > 0, `${stage.id}: surface outlines`);
        }
        for (const goal of goals.values()) {
          assert.deepEqual(goal.stageIds, lexical(goal.stageIds), `${goal.id}: stage ordering`);
          assert.deepEqual(goal.memberLabels, lexical(goal.memberLabels), `${goal.id}: member ordering`);
          assert.ok(goal.layer0 <= goal.layer1, `${goal.id}: layer range`);
          assert.ok(goal.surface.pieces.length > 0, `${goal.id}: surface pieces`);
        }
      });

      it("matches the production hierarchy placer", () => {
        const input = layoutInput(fixture);
        const actual = buildHierarchyLayout(input);
        assertHierarchyLayoutParity(actual, fixture);

        const reordered = structuredClone(input);
        reordered.nodes.reverse();
        reordered.stages.reverse();
        reordered.goals.reverse();
        for (const node of reordered.nodes) node.dependencies.reverse();
        for (const stage of reordered.stages) stage.memberLabels.reverse();
        for (const goal of reordered.goals) goal.dependencies.reverse();
        const reorderedActual = buildHierarchyLayout(reordered);
        assert.equal(reorderedActual.layoutIdentity, actual.layoutIdentity);
        assertHierarchyLayoutParity(reorderedActual, fixture);
      });
    });
  }
});
