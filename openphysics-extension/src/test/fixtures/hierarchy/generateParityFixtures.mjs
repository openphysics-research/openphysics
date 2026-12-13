#!/usr/bin/env node

/**
 * Build the small, structural parity slice used by hierarchyParity.test.ts.
 *
 * This intentionally reads the gallery input and its exported hybrid scene,
 * then drops edges, cable routes, and renderer presentation.  The scene must
 * have been produced with the frozen command recorded in the output.
 *
 * Usage:
 *   node generateParityFixtures.mjs <input-dir> <scene-dir> --check
 *
 *   OPENPHYSICS_REGENERATE_FROZEN_HIERARCHY_PARITY=1 \
 *     node generateParityFixtures.mjs <input-dir> <scene-dir> --write
 *
 * Check mode proves that the three checked-in documents are exactly what the
 * frozen gallery export produces. Write mode updates those same paths; it is
 * deliberately opt-in because they are historical parity oracles.
 */
import { createHash } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const [inputDirectory, sceneDirectory, requestedMode = "--check"] = process.argv.slice(2);
if (!inputDirectory || !sceneDirectory || !["--check", "--write"].includes(requestedMode)) {
  throw new Error("usage: generateParityFixtures.mjs <input-dir> <scene-dir> [--check|--write]");
}
if (requestedMode === "--write" && process.env.OPENPHYSICS_REGENERATE_FROZEN_HIERARCHY_PARITY !== "1") {
  throw new Error(
    "refusing to regenerate frozen hierarchy parity without " +
      "OPENPHYSICS_REGENERATE_FROZEN_HIERARCHY_PARITY=1; review " +
      "the hierarchy placement oracle first",
  );
}
const fixtureDirectory = dirname(fileURLToPath(import.meta.url));

const configuration = {
  stageShape: "boxy",
  stageCollision: "clean",
  stageMembers: "cards",
  routingSpacing: 52,
  modelScale: 1,
  coordinateQuantum: 0.001,
};
const compare = (left, right) => left < right ? -1 : left > right ? 1 : 0;

const producerCommand = [
  "district_fold.ts <input.json> <output.svg>",
  "--hybrid --lod=node --stage-shape=boxy --stage-collision=clean",
  "--stage-members=cards --routing-spacing=52 --scene-json=<scene.json>",
].join(" ");

const round = (value) => Number(value.toFixed(3));
const roundedRect = (rect) => ({
  x0: round(rect.x0),
  y0: round(rect.y0),
  x1: round(rect.x1),
  y1: round(rect.y1),
});
const rectangleOutline = (rect) => ({
  points: [
    { x: round(rect.x0), y: round(rect.y0) },
    { x: round(rect.x1), y: round(rect.y0) },
    { x: round(rect.x1), y: round(rect.y1) },
    { x: round(rect.x0), y: round(rect.y1) },
  ],
});

const stableValue = (value) => {
  if (Array.isArray(value)) return value.map(stableValue);
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.keys(value).sort().map((key) => [key, stableValue(value[key])]));
  }
  return value;
};
const identity = (value) => createHash("sha256")
  .update(JSON.stringify(stableValue(value)))
  .digest("hex");

const sourceNodes = (raw) => {
  const idToLabel = new Map();
  for (const node of raw.nodes ?? []) {
    if (!node.label) continue;
    idToLabel.set(node.label, node.label);
    if (node.nodeId !== undefined) idToLabel.set(node.nodeId, node.label);
    if (node.id !== undefined) idToLabel.set(node.id, node.label);
  }
  const resolve = (value) => idToLabel.get(value) ?? String(value);
  return (raw.nodes ?? [])
    .filter((node) => node.label)
    .map((node) => ({
      label: node.label,
      createdAt: node.createdAt ?? node.created_at ?? "",
      dependencies: (node.deps ?? node.dependencies ?? []).map(resolve).sort(),
      literature: Boolean(node.lit ?? node.literature ?? (node.paperReferences?.length ?? 0)),
      goalId: node.targetId ?? null,
    }))
    .sort((a, b) => compare(a.label, b.label));
};

const sourceGoals = (raw) => {
  const values = Array.isArray(raw.targets)
    ? raw.targets
    : Object.entries(raw.targets ?? {}).map(([key, value]) =>
      typeof value === "string" ? { id: key, label: value } : value);
  return values
    .map((goal) => {
      const id = goal.id ?? goal.targetId ?? "";
      return {
        id,
        label: goal.label ?? goal.description ?? id,
        state: goal.state ?? raw.states?.[id] ?? "",
        active: Boolean(goal.active),
        dependencies: [...(goal.dependencies ?? [])].map(String).sort(),
        createdAt: goal.createdAt ?? goal.created_at ?? "",
        updatedAt: goal.updatedAt ?? goal.updated_at ?? "",
      };
    })
    .filter((goal) => goal.id)
    .sort((a, b) => compare(a.id, b.id));
};

const sourceStages = (raw, scene) => {
  const sceneById = new Map(scene.stages.map((stage) => [stage.id, stage]));
  const values = Array.isArray(raw.stages)
    ? raw.stages
    : Object.entries(raw.stages ?? {}).map(([handle, stage]) => ({ handle, ...stage }));
  return values
    .map((stage) => {
      const handle = stage.handle ?? "";
      const products = [...(stage.products ?? [])]
        .sort((a, b) => (a.sortOrder ?? 0) - (b.sortOrder ?? 0))
        .map((product) => product.label ?? "")
        .filter(Boolean);
      const sceneStage = sceneById.get(handle);
      return {
        handle,
        description: stage.description ?? "",
        state: stage.state ?? "",
        goalId: stage.targetId ?? sceneStage?.goalId ?? null,
        createdAt: stage.createdAt ?? stage.created_at ?? "",
        updatedAt: stage.updatedAt ?? stage.updated_at ?? "",
        resolvedAt: stage.resolvedAt ?? stage.resolved_at ?? null,
        memberLabels: [...(sceneStage ? sceneStage.memberIds : products.length ? products : (stage.labels ?? []))].sort(),
      };
    })
    .filter((stage) => stage.handle)
    .sort((a, b) => compare(a.handle, b.handle));
};

const overlaysBounds = (owner, kind) => owner.presentation?.overlays
  ?.find((overlay) => overlay.kind === kind)?.bounds ?? owner.bounds;

const surface = (bounds, pieces = [bounds]) => ({
  bounds: roundedRect(bounds),
  pieces: pieces.map(roundedRect),
  outlines: [rectangleOutline(bounds)],
});

const makeFixture = (id, raw, scene) => {
  const input = {
    nodes: sourceNodes(raw),
    stages: sourceStages(raw, scene),
    goals: sourceGoals(raw),
  };
  const inputIdentity = identity(input);
  const nodeByLabel = new Map(scene.nodes.map((node) => [node.label, node]));
  const maxY = Math.max(...scene.nodes.map((node) => node.y));
  const layerValues = [...new Set(scene.nodes.map((node) => node.y))].sort((a, b) => a - b);
  const rowPitch = layerValues.length > 1 ? layerValues[1] - layerValues[0] : 0;
  const layerOf = (node) => Math.round((maxY - node.y) / rowPitch);
  const dependentLabels = new Set(scene.edges.map((edge) => edge.sourceNodeId));
  const membersForGoal = (goalId) => scene.nodes
    .filter((node) => node.goalId === goalId)
    .map((node) => node.label)
    .sort();
  const stageExpected = (stage) => {
    const members = [...stage.memberIds].sort();
    const layers = members.map((label) => layerOf(nodeByLabel.get(label)));
    const headerBounds = overlaysBounds(stage, "stage-header");
    return {
      id: stage.id,
      goalId: stage.goalId === "__untargeted__" ? null : stage.goalId,
      title: stage.title,
      state: input.stages.find((inputStage) => inputStage.handle === stage.id)?.state ?? "",
      memberLabels: members,
      layer0: Math.min(...layers),
      layer1: Math.max(...layers),
      leafCount: members.filter((label) => !dependentLabels.has(label)).length,
      surface: surface(stage.bounds, stage.pieces.map((piece) => ({
        x0: piece.x0, y0: piece.y0, x1: piece.x1, y1: piece.y1,
      }))),
      headerBounds: roundedRect(headerBounds),
    };
  };
  const goalExpected = (goal) => {
    const members = membersForGoal(goal.id);
    const layers = members.map((label) => layerOf(nodeByLabel.get(label)));
    const headerBounds = overlaysBounds(goal, "goal-header");
    return {
      id: goal.id,
      title: goal.title,
      state: goal.state,
      stageIds: [...goal.stageIds].sort(compare),
      memberLabels: members,
      layer0: Math.min(...layers),
      layer1: Math.max(...layers),
      leafCount: members.filter((label) => !dependentLabels.has(label)).length,
      surface: surface(goal.bounds),
      headerBounds: roundedRect(headerBounds),
      contentY0: goal.contentY0 === undefined ? null : round(goal.contentY0),
    };
  };
  const expectedNodes = scene.nodes
    .map((node) => ({
      label: node.label,
      x: round(node.x),
      y: round(node.y),
      width: round(node.width),
      height: round(node.height),
      layer: layerOf(node),
      goalId: node.goalId === "__untargeted__" ? null : node.goalId,
      stageId: node.stageId,
    }))
    .sort((a, b) => compare(a.label, b.label));
  const expectedStages = [...scene.stages]
    .sort((a, b) => compare(a.id, b.id))
    .map(stageExpected);
  const expectedGoals = [...scene.goals]
    .sort((a, b) => compare(a.id, b.id))
    .map(goalExpected);
  return {
    id,
    inputIdentity,
    input,
    ordering: {
      nodes: expectedNodes.map((node) => node.label),
      stages: expectedStages.map((stage) => stage.id),
      goals: expectedGoals.map((goal) => goal.id),
    },
    expected: {
      nodes: expectedNodes,
      stages: expectedStages,
      goals: expectedGoals,
      diagnostics: {
        nodeCount: expectedNodes.length,
        stageCount: expectedStages.length,
        goalCount: expectedGoals.length,
        maxLayer: Math.max(...expectedNodes.map((node) => node.layer)),
        rowPitch: round(rowPitch),
        sourceViewBox: scene.viewBox,
      },
  },
  };
};

const fixtures = ["synthetic", "maxwell", "test7"].map((id) => {
  const raw = JSON.parse(readFileSync(`${inputDirectory}/${id}.json`, "utf8"));
  const scene = JSON.parse(readFileSync(`${sceneDirectory}/${id}.scene.json`, "utf8"));
  return makeFixture(id, raw, scene);
});

const provenance = {
  producer: "district_fold",
  command: producerCommand,
  configuration,
  generatedBy: "openphysics-extension/src/test/fixtures/hierarchy/generateParityFixtures.mjs",
  excludes: ["dependency edges", "cable routes", "routing diagnostics", "SVG paths"],
};
const documents = fixtures.map((fixture) => ({
  schemaVersion: 1,
  provenance,
  fixture,
}));

for (const document of documents) {
  const destination = join(fixtureDirectory, `${document.fixture.id}.json`);
  const generated = `${JSON.stringify(document, null, 2)}\n`;
  if (requestedMode === "--write") writeFileSync(destination, generated);
  else if (readFileSync(destination, "utf8") !== generated) {
    throw new Error(`${document.fixture.id}: frozen hierarchy parity fixture is out of date`);
  }
}
process.stdout.write(`${requestedMode === "--write" ? "wrote" : "verified"} ${documents.length} hierarchy parity fixtures\n`);
