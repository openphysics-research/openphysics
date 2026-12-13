/** CSS-pixel orientation labels for the visible portions of hierarchy surfaces.
 * No layout or viewport-centre ownership is inferred here: rectangle unions
 * are the exact placer geometry, including concave gaps. */
import { hierarchyTitleSize, hierarchyTitleWorldSize } from "./hierarchyEmphasis";
import { humanizeLabel } from "../../labels";
import type { HierarchyRect, HierarchySurface } from "./hierarchyTypes";

export interface ViewportInsets { right: number; bottom?: number }
export interface ViewportContextSource {
  kind: "goal" | "stage";
  id: string;
  title: string;
  surface: Pick<HierarchySurface, "pieces">;
  headerBounds: HierarchyRect;
}
export interface ViewportContextItem extends ViewportContextSource {
  text: string;
  width: number;
  /** Original Canvas title width per font pixel, for fit/readability checks. */
  titleUnits: number;
  /** Exact union strips, compiled once from source pieces at scene install. */
  bands: Array<{ y0: number; y1: number; intervals: Array<[number, number]> }>;
}
export interface ViewportContextLabel {
  kind: "goal" | "stage";
  id: string;
  text: string;
  bounds: HierarchyRect;
}
export interface ViewportContextResult {
  labels: ViewportContextLabel[];
  /** Intersecting surfaces whose useful label has no collision-free space. */
  overflow: Array<Pick<ViewportContextLabel, "kind" | "id" | "text">>;
}
export const CONTEXT_LABEL_HEIGHT = 24;
const MARGIN = 8;
const GAP = 4;
const MAX_LABELS = 12;
const compareText = (a: string, b: string): number => a < b ? -1 : a > b ? 1 : 0;

/** Run at scene publication, never on a camera frame. The renderer supplies
 * real font metrics; tests can supply deterministic measurements. */
export function prepareViewportContext(
  sources: readonly ViewportContextSource[],
  measure: (text: string, kind: "goal" | "stage") => number,
): ViewportContextItem[] {
  return sources.map((source) => {
    const title = source.kind === "goal" ? source.title.trim() : humanizeLabel(source.title);
    const text = title || source.id;
    const titleWidth = measure(text, source.kind);
    return { ...source, text, width: Math.min(260, Math.ceil(titleWidth) + 20),
      titleUnits: title ? titleWidth / hierarchyTitleSize(source.kind) : 0, bands: unionBands(source.surface.pieces) };
  }).sort((a, b) => Number(a.kind === "stage") - Number(b.kind === "stage") || compareText(a.id, b.id));
}

const intersection = (a: HierarchyRect, b: HierarchyRect): HierarchyRect | null => {
  const r = { x0: Math.max(a.x0, b.x0), y0: Math.max(a.y0, b.y0),
    x1: Math.min(a.x1, b.x1), y1: Math.min(a.y1, b.y1) };
  return r.x1 > r.x0 && r.y1 > r.y0 ? r : null;
};
const transform = (r: HierarchyRect, zoom: number, pan: { x: number; y: number }): HierarchyRect => ({
  x0: r.x0 * zoom + pan.x, y0: r.y0 * zoom + pan.y,
  x1: r.x1 * zoom + pan.x, y1: r.y1 * zoom + pan.y,
});
const contains = (outer: HierarchyRect, inner: HierarchyRect): boolean =>
  inner.x0 >= outer.x0 && inner.y0 >= outer.y0 && inner.x1 <= outer.x1 && inner.y1 <= outer.y1;

/** Union intervals for a horizontal slice. Adjacent source rectangles are
 * merged, so a label may cross an internal piece seam but never a contour. */
function intervalsAt(pieces: readonly HierarchyRect[], y: number): Array<[number, number]> {
  const intervals = pieces.filter((p) => p.y0 <= y && p.y1 >= y)
    .map((p): [number, number] => [p.x0, p.x1]).sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const merged: Array<[number, number]> = [];
  for (const interval of intervals) {
    const last = merged.at(-1);
    if (last && interval[0] <= last[1]) last[1] = Math.max(last[1], interval[1]);
    else merged.push([...interval]);
  }
  return merged;
}

/** Adjacent equal slices collapse at publication; long containers therefore
 * cost one rectangle per visible contour run, rather than one per member. */
function unionBands(pieces: readonly HierarchyRect[]): ViewportContextItem["bands"] {
  const cuts = [...new Set(pieces.flatMap((p) => [p.y0, p.y1]))].sort((a, b) => a - b);
  const bands: ViewportContextItem["bands"] = [];
  for (let i = 1; i < cuts.length; i++) {
    const intervals = intervalsAt(pieces, (cuts[i - 1] + cuts[i]) / 2);
    if (!intervals.length) continue;
    const previous = bands.at(-1);
    if (previous?.y1 === cuts[i - 1] && previous.intervals.length === intervals.length &&
      previous.intervals.every((interval, j) => interval[0] === intervals[j][0] && interval[1] === intervals[j][1])) {
      previous.y1 = cuts[i];
    } else bands.push({ y0: cuts[i - 1], y1: cuts[i], intervals });
  }
  return bands;
}
function commonIntervals(a: Array<[number, number]>, b: Array<[number, number]>): Array<[number, number]> {
  const result: Array<[number, number]> = [];
  let i = 0, j = 0;
  while (i < a.length && j < b.length) {
    const x0 = Math.max(a[i][0], b[j][0]), x1 = Math.min(a[i][1], b[j][1]);
    if (x1 > x0) result.push([x0, x1]);
    if (a[i][1] < b[j][1]) i++; else j++;
  }
  return result;
}

/** A complete strip must be covered throughout its height. Checking every
 * rectangle boundary also handles holes formed by a union of many pieces. */
function stripsAt(pieces: readonly HierarchyRect[], y0: number): Array<[number, number]> {
  const y1 = y0 + CONTEXT_LABEL_HEIGHT;
  const cuts = [...new Set([y0, y1, ...pieces.flatMap((p) => [p.y0, p.y1])
    .filter((y) => y > y0 && y < y1)])].sort((a, b) => a - b);
  let common: Array<[number, number]> | null = null;
  for (let i = 1; i < cuts.length; i++) {
    const intervals = intervalsAt(pieces, (cuts[i - 1] + cuts[i]) / 2);
    common = common === null ? intervals : commonIntervals(common, intervals);
    if (!common.length) break;
  }
  return common ?? [];
}

/** Bounds of the existing Canvas title, only when all of it remains readable. */
function readableTitleBounds(item: ViewportContextItem, camera: { zoom: number; pan: { x: number; y: number } }, viewport: HierarchyRect): HierarchyRect | null {
  const { zoom, pan } = camera;
  const header = transform(item.headerBounds, zoom, pan);
  const font = hierarchyTitleWorldSize(item.kind, zoom) * zoom;
  if (font < 10 || item.titleUnits <= 0) return null;
  const title = { x0: header.x0 + 10 * zoom, x1: header.x0 + 10 * zoom + item.titleUnits * font,
    y0: header.y0 + 18 * zoom - font, y1: header.y0 + 18 * zoom + 2 * zoom };
  return contains(header, title) && contains(viewport, title) ? title : null;
}

/** Subtract occupied text/control bounds from each fully covered surface strip. */
function availableStrips(pieces: readonly HierarchyRect[], y0: number, occupied: readonly HierarchyRect[]): Array<[number, number]> {
  const blockers = occupied.filter((bounds) => bounds.y0 - GAP < y0 + CONTEXT_LABEL_HEIGHT && bounds.y1 + GAP > y0)
    .map((bounds): [number, number] => [bounds.x0 - GAP, bounds.x1 + GAP]).sort((a, b) => a[0] - b[0]);
  const result: Array<[number, number]> = [];
  for (const [start, right] of stripsAt(pieces, y0)) {
    let left = start;
    for (const [x0, x1] of blockers) {
      if (x1 <= left) continue;
      if (x0 >= right) break;
      if (x0 > left) result.push([left, x0]);
      left = Math.max(left, x1);
      if (left >= right) break;
    }
    if (left < right) result.push([left, right]);
  }
  return result;
}

export function viewportContext(
  items: readonly ViewportContextItem[],
  camera: { zoom: number; pan: { x: number; y: number } },
  size: { width: number; height: number },
  insets: ViewportInsets = { right: 0 },
): ViewportContextResult {
  const initial = placeContext(items, camera, size, insets);
  // Reserve the disclosure only when it is needed, then place all attached
  // labels again so even the overflow control cannot cover one of them.
  return initial.overflow.length ? placeContext(items, camera, size, insets, contextOverflowBounds(size, insets)) : initial;
}

/** Narrow canvases put the disclosure above the minimap; wider ones use the
 * unobscured lower-right corner. The open menu grows toward available space. */
export function contextOverflowBounds(size: { width: number; height: number }, insets: ViewportInsets): HierarchyRect {
  const right = size.width - Math.max(0, insets.right) - MARGIN;
  const y0 = right < 376 ? MARGIN : size.height - Math.max(0, insets.bottom ?? 0) - MARGIN - CONTEXT_LABEL_HEIGHT;
  return { x0: Math.max(MARGIN, right - 200), x1: right, y0, y1: y0 + CONTEXT_LABEL_HEIGHT };
}

function placeContext(
  items: readonly ViewportContextItem[],
  camera: { zoom: number; pan: { x: number; y: number } },
  size: { width: number; height: number },
  insets: ViewportInsets,
  disclosure?: HierarchyRect,
): ViewportContextResult {
  const result: ViewportContextResult = { labels: [], overflow: [] };
  if (!Number.isFinite(camera.zoom) || camera.zoom <= 0) return result;
  const viewport: HierarchyRect = { x0: MARGIN, y0: MARGIN,
    x1: size.width - Math.max(0, insets.right) - MARGIN,
    y1: size.height - Math.max(0, insets.bottom ?? 0) - MARGIN };
  if (viewport.x1 <= viewport.x0 || viewport.y1 <= viewport.y0) return result;
  // Reserve every readable title before placing any replacement, including
  // titles later in the stable item order. Replacements cannot cover them.
  const readableTitles = new Map<ViewportContextItem, HierarchyRect>();
  for (const item of items) {
    const bounds = readableTitleBounds(item, camera, viewport);
    if (bounds) readableTitles.set(item, bounds);
  }
  const occupied = [...readableTitles.values(), ...(disclosure ? [disclosure] : [])];
  for (const item of items) {
    const pieces = item.bands.flatMap((band) => band.intervals.map(([x0, x1]) =>
      intersection(transform({ x0, x1, y0: band.y0, y1: band.y1 }, camera.zoom, camera.pan), viewport)))
      .filter((p): p is HierarchyRect => p !== null);
    if (!pieces.length || readableTitles.has(item)) continue;
    const hidden = { kind: item.kind, id: item.id, text: item.text };
    const minWidth = Math.min(80, item.width);
    if (!pieces.some((piece) => piece.x1 - piece.x0 >= minWidth)) { result.overflow.push(hidden); continue; }
    if (result.labels.length >= MAX_LABELS) { result.overflow.push(hidden); continue; }
    // A placement changes feasibility only at a piece or occupied edge.
    // These finite candidates avoid any pixel-by-pixel scan.
    const ys = [...new Set([...pieces.flatMap((p) => [p.y0, p.y1 - CONTEXT_LABEL_HEIGHT]),
      ...occupied.map((bounds) => bounds.y1 + GAP)])]
      .filter((y) => y >= viewport.y0 && y + CONTEXT_LABEL_HEIGHT <= viewport.y1).sort((a, b) => a - b);
    let placed = false;
    for (const y0 of ys) {
      for (const [left, right] of availableStrips(pieces, y0, occupied)) {
        const width = Math.min(item.width, right - left);
        if (width < minWidth) continue;
        const bounds = { x0: left, y0, x1: left + width, y1: y0 + CONTEXT_LABEL_HEIGHT };
        result.labels.push({ ...hidden, bounds });
        occupied.push(bounds);
        placed = true;
        break;
      }
      if (placed) break;
    }
    if (!placed) result.overflow.push(hidden);
  }
  return result;
}
