/**
 * Minimap: status-colored node dots, lightweight hierarchy context, the live
 * viewport rectangle, and click-to-jump. Pure canvas drawing over scene data —
 * the caller owns the camera and feeds the visible graph-space rect.
 */

import { Scene } from "./scene";
import type { HierarchyCanvasTokens } from "./hierarchyCanvas";

export const MINIMAP_W = 150;
export const MINIMAP_H = 170;
const PAD = 8;

export interface MinimapCamera {
  /** Visible graph-space rectangle. */
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

export interface MinimapWorldBounds {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

export interface MinimapTransform {
  scale: number;
  /** Canvas coordinate of world x/y = 0 after the world-origin shift. */
  ox: number;
  oy: number;
}

/**
 * These fields are intentionally structural. Scene is being extended by the
 * live hierarchy renderer at the same time as this module, so the minimap
 * remains buildable during that transition and with old scene snapshots.
 */
type MinimapScene = Scene & {
  bounds?: unknown;
  hierarchy?: unknown;
};

interface MinimapSurface {
  bounds?: unknown;
  pieces?: unknown;
  outlines?: unknown;
}

interface MinimapHierarchyRecord {
  surface?: unknown;
  headerBounds?: unknown;
}

interface MinimapHierarchy {
  bounds?: unknown;
  goals?: unknown;
  stages?: unknown;
}

/**
 * Direct-call fallback for old harnesses that do not yet pass the shared
 * hierarchy palette. The live adapter always supplies its resolved object;
 * these neutral values deliberately do not inspect the generic token map.
 */
const DEFAULT_HIERARCHY_TOKENS: HierarchyCanvasTokens = {
  goalFill: "#8899aa33",
  stageFill: "#8899aa44",
  goalOutline: "#8899aa",
  stageOutline: "#8899aa",
  goalHeaderFill: "#8899aa66",
  stageHeaderFill: "#8899aa66",
  goalHeaderStroke: "#8899aa",
  stageHeaderStroke: "#8899aa",
  goalLabel: "#8899aa",
  stageLabel: "#8899aa",
};

interface MinimapPoint {
  x: number;
  y: number;
}

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null;

const isRect = (value: unknown): value is MinimapWorldBounds => {
  if (!isObject(value)) return false;
  const { x0, y0, x1, y1 } = value;
  return (
    typeof x0 === "number" &&
    Number.isFinite(x0) &&
    typeof y0 === "number" &&
    Number.isFinite(y0) &&
    typeof x1 === "number" &&
    Number.isFinite(x1) &&
    typeof y1 === "number" &&
    Number.isFinite(y1) &&
    x1 >= x0 &&
    y1 >= y0
  );
};

const isPoint = (value: unknown): value is MinimapPoint => {
  if (!isObject(value)) return false;
  return (
    typeof value.x === "number" &&
    Number.isFinite(value.x) &&
    typeof value.y === "number" &&
    Number.isFinite(value.y)
  );
};

const copyRect = (rect: MinimapWorldBounds): MinimapWorldBounds => ({ ...rect });

function includeRect(into: MinimapWorldBounds, value: unknown): void {
  if (!isRect(value)) return;
  into.x0 = Math.min(into.x0, value.x0);
  into.y0 = Math.min(into.y0, value.y0);
  into.x1 = Math.max(into.x1, value.x1);
  into.y1 = Math.max(into.y1, value.y1);
}

function includePoint(into: MinimapWorldBounds, value: unknown): void {
  if (!isPoint(value)) return;
  into.x0 = Math.min(into.x0, value.x);
  into.y0 = Math.min(into.y0, value.y);
  into.x1 = Math.max(into.x1, value.x);
  into.y1 = Math.max(into.y1, value.y);
}

function hierarchyOf(scene: Scene): MinimapHierarchy | null {
  const hierarchy = (scene as MinimapScene).hierarchy;
  return isObject(hierarchy) ? (hierarchy as MinimapHierarchy) : null;
}

function recordsOf(value: unknown): MinimapHierarchyRecord[] {
  if (!Array.isArray(value)) return [];
  return value.filter(isObject) as MinimapHierarchyRecord[];
}

function surfaceOf(record: MinimapHierarchyRecord): MinimapSurface | null {
  return isObject(record.surface) ? (record.surface as MinimapSurface) : null;
}

/**
 * Return the complete world extent available to the minimap.
 *
 * A Scene supplies `bounds`, which is the authoritative complete extent.
 * If that field is not available during the hierarchy migration, exact
 * hierarchy surfaces, headers, and node boxes provide a transitional source
 * of bounds. Draft metadata does not contribute canvas geometry.
 */
export function minimapWorldBounds(scene: Scene): MinimapWorldBounds {
  const source = scene as MinimapScene;
  const hierarchy = hierarchyOf(scene);
  const explicit = isRect(source.bounds) ? source.bounds : null;
  const hierarchyBounds = hierarchy && isRect(hierarchy.bounds) ? hierarchy.bounds : null;

  let result: MinimapWorldBounds;
  if (explicit) {
    result = copyRect(explicit);
  } else if (hierarchyBounds) {
    result = copyRect(hierarchyBounds);
  } else {
    // Older scenes without geometry use the graph's own origin and dimensions.
    result = {
      x0: 0,
      y0: 0,
      x1: Math.max(1, scene.width),
      y1: Math.max(0, scene.height),
    };
  }

  // An explicit Scene bounds object is already assembled by the scene owner;
  // do not silently change its camera contract by deriving a second extent.
  // The union below is only the safe transition path while that field is
  // absent.
  if (hierarchy && !explicit) {
    includeRect(result, hierarchy.bounds);
    for (const record of [...recordsOf(hierarchy.goals), ...recordsOf(hierarchy.stages)]) {
      const surface = surfaceOf(record);
      includeRect(result, surface?.bounds);
      includeRect(result, record.headerBounds);
      if (surface && Array.isArray(surface.pieces)) {
        for (const piece of surface.pieces) includeRect(result, piece);
      }
      // Outlines are the exact source geometry. Include their points as a
      // defensive measure for older hierarchy payloads that omitted bounds.
      if (surface && Array.isArray(surface.outlines)) {
        for (const outline of surface.outlines) {
          if (!isObject(outline) || !Array.isArray(outline.points)) continue;
          for (const point of outline.points) includePoint(result, point);
        }
      }
    }
  }

  // Scene nodes can briefly lead or lag hierarchy placement during a live
  // delta. Their actual boxes should therefore remain visible once either of
  // the new geometry surfaces is present.
  if (!explicit && hierarchy) {
    for (const node of scene.nodes.values()) {
      if (![node.x, node.y, node.w, node.h].every(Number.isFinite)) continue;
      includeRect(result, {
        x0: node.x - node.w / 2,
        y0: node.y - node.h / 2,
        x1: node.x + node.w / 2,
        y1: node.y + node.h / 2,
      });
    }
  }

  // Avoid a zero-size scale while preserving the real coordinate origin.
  if (result.x1 < result.x0) result.x1 = result.x0;
  if (result.y1 < result.y0) result.y1 = result.y0;
  return result;
}

export function minimapTransform(scene: Scene): MinimapTransform {
  const bounds = minimapWorldBounds(scene);
  const worldW = Math.max(1, bounds.x1 - bounds.x0);
  const worldH = Math.max(1, bounds.y1 - bounds.y0);
  const scale = Math.min((MINIMAP_W - 2 * PAD) / worldW, (MINIMAP_H - 2 * PAD) / worldH);
  return {
    scale,
    // Translate the lower-left world origin into the padded minimap box. This
    // is the part the old transform could not do for negative/nonzero bounds.
    ox: PAD - bounds.x0 * scale,
    oy: PAD - bounds.y0 * scale,
  };
}

export function toWorld(scene: Scene, mx: number, my: number): { x: number; y: number } {
  const t = minimapTransform(scene);
  return { x: (mx - t.ox) / t.scale, y: (my - t.oy) / t.scale };
}

function mapRect(t: MinimapTransform, rect: MinimapWorldBounds): MinimapWorldBounds {
  return {
    x0: t.ox + rect.x0 * t.scale,
    y0: t.oy + rect.y0 * t.scale,
    x1: t.ox + rect.x1 * t.scale,
    y1: t.oy + rect.y1 * t.scale,
  };
}

function drawSurfacePieces(
  ctx: CanvasRenderingContext2D,
  t: MinimapTransform,
  surface: MinimapSurface,
): void {
  if (!Array.isArray(surface.pieces)) return;
  for (const rawPiece of surface.pieces) {
    if (!isRect(rawPiece)) continue;
    const piece = mapRect(t, rawPiece);
    ctx.fillRect(piece.x0, piece.y0, piece.x1 - piece.x0, piece.y1 - piece.y0);
  }
}

function drawSurfaceOutlines(
  ctx: CanvasRenderingContext2D,
  t: MinimapTransform,
  surface: MinimapSurface,
): void {
  if (!Array.isArray(surface.outlines)) return;
  for (const rawOutline of surface.outlines) {
    if (!isObject(rawOutline) || !Array.isArray(rawOutline.points)) continue;
    const points = rawOutline.points.filter(isPoint);
    if (points.length < 2) continue;
    ctx.beginPath();
    ctx.moveTo(t.ox + points[0].x * t.scale, t.oy + points[0].y * t.scale);
    for (const point of points.slice(1)) {
      ctx.lineTo(t.ox + point.x * t.scale, t.oy + point.y * t.scale);
    }
    ctx.closePath();
    ctx.stroke();
  }
}

function drawHierarchyContext(
  ctx: CanvasRenderingContext2D,
  t: MinimapTransform,
  hierarchy: MinimapHierarchy | null,
  hierarchyTokens: HierarchyCanvasTokens,
): void {
  if (!hierarchy) return;
  const goals = recordsOf(hierarchy.goals);
  const stages = recordsOf(hierarchy.stages);
  const drawRecords = (records: MinimapHierarchyRecord[]): void => {
    for (const record of records) {
      const surface = surfaceOf(record);
      if (surface) drawSurfacePieces(ctx, t, surface);
    }
  };
  const outlineRecords = (records: MinimapHierarchyRecord[]): void => {
    for (const record of records) {
      const surface = surfaceOf(record);
      if (surface) drawSurfaceOutlines(ctx, t, surface);
    }
  };
  const headerRecords = (records: MinimapHierarchyRecord[]): void => {
    for (const record of records) {
      if (!isRect(record.headerBounds)) continue;
      const header = mapRect(t, record.headerBounds);
      ctx.fillRect(header.x0, header.y0, header.x1 - header.x0, header.y1 - header.y0);
      ctx.strokeRect(header.x0, header.y0, header.x1 - header.x0, header.y1 - header.y0);
    }
  };

  // Match the hierarchy renderer's semantic z-order: Goal fill, Stage fill,
  // Goal contour, Stage contour, then headers. Nodes are painted by the caller
  // after this function, so the context never obscures node status dots.
  ctx.globalAlpha = 1;
  ctx.fillStyle = hierarchyTokens.goalFill;
  drawRecords(goals);
  ctx.fillStyle = hierarchyTokens.stageFill;
  drawRecords(stages);

  ctx.globalAlpha = 1;
  ctx.lineWidth = 1;
  ctx.strokeStyle = hierarchyTokens.goalOutline;
  outlineRecords(goals);
  ctx.strokeStyle = hierarchyTokens.stageOutline;
  outlineRecords(stages);

  ctx.globalAlpha = 1;
  ctx.fillStyle = hierarchyTokens.goalHeaderFill;
  ctx.strokeStyle = hierarchyTokens.goalHeaderStroke;
  headerRecords(goals);
  ctx.fillStyle = hierarchyTokens.stageHeaderFill;
  ctx.strokeStyle = hierarchyTokens.stageHeaderStroke;
  headerRecords(stages);
  ctx.globalAlpha = 1;
}

export function drawMinimap(
  ctx: CanvasRenderingContext2D,
  scene: Scene,
  camera: MinimapCamera,
  tokens: Record<string, string>,
  ratio: number,
  /** Resolved once by the adapter and shared with the hierarchy underlay. */
  hierarchyTokens: HierarchyCanvasTokens = DEFAULT_HIERARCHY_TOKENS,
): void {
  const t = minimapTransform(scene);
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, MINIMAP_W, MINIMAP_H);
  ctx.fillStyle = tokens["--canvas"] ?? "#222";
  ctx.globalAlpha = 0.92;
  ctx.fillRect(0, 0, MINIMAP_W, MINIMAP_H);
  ctx.globalAlpha = 1;
  ctx.strokeStyle = tokens["--edge"] ?? "#888";
  ctx.strokeRect(0.5, 0.5, MINIMAP_W - 1, MINIMAP_H - 1);

  drawHierarchyContext(ctx, t, hierarchyOf(scene), hierarchyTokens);

  for (const n of scene.nodes.values()) {
    ctx.fillStyle = n.flagged
      ? tokens["--bad"]
      : n.status === "provisional"
        ? tokens["--warm"]
        : tokens["--ok"];
    ctx.globalAlpha = 1;
    ctx.beginPath();
    ctx.arc(t.ox + n.x * t.scale, t.oy + n.y * t.scale, 1.6, 0, Math.PI * 2);
    ctx.fill();
  }
  ctx.strokeStyle = tokens["--ink"] ?? "#ddd";
  ctx.lineWidth = 1;
  ctx.globalAlpha = 1;
  ctx.strokeRect(
    t.ox + camera.x0 * t.scale,
    t.oy + camera.y0 * t.scale,
    (camera.x1 - camera.x0) * t.scale,
    (camera.y1 - camera.y0) * t.scale,
  );
}
