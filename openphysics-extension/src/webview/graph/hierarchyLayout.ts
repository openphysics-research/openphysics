/**
 * Pure address-space hierarchy placement for the live graph.
 *
 * This is the production extraction of the placement/structure portion of the
 * structure-next district fold. It owns every position-affecting operation and
 * returns renderer-neutral node, Stage, and Goal geometry plus semantic state.
 */

import { LANE_PITCH, ROWPITCH, geomOf } from "./fold";
import { edgeKey, RoutingScene, solveAirGaps } from "./routing";
import { tryNormalizeHierarchyFoldState } from "./hierarchyState";
import {
  HierarchyColumnStateV2,
  HierarchyFoldStateV2,
  HierarchyFrameStateV2,
  HierarchyLayoutDiagnostics,
  HierarchyLayoutInput,
  HierarchyLayoutPolicyV1,
  HierarchyLayoutResult,
  HierarchyOrthogonalLoop,
  HierarchyPlacedGoal,
  HierarchyPlacedNode,
  HierarchyPlacedStage,
  HierarchyRect,
  HierarchySurface,
  HierarchyTenantStateV2,
} from "./hierarchyTypes";

export const DEFAULT_HIERARCHY_LAYOUT_POLICY: HierarchyLayoutPolicyV1 = {
  version: 1,
  stageShape: "boxy",
  stageCollision: "clean",
  stageMembers: "cards",
  routingSpacing: 52,
};

const GUTTER = 110;
const GAP_IN = 26;
const NONE_GOAL = "__untargeted__";
const W_MIN = Math.round(1.3 * LANE_PITCH);
const W_MAX = 5 * LANE_PITCH;
const HEADROOM = 1.6;
const STACK_CLEAR = 2;
const DORMANT_MS = 60 * 60 * 1000;
const FRAME_PAD = 10;
const STAGE_X_PAD = 7;
const STAGE_TERMINAL_BAY = 20;
const STAGE_HEADER_HEIGHT = 26;
const STAGE_HEADER_OVERLAY_HEIGHT = 32;
const GOAL_HEADER_HEIGHT = 46;
const VIEW_X_PAD = 40;
const GOAL_VIEW_HALO = 72;
/** Model-space tolerance used only to classify coincident/touching edges. */
const GEOMETRY_EPSILON = 1e-7;

interface Batch {
  kind: "stage" | "loose";
  /** Scene-local display identity retained for gallery parity. */
  key: string;
  /** Stable semantic identity used by persisted V2 reconciliation. */
  persistenceKey: string;
  goal: string;
  createdAt: string;
  labels: string[];
}

interface Tenant {
  goal: string;
  horizontalOffset: number;
  layer0: number;
  layer1: number;
  foundedAtMs: number;
  lastActiveAtMs: number;
}

interface Column {
  id: number;
  tenants: Tenant[];
  width: number;
  x0: number;
}

interface Frame {
  key: string;
  persistenceKey: string;
  goal: string;
  x0: number;
  width: number;
  layer0: number;
  layer1: number;
  foundedAtMs: number;
}

interface StageCell {
  frame: Frame;
  members: string[];
  goal: string;
  layer0: number;
  layer1: number;
  desiredX0: number;
  x0: number;
  x1: number;
  width: number;
}

interface UnshiftedStage {
  frame: Frame;
  members: string[];
  layer0: number;
  layer1: number;
  leafCount: number;
  surface: HierarchySurface;
}

interface UnshiftedGoal {
  id: string;
  members: string[];
  stageIds: string[];
  layer0: number;
  layer1: number;
  leafCount: number;
  surface: HierarchySurface;
  contentY0: number;
}

/** The horizontal air a Goal surface owns outside its own content. */
const goalSidePad = (policy: HierarchyLayoutPolicyV1): number => Math.max(36, policy.routingSpacing + 8);
/** The clearance two neighbouring Goals keep between their contents. */
const goalGapOf = (policy: HierarchyLayoutPolicyV1): number => 2 * goalSidePad(policy) + 38;

const compareText = (a: string, b: string): number => (a < b ? -1 : a > b ? 1 : 0);
function pushMapValue<K, V>(map: Map<K, V[]>, key: K, value: V): void {
  const values = map.get(key);
  if (values) values.push(value);
  else map.set(key, [value]);
}
const finiteTime = (value: string): number => {
  const time = Date.parse(value);
  return Number.isFinite(time) ? time : 0;
};

function samePolicy(a: HierarchyLayoutPolicyV1, b: HierarchyLayoutPolicyV1): boolean {
  return a.version === b.version &&
    a.stageShape === b.stageShape &&
    a.stageCollision === b.stageCollision &&
    a.stageMembers === b.stageMembers &&
    a.routingSpacing === b.routingSpacing;
}

function stableHash(value: unknown): string {
  const text = JSON.stringify(value);
  let h1 = 0x811c9dc5;
  let h2 = 0x9e3779b9;
  for (let index = 0; index < text.length; index++) {
    const code = text.charCodeAt(index);
    h1 = Math.imul(h1 ^ code, 0x01000193) >>> 0;
    h2 = Math.imul(h2 ^ code, 0x85ebca6b) >>> 0;
  }
  return `${h1.toString(16).padStart(8, "0")}${h2.toString(16).padStart(8, "0")}`;
}

function placementSourceIdentity(input: HierarchyLayoutInput): string {
  const canonical = {
    nodes: [...input.nodes].sort((a, b) => compareText(a.label, b.label)).map((node) => ({
      label: node.label,
      createdAt: node.createdAt,
      dependencies: [...node.dependencies].sort(compareText),
      literature: node.literature,
      goalId: node.goalId,
      originStageHandle: node.originStageHandle,
    })),
    stages: [...input.stages].sort((a, b) => compareText(a.handle, b.handle)).map((stage) => ({
      handle: stage.handle,
      goalId: stage.goalId,
      memberLabels: [...stage.memberLabels].sort(compareText),
    })),
  };
  return `hierarchy-layout-source-v1:${stableHash(canonical)}`;
}

/** A Stage title is its handle, as written; see `scene.ts`. */
const stageTitle = (handle: string): string => handle.replace(/^draft:/i, "");

function boundsOf(rects: readonly HierarchyRect[]): HierarchyRect {
  if (rects.length === 0) throw new Error("Cannot derive bounds of an empty rectangle union");
  return {
    x0: Math.min(...rects.map((rect) => rect.x0)),
    y0: Math.min(...rects.map((rect) => rect.y0)),
    x1: Math.max(...rects.map((rect) => rect.x1)),
    y1: Math.max(...rects.map((rect) => rect.y1)),
  };
}

/** Trace exact exposed contours of an axis-aligned rectangle union. */
export function traceHierarchyRectUnion(rects: readonly HierarchyRect[]): HierarchyOrthogonalLoop[] {
  if (rects.length === 0) return [];
  const xs = [...new Set(rects.flatMap((rect) => [rect.x0, rect.x1]))].sort((a, b) => a - b);
  const ys = [...new Set(rects.flatMap((rect) => [rect.y0, rect.y1]))].sort((a, b) => a - b);
  const occupied = Array.from({ length: Math.max(0, xs.length - 1) }, () =>
    Array(Math.max(0, ys.length - 1)).fill(false) as boolean[],
  );
  for (let ix = 0; ix + 1 < xs.length; ix++) {
    for (let iy = 0; iy + 1 < ys.length; iy++) {
      const cx = (xs[ix] + xs[ix + 1]) / 2;
      const cy = (ys[iy] + ys[iy + 1]) / 2;
      occupied[ix][iy] = rects.some(
        (rect) => cx > rect.x0 && cx < rect.x1 && cy > rect.y0 && cy < rect.y1,
      );
    }
  }
  type Point = readonly [number, number];
  const edges: Array<readonly [Point, Point]> = [];
  const on = (ix: number, iy: number): boolean =>
    ix >= 0 && iy >= 0 && ix < occupied.length && iy < (occupied[0]?.length ?? 0) && occupied[ix][iy];
  for (let ix = 0; ix < occupied.length; ix++) {
    for (let iy = 0; iy < occupied[ix].length; iy++) {
      if (!occupied[ix][iy]) continue;
      const x0 = xs[ix], x1 = xs[ix + 1], y0 = ys[iy], y1 = ys[iy + 1];
      if (!on(ix, iy - 1)) edges.push([[x0, y0], [x1, y0]]);
      if (!on(ix + 1, iy)) edges.push([[x1, y0], [x1, y1]]);
      if (!on(ix, iy + 1)) edges.push([[x1, y1], [x0, y1]]);
      if (!on(ix - 1, iy)) edges.push([[x0, y1], [x0, y0]]);
    }
  }
  const key = (point: Point): string => `${point[0]}\u0000${point[1]}`;
  const outgoing = new Map<string, Array<{ point: Point; edge: number }>>();
  edges.forEach(([a, b], edge) => {
    pushMapValue(outgoing, key(a), { point: b, edge });
  });
  for (const entries of outgoing.values()) {
    entries.sort((a, b) => a.point[0] - b.point[0] || a.point[1] - b.point[1] || a.edge - b.edge);
  }
  const unused = new Set(edges.map((_, index) => index));
  const loops: HierarchyOrthogonalLoop[] = [];
  while (unused.size > 0) {
    const first = Math.min(...unused);
    const start = edges[first][0];
    let at = start;
    const points: Point[] = [start];
    for (let guard = 0; guard <= edges.length + 2; guard++) {
      const next = (outgoing.get(key(at)) ?? []).find((entry) => unused.has(entry.edge));
      if (!next) break;
      unused.delete(next.edge);
      at = next.point;
      if (key(at) === key(start)) break;
      points.push(at);
    }
    if (points.length < 3 || key(at) !== key(start)) {
      throw new Error("Rectangle-union contour is not closed");
    }
    const compact: Point[] = [];
    for (const point of points) {
      compact.push(point);
      while (compact.length >= 3) {
        const a = compact[compact.length - 3];
        const b = compact[compact.length - 2];
        const c = compact[compact.length - 1];
        if ((a[0] === b[0] && b[0] === c[0]) || (a[1] === b[1] && b[1] === c[1])) {
          compact.splice(compact.length - 2, 1);
        } else {
          break;
        }
      }
    }
    loops.push({ points: compact.map(([x, y]) => ({ x, y })) });
  }
  return loops.sort((a, b) =>
    a.points[0].x - b.points[0].x || a.points[0].y - b.points[0].y || a.points.length - b.points.length,
  );
}

function surfaceOf(pieces: HierarchyRect[]): HierarchySurface {
  return { bounds: boundsOf(pieces), pieces, outlines: traceHierarchyRectUnion(pieces) };
}

function shiftedRect(rect: HierarchyRect, dx: number): HierarchyRect {
  return { x0: rect.x0 + dx, y0: rect.y0, x1: rect.x1 + dx, y1: rect.y1 };
}

function shiftedSurface(surface: HierarchySurface, dx: number): HierarchySurface {
  const pieces = surface.pieces.map((piece) => shiftedRect(piece, dx));
  return surfaceOf(pieces);
}

function batchesFor(input: HierarchyLayoutInput): Batch[] {
  const nodes = new Map(input.nodes.map((node) => [node.label, node]));
  const stageOf = new Map<string, string>();
  const batches: Batch[] = [];
  for (const stage of [...input.stages].sort((a, b) => compareText(a.handle, b.handle))) {
    const labels = [...stage.memberLabels].sort(compareText);
    if (new Set(labels).size !== labels.length) throw new Error(`Stage ${stage.handle} has duplicate members`);
    for (const label of labels) {
      if (!nodes.has(label)) throw new Error(`Stage ${stage.handle} refers to missing node ${label}`);
    }
    if (labels.length === 0) continue;
    for (const label of labels) {
      if (stageOf.has(label)) throw new Error(`Node ${label} belongs to multiple canonical Stages`);
      if (nodes.get(label)!.originStageHandle !== stage.handle) {
        throw new Error(`Node ${label} does not name ${stage.handle} as its canonical Stage`);
      }
      stageOf.set(label, stage.handle);
    }
    const createdAt = labels.map((label) => nodes.get(label)!.createdAt).sort(compareText)[0];
    const goals = new Set(labels.map((label) => nodes.get(label)!.goalId ?? NONE_GOAL));
    if (goals.size !== 1) throw new Error(`Stage ${stage.handle} spans multiple Goals`);
    const goal = [...goals][0];
    if ((stage.goalId ?? NONE_GOAL) !== goal) {
      throw new Error(`Stage ${stage.handle} does not share its members' canonical Goal`);
    }
    batches.push({ kind: "stage", key: stage.handle, persistenceKey: stage.handle, goal, createdAt, labels });
  }
  for (const node of input.nodes) {
    if (node.originStageHandle !== null && stageOf.get(node.label) !== node.originStageHandle) {
      throw new Error(`Node ${node.label} has no canonical product in ${node.originStageHandle}`);
    }
  }
  const loose = input.nodes
    .filter((node) => !stageOf.has(node.label))
    .sort((a, b) => compareText(a.createdAt, b.createdAt) || compareText(a.label, b.label));
  const looseBatches: Batch[] = [];
  for (const node of loose) {
    const goal = node.goalId ?? NONE_GOAL;
    const time = finiteTime(node.createdAt);
    const previous = [...looseBatches].reverse().find(
      (batch) => batch.goal === goal && Math.abs(time - finiteTime(batch.createdAt)) < 60_000,
    );
    if (previous) {
      previous.labels.push(node.label);
      previous.labels.sort(compareText);
    } else {
      const key = `loose:${looseBatches.length + 1}`;
      looseBatches.push({
        kind: "loose",
        key,
        // Ordinal loose keys are presentation identities. Basing persistence
        // on the preceding batch count caused an insertion near the beginning
        // of history to invalidate every later frame. The original member is
        // a stable anchor for this already-defined temporal batch.
        persistenceKey: `loose:v1:${stableHash([goal, node.createdAt, node.label])}`,
        goal,
        createdAt: node.createdAt,
        labels: [node.label],
      });
    }
  }
  return [...batches, ...looseBatches].sort(
    (a, b) => compareText(a.createdAt, b.createdAt) || compareText(a.key, b.key),
  );
}

class AddressSpaceFold {
  readonly byLabel;
  readonly geometryByLabel;
  readonly batches;
  readonly batchByPersistenceKey;
  readonly stageByKey;
  readonly goalById;
  readonly litPure = new Map<string, boolean>();
  readonly columns: Column[] = [];
  readonly westColumnIds = new Set<number>();
  readonly anchorColumnById = new Map<number, number>();
  readonly framesByGoal = new Map<string, Frame[]>();
  readonly frameMembers = new Map<string, string[]>();
  readonly frameOf = new Map<string, Frame>();
  readonly homeOf = new Map<string, Column>();
  readonly tenantOf = new Map<string, Tenant>();
  readonly offsetOf = new Map<string, number>();
  readonly goalOf = new Map<string, string>();
  readonly present = new Set<string>();
  readonly processedBatchKeys = new Set<string>();
  readonly insertedGoalIds = new Set<string>();
  layers = new Map<string, number>();
  xs = new Map<string, number>();
  tension = new Map<string, readonly [number, number]>();
  nextColumnId = 0;
  frameBumps = 0;
  tenantBumps = 0;
  pinBumps = 0;
  insertedBatchCount = 0;
  private readonly insertedFrameKeys = new Set<string>();
  coldReplay = true;
  stateRevision = 0;
  restoredExactSource = false;
  restoredWithRemovals = false;
  readonly sourceIdentity: string;
  verticalOrigin: number | null = null;
  horizontalOrigin: number | null = null;

  constructor(
    readonly input: HierarchyLayoutInput,
    readonly policy: HierarchyLayoutPolicyV1,
  ) {
    this.sourceIdentity = placementSourceIdentity(input);
    this.byLabel = new Map(input.nodes.map((node) => [node.label, node]));
    this.geometryByLabel = new Map(input.nodes.map((node) => [node.label, geomOf(node.label)]));
    if (this.byLabel.size !== input.nodes.length) throw new Error("Hierarchy layout input has duplicate node labels");
    this.batches = batchesFor(input);
    this.batchByPersistenceKey = new Map(this.batches.map((batch) => [batch.persistenceKey, batch]));
    if (this.batchByPersistenceKey.size !== this.batches.length) {
      throw new Error("Hierarchy layout input has duplicate semantic batch identities");
    }
    this.stageByKey = new Map(input.stages.map((stage) => [stage.handle, stage]));
    this.goalById = new Map(input.goals.map((goal) => [goal.id, goal]));
    for (const node of input.nodes) this.computeLitPure(node.label, new Set());
  }

  geometry(label: string) {
    return this.geometryByLabel.get(label)!;
  }

  private computeLitPure(label: string, walking: Set<string>): boolean {
    const known = this.litPure.get(label);
    if (known !== undefined) return known;
    const node = this.byLabel.get(label);
    if (!node || walking.has(label)) return false;
    walking.add(label);
    const value = node.literature && node.dependencies.every(
      (dependency) => !this.byLabel.has(dependency) || this.computeLitPure(dependency, walking),
    );
    walking.delete(label);
    this.litPure.set(label, value);
    return value;
  }

  private closedGoal(goal: string): boolean {
    const state = this.goalById.get(goal)?.state ?? "";
    return state === "completed" || state === "abandoned" || state === "archived";
  }

  tryRestore(state: HierarchyFoldStateV2 | null | undefined): boolean {
    if (!state || state.version !== 2 || !samePolicy(state.policy, this.policy)) return false;
    const parsed = tryNormalizeHierarchyFoldState(state);
    if (!parsed.ok) return false;
      const savedState = parsed.state;
      // An empty snapshot has no established address space. Treat the first
      // node as a cold placement so the serialized zero origins cannot become
      // accidental world-space anchors.
      if (savedState.frames.length === 0 && this.byLabel.size > 0) return false;
      this.restoredExactSource = savedState.sourceHierarchyIdentity === this.sourceIdentity;
    try {
      const columnById = new Map<number, Column>();
      for (const saved of savedState.columns) {
        if (columnById.has(saved.id) || !Number.isFinite(saved.width) || saved.width <= 0) throw new Error("invalid column");
        const column: Column = {
          id: saved.id,
          width: saved.width,
          x0: 0,
          tenants: saved.tenants.map((tenant) => ({
            goal: tenant.goalId,
            horizontalOffset: tenant.horizontalOffset,
            layer0: tenant.layer0,
            layer1: tenant.layer1,
            foundedAtMs: tenant.foundedAtMs,
            lastActiveAtMs: tenant.lastActiveAtMs,
          })),
        };
        columnById.set(column.id, column);
        this.columns.push(column);
        for (const tenant of column.tenants) {
          if (this.homeOf.has(tenant.goal)) throw new Error("duplicate tenant");
          this.homeOf.set(tenant.goal, column);
          this.tenantOf.set(tenant.goal, tenant);
        }
      }
      for (const id of savedState.westColumnIds) {
        if (!columnById.has(id)) throw new Error("unknown west column");
        this.westColumnIds.add(id);
      }
      for (const [idText, anchorId] of Object.entries(savedState.anchorColumnById)) {
        const id = Number(idText);
        if (!columnById.has(id) || !columnById.has(anchorId)) throw new Error("unknown anchor column");
        this.anchorColumnById.set(id, anchorId);
      }
      const declaredProcessed = new Set(savedState.processedBatchKeys);
      const restoredProcessed = new Set<string>();
      for (const saved of savedState.frames) {
        if (saved.memberLabels.some((label) => !this.byLabel.has(label))) this.restoredWithRemovals = true;
        let batch = this.batchByPersistenceKey.get(saved.key);
        if (!declaredProcessed.has(saved.key)) throw new Error("restored frame is not marked processed");
        // Loose batches can lose their original anchor member, and early V2
        // states used ordinal `loose:N` keys. Reconcile either form by exact
        // surviving membership, never by an unstable presentation ordinal.
        if (!batch && saved.key.startsWith("loose:")) {
          const survivingMembers = saved.memberLabels.filter((label) => this.byLabel.has(label));
          const candidates = this.batches.filter((candidate) =>
            candidate.kind === "loose" &&
            candidate.goal === saved.goalId &&
            survivingMembers.length > 0 &&
            survivingMembers.every((label) => candidate.labels.includes(label)),
          );
          if (candidates.length === 1) batch = candidates[0];
        }
        // A deleted/demoted node must not invalidate every other semantic
        // address.  Exact subsets restore in place; a grown or re-homed batch
        // is replayed as one unit because placing a new member into an old
        // frame requires the normal batch allocator.
        if (!batch || saved.goalId !== batch.goal) continue;
        const savedMembers = [...saved.memberLabels].sort(compareText);
        const savedSet = new Set(savedMembers);
        if (batch.labels.some((label) => !savedSet.has(label))) continue;
        const currentSet = new Set(batch.labels);
        const members = savedMembers.filter((label) => currentSet.has(label));
        if (members.length === 0) continue;
        const frame: Frame = {
          key: batch.key,
          // A surviving loose frame keeps the durable identity under which it
          // was first published, even if deleting its original anchor changes
          // the current batch's content-derived lookup key.
          persistenceKey: saved.key,
          goal: saved.goalId,
          x0: saved.relativeX,
          width: saved.width,
          layer0: saved.layer0,
          layer1: saved.layer1,
          foundedAtMs: saved.foundedAtMs,
        };
        pushMapValue(this.framesByGoal, frame.goal, frame);
        this.frameMembers.set(frame.key, members);
        for (const label of members) {
          if (this.frameOf.has(label)) throw new Error("duplicate restored node");
          this.frameOf.set(label, frame);
          this.present.add(label);
          this.goalOf.set(label, frame.goal);
        }
        restoredProcessed.add(batch.persistenceKey);
      }
      for (const [label, offset] of Object.entries(savedState.nodeOffsets)) {
        if (!this.present.has(label)) continue;
        if (!Number.isFinite(offset)) throw new Error("invalid restored offset");
        this.offsetOf.set(label, offset);
      }
      if (this.offsetOf.size !== this.present.size) throw new Error("incomplete restored offsets");
      this.processedBatchKeys.clear();
      for (const key of restoredProcessed) this.processedBatchKeys.add(key);
      this.nextColumnId = savedState.nextColumnId;
      this.stateRevision = savedState.revision;
      this.verticalOrigin = savedState.verticalOrigin;
      this.horizontalOrigin = savedState.horizontalOrigin;
      this.tension = new Map(Object.entries(savedState.edgeTensions));
      this.layers = this.computeLayers();
      this.refreshTenantIntervals();
      this.refreshFrameIntervals();
      this.projectColumns();
      this.xs = this.restoredExactSource || this.restoredWithRemovals
        ? this.positionsFromOffsets()
        : this.separateRows();
      this.coldReplay = false;
      return true;
    } catch {
      this.clearSemanticState();
      return false;
    }
  }

  private clearSemanticState(): void {
    this.columns.splice(0);
    this.westColumnIds.clear();
    this.anchorColumnById.clear();
    this.framesByGoal.clear();
    this.frameMembers.clear();
    this.frameOf.clear();
    this.homeOf.clear();
    this.tenantOf.clear();
    this.offsetOf.clear();
    this.goalOf.clear();
    this.present.clear();
    this.processedBatchKeys.clear();
    this.insertedGoalIds.clear();
    this.insertedFrameKeys.clear();
    this.layers.clear();
    this.xs.clear();
    this.tension.clear();
    this.nextColumnId = 0;
    this.stateRevision = 0;
    this.frameBumps = 0;
    this.tenantBumps = 0;
    this.pinBumps = 0;
    this.insertedBatchCount = 0;
    this.coldReplay = true;
    this.restoredExactSource = false;
    this.restoredWithRemovals = false;
    this.verticalOrigin = null;
    this.horizontalOrigin = null;
  }

  private computeLayers(): Map<string, number> {
    const layers = new Map<string, number>();
    const walking = new Set<string>();
    const layerOf = (label: string): number => {
      const known = layers.get(label);
      if (known !== undefined) return known;
      if (walking.has(label)) return 0;
      walking.add(label);
      const dependencies = this.byLabel.get(label)!.dependencies.filter((dependency) => this.present.has(dependency));
      const value = dependencies.length === 0 ? 0 : 1 + Math.max(...dependencies.map(layerOf));
      walking.delete(label);
      layers.set(label, value);
      return value;
    };
    const labels = [...this.present].sort(compareText);
    for (const label of labels) layerOf(label);
    const consumers = new Map<string, string[]>();
    for (const label of labels) {
      for (const dependency of this.byLabel.get(label)!.dependencies) {
        if (this.present.has(dependency)) {
          pushMapValue(consumers, dependency, label);
        }
      }
    }
    for (const label of labels) {
      if (this.byLabel.get(label)!.dependencies.every((dependency) => !this.present.has(dependency))) {
        const children = consumers.get(label);
        if (children && children.length > 0) layers.set(label, Math.min(...children.map((child) => layers.get(child)!)) - 1);
      }
    }
    for (let pass = 0; pass < 3; pass++) {
      const shelf = labels
        .filter((label) => this.litPure.get(label))
        .sort((a, b) => layers.get(b)! - layers.get(a)! || compareText(a, b));
      for (const label of shelf) {
        const options = (consumers.get(label) ?? [])
          .filter((child) => !(this.litPure.get(child) && (consumers.get(child) ?? []).length === 0))
          .map((child) => layers.get(child)! - 1);
        if (options.length > 0) layers.set(label, Math.min(...options));
      }
      for (const label of labels) {
        const dependencies = this.byLabel.get(label)!.dependencies.filter((dependency) => this.present.has(dependency));
        if (this.litPure.get(label) && dependencies.length > 0 && (consumers.get(label) ?? []).length === 0) {
          layers.set(label, Math.max(...dependencies.map((dependency) => layers.get(dependency)!)) + 1);
        }
      }
    }
    let anchoredTop = 0;
    for (const label of labels) {
      if (!(this.litPure.get(label) && (consumers.get(label) ?? []).length === 0)) {
        anchoredTop = Math.max(anchoredTop, layers.get(label)!);
      }
    }
    for (const label of labels) {
      const dependencies = this.byLabel.get(label)!.dependencies.filter((dependency) => this.present.has(dependency));
      if (this.litPure.get(label) && (consumers.get(label) ?? []).length === 0 && dependencies.length === 0) {
        layers.set(label, anchoredTop + 1);
      }
    }
    return layers;
  }

  private refreshTenantIntervals(): void {
    const seen = new Map<Tenant, number[]>();
    for (const label of this.present) {
      const tenant = this.tenantOf.get(this.goalOf.get(label)!)!;
      if (!tenant) continue;
      pushMapValue(seen, tenant, this.layers.get(label)!);
    }
    for (const [tenant, values] of seen) {
      tenant.layer0 = Math.min(...values);
      tenant.layer1 = Math.max(...values);
    }
  }

  private resolveTenantCollisions(): void {
    for (let guard = 0; guard < 12; guard++) {
      let collision: { column: Column; tenant: Tenant } | null = null;
      for (const column of this.columns) {
        for (let i = 0; i < column.tenants.length && !collision; i++) {
          for (let j = i + 1; j < column.tenants.length && !collision; j++) {
            const a = column.tenants[i], b = column.tenants[j];
            if (a.layer0 <= b.layer1 + 1 && b.layer0 <= a.layer1 + 1) {
              collision = { column, tenant: a.foundedAtMs <= b.foundedAtMs ? b : a };
            }
          }
        }
        if (collision) break;
      }
      if (!collision) return;
      const { column, tenant } = collision;
      column.tenants = column.tenants.filter((candidate) => candidate !== tenant);
      const fresh: Column = { id: this.nextColumnId++, tenants: [tenant], width: column.width, x0: 0 };
      this.columns.splice(this.columns.indexOf(column) + 1, 0, fresh);
      this.homeOf.set(tenant.goal, fresh);
      this.tenantBumps++;
    }
    throw new Error("Tenant collision resolution did not converge");
  }

  private projectColumns(): void {
    let cursor = 0;
    for (const column of this.columns) {
      column.x0 = cursor;
      cursor += column.width + GUTTER;
    }
  }

  private restoreGoalXs(addresses: ReadonlyMap<string, number>): void {
    for (const [goal, absoluteX] of addresses) {
      const column = this.homeOf.get(goal);
      const tenant = this.tenantOf.get(goal);
      if (column && tenant) tenant.horizontalOffset = absoluteX - column.x0;
    }
  }

  private goalX(goal: string): number {
    return this.homeOf.get(goal)!.x0 + this.tenantOf.get(goal)!.horizontalOffset;
  }

  /**
   * Allocation stacks columns by width; pinning holds each Goal at its own
   * absolute address while its column moves underneath it. A replay that
   * widens a column or splices a new one between two settled Goals lets a
   * pin fall inside its western neighbour's band. Sweep the settled tenants
   * west to east and slide an overrun Goal east until it clears that band.
   * Member offsets are Goal-relative, so moving the pin carries the Goal's
   * whole world rigidly; a Goal with room to spare is never touched.
   *
   * A freshly inserted Goal is not swept: its address is provisional until
   * `packGoals` homes it against every settled neighbour.
   */
  private reconcileTenantPins(): void {
    // An overrun Goal is re-pinned at the clearance `packGoals` gives Goals
    // rather than at the allocation gutter that detects the overrun: the
    // gutter is narrower than the air two Goal surfaces own between them.
    const clearance = Math.max(GUTTER, goalGapOf(this.policy));
    let bandEast: number | null = null;
    for (const column of this.columns) {
      const settled = column.tenants.filter((tenant) => !this.insertedGoalIds.has(tenant.goal));
      if (settled.length === 0) continue;
      for (const tenant of settled) {
        const pin = column.x0 + tenant.horizontalOffset;
        if (bandEast !== null && pin < bandEast + GUTTER - GEOMETRY_EPSILON) {
          tenant.horizontalOffset += bandEast + clearance - pin;
          this.pinBumps++;
        }
      }
      // Tenants share a column by stacking vertically, so one column advances
      // the sweep once, from the eastmost band its tenants occupy.
      bandEast = Math.max(...settled.map((tenant) => column.x0 + tenant.horizontalOffset)) + column.width;
    }
  }

  private positionsFromOffsets(): Map<string, number> {
    return new Map([...this.present].map((label) => [
      label,
      this.goalX(this.goalOf.get(label)!) + this.offsetOf.get(label)!,
    ]));
  }

  private columnFrames(column: Column): Frame[] {
    return column.tenants.flatMap((tenant) => this.framesByGoal.get(tenant.goal) ?? []);
  }

  private refreshFrameIntervals(): void {
    for (const frames of this.framesByGoal.values()) {
      for (const frame of frames) {
        const members = (this.frameMembers.get(frame.key) ?? []).filter((label) => this.present.has(label));
        if (members.length === 0) continue;
        frame.layer0 = Math.min(...members.map((label) => this.layers.get(label)!));
        frame.layer1 = Math.max(...members.map((label) => this.layers.get(label)!));
      }
    }
  }

  private frameFreeIntervals(column: Column, layer0: number, layer1: number, skip?: Frame): Array<[number, number]> {
    const occupied = this.columnFrames(column)
      .filter((frame) => frame !== skip && frame.layer0 <= layer1 && layer0 <= frame.layer1)
      .map((frame) => [frame.x0, frame.x0 + frame.width] as [number, number])
      .sort((a, b) => a[0] - b[0]);
    const free: Array<[number, number]> = [];
    let cursor = 0;
    for (const [a, b] of occupied) {
      if (a > cursor + GEOMETRY_EPSILON) free.push([cursor, a]);
      cursor = Math.max(cursor, b);
    }
    if (cursor < column.width - GEOMETRY_EPSILON) free.push([cursor, column.width]);
    return free;
  }

  private placeFrame(
    column: Column,
    width: number,
    layer0: number,
    layer1: number,
    wantedCenter: number,
    skip?: Frame,
  ): number {
    let best: number | null = null;
    let bestCost = Infinity;
    for (const [a, b] of this.frameFreeIntervals(column, layer0, layer1, skip)) {
      if (b - a < width - GEOMETRY_EPSILON) continue;
      const maximumX = Math.max(a, b - width);
      const x = Math.max(a, Math.min(maximumX, wantedCenter - width / 2));
      const cost = Math.abs(x + width / 2 - wantedCenter);
      if (cost < bestCost) {
        best = x;
        bestCost = cost;
      }
    }
    if (best === null) {
      best = column.width + 8;
      column.width = best + width;
    }
    return best;
  }

  private resolveFrameCollisions(): void {
    const overlaps = (a: Frame, b: Frame): boolean =>
      a.x0 < b.x0 + b.width - GEOMETRY_EPSILON &&
      b.x0 < a.x0 + a.width - GEOMETRY_EPSILON &&
      a.layer0 <= b.layer1 && b.layer0 <= a.layer1;
    const frames = this.columns.flatMap((column) => this.columnFrames(column));
    // Relocation chooses a gap against every other frame in the column, so it
    // cannot create a new overlap. The number of initial pairs is therefore a
    // finite structural bound, rather than an arbitrary fixed pass count.
    const maximumMoves = frames.length * Math.max(0, frames.length - 1) / 2;
    for (let move = 0; move <= maximumMoves; move++) {
      let collision: { column: Column; frame: Frame } | null = null;
      for (const column of this.columns) {
        const columnFrames = this.columnFrames(column);
        // Enumerate only x-overlapping pairs with a sweep, then choose the
        // same lexicographically first insertion-order pair as the historical
        // nested loop. This preserves placement while avoiding a quadratic
        // scan when frames are already disjoint.
        const indexed = columnFrames.map((frame, index) => ({ frame, index })).sort((a, b) =>
          a.frame.x0 - b.frame.x0 || a.index - b.index,
        );
        const active: typeof indexed = [];
        let best: readonly [number, number] | null = null;
        for (const current of indexed) {
          for (let index = active.length - 1; index >= 0; index--) {
            if (active[index].frame.x0 + active[index].frame.width <= current.frame.x0 + GEOMETRY_EPSILON) {
              active.splice(index, 1);
            }
          }
          for (const prior of active) {
            if (!overlaps(prior.frame, current.frame)) continue;
            const pair: readonly [number, number] = prior.index < current.index
              ? [prior.index, current.index]
              : [current.index, prior.index];
            if (!best || pair[0] < best[0] || (pair[0] === best[0] && pair[1] < best[1])) best = pair;
          }
          active.push(current);
        }
        if (best) {
          const a = columnFrames[best[0]], b = columnFrames[best[1]];
          collision = { column, frame: a.foundedAtMs <= b.foundedAtMs ? b : a };
        }
        if (collision) break;
      }
      if (!collision) return;
      if (move === maximumMoves) break;
      const { column, frame } = collision;
      const old = frame.x0;
      let next = this.placeFrame(
        column,
        frame.width,
        frame.layer0,
        frame.layer1,
        old + frame.width / 2,
        frame,
      );
      frame.x0 = next;
      if (this.columnFrames(column).some((other) => other !== frame && overlaps(frame, other))) {
        // A real overlap must always make progress. Numerical edge cases or a
        // degenerate free interval fall back to a deterministic fresh slot to
        // the right of all peers, which is disjoint by construction.
        next = Math.max(0, ...this.columnFrames(column)
          .filter((other) => other !== frame)
          .map((other) => other.x0 + other.width)) + 8;
        frame.x0 = next;
        column.width = Math.max(column.width, next + frame.width);
      }
      if (this.columnFrames(column).some((other) => other !== frame && overlaps(frame, other))) {
        throw new Error(`Could not place hierarchy frame ${frame.key} without overlap`);
      }
      const delta = next - old;
      for (const label of this.frameMembers.get(frame.key) ?? []) {
        if (this.offsetOf.has(label)) this.offsetOf.set(label, this.offsetOf.get(label)! + delta);
      }
      this.frameBumps++;
    }
    throw new Error("Frame collision resolution did not converge");
  }

  private separateRows(): Map<string, number> {
    const output = new Map<string, number>();
    for (const label of this.present) {
      output.set(label, this.goalX(this.goalOf.get(label)!) + this.offsetOf.get(label)!);
    }
    const rows = new Map<number, string[]>();
    const settledByGoal = new Map<string, string[]>();
    for (const label of this.present) {
      const layer = this.layers.get(label)!;
      pushMapValue(rows, layer, label);
      if (!this.insertedFrameKeys.has(this.frameOf.get(label)!.persistenceKey)) {
        pushMapValue(settledByGoal, this.goalOf.get(label)!, label);
      }
    }
    for (const labels of rows.values()) {
      const groups = new Map<string, string[]>();
      for (const label of labels) {
        const goal = this.goalOf.get(label)!;
        pushMapValue(groups, goal, label);
      }
      for (const [goal, members] of groups) {
        const column = this.homeOf.get(goal)!;
        members.sort((a, b) => output.get(a)! - output.get(b)! || compareText(a, b));
        const total = members.reduce((sum, label) => sum + this.geometry(label).w, 0);
        // The band is the union of the Goal's allocation and the footprint its
        // settled members already occupy. The allocation only ever grows to the
        // widest single batch, while a Goal's content grows with the number of
        // side-by-side Stages, so a settled member can sit east of
        // `goalX + column.width`. Clamping to the allocation alone would then
        // drag that member west onto its neighbour. This pass may narrow the
        // air between members; it may never pull one out of the footprint its
        // persisted address describes.
        let x0 = this.goalX(goal), x1 = x0 + column.width;
        for (const label of settledByGoal.get(goal) ?? []) {
          const half = this.geometry(label).w / 2;
          x0 = Math.min(x0, output.get(label)! - half);
          x1 = Math.max(x1, output.get(label)! + half);
        }
        const bandWidth = x1 - x0;
        if (total + (members.length - 1) * 24 <= bandWidth) {
          const desired = new Map(members.map((label) => [label, output.get(label)!]));
          for (let i = 0; i < members.length; i++) {
            const half = this.geometry(members[i]).w / 2;
            let x = Math.max(x0 + half, Math.min(x1 - half, output.get(members[i])!));
            if (i > 0) {
              const previous = members[i - 1];
              x = Math.max(x, output.get(previous)! + this.geometry(previous).w / 2 + 24 + half);
            }
            output.set(members[i], x);
          }
          for (let i = members.length - 1; i >= 0; i--) {
            const half = this.geometry(members[i]).w / 2;
            let hi = x1 - half;
            if (i + 1 < members.length) {
              const next = members[i + 1];
              hi = Math.min(hi, output.get(next)! - this.geometry(next).w / 2 - 24 - half);
            }
            output.set(members[i], Math.min(Math.max(output.get(members[i])!, desired.get(members[i])!), hi));
          }
        } else {
          const gap = Math.max(6, (bandWidth - total) / Math.max(1, members.length - 1));
          let cursor = (x0 + x1) / 2 - (total + gap * (members.length - 1)) / 2;
          for (const label of members) {
            output.set(label, cursor + this.geometry(label).w / 2);
            cursor += this.geometry(label).w + gap;
          }
        }
      }
      // An inserted Goal holds a provisional address until `packGoals` homes
      // it, so its seeds sit out the cross-Goal passes rather than pushing a
      // settled neighbour's members past the band that Goal is pinned to.
      const settled = this.coldReplay
        ? labels
        : labels.filter((label) => !this.insertedGoalIds.has(this.goalOf.get(label)!));
      settled.sort((a, b) => output.get(a)! - output.get(b)! || compareText(a, b));
      const walled = new Map(settled.map((label) => [label, output.get(label)!]));
      const floorGap = (a: string, b: string): number =>
        this.frameOf.get(a) === this.frameOf.get(b) ? 4 : this.goalOf.get(a) === this.goalOf.get(b) ? 16 : 24;
      for (let i = 0; i + 1 < settled.length; i++) {
        const a = settled[i], b = settled[i + 1];
        const minimum = output.get(a)! + this.geometry(a).w / 2 + floorGap(a, b) + this.geometry(b).w / 2;
        if (output.get(b)! < minimum) output.set(b, minimum);
      }
      for (let i = settled.length - 2; i >= 0; i--) {
        const a = settled[i], b = settled[i + 1];
        const limit = output.get(b)! - this.geometry(b).w / 2 - floorGap(a, b) - this.geometry(a).w / 2;
        output.set(a, Math.min(Math.max(output.get(a)!, walled.get(a)!), limit));
      }
    }
    return output;
  }

  private widthNeeded(batch: Batch): number {
    const perLayer = new Map<number, number>();
    for (const label of batch.labels) {
      const layer = this.layers.get(label)!;
      perLayer.set(layer, (perLayer.get(layer) ?? 0) + this.geometry(label).w + GAP_IN);
    }
    return Math.max(...perLayer.values(), 0) + 30;
  }

  insert(batch: Batch): void {
    const retainedGoalXs = this.coldReplay
      ? new Map<string, number>()
      : new Map([...this.tenantOf.keys()].map((goal) => [goal, this.goalX(goal)]));
    for (const label of batch.labels) {
      this.present.add(label);
      this.goalOf.set(label, batch.goal);
    }
    this.layers = this.computeLayers();
    const batchLayers = batch.labels.map((label) => this.layers.get(label)!);
    const layer0 = Math.min(...batchLayers), layer1 = Math.max(...batchLayers);
    const now = finiteTime(batch.createdAt);
    let home = this.homeOf.get(batch.goal);
    if (!home) {
      this.insertedGoalIds.add(batch.goal);
      const wantedWidth = Math.min(W_MAX, Math.max(W_MIN, HEADROOM * this.widthNeeded(batch)));
      const mass = new Map<Column, number>();
      for (const label of batch.labels) {
        for (const dependency of this.byLabel.get(label)!.dependencies) {
          if (!this.present.has(dependency) || !this.goalOf.has(dependency) || batch.labels.includes(dependency)) continue;
          const column = this.homeOf.get(this.goalOf.get(dependency)!);
          if (column) mass.set(column, (mass.get(column) ?? 0) + (this.litPure.get(dependency) ? 0.5 : 1));
        }
      }
      let anchor: Column | null = null;
      for (const [column, weight] of mass) {
        if (!anchor || weight > mass.get(anchor)! ||
            (weight === mass.get(anchor)! && this.columns.indexOf(column) > this.columns.indexOf(anchor))) {
          anchor = column;
        }
      }
      const litShare = batch.labels.filter((label) => this.litPure.get(label)).length / batch.labels.length;
      const isWest = litShare >= 0.6 && !anchor;
      const westCount = this.columns.filter((column) => this.westColumnIds.has(column.id)).length;
      let insertionIndex: number;
      if (isWest) insertionIndex = westCount;
      else if (anchor) {
        let index = this.columns.indexOf(anchor);
        for (let i = 0; i < this.columns.length; i++) {
          if (this.anchorColumnById.get(this.columns[i].id) === anchor.id) index = Math.max(index, i);
        }
        insertionIndex = index + 1;
      } else insertionIndex = this.columns.length;
      const tenant: Tenant = {
        goal: batch.goal,
        horizontalOffset: 0,
        layer0,
        layer1,
        foundedAtMs: now,
        lastActiveAtMs: now,
      };
      const hostOrder = [...this.columns].sort(
        (a, b) => Math.abs(this.columns.indexOf(a) - insertionIndex) - Math.abs(this.columns.indexOf(b) - insertionIndex),
      );
      const host = isWest ? undefined : hostOrder.find((column) =>
        !this.westColumnIds.has(column.id) &&
        column.tenants.every((candidate) => this.closedGoal(candidate.goal) && now - candidate.lastActiveAtMs > DORMANT_MS) &&
        Math.max(...column.tenants.map((candidate) => candidate.layer1)) + STACK_CLEAR <= layer0 &&
        column.width >= Math.min(wantedWidth, W_MAX) * 0.6,
      );
      if (host) {
        host.tenants.push(tenant);
        home = host;
      } else {
        home = { id: this.nextColumnId++, tenants: [tenant], width: wantedWidth, x0: 0 };
        this.columns.splice(insertionIndex, 0, home);
        if (isWest) this.westColumnIds.add(home.id);
        if (anchor) this.anchorColumnById.set(home.id, anchor.id);
      }
      this.homeOf.set(batch.goal, home);
      this.tenantOf.set(batch.goal, tenant);
    } else {
      const needed = this.widthNeeded(batch);
      if (needed > home.width) home.width = Math.min(W_MAX, needed);
      const tenant = this.tenantOf.get(batch.goal)!;
      // Incremental replay may insert a newly discovered historical batch.
      // Tenant history is an interval, not arrival order: never move its last
      // activity backwards or leave an earlier frame outside its lifetime.
      tenant.foundedAtMs = Math.min(tenant.foundedAtMs, now);
      tenant.lastActiveAtMs = Math.max(tenant.lastActiveAtMs, now);
    }
    this.refreshTenantIntervals();
    this.resolveTenantCollisions();
    this.projectColumns();
    this.restoreGoalXs(retainedGoalXs);

    const column = this.homeOf.get(batch.goal)!;
    // Frames and member offsets are both addressed from the Goal's pin, not
    // from the column's allocation origin. The pin holds through the rest of
    // the insertion, which re-projects no column and only widens this one.
    const goalX = this.goalX(batch.goal);
    const layerGroups = new Map<number, string[]>();
    for (const label of batch.labels) {
      const layer = this.layers.get(label)!;
      pushMapValue(layerGroups, layer, label);
    }
    const rowNeed = Math.max(...[...layerGroups.values()].map((labels) =>
      labels.reduce((sum, label) => sum + this.geometry(label).w, 0) + GAP_IN * (labels.length - 1),
    ));
    const frameWidth = rowNeed + 2 * FRAME_PAD;
    const dependencyXs: number[] = [];
    for (const label of batch.labels) {
      for (const dependency of this.byLabel.get(label)!.dependencies) {
        if (this.offsetOf.has(dependency) && !batch.labels.includes(dependency)) {
          dependencyXs.push(this.goalX(this.goalOf.get(dependency)!) + this.offsetOf.get(dependency)!);
        }
      }
    }
    const wantedAbsolute = dependencyXs.length > 0
      ? dependencyXs.reduce((sum, value) => sum + value, 0) / dependencyXs.length
      : goalX + column.width / 2;
    const frameX = this.placeFrame(column, frameWidth, layer0, layer1, wantedAbsolute - goalX);
    const frame: Frame = {
      key: batch.key,
      persistenceKey: batch.persistenceKey,
      goal: batch.goal,
      x0: frameX,
      width: frameWidth,
      layer0,
      layer1,
      foundedAtMs: now,
    };
    pushMapValue(this.framesByGoal, batch.goal, frame);
    this.insertedFrameKeys.add(frame.persistenceKey);
    this.frameMembers.set(batch.key, [...batch.labels]);
    for (const label of batch.labels) this.frameOf.set(label, frame);
    const placed = new Map<string, number>();
    const frameA = goalX + frameX + FRAME_PAD;
    const frameB = goalX + frameX + frameWidth - FRAME_PAD;
    for (const layer of [...layerGroups.keys()].sort((a, b) => a - b)) {
      const labels = layerGroups.get(layer)!;
      const barycenter = (label: string): number => {
        const dependencies = this.byLabel.get(label)!.dependencies.filter(
          (dependency) => placed.has(dependency) || this.offsetOf.has(dependency),
        );
        if (dependencies.length === 0) return (frameA + frameB) / 2;
        return dependencies.reduce((sum, dependency) =>
          sum + (placed.get(dependency) ?? this.goalX(this.goalOf.get(dependency)!) + this.offsetOf.get(dependency)!), 0,
        ) / dependencies.length;
      };
      labels.sort((a, b) => barycenter(a) - barycenter(b) || compareText(a, b));
      if (labels.length === 1) {
        const label = labels[0], half = this.geometry(label).w / 2;
        placed.set(label, Math.max(frameA + half, Math.min(frameB - half, barycenter(label))));
      } else {
        const total = labels.reduce((sum, label) => sum + this.geometry(label).w, 0) + GAP_IN * (labels.length - 1);
        let cursor = (frameA + frameB) / 2 - total / 2;
        for (const label of labels) {
          placed.set(label, cursor + this.geometry(label).w / 2);
          cursor += this.geometry(label).w + GAP_IN;
        }
      }
    }
    for (const [label, x] of placed) this.offsetOf.set(label, x - goalX);
    this.refreshFrameIntervals();
    this.resolveFrameCollisions();
    this.projectColumns();
    this.restoreGoalXs(retainedGoalXs);
    this.processedBatchKeys.add(batch.persistenceKey);
    this.insertedBatchCount++;
  }

  replayMissing(): void {
    for (const batch of this.batches) {
      if (!this.processedBatchKeys.has(batch.persistenceKey)) this.insert(batch);
    }
  }

  /** Remove dead Goal addresses without shifting any surviving tenant. */
  pruneOrphanColumns(): void {
    const liveGoals = new Set([...this.present].map((label) => this.goalOf.get(label)!));
    const oldGoalX = new Map([...liveGoals].map((goal) => [goal, this.goalX(goal)]));
    const removedColumnIds = new Set<number>();
    for (const column of this.columns) {
      column.tenants = column.tenants.filter((tenant) => liveGoals.has(tenant.goal));
      if (column.tenants.length === 0) removedColumnIds.add(column.id);
    }
    if (removedColumnIds.size === 0) return;
    this.columns.splice(0, this.columns.length, ...this.columns.filter((column) => !removedColumnIds.has(column.id)));
    for (const id of removedColumnIds) {
      this.westColumnIds.delete(id);
      this.anchorColumnById.delete(id);
    }
    for (const [source, target] of [...this.anchorColumnById]) {
      if (removedColumnIds.has(target)) this.anchorColumnById.delete(source);
    }
    this.projectColumns();
    for (const [goal, absoluteX] of oldGoalX) {
      const column = this.homeOf.get(goal)!;
      this.tenantOf.get(goal)!.horizontalOffset = absoluteX - column.x0;
    }
  }

  /** Reconcile all restored/new frames once after the complete batch replay. */
  finalizeFrameLayout(preserveRestoredRows = false): void {
    this.refreshFrameIntervals();
    this.resolveFrameCollisions();
    this.projectColumns();
    this.reconcileTenantPins();
    this.xs = preserveRestoredRows ? this.positionsFromOffsets() : this.separateRows();
  }

  consolidate(): void {
    this.refreshFrameIntervals();
    for (const column of this.columns) {
      const frames = this.columnFrames(column).sort((a, b) => a.x0 - b.x0 || compareText(a.key, b.key));
      const placed: Frame[] = [];
      for (const frame of frames) {
        let x = 8;
        for (const prior of placed) {
          if (prior.layer0 <= frame.layer1 && frame.layer0 <= prior.layer1) {
            x = Math.max(x, prior.x0 + prior.width + 16);
          }
        }
        if (x < frame.x0) {
          const delta = x - frame.x0;
          frame.x0 = x;
          for (const label of this.frameMembers.get(frame.key) ?? []) {
            if (this.offsetOf.has(label)) this.offsetOf.set(label, this.offsetOf.get(label)! + delta);
          }
        }
        placed.push(frame);
      }
      const members = [...this.present].filter((label) => this.homeOf.get(this.goalOf.get(label)!) === column);
      if (members.length === 0 || frames.length === 0) continue;
      const hull0 = Math.min(...frames.map((frame) => frame.x0)) - 20;
      const hull1 = Math.max(...frames.map((frame) => frame.x0 + frame.width)) + 20;
      for (const label of members) this.offsetOf.set(label, this.offsetOf.get(label)! - hull0);
      for (const frame of frames) frame.x0 -= hull0;
      column.width = Math.max(120, hull1 - hull0);
    }
    this.projectColumns();
    this.xs = this.separateRows();
  }

  solveAirGaps(): void {
    if (this.present.size === 0) return;
    const edges: Array<[string, string]> = [];
    // The gallery inputs are chronological.  Preserve that semantic order for
    // the iterative air-gap solver without depending on transport array order.
    const edgeOrder = [...this.byLabel.values()].sort(
      (a, b) => compareText(a.createdAt, b.createdAt) || compareText(a.label, b.label),
    );
    for (const node of edgeOrder) {
      const label = node.label;
      if (!this.present.has(label)) continue;
      for (const dependency of [...node.dependencies].sort(compareText)) {
        if (this.present.has(dependency)) edges.push([label, dependency]);
      }
    }
    const hasDependencies = new Set(edges.map(([child]) => child));
    const hasDependents = new Set(edges.map(([, dependency]) => dependency));
    const scene: RoutingScene = {
      maxLayer: Math.max(...this.layers.values()),
      nodes: new Map([...this.present].sort(compareText).map((label) => {
        const geometry = this.geometry(label);
        return [label, {
          label,
          x: this.xs.get(label)!,
          layer: this.layers.get(label)!,
          w: geometry.w,
          h: geometry.h,
          hasDeps: hasDependencies.has(label),
          hasDependents: hasDependents.has(label),
          laneCenter: this.xs.get(label)!,
        }];
      })),
      edges,
    };
    const edgeKeys = new Set(edges.map(([child, dependency]) => edgeKey(child, dependency)));
    const retainedTension = new Map([...this.tension].filter(([key]) => edgeKeys.has(key)));
    const solved = solveAirGaps(scene, retainedTension);
    this.xs = solved.xs;
    this.tension = solved.tension;
  }

  packStageCells(): void {
    const gap = Math.max(8, this.policy.routingSpacing);
    for (const [goal, frames] of this.framesByGoal) {
      const column = this.homeOf.get(goal)!;
      const cells: StageCell[] = [];
      for (const frame of frames) {
        const members = (this.frameMembers.get(frame.key) ?? []).filter((label) => this.present.has(label));
        if (members.length === 0) continue;
        const memberX0 = Math.min(...members.map((label) => this.xs.get(label)! - this.geometry(label).w / 2));
        const memberX1 = Math.max(...members.map((label) => this.xs.get(label)! + this.geometry(label).w / 2));
        const width = memberX1 - memberX0 + 20;
      const desiredCenter = this.goalX(goal) + frame.x0 + frame.width / 2;
        cells.push({
          frame,
          members,
          goal,
          layer0: Math.min(...members.map((label) => this.layers.get(label)!)),
          layer1: Math.max(...members.map((label) => this.layers.get(label)!)),
          desiredX0: memberX0 - 10,
          x0: desiredCenter - width / 2,
          x1: desiredCenter + width / 2,
          width,
        });
      }
      cells.sort((a, b) => a.desiredX0 - b.desiredX0 || a.frame.foundedAtMs - b.frame.foundedAtMs || compareText(a.frame.key, b.frame.key));
      if (!this.coldReplay) {
        // Restored Stage cells are semantic addresses. A new sibling may use
        // their occupied intervals as obstacles, but must never repack them: a
        // retained cell is never compacted, reordered, or moved west. It may be
        // slid east when it would otherwise violate the Stage gutter, which is
        // what `repairStageGutters` does once this pass has run.
        const placed = cells
          .filter((cell) => !this.insertedFrameKeys.has(cell.frame.persistenceKey))
          .map((cell) => ({ ...cell, x0: cell.desiredX0, x1: cell.desiredX0 + cell.width }));
        for (const cell of cells.filter((candidate) => this.insertedFrameKeys.has(candidate.frame.persistenceKey))) {
          const wanted = cell.desiredX0;
          const candidates = [
            wanted,
            ...placed.flatMap((other) => [other.x0 - gap - cell.width, other.x1 + gap]),
          ].filter((left) => placed.every((other) =>
            other.layer1 < cell.layer0 || cell.layer1 < other.layer0 ||
            left + cell.width + gap <= other.x0 + GEOMETRY_EPSILON ||
            other.x1 + gap <= left + GEOMETRY_EPSILON,
          )).sort((a, b) => Math.abs(a - wanted) - Math.abs(b - wanted) || a - b);
          cell.x0 = candidates[0] ?? wanted;
          cell.x1 = cell.x0 + cell.width;
          const delta = cell.x0 - cell.desiredX0;
          if (delta !== 0) {
            for (const label of cell.members) this.xs.set(label, this.xs.get(label)! + delta);
          }
          placed.push(cell);
        }
        continue;
      }
      for (let index = 0; index < cells.length; index++) {
        const cell = cells[index];
        let left = cell.desiredX0;
        for (let priorIndex = 0; priorIndex < index; priorIndex++) {
          const prior = cells[priorIndex];
          if (prior.layer0 <= cell.layer1 && cell.layer0 <= prior.layer1) left = Math.max(left, prior.x1 + gap);
        }
        cell.x0 = left;
        cell.x1 = left + cell.width;
      }
      if (cells.length === 0) continue;
      const packedX0 = Math.min(...cells.map((cell) => cell.x0));
      const packedX1 = Math.max(...cells.map((cell) => cell.x1));
      const packedWidth = packedX1 - packedX0;
      const goalX = this.goalX(goal);
      const shift = packedWidth <= column.width
        ? Math.max(goalX, Math.min(goalX + column.width - packedWidth, packedX0)) - packedX0
        : 0;
      for (const cell of cells) {
        cell.x0 += shift;
        cell.x1 += shift;
        const beforeCenter = (
          Math.min(...cell.members.map((label) => this.xs.get(label)! - this.geometry(label).w / 2)) +
          Math.max(...cell.members.map((label) => this.xs.get(label)! + this.geometry(label).w / 2))
        ) / 2;
        const delta = (cell.x0 + cell.x1) / 2 - beforeCenter;
        for (const label of cell.members) this.xs.set(label, this.xs.get(label)! + delta);
      }
    }
  }

  packGoals(): void {
    if (this.policy.routingSpacing <= 0) return;
    const goalGap = goalGapOf(this.policy);
    const cells = [...new Set([...this.present].map((label) => this.goalOf.get(label)!))].map((goal) => {
      const members = [...this.present].filter((label) => this.goalOf.get(label) === goal);
      return {
        goal,
        members,
        layer0: Math.min(...members.map((label) => this.layers.get(label)!)),
        layer1: Math.max(...members.map((label) => this.layers.get(label)!)),
        x0: Math.min(...members.map((label) => this.xs.get(label)! - this.geometry(label).w / 2)) - 25,
        x1: Math.max(...members.map((label) => this.xs.get(label)! + this.geometry(label).w / 2)) + 25,
      };
    }).sort((a, b) => a.x0 - b.x0 || compareText(a.goal, b.goal));
    if (!this.coldReplay) {
      const fixed = cells.filter((cell) => !this.insertedGoalIds.has(cell.goal));
      const placed = [...fixed];
      for (const cell of cells.filter((candidate) => this.insertedGoalIds.has(candidate.goal))) {
        const width = cell.x1 - cell.x0;
        const forbidden = placed
          .filter((other) => other.layer0 <= cell.layer1 + 1 && cell.layer0 <= other.layer1 + 1)
          .map((other) => ({ lo: other.x0 - goalGap - width, hi: other.x1 + goalGap }))
          .sort((a, b) => a.lo - b.lo || a.hi - b.hi);
        const merged: Array<{ lo: number; hi: number }> = [];
        for (const interval of forbidden) {
          const prior = merged.at(-1);
          if (prior && interval.lo <= prior.hi) prior.hi = Math.max(prior.hi, interval.hi);
          else merged.push({ ...interval });
        }
        const candidates = [cell.x0, ...merged.flatMap((interval) => [interval.lo, interval.hi])]
          .filter((left) => merged.every((interval) => left <= interval.lo || left >= interval.hi))
          .sort((a, b) => Math.abs(a - cell.x0) - Math.abs(b - cell.x0) || a - b);
        const left = candidates[0] ?? cell.x0;
        const delta = left - cell.x0;
        cell.x0 += delta;
        cell.x1 += delta;
        if (delta !== 0) {
          for (const label of cell.members) this.xs.set(label, this.xs.get(label)! + delta);
          this.tenantOf.get(cell.goal)!.horizontalOffset += delta;
        }
        placed.push(cell);
      }
      return;
    }
    const placed: typeof cells = [];
    for (const cell of cells) {
      let left = cell.x0;
      for (const prior of placed) {
        if (prior.layer0 <= cell.layer1 + 1 && cell.layer0 <= prior.layer1 + 1) {
          left = Math.max(left, prior.x1 + goalGap);
        }
      }
      const delta = left - cell.x0;
      cell.x0 += delta;
      cell.x1 += delta;
      if (delta !== 0) for (const label of cell.members) this.xs.set(label, this.xs.get(label)! + delta);
      if (delta !== 0) this.tenantOf.get(cell.goal)!.horizontalOffset += delta;
      placed.push(cell);
    }
  }

  /**
   * The Stage gutter is an invariant of the placed surfaces, but the warm
   * branch of `packStageCells` only clears an inserted cell of its retained
   * neighbours: a pair of retained cells that grew into each other has no pass
   * that can separate it. Sweep each Goal's cells west to east and, where a
   * pair is closer than the gutter the structure assert requires, slide the
   * eastern cell east to the clearance the cold pack would have given it.
   * East-only and order-preserving — nothing is compacted, nothing moves west —
   * and silent unless a pair actually violates the rule.
   */
  repairStageGutters(): void {
    const gap = Math.max(8, this.policy.routingSpacing);
    const minimumGutter = Math.max(6, Math.min(28, this.policy.routingSpacing));
    // Cell edges pad the member extents by 10; the Stage surface pads by
    // STAGE_X_PAD, so a cell gap of `trigger` is a surface gap of the gutter.
    const trigger = minimumGutter - 2 * (10 - STAGE_X_PAD);
    for (const frames of this.framesByGoal.values()) {
      const cells = frames
        .map((frame) => {
          const members = (this.frameMembers.get(frame.key) ?? []).filter((label) => this.present.has(label));
          if (members.length === 0) return null;
          return {
            frame,
            members,
            x0: Math.min(...members.map((label) => this.xs.get(label)! - this.geometry(label).w / 2)) - 10,
            x1: Math.max(...members.map((label) => this.xs.get(label)! + this.geometry(label).w / 2)) + 10,
            layer0: Math.min(...members.map((label) => this.layers.get(label)!)),
            layer1: Math.max(...members.map((label) => this.layers.get(label)!)),
          };
        })
        .filter((cell): cell is NonNullable<typeof cell> => cell !== null)
        .sort((a, b) => a.x0 - b.x0 || compareText(a.frame.key, b.frame.key));
      const placed: typeof cells = [];
      for (const cell of cells) {
        let left = cell.x0;
        for (const prior of placed) {
          const sharesRows = prior.layer0 <= cell.layer1 && cell.layer0 <= prior.layer1;
          if (sharesRows && cell.x0 < prior.x1 + trigger) left = Math.max(left, prior.x1 + gap);
        }
        const delta = left - cell.x0;
        if (delta !== 0) {
          for (const label of cell.members) this.xs.set(label, this.xs.get(label)! + delta);
          cell.x0 += delta;
          cell.x1 += delta;
        }
        placed.push(cell);
      }
    }
  }

  /**
   * The same repair one level up: `packGoals`' warm branch homes inserted
   * Goals around the settled ones and leaves settled neighbours where they
   * are, so two Goals that grew into each other cannot be separated by it.
   * Sweep west to east and move the overlapping eastern Goal rigidly east —
   * pin and members together, the motion `packGoals` and `reconcileTenantPins`
   * already make — to the clearance the cold pack would have given it.
   */
  repairGoalOverlaps(): void {
    if (this.policy.routingSpacing <= 0) return;
    const goalGap = goalGapOf(this.policy);
    // Cell edges pad the member extents by 25; the Goal surface pads by
    // sidePad, so cells this close already share their surfaces.
    const trigger = 2 * (goalSidePad(this.policy) - 25);
    const cells = [...new Set([...this.present].map((label) => this.goalOf.get(label)!))]
      .map((goal) => {
        const members = [...this.present].filter((label) => this.goalOf.get(label) === goal);
        return {
          goal,
          members,
          layer0: Math.min(...members.map((label) => this.layers.get(label)!)),
          layer1: Math.max(...members.map((label) => this.layers.get(label)!)),
          x0: Math.min(...members.map((label) => this.xs.get(label)! - this.geometry(label).w / 2)) - 25,
          x1: Math.max(...members.map((label) => this.xs.get(label)! + this.geometry(label).w / 2)) + 25,
        };
      })
      .sort((a, b) => a.x0 - b.x0 || compareText(a.goal, b.goal));
    const placed: typeof cells = [];
    for (const cell of cells) {
      let left = cell.x0;
      for (const prior of placed) {
        const sharesRows = prior.layer0 <= cell.layer1 + 1 && cell.layer0 <= prior.layer1 + 1;
        if (sharesRows && cell.x0 < prior.x1 + trigger) left = Math.max(left, prior.x1 + goalGap);
      }
      const delta = left - cell.x0;
      if (delta !== 0) {
        for (const label of cell.members) this.xs.set(label, this.xs.get(label)! + delta);
        this.tenantOf.get(cell.goal)!.horizontalOffset += delta;
        cell.x0 += delta;
        cell.x1 += delta;
      }
      placed.push(cell);
    }
  }

  /** Persist the final position produced by every placement-affecting pass. */
  capturePlacedOffsets(): void {
    for (const label of this.present) {
      const goal = this.goalOf.get(label)!;
      this.offsetOf.set(label, this.xs.get(label)! - this.goalX(goal));
    }
  }

  ensureVerticalOrigin(rowPitch: number, maxLayer: number): void {
    if (this.verticalOrigin === null) this.verticalOrigin = (maxLayer + 1) * rowPitch;
  }

  ensureHorizontalOrigin(minimumNodeX: number, minimumGoalX: number): void {
    if (this.horizontalOrigin === null) {
      this.horizontalOrigin = VIEW_X_PAD - Math.min(minimumNodeX, minimumGoalX);
    }
  }

  serialize(): HierarchyFoldStateV2 {
    const columns: HierarchyColumnStateV2[] = this.columns.map((column) => ({
      id: column.id,
      width: column.width,
      tenants: column.tenants.map((tenant): HierarchyTenantStateV2 => ({
        goalId: tenant.goal,
        horizontalOffset: tenant.horizontalOffset,
        layer0: tenant.layer0,
        layer1: tenant.layer1,
        foundedAtMs: tenant.foundedAtMs,
        lastActiveAtMs: tenant.lastActiveAtMs,
      })),
    }));
    const frames: HierarchyFrameStateV2[] = [...this.framesByGoal.values()].flat().map((frame) => ({
      key: frame.persistenceKey,
      goalId: frame.goal,
      relativeX: frame.x0,
      width: frame.width,
      layer0: frame.layer0,
      layer1: frame.layer1,
      foundedAtMs: frame.foundedAtMs,
      memberLabels: [...(this.frameMembers.get(frame.key) ?? [])].sort(compareText),
    })).sort((a, b) => compareText(a.key, b.key));
    return {
      version: 2,
      policy: { ...this.policy },
      sourceHierarchyIdentity: this.sourceIdentity,
      revision: this.stateRevision + (this.insertedBatchCount > 0 ? 1 : 0),
      nextColumnId: this.nextColumnId,
      processedBatchKeys: [...this.processedBatchKeys].sort(compareText),
      columns,
      westColumnIds: [...this.westColumnIds].sort((a, b) => a - b),
      anchorColumnById: Object.fromEntries(
        [...this.anchorColumnById].sort(([a], [b]) => a - b).map(([id, anchor]) => [String(id), anchor]),
      ),
      frames,
      nodeOffsets: Object.fromEntries([...this.offsetOf].sort(([a], [b]) => compareText(a, b))),
      verticalOrigin: this.verticalOrigin!,
      horizontalOrigin: this.horizontalOrigin!,
      edgeTensions: Object.fromEntries([...this.tension].sort(([a], [b]) => compareText(a, b))),
    };
  }
}

function buildStructure(
  fold: AddressSpaceFold,
  maxLayer: number,
  rowPitch: number,
): {
  rowPitch: number;
  maxLayer: number;
  stages: UnshiftedStage[];
  goals: UnshiftedGoal[];
} {
  const yOf = (label: string): number => fold.verticalOrigin! - fold.layers.get(label)! * rowPitch;
  const hasDependents = new Set<string>();
  for (const node of fold.input.nodes) {
    for (const dependency of node.dependencies) if (fold.present.has(dependency)) hasDependents.add(dependency);
  }
  const stages: UnshiftedStage[] = [...fold.framesByGoal.values()].flat()
    .map((frame): UnshiftedStage | null => {
      const members = (fold.frameMembers.get(frame.key) ?? []).filter((label) => fold.present.has(label));
      if (members.length === 0) return null;
      const core: HierarchyRect = {
        x0: Math.min(...members.map((label) => fold.xs.get(label)! - fold.geometry(label).w / 2)),
        x1: Math.max(...members.map((label) => fold.xs.get(label)! + fold.geometry(label).w / 2)),
        y0: Math.min(...members.map((label) => yOf(label) - fold.geometry(label).h / 2)),
        y1: Math.max(...members.map((label) => yOf(label) + fold.geometry(label).h / 2)),
      };
      const piece: HierarchyRect = {
        x0: core.x0 - STAGE_X_PAD,
        x1: core.x1 + STAGE_X_PAD,
        y0: core.y0 - STAGE_TERMINAL_BAY - STAGE_HEADER_HEIGHT,
        y1: core.y1 + STAGE_TERMINAL_BAY,
      };
      return {
        frame,
        members: [...members].sort(compareText),
        layer0: Math.min(...members.map((label) => fold.layers.get(label)!)),
        layer1: Math.max(...members.map((label) => fold.layers.get(label)!)),
        leafCount: members.filter((label) => !hasDependents.has(label)).length,
        surface: surfaceOf([piece]),
      };
    })
    .filter((stage): stage is UnshiftedStage => stage !== null)
    .sort((a, b) => compareText(a.frame.key, b.frame.key));
  const stageByGoal = new Map<string, UnshiftedStage[]>();
  for (const stage of stages) {
    pushMapValue(stageByGoal, stage.frame.goal, stage);
  }
  const sidePad = goalSidePad(fold.policy);
  const topBypass = Math.max(28, fold.policy.routingSpacing);
  const goals: UnshiftedGoal[] = [...new Set([...fold.present].map((label) => fold.goalOf.get(label)!))]
    .sort(compareText)
    .map((goal): UnshiftedGoal => {
      const members = [...fold.present].filter((label) => fold.goalOf.get(label) === goal).sort(compareText);
      const ownStages = stageByGoal.get(goal) ?? [];
      const contentX0 = ownStages.length > 0
        ? Math.min(...ownStages.map((stage) => stage.surface.bounds.x0))
        : Math.min(...members.map((label) => fold.xs.get(label)! - fold.geometry(label).w / 2));
      const contentX1 = ownStages.length > 0
        ? Math.max(...ownStages.map((stage) => stage.surface.bounds.x1))
        : Math.max(...members.map((label) => fold.xs.get(label)! + fold.geometry(label).w / 2));
      const rawContentY0 = ownStages.length > 0
        ? Math.min(...ownStages.map((stage) => stage.surface.bounds.y0))
        : Math.min(...members.map((label) => yOf(label) - fold.geometry(label).h / 2));
      const contentY1 = ownStages.length > 0
        ? Math.max(...ownStages.map((stage) => stage.surface.bounds.y1))
        : Math.max(...members.map((label) => yOf(label) + fold.geometry(label).h / 2));
      const tenantBottom = fold.verticalOrigin! - fold.tenantOf.get(goal)!.layer0 * rowPitch + 46;
      const contentY0 = rawContentY0 - topBypass;
      const piece: HierarchyRect = {
        x0: contentX0 - sidePad,
        x1: contentX1 + sidePad,
        y0: contentY0 - GOAL_HEADER_HEIGHT,
        y1: Math.max(tenantBottom, contentY1) + 30,
      };
      return {
        id: goal,
        members,
        stageIds: ownStages.map((stage) => stage.frame.key).sort(compareText),
        layer0: Math.min(...members.map((label) => fold.layers.get(label)!)),
        layer1: Math.max(...members.map((label) => fold.layers.get(label)!)),
        leafCount: members.filter((label) => !hasDependents.has(label)).length,
        surface: surfaceOf([piece]),
        contentY0,
      };
    });
  return { rowPitch, maxLayer, stages, goals };
}

function assertSurfaceOwnership(
  stages: readonly UnshiftedStage[],
  goals: readonly UnshiftedGoal[],
  minimumGutter: number,
): void {
  const goalById = new Map(goals.map((goal) => [goal.id, goal]));
  for (const stage of stages) {
    const goal = goalById.get(stage.frame.goal);
    if (!goal) throw new Error(`Stage ${stage.frame.key} has no placed Goal ${stage.frame.goal}`);
    const a = stage.surface.bounds, b = goal.surface.bounds;
    if (a.x0 < b.x0 || a.x1 > b.x1 || a.y0 < b.y0 || a.y1 > b.y1) {
      throw new Error(`Stage ${stage.frame.key} is not contained by Goal ${stage.frame.goal}`);
    }
  }
  for (let i = 0; i < goals.length; i++) {
    for (let j = i + 1; j < goals.length; j++) {
      const a = goals[i].surface.bounds, b = goals[j].surface.bounds;
      if (Math.min(a.x1, b.x1) > Math.max(a.x0, b.x0) && Math.min(a.y1, b.y1) > Math.max(a.y0, b.y0)) {
        throw new Error(`Goal regions overlap: ${goals[i].id} and ${goals[j].id}`);
      }
    }
  }
  for (let i = 0; i < stages.length; i++) {
    for (let j = i + 1; j < stages.length; j++) {
      const a = stages[i].surface.bounds, b = stages[j].surface.bounds;
      const xOverlap = Math.min(a.x1, b.x1) - Math.max(a.x0, b.x0);
      const yOverlap = Math.min(a.y1, b.y1) - Math.max(a.y0, b.y0);
      if (yOverlap > 0) {
        const gap = a.x1 <= b.x0 ? b.x0 - a.x1 : b.x1 <= a.x0 ? a.x0 - b.x1 : -Infinity;
        if (gap < minimumGutter - 1e-6) {
          throw new Error(`Stage horizontal gutter failed: ${stages[i].frame.key} and ${stages[j].frame.key}`);
        }
      }
      if (xOverlap > 0) {
        const gap = a.y1 <= b.y0 ? b.y0 - a.y1 : b.y1 <= a.y0 ? a.y0 - b.y1 : -Infinity;
        if (gap < minimumGutter - 1e-6) {
          throw new Error(`Stage vertical gutter failed: ${stages[i].frame.key} and ${stages[j].frame.key}`);
        }
      }
    }
  }
}

function placeHierarchy(
  input: HierarchyLayoutInput,
  priorState: HierarchyFoldStateV2 | null,
  policy: HierarchyLayoutPolicyV1,
): HierarchyLayoutResult {
  if (input.nodes.length === 0) {
    const state: HierarchyFoldStateV2 = {
      version: 2,
      policy: { ...policy },
      sourceHierarchyIdentity: placementSourceIdentity(input),
      revision: 1,
      nextColumnId: 0,
      processedBatchKeys: [],
      columns: [],
      westColumnIds: [],
      anchorColumnById: {},
      frames: [],
      nodeOffsets: {},
      verticalOrigin: 0,
      horizontalOrigin: 0,
      edgeTensions: {},
    };
    return {
      schemaVersion: 1,
      layoutIdentity: `hierarchy-layout-v1:${stableHash([input.hierarchyIdentity, policy, []])}`,
      policy: { ...policy },
      state,
      nodes: new Map(),
      edgeTensions: new Map(),
      stages: [],
      goals: [],
      bounds: { x0: 0, y0: 0, x1: 0, y1: 0 },
      diagnostics: {
        coldReplay: true,
        reorganizedFromWarmFailure: false,
        insertedBatchCount: 0,
        nodeCount: 0,
        stageCount: 0,
        goalCount: 0,
        columnCount: 0,
        frameBumps: 0,
        tenantBumps: 0,
        pinBumps: 0,
        maxLayer: 0,
        rowPitch: ROWPITCH,
      },
    };
  }
  const fold = new AddressSpaceFold(input, policy);
  const restored = fold.tryRestore(priorState);
  fold.replayMissing();
  fold.pruneOrphanColumns();
  // Global consolidation is deliberately cold-only. Incremental insertion is
  // already allocated against every retained frame; compacting afterwards
  // would move established addresses and turn an ordinary refresh into the
  // explicit user-requested re-flow operation.
  if (!restored) fold.consolidate();
  else if (!fold.restoredExactSource || fold.insertedBatchCount > 0) {
    fold.finalizeFrameLayout(fold.insertedBatchCount === 0 && fold.restoredWithRemovals);
  }
  if (!fold.restoredExactSource || fold.insertedBatchCount > 0) {
    fold.solveAirGaps();
    if (!(fold.restoredWithRemovals && fold.insertedBatchCount === 0)) {
      fold.packStageCells();
      // Cold packing enforces both clearances outright. Warm packing places
      // only what was inserted, so the two repairs below are what hold the
      // gutter and the Goal separation for a pair neither pack can reach.
      if (!fold.coldReplay) fold.repairStageGutters();
      fold.packGoals();
      if (!fold.coldReplay) fold.repairGoalOverlaps();
    }
    // V2 state is captured only after every position-affecting pass. Restoring
    // an address therefore does not ask a changed neighborhood to rediscover a
    // previous node nudge or packed cell center.
    fold.capturePlacedOffsets();
  }
  const maxLayer = Math.max(...fold.layers.values());
  const largestCardHeight = Math.max(...[...fold.present].map((label) => fold.geometry(label).h));
  const minimumRowPitch = largestCardHeight + 2 * STAGE_TERMINAL_BAY + STAGE_HEADER_HEIGHT +
    Math.max(6, Math.min(28, fold.policy.routingSpacing));
  const rowPitch = Math.max(ROWPITCH + fold.policy.routingSpacing, minimumRowPitch);
  fold.ensureVerticalOrigin(rowPitch, maxLayer);
  const structure = buildStructure(fold, maxLayer, rowPitch);
  assertSurfaceOwnership(
    structure.stages,
    structure.goals,
    Math.max(6, Math.min(28, policy.routingSpacing)),
  );
  const minimumNodeX = Math.min(...[...fold.present].map((label) => fold.xs.get(label)! - fold.geometry(label).w / 2));
  const minimumGoalX = Math.min(...structure.goals.map((goal) => goal.surface.bounds.x0 - GOAL_VIEW_HALO));
  fold.ensureHorizontalOrigin(minimumNodeX, minimumGoalX);
  const shiftX = fold.horizontalOrigin!;
  const state = fold.serialize();
  const nodes = new Map<string, HierarchyPlacedNode>();
  for (const label of [...fold.present].sort(compareText)) {
    const geometry = fold.geometry(label);
    const frame = fold.frameOf.get(label)!;
    nodes.set(label, {
      label,
      x: fold.xs.get(label)! + shiftX,
      y: fold.verticalOrigin! - fold.layers.get(label)! * structure.rowPitch,
      width: geometry.w,
      height: geometry.h,
      lines: [...geometry.lines],
      layer: fold.layers.get(label)!,
      goalId: fold.goalOf.get(label) === NONE_GOAL ? null : fold.goalOf.get(label)!,
      stageId: frame.persistenceKey,
    });
  }
  const stages: HierarchyPlacedStage[] = structure.stages.map((stage) => {
    const metadata = fold.stageByKey.get(stage.frame.key);
    const surface = shiftedSurface(stage.surface, shiftX);
    return {
      id: stage.frame.persistenceKey,
      presentationId: stage.frame.key,
      goalId: stage.frame.goal === NONE_GOAL ? null : stage.frame.goal,
      title: metadata
        ? stageTitle(metadata.handle)
        : stage.frame.key.replace(/^loose:/, "Loose stage "),
      state: metadata?.state ?? "",
      memberLabels: stage.members,
      layer0: stage.layer0,
      layer1: stage.layer1,
      leafCount: stage.leafCount,
      surface,
      headerBounds: {
        x0: surface.bounds.x0,
        y0: surface.bounds.y0,
        x1: surface.bounds.x1,
        y1: surface.bounds.y0 + STAGE_HEADER_OVERLAY_HEIGHT,
      },
    };
  });
  const goals: HierarchyPlacedGoal[] = structure.goals.map((goal) => {
    const metadata = fold.goalById.get(goal.id);
    const surface = shiftedSurface(goal.surface, shiftX);
    return {
      id: goal.id,
      title: goal.id === NONE_GOAL ? "Untargeted results" : (metadata?.label ?? goal.id),
      state: metadata?.state ?? "",
      stageIds: (fold.framesByGoal.get(goal.id) ?? [])
        .filter((frame) => goal.stageIds.includes(frame.key))
        .map((frame) => frame.persistenceKey)
        .sort(compareText),
      memberLabels: goal.members,
      layer0: goal.layer0,
      layer1: goal.layer1,
      leafCount: goal.leafCount,
      surface,
      headerBounds: {
        x0: surface.bounds.x0,
        y0: surface.bounds.y0,
        x1: surface.bounds.x1,
        y1: goal.contentY0,
      },
    };
  });
  const allBounds = [
    ...[...nodes.values()].map((node): HierarchyRect => ({
      x0: node.x - node.width / 2,
      y0: node.y - node.height / 2,
      x1: node.x + node.width / 2,
      y1: node.y + node.height / 2,
    })),
    ...goals.map((goal) => goal.surface.bounds),
  ];
  const bounds = boundsOf(allBounds);
  const identityCore = {
    policy,
    nodes: [...nodes.values()].map((node) => [node.label, node.x, node.y, node.layer, node.stageId]),
    stages: stages.map((stage) => [stage.id, stage.goalId, stage.memberLabels, stage.surface.pieces]),
    goals: goals.map((goal) => [goal.id, goal.stageIds, goal.memberLabels, goal.surface.pieces]),
  };
  const diagnostics: HierarchyLayoutDiagnostics = {
    coldReplay: fold.coldReplay,
    reorganizedFromWarmFailure: false,
    insertedBatchCount: fold.insertedBatchCount,
    nodeCount: nodes.size,
    stageCount: stages.length,
    goalCount: goals.length,
    columnCount: fold.columns.length,
    frameBumps: fold.frameBumps,
    tenantBumps: fold.tenantBumps,
    pinBumps: fold.pinBumps,
    maxLayer: structure.maxLayer,
    rowPitch: structure.rowPitch,
  };
  return {
    schemaVersion: 1,
    layoutIdentity: `hierarchy-layout-v1:${stableHash(identityCore)}`,
    policy: { ...policy },
    state,
    nodes,
    edgeTensions: fold.tension,
    stages,
    goals,
    bounds,
    diagnostics,
  };
}

/**
 * A persisted address space can drift out of its own geometry between the
 * moment it was written and the moment it is replayed. Placement then owes
 * the caller a map rather than the assertion that found the drift: replay the
 * hierarchy cold, which allocates every address afresh, and report the
 * reorganization so the viewer can say so once. The assertion that fired
 * travels with it: a reorganization the operator can see but not read is a
 * symptom without a cause.
 */
export function buildHierarchyLayout(
  input: HierarchyLayoutInput,
  priorState: HierarchyFoldStateV2 | null = null,
  policy: HierarchyLayoutPolicyV1 = DEFAULT_HIERARCHY_LAYOUT_POLICY,
): HierarchyLayoutResult {
  if (!priorState) return placeHierarchy(input, null, policy);
  try {
    return placeHierarchy(input, priorState, policy);
  } catch (error) {
    const cold = placeHierarchy(input, null, policy);
    const warmFailureMessage = error instanceof Error ? error.message : String(error);
    return {
      ...cold,
      diagnostics: { ...cold.diagnostics, reorganizedFromWarmFailure: true, warmFailureMessage },
    };
  }
}
