/**
 * Payload → scene assembly: hierarchy placement projection, analytical hull
 * geometry per region, and renderer-neutral metadata. Pure module — the
 * adapter renders a Scene, the panel supplies the payload.
 */

import { paperReferenceReadings } from "../../paperReferences";
import { readFlagPresentation } from "../../flagView";
import { Fold, FoldNodeInput } from "./fold";
import type { NativeSceneOrigin } from "./nativeTypes";
import { Extent, assignColorSlots, bandExtents, bandOutlinePath } from "./hulls";
import {
  EdgeKind,
  edgeKey,
  edgeKinds,
} from "./routing";
import { buildHierarchyLayoutInput } from "./hierarchyInput";
import { buildHierarchyLayout } from "./hierarchyLayout";
import {
  GraphHierarchyPayloadV1,
  HierarchyFoldStateV2,
  HierarchyLayoutResult,
  HierarchyPlacedGoal,
  HierarchyPlacedStage,
  HierarchyRect,
} from "./hierarchyTypes";

/** The `GET /graph` node payload fields the viewer consumes. */
export interface GraphPayloadNode {
  label: string;
  description?: string;
  status: string;
  review_state?: string | null;
  flagged?: boolean;
  flag_reason?: string | null;
  flag_source?: "direct" | "inherited" | null;
  flag_source_label?: string | null;
  flag_inherited_from?: string | null;
  dependencies?: string[];
  tags?: string[];
  created_at?: string;
  paper_references?: string[];
  target_id?: string | null;
  content_preview?: string;
  draft_handle?: string | null;
  draft_resolution_state?: string | null;
  /** Ids of the node-edit proposals standing against this row. On stable nodes
   *  and prenode rows alike; absent or empty means none. */
  pending_proposals?: number[];
  /** Prenode rows only: a product of the Stage changed, was deleted, or was
   *  recorded on it since its narrative was last written. */
  stale?: boolean;
  /** Prenode rows only: which products went stale, and how. */
  stale_products?: StaleProduct[];
}

/** One product a Stage's narrative no longer accounts for. `moved` still exists
 *  and changed, or was recorded on the Stage, since the narrative was last
 *  written, so it is navigable by `label`; `vanished` was deleted and has no live
 *  node to point at. `uid` is the product's identity, `label` its current label
 *  (`null` once it is deleted) and `label_snapshot` the label it was recorded
 *  under. An engine older than the extension sends neither `uid` nor `label`. */
export interface StaleProduct {
  uid?: string;
  label?: string | null;
  label_snapshot: string;
  reason: "moved" | "vanished";
}

export interface ClusterPayload {
  cluster_id: string;
  label: string;
  summary?: string;
  member_ids: string[];
}

export interface TargetPayload {
  id: string;
  label: string;
  state: string;
  deliverables?: string[];
  /** Suggested-Stage count only — the dashboard owns Stage editing. */
  stageCount?: number;
}

export interface InitPayload {
  nodes: GraphPayloadNode[];
  clusters: ClusterPayload[];
  targets: TargetPayload[];
  hierarchy: GraphHierarchyPayloadV1;
  /** Persisted semantic hierarchy state; V1 state is deliberately ignored. */
  foldState?: HierarchyFoldStateV2 | unknown | null;
}

export interface SceneNode {
  /** Stable UID when supplied by the native paired source. */
  id?: string;
  label: string;
  x: number;
  y: number;
  w: number;
  h: number;
  lines: string[];
  layer: number;
  status: string;
  reviewState: string | null;
  flagged: boolean;
  flagSource: "direct" | "inherited" | null;
  flagSourceLabel: string | null;
  flagInheritedFrom?: string | null;
  flagReason: string | null;
  description: string;
  /** Statement excerpt (460-char word-boundary) for workbench dependency cards. */
  contentPreview: string;
  tags: string[];
  lit: boolean;
  litKey: string | null;
  targetId: string | null;
  clusterIds: string[];
  deps: string[];
  dependents: string[];
  edgeless: boolean;
  /** Ids of the node-edit proposals standing against this node; empty is none. */
  pendingProposals: number[];
}

export interface SceneEdge {
  child: string;
  dep: string;
  kind: EdgeKind;
  tension: readonly [number, number];
  /** Exact native route, ordered dependency to dependent in canvas space. */
  points?: readonly { x: number; y: number }[];
}

export interface SceneRegion {
  id: string;
  /** Authored target identity; null for a native layout-only Unlisted Goal. */
  targetId?: string | null;
  kind: "cluster" | "target";
  label: string;
  summary: string;
  state: string | null;
  deliverables: string[];
  stageCount: number;
  members: string[];
  extents: Extent[];
  /** 1..3 for targets (map painting); clusters alternate a/b washes. */
  colorSlot: number;
  outlineD: string;
  /** World-space label anchor derived from the same hierarchy row geometry. */
  labelX: number;
  labelY: number;
}

/** A placed Stage plus the semantic prenode record that created it.
 *
 * Loose layout batches deliberately have no prenode. Keeping that distinction
 * explicit prevents a presentation-only Stage surface from being mistaken for
 * a daemon node while still giving every Stage a useful member ledger. */
export interface SceneStage extends HierarchyPlacedStage {
  prenodeLabel: string | null;
  description: string;
  contentPreview: string;
  /** Proposal ids standing against this Stage's prenode; empty is none. */
  pendingProposals: number[];
  /** A product of the Stage changed, was deleted, or was recorded on it since
   *  the prenode's narrative was last written: the narrative no longer
   *  accounts for every product. */
  stale: boolean;
  staleProducts: StaleProduct[];
}

/** Open prenode metadata for viewer lenses; it has no canvas geometry. */
export interface DraftRecord {
  handle: string;
  description: string;
  deps: string[];
}

export interface Scene {
  /** Exact native frame used by this scene; reuse after successful publication. */
  nativeOrigin?: NativeSceneOrigin;
  nodes: Map<string, SceneNode>;
  edges: SceneEdge[];
  regions: SceneRegion[];
  /** Renderer-neutral hierarchy surfaces and inventories. */
  hierarchy: {
    layoutIdentity: string;
    /** Wire metadata identity; may change without changing layout geometry. */
    hierarchyIdentity: string;
    stages: SceneStage[];
    goals: HierarchyPlacedGoal[];
  };
  drafts: DraftRecord[];
  maxLayer: number;
  /** Canvas extent derived from the placed hierarchy bounds. */
  height: number;
  width: number;
  /** World-space bounds, including hierarchy surfaces and placed nodes. */
  bounds: HierarchyRect;
  laneLabels: Array<{ x: number; y: number; text: string }>;
}

/** paperKEY from `paperKEY:fileName:line[:eqLabel]`: the key of the string's
 *  first reading. A string with no reading is its own key. */
export function paperKey(ref: string): string {
  const first = paperReferenceReadings(ref).next();
  return first.done ? ref : first.value.paperKey;
}

function toLegacyFoldInput(node: GraphPayloadNode, stable: ReadonlySet<string>): FoldNodeInput {
  return {
    label: node.label,
    createdAt: node.created_at ?? "",
    deps: (node.dependencies ?? []).filter((d) => stable.has(d)),
    lit: (node.paper_references?.length ?? 0) > 0,
  };
}

export interface BuiltScene {
  scene: Scene;
  layout: HierarchyLayoutResult;
}

export function buildScene(payload: InitPayload): BuiltScene {
  const input = buildHierarchyLayoutInput(payload.hierarchy, payload.nodes);
  const prior = priorHierarchyState(payload.foldState);
  const layout = buildHierarchyLayout(input, prior);
  return { scene: assembleScene(payload, layout), layout };
}

/**
 * V1 fold state was a renderer-era spatial snapshot. It is not an input to
 * the hierarchy placer. A V2 value is still checked by hierarchyLayout's
 * strict state validator and reconciler. A changed hierarchy identity is
 * expected for inserted/removed Stage batches and is not itself a reason to
 * discard otherwise compatible semantic addresses.
 */
function priorHierarchyState(
  value: InitPayload["foldState"],
): HierarchyFoldStateV2 | null {
  if (value === null || typeof value !== "object") return null;
  const candidate = value as Record<string, unknown>;
  if (candidate.version !== 2) return null;
  return value as HierarchyFoldStateV2;
}

const DEFAULT_TENSION: readonly [number, number] = [0.42, 0.42];

/**
 * Legacy semantic edge classifier. Fold is intentionally confined to this
 * cache: it contributes only cont/branch/ref styling and never scene
 * coordinates, dimensions, layers, surfaces, or persistence state.
 */
let legacyEdgeKindCache: { key: string; value: Map<string, EdgeKind> } | null = null;

function legacyEdgeKinds(
  stableNodes: readonly GraphPayloadNode[],
  stable: ReadonlySet<string>,
  edges: ReadonlyArray<readonly [string, string]>,
): Map<string, EdgeKind> {
  const inputs = stableNodes
    .map((node) => toLegacyFoldInput(node, stable))
    .sort((a, b) => a.label < b.label ? -1 : a.label > b.label ? 1 : 0);
  const key = JSON.stringify(inputs);
  if (legacyEdgeKindCache?.key === key) return legacyEdgeKindCache.value;

  const semanticFold = Fold.replay(inputs);
  const strandIdxOf = new Map<string, number>();
  for (const [label, strand] of semanticFold.strandOf) strandIdxOf.set(label, strand.idx);
  const strandFirst = new Map<number, string>();
  const strandPos = new Map<string, number>();
  for (const strand of semanticFold.strands) {
    strandFirst.set(strand.idx, strand.nodes[0]);
    strand.nodes.forEach((label, index) => strandPos.set(label, index));
  }
  const result = edgeKinds(edges, strandIdxOf, strandFirst, semanticFold.primParent, strandPos);
  legacyEdgeKindCache = { key, value: result };
  return result;
}

/**
 * A Stage title is its handle, rendered as the researcher wrote it — MONO_CASE
 * as written, only the addressing prefix dropped. Stages have no title field,
 * and the description that used to stand in for one is prose: passed through a
 * slug-prettifier it came out lowercased with its TeX exposed, duplicating the
 * body below it. `PBW`, `TT̄`, `KdV`, `CFT` become prose soup.
 */
const stageTitle = (handle: string): string => handle.replace(/^draft:/i, "");

function hierarchyForScene(
  payload: InitPayload,
  layout: HierarchyLayoutResult,
): Scene["hierarchy"] {
  const stageById = new Map(payload.hierarchy.stages.map((stage) => [stage.handle, stage]));
  const prenodeByHandle = new Map<string, GraphPayloadNode>();
  for (const node of payload.nodes) {
    if (node.status !== "prenode") continue;
    prenodeByHandle.set(node.draft_handle ?? node.label, node);
  }
  const goalById = new Map(payload.hierarchy.goals.map((goal) => [goal.id, goal]));
  const stages: SceneStage[] = layout.stages.map((stage) => {
    const metadata = stageById.get(stage.presentationId);
    if (!metadata) {
      return {
        ...stage,
        prenodeLabel: null,
        description: stage.title,
        contentPreview: "",
        pendingProposals: [],
        stale: false,
        staleProducts: [],
      };
    }
    const prenode = prenodeByHandle.get(metadata.handle);
    return {
      ...stage,
      title: stageTitle(metadata.handle),
      state: metadata.state,
      prenodeLabel: metadata.handle,
      description: prenode?.description ?? metadata.description,
      contentPreview: prenode?.content_preview ?? "",
      pendingProposals: [...(prenode?.pending_proposals ?? [])],
      stale: prenode?.stale ?? false,
      staleProducts: [...(prenode?.stale_products ?? [])],
    };
  });
  return {
    layoutIdentity: layout.layoutIdentity,
    // Staleness rides the prenode rows, not the hierarchy wire payload, so it
    // can move while `payload.hierarchy.identity` holds. The identity is what
    // the renderer caches its compiled surfaces by, and a stale Stage paints a
    // different outline, so the marker joins the metadata identity. Absent any
    // staleness the identity is exactly what the daemon sent.
    hierarchyIdentity: stalenessIdentity(payload.hierarchy.identity, stages),
    stages,
    goals: layout.goals.map((goal) => {
      const metadata = goalById.get(goal.id);
      return metadata
        ? { ...goal, title: metadata.label, state: metadata.state }
        : goal;
    }),
  };
}

function stalenessIdentity(identity: string, stages: readonly SceneStage[]): string {
  const stale = stages.filter((stage) => stage.stale).map((stage) => stage.id).sort();
  return stale.length === 0 ? identity : `${identity}\u0000stale:${stale.join(",")}`;
}

function pureLiteratureRoots(
  stableNodes: readonly GraphPayloadNode[],
  stable: ReadonlySet<string>,
): Set<string> {
  const byLabel = new Map(stableNodes.map((node) => [node.label, node]));
  const memo = new Map<string, boolean>();
  const walking = new Set<string>();
  const pure = (label: string): boolean => {
    const known = memo.get(label);
    if (known !== undefined) return known;
    if (walking.has(label)) return false;
    const node = byLabel.get(label);
    if (!node) return false;
    walking.add(label);
    const value = (node.paper_references?.length ?? 0) > 0 &&
      (node.dependencies ?? []).filter((dep) => stable.has(dep)).every(pure);
    walking.delete(label);
    memo.set(label, value);
    return value;
  };
  for (const node of stableNodes) pure(node.label);
  return new Set(
    stableNodes
      .filter((node) => pure(node.label))
      .filter((node) => !(node.dependencies ?? []).some((dep) => stable.has(dep) && pure(dep)))
      .map((node) => node.label),
  );
}

function unionBounds(rects: readonly HierarchyRect[]): HierarchyRect {
  if (rects.length === 0) return { x0: 0, y0: 0, x1: 0, y1: 0 };
  return {
    x0: Math.min(...rects.map((rect) => rect.x0)),
    y0: Math.min(...rects.map((rect) => rect.y0)),
    x1: Math.max(...rects.map((rect) => rect.x1)),
    y1: Math.max(...rects.map((rect) => rect.y1)),
  };
}

/**
 * Project hierarchy placement into the renderer-neutral Scene. This function
 * deliberately performs no placement or routing solve: every node
 * coordinate, dimension, line wrap, and layer is copied from `layout.nodes`.
 */
export function assembleScene(payload: InitPayload, layout: HierarchyLayoutResult): Scene {
  const stableNodes = payload.nodes.filter((n) => n.status !== "prenode");
  const stable = new Set(stableNodes.map((n) => n.label));

  // dependency edges among stable nodes, in payload order (solver determinism)
  const edges: Array<[string, string]> = [];
  for (const n of stableNodes) {
    for (const d of n.dependencies ?? []) {
      if (stable.has(d)) edges.push([n.label, d]);
    }
  }
  const hasDeps = new Set(edges.map(([c]) => c));
  const hasDependents = new Set(edges.map(([, d]) => d));
  const dependentsByLabel = new Map<string, string[]>();
  for (const [child, dependency] of edges) {
    dependentsByLabel.set(dependency, [...(dependentsByLabel.get(dependency) ?? []), child]);
  }
  for (const dependents of dependentsByLabel.values()) dependents.sort();

  const byLabel = new Map(stableNodes.map((n) => [n.label, n]));
  const clusterOf = new Map<string, string[]>();
  for (const c of payload.clusters) {
    for (const m of c.member_ids) {
      clusterOf.set(m, [...(clusterOf.get(m) ?? []), c.cluster_id]);
    }
  }

  const nodes = new Map<string, SceneNode>();
  const edgelessSet = new Set(
    [...stable].filter((label) => !hasDeps.has(label) && !hasDependents.has(label)),
  );
  for (const label of [...layout.nodes.keys()].sort()) {
    const raw = byLabel.get(label)!;
    const placed = layout.nodes.get(label)!;
    nodes.set(label, {
      label,
      x: placed.x,
      y: placed.y,
      w: placed.width,
      h: placed.height,
      lines: [...placed.lines],
      layer: placed.layer,
      status: raw.status,
      // the wire default is the literal "unreviewed"; derived sets key on null
      reviewState:
        raw.review_state && raw.review_state !== "unreviewed" ? raw.review_state : null,
      flagged: raw.flagged ?? false,
      ...readFlagPresentation(raw),
      flagSourceLabel: raw.flag_source_label ?? null,
      flagReason: raw.flag_reason ?? null,
      description: raw.description ?? "",
      contentPreview: raw.content_preview ?? "",
      tags: raw.tags ?? [],
      lit: (raw.paper_references?.length ?? 0) > 0,
      litKey: raw.paper_references?.length ? paperKey(raw.paper_references[0]) : null,
      targetId: raw.target_id ?? null,
      clusterIds: clusterOf.get(label) ?? [],
      deps: (raw.dependencies ?? []).filter((dep) => stable.has(dep)),
      dependents: dependentsByLabel.get(label) ?? [],
      edgeless: edgelessSet.has(label),
      pendingProposals: [...(raw.pending_proposals ?? [])],
    });
  }

  const kinds = legacyEdgeKinds(stableNodes, stable, edges);
  const sceneEdges: SceneEdge[] = edges.map(([child, dep]) => ({
    child,
    dep,
    kind: kinds.get(edgeKey(child, dep))!,
    tension: layout.edgeTensions.get(edgeKey(child, dep)) ?? DEFAULT_TENSION,
  }));

  const yByLayer = new Map<number, number>();
  for (const placed of layout.nodes.values()) yByLayer.set(placed.layer, placed.y);
  const rowPitch = layout.diagnostics.rowPitch;
  const yLayer = (layer: number): number =>
    yByLayer.get(layer) ?? layout.bounds.y1 - layer * rowPitch;
  const layerOf = (label: string): number => nodes.get(label)!.layer;
  const xOf = (label: string): number => nodes.get(label)!.x;
  const halfW = (label: string): number => nodes.get(label)!.w / 2;
  const regionLabel = (extents: readonly Extent[]): { labelX: number; labelY: number } => {
    const last = extents[extents.length - 1];
    return {
      labelX: last.x0 + 12,
      labelY: yLayer(last.layer) - rowPitch * 0.52 + 15,
    };
  };

  const regions: SceneRegion[] = [];
  payload.clusters.forEach((c, i) => {
    const members = c.member_ids.filter((m) => stable.has(m));
    if (members.length === 0) return;
    const extents = bandExtents(members, layerOf, xOf, halfW, 20);
    regions.push({
      id: c.cluster_id,
      kind: "cluster",
      label: c.label,
      summary: c.summary ?? "",
      state: null,
      deliverables: [],
      stageCount: 0,
      members,
      extents,
      colorSlot: (i % 2) + 1,
      outlineD: bandOutlinePath(extents, yLayer, rowPitch),
      ...regionLabel(extents),
    });
  });
  const targetRegions = payload.targets
    .map((t) => {
      const members = [...nodes.values()].filter((n) => n.targetId === t.id).map((n) => n.label);
      return { t, members };
    })
    .filter(({ members }) => members.length > 0)
    .map(({ t, members }) => {
      const extents = bandExtents(members, layerOf, xOf, halfW, 14);
      return {
        id: t.id,
        kind: "target" as const,
        label: t.label,
        summary: "",
        state: t.state,
        deliverables: t.deliverables ?? [],
        stageCount: t.stageCount ?? 0,
        members,
        extents,
        colorSlot: 1,
        outlineD: "",
        ...regionLabel(extents),
      };
    });
  const slots = assignColorSlots(targetRegions);
  for (const region of targetRegions) {
    region.colorSlot = slots.get(region.id) ?? 1;
    region.outlineD = bandOutlinePath(region.extents, yLayer, rowPitch);
    regions.push(region);
  }

  const drafts: DraftRecord[] = payload.nodes
    .filter((n) => n.status === "prenode" && (n.draft_resolution_state ?? "open") === "open")
    .map((n) => ({
      handle: n.draft_handle ?? n.label,
      description: n.description ?? "",
      deps: (n.dependencies ?? []).filter((d) => stable.has(d)),
    }));

  const laneLabels: Array<{ x: number; y: number; text: string }> = [];
  const literatureRoots = pureLiteratureRoots(stableNodes, stable);
  for (const label of [...literatureRoots].sort()) {
    const node = nodes.get(label);
    if (!node?.litKey) continue;
    laneLabels.push({ x: node.x, y: node.y, text: `⧉ ${node.litKey}` });
  }

  const bounds = unionBounds([
    layout.bounds,
    ...[...nodes.values()].map((node): HierarchyRect => ({
      x0: node.x - node.w / 2,
      y0: node.y - node.h / 2,
      x1: node.x + node.w / 2,
      y1: node.y + node.h / 2,
    })),
  ]);
  const worldX0 = Math.min(0, bounds.x0);
  const worldY0 = Math.min(0, bounds.y0);
  const width = bounds.x1 - worldX0 + 40;
  const height = bounds.y1 - worldY0 + 40;
  return {
    nodes,
    edges: sceneEdges,
    regions,
    hierarchy: hierarchyForScene(payload, layout),
    drafts,
    maxLayer: layout.diagnostics.maxLayer,
    height,
    width,
    bounds,
    laneLabels,
  };
}
