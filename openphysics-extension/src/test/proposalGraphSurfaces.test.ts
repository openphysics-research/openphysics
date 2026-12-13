import { strict as assert } from "node:assert";
import { describe, it } from "node:test";
import cytoscape from "cytoscape";

import { buildStylesheet, hierarchyCanvasTokensFor, nodeClasses } from "../webview/graph/adapter";
import {
  compileHierarchyCanvas,
  type HierarchyCanvasStage,
  type HierarchyCanvasStrokeCommand,
  type HierarchyCanvasTokens,
} from "../webview/graph/hierarchyCanvas";
import type {
  HierarchyOrthogonalLoop,
  HierarchyPlacedGoal,
  HierarchyRect,
} from "../webview/graph/hierarchyTypes";
import type { SceneNode } from "../webview/graph/scene";
import { TOKENS_DARK, TOKENS_LIGHT } from "../webview/graph/tokens";

function node(over: Partial<SceneNode> = {}): SceneNode {
  return {
    label: "N",
    x: 0,
    y: 0,
    w: 40,
    h: 20,
    lines: ["N"],
    layer: 0,
    status: "provisional",
    reviewState: null,
    flagged: false,
    flagSource: null,
    flagSourceLabel: null,
    flagReason: null,
    description: "",
    contentPreview: "",
    tags: [],
    lit: false,
    litKey: null,
    targetId: null,
    clusterIds: [],
    deps: [],
    dependents: [],
    edgeless: false,
    pendingProposals: [],
    ...over,
  };
}

describe("the proposal outline class", () => {
  it("is absent while no proposal stands against the node", () => {
    assert.deepEqual(nodeClasses(node()), []);
  });

  it("is assigned when the node carries pending proposals", () => {
    assert.deepEqual(nodeClasses(node({ pendingProposals: [2] })), ["has-proposal"]);
  });

  it("rides alongside the trust classes", () => {
    assert.deepEqual(nodeClasses(node({ status: "locked", pendingProposals: [1] })), [
      "trusted",
      "locked",
      "has-proposal",
    ]);
  });

  it("is declared before the flag class so flag red wins the border", () => {
    const both = nodeClasses(node({ pendingProposals: [1], flagged: true, flagSource: "direct" }));
    assert.deepEqual(both, ["has-proposal", "flag-tip"]);
    assert.ok(
      both.indexOf("has-proposal") < both.indexOf("flag-tip"),
      "later classes win in the stylesheet, so the flag must come last",
    );
  });

  it("rides on an inherited flag too", () => {
    assert.deepEqual(
      nodeClasses(node({ pendingProposals: [1], flagged: true, flagSource: "inherited" })),
      ["has-proposal", "flag-inherited"],
    );
  });
});

describe("the proposal outline style", () => {
  const sheet = buildStylesheet(TOKENS_LIGHT) as Array<{ selector: string; style: Record<string, unknown> }>;
  const ruleFor = (selector: string) => sheet.find((rule) => rule.selector === selector);
  const indexOf = (selector: string) => sheet.findIndex((rule) => rule.selector === selector);

  it("keeps inheritance dashed and uses the tip's heavier stroke when both marks stand", () => {
    const dual = node({ flagged: true, flagSource: "direct", flagInheritedFrom: "UPSTREAM" });
    const cy = cytoscape({
      headless: true, styleEnabled: true, style: buildStylesheet(TOKENS_LIGHT),
      elements: [{ data: { id: "dual", w: 40, h: 20, display: "Dual" }, classes: nodeClasses(dual) }],
    });
    try {
      assert.deepEqual(nodeClasses(dual), ["flag-tip", "flag-inherited"]);
      assert.equal(cy.nodes().style("border-style"), "dashed");
      assert.equal(cy.nodes().style("border-width"), "2.6px");
    } finally {
      cy.destroy();
    }
  });

  it("wears the flag tip's border grammar in the proposal yellow", () => {
    const cy = cytoscape({
      headless: true, styleEnabled: true, style: buildStylesheet(TOKENS_LIGHT),
      elements: ["has-proposal", "flag-tip", "has-proposal flag-tip"].map((classes, index) => ({
        data: { id: String(index), w: 40, h: 20, display: "Node" }, classes,
      })),
    });
    try {
      const [proposed, flagged, both] = cy.nodes();
      assert.equal(proposed.style("border-color"), "rgb(160,140,0)");
      assert.equal(proposed.style("border-width"), flagged.style("border-width"));
      assert.notEqual(proposed.style("border-color"), flagged.style("border-color"));
      assert.equal(both.style("border-color"), flagged.style("border-color"), "flag red wins the shared border");
      for (const node of cy.nodes()) node.data({ scaleStrength: 0.65, scaleBackdrop: TOKENS_LIGHT["--canvas"] });
      assert.notEqual(proposed.style("border-color"), "rgb(160,140,0)", "the status colour participates in scale contrast");
      assert.notEqual(proposed.style("border-color"), flagged.style("border-color"), "quiet status colours remain distinct");
      assert.equal(both.style("border-color"), flagged.style("border-color"), "scale contrast preserves flag precedence");
      assert.equal(proposed.style("border-width"), "2.6px", "quieting changes colour without weakening the status grammar");
    } finally {
      cy.destroy();
    }
  });

  it("orders the proposal rule before both flag rules", () => {
    assert.ok(indexOf("node.has-proposal") < indexOf("node.flag-tip"));
    assert.ok(indexOf("node.has-proposal") < indexOf("node.flag-inherited"));
  });

  it("gives a flagged-and-proposed node an overlay wash as its secondary cue", () => {
    for (const selector of ["node.has-proposal.flag-tip", "node.has-proposal.flag-inherited"]) {
      const rule = ruleFor(selector)!;
      assert.ok(rule, `${selector} is styled`);
      assert.equal(rule.style["overlay-color"], TOKENS_LIGHT["--propose"]);
      // The border is left to the flag, and the fill still carries trust.
      assert.equal(rule.style["border-color"], undefined);
      assert.equal(rule.style["background-color"], undefined);
    }
  });

  it("keeps selection and probe outlines separate from the standing proposal wash", () => {
    const interaction = ruleFor("node.halo, node.compare-target, node.wb-hl")!;
    assert.ok(interaction);
    assert.equal(interaction.style["outline-color"], TOKENS_LIGHT["--pin-hi"]);
    assert.equal(interaction.style["overlay-opacity"], undefined);
    assert.equal(interaction.style["border-color"], undefined);
  });
});

describe("the proposal and staleness palette", () => {
  for (const [name, tokens] of [["light", TOKENS_LIGHT], ["dark", TOKENS_DARK]] as const) {
    it(`defines both pairs in the ${name} map`, () => {
      for (const key of ["--propose", "--propose-fill", "--stale", "--stale-fill"]) {
        assert.match(tokens[key] ?? "", /^#[0-9A-Fa-f]{6}$/, `${key} is a hex colour`);
      }
    });

    it(`keeps proposal yellow apart from warm and bad in the ${name} map`, () => {
      assert.notEqual(tokens["--propose"], tokens["--warm"]);
      assert.notEqual(tokens["--propose"], tokens["--bad"]);
      assert.notEqual(tokens["--stale"], tokens["--propose"]);
      assert.notEqual(tokens["--stale"], tokens["--bad"]);
    });
  }

  it("maps --stale onto the hierarchy compiler's stale outline role", () => {
    assert.equal(hierarchyCanvasTokensFor(TOKENS_LIGHT).stageStaleOutline, TOKENS_LIGHT["--stale"]);
    assert.equal(hierarchyCanvasTokensFor(TOKENS_DARK).stageStaleOutline, TOKENS_DARK["--stale"]);
  });
});

// ---- the stale Stage outline ------------------------------------------------

const rect = (x0: number, y0: number, x1: number, y1: number): HierarchyRect => ({ x0, y0, x1, y1 });

function loop(bounds: HierarchyRect): HierarchyOrthogonalLoop {
  return {
    points: [
      { x: bounds.x0, y: bounds.y0 },
      { x: bounds.x1, y: bounds.y0 },
      { x: bounds.x1, y: bounds.y1 },
      { x: bounds.x0, y: bounds.y1 },
    ],
  };
}

function stage(id: string, stale?: boolean): HierarchyCanvasStage {
  const bounds = rect(0, 0, 100, 80);
  return {
    id,
    presentationId: id,
    goalId: "goal",
    title: id,
    state: "open",
    memberLabels: [],
    layer0: 0,
    layer1: 0,
    leafCount: 0,
    surface: { bounds, pieces: [bounds], outlines: [loop(bounds)] },
    headerBounds: rect(0, 0, 100, 24),
    ...(stale === undefined ? {} : { stale }),
  };
}

function goal(id: string): HierarchyPlacedGoal {
  const bounds = rect(-10, -10, 110, 90);
  return {
    id,
    title: id,
    state: "active",
    stageIds: [],
    memberLabels: [],
    layer0: 0,
    layer1: 0,
    leafCount: 0,
    surface: { bounds, pieces: [bounds], outlines: [loop(bounds)] },
    headerBounds: rect(-10, -10, 110, 14),
  };
}

const canvasTokens: HierarchyCanvasTokens = {
  goalFill: "#111111",
  stageFill: "#222222",
  goalOutline: "#333333",
  stageOutline: "#444444",
  goalHeaderFill: "#555555",
  stageHeaderFill: "#666666",
  goalHeaderStroke: "#777777",
  stageHeaderStroke: "#888888",
  goalLabel: "#999999",
  stageLabel: "#AAAAAA",
  stageStaleOutline: "#BBBBBB",
};

function strokeFor(
  commands: ReturnType<typeof compileHierarchyCanvas>,
  surfaceId: string,
): HierarchyCanvasStrokeCommand {
  const stroke = commands.find(
    (command): command is HierarchyCanvasStrokeCommand =>
      command.kind === "stroke" && command.surfaceId === surfaceId,
  );
  assert.ok(stroke, `${surfaceId} emitted an outline stroke`);
  return stroke;
}

describe("the stale Stage outline", () => {
  it("paints a fresh Stage with the ordinary stage ink and no dash", () => {
    const stroke = strokeFor(
      compileHierarchyCanvas({ goals: [goal("g")], stages: [stage("s")] }, canvasTokens),
      "stage:s",
    );
    assert.equal(stroke.strokeStyle, "#444444");
    assert.equal(stroke.lineDash, undefined);
  });

  it("paints a stale Stage with the stale ink and a dash", () => {
    const stroke = strokeFor(
      compileHierarchyCanvas({ goals: [goal("g")], stages: [stage("s", true)] }, canvasTokens),
      "stage:s",
    );
    assert.equal(stroke.strokeStyle, "#BBBBBB");
    assert.deepEqual(stroke.lineDash, [6, 4]);
  });

  it("changes nothing but the ink and the dash", () => {
    const fresh = strokeFor(
      compileHierarchyCanvas({ goals: [goal("g")], stages: [stage("s")] }, canvasTokens),
      "stage:s",
    );
    const stale = strokeFor(
      compileHierarchyCanvas({ goals: [goal("g")], stages: [stage("s", true)] }, canvasTokens),
      "stage:s",
    );
    assert.equal(stale.lineWidth, fresh.lineWidth, "the marker never re-weights the outline");
    assert.equal(stale.pathId, fresh.pathId, "and never moves the surface");
  });

  it("never marks a Goal stale", () => {
    const stroke = strokeFor(
      compileHierarchyCanvas({ goals: [goal("g")], stages: [stage("s", true)] }, canvasTokens),
      "goal:g",
    );
    assert.equal(stroke.strokeStyle, "#333333");
    assert.equal(stroke.lineDash, undefined);
  });

  it("falls back to the stage ink when a theme map predates the stale role", () => {
    const { stageStaleOutline: _drop, ...older } = canvasTokens;
    const stroke = strokeFor(
      compileHierarchyCanvas({ goals: [goal("g")], stages: [stage("s", true)] }, older),
      "stage:s",
    );
    assert.equal(stroke.strokeStyle, "#444444", "the dash alone then carries the cue");
    assert.deepEqual(stroke.lineDash, [6, 4]);
  });

  it("refuses a dash pattern that is not finite and positive", () => {
    assert.throws(
      () =>
        compileHierarchyCanvas({ goals: [], stages: [stage("s", true)] }, canvasTokens, {
          staleOutlineDash: [6, 0],
        }),
      /stale dash/,
    );
  });
});
