import { strict as assert } from "node:assert";
import * as fs from "node:fs";
import * as path from "node:path";
import { describe, it } from "node:test";
import { JSDOM } from "jsdom";

import {
  compileHierarchyCanvasPlan,
  type HierarchyCanvasTokens,
} from "../webview/graph/hierarchyCanvas";
import {
  DEFAULT_HIERARCHY_LAYOUT_POLICY,
  buildHierarchyLayout,
} from "../webview/graph/hierarchyLayout";
import {
  measureHierarchyPerformance,
  measureHierarchyPerformanceSync,
  type HierarchyPerformanceMeasurement,
  type HierarchyPerformanceReport,
} from "../webview/graph/hierarchyPerformance";
import { createRenderer, type GraphRenderer } from "../webview/graph/adapter";
import type {
  GraphHierarchyPayloadV1,
  HierarchyLayoutInput,
  HierarchyLayoutResult,
  HierarchyPlacedNode,
} from "../webview/graph/hierarchyTypes";
import {
  assembleScene,
  buildScene,
  type InitPayload,
  type Scene,
} from "../webview/graph/scene";
import { serializeHierarchyFoldState } from "../webview/graph/hierarchyState";

interface FixtureNode {
  label: string;
  createdAt: string;
  dependencies: string[];
  literature: boolean;
  goalId: string | null;
}

interface FixtureStage {
  handle: string;
  description: string;
  state: string;
  goalId: string | null;
  createdAt: string;
  updatedAt: string;
  resolvedAt: string | null;
  memberLabels: string[];
}

interface FixtureGoal {
  id: string;
  label: string;
  state: string;
  active: boolean;
  dependencies: string[];
  createdAt: string;
  updatedAt: string;
}

interface HierarchyFixture {
  id: string;
  inputIdentity: string;
  input: {
    nodes: FixtureNode[];
    stages: FixtureStage[];
    goals: FixtureGoal[];
  };
}

interface FixtureFile {
  fixture: HierarchyFixture;
}

const fixtureDirectory = path.join(process.cwd(), "src", "test", "fixtures", "hierarchy");

function loadHierarchyFixture(name: string): HierarchyFixture {
  const file = JSON.parse(
    fs.readFileSync(path.join(fixtureDirectory, `${name}.json`), "utf8"),
  ) as FixtureFile;
  return file.fixture;
}

function layoutInput(fixture: HierarchyFixture): HierarchyLayoutInput {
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
}

function scenePayload(fixture: HierarchyFixture): InitPayload {
  const originStageByMember = new Map<string, string>();
  const goalIdByLabel = new Map(fixture.input.goals.map((goal) => [goal.label, goal.id]));
  for (const stage of fixture.input.stages) {
    for (const label of stage.memberLabels) originStageByMember.set(label, stage.handle);
  }
  const hierarchy: GraphHierarchyPayloadV1 = {
    schema_version: 1,
    identity: fixture.inputIdentity,
    goals: fixture.input.goals.map((goal) => ({
      id: goal.id,
      label: goal.label,
      state: goal.state,
      active: goal.active,
      // The gallery fixture stores human goal labels in this field; the wire
      // contract uses stable goal IDs.
      dependencies: goal.dependencies.map((dependency) => goalIdByLabel.get(dependency) ?? dependency),
      created_at: goal.createdAt,
      updated_at: goal.updatedAt,
    })),
    stages: fixture.input.stages.map((stage) => ({
      handle: stage.handle,
      description: stage.description,
      state: stage.state,
      target_id: stage.goalId,
      created_at: stage.createdAt,
      updated_at: stage.updatedAt,
      resolved_at: stage.resolvedAt,
      products: stage.memberLabels.map((label, sort_order) => ({
        label,
        label_snapshot: label,
        sort_order,
      })),
      update_products: [],
      pre_origin_products: [],
      unclassified_products: [],
    })),
    node_homes: fixture.input.nodes.map((node) => {
      const origin = originStageByMember.get(node.label) ?? null;
      return {
        label: node.label,
        target_id: node.goalId,
        stage_handles: origin === null ? [] : [origin],
        origin_stage_handle: origin,
        origin_stage_method: origin === null ? "no-stage-membership" : "origin-report-match",
        origin_stage_ambiguous: false,
        origin_stage_candidate_handles: origin === null ? [] : [origin],
        update_stage_handles: [],
        pre_origin_stage_handles: [],
      };
    }),
  };
  return {
    nodes: fixture.input.nodes.map((node) => ({
      label: node.label,
      description: node.label,
      status: "provisional",
      dependencies: [...node.dependencies],
      tags: node.literature ? ["literature"] : ["derivation"],
      created_at: node.createdAt,
      paper_references: node.literature ? ["fixture:paper.tex:1"] : [],
      target_id: node.goalId,
    })),
    clusters: [],
    targets: fixture.input.goals.map((goal) => ({
      id: goal.id,
      label: goal.label,
      state: goal.state,
    })),
    hierarchy,
    foldState: null,
  };
}

/**
 * A deterministic production-shaped input kept compactly in the probe rather
 * than adding another checked-in gallery artifact. Its dimensions mirror the
 * production-scale dev payload used for the gate: 420 staged / stable nodes,
 * 420 loose nodes, and 12 Goals. Every staged chain has real dependencies, so
 * the placer, hull compiler, and Cytoscape adapter all process materially more
 * than the small Test7 fixture.
 */
function productionScaleFixture(): HierarchyFixture {
  const goalCount = 12;
  const stagesPerGoal = 35;
  const nodesPerStage = 1;
  const goals: FixtureGoal[] = Array.from({ length: goalCount }, (_, goalIndex) => ({
    id: `scale-g${goalIndex}`,
    label: `Production-scale goal ${goalIndex}`,
    state: "active",
    active: true,
    dependencies: [],
    createdAt: "2027-01-01T00:00:00Z",
    updatedAt: "2027-01-01T00:00:00Z",
  }));
  const nodes: FixtureNode[] = [];
  const stages: FixtureStage[] = [];
  for (let goalIndex = 0; goalIndex < goalCount; goalIndex += 1) {
    let previousLabel: string | null = null;
    for (let stageIndex = 0; stageIndex < stagesPerGoal; stageIndex += 1) {
      const stageNumber = goalIndex * stagesPerGoal + stageIndex;
      const handle = `scale-stage-${String(stageNumber).padStart(2, "0")}`;
      const memberLabels: string[] = [];
      const stageHour = Math.floor(stageNumber / 60);
      const stageMinute = stageNumber % 60;
      for (let nodeIndex = 0; nodeIndex < nodesPerStage; nodeIndex += 1) {
        const label = `SCALE_G${goalIndex}_S${stageIndex}_N${nodeIndex}`;
        memberLabels.push(label);
        nodes.push({
          label,
          createdAt: `2027-01-01T${String(stageHour).padStart(2, "0")}:${String(stageMinute).padStart(2, "0")}:${String(nodeIndex).padStart(2, "0")}Z`,
          dependencies: nodeIndex === 0 && previousLabel !== null ? [previousLabel] : nodeIndex === 1 ? [memberLabels[0]] : [],
          literature: nodeIndex === 0 && stageIndex === 0,
          goalId: goals[goalIndex].id,
        });
      }
      stages.push({
        handle,
        description: `Production-scale Stage ${stageNumber}`,
        state: "active",
        goalId: goals[goalIndex].id,
        createdAt: "2027-01-01T00:00:00Z",
        updatedAt: "2027-01-01T00:00:00Z",
        resolvedAt: null,
        memberLabels,
      });
      previousLabel = memberLabels[memberLabels.length - 1];
    }
  }
  // Loose nodes model stable graph products without canonical Stage
  // membership. They still belong to a Goal, so Goal surfaces and target
  // metadata exercise the same path as staged nodes.
  for (let looseIndex = 0; looseIndex < 420; looseIndex += 1) {
    const goalIndex = looseIndex % goalCount;
    nodes.push({
      label: `SCALE_LOOSE_N${String(looseIndex).padStart(3, "0")}`,
      createdAt: `2027-01-02T${String(Math.floor(looseIndex / 60)).padStart(2, "0")}:${String(looseIndex % 60).padStart(2, "0")}:00Z`,
      dependencies: [],
      literature: false,
      goalId: goals[goalIndex].id,
    });
  }
  return {
    id: "production-scale",
    inputIdentity: "production-scale-hierarchy-v1",
    input: { nodes, stages, goals },
  };
}

interface AdapterDomProbe {
  host: HTMLElement;
  paintCalls: Readonly<Record<string, number>>;
  restore(): void;
}

/** Minimal DOM/canvas surface used by createRenderer without a native canvas. */
function installAdapterDom(): AdapterDomProbe {
  const dom = new JSDOM("<body><div id='renderer-host'></div></body>");
  const globals = globalThis as Record<string, unknown>;
  const previous = new Map<string, unknown>();
  const remember = (key: string): void => {
    previous.set(key, globals[key]);
  };
  const assignGlobal = (key: string, value: unknown): void => {
    Object.defineProperty(globals, key, {
      configurable: true,
      writable: true,
      value,
    });
  };
  for (const key of [
    "window",
    "document",
    "navigator",
    "HTMLElement",
    "HTMLCanvasElement",
    "Element",
    "Node",
    "Path2D",
    "requestAnimationFrame",
    "cancelAnimationFrame",
    "getComputedStyle",
  ]) remember(key);

  const calls: Record<string, number> = {};
  const mark = (name: string) => (): void => {
    calls[name] = (calls[name] ?? 0) + 1;
  };
  const context = {
    setTransform: mark("setTransform"),
    translate: mark("translate"),
    scale: mark("scale"),
    rotate: mark("rotate"),
    transform: mark("transform"),
    clearRect: mark("clearRect"),
    fillRect: mark("fillRect"),
    strokeRect: mark("strokeRect"),
    beginPath: mark("beginPath"),
    moveTo: mark("moveTo"),
    lineTo: mark("lineTo"),
    quadraticCurveTo: mark("quadraticCurveTo"),
    bezierCurveTo: mark("bezierCurveTo"),
    arcTo: mark("arcTo"),
    closePath: mark("closePath"),
    stroke: mark("stroke"),
    fill: mark("fill"),
    save: mark("save"),
    restore: mark("restore"),
    rect: mark("rect"),
    clip: mark("clip"),
    setLineDash: mark("setLineDash"),
    fillText: mark("fillText"),
    strokeText: mark("strokeText"),
    drawImage: mark("drawImage"),
    arc: mark("arc"),
    isPointInPath: () => false,
    measureText: (value: string) => ({ width: value.length * 6 }),
    globalAlpha: 1,
    fillStyle: "",
    strokeStyle: "",
    lineWidth: 1,
    font: "",
    textAlign: "left",
    textBaseline: "alphabetic",
  } as unknown as CanvasRenderingContext2D;
  Object.defineProperty(dom.window.HTMLCanvasElement.prototype, "getContext", {
    configurable: true,
    value: () => context,
  });
  class FakePath2D {
    constructor(readonly source?: string) {}
    moveTo = mark("pathMoveTo");
    lineTo = mark("pathLineTo");
    closePath = mark("pathClosePath");
  }
  const requestAnimationFrame = (callback: FrameRequestCallback): number =>
    setTimeout(() => callback(performance.now()), 0) as unknown as number;
  const cancelAnimationFrame = (handle: number): void => clearTimeout(handle);
  Object.defineProperty(dom.window, "matchMedia", {
    configurable: true,
    value: () => ({
      matches: true,
      media: "(prefers-reduced-motion: reduce)",
      onchange: null,
      addListener: () => undefined,
      removeListener: () => undefined,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
      dispatchEvent: () => false,
    }),
  });
  assignGlobal("window", dom.window);
  assignGlobal("document", dom.window.document);
  assignGlobal("navigator", dom.window.navigator);
  assignGlobal("HTMLElement", dom.window.HTMLElement);
  assignGlobal("HTMLCanvasElement", dom.window.HTMLCanvasElement);
  assignGlobal("Element", dom.window.Element);
  assignGlobal("Node", dom.window.Node);
  assignGlobal("Path2D", FakePath2D);
  assignGlobal("requestAnimationFrame", requestAnimationFrame);
  assignGlobal("cancelAnimationFrame", cancelAnimationFrame);
  assignGlobal("getComputedStyle", dom.window.getComputedStyle.bind(dom.window));
  Object.assign(dom.window, {
    Path2D: FakePath2D,
    requestAnimationFrame,
    cancelAnimationFrame,
  });
  const host = dom.window.document.getElementById("renderer-host") as HTMLElement;
  Object.defineProperties(host, {
    clientWidth: { configurable: true, value: 1280 },
    clientHeight: { configurable: true, value: 900 },
  });
  return {
    host,
    paintCalls: calls,
    restore: () => {
      for (const [key, value] of previous) {
        if (value === undefined) delete globals[key];
        else assignGlobal(key, value);
      }
      dom.window.close();
    },
  };
}

/** Identity of scene geometry, deliberately excluding status/metadata fields. */
function sceneGeometryIdentity(scene: Scene): string {
  return JSON.stringify({
    nodes: [...scene.nodes.values()]
      .map((node) => ({
        label: node.label,
        x: node.x,
        y: node.y,
        w: node.w,
        h: node.h,
        layer: node.layer,
      }))
      .sort((left, right) => left.label.localeCompare(right.label)),
    edges: scene.edges,
    regions: scene.regions.map((region) => ({
      id: region.id,
      kind: region.kind,
      extents: region.extents,
      outlineD: region.outlineD,
    })),
    width: scene.width,
    height: scene.height,
  });
}

function assertSamePlacedNode(actual: HierarchyPlacedNode | undefined, expected: HierarchyPlacedNode, label: string): void {
  assert.ok(actual, `missing retained node ${label}`);
  assert.deepEqual(actual, expected, `${label}: incremental insertion moved an existing address`);
}

function semanticNodeAddress(state: HierarchyLayoutResult["state"], label: string) {
  const frame = state.frames.find((candidate) => candidate.memberLabels.includes(label));
  assert.ok(frame, `${label}: missing semantic frame`);
  const column = state.columns.find((candidate) =>
    candidate.tenants.some((tenant) => tenant.goalId === frame.goalId),
  );
  assert.ok(column, `${label}: missing semantic column`);
  const tenant = column.tenants.find((candidate) => candidate.goalId === frame.goalId)!;
  return {
    columnId: column.id,
    goalId: frame.goalId,
    localX: tenant.horizontalOffset + state.nodeOffsets[label],
  };
}

const canvasTokens: HierarchyCanvasTokens = {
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

const rendererTokens: Record<string, string> = new Proxy(
  {},
  { get: () => "#888888" },
) as Record<string, string>;

describe("hierarchy integration performance probes", () => {
  it("measures representative Test7 work while asserting semantic reuse evidence", () => {
    const test7 = loadHierarchyFixture("test7");
    const test7Input = layoutInput(test7);
    const synthetic = loadHierarchyFixture("synthetic");
    const syntheticInput = layoutInput(synthetic);

    // These are the retained resources that a live viewer would already have
    // before a metadata-only update or an incremental batch arrives. Their
    // setup is intentionally outside the measured operations.
    const syntheticCold = buildHierarchyLayout(syntheticInput);
    const test7Payload = scenePayload(test7);
    const sceneBaseline = buildScene(test7Payload);
    const metadataPayload: InitPayload = {
      ...test7Payload,
      nodes: test7Payload.nodes.map((node, index) =>
        index === 0 ? { ...node, status: "reviewed" } : node,
      ),
    };

    const incrementalInput: HierarchyLayoutInput = {
      ...syntheticInput,
      hierarchyIdentity: "synthetic-hierarchy-v2",
      stages: [
        ...syntheticInput.stages,
        {
          handle: "s4",
          description: "Synthetic follow-up",
          state: "active",
          goalId: "g2",
          createdAt: "2026-01-01T00:00:06Z",
          updatedAt: "2026-01-01T00:00:06Z",
          resolvedAt: null,
          memberLabels: ["SYN_FOLLOWUP"],
        },
      ],
      nodes: [
        ...syntheticInput.nodes,
        {
          label: "SYN_FOLLOWUP",
          createdAt: "2026-01-01T00:00:06Z",
          dependencies: [],
          literature: false,
          goalId: "g2",
          originStageHandle: "s4",
        },
      ],
    };

    const seen: HierarchyPerformanceMeasurement[] = [];
    const report = measureHierarchyPerformanceSync({
      sink: (measurement) => seen.push(measurement),
      operations: {
        coldPlacement: () => {
          const cold = buildHierarchyLayout(test7Input);
          return {
            value: cold,
            structuralIdentity: cold.layoutIdentity,
            cacheStatus: "miss",
          };
        },
        warmStateRestore: ({ priorResults }) => {
          const cold = priorResults.get("coldPlacement") as HierarchyLayoutResult;
          const warm = buildHierarchyLayout(test7Input, JSON.parse(JSON.stringify(cold.state)));
          assert.equal(warm.diagnostics.coldReplay, false);
          assert.equal(warm.layoutIdentity, cold.layoutIdentity);
          assert.deepEqual([...warm.nodes], [...cold.nodes]);
          assert.deepEqual(warm.stages, cold.stages);
          assert.deepEqual(warm.goals, cold.goals);
          return {
            value: warm,
            structuralIdentity: warm.layoutIdentity,
            cacheStatus: "hit",
          };
        },
        incrementalReconciliation: () => {
          const incremental = buildHierarchyLayout(incrementalInput, syntheticCold.state);
          assert.equal(incremental.diagnostics.coldReplay, false);
          assert.equal(incremental.diagnostics.insertedBatchCount, 1);
          assert.ok(incremental.nodes.has("SYN_FOLLOWUP"));
          for (const [label, expected] of syntheticCold.nodes) {
            assertSamePlacedNode(incremental.nodes.get(label), expected, label);
            assert.deepEqual(
              semanticNodeAddress(incremental.state, label),
              semanticNodeAddress(syntheticCold.state, label),
              `${label}: semantic V2 address changed`,
            );
          }
          return {
            value: incremental,
            structuralIdentity: incremental.layoutIdentity,
            cacheStatus: "reused",
          };
        },
        metadataOnlyReuse: () => {
          const metadataScene = assembleScene(metadataPayload, sceneBaseline.layout);
          const baselineIdentity = sceneGeometryIdentity(sceneBaseline.scene);
          assert.equal(sceneGeometryIdentity(metadataScene), baselineIdentity);
          for (const [label, expected] of sceneBaseline.scene.nodes) {
            const actual = metadataScene.nodes.get(label);
            assert.ok(actual, `metadata scene dropped ${label}`);
            assert.equal(actual.x, expected.x, `${label}: metadata update changed x`);
            assert.equal(actual.y, expected.y, `${label}: metadata update changed y`);
            assert.equal(actual.layer, expected.layer, `${label}: metadata update changed layer`);
          }
          return {
            value: metadataScene,
            structuralIdentity: baselineIdentity,
            cacheStatus: "reused",
          };
        },
        explicitReflow: ({ priorResults }) => {
          const reflow = buildHierarchyLayout(test7Input, undefined, {
            ...DEFAULT_HIERARCHY_LAYOUT_POLICY,
            routingSpacing: DEFAULT_HIERARCHY_LAYOUT_POLICY.routingSpacing + 8,
          });
          const cold = priorResults.get("coldPlacement") as HierarchyLayoutResult;
          assert.notEqual(reflow.layoutIdentity, cold.layoutIdentity);
          return {
            value: reflow,
            structuralIdentity: reflow.layoutIdentity,
            cacheStatus: "rebuilt",
          };
        },
        sceneConstruction: () => {
          const built = buildScene(test7Payload);
          assert.equal(sceneGeometryIdentity(built.scene), sceneGeometryIdentity(sceneBaseline.scene));
          return {
            value: built,
            structuralIdentity: sceneGeometryIdentity(built.scene),
            cacheStatus: "miss",
          };
        },
        structuralCommandCompilationPaint: ({ priorResults }) => {
          const cold = priorResults.get("coldPlacement") as HierarchyLayoutResult;
          const plan = compileHierarchyCanvasPlan(
            { stages: cold.stages, goals: cold.goals },
            canvasTokens,
          );
          assert.ok(plan.commands.length > 0);
          assert.equal(plan.hits.size, cold.stages.length + cold.goals.length);
          return {
            value: plan,
            structuralIdentity: `${cold.layoutIdentity}:canvas`,
            cacheStatus: "rebuilt",
          };
        },
        serializedStateBytes: ({ priorResults }) => {
          const cold = priorResults.get("coldPlacement") as HierarchyLayoutResult;
          const serialized = serializeHierarchyFoldState(cold.state);
          assert.ok(serialized.length > 0);
          return {
            value: serialized,
            bytes: serialized,
            structuralIdentity: cold.state.sourceHierarchyIdentity,
            cacheStatus: "not-applicable",
          };
        },
      },
    });

    assert.equal(report.sampleCount, 1);
    assert.equal(report.measuredPhaseCount, 8);
    assert.deepEqual(
      seen.map((measurement) => measurement.phase),
      [
        "coldPlacement",
        "warmStateRestore",
        "incrementalReconciliation",
        "metadataOnlyReuse",
        "explicitReflow",
        "sceneConstruction",
        "structuralCommandCompilationPaint",
        "serializedStateBytes",
      ],
    );
    const serializedMeasurement = seen.find((measurement) => measurement.phase === "serializedStateBytes");
    assert.ok(serializedMeasurement?.serializedStateBytes !== undefined);

    // Keep this as an observation for local runs and CI artifacts. No timing
    // threshold is asserted because the probe is intended to compare runs,
    // not reject machines with different load or clock resolution.
    console.log(
      `[hierarchy-perf] Test7 ${JSON.stringify({
        durationsMs: Object.fromEntries(seen.map(({ phase, durationMs }) => [phase, durationMs])),
        serializedStateBytes: serializedMeasurement?.serializedStateBytes,
        nodeCount: test7Input.nodes.length,
        stageCount: test7Input.stages.length,
        goalCount: test7Input.goals.length,
      })}`,
    );
  });

  it("probes a larger production-scale scene through canvas paint, delta, and morph", async () => {
    const production = productionScaleFixture();
    const productionInput = layoutInput(production);
    const productionPayload = scenePayload(production);
    assert.equal(productionInput.nodes.length, 840);
    assert.equal(productionInput.stages.length, 420);
    assert.equal(productionInput.goals.length, 12);
    assert.ok(productionInput.nodes.length > loadHierarchyFixture("test7").input.nodes.length * 20);

    // The renderer starts from a retained Scene/layout, then receives a
    // metadata-only update and a deliberately different layout identity.
    const baseline = buildScene(productionPayload);
    const metadataPayload: InitPayload = {
      ...productionPayload,
      nodes: productionPayload.nodes.map((node, index) =>
        index < 12 ? { ...node, status: index % 2 === 0 ? "verified" : "locked" } : node,
      ),
    };
    const metadataScene = assembleScene(metadataPayload, baseline.layout);
    const reflowLayout = buildHierarchyLayout(productionInput, undefined, {
      ...DEFAULT_HIERARCHY_LAYOUT_POLICY,
      routingSpacing: DEFAULT_HIERARCHY_LAYOUT_POLICY.routingSpacing + 12,
    });
    const reflowScene = assembleScene(productionPayload, reflowLayout);
    assert.notEqual(reflowLayout.layoutIdentity, baseline.layout.layoutIdentity);
    const movedNodeCount = [...baseline.scene.nodes].filter(([label, node]) => {
      const next = reflowScene.nodes.get(label);
      return next !== undefined && (next.x !== node.x || next.y !== node.y);
    }).length;
    assert.ok(movedNodeCount > 0, "explicit production-scale reflow did not move any node");

    const dom = installAdapterDom();
    let renderer: GraphRenderer | undefined;
    let report: HierarchyPerformanceReport;
    try {
      const seen: HierarchyPerformanceMeasurement[] = [];
      report = await measureHierarchyPerformance({
        sink: (measurement) => seen.push(measurement),
        operations: {
          coldPlacement: () => {
            const cold = buildHierarchyLayout(productionInput);
            return {
              value: cold,
              structuralIdentity: cold.layoutIdentity,
              cacheStatus: "miss",
            };
          },
          warmStateRestore: ({ priorResults }) => {
            const cold = priorResults.get("coldPlacement") as HierarchyLayoutResult;
            const warm = buildHierarchyLayout(productionInput, JSON.parse(JSON.stringify(cold.state)));
            // This is a production-scale timing observation; exact layout
            // identity is asserted by the focused semantic probe above.
            assert.equal(warm.diagnostics.coldReplay, false);
            assert.equal(warm.nodes.size, cold.nodes.size);
            return {
              value: warm,
              structuralIdentity: warm.layoutIdentity,
              cacheStatus: "hit",
            };
          },
          sceneConstruction: () => {
            const built = buildScene(productionPayload);
            assert.equal(built.scene.nodes.size, productionInput.nodes.length);
            assert.equal(built.scene.edges.length, baseline.scene.edges.length);
            return {
              value: built,
              structuralIdentity: built.layout.layoutIdentity,
              cacheStatus: "miss",
            };
          },
          structuralCommandCompilationPaint: ({ priorResults }) => {
            const cold = priorResults.get("coldPlacement") as HierarchyLayoutResult;
            const plan = compileHierarchyCanvasPlan(
              { stages: cold.stages, goals: cold.goals },
              canvasTokens,
            );
            // Every surface contributes a fill, outline, header, labels, and
            // hit command. The lower bound is intentionally conservative and
            // therefore stable across contour details.
            assert.ok(plan.commands.length >= (cold.stages.length + cold.goals.length) * 4);
            assert.equal(plan.hits.size, cold.stages.length + cold.goals.length);
            renderer = createRenderer(dom.host, rendererTokens, { minimapCollapsed: true });
            renderer.setScene(baseline.scene);
            assert.ok((dom.paintCalls.fill ?? 0) > 0, "canvas hierarchy fill executor was not reached");
            assert.ok((dom.paintCalls.stroke ?? 0) > 0, "canvas hierarchy stroke executor was not reached");
            assert.ok((dom.paintCalls.fillText ?? 0) > 0, "canvas hierarchy label executor was not reached");
            return {
              value: plan,
              structuralIdentity: `${cold.layoutIdentity}:canvas`,
              cacheStatus: "rebuilt",
            };
          },
          serializedStateBytes: ({ priorResults }) => {
            const cold = priorResults.get("coldPlacement") as HierarchyLayoutResult;
            const serialized = serializeHierarchyFoldState(cold.state);
            return {
              value: serialized,
              bytes: serialized,
              structuralIdentity: cold.state.sourceHierarchyIdentity,
              cacheStatus: "not-applicable",
            };
          },
          rendererMorph: async () => {
            assert.ok(renderer, "paint phase did not initialize the renderer");
            const beforeCounts = renderer.counts();
            assert.deepEqual(beforeCounts, {
              nodes: baseline.scene.nodes.size,
              edges: baseline.scene.edges.length,
            });
            await renderer.applyDelta(metadataScene, {
              added: [],
              changed: [...metadataScene.nodes.keys()].slice(0, 12),
              removed: [],
            });
            assert.deepEqual(renderer.counts(), beforeCounts);
            await renderer.morph(reflowScene);
            assert.deepEqual(renderer.counts(), beforeCounts);
            return {
              value: renderer.counts(),
              structuralIdentity: `${reflowLayout.layoutIdentity}:renderer`,
              cacheStatus: "rebuilt",
            };
          },
        },
      });
      assert.equal(report.sampleCount, 1);
      assert.equal(report.measuredPhaseCount, 6);
      assert.deepEqual(
        seen.map((measurement) => measurement.phase),
        [
          "coldPlacement",
          "warmStateRestore",
          "sceneConstruction",
          "structuralCommandCompilationPaint",
          "serializedStateBytes",
          "rendererMorph",
        ],
      );
    } finally {
      renderer?.destroy();
      dom.restore();
    }

    // Checked-in budgets are primarily deterministic cardinality and state
    // size bounds. The generous wall ceiling catches hangs/egregious changes
    // without turning ordinary CI load variance into a failure.
    const serializedSummary = report.phases.serializedStateBytes?.serializedStateBytes;
    assert.ok(serializedSummary, "production-scale state did not report bytes");
    const serialized = serializedSummary.mean;
    assert.ok(serialized >= productionInput.nodes.length * 40);
    assert.ok(serialized <= productionInput.nodes.length * 2000);
    const wallBudgetsMs = {
      coldPlacement: 10_000,
      warmStateRestore: 5_000,
      sceneConstruction: 10_000,
      structuralCommandCompilationPaint: 5_000,
      serializedStateBytes: 2_000,
      rendererMorph: 10_000,
    } as const;
    for (const [phase, budgetMs] of Object.entries(wallBudgetsMs)) {
      const typedPhase = phase as keyof typeof wallBudgetsMs;
      assert.ok(
        report.phases[typedPhase]!.durationMs.max < budgetMs,
        `${phase} exceeded its ${budgetMs}ms production-scale ceiling`,
      );
    }
    console.log(
      `[hierarchy-perf] production-scale ${JSON.stringify({
        nodeCount: productionInput.nodes.length,
        stageCount: productionInput.stages.length,
        goalCount: productionInput.goals.length,
        movedNodeCount,
        serializedStateBytes: serialized,
        durationsMs: Object.fromEntries(
          Object.values(report.phases).map((phase) => [phase!.phase, phase!.durationMs.mean]),
        ),
      })}`,
    );
  });
});
