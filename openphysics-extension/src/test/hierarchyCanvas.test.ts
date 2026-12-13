import { strict as assert } from "node:assert";
import { describe, it } from "node:test";

import {
  compileHierarchyCanvas,
  compileHierarchyCanvasPlan,
  hierarchyCanvasHitId,
  type HierarchyCanvasCommand,
  type HierarchyCanvasTokens,
} from "../webview/graph/hierarchyCanvas";
import type {
  HierarchyPlacedGoal,
  HierarchyPlacedStage,
  HierarchySurface,
} from "../webview/graph/hierarchyTypes";

const tokens: HierarchyCanvasTokens = {
  goalFill: "goal-fill",
  stageFill: "stage-fill",
  goalOutline: "goal-outline",
  stageOutline: "stage-outline",
  goalHeaderFill: "goal-header-fill",
  stageHeaderFill: "stage-header-fill",
  goalHeaderStroke: "goal-header-stroke",
  stageHeaderStroke: "stage-header-stroke",
  goalLabel: "goal-label",
  stageLabel: "stage-label",
};

const rectSurface = (x0 = 0, y0 = 0, x1 = 200, y1 = 120): HierarchySurface => ({
  bounds: { x0, y0, x1, y1 },
  pieces: [{ x0, y0, x1, y1 }],
  outlines: [{ points: [{ x: x0, y: y0 }, { x: x1, y: y0 }, { x: x1, y: y1 }, { x: x0, y: y1 }] }],
});

const notchSurface: HierarchySurface = {
  bounds: { x0: 0, y0: 0, x1: 220, y1: 160 },
  pieces: [
    { x0: 0, y0: 0, x1: 220, y1: 50 },
    { x0: 0, y0: 50, x1: 80, y1: 160 },
    { x0: 140, y0: 50, x1: 220, y1: 160 },
  ],
  outlines: [{ points: [
    { x: 0, y: 0 }, { x: 220, y: 0 }, { x: 220, y: 160 }, { x: 140, y: 160 },
    { x: 140, y: 50 }, { x: 80, y: 50 }, { x: 80, y: 160 }, { x: 0, y: 160 },
  ] }],
};

const stage = (id: string, surface: HierarchySurface = rectSurface()): HierarchyPlacedStage => ({
  id,
  presentationId: id,
  goalId: "goal-a",
  title: `Stage ${id}`,
  state: "resolved",
  memberLabels: ["member-not-geometry"],
  layer0: 0,
  layer1: 1,
  leafCount: 1,
  surface,
  headerBounds: { x0: surface.bounds.x0 + 8, y0: surface.bounds.y0 + 8, x1: surface.bounds.x1 - 8, y1: surface.bounds.y0 + 40 },
});

const goal = (id: string, surface: HierarchySurface = rectSurface()): HierarchyPlacedGoal => ({
  id,
  title: `Goal ${id}`,
  state: "active",
  stageIds: ["stage-a"],
  memberLabels: ["goal-member-not-geometry"],
  layer0: 0,
  layer1: 1,
  leafCount: 1,
  surface,
  headerBounds: { x0: surface.bounds.x0 + 12, y0: surface.bounds.y0 + 12, x1: surface.bounds.x1 - 12, y1: surface.bounds.y0 + 48 },
});

const pathCommands = (commands: readonly HierarchyCanvasCommand[]) => commands.filter(
  (command) => command.kind === "moveTo" || command.kind === "lineTo" || command.kind === "close",
);

describe("hierarchy canvas structural command compiler", () => {
  it("compiles a rectangle from traced contours and keeps header geometry separate", () => {
    const commands = compileHierarchyCanvas({ goals: [goal("g")], stages: [stage("s")] }, tokens);
    const goalPath = pathCommands(commands).filter(
      (command) => command.surfaceId === "goal:g" && command.phase === "goal-fill",
    );
    assert.deepEqual(
      goalPath.filter((command) => command.kind !== "close").map((command) => [command.x, command.y]),
      [[0, 0], [200, 0], [200, 120], [0, 120]],
    );
    assert.equal(commands.filter((command) => command.kind === "fill" && command.surfaceId === "goal:g").length, 1);
    assert.equal(commands.filter((command) => command.kind === "stroke" && command.surfaceId === "goal:g").length, 1);
    const header = commands.find((command) => command.kind === "header" && command.surfaceId === "goal:g");
    assert.ok(header && header.kind === "header");
    assert.deepEqual(header.bounds, { x0: 12, y0: 12, x1: 188, y1: 48 });
    assert.deepEqual(header.divider, { x0: 12, x1: 188, y: 48 });
    assert.equal(commands.filter((command) => command.kind === "label" && command.surfaceId === "goal:g").length, 2);
  });

  it("preserves an orthogonal notch as one exact hit contour", () => {
    const plan = compileHierarchyCanvasPlan({ goals: [], stages: [stage("notched", notchSurface)] }, tokens);
    const hit = plan.hits.get(hierarchyCanvasHitId("stage", "notched"));
    assert.ok(hit);
    assert.deepEqual(hit.contours, notchSurface.outlines);
    assert.equal(hit.bounds, plan.commands.find((command) => command.kind === "hit")!.bounds);
    assert.equal(plan.commands.filter((command) => command.kind === "close").length, 2);
    assert.equal(plan.commands.some((command) => command.kind === "stroke" && command.surfaceId === "stage:notched"), true);
    // Pieces are source/audit geometry; the compiler does not paint each piece
    // and thereby does not turn a notch into overlapping rectangle borders.
    assert.equal(plan.commands.some((command) => command.kind === "fill" && "pieces" in command), false);
  });

  it("has deterministic Goal-then-Stage z-order and stable identities", () => {
    const first = compileHierarchyCanvas({ goals: [goal("z"), goal("a")], stages: [stage("z"), stage("a")] }, tokens);
    const second = compileHierarchyCanvas({ goals: [goal("a"), goal("z")], stages: [stage("a"), stage("z")] }, tokens);
    assert.deepEqual(second, first);
    const phases = first.map((command) => command.phase);
    const firstStageFill = phases.indexOf("stage-fill");
    const firstGoalOutline = phases.indexOf("goal-outline");
    const firstStageOutline = phases.indexOf("stage-outline");
    assert.ok(firstStageFill > phases.indexOf("goal-fill"));
    assert.ok(firstGoalOutline > firstStageFill);
    assert.ok(firstStageOutline > firstGoalOutline);
    assert.equal(first.find((command) => command.kind === "fill" && command.surfaceId === "goal:a")!.hitTestId, "hierarchy:goal:a");
    assert.equal(first.find((command) => command.kind === "fill" && command.surfaceId === "stage:a")!.hitTestId, "hierarchy:stage:a");
    assert.notEqual(
      first.find((command) => command.kind === "hit" && command.surfaceId === "goal:z")!.hitTestId,
      first.find((command) => command.kind === "hit" && command.surfaceId === "stage:z")!.hitTestId,
    );
  });

  it("does not synthesize geometry from member inventories", () => {
    const left = goal("same", rectSurface(5, 7, 105, 107));
    const right = { ...left, memberLabels: ["completely", "different", "members"] };
    const a = compileHierarchyCanvas({ goals: [left], stages: [] }, tokens);
    const b = compileHierarchyCanvas({ goals: [right], stages: [] }, tokens);
    assert.deepEqual(b, a);
    assert.equal(a.some((command) => command.kind === "label" && command.text.includes("member")), false);
  });

  it("keeps supplied token values in paint and label commands", () => {
    const commands = compileHierarchyCanvas({ goals: [goal("g")], stages: [stage("s")] }, tokens);
    const fill = commands.find((command) => command.kind === "fill" && command.surfaceKind === "goal");
    const stroke = commands.find((command) => command.kind === "stroke" && command.surfaceKind === "stage");
    const header = commands.find((command) => command.kind === "header" && command.surfaceKind === "stage");
    const label = commands.find((command) => command.kind === "label" && command.surfaceKind === "goal");
    assert.equal(fill && fill.kind === "fill" ? fill.fillStyle : undefined, tokens.goalFill);
    assert.equal(stroke && stroke.kind === "stroke" ? stroke.strokeStyle : undefined, tokens.stageOutline);
    assert.equal(header && header.kind === "header" ? header.fillStyle : undefined, tokens.stageHeaderFill);
    assert.equal(label && label.kind === "label" ? label.color : undefined, tokens.goalLabel);
  });
});
