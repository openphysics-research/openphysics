import { strict as assert } from "node:assert";
import { describe, it } from "node:test";

import { buildScene } from "../webview/graph/scene";
import {
  PolicyState,
  computeView,
  coneDistances,
  deriveSets,
  hullViewForLens,
  initialState,
  regionLabelPx,
  routesBetween,
  transition,
} from "../webview/graph/policy";
import { fixturePayload, loadFixture } from "./graphFixture";

const fixture = loadFixture();
const { scene } = buildScene(fixturePayload(fixture));

const FLAG_TIP = "AP_RESULT_LEMMA_X0_IDENTITY_ESTIMATE_IDENTITY";

function drive(events: Parameters<typeof transition>[1][], from?: PolicyState) {
  let state = from ?? initialState();
  const effects = [];
  for (const event of events) {
    const result = transition(state, event, scene);
    state = result.state;
    effects.push(...result.effects);
  }
  return { state, effects };
}

describe("derived trust sets", () => {
  it("reproduces the scenario's frontier, pending closure, and blockers", () => {
    const sets = deriveSets(scene);
    assert.deepEqual([...sets.frontier].sort(), fixture.scenario.frontier);
    assert.deepEqual([...sets.pendingClosure].sort(), fixture.scenario.pending);
    assert.deepEqual([...sets.reviewBlockers].sort(), fixture.scenario.blockers);
  });

  it("a flag breaks trust even on verified nodes", () => {
    const sets = deriveSets(scene);
    assert.ok(!sets.trusted.has(FLAG_TIP));
    for (const n of scene.nodes.values()) {
      if (n.flagged) assert.ok(!sets.trusted.has(n.label), n.label);
    }
  });
});

describe("cones", () => {
  it("reader activation replaces copy selection without reopening the reader", () => {
    const other = scene.nodes.get(FLAG_TIP)!.deps[0];
    const compared = drive([
      { type: "click-node", label: FLAG_TIP, shift: false, ctrl: false },
      { type: "click-node", label: other, shift: true, ctrl: false },
      { type: "click-node", label: other, shift: false, ctrl: true },
    ]).state;
    const node = drive([{ type: "reader-activated", subject: { kind: "node", id: other } }], compared);
    assert.deepEqual(node.state.selection, [other]);
    assert.equal(node.state.compare, null);
    assert.deepEqual(node.effects, [], "activation must not create another reader open");
    for (const kind of ["stage", "region", "draft"] as const) {
      const opened = drive([{ type: "reader-activated", subject: { kind, id: "container" } }], compared);
      assert.deepEqual(opened.state.selection, [], kind);
      assert.equal(opened.state.compare, null, kind);
      assert.deepEqual(opened.effects, [], kind);
      const view = computeView(scene, opened.state);
      assert.ok([...view.nodes.values()].every((node) => node.cone !== "pin"), kind);
      assert.equal(view.routeCount, null, kind);
    }
  });

  it("double-clicking a node clears an earlier comparison", () => {
    const other = scene.nodes.get(FLAG_TIP)!.deps[0];
    const opened = drive([
      { type: "click-node", label: FLAG_TIP, shift: false, ctrl: false },
      { type: "click-node", label: other, shift: false, ctrl: true },
      { type: "double-click-node", label: other },
    ]);
    assert.deepEqual(opened.state.selection, [other]);
    assert.equal(opened.state.compare, null);
  });

  it("hover peeks a cone; the pinned cone owns shared members", () => {
    // hovering a direct dependency of the pinned root: the pin cone owns it,
    // while the hover comparison cone lights its own deeper members
    const sharedMember = scene.nodes.get(FLAG_TIP)!.deps[0];
    const { state } = drive([
      { type: "click-node", label: FLAG_TIP, shift: false, ctrl: false },
      { type: "hover-node", label: sharedMember },
    ]);
    const view = computeView(scene, state);
    assert.equal(view.nodes.get(FLAG_TIP)!.cone, "pin");
    assert.equal(view.nodes.get(sharedMember)!.cone, "pin");
    assert.equal(view.nodes.get(sharedMember)!.hovered, true, "pointer cue survives pinned-cone ownership");
    assert.deepEqual([...view.nodes].filter(([, node]) => node.hovered).map(([label]) => label), [sharedMember]);
    const pinCone = coneDistances(scene, FLAG_TIP, "upstream");
    const hoverCone = coneDistances(scene, sharedMember, "upstream");
    let hoverCount = 0;
    for (const [label, v] of view.nodes) {
      if (v.cone === "hover") {
        hoverCount += 1;
        assert.ok(hoverCone.has(label) && !pinCone.has(label), label);
      }
    }
    const exclusiveToHover = [...hoverCone.keys()].filter((l) => !pinCone.has(l));
    assert.equal(hoverCount, exclusiveToHover.length);
  });

  it("bright tier is root + immediate ring; deeper cone rests in tiers", () => {
    const { state } = drive([{ type: "click-node", label: FLAG_TIP, shift: false, ctrl: false }]);
    const view = computeView(scene, state);
    const distances = coneDistances(scene, FLAG_TIP, "upstream");
    for (const [label, d] of distances) {
      const v = view.nodes.get(label)!;
      assert.equal(v.tier, d <= 1 ? "bright" : "resting", `${label} at d=${d}`);
      if (d >= 4) assert.equal(v.depth, 2);
    }
    // edges joining the root to its immediate deps are bright
    const tip = scene.nodes.get(FLAG_TIP)!;
    for (const dep of tip.deps) {
      assert.equal(view.edges.get(`${FLAG_TIP}→${dep}`)!.bright, true);
    }
  });

  it("the cone direction toggle flips the walk (blast radius)", () => {
    const upstream = coneDistances(scene, FLAG_TIP, "upstream");
    const downstream = coneDistances(scene, FLAG_TIP, "downstream");
    // downstream from the flag tip = the inherited-flag cone (5 nodes + tip)
    assert.equal(downstream.size, 6);
    for (const label of downstream.keys()) {
      if (label === FLAG_TIP) continue;
      assert.equal(scene.nodes.get(label)!.flagSource, "inherited", label);
    }
    assert.ok(upstream.size > downstream.size);
    const { state } = drive([{ type: "toggle-cone-direction" }]);
    assert.equal(state.coneDirection, "downstream");
  });

  it("blank-canvas click deselects the whole selection and comparison", () => {
    const { state } = drive([
      { type: "click-node", label: FLAG_TIP, shift: false, ctrl: false },
      { type: "blank-click" },
    ]);
    assert.deepEqual(state.selection, []);
    assert.equal(state.compare, null);
  });
});

describe("routes (ctrl-click)", () => {
  it("lights every dependency route between two nodes with the count", () => {
    const from = "AS_RESULT_LEMMA_EXPRESSION_FUNCTION_EXAMPLE";
    const to = "BHNODE_LEMMA_MAP_CASE_INTRODUCTION_CONDITION";
    const result = routesBetween(scene, from, to);
    assert.ok(result.count >= 1);
    assert.ok(result.members.has(from));
    assert.ok(result.members.has(to));
    // every member sits on a path: it reaches `to` and is reachable from `from`
    const fromCone = coneDistances(scene, from, "upstream");
    for (const m of result.members) {
      assert.ok(fromCone.has(m), m);
    }
    const { state } = drive([
      { type: "click-node", label: from, shift: false, ctrl: false },
      { type: "click-node", label: to, shift: false, ctrl: true },
    ]);
    const view = computeView(scene, state);
    assert.equal(view.routeCount, result.count);
    for (const m of result.members) {
      assert.equal(view.nodes.get(m)!.route, true);
    }
  });

  it("with a group selected, routes union over every root↔compare pair", () => {
    const roots = ["AS_RESULT_LEMMA_EXPRESSION_FUNCTION_EXAMPLE", FLAG_TIP];
    const to = "BHNODE_LEMMA_MAP_CASE_INTRODUCTION_CONDITION";
    const { state } = drive([
      { type: "click-node", label: roots[0], shift: false, ctrl: false },
      { type: "click-node", label: roots[1], shift: true, ctrl: false },
      { type: "click-node", label: to, shift: false, ctrl: true },
    ]);
    const view = computeView(scene, state);
    const members = new Set<string>();
    let count = 0;
    for (const root of roots) {
      const pair = routesBetween(scene, root, to);
      for (const m of pair.members) members.add(m);
      count += pair.count;
    }
    assert.ok(count >= 1);
    assert.equal(view.routeCount, count);
    for (const [label, v] of view.nodes) {
      assert.equal(v.route, members.has(label), label);
    }
  });

  it("a compare node inside the selection contributes no self-route", () => {
    const from = "AS_RESULT_LEMMA_EXPRESSION_FUNCTION_EXAMPLE";
    const to = "BHNODE_LEMMA_MAP_CASE_INTRODUCTION_CONDITION";
    const single = drive([
      { type: "click-node", label: from, shift: false, ctrl: false },
      { type: "click-node", label: to, shift: false, ctrl: true },
    ]);
    const grouped = drive([
      { type: "click-node", label: from, shift: false, ctrl: false },
      { type: "click-node", label: to, shift: true, ctrl: false },
      { type: "click-node", label: to, shift: false, ctrl: true },
    ]);
    assert.equal(
      computeView(scene, grouped.state).routeCount,
      computeView(scene, single.state).routeCount,
    );
  });

  it("ctrl-click on the sole selected node re-pins instead of comparing", () => {
    const { state } = drive([
      { type: "click-node", label: FLAG_TIP, shift: false, ctrl: false },
      { type: "click-node", label: FLAG_TIP, shift: false, ctrl: true },
    ]);
    assert.deepEqual(state.selection, [FLAG_TIP]);
    assert.equal(state.compare, null);
  });

  it("ctrl-click with nothing selected pins like a plain click", () => {
    const { state } = drive([{ type: "click-node", label: FLAG_TIP, shift: false, ctrl: true }]);
    assert.deepEqual(state.selection, [FLAG_TIP]);
    assert.equal(state.compare, null);
  });

  it("orientation is symmetric", () => {
    const a = routesBetween(scene, "AS_RESULT_LEMMA_EXPRESSION_FUNCTION_EXAMPLE", FLAG_TIP);
    const b = routesBetween(scene, FLAG_TIP, "AS_RESULT_LEMMA_EXPRESSION_FUNCTION_EXAMPLE");
    assert.equal(a.count, b.count);
    assert.deepEqual([...a.members].sort(), [...b.members].sort());
  });

  it("unrelated nodes yield an empty route", () => {
    const result = routesBetween(
      scene,
      "ADNODE_2024_MAP_CHECK_RELATIONSHIP_LEMMA_LEMMA",
      FLAG_TIP,
    );
    assert.equal(result.count, 0);
    assert.equal(result.members.size, 0);
  });

  it("retains the explicit comparison endpoint independently of hover and route membership", () => {
    const other = "ADNODE_2024_MAP_CHECK_RELATIONSHIP_LEMMA_LEMMA";
    const { state } = drive([
      { type: "click-node", label: FLAG_TIP, shift: false, ctrl: false },
      { type: "click-node", label: other, shift: false, ctrl: true },
      { type: "hover-node", label: null },
    ]);
    const view = computeView(scene, state);
    assert.equal(view.routeCount, 0, "disconnected comparisons still identify their endpoint");
    assert.deepEqual(state.selection, [FLAG_TIP], "comparison preserves the copy selection");
    for (const [label, node] of view.nodes) {
      assert.equal(node.compared, label === other, label);
      assert.equal(node.halo, label === FLAG_TIP, label);
      assert.equal(node.route, false, label);
    }

    const cleared = drive([{ type: "key", key: "Escape" }], state).state;
    assert.deepEqual(cleared.selection, [FLAG_TIP]);
    assert.ok([...computeView(scene, cleared).nodes.values()].every((node) => !node.compared));
  });
});

describe("multi-select (RTS rules)", () => {
  const A = "AS_RESULT_LEMMA_EXPRESSION_FUNCTION_EXAMPLE";
  const B = FLAG_TIP;

  it("shift-click toggles membership; emptying the selection drops compare", () => {
    const grown = drive([
      { type: "click-node", label: A, shift: false, ctrl: false },
      { type: "click-node", label: B, shift: true, ctrl: false },
    ]);
    assert.deepEqual(grown.state.selection, [A, B]);
    const compared = drive(
      [
        {
          type: "click-node",
          label: "BHNODE_LEMMA_MAP_CASE_INTRODUCTION_CONDITION",
          shift: false,
          ctrl: true,
        },
      ],
      grown.state,
    );
    assert.ok(compared.state.compare);
    const shrunk = drive(
      [
        { type: "click-node", label: A, shift: true, ctrl: false },
        { type: "click-node", label: B, shift: true, ctrl: false },
      ],
      compared.state,
    );
    assert.deepEqual(shrunk.state.selection, []);
    assert.equal(shrunk.state.compare, null);
  });

  it("plain click replaces the group with a single pick", () => {
    const { state } = drive([
      { type: "click-node", label: A, shift: false, ctrl: false },
      { type: "click-node", label: B, shift: true, ctrl: false },
      { type: "click-node", label: B, shift: false, ctrl: false },
    ]);
    assert.deepEqual(state.selection, [B]);
  });

  it("a modified click that lands on canvas keeps the selection", () => {
    const { state } = drive([
      { type: "click-node", label: A, shift: false, ctrl: false },
      { type: "click-node", label: B, shift: true, ctrl: false },
      { type: "blank-click", shift: true },
      { type: "blank-click", ctrl: true },
    ]);
    assert.deepEqual(state.selection, [A, B]);
    const cleared = drive([{ type: "blank-click" }], state).state;
    assert.deepEqual(cleared.selection, []);
  });

  it("box-select adds to the selection without duplicating", () => {
    const third = scene.nodes.get(FLAG_TIP)!.deps[0];
    const { state } = drive([
      { type: "click-node", label: A, shift: false, ctrl: false },
      { type: "box-select", labels: [B, A, third] },
    ]);
    assert.deepEqual(state.selection, [A, B, third]);
  });

  it("selects Stage groups with explicit replace, add, and toggle semantics", () => {
    const third = scene.nodes.get(FLAG_TIP)!.deps[0];
    const replaced = drive([
      { type: "click-node", label: A, shift: false, ctrl: false },
      { type: "select-group", labels: [B, third], shift: false, ctrl: false },
    ]).state;
    assert.deepEqual(replaced.selection, [B, third]);

    const added = drive([
      { type: "select-group", labels: [A, B], shift: true, ctrl: false },
    ], replaced).state;
    assert.deepEqual(added.selection, [B, third, A]);

    const removed = drive([
      { type: "select-group", labels: [A, B], shift: false, ctrl: true },
    ], added).state;
    assert.deepEqual(removed.selection, [third]);

    const toggledOn = drive([
      { type: "select-group", labels: [A, B], shift: false, ctrl: true },
    ], removed).state;
    assert.deepEqual(toggledOn.selection, [third, A, B]);
  });

  it("the group view is the union of the single-click displays", () => {
    const { state } = drive([
      { type: "click-node", label: A, shift: false, ctrl: false },
      { type: "click-node", label: B, shift: true, ctrl: false },
    ]);
    const view = computeView(scene, state);
    const coneA = coneDistances(scene, A, "upstream");
    const coneB = coneDistances(scene, B, "upstream");
    for (const [label, v] of view.nodes) {
      const da = coneA.get(label);
      const db = coneB.get(label);
      const d = da === undefined ? db : db === undefined ? da : Math.min(da, db);
      assert.equal(v.cone, d === undefined ? null : "pin", label);
      if (d !== undefined) {
        // each node wears its brightest tier across the group
        assert.equal(v.tier, d <= 1 ? "bright" : "resting", label);
      }
    }
    // union edges: lit exactly when some root's own cone holds both endpoints
    for (const e of scene.edges) {
      const inUnion =
        (coneA.has(e.child) && coneA.has(e.dep)) || (coneB.has(e.child) && coneB.has(e.dep));
      assert.equal(view.edges.get(`${e.child}→${e.dep}`)!.cone === "pin", inUnion);
    }
  });

  it("selection roots wear the halo", () => {
    const picked = drive([
      { type: "click-node", label: A, shift: false, ctrl: false },
      { type: "click-node", label: B, shift: true, ctrl: false },
    ]);
    const view = computeView(scene, picked.state);
    for (const [label, v] of view.nodes) {
      assert.equal(v.halo, label === A || label === B, label);
    }

  });

  it("hovering a selected root peeks no comparison cone", () => {
    const { state } = drive([
      { type: "click-node", label: A, shift: false, ctrl: false },
      { type: "click-node", label: B, shift: true, ctrl: false },
      { type: "hover-node", label: B },
    ]);
    const view = computeView(scene, state);
    for (const v of view.nodes.values()) assert.notEqual(v.cone, "hover");
  });
});

describe("lenses (restyle, never remove)", () => {
  it("every lens keeps every node present", () => {
    for (const lens of ["structure", "review", "flags", "regions", "targets", "tags", "drafts"] as const) {
      const view = computeView(scene, { ...initialState(), lens });
      assert.equal(view.nodes.size, scene.nodes.size, lens);
    }
  });

  it("review keeps the provisional workface lit", () => {
    const view = computeView(scene, { ...initialState(), lens: "review" });
    for (const n of scene.nodes.values()) {
      assert.equal(view.nodes.get(n.label)!.dimmed, n.status !== "provisional", n.label);
    }
  });

  it("flags keeps the flagged sub-DAG lit and tints the propagation path", () => {
    const view = computeView(scene, { ...initialState(), lens: "flags" });
    for (const n of scene.nodes.values()) {
      assert.equal(view.nodes.get(n.label)!.dimmed, !n.flagged);
    }
    let tinted = 0;
    for (const e of scene.edges) {
      const v = view.edges.get(`${e.child}→${e.dep}`)!;
      const both = scene.nodes.get(e.child)!.flagged && scene.nodes.get(e.dep)!.flagged;
      assert.equal(v.tinted, both);
      if (v.tinted) tinted += 1;
    }
    assert.ok(tinted > 0);
  });

  it("targets fades unattributed nodes; tags is a union filter", () => {
    const targetView = computeView(scene, { ...initialState(), lens: "targets" });
    for (const n of scene.nodes.values()) {
      assert.equal(targetView.nodes.get(n.label)!.dimmed, n.targetId === null);
    }
    const noTags = computeView(scene, { ...initialState(), lens: "tags" });
    for (const v of noTags.nodes.values()) assert.equal(v.dimmed, false);
    const litOnly = computeView(scene, {
      ...initialState(),
      lens: "tags",
      selectedTags: ["literature"],
    });
    for (const n of scene.nodes.values()) {
      assert.equal(litOnly.nodes.get(n.label)!.dimmed, !n.tags.includes("literature"));
    }
  });

  it("targets dims nothing until some node is attributed", () => {
    // The graph opens on this lens, so a project with no goals yet must open
    // as the plain graph — the way tags reads before a tag is picked.
    assert.equal(initialState().lens, "targets");
    const bare = fixturePayload(fixture);
    const untargeted = buildScene({
      ...bare,
      nodes: bare.nodes.map((n) => ({ ...n, target_id: null })),
      targets: [],
      hierarchy: {
        ...bare.hierarchy,
        goals: [],
        node_homes: bare.hierarchy.node_homes.map((h) => ({ ...h, target_id: null })),
      },
    }).scene;
    for (const n of untargeted.nodes.values()) assert.equal(n.targetId, null, n.label);
    const opened = computeView(untargeted, initialState());
    for (const [label, v] of opened.nodes) assert.equal(v.dimmed, false, label);
    for (const [key, v] of opened.edges) assert.equal(v.dimmed, false, key);

    // One attributed goal is enough for the lens to discriminate again.
    const some = fixturePayload(fixture);
    const dropped = some.hierarchy.node_homes.find((h) => h.target_id !== null)!.target_id;
    const orphans = new Set(
      some.hierarchy.node_homes.filter((h) => h.target_id === dropped).map((h) => h.label),
    );
    const partial = buildScene({
      ...some,
      nodes: some.nodes.map((n) => (orphans.has(n.label) ? { ...n, target_id: null } : n)),
      targets: some.targets.filter((t) => t.id !== dropped),
      hierarchy: {
        ...some.hierarchy,
        goals: some.hierarchy.goals.filter((g) => g.id !== dropped),
        node_homes: some.hierarchy.node_homes.map((h) =>
          orphans.has(h.label) ? { ...h, target_id: null } : h,
        ),
      },
    }).scene;
    const view = computeView(partial, initialState());
    let unattributed = 0;
    for (const n of partial.nodes.values()) {
      assert.equal(view.nodes.get(n.label)!.dimmed, n.targetId === null, n.label);
      if (n.targetId === null) unattributed += 1;
    }
    assert.ok(unattributed > 0 && unattributed < partial.nodes.size);
  });

  it("drafts dims all but prenode dependency nodes", () => {
    const payload = fixturePayload(fixture);
    payload.nodes.push({
      label: "draft:TETHERED",
      status: "prenode",
      draft_handle: "draft:TETHERED",
      draft_resolution_state: "open",
      dependencies: [FLAG_TIP],
    });
    const tethered = buildScene(payload).scene;
    const view = computeView(tethered, { ...initialState(), lens: "drafts" });
    for (const n of tethered.nodes.values()) {
      assert.equal(view.nodes.get(n.label)!.dimmed, n.label !== FLAG_TIP, n.label);
    }
  });
});

describe("strategic zoom", () => {
  it("structure surfaces only analytical clusters below 0.30", () => {
    assert.equal(computeView(scene, { ...initialState(), lens: "structure", zoom: 1 }).bands, "none");
    assert.equal(computeView(scene, { ...initialState(), lens: "structure", zoom: 0.5 }).bands, "none");
    assert.equal(computeView(scene, { ...initialState(), lens: "structure", zoom: 0.2 }).bands, "cluster");
  });

  it("an explicitly chosen lens never swaps taxonomy on zoom", () => {
    for (const zoom of [1, 0.5, 0.1]) {
      assert.equal(
        computeView(scene, { ...initialState(), lens: "targets", zoom }).bands,
        "none",
      );
      assert.equal(
        computeView(scene, { ...initialState(), lens: "regions", zoom }).bands,
        "cluster",
      );
      assert.equal(computeView(scene, { ...initialState(), lens: "review", zoom }).bands, "none");
    }
  });

  it("marks provisional and flagged nodes as active work", () => {
    const view = computeView(scene, initialState());
    for (const n of scene.nodes.values()) {
      assert.equal(
        view.nodes.get(n.label)!.workface,
        n.status === "provisional" || n.flagged,
        n.label,
      );
    }
  });

  it("never emits target hulls now that Goals own target geometry", () => {
    assert.deepEqual(hullViewForLens("structure", 0.4), { bands: "none", strength: 0 });
    assert.deepEqual(hullViewForLens("structure", 0.2), { bands: "cluster", strength: 1 });
    assert.deepEqual(hullViewForLens("review", 1.2), { bands: "none", strength: 0 });
    assert.deepEqual(hullViewForLens("targets", 1.2), { bands: "none", strength: 0 });
  });

  it("region labels counter-scale to ~12 rendered px under a 34 world-px cap", () => {
    assert.equal(regionLabelPx(1), 12);
    assert.equal(regionLabelPx(0.5), 24);
    assert.equal(regionLabelPx(0.1), 34);
    // past k = 1 the world size keeps shrinking so ghost labels hold ~12 px
    assert.equal(regionLabelPx(2), 6);
  });
});

describe("workbench link highlight", () => {
  it("lights exactly the hovered link's node — no cone walk rides along", () => {
    const dep = scene.nodes.get(FLAG_TIP)!.deps[0];
    const { state } = drive([
      { type: "click-node", label: FLAG_TIP, shift: false, ctrl: false },
      { type: "highlight-node", label: dep },
    ]);
    const view = computeView(scene, state);
    for (const [label, v] of view.nodes) {
      assert.equal(v.highlighted, label === dep, label);
      assert.notEqual(v.cone, "hover", label);
    }
    const cleared = drive([{ type: "highlight-node", label: null }], state).state;
    for (const v of computeView(scene, cleared).nodes.values()) {
      assert.equal(v.highlighted, false);
    }
  });
});

describe("keyboard", () => {
  it("n cycles the frontier; f cycles flags tips-first; 0 fits; keys are replay-inert", () => {
    const frontier = [...deriveSets(scene).frontier].sort();
    const first = drive([{ type: "key", key: "n" }]);
    assert.deepEqual(first.state.selection, [frontier[0]]);
    assert.deepEqual(first.effects, [{ type: "focus-node", label: frontier[0] }]);

    const flagged = drive([{ type: "key", key: "f" }]);
    assert.deepEqual(flagged.state.selection, [FLAG_TIP], "direct tip cycles before inherited");

    const fit = drive([{ type: "key", key: "0" }]);
    assert.deepEqual(fit.effects, [{ type: "fit" }]);

    const inert = drive([
      { type: "set-replaying", replaying: true },
      { type: "key", key: "n" },
      { type: "key", key: "0" },
    ]);
    assert.deepEqual(inert.state.selection, []);
    assert.equal(inert.effects.length, 0);
  });

  it("Escape clears comparison, then the selection", () => {
    const { state } = drive([
      { type: "click-node", label: FLAG_TIP, shift: false, ctrl: false },
      {
        type: "click-node",
        label: "BHNODE_LEMMA_MAP_CASE_INTRODUCTION_CONDITION",
        shift: false,
        ctrl: true,
      },
    ]);
    const s1 = transition(state, { type: "key", key: "Escape" }, scene).state;
    assert.equal(s1.compare, null);
    assert.deepEqual(s1.selection, [FLAG_TIP]);
    const s2 = transition(s1, { type: "key", key: "Escape" }, scene).state;
    assert.deepEqual(s2.selection, []);
  });
});

describe("statusline", () => {
  it("survives lens restyles and zoom changes until explicitly replaced", () => {
    const { state } = drive([
      { type: "set-statusline", message: "cleared flag — reopened 5 nodes" },
      { type: "set-lens", lens: "flags" },
      { type: "set-zoom", zoom: 0.4 },
    ]);
    const view = computeView(scene, state);
    assert.equal(view.statusline, "cleared flag — reopened 5 nodes");
  });

  it("reports a dry frontier when n has nothing to visit", () => {
    const payload = fixturePayload(fixture);
    for (const n of payload.nodes) {
      if (n.status === "provisional" && n.review_state === "unreviewed") {
        n.review_state = "local_verified";
      }
    }
    const dry = buildScene(payload).scene;
    const result = transition(initialState(), { type: "key", key: "n" }, dry);
    assert.ok(result.state.statusline?.includes("frontier dry"));
    assert.equal(result.effects.length, 0);
  });

  it("plain click reads, while selection modifiers leave the reader alone", () => {
    const clicked = drive([{ type: "click-node", label: FLAG_TIP, shift: false, ctrl: false }]);
    assert.deepEqual(clicked.effects, [{ type: "open-workbench", label: FLAG_TIP }]);
    for (const modifier of [{ shift: true, ctrl: false }, { shift: false, ctrl: true }]) {
      const result = drive([{ type: "click-node", label: FLAG_TIP, ...modifier }], clicked.state);
      assert.deepEqual(result.effects, []);
    }
    const cleared = drive([{ type: "blank-click" }], clicked.state);
    assert.deepEqual(cleared.state.selection, []);
    assert.deepEqual(cleared.effects, [], "clearing copy selection must not close the reader");
  });

  it("double-click pins and opens the workbench", () => {
    const { state, effects } = drive([{ type: "double-click-node", label: FLAG_TIP }]);
    assert.deepEqual(state.selection, [FLAG_TIP]);
    assert.deepEqual(effects, [{ type: "open-workbench", label: FLAG_TIP }]);
  });
});
