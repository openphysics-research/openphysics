/**
 * Stable contracts for the production hierarchy layout.
 *
 * This module deliberately contains data only. It is shared by the host wire
 * adapter, the pure placement/state modules, focused probes, and the live scene.
 * It must remain free of DOM, Cytoscape, VS Code, filesystem, and gallery CLI
 * dependencies.
 */

export type OriginStageMethod =
  | "no-stage-membership"
  | "origin-report-match"
  | "creation-window-fallback"
  | "predates-all-membership-stages"
  | "earliest-resolved-at-fallback";

export interface GraphHierarchyGoalPayload {
  id: string;
  label: string;
  state: string;
  active: boolean;
  dependencies: string[];
  created_at: string;
  updated_at: string;
}

export interface GraphHierarchyProductPayload {
  label: string;
  label_snapshot: string;
  sort_order: number;
}

export interface GraphHierarchyStagePayload {
  handle: string;
  description: string;
  state: string;
  target_id: string | null;
  created_at: string;
  updated_at: string;
  resolved_at: string | null;
  products: GraphHierarchyProductPayload[];
  update_products: GraphHierarchyProductPayload[];
  pre_origin_products: GraphHierarchyProductPayload[];
  unclassified_products: GraphHierarchyProductPayload[];
}

export interface GraphHierarchyNodeHomePayload {
  label: string;
  target_id: string | null;
  stage_handles: string[];
  origin_stage_handle: string | null;
  origin_stage_method: OriginStageMethod;
  origin_stage_ambiguous: boolean;
  origin_stage_candidate_handles: string[];
  update_stage_handles: string[];
  pre_origin_stage_handles: string[];
}

/** Versioned hierarchy facts returned as part of GET /graph. */
export interface GraphHierarchyPayloadV1 {
  schema_version: 1;
  /** Stable hash of the canonical hierarchy object with this field omitted. */
  identity: string;
  goals: GraphHierarchyGoalPayload[];
  stages: GraphHierarchyStagePayload[];
  node_homes: GraphHierarchyNodeHomePayload[];
}

export interface HierarchyLayoutNodeInput {
  label: string;
  createdAt: string;
  dependencies: string[];
  literature: boolean;
  goalId: string | null;
  originStageHandle: string | null;
}

export interface HierarchyLayoutStageInput {
  handle: string;
  description: string;
  state: string;
  goalId: string | null;
  createdAt: string;
  updatedAt: string;
  resolvedAt: string | null;
  memberLabels: string[];
}

export interface HierarchyLayoutGoalInput {
  id: string;
  label: string;
  state: string;
  active: boolean;
  dependencies: string[];
  createdAt: string;
  updatedAt: string;
}

export interface HierarchyLayoutInput {
  hierarchyIdentity: string;
  nodes: HierarchyLayoutNodeInput[];
  stages: HierarchyLayoutStageInput[];
  goals: HierarchyLayoutGoalInput[];
}

export interface HierarchyLayoutPolicyV1 {
  version: 1;
  stageShape: "boxy";
  stageCollision: "clean";
  stageMembers: "cards";
  /** Reserved structural clearance in Cytoscape model units. */
  routingSpacing: number;
}

export interface HierarchyTenantStateV2 {
  goalId: string;
  /** Goal-local horizontal address relative to its shared column. */
  horizontalOffset: number;
  layer0: number;
  layer1: number;
  foundedAtMs: number;
  lastActiveAtMs: number;
}

export interface HierarchyColumnStateV2 {
  id: number;
  width: number;
  tenants: HierarchyTenantStateV2[];
}

export interface HierarchyFrameStateV2 {
  key: string;
  goalId: string;
  relativeX: number;
  width: number;
  layer0: number;
  layer1: number;
  foundedAtMs: number;
  memberLabels: string[];
}

/**
 * Semantic spatial memory. Pixels, node geometry, layers, and surface paths are
 * derived and therefore intentionally absent.
 */
export interface HierarchyFoldStateV2 {
  version: 2;
  policy: HierarchyLayoutPolicyV1;
  sourceHierarchyIdentity: string;
  revision: number;
  nextColumnId: number;
  processedBatchKeys: string[];
  columns: HierarchyColumnStateV2[];
  westColumnIds: number[];
  anchorColumnById: Record<string, number>;
  frames: HierarchyFrameStateV2[];
  nodeOffsets: Record<string, number>;
  /** Stable model-space y coordinate of layer zero. */
  verticalOrigin: number;
  /** Stable model-space translation from semantic x addresses into the view. */
  horizontalOrigin: number;
  /** Deterministic cable-shape choices for an exact warm restore. */
  edgeTensions: Record<string, readonly [number, number]>;
}

export interface HierarchyPoint {
  x: number;
  y: number;
}

export interface HierarchyRect {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

/** Closed axis-aligned contour; the first point is not repeated at the end. */
export interface HierarchyOrthogonalLoop {
  points: HierarchyPoint[];
}

export interface HierarchySurface {
  bounds: HierarchyRect;
  /** Exact rectangle-union source geometry retained for audit and hit tests. */
  pieces: HierarchyRect[];
  /** Deterministically traced exposed contours derived from pieces. */
  outlines: HierarchyOrthogonalLoop[];
}

export interface HierarchyPlacedNode {
  label: string;
  x: number;
  y: number;
  width: number;
  height: number;
  lines: string[];
  layer: number;
  goalId: string | null;
  stageId: string;
}

export interface HierarchyPlacedStage {
  /** Stable semantic identity used by Scene, Canvas, and hit testing. */
  id: string;
  /** Historical ordinal/Stage handle retained only for parity and labels. */
  presentationId: string;
  goalId: string | null;
  title: string;
  state: string;
  memberLabels: string[];
  layer0: number;
  layer1: number;
  leafCount: number;
  surface: HierarchySurface;
  headerBounds: HierarchyRect;
}

export interface HierarchyPlacedGoal {
  id: string;
  title: string;
  state: string;
  stageIds: string[];
  memberLabels: string[];
  layer0: number;
  layer1: number;
  leafCount: number;
  surface: HierarchySurface;
  headerBounds: HierarchyRect;
}

export interface HierarchyLayoutDiagnostics {
  coldReplay: boolean;
  /** A warm replay broke the surface invariants and was replaced by a cold one. */
  reorganizedFromWarmFailure: boolean;
  /** What the warm replay threw, kept so the reorganization has a reason. */
  warmFailureMessage?: string;
  insertedBatchCount: number;
  nodeCount: number;
  stageCount: number;
  goalCount: number;
  columnCount: number;
  frameBumps: number;
  tenantBumps: number;
  /** Goals slid east to clear a neighbour's band during a warm replay. */
  pinBumps: number;
  maxLayer: number;
  rowPitch: number;
}

export interface HierarchyLayoutResult {
  schemaVersion: 1;
  layoutIdentity: string;
  policy: HierarchyLayoutPolicyV1;
  state: HierarchyFoldStateV2;
  nodes: Map<string, HierarchyPlacedNode>;
  /** Existing live cubic-edge tension, solved against these final node positions. */
  edgeTensions: Map<string, readonly [number, number]>;
  stages: HierarchyPlacedStage[];
  goals: HierarchyPlacedGoal[];
  bounds: HierarchyRect;
  diagnostics: HierarchyLayoutDiagnostics;
}
