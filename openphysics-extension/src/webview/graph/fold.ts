/**
 * The chronological fold: layout as a fold over project history, not a pure
 * function of the current graph.
 *
 * A node's thread membership and lean are frozen when it is created; lanes are
 * append-only; layering and same-stratum separation are the only passes that
 * re-run. This module must reproduce the reference layout exactly on the
 * checked-in fixture (src/test/fixtures/graph-fold.json).
 *
 * Renderer-agnostic: no DOM, no cytoscape.
 */

export const LANE_PITCH = 232;
export const CAP = 76;
export const ROWPITCH = 96;
export const ZIG = 28.0;
export const PULL = 0.3;
export const PULL_CLAMP = 44.0;
export const SEP_GAP = 24;
export const MIN_GAP = 18;
export const MONO = 6.4;
export const PADX = 11;

export interface FoldNodeInput {
  label: string;
  /** ISO timestamp; the fold's ordering key. */
  createdAt: string;
  deps: string[];
  /** paper_references nonempty — literature material. */
  lit: boolean;
}

export interface Strand {
  idx: number;
  /** Parent strand index, or null for trunk/literature roots. */
  parent: number | null;
  lit: boolean;
  start: number;
  end: number;
  /** Member labels in insertion order (drives the zig alternation). */
  nodes: string[];
}

/** Lane occupancy interval: [strandStart, strandEnd, strandIdx]. */
type LaneEntry = [number, number, number];

export interface NodeGeom {
  w: number;
  h: number;
  lines: string[];
}

export interface StageStat {
  stage: number;
  added: number;
  maxDx: number;
  meanDx: number;
  maxDl: number;
}

/** Serialized frozen state; layers, positions, and geometry are derived. */
export interface FoldStateJson {
  version: 1;
  strands: Strand[];
  /** laneOf[strandIdx] = lane slot. */
  laneOf: Record<number, number>;
  frozenOff: Record<string, number>;
  primParent: Record<string, string>;
  contChild: Record<string, string>;
  bumps: number;
  stage: number;
}

/** Label wrapped on `_` at ≤ 24 chars/line, ≤ 3 lines, middle-ellipsis beyond. */
export function wrapLabel(label: string): string[] {
  const toks = label.split("_");
  const lines: string[] = [];
  let cur = "";
  for (const t of toks) {
    const cand = cur === "" ? t : cur + "_" + t;
    if (cand.length <= 24 || cur === "") {
      cur = cand;
    } else {
      lines.push(cur);
      cur = t;
    }
  }
  lines.push(cur);
  if (lines.length > 3) {
    return [...lines.slice(0, 2), "…" + lines[lines.length - 1].slice(-22)];
  }
  return lines;
}

/** Matches Python round(x, 1); no exact .05 halves occur in the geometry. */
function round1(v: number): number {
  return Math.round(v * 10) / 10;
}

export function geomOf(label: string): NodeGeom {
  const lines = wrapLabel(label);
  const maxLine = Math.max(...lines.map((l) => l.length));
  return { w: round1(maxLine * MONO + 2 * PADX), h: 16 + 13 * lines.length, lines };
}

interface FoldNode extends FoldNodeInput {
  dependents: string[];
}

export class Fold {
  readonly nodes = new Map<string, FoldNode>();
  readonly strands: Strand[] = [];
  readonly lanes: LaneEntry[][] = [];
  readonly laneOf = new Map<number, number>();
  readonly strandOf = new Map<string, Strand>();
  readonly primParent = new Map<string, string>();
  readonly contChild = new Map<string, string>();
  readonly frozenOff = new Map<string, number>();
  readonly geom = new Map<string, NodeGeom>();
  layers = new Map<string, number>();
  xs = new Map<string, number>();
  readonly stageStats: StageStat[] = [];
  bumps = 0;
  stage = 0;
  /** Bumped by every mutation; lets scene assembly cache the routing solve. */
  revision = 0;
  private prevSnapshot: Map<string, { x: number; layer: number }> | null = null;

  get maxLayer(): number {
    let m = 0;
    for (const l of this.layers.values()) m = Math.max(m, l);
    return m;
  }

  /** Labels with no edges right now (rendered dimmer; they still hold a lane). */
  edgeless(): string[] {
    const out: string[] = [];
    for (const [label, n] of this.nodes) {
      if (n.deps.length === 0 && n.dependents.length === 0) out.push(label);
    }
    return out.sort();
  }

  private litPure(): Map<string, boolean> {
    const memo = new Map<string, boolean>();
    const walk = (label: string): boolean => {
      const known = memo.get(label);
      if (known !== undefined) return known;
      const n = this.nodes.get(label);
      if (!n) return false;
      memo.set(label, false); // cycle guard; the DAG contract makes this moot
      const pure = n.lit && n.deps.every((d) => !this.nodes.has(d) || walk(d));
      memo.set(label, pure);
      return pure;
    };
    for (const label of this.nodes.keys()) walk(label);
    return memo;
  }

  /**
   * Strata for the current node set: longest path, roots float to first
   * consumer, literature places as-late-as-possible, unconsumed shelf material
   * parks at the top frontier.
   */
  private computeLayers(): Map<string, number> {
    const lay = new Map<string, number>();
    const litpure = this.litPure();
    const walking = new Set<string>();
    const gl = (label: string): number => {
      const known = lay.get(label);
      if (known !== undefined) return known;
      if (walking.has(label)) return 0; // daemon guarantees a DAG; stay finite anyway
      walking.add(label);
      const n = this.nodes.get(label)!;
      const ds = n.deps.filter((d) => this.nodes.has(d));
      const v = ds.length === 0 ? 0 : 1 + Math.max(...ds.map(gl));
      walking.delete(label);
      lay.set(label, v);
      return v;
    };
    const labels = [...this.nodes.keys()].sort();
    for (const label of labels) gl(label);
    const depIn = new Map<string, string[]>();
    for (const label of labels) {
      depIn.set(label, this.nodes.get(label)!.dependents.filter((c) => this.nodes.has(c)));
    }
    for (const label of labels) {
      const consumers = depIn.get(label)!;
      if (this.nodes.get(label)!.deps.length === 0 && consumers.length > 0) {
        lay.set(label, Math.min(...consumers.map((c) => lay.get(c)!)) - 1);
      }
    }
    for (let pass = 0; pass < 3; pass++) {
      const shelfCandidates = labels
        .filter((l) => litpure.get(l))
        .sort((a, b) => lay.get(b)! - lay.get(a)! || (a < b ? -1 : 1));
      for (const n of shelfCandidates) {
        const opts = depIn
          .get(n)!
          .filter((c) => !(litpure.get(c) && depIn.get(c)!.length === 0))
          .map((c) => lay.get(c)! - 1);
        if (opts.length > 0) lay.set(n, Math.min(...opts));
      }
      for (const n of labels) {
        const node = this.nodes.get(n)!;
        if (litpure.get(n) && node.deps.length > 0 && depIn.get(n)!.length === 0) {
          const ds = node.deps.filter((d) => this.nodes.has(d));
          lay.set(n, Math.max(...ds.map((d) => lay.get(d)!)) + 1);
        }
      }
    }
    let anchoredTop = 0;
    for (const n of labels) {
      if (!(litpure.get(n) && depIn.get(n)!.length === 0)) {
        anchoredTop = Math.max(anchoredTop, lay.get(n)!);
      }
    }
    for (const n of labels) {
      const node = this.nodes.get(n)!;
      if (litpure.get(n) && depIn.get(n)!.length === 0 && node.deps.length === 0) {
        lay.set(n, anchoredTop + 1);
      }
    }
    return lay;
  }

  private laneFree(slot: number, s0: number, s1: number, skipIdx: number | null = null): boolean {
    return this.lanes[slot].every(
      ([a, b, idx]) => idx === skipIdx || !(s1 + 2 >= a && b + 2 >= s0),
    );
  }

  private allocLane(st: Strand): void {
    let cands: number[];
    if (st.parent !== null && this.laneOf.has(st.parent)) {
      const base = this.laneOf.get(st.parent)!;
      cands = [base + 1, base + 2, base + 3, base - 1, base + 4, base - 2].filter((c) => c >= 0);
      cands.push(this.lanes.length);
    } else if (st.lit) {
      cands = [];
      for (let c = this.lanes.length; c >= 0; c--) cands.push(c);
      cands.push(this.lanes.length);
    } else {
      cands = [];
      for (let c = 0; c <= this.lanes.length; c++) cands.push(c);
    }
    for (const slot of cands) {
      if (slot > this.lanes.length) continue;
      if (slot === this.lanes.length) this.lanes.push([]);
      if (this.laneFree(slot, st.start, st.end)) {
        this.lanes[slot].push([st.start, st.end, st.idx]);
        this.laneOf.set(st.idx, slot);
        return;
      }
    }
  }

  /** Re-home lane-mates that a growing strand now collides with. */
  private bumpCollisions(st: Strand): void {
    const slot = this.laneOf.get(st.idx)!;
    for (const [a, b, idx] of [...this.lanes[slot]]) {
      if (idx !== st.idx && st.end + 2 >= a && b + 2 >= st.start) {
        const other = this.strands[idx];
        this.lanes[slot] = this.lanes[slot].filter((e) => e[2] !== idx);
        this.allocLane(other);
        this.bumps += 1;
      }
    }
    this.lanes[slot] = this.lanes[slot].map((e) =>
      e[2] === st.idx ? ([st.start, st.end, st.idx] as LaneEntry) : e,
    );
  }

  /** Lane base + frozen lean for every node, then per-stratum separation. */
  private recomputePositions(): void {
    const labels = [...this.nodes.keys()].sort();
    const xs = new Map<string, number>();
    for (const n of labels) {
      xs.set(n, this.laneOf.get(this.strandOf.get(n)!.idx)! * LANE_PITCH + this.frozenOff.get(n)!);
    }
    const rowsByLayer = new Map<number, string[]>();
    for (const n of labels) {
      const l = this.layers.get(n)!;
      const row = rowsByLayer.get(l);
      if (row) row.push(n);
      else rowsByLayer.set(l, [n]);
    }
    for (const ns of rowsByLayer.values()) {
      ns.sort((a, b) => xs.get(a)! - xs.get(b)!);
      const desired = new Map(ns.map((n) => [n, xs.get(n)!]));
      for (let i = 0; i + 1 < ns.length; i++) {
        const a = ns[i];
        const b = ns[i + 1];
        const minxx = xs.get(a)! + this.geom.get(a)!.w / 2 + SEP_GAP + this.geom.get(b)!.w / 2;
        if (xs.get(b)! < minxx) xs.set(b, minxx);
      }
      for (let i = ns.length - 2; i >= 0; i--) {
        const a = ns[i];
        const b = ns[i + 1];
        const limit = xs.get(b)! - this.geom.get(b)!.w / 2 - SEP_GAP - this.geom.get(a)!.w / 2;
        xs.set(a, Math.min(Math.max(xs.get(a)!, desired.get(a)!), limit));
      }
    }
    this.xs = xs;
  }

  private snapshotStats(added: number): void {
    const snap = new Map<string, { x: number; layer: number }>();
    for (const [n, x] of this.xs) snap.set(n, { x, layer: this.layers.get(n)! });
    if (this.prevSnapshot) {
      const dx: number[] = [];
      const dl: number[] = [];
      for (const [n, prev] of this.prevSnapshot) {
        const cur = snap.get(n);
        if (!cur) continue;
        dx.push(Math.abs(cur.x - prev.x));
        dl.push(Math.abs(cur.layer - prev.layer));
      }
      const maxDx = dx.length ? Math.max(...dx) : 0;
      const meanDx = dx.length ? dx.reduce((s, v) => s + v, 0) / dx.length : 0;
      const maxDl = dl.length ? Math.max(...dl) : 0;
      this.stageStats.push({ stage: this.stage, added, maxDx, meanDx, maxDl });
    }
    this.prevSnapshot = snap;
  }

  /**
   * Fold one batch of newly created nodes in. Thread membership, lane, and
   * lean of every prior node stay frozen; only layers and separation re-run.
   */
  insertBatch(batch: FoldNodeInput[]): void {
    this.revision += 1;
    this.stage += 1;
    for (const input of batch) {
      this.nodes.set(input.label, { ...input, deps: [...input.deps], dependents: [] });
      this.geom.set(input.label, geomOf(input.label));
    }
    this.rebuildDependents();
    this.layers = this.computeLayers();
    const layers = this.layers;
    const sorted = [...batch].sort((p, q) => {
      if (p.createdAt !== q.createdAt) return p.createdAt < q.createdAt ? -1 : 1;
      const lp = layers.get(p.label)!;
      const lq = layers.get(q.label)!;
      if (lp !== lq) return lp - lq;
      return p.label < q.label ? -1 : 1;
    });
    for (const input of sorted) {
      const n = input.label;
      const ds = this.nodes.get(n)!.deps.filter((d) => this.nodes.has(d));
      if (ds.length > 0) {
        // frozen at creation: nearest stratum, least-cited at the time, label
        let best: string | null = null;
        let bestKey: [number, number, string] | null = null;
        for (const d of ds) {
          const cited = this.nodes.get(d)!.dependents.length;
          const key: [number, number, string] = [layers.get(n)! - layers.get(d)!, cited, d];
          if (
            bestKey === null ||
            key[0] < bestKey[0] ||
            (key[0] === bestKey[0] &&
              (key[1] < bestKey[1] || (key[1] === bestKey[1] && key[2] < bestKey[2])))
          ) {
            best = d;
            bestKey = key;
          }
        }
        this.primParent.set(n, best!);
      }
      const p = this.primParent.get(n);
      if (p !== undefined && !this.contChild.has(p) && this.strandOf.has(p)) {
        this.contChild.set(p, n);
        const st = this.strandOf.get(p)!;
        st.nodes.push(n);
        const oldEnd = st.end;
        st.end = Math.max(st.end, layers.get(n)!);
        if (st.end > oldEnd) this.bumpCollisions(st);
        this.strandOf.set(n, st);
      } else {
        const st: Strand = {
          idx: this.strands.length,
          parent: p !== undefined ? this.strandOf.get(p)!.idx : null,
          lit: input.lit && p === undefined,
          start: layers.get(n)!,
          end: layers.get(n)!,
          nodes: [n],
        };
        this.strands.push(st);
        this.allocLane(st);
        this.strandOf.set(n, st);
      }
    }
    // frozen lean, chosen against the world as it is at insertion
    for (const input of sorted) {
      const n = input.label;
      const node = this.nodes.get(n)!;
      const myCenter = this.laneOf.get(this.strandOf.get(n)!.idx)! * LANE_PITCH;
      const ext: number[] = [];
      for (const m of [...node.deps, ...node.dependents]) {
        const st = this.strandOf.get(m);
        if (!st) continue;
        const delta = this.laneOf.get(st.idx)! * LANE_PITCH - myCenter;
        if (Math.abs(delta) > 1) ext.push(delta);
      }
      const pull =
        ext.length > 0
          ? Math.max(
              -PULL_CLAMP,
              Math.min(PULL_CLAMP, PULL * (ext.reduce((s, v) => s + v, 0) / ext.length)),
            )
          : 0;
      const zig = this.strandOf.get(n)!.nodes.indexOf(n) % 2 === 1 ? ZIG : -ZIG;
      this.frozenOff.set(n, Math.max(-CAP, Math.min(CAP, pull + zig)));
    }
    this.recomputePositions();
    this.snapshotStats(batch.length);
  }

  /**
   * Remove nodes. Frozen assignments of everything else survive untouched;
   * layers and separation recompute. Emptied strands release their lane
   * interval so the slot can be reused.
   */
  removeNodes(labels: string[]): void {
    this.revision += 1;
    for (const label of labels) {
      const st = this.strandOf.get(label);
      this.nodes.delete(label);
      this.strandOf.delete(label);
      this.frozenOff.delete(label);
      this.primParent.delete(label);
      this.geom.delete(label);
      for (const [p, c] of [...this.contChild]) {
        if (p === label || c === label) this.contChild.delete(p);
      }
      if (st) {
        st.nodes = st.nodes.filter((n) => n !== label);
        if (st.nodes.length === 0) {
          const slot = this.laneOf.get(st.idx);
          if (slot !== undefined) {
            this.lanes[slot] = this.lanes[slot].filter((e) => e[2] !== st.idx);
          }
        }
      }
    }
    this.rebuildDependents();
    if (this.nodes.size === 0) {
      this.layers = new Map();
      this.xs = new Map();
      return;
    }
    this.layers = this.computeLayers();
    this.recomputePositions();
  }

  /**
   * Replace a node's dependency list. Strand, lane, and lean never revise
   * (re-flow is the consolidation); the strand interval grows to cover the
   * members' new strata, bumping lane-mates like any other growth.
   */
  setDependencies(label: string, deps: string[], rehome = false): void {
    const node = this.nodes.get(label);
    if (!node) return;
    this.revision += 1;
    const hadNoDeps = node.deps.length === 0;
    node.deps = [...deps];
    this.rebuildDependents();
    this.layers = this.computeLayers();
    const st = this.strandOf.get(label);
    // rehome (callers reconciling mint-time stable-filtering only): a solo
    // parentless strand whose node just gained its first dependencies was
    // placed against empty knowledge — the node was minted ahead of its
    // still-prenode deps and parked as if edgeless. Without re-freezing, the
    // layer recompute floats it to the top of that far lane with nothing
    // beneath it. Hand-added first edges keep the no-teleport rule by
    // leaving the flag unset.
    const foldDeps = node.deps.filter((d) => this.nodes.has(d));
    if (
      rehome &&
      hadNoDeps &&
      foldDeps.length > 0 &&
      st &&
      st.parent === null &&
      st.nodes.length === 1 &&
      st.nodes[0] === label
    ) {
      this.rehome(label, st, foldDeps);
      this.recomputePositions();
      return;
    }
    if (st) {
      const memberLayers = st.nodes
        .filter((n) => this.layers.has(n))
        .map((n) => this.layers.get(n)!);
      if (memberLayers.length > 0) {
        const lo = Math.min(st.start, ...memberLayers);
        const hi = Math.max(st.end, ...memberLayers);
        if (lo < st.start || hi > st.end) {
          st.start = lo;
          st.end = hi;
          this.bumpCollisions(st);
        }
      }
    }
    this.recomputePositions();
  }

  /** Re-run the frozen placement (primary parent, join-or-found, lane, lean)
   *  for a node whose solo dependency-less strand just learned its real deps. */
  private rehome(label: string, solo: Strand, foldDeps: string[]): void {
    const layers = this.layers;
    const oldSlot = this.laneOf.get(solo.idx);
    if (oldSlot !== undefined) {
      this.lanes[oldSlot] = this.lanes[oldSlot].filter((e) => e[2] !== solo.idx);
    }
    // primary parent: nearest stratum, least-cited at the time, label
    let best: string | null = null;
    let bestKey: [number, number, string] | null = null;
    for (const d of foldDeps) {
      const cited = this.nodes.get(d)!.dependents.length;
      const key: [number, number, string] = [layers.get(label)! - layers.get(d)!, cited, d];
      if (
        bestKey === null ||
        key[0] < bestKey[0] ||
        (key[0] === bestKey[0] &&
          (key[1] < bestKey[1] || (key[1] === bestKey[1] && key[2] < bestKey[2])))
      ) {
        best = d;
        bestKey = key;
      }
    }
    const p = best!;
    this.primParent.set(label, p);
    const parentStrand = this.strandOf.get(p);
    if (parentStrand && !this.contChild.has(p)) {
      // join: the node becomes the parent's continuation
      solo.nodes = [];
      this.contChild.set(p, label);
      parentStrand.nodes.push(label);
      const oldEnd = parentStrand.end;
      parentStrand.end = Math.max(parentStrand.end, layers.get(label)!);
      if (parentStrand.end > oldEnd) this.bumpCollisions(parentStrand);
      this.strandOf.set(label, parentStrand);
    } else if (parentStrand) {
      // found: repurpose the solo strand as a branch beside the parent
      solo.parent = parentStrand.idx;
      solo.lit = false;
      solo.start = layers.get(label)!;
      solo.end = layers.get(label)!;
      this.laneOf.delete(solo.idx);
      this.allocLane(solo);
    } else {
      // no placed parent to anchor on — keep the solo strand, follow the layer
      solo.start = layers.get(label)!;
      solo.end = layers.get(label)!;
      return;
    }
    // frozen lean re-freezes against the world as of the edit
    const home = this.strandOf.get(label)!;
    const myCenter = this.laneOf.get(home.idx)! * LANE_PITCH;
    const node = this.nodes.get(label)!;
    const ext: number[] = [];
    for (const m of [...node.deps, ...node.dependents]) {
      const stm = this.strandOf.get(m);
      if (!stm) continue;
      const delta = this.laneOf.get(stm.idx)! * LANE_PITCH - myCenter;
      if (Math.abs(delta) > 1) ext.push(delta);
    }
    const pull =
      ext.length > 0
        ? Math.max(
            -PULL_CLAMP,
            Math.min(PULL_CLAMP, PULL * (ext.reduce((s, v) => s + v, 0) / ext.length)),
          )
        : 0;
    const zig = home.nodes.indexOf(label) % 2 === 1 ? ZIG : -ZIG;
    this.frozenOff.set(label, Math.max(-CAP, Math.min(CAP, pull + zig)));
  }

  private rebuildDependents(): void {
    for (const n of this.nodes.values()) n.dependents = [];
    for (const [label, n] of this.nodes) {
      for (const d of n.deps) {
        const dep = this.nodes.get(d);
        if (dep) dep.dependents.push(label);
      }
    }
  }

  serialize(): FoldStateJson {
    const laneOf: Record<number, number> = {};
    for (const [idx, slot] of this.laneOf) laneOf[idx] = slot;
    const frozenOff: Record<string, number> = {};
    for (const [n, v] of this.frozenOff) frozenOff[n] = v;
    const primParent: Record<string, string> = {};
    for (const [n, v] of this.primParent) primParent[n] = v;
    const contChild: Record<string, string> = {};
    for (const [n, v] of this.contChild) contChild[n] = v;
    return {
      version: 1,
      strands: this.strands.map((s) => ({ ...s, nodes: [...s.nodes] })),
      laneOf,
      frozenOff,
      primParent,
      contChild,
      bumps: this.bumps,
      stage: this.stage,
    };
  }

  /** Rebuild from frozen state + the current node inputs; positions derive. */
  static deserialize(state: FoldStateJson, nodes: FoldNodeInput[]): Fold {
    const fold = new Fold();
    for (const input of nodes) {
      fold.nodes.set(input.label, { ...input, deps: [...input.deps], dependents: [] });
      fold.geom.set(input.label, geomOf(input.label));
    }
    fold.rebuildDependents();
    for (const s of state.strands) fold.strands.push({ ...s, nodes: [...s.nodes] });
    for (const [idx, slot] of Object.entries(state.laneOf)) {
      fold.laneOf.set(Number(idx), slot);
    }
    for (const st of fold.strands) {
      const slot = fold.laneOf.get(st.idx);
      if (slot === undefined) continue;
      while (fold.lanes.length <= slot) fold.lanes.push([]);
      if (st.nodes.some((n) => fold.nodes.has(n))) {
        fold.lanes[slot].push([st.start, st.end, st.idx]);
      }
      for (const n of st.nodes) {
        if (fold.nodes.has(n)) fold.strandOf.set(n, st);
      }
    }
    for (const [n, v] of Object.entries(state.frozenOff)) {
      if (fold.nodes.has(n)) fold.frozenOff.set(n, v);
    }
    for (const [n, v] of Object.entries(state.primParent)) fold.primParent.set(n, v);
    for (const [n, v] of Object.entries(state.contChild)) fold.contChild.set(n, v);
    fold.bumps = state.bumps;
    fold.stage = state.stage;
    if (fold.nodes.size > 0) {
      fold.layers = fold.computeLayers();
      fold.recomputePositions();
    }
    return fold;
  }

  /**
   * Fold a full history. Batches default to created_at groups (nodes written
   * in one burst share a timestamp); pass explicit batches to reproduce a
   * recorded staging, e.g. the fixture's target stages.
   */
  static replay(nodes: FoldNodeInput[], batches?: string[][]): Fold {
    const fold = new Fold();
    if (batches) {
      const byLabel = new Map(nodes.map((n) => [n.label, n]));
      for (const batch of batches) {
        fold.insertBatch(batch.map((label) => byLabel.get(label)!));
      }
      return fold;
    }
    const sorted = [...nodes].sort((a, b) =>
      a.createdAt !== b.createdAt
        ? a.createdAt < b.createdAt
          ? -1
          : 1
        : a.label < b.label
          ? -1
          : 1,
    );
    let group: FoldNodeInput[] = [];
    for (const n of sorted) {
      if (group.length > 0 && group[0].createdAt !== n.createdAt) {
        fold.insertBatch(group);
        group = [];
      }
      group.push(n);
    }
    if (group.length > 0) fold.insertBatch(group);
    return fold;
  }
}
