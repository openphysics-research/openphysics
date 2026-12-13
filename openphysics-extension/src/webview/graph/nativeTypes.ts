/** The paired source and decimal integer geometry returned by GET /graph/layout. */
import type { StaleProduct } from "./scene";

/** Renderer frame retained across publications; independent of solver state. */
export interface NativeSceneOrigin {
  readonly x: string;
  readonly y: string;
}

export interface NativeSourceNode {
  id: string;
  label: string;
  status: string;
  description: string;
  review_state: string | null;
  flagged: boolean;
  flag_reason: string | null;
  flag_source: "direct" | "inherited" | null;
  flag_source_label: string | null;
  flag_inherited_from?: string | null;
  dependencies: string[];
  tags: string[];
  created_at: string | null;
  updated_at: string | null;
  paper_references: string[];
  content_preview: string;
  pending_proposals: number[];
  target_id: string | null;
  stage_id: string;
  goal_id: string;
}

export interface NativeSourceStage {
  /** Layout identity; distinct from the authored UID and draft handle. */
  id: string;
  uid: string | null;
  handle: string | null;
  description: string;
  state: string | null;
  target_id: string | null;
  goal_id: string;
  created_at: string | null;
  updated_at: string | null;
  resolved_at: string | null;
  unlisted: boolean;
  stale?: boolean;
  stale_products?: StaleProduct[];
}

export interface NativeSourceGoal {
  /** Layout identity. Use target_id for authored target actions. */
  id: string;
  target_id: string | null;
  label: string;
  state: string | null;
  active: boolean;
  dependencies: string[];
  created_at: string | null;
  updated_at: string | null;
  unlisted: boolean;
}

export interface NativeSourceScene {
  nodes: NativeSourceNode[];
  stages: NativeSourceStage[];
  goals: NativeSourceGoal[];
  /** Stable node IDs, in native dependency-to-dependent wire order. */
  edges: Array<{ bottom: string; top: string }>;
}

export interface NativeDisplayPoint {
  x: string;
  y: string;
}

export interface NativeDisplayObject extends NativeDisplayPoint {
  present: boolean;
  width: string;
  height: string;
}

export interface NativeDisplay {
  generation: string;
  nodeCount: number;
  stageCount: number;
  goalCount: number;
  edgeCount: number;
  /** Nodes, Stages, Goals, root; x/y are native lower-left coordinates. */
  objects: NativeDisplayObject[];
  /** Edge e owns points[edgeOffsets[e]..edgeOffsets[e + 1]). */
  edgeOffsets: number[];
  points: NativeDisplayPoint[];
}

export interface NativeLayoutSnapshot {
  status: string;
  revision: number;
  generation: string | null;
  scene: NativeSourceScene | null;
  geometry: NativeDisplay | null;
  /** Exact accepted metric values; omitted until a generation is available. */
  presentation?: { stage_header: string; goal_header: string } | null;
  updating: boolean;
  error: string | null;
  fingerprint?: string | null;
  active_generation?: string | null;
  timings_ms?: Record<string, number>;
  counters?: Record<string, number>;
}
