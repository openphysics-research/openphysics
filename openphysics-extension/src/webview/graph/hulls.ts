/**
 * Cluster/target hulls: per-stratum extents interpolated across member-free
 * strata (the wash hugs the thread instead of boxing the canvas), map-painted
 * color slots over visually adjacent bands, and the soft staircase outline.
 *
 * Executable references: generate_mock.py (band_extents, map painting) and
 * graph-probe-template.html (bandPath). Renderer-agnostic; the outline is SVG
 * path data, which canvas consumes via Path2D.
 */

export interface Extent {
  layer: number;
  x0: number;
  x1: number;
}

function round1(v: number): number {
  return Math.round(v * 10) / 10;
}

export function bandExtents(
  members: readonly string[],
  layerOf: (label: string) => number,
  xOf: (label: string) => number,
  halfWidthOf: (label: string) => number,
  pad: number,
): Extent[] {
  const perLayer = new Map<number, string[]>();
  for (const m of members) {
    const l = layerOf(m);
    const row = perLayer.get(l);
    if (row) row.push(m);
    else perLayer.set(l, [m]);
  }
  const ls = [...perLayer.keys()].sort((a, b) => a - b);
  const known = new Map<number, [number, number]>();
  for (const l of ls) {
    const row = perLayer.get(l)!;
    known.set(l, [
      Math.min(...row.map((m) => xOf(m) - halfWidthOf(m))) - pad,
      Math.max(...row.map((m) => xOf(m) + halfWidthOf(m))) + pad,
    ]);
  }
  const out: Extent[] = [];
  for (let l = ls[0]; l <= ls[ls.length - 1]; l++) {
    const exact = known.get(l);
    if (exact) {
      out.push({ layer: l, x0: round1(exact[0]), x1: round1(exact[1]) });
    } else {
      const lo = Math.max(...ls.filter((k) => k < l));
      const hi = Math.min(...ls.filter((k) => k > l));
      const t = (l - lo) / (hi - lo);
      const [lo0, lo1] = known.get(lo)!;
      const [hi0, hi1] = known.get(hi)!;
      out.push({ layer: l, x0: round1(lo0 + (hi0 - lo0) * t), x1: round1(lo1 + (hi1 - lo1) * t) });
    }
  }
  return out;
}

/**
 * Map painting: 3-coloring over bands whose layer spans sit within one
 * stratum of each other, preferring the least-recently-used allowed color.
 */
export function assignColorSlots(
  regions: ReadonlyArray<{ id: string; extents: readonly Extent[] }>,
): Map<string, number> {
  const spans = new Map<string, [number, number]>();
  for (const r of regions) {
    spans.set(r.id, [r.extents[0].layer, r.extents[r.extents.length - 1].layer]);
  }
  const slots = new Map<string, number>();
  const useCount = new Map<number, number>([[1, 0], [2, 0], [3, 0]]);
  const ordered = [...regions].sort((a, b) => spans.get(a.id)![0] - spans.get(b.id)![0]);
  for (const r of ordered) {
    const [a0, a1] = spans.get(r.id)!;
    const used = new Set<number>();
    for (const other of regions) {
      if (other === r) continue;
      const slot = slots.get(other.id);
      if (slot === undefined) continue;
      const [b0, b1] = spans.get(other.id)!;
      if (!(b1 + 1 < a0 || a1 + 1 < b0)) used.add(slot);
    }
    let allowed = [1, 2, 3].filter((i) => !used.has(i));
    if (allowed.length === 0) allowed = [1, 2, 3];
    let best = allowed[0];
    for (const i of allowed) {
      if (useCount.get(i)! < useCount.get(best)!) best = i;
    }
    slots.set(r.id, best);
    useCount.set(best, useCount.get(best)! + 1);
  }
  return slots;
}

function mergeRuns(vals: number[], keep: (a: number, b: number) => number): number[] {
  const out = vals.slice();
  for (let i = 1; i < out.length; i++) {
    if (Math.abs(out[i] - out[i - 1]) < 16) out[i] = out[i - 1] = keep(out[i], out[i - 1]);
  }
  for (let i = out.length - 2; i >= 0; i--) {
    if (Math.abs(out[i] - out[i + 1]) < 16) out[i] = keep(out[i], out[i + 1]);
  }
  return out;
}

function roundedClosed(pts: Array<[number, number]>, r: number): string {
  const n = pts.length;
  const parts: string[] = [];
  for (let i = 0; i < n; i++) {
    const p0 = pts[(i + n - 1) % n];
    const p1 = pts[i];
    const p2 = pts[(i + 1) % n];
    const l1 = Math.hypot(p1[0] - p0[0], p1[1] - p0[1]) || 1;
    const l2 = Math.hypot(p2[0] - p1[0], p2[1] - p1[1]) || 1;
    const r1 = Math.min(r, l1 * 0.45);
    const r2 = Math.min(r, l2 * 0.45);
    const a = [p1[0] - ((p1[0] - p0[0]) / l1) * r1, p1[1] - ((p1[1] - p0[1]) / l1) * r1];
    const b = [p1[0] + ((p2[0] - p1[0]) / l2) * r2, p1[1] + ((p2[1] - p1[1]) / l2) * r2];
    parts.push(
      `${i ? "L" : "M"} ${a[0].toFixed(1)} ${a[1].toFixed(1)} Q ${p1[0].toFixed(1)} ${p1[1].toFixed(1)} ${b[0].toFixed(1)} ${b[1].toFixed(1)}`,
    );
  }
  return parts.join(" ") + " Z";
}

/**
 * The soft staircase outline: near-equal widths coalesce, steps land on
 * stratum midlines, every corner gets a fillet. `yLayer` maps a stratum to
 * its render-y (bottom-up transform lives with the caller).
 */
export function bandOutlinePath(
  ext: readonly Extent[],
  yLayer: (layer: number) => number,
  rowPitch: number,
): string {
  const yTop = (l: number) => yLayer(l) - rowPitch * 0.52;
  const yBot = (l: number) => yLayer(l) + rowPitch * 0.4;
  const layers = ext.map((e) => e.layer);
  const lefts = mergeRuns(ext.map((e) => e.x0), Math.min);
  const rights = mergeRuns(ext.map((e) => e.x1), Math.max);
  const midY = (i: number) => (yLayer(layers[i]) + yLayer(layers[i + 1])) / 2;
  const pts: Array<[number, number]> = [];
  pts.push([lefts[0], yBot(layers[0])]);
  for (let i = 1; i < layers.length; i++) {
    if (Math.abs(lefts[i] - lefts[i - 1]) > 0.5) {
      pts.push([lefts[i - 1], midY(i - 1)], [lefts[i], midY(i - 1)]);
    }
  }
  pts.push([lefts[layers.length - 1], yTop(layers[layers.length - 1])]);
  pts.push([rights[layers.length - 1], yTop(layers[layers.length - 1])]);
  for (let i = layers.length - 1; i > 0; i--) {
    if (Math.abs(rights[i] - rights[i - 1]) > 0.5) {
      pts.push([rights[i], midY(i - 1)], [rights[i - 1], midY(i - 1)]);
    }
  }
  pts.push([rights[0], yBot(layers[0])]);
  return roundedClosed(pts, 20);
}
