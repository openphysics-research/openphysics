/**
 * Project one accepted native generation directly into the viewer Scene.
 * No Fold, hierarchy placement, routing solve, or persisted layout state is
 * constructed. The source arrays and geometry must belong to the same result.
 */
import type { HierarchyRect, HierarchySurface } from "./hierarchyTypes";
import { readFlagPresentation } from "../../flagView";
import type { NativeLayoutSnapshot, NativeSceneOrigin, NativeSourceNode } from "./nativeTypes";
import {
  paperKey,
  type ClusterPayload, type GraphPayloadNode, type Scene, type SceneNode,
  type SceneRegion, type TargetPayload,
} from "./scene";

export interface NativeSceneContext {
  nodes: GraphPayloadNode[];
  clusters: ClusterPayload[];
  targets: TargetPayload[];
}

const I64_MIN = -(1n << 63n);
const I64_MAX = (1n << 63n) - 1n;
const U64_MAX = (1n << 64n) - 1n;
const SAFE = BigInt(Number.MAX_SAFE_INTEGER);
const U32_MAX = 0xffffffff;
const encoder = new TextEncoder();
const decoder = new TextDecoder("utf-8", { ignoreBOM: true });

function check(condition: unknown, message: string): asserts condition {
  if (!condition) throw new Error(`Native layout: ${message}`);
}

function record(value: unknown): boolean {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function text(value: unknown): value is string { return typeof value === "string"; }
function nullableText(value: unknown): boolean { return value === null || text(value); }
function texts(value: unknown): value is string[] {
  return Array.isArray(value) && value.every(text);
}
function count(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0 && value <= U32_MAX;
}
function proposals(value: unknown): boolean {
  return Array.isArray(value) && value.every((id) => Number.isSafeInteger(id) && id > 0);
}
function staleProducts(value: unknown): boolean {
  return Array.isArray(value) && value.every((item) => record(item)
    && (item.uid === undefined || text(item.uid))
    && (item.label === undefined || nullableText(item.label))
    && text(item.label_snapshot) && (item.reason === "moved" || item.reason === "vanished"));
}

function id(value: unknown): asserts value is string {
  check(text(value) && value.length > 0 && !value.includes("\0"), "invalid stable ID");
  const bytes = encoder.encode(value);
  check(bytes.length <= 4096 && decoder.decode(bytes) === value, "invalid stable ID encoding or length");
}

function decimal(value: unknown, name: string): bigint {
  check(text(value) && value.length <= 20 && /^(0|-?[1-9][0-9]*)$/.test(value), `${name} must be a decimal integer string`);
  return BigInt(value);
}

function integer(value: unknown, name: string, unsigned = false): bigint {
  const result = decimal(value, name);
  check(unsigned ? result > 0n && result <= U64_MAX : result >= I64_MIN && result <= I64_MAX, `${name} is outside ${unsigned ? "u64" : "i64"}`);
  return result;
}

function safe(value: bigint, name: string): number {
  check(value >= -SAFE && value <= SAFE, `${name} exceeds the exact canvas integer range`);
  return Number(value);
}

function half(value: bigint, name: string): number {
  const result = Number(value) / 2;
  check(Number.isFinite(result) && BigInt(result * 2) === value, `${name} cannot be represented exactly`);
  return result;
}

function nodeMetadata(node: NativeSourceNode): void {
  check(record(node), "invalid node metadata");
  id(node.id); id(node.stage_id); id(node.goal_id);
  check(text(node.label) && node.label.length > 0 && text(node.status) && node.status !== "prenode"
    && text(node.description) && text(node.content_preview)
    && nullableText(node.review_state) && nullableText(node.flag_reason)
    && nullableText(node.flag_source_label) && nullableText(node.target_id)
    && (node.flag_inherited_from === undefined || nullableText(node.flag_inherited_from))
    && nullableText(node.created_at) && nullableText(node.updated_at)
    && typeof node.flagged === "boolean"
    && [null, "direct", "inherited"].includes(node.flag_source)
    && texts(node.dependencies) && texts(node.tags) && texts(node.paper_references)
    && proposals(node.pending_proposals), "invalid node semantic fields");
}

function surface(bounds: HierarchyRect): HierarchySurface {
  const { x0, y0, x1, y1 } = bounds;
  return { bounds, pieces: [{ ...bounds }], outlines: [{ points: [
    { x: x0, y: y0 }, { x: x1, y: y0 }, { x: x1, y: y1 }, { x: x0, y: y1 },
  ] }] };
}

function header(bounds: HierarchyRect, height: number): HierarchyRect {
  check(height <= bounds.y1 - bounds.y0, "header is taller than its container");
  return { ...bounds, y1: bounds.y0 + height };
}

/** Wrap readable words within the fixed native box; never change its geometry.
 * The adapter measures the resulting lines before making their labels visible. */
function lines(label: string, width: number, height: number): string[] {
  const columns = Math.floor((width - 24) / 7);
  const rows = Math.floor((height - 12) / 14);
  if (columns < 1 || rows < 1) return [];
  const chars = Array.from(label.replaceAll("_", " ").trim());
  const result: string[] = [];
  let start = 0;
  while (start < chars.length && result.length < rows) {
    if (chars.length - start <= columns) {
      result.push(chars.slice(start).join(""));
      break;
    }
    if (result.length + 1 === rows) {
      result.push(chars.slice(start, start + columns - 1).join("").trimEnd() + "…");
      break;
    }
    let end = start + columns;
    while (end > start && chars[end] !== " ") end--;
    if (end === start) end = start + columns;
    result.push(chars.slice(start, end).join(""));
    start = end;
    while (chars[start] === " ") start++;
  }
  return result;
}

function union(rects: readonly HierarchyRect[]): HierarchyRect {
  if (!rects.length) return { x0: 0, y0: 0, x1: 0, y1: 0 };
  const bounds = { ...rects[0] };
  for (const rect of rects) {
    bounds.x0 = Math.min(bounds.x0, rect.x0); bounds.y0 = Math.min(bounds.y0, rect.y0);
    bounds.x1 = Math.max(bounds.x1, rect.x1); bounds.y1 = Math.max(bounds.y1, rect.y1);
  }
  return bounds;
}

function range(members: readonly string[], nodes: ReadonlyMap<string, SceneNode>): { layer0: number; layer1: number } {
  let layer0 = Infinity, layer1 = 0;
  for (const label of members) {
    const layer = nodes.get(label)!.layer;
    layer0 = Math.min(layer0, layer); layer1 = Math.max(layer1, layer);
  }
  return { layer0: layer0 === Infinity ? 0 : layer0, layer1 };
}

/**
 * Native integer x/y stay BigInt until a common origin has been subtracted.
 * Every rectangle and wire uses x'=x-origin.x, y'=origin.y-y. Initially the
 * origin is minX/maxY; reusing a published scene's origin keeps unchanged native
 * points fixed as later generations grow leftward or upward. Empty geometry
 * does not choose an origin, but retains an explicitly supplied origin.
 * Context contributes only prenode/workbench and analytical cluster surfaces.
 */
export function buildNativeScene(snapshot: NativeLayoutSnapshot, context?: NativeSceneContext, origin?: NativeSceneOrigin): Scene {
  check(record(snapshot) && text(snapshot.status) && Number.isSafeInteger(snapshot.revision)
    && snapshot.revision >= 0 && typeof snapshot.updating === "boolean" && nullableText(snapshot.error), "invalid snapshot");
  const source = snapshot.scene, display = snapshot.geometry;
  check(record(source) && record(display) && source !== null && display !== null, "no paired source and geometry");
  const generation = integer(snapshot.generation, "generation", true);
  check(integer(display.generation, "display generation", true) === generation, "generation mismatch");
  check(record(snapshot.presentation), "missing accepted presentation metrics");
  const stageHeader = safe(integer(snapshot.presentation!.stage_header, "Stage header"), "Stage header");
  const goalHeader = safe(integer(snapshot.presentation!.goal_header, "Goal header"), "Goal header");
  check(stageHeader >= 0 && goalHeader >= 0, "negative header height");
  check(Array.isArray(source.nodes) && Array.isArray(source.stages) && Array.isArray(source.goals)
    && Array.isArray(source.edges) && Array.isArray(display.objects) && Array.isArray(display.points)
    && Array.isArray(display.edgeOffsets), "invalid source or geometry arrays");
  const counts = [display.nodeCount, display.stageCount, display.goalCount, display.edgeCount];
  check(counts.every(count) && counts.every((n, i) => n === [source.nodes, source.stages, source.goals, source.edges][i].length)
    && display.nodeCount + display.stageCount + display.goalCount + 1 <= U32_MAX
    && display.objects.length === display.nodeCount + display.stageCount + display.goalCount + 1
    && display.edgeOffsets.length === display.edgeCount + 1 && count(display.points.length), "count mismatch");

  const goalsById = new Map(source.goals.map((goal) => {
    check(record(goal), "invalid Goal metadata"); id(goal.id);
    check(nullableText(goal.target_id) && text(goal.label) && nullableText(goal.state)
      && typeof goal.active === "boolean" && typeof goal.unlisted === "boolean"
      && texts(goal.dependencies) && nullableText(goal.created_at) && nullableText(goal.updated_at), "invalid Goal semantic fields");
    check(!goal.unlisted || goal.target_id === null, "Unlisted Goal has an authored target");
    return [goal.id, goal] as const;
  }));
  const stagesById = new Map(source.stages.map((stage) => {
    check(record(stage), "invalid Stage metadata"); id(stage.id); id(stage.goal_id);
    check(nullableText(stage.uid) && nullableText(stage.handle) && text(stage.description)
      && nullableText(stage.state) && nullableText(stage.target_id) && typeof stage.unlisted === "boolean"
      && nullableText(stage.created_at) && nullableText(stage.updated_at) && nullableText(stage.resolved_at)
      && (stage.stale === undefined || typeof stage.stale === "boolean")
      && (stage.stale_products === undefined || staleProducts(stage.stale_products)), "invalid Stage semantic fields");
    check(stage.unlisted ? stage.handle === null && stage.uid === null : !!stage.handle && !!stage.uid,
      "invalid authored or Unlisted Stage identity");
    check(goalsById.has(stage.goal_id), "Stage references an unknown Goal");
    return [stage.id, stage] as const;
  }));
  const nodesById = new Map(source.nodes.map((node) => {
    nodeMetadata(node);
    check(stagesById.get(node.stage_id)?.goal_id === node.goal_id, "node parent mismatch");
    return [node.id, node] as const;
  }));
  check(goalsById.size === source.goals.length && stagesById.size === source.stages.length
    && nodesById.size === source.nodes.length && new Set(source.nodes.map((node) => node.label)).size === source.nodes.length,
    "duplicate source identity or label");

  const boxes = display.objects.map((box, index) => {
    check(record(box) && typeof box.present === "boolean", "invalid object");
    const x = integer(box.x, "object x"), y = integer(box.y, "object y");
    const w = integer(box.width, "object width"), h = integer(box.height, "object height");
    check(w >= 0n && h >= 0n, "negative object size");
    safe(w, "object width"); safe(h, "object height");
    check(box.present || (x === 0n && y === 0n && w === 0n && h === 0n), "absent object has geometry");
    check(index >= display.nodeCount || box.present, "absent node");
    return { present: box.present, x, y, w, h };
  });
  const nativePoints = display.points.map((point) => {
    check(record(point), "invalid route point");
    return { x: integer(point.x, "point x"), y: integer(point.y, "point y") };
  });
  check(display.edgeOffsets.every(count) && display.edgeOffsets[0] === 0
    && display.edgeOffsets[display.edgeCount] === nativePoints.length, "invalid route offsets");
  for (let e = 0; e < display.edgeCount; e++) {
    check(display.edgeOffsets[e + 1] <= nativePoints.length && display.edgeOffsets[e + 1] - display.edgeOffsets[e] >= 2,
      "route needs at least two points");
    const edge = source.edges[e];
    check(record(edge) && nodesById.has(edge.bottom) && nodesById.has(edge.top) && edge.bottom !== edge.top, "invalid edge endpoints");
  }

  let originX: bigint | undefined, originY: bigint | undefined;
  let maxX: bigint | undefined, minY: bigint | undefined;
  const include = (x: bigint, y: bigint): void => {
    if (originX === undefined || x < originX) originX = x;
    if (originY === undefined || y > originY) originY = y;
    if (maxX === undefined || x > maxX) maxX = x;
    if (minY === undefined || y < minY) minY = y;
  };
  // A present zero-sized empty root is not an active native surface. Do not
  // freeze {0,0} before the first populated generation near a large i64 offset.
  const hasGeometry = display.nodeCount > 0 || nativePoints.length > 0
    || boxes.some((box) => box.present && (box.w > 0n || box.h > 0n));
  for (const box of boxes) if (box.present && hasGeometry) { include(box.x, box.y); include(box.x + box.w, box.y + box.h); }
  for (const point of nativePoints) include(point.x, point.y);
  let ox = originX ?? 0n, oy = originY ?? 0n;
  if (origin !== undefined) {
    check(record(origin), "invalid retained origin");
    ox = integer(origin.x, "origin x");
    // The upper edge y+height is an exact intermediate, and can exceed i64
    // even though every wire coordinate and dimension separately fits i64.
    oy = decimal(origin.y, "origin y");
    check(oy >= I64_MIN && oy <= I64_MAX + SAFE, "origin y is outside the native extent range");
  }
  const nativeOrigin = origin !== undefined || hasGeometry ? { x: String(ox), y: String(oy) } : undefined;
  const nativeBounds = { x0: safe((originX ?? ox) - ox, "canvas left"), y0: safe(oy - (originY ?? oy), "canvas top"),
    x1: safe((maxX ?? ox) - ox, "canvas x range"), y1: safe(oy - (minY ?? oy), "canvas y range") };
  const rects = boxes.map((box): HierarchyRect | null => box.present && hasGeometry ? {
    x0: safe(box.x - ox, "object left"), y0: safe(oy - box.y - box.h, "object top"),
    x1: safe(box.x + box.w - ox, "object right"), y1: safe(oy - box.y, "object bottom"),
  } : null);
  const points = nativePoints.map((point) => ({ x: safe(point.x - ox, "point x"), y: safe(oy - point.y, "point y") }));

  const nodes = new Map<string, SceneNode>();
  const stageMembers = new Map(source.stages.map((stage) => [stage.id, [] as string[]]));
  const goalMembers = new Map(source.goals.map((goal) => [goal.id, [] as string[]]));
  const deps = new Map(source.nodes.map((node) => [node.label, [] as string[]]));
  const dependents = new Map(source.nodes.map((node) => [node.label, [] as string[]]));
  for (const edge of source.edges) {
    const dep = nodesById.get(edge.bottom)!.label, child = nodesById.get(edge.top)!.label;
    deps.get(child)!.push(dep); dependents.get(dep)!.push(child);
  }
  const clusterIds = new Map<string, string[]>();
  for (const cluster of context?.clusters ?? []) for (const label of cluster.member_ids) {
    const ids = clusterIds.get(label) ?? []; ids.push(cluster.cluster_id); clusterIds.set(label, ids);
  }
  source.nodes.forEach((raw, i) => {
    const box = boxes[i], rect = rects[i]!;
    const x = half(2n * (box.x - ox) + box.w, "node center x");
    const y = half(2n * (oy - box.y) - box.h, "node center y");
    const w = Number(box.w), h = Number(box.h);
    check(x - w / 2 === rect.x0 && x + w / 2 === rect.x1 && y - h / 2 === rect.y0 && y + h / 2 === rect.y1,
      "node rectangle cannot be represented exactly");
    stageMembers.get(raw.stage_id)!.push(raw.label); goalMembers.get(raw.goal_id)!.push(raw.label);
    nodes.set(raw.label, {
      id: raw.id, label: raw.label, x, y, w, h, lines: lines(raw.label, w, h), layer: 0,
      status: raw.status, reviewState: raw.review_state === "unreviewed" ? null : raw.review_state,
      flagged: raw.flagged, ...readFlagPresentation(raw),
      flagSourceLabel: raw.flag_source_label, flagReason: raw.flag_reason,
      description: raw.description, contentPreview: raw.content_preview, tags: [...raw.tags],
      lit: raw.paper_references.length > 0, litKey: raw.paper_references.length ? paperKey(raw.paper_references[0]) : null,
      targetId: raw.target_id, clusterIds: clusterIds.get(raw.label) ?? [],
      deps: deps.get(raw.label)!, dependents: dependents.get(raw.label)!,
      edgeless: !deps.get(raw.label)!.length && !dependents.get(raw.label)!.length,
      pendingProposals: [...raw.pending_proposals],
    });
  });
  // Display exports geometry rather than solver strata. These ordinals are
  // presentation metadata derived from the existing node center heights only.
  const ys = [...new Set([...nodes.values()].map((node) => node.y))].sort((a, b) => b - a);
  const layers = new Map(ys.map((y, i) => [y, i]));
  for (const node of nodes.values()) node.layer = layers.get(node.y)!;
  const edges = source.edges.map((edge, e) => {
    const route: Array<{ x: number; y: number }> = [];
    for (let i = display.edgeOffsets[e]; i < display.edgeOffsets[e + 1]; i++) {
      const point = points[i], prev = route[route.length - 1];
      if (!prev || point.x !== prev.x || point.y !== prev.y) route.push(point);
    }
    check(route.length >= 2 && (route[0].x !== route[route.length - 1].x || route[0].y !== route[route.length - 1].y), "collapsed route");
    // Native transport has no historical Fold cont/ref classification. Use
    // the ordinary visible edge style; route geometry is always authoritative.
    return { dep: nodesById.get(edge.bottom)!.label, child: nodesById.get(edge.top)!.label,
      kind: "branch" as const, tension: [0, 0] as const, points: route };
  });

  const prenodes = new Map((context?.nodes ?? []).filter((node) => node.status === "prenode")
    .map((node) => [node.draft_handle ?? node.label, node]));
  const goalStageIds = new Map(source.goals.map((goal) => [goal.id, [] as string[]]));
  for (const stage of source.stages) goalStageIds.get(stage.goal_id)!.push(stage.id);
  const stages: Scene["hierarchy"]["stages"] = [];
  source.stages.forEach((raw, i) => {
    const rect = rects[display.nodeCount + i], members = stageMembers.get(raw.id)!;
    check(rect || !members.length, "nonempty Stage is absent");
    if (!rect) return;
    const prenode = raw.handle === null ? undefined : prenodes.get(raw.handle);
    stages.push({
      id: raw.id, presentationId: raw.handle ?? raw.id, goalId: raw.goal_id,
      title: raw.handle?.replace(/^draft:/i, "") ?? "Unlisted", state: raw.state ?? "",
      memberLabels: [...members], ...range(members, nodes), leafCount: members.length,
      surface: surface(rect), headerBounds: header(rect, stageHeader),
      prenodeLabel: raw.unlisted ? null : (prenode?.label ?? raw.handle),
      description: raw.description, contentPreview: prenode?.content_preview ?? "",
      pendingProposals: [...(prenode?.pending_proposals ?? [])],
      stale: raw.stale ?? false, staleProducts: (raw.stale_products ?? []).map((product) => ({ ...product })),
    });
  });
  const regions: SceneRegion[] = [];
  const targets = new Map((context?.targets ?? []).map((target) => [target.id, target]));
  const goals: Scene["hierarchy"]["goals"] = [];
  source.goals.forEach((raw, i) => {
    const rect = rects[display.nodeCount + display.stageCount + i], members = goalMembers.get(raw.id)!;
    check(rect || !members.length, "nonempty Goal is absent");
    if (!rect) return;
    const stageIds = goalStageIds.get(raw.id)!;
    goals.push({ id: raw.id, title: raw.label, state: raw.state ?? "", stageIds: [...stageIds],
      memberLabels: [...members], ...range(members, nodes), leafCount: members.length,
      surface: surface(rect), headerBounds: header(rect, goalHeader) });
    // Workbench inventory may refresh independently; Goal identity, label,
    // state, membership and its native surface remain paired to the generation.
    const target = raw.target_id === null ? undefined : targets.get(raw.target_id);
    regions.push({ id: raw.id, targetId: raw.target_id, kind: "target", label: raw.label,
      summary: "", state: raw.state, deliverables: [...(target?.deliverables ?? [])], stageCount: stageIds.length, members: [...members],
      extents: [{ layer: range(members, nodes).layer0, x0: rect.x0, x1: rect.x1 }],
      colorSlot: i % 3 + 1, outlineD: "", labelX: rect.x0, labelY: rect.y0 });
  });
  check(rects[rects.length - 1] || !nodes.size, "nonempty root is absent");
  (context?.clusters ?? []).forEach((cluster, i) => {
    const members = [...new Set(cluster.member_ids)].filter((label) => nodes.has(label));
    if (!members.length) return;
    const rect = union(members.map((label) => {
      const node = nodes.get(label)!;
      return { x0: node.x - node.w / 2, y0: node.y - node.h / 2, x1: node.x + node.w / 2, y1: node.y + node.h / 2 };
    }));
    // Clusters are independent analytical overlays; their hull does not place
    // nodes or alter any native object rectangle or wire.
    const x0 = rect.x0 - 20, y0 = rect.y0 - 20, x1 = rect.x1 + 20, y1 = rect.y1 + 20;
    regions.push({ id: cluster.cluster_id, kind: "cluster", label: cluster.label, summary: cluster.summary ?? "",
      state: null, deliverables: [], stageCount: 0, members,
      extents: [{ layer: range(members, nodes).layer0, x0, x1 }], colorSlot: i % 2 + 1,
      outlineD: `M ${x0} ${y0} H ${x1} V ${y1} H ${x0} Z`, labelX: x0 + 12, labelY: y0 + 15 });
  });
  const drafts = (context?.nodes ?? []).filter((node) => node.status === "prenode"
    && (node.draft_resolution_state ?? "open") === "open").map((node) => ({
    handle: node.draft_handle ?? node.label, description: node.description ?? "",
    deps: (node.dependencies ?? []).filter((label) => nodes.has(label)),
  }));
  const width = safe(BigInt(nativeBounds.x1) - BigInt(nativeBounds.x0) + 40n, "canvas width");
  const height = safe(BigInt(nativeBounds.y1) - BigInt(nativeBounds.y0) + 40n, "canvas height");
  return { nativeOrigin, nodes, edges, regions, hierarchy: { layoutIdentity: `native:${generation}`,
    hierarchyIdentity: `native:${generation}:${snapshot.revision}`, stages, goals },
    drafts, maxLayer: Math.max(0, ys.length - 1), bounds: nativeBounds, width, height,
    laneLabels: [...nodes.values()].filter((node) => node.litKey !== null && node.deps.length === 0)
      .map((node) => ({ x: node.x, y: node.y, text: `⧉ ${node.litKey}` })) };
}
