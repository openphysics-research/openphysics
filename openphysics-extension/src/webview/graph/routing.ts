/**
 * Sockets and edge routing: canonical one-socket-per-side,
 * twin-tension cubics with vertical end tangents, and the air-gap solver —
 * no foreign curve may pass within R_AIR of a connection dot. Tension search
 * reshapes curves without moving dots (monotone); a node nudge inside the
 * lane band is the rare fallback.
 *
 * Executable reference: generate_mock.py (routing section). Renderer-agnostic.
 */

import { CAP, ROWPITCH } from "./fold";

export const R_AIR = 9;
export const TENSION_DEFAULT: readonly [number, number] = [0.42, 0.42];
export const MENU: ReadonlyArray<readonly [number, number]> = [
  [0.42, 0.42], [0.28, 0.6], [0.6, 0.28], [0.2, 0.78], [0.78, 0.2],
  [0.3, 0.42], [0.42, 0.3], [0.55, 0.55], [0.72, 0.42], [0.42, 0.72],
  [0.24, 0.24], [0.72, 0.72], [0.15, 0.9], [0.9, 0.15],
];
/** Edges spanning ≥ SPAN_GUARD strata reshape only within these
 *  near-symmetric pairs — extreme asymmetry across a multi-strata drop
 *  throws page-length sags that clip boxes and flatten socket entries. */
export const MENU_MILD: ReadonlyArray<readonly [number, number]> = [
  [0.42, 0.42], [0.28, 0.6], [0.6, 0.28], [0.55, 0.55], [0.24, 0.24],
];
export const SPAN_GUARD = 3;
/** Same-stratum clearance required before a nudge may land (spec constant). */
export const NUDGE_CLEAR = 20;
export const DOT_R = 4.5;
const PORT_BUCKET_SIZE = 16;

export interface RoutingNode {
  label: string;
  x: number;
  layer: number;
  w: number;
  h: number;
  hasDeps: boolean;
  hasDependents: boolean;
  /** Lane base (slot × LANE_PITCH); nudges are clamped to ±CAP around it. */
  laneCenter: number;
}

export interface RoutingScene {
  maxLayer: number;
  nodes: Map<string, RoutingNode>;
  /** [child, dep] pairs; list order drives solver determinism. */
  edges: Array<[string, string]>;
}

export type EdgeKind = "cont" | "branch" | "ref";
export type Point = [number, number];

interface CubicSampleSpec {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  c1x: number;
  c1y: number;
  c2x: number;
  c2y: number;
  steps: number;
}

export const edgeKey = (child: string, dep: string): string => `${child}→${dep}`;

export function yCenter(scene: RoutingScene, layer: number): number {
  return (scene.maxLayer + 1) * ROWPITCH - layer * ROWPITCH;
}

/** Top socket: departures (node is a dependency). Bottom: arrivals. */
export function socketY(scene: RoutingScene, node: RoutingNode, side: "top" | "bottom"): number {
  return yCenter(scene, node.layer) + (side === "top" ? -node.h / 2 : node.h / 2);
}

export function sampleEdge(
  scene: RoutingScene,
  child: string,
  dep: string,
  tension: ReadonlyMap<string, readonly [number, number]>,
  xOverride?: ReadonlyMap<string, number>,
): Point[] {
  const spec = edgeSampleSpec(scene, child, dep, tension, xOverride);
  const out: Point[] = [];
  for (let i = 0; i <= spec.steps; i++) out.push(cubicPoint(spec, i / spec.steps));
  return out;
}

function edgeSampleSpec(
  scene: RoutingScene,
  child: string,
  dep: string,
  tension: ReadonlyMap<string, readonly [number, number]>,
  xOverride?: ReadonlyMap<string, number>,
): CubicSampleSpec {
  const cn = scene.nodes.get(child)!;
  const dn = scene.nodes.get(dep)!;
  const x1 = xOverride?.get(dep) ?? dn.x;
  const y1 = socketY(scene, dn, "top");
  const x2 = xOverride?.get(child) ?? cn.x;
  const y2 = socketY(scene, cn, "bottom");
  const steps = Math.max(24, Math.trunc(Math.hypot(x2 - x1, y2 - y1) / 12));
  const [tb, tt] = tension.get(edgeKey(child, dep)) ?? TENSION_DEFAULT;
  return {
    x1,
    y1,
    x2,
    y2,
    c1x: x1,
    c1y: y1 - Math.max(24, (y1 - y2) * tb),
    c2x: x2,
    c2y: y2 + Math.max(24, (y1 - y2) * tt),
    steps,
  };
}

function cubicPoint(spec: CubicSampleSpec, t: number): Point {
  const mt = 1 - t;
  const mt2 = mt * mt;
  const t2 = t * t;
  return [
    mt2 * mt * spec.x1 + 3 * mt2 * t * spec.c1x + 3 * mt * t2 * spec.c2x + t2 * t * spec.x2,
    mt2 * mt * spec.y1 + 3 * mt2 * t * spec.c1y + 3 * mt * t2 * spec.c2y + t2 * t * spec.y2,
  ];
}

interface Port {
  kind: "top" | "bot";
  owner: string;
  px: number;
  py: number;
}
type PortBuckets = Map<number, Map<number, Port[]>>;

export interface AirGapResult {
  tension: Map<string, readonly [number, number]>;
  /** Final x per node after any nudges (full map, unchanged nodes included). */
  xs: Map<string, number>;
  violationsBefore: number;
  violationsAfter: number;
  /** Violation count after each sweep; must be non-increasing. */
  sweepTrace: number[];
}

export function solveAirGaps(
  scene: RoutingScene,
  initialTension?: ReadonlyMap<string, readonly [number, number]>,
): AirGapResult {
  const labels = [...scene.nodes.keys()].sort();
  const xs = new Map<string, number>();
  for (const l of labels) xs.set(l, scene.nodes.get(l)!.x);
  const tension = new Map<string, readonly [number, number]>(initialTension ?? []);

  const allPorts = (): Port[] => {
    const pts: Port[] = [];
    for (const l of labels) {
      const n = scene.nodes.get(l)!;
      if (n.hasDependents) pts.push({ kind: "top", owner: l, px: xs.get(l)!, py: socketY(scene, n, "top") });
      if (n.hasDeps) pts.push({ kind: "bot", owner: l, px: xs.get(l)!, py: socketY(scene, n, "bottom") });
    }
    return pts;
  };

  const countViolations = (): number => {
    // R_AIR < PORT_BUCKET_SIZE, so the 3×3 neighboring cells cover every hit
    // exactly while excluding horizontally remote sockets.
    let count = 0;
    const buckets = portBuckets();
    for (const [child, dep] of scene.edges) {
      const hit = new Set<Port>();
      const spec = edgeSampleSpec(scene, child, dep, tension, xs);
      for (let index = 0; index <= spec.steps; index++) {
        const [qx, qy] = cubicPoint(spec, index / spec.steps);
        const bx = Math.round(qx / PORT_BUCKET_SIZE);
        const by = Math.round(qy / PORT_BUCKET_SIZE);
        for (let yIndex = by - 1; yIndex <= by + 1; yIndex++) {
          const row = buckets.get(yIndex);
          if (!row) continue;
          for (let xIndex = bx - 1; xIndex <= bx + 1; xIndex++) {
            for (const port of row.get(xIndex) ?? []) {
              if (port.owner === child || port.owner === dep) continue;
              if ((qx - port.px) ** 2 + (qy - port.py) ** 2 < R_AIR ** 2) {
                hit.add(port);
              }
            }
          }
        }
      }
      count += hit.size;
    }
    return count;
  };

  const portBuckets = (): PortBuckets => {
    const buckets: PortBuckets = new Map();
    for (const port of allPorts()) {
      const yIndex = Math.round(port.py / PORT_BUCKET_SIZE);
      const xIndex = Math.round(port.px / PORT_BUCKET_SIZE);
      let row = buckets.get(yIndex);
      if (!row) {
        row = new Map();
        buckets.set(yIndex, row);
      }
      const bucket = row.get(xIndex);
      if (bucket) bucket.push(port);
      else row.set(xIndex, [port]);
    }
    return buckets;
  };

  const ownGrazes = (child: string, dep: string, buckets: PortBuckets): Port[] => {
    const seen = new Set<Port>();
    const spec = edgeSampleSpec(scene, child, dep, tension, xs);
    for (let index = 0; index <= spec.steps; index++) {
      const [qx, qy] = cubicPoint(spec, index / spec.steps);
      const bx = Math.round(qx / PORT_BUCKET_SIZE);
      const by = Math.round(qy / PORT_BUCKET_SIZE);
      for (let yIndex = by - 1; yIndex <= by + 1; yIndex++) {
        const row = buckets.get(yIndex);
        if (!row) continue;
        for (let xIndex = bx - 1; xIndex <= bx + 1; xIndex++) {
          for (const port of row.get(xIndex) ?? []) {
            if (port.owner === child || port.owner === dep) continue;
            if ((qx - port.px) ** 2 + (qy - port.py) ** 2 < R_AIR ** 2) {
              seen.add(port);
            }
          }
        }
      }
    }
    return [...seen].sort((a, b) =>
      a.kind !== b.kind ? (a.kind < b.kind ? -1 : 1) : a.owner < b.owner ? -1 : 1,
    );
  };

  const layerOk = (label: string, cand: number): boolean => {
    const n = scene.nodes.get(label)!;
    for (const m of labels) {
      if (m === label) continue;
      const other = scene.nodes.get(m)!;
      if (other.layer !== n.layer) continue;
      if (Math.abs(cand - xs.get(m)!) < n.w / 2 + other.w / 2 + NUDGE_CLEAR) return false;
    }
    return true;
  };

  const violationsBefore = countViolations();
  const sweepTrace: number[] = [];
  for (let sweep = 0; sweep < 6; sweep++) {
    let buckets = portBuckets();
    const bad = scene.edges.filter(([c, d]) => ownGrazes(c, d, buckets).length > 0);
    if (bad.length === 0) break;
    let progress = false;
    for (const [c, d] of bad) {
      const key = edgeKey(c, d);
      const base = tension.get(key) ?? TENSION_DEFAULT;
      const span = scene.nodes.get(c)!.layer - scene.nodes.get(d)!.layer;
      const menu = span >= SPAN_GUARD ? MENU_MILD : MENU;
      let bestK = ownGrazes(c, d, buckets).length;
      let bestT: readonly [number, number] | null = null;
      for (const t of menu) {
        tension.set(key, t);
        const k = ownGrazes(c, d, buckets).length;
        if (k < bestK) {
          bestK = k;
          bestT = t;
        }
        if (k === 0) break;
      }
      tension.set(key, bestT ?? base);
      progress = progress || bestT !== null;
    }
    buckets = portBuckets();
    for (const [c, d] of scene.edges) {
      for (const port of ownGrazes(c, d, buckets)) {
        const spec = edgeSampleSpec(scene, c, d, tension, xs);
        let ex = spec.x1;
        let bestDy = Infinity;
        for (let index = 0; index <= spec.steps; index++) {
          const [qx, qy] = cubicPoint(spec, index / spec.steps);
          const dy = Math.abs(qy - port.py);
          if (dy < bestDy) {
            bestDy = dy;
            ex = qx;
          }
        }
        const owner = scene.nodes.get(port.owner)!;
        if (Math.abs(xs.get(port.owner)! - ex) >= R_AIR + 3) continue;
        const cands = [ex + R_AIR + 4, ex - R_AIR - 4].sort(
          (a, b) => Math.abs(a - xs.get(port.owner)!) - Math.abs(b - xs.get(port.owner)!),
        );
        for (const raw of cands) {
          const clamped =
            owner.laneCenter + Math.max(-CAP, Math.min(CAP, raw - owner.laneCenter));
          if (
            Math.abs(clamped - ex) >= R_AIR + 3 &&
            layerOk(port.owner, clamped) &&
            Math.abs(clamped - xs.get(port.owner)!) > 1
          ) {
            xs.set(port.owner, clamped);
            progress = true;
            break;
          }
        }
      }
    }
    sweepTrace.push(countViolations());
    if (!progress) break;
  }
  return {
    tension,
    xs,
    violationsBefore,
    violationsAfter: countViolations(),
    sweepTrace,
  };
}

/**
 * Edge classes: cont — consecutive in-strand chain members; branch —
 * a strand's first node citing its primary parent; ref — everything else,
 * same-strand skip citations included.
 */
export function edgeKinds(
  edges: ReadonlyArray<readonly [string, string]>,
  strandIdxOf: ReadonlyMap<string, number>,
  strandFirstNode: ReadonlyMap<number, string>,
  primParent: ReadonlyMap<string, string>,
  strandPosOf: ReadonlyMap<string, number>,
): Map<string, EdgeKind> {
  const out = new Map<string, EdgeKind>();
  for (const [a, b] of edges) {
    const sa = strandIdxOf.get(a);
    const sb = strandIdxOf.get(b);
    let kind: EdgeKind;
    if (sa !== undefined && sa === sb) {
      // consecutive chain members only — a same-strand skip citation runs
      // through its own lane and reads as a reference, not the spine
      kind = strandPosOf.get(a)! - strandPosOf.get(b)! === 1 ? "cont" : "ref";
    } else if (primParent.get(a) === b && sa !== undefined && strandFirstNode.get(sa) === a) {
      kind = "branch";
    } else {
      kind = "ref";
    }
    out.set(edgeKey(a, b), kind);
  }
  return out;
}
