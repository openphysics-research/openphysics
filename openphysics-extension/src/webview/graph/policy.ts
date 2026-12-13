/**
 * The interaction policy: cones, lenses, keyboard,
 * strategic zoom, and the derived trust sets — as a pure state machine.
 * `computeView` folds the current state over the scene into per-element
 * styling the adapter applies verbatim; effects tell the shell what to do
 * (focus a node, open the workbench). No DOM, no cytoscape.
 */

import { Scene } from "./scene";
import type { ReaderSubject } from "./workbench";

export type Lens = "structure" | "review" | "flags" | "regions" | "targets" | "tags" | "drafts";
export type ConeDirection = "upstream" | "downstream";
/** Only analytical clusters remain hull-painted. Targets are structural Goal boxes. */
export type BandMode = "none" | "cluster";

export const ZOOM_BAND_CLUSTER = 0.3;

export interface PolicyState {
  lens: Lens;
  /** Selection roots in pick order: click replaces, shift-click toggles,
   *  shift-drag box adds (RTS rules). The cone display is the union over
   *  roots; a single click behaves exactly as the old single pin. */
  selection: string[];
  hovered: string | null;
  hoveredRegion: string | null;
  /** Workbench link hover: exactly one node lit in the graph, no cone walk. */
  wbHighlight: string | null;
  /** Ctrl-click partner: every dependency route selection↔compare lights up. */
  compare: string | null;
  coneDirection: ConeDirection;
  selectedTags: string[];
  zoom: number;
  /** Growth replay in flight: keyboard is inert. */
  replaying: boolean;
  statusline: string | null;
}

export function initialState(): PolicyState {
  return {
    lens: "targets",
    selection: [],
    hovered: null,
    hoveredRegion: null,
    wbHighlight: null,
    compare: null,
    coneDirection: "upstream",
    selectedTags: [],
    zoom: 1,
    replaying: false,
    statusline: null,
  };
}

export type PolicyEvent =
  | { type: "hover-node"; label: string | null }
  | { type: "reader-activated"; subject: ReaderSubject }
  | { type: "click-node"; label: string; shift: boolean; ctrl: boolean }
  | { type: "box-select"; labels: string[] }
  | { type: "select-group"; labels: string[]; shift: boolean; ctrl: boolean }
  | { type: "double-click-node"; label: string }
  | { type: "blank-click"; shift?: boolean; ctrl?: boolean }
  | { type: "hover-region"; id: string | null }
  | { type: "highlight-node"; label: string | null }
  | { type: "click-region"; id: string }
  | { type: "set-lens"; lens: Lens }
  | { type: "toggle-cone-direction" }
  | { type: "set-tags"; tags: string[] }
  | { type: "set-zoom"; zoom: number }
  | { type: "set-replaying"; replaying: boolean }
  | { type: "set-statusline"; message: string | null }
  | { type: "key"; key: string };

export type PolicyEffect =
  | { type: "focus-node"; label: string }
  | { type: "open-workbench"; label: string }
  | { type: "open-region"; id: string }
  | { type: "fit" };

export interface Transition {
  state: PolicyState;
  effects: PolicyEffect[];
}

// ---- derived trust sets (dependency-graph-model semantics) ----

export interface DerivedSets {
  trusted: Set<string>;
  frontier: Set<string>;
  pendingClosure: Set<string>;
  reviewBlockers: Set<string>;
}

export function deriveSets(scene: Scene): DerivedSets {
  const trusted = new Set<string>();
  for (const n of scene.nodes.values()) {
    if ((n.status === "verified" || n.status === "locked") && !n.flagged) trusted.add(n.label);
  }
  const frontier = new Set<string>();
  const pendingClosure = new Set<string>();
  for (const n of scene.nodes.values()) {
    const closed = n.deps.every((d) => trusted.has(d));
    if (n.status === "provisional" && !n.reviewState && !n.flagged && closed) {
      frontier.add(n.label);
    }
    if (n.status === "provisional" && n.reviewState === "local_verified" && !closed) {
      pendingClosure.add(n.label);
    }
  }
  const reviewBlockers = new Set<string>();
  for (const n of scene.nodes.values()) {
    if (
      n.status === "provisional" &&
      !n.reviewState &&
      n.dependents.some((c) => pendingClosure.has(c))
    ) {
      reviewBlockers.add(n.label);
    }
  }
  return { trusted, frontier, pendingClosure, reviewBlockers };
}

// ---- cones and routes ----

/** BFS distances within the cone from `root` walking `direction`. */
export function coneDistances(
  scene: Scene,
  root: string,
  direction: ConeDirection,
): Map<string, number> {
  const out = new Map<string, number>();
  if (!scene.nodes.has(root)) return out;
  out.set(root, 0);
  let ring = [root];
  let depth = 0;
  while (ring.length > 0) {
    depth += 1;
    const next: string[] = [];
    for (const label of ring) {
      const node = scene.nodes.get(label)!;
      const step = direction === "upstream" ? node.deps : node.dependents;
      for (const m of step) {
        if (!out.has(m) && scene.nodes.has(m)) {
          out.set(m, depth);
          next.push(m);
        }
      }
    }
    ring = next;
  }
  return out;
}

/**
 * Union of the roots' cones: per node, the minimum distance to any root — the
 * group display is exactly the union of the single-click displays, each node
 * wearing its brightest tier. Null when no root is in the scene.
 */
export function coneDistancesUnion(
  scene: Scene,
  roots: readonly string[],
  direction: ConeDirection,
): Map<string, number> | null {
  let merged: Map<string, number> | null = null;
  for (const root of roots) {
    if (!scene.nodes.has(root)) continue;
    const cone = coneDistances(scene, root, direction);
    if (merged === null) {
      merged = cone;
      continue;
    }
    for (const [label, d] of cone) {
      const known = merged.get(label);
      if (known === undefined || d < known) merged.set(label, d);
    }
  }
  return merged;
}

export interface RouteResult {
  members: Set<string>;
  count: number;
}

/**
 * The induced path sub-DAG between two nodes: everything on any dependency
 * route, in whichever orientation connects them, with the route count.
 */
export function routesBetween(scene: Scene, a: string, b: string): RouteResult {
  const up = (label: string): string[] => scene.nodes.get(label)?.deps ?? [];
  const reach = (root: string): Map<string, number> => coneDistances(scene, root, "upstream");
  const tryOrient = (from: string, to: string): RouteResult | null => {
    // routes from `from` down to `to` along dependency edges
    const ancestors = reach(from);
    if (!ancestors.has(to)) return null;
    const members = new Set<string>();
    const counts = new Map<string, number>();
    const walk = (label: string): number => {
      if (label === to) {
        members.add(label);
        return 1;
      }
      const known = counts.get(label);
      if (known !== undefined) return known;
      let total = 0;
      for (const d of up(label)) {
        if (ancestors.has(d)) total += walk(d);
      }
      counts.set(label, total);
      if (total > 0) members.add(label);
      return total;
    };
    const count = walk(from);
    return count > 0 ? { members, count } : null;
  };
  return (
    tryOrient(a, b) ??
    tryOrient(b, a) ?? { members: new Set(), count: 0 }
  );
}

// ---- the state machine ----

export function transition(state: PolicyState, event: PolicyEvent, scene: Scene): Transition {
  const effects: PolicyEffect[] = [];
  const next = { ...state };
  switch (event.type) {
    case "reader-activated":
      next.selection = event.subject.kind === "node" && scene.nodes.has(event.subject.id) ? [event.subject.id] : [];
      next.compare = null;
      break;
    case "hover-node":
      next.hovered = event.label;
      break;
    case "hover-region":
      next.hoveredRegion = event.id;
      break;
    case "highlight-node":
      next.wbHighlight = event.label;
      break;
    case "click-node":
      if (
        event.ctrl &&
        state.selection.length > 0 &&
        !(state.selection.length === 1 && state.selection[0] === event.label)
      ) {
        next.compare = event.label;
      } else if (event.shift) {
        // RTS toggle: shift-click adds an unselected node, removes a selected one
        next.selection = state.selection.includes(event.label)
          ? state.selection.filter((l) => l !== event.label)
          : [...state.selection, event.label];
        if (next.selection.length === 0) next.compare = null;
      } else {
        next.selection = [event.label];
        next.compare = null;
        if (!event.ctrl) effects.push({ type: "open-workbench", label: event.label });
      }
      break;
    case "box-select": {
      // shift-drag rubber band: additive union, pick order preserved
      const merged = [...state.selection];
      for (const label of event.labels) {
        if (!merged.includes(label)) merged.push(label);
      }
      next.selection = merged;
      break;
    }
    case "select-group": {
      const labels = [...new Set(event.labels)].filter((label) => scene.nodes.has(label));
      if (event.ctrl) {
        const remove = labels.every((label) => state.selection.includes(label));
        next.selection = remove
          ? state.selection.filter((label) => !labels.includes(label))
          : [...state.selection, ...labels.filter((label) => !state.selection.includes(label))];
      } else if (event.shift) {
        next.selection = [...state.selection, ...labels.filter((label) => !state.selection.includes(label))];
      } else {
        next.selection = labels;
      }
      next.compare = null;
      break;
    }
    case "double-click-node":
      next.selection = [event.label];
      next.compare = null;
      effects.push({ type: "open-workbench", label: event.label });
      break;
    case "blank-click":
      // a modified click that lands on canvas is a missed pick, not a clear
      if (event.shift || event.ctrl) break;
      next.selection = [];
      next.compare = null;
      break;
    case "click-region":
      effects.push({ type: "open-region", id: event.id });
      break;
    case "set-lens":
      next.lens = event.lens;
      break;
    case "toggle-cone-direction":
      next.coneDirection = state.coneDirection === "upstream" ? "downstream" : "upstream";
      break;
    case "set-tags":
      next.selectedTags = [...event.tags];
      break;
    case "set-zoom":
      next.zoom = event.zoom;
      break;
    case "set-replaying":
      next.replaying = event.replaying;
      break;
    case "set-statusline":
      next.statusline = event.message;
      break;
    case "key": {
      if (state.replaying) break; // keys are inert during growth replay
      const sets = deriveSets(scene);
      if (event.key === "0") {
        effects.push({ type: "fit" });
      } else if (event.key === "Escape") {
        if (state.compare) {
          next.compare = null;
        } else {
          next.selection = [];
        }
      } else if (event.key === "n") {
        const frontier = [...sets.frontier].sort();
        if (frontier.length === 0) {
          next.statusline = "frontier dry — nothing awaits review";
        } else {
          // the newest pick anchors the cycle through the sorted list
          const anchor = state.selection[state.selection.length - 1];
          const at = anchor ? frontier.indexOf(anchor) : -1;
          const target = frontier[(at + 1) % frontier.length];
          next.selection = [target];
          effects.push({ type: "focus-node", label: target });
        }
      } else if (event.key === "f") {
        const flagged = [...scene.nodes.values()]
          .filter((n) => n.flagged)
          .sort((p, q) => {
            const tp = p.flagSource === "direct" ? 0 : 1;
            const tq = q.flagSource === "direct" ? 0 : 1;
            return tp !== tq ? tp - tq : p.label < q.label ? -1 : 1;
          })
          .map((n) => n.label);
        if (flagged.length > 0) {
          const anchor = state.selection[state.selection.length - 1];
          const at = anchor ? flagged.indexOf(anchor) : -1;
          const target = flagged[(at + 1) % flagged.length];
          next.selection = [target];
          effects.push({ type: "focus-node", label: target });
        }
      }
      break;
    }
  }
  return { state: next, effects };
}

// ---- the computed view ----

export interface NodeView {
  cone: "pin" | "hover" | null;
  /** bright = root + immediate ring; resting = deeper, tiered. */
  tier: "bright" | "resting" | null;
  /** Resting opacity tier: 0 → 1.0, 1 → 0.88, 2 → 0.74. */
  depth: 0 | 1 | 2;
  dimmed: boolean;
  /** Copy-selection membership, rendered independently of the reader subject. */
  halo: boolean;
  /** Explicit comparison endpoint; route membership also includes intermediates. */
  compared: boolean;
  /** The node under the pointer, independent of dependency-cone membership. */
  hovered: boolean;
  /** Workbench link hover: accent ring on exactly this node. */
  highlighted: boolean;
  route: boolean;
  /** Mid-band label tier membership: active work (provisional or flagged). */
  workface: boolean;
}

export interface EdgeView {
  cone: "pin" | "hover" | null;
  bright: boolean;
  dimmed: boolean;
  route: boolean;
  /** Flags lens: propagation-path tint. */
  tinted: boolean;
}

export interface StyleView {
  /** Active lens, exposed so the renderer can evaluate bands per frame. */
  lens: Lens;
  nodes: Map<string, NodeView>;
  edges: Map<string, EdgeView>;
  /** Rest-of-field opacity while a dependency cone is active. */
  fieldOpacity: number;
  bands: BandMode;
  regionLabelPx: number;
  hoveredRegion: string | null;
  routeCount: number | null;
  statusline: string | null;
}

/** Band taxonomy for a lens at a zoom — pure, cheap enough to run per frame. */
export function bandsForLens(lens: Lens, zoom: number): BandMode {
  if (lens === "regions") return "cluster";
  if (lens !== "structure") return "none";
  if (zoom < ZOOM_BAND_CLUSTER) return "cluster";
  return "none";
}

export function bandsFor(state: PolicyState): BandMode {
  return bandsForLens(state.lens, state.zoom);
}

export interface HullView {
  bands: BandMode;
  /** Hull opacity: 1 inside the band, 0 outside it. */
  strength: number;
}

/** Hull presentation for the remaining analytical cluster regions. */
export function hullViewForLens(lens: Lens, zoom: number): HullView {
  const bands = bandsForLens(lens, zoom);
  if (bands !== "none") return { bands, strength: 1 };
  return { bands: "none", strength: 0 };
}

/** Region label size in world units: ~12 rendered px, capped at 34 world px far out. */
export function regionLabelPx(zoom: number): number {
  return Math.min(34, 12 / zoom);
}

/** Whether any node in the scene is attributed to a target. */
function hasTargetAttribution(scene: Scene): boolean {
  for (const n of scene.nodes.values()) {
    if (n.targetId !== null) return true;
  }
  return false;
}

function lensDimmed(
  scene: Scene,
  state: PolicyState,
  label: string,
  targetAttribution: boolean,
): boolean {
  const n = scene.nodes.get(label)!;
  switch (state.lens) {
    case "structure":
      return false;
    case "review":
      return n.status !== "provisional";
    case "flags":
      return !n.flagged;
    case "regions":
      return n.clusterIds.length === 0;
    case "targets":
      // A lens with nothing to discriminate on discriminates against nothing:
      // an unattributed scene reads as the plain graph, as the tags lens does
      // before a tag is picked. One attributed node makes the lens meaningful.
      if (!targetAttribution) return false;
      return n.targetId === null;
    case "tags":
      if (state.selectedTags.length === 0) return false;
      return !n.tags.some((t) => state.selectedTags.includes(t));
    case "drafts": {
      const tethered = new Set(scene.drafts.flatMap((d) => d.deps));
      return !tethered.has(label);
    }
  }
}

export function computeView(scene: Scene, state: PolicyState): StyleView {
  const targetAttribution = hasTargetAttribution(scene);

  const selected = new Set(state.selection);
  const pinnedCone = coneDistancesUnion(scene, state.selection, state.coneDirection);
  const hoverRoot = state.hovered && !selected.has(state.hovered) ? state.hovered : null;
  const hoverCone = hoverRoot ? coneDistances(scene, hoverRoot, state.coneDirection) : null;
  let route: RouteResult | null = null;
  if (state.compare) {
    // every dependency route between the selection and the compare node: the
    // union of the pair sub-DAGs, counts summed (self-pairs contribute nothing)
    const members = new Set<string>();
    let count = 0;
    for (const root of state.selection) {
      if (root === state.compare) continue;
      const pair = routesBetween(scene, root, state.compare);
      for (const m of pair.members) members.add(m);
      count += pair.count;
    }
    route = { members, count };
  }

  const nodes = new Map<string, NodeView>();
  for (const n of scene.nodes.values()) {
    const pd = pinnedCone?.get(n.label);
    const hd = hoverCone?.get(n.label);
    // the pinned cone owns its members; the hover cone colors the rest
    const cone: NodeView["cone"] = pd !== undefined ? "pin" : hd !== undefined ? "hover" : null;
    const d = pd !== undefined ? pd : hd;
    const tier: NodeView["tier"] = d === undefined ? null : d <= 1 ? "bright" : "resting";
    const depth: NodeView["depth"] =
      d === undefined || d <= 2 ? 0 : d === 3 ? 1 : 2;
    const workface = n.status === "provisional" || n.flagged;
    nodes.set(n.label, {
      cone,
      tier,
      depth,
      dimmed: lensDimmed(scene, state, n.label, targetAttribution),
      halo: selected.has(n.label),
      compared: state.compare === n.label,
      hovered: state.hovered === n.label,
      highlighted: n.label === state.wbHighlight,
      route: route?.members.has(n.label) ?? false,
      workface,
    });
  }

  const edges = new Map<string, EdgeView>();
  for (const e of scene.edges) {
    const key = `${e.child}→${e.dep}`;
    const inPin =
      pinnedCone !== null && pinnedCone.has(e.child) && pinnedCone.has(e.dep);
    const inHover =
      !inPin && hoverCone !== null && hoverCone.has(e.child) && hoverCone.has(e.dep);
    const cone: EdgeView["cone"] = inPin ? "pin" : inHover ? "hover" : null;
    const coneMap = inPin ? pinnedCone : inHover ? hoverCone : null;
    // bright edges join the root to its immediate ring
    const bright =
      coneMap !== null &&
      Math.min(coneMap.get(e.child)!, coneMap.get(e.dep)!) === 0 &&
      Math.max(coneMap.get(e.child)!, coneMap.get(e.dep)!) <= 1;
    const childNode = scene.nodes.get(e.child)!;
    const depNode = scene.nodes.get(e.dep)!;
    edges.set(key, {
      cone,
      bright,
      dimmed:
        lensDimmed(scene, state, e.child, targetAttribution) ||
        lensDimmed(scene, state, e.dep, targetAttribution),
      route: (route?.members.has(e.child) && route?.members.has(e.dep)) ?? false,
      tinted: state.lens === "flags" && childNode.flagged && depNode.flagged,
    });
  }

  const coneActive = pinnedCone !== null || hoverCone !== null;
  return {
    lens: state.lens,
    nodes,
    edges,
    fieldOpacity: coneActive ? 0.22 : 1,
    bands: bandsFor(state),
    regionLabelPx: regionLabelPx(state.zoom),
    hoveredRegion: state.hoveredRegion,
    routeCount: route ? route.count : null,
    statusline: state.statusline,
  };
}
