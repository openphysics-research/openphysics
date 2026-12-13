/**
 * The cytoscape adapter — the only module in the viewer allowed to import
 * cytoscape, enforced by contract test. Everything semantic
 * (layout, routing, cones, lenses) happens in the pure modules; this file
 * maps a Scene and a StyleView onto engine primitives: preset positions,
 * native Canvas polylines, legacy unbundled-bezier control points, socket dots,
 * class-driven styling, interaction outlines, the hull/lane-label underlay, and the
 * minimap — all kept in sync with the eased strategic camera.
 */

import cytoscape from "cytoscape";

import { humanizeLabel } from "../../labels";
import { GRAPH_LABEL_FONT_FAMILY } from "./tokens";
import { prepareNodeLabel, NODE_LABEL_REFERENCE_FONT_PX, type PreparedNodeLabel } from "./nodeLabels";
import { createNodeLabelLayer, type NodeLabelRecord, type NodeLabelLayerReadback } from "./nodeLabelLayer";
import { blendColor } from "./contrastColor";
import { createGraphChrome } from "./chrome";
import { MINIMAP_H, MINIMAP_W, drawMinimap, toWorld } from "./minimap";
import {
  HullView,
  StyleView,
  type EdgeView,
  hullViewForLens,
  regionLabelPx,
} from "./policy";
import { edgeKey } from "./routing";
import { Scene, SceneNode, type SceneEdge } from "./scene";
import {
  compileHierarchyCanvasPlan,
  type HierarchyCanvasCommand,
  type HierarchyCanvasHitCommand,
  type HierarchyCanvasRenderPlan,
  type HierarchyCanvasStage,
  type HierarchyCanvasTokens,
} from "./hierarchyCanvas";
import type { HierarchyPlacedGoal } from "./hierarchyTypes";
import type { HierarchyRect } from "./hierarchyTypes";
import type { ReaderCameraSnapshot, ReaderSubject } from "./workbench";
import {
  prepareHierarchyScales, hierarchyEmphasis, nodeEmphasis, wireEmphasis, hierarchyTitleFont,
  hierarchyTitleWeight, hierarchyTitleWorldSize,
  type HierarchyEmphasis, type HierarchyScale,
} from "./hierarchyEmphasis";
import {
  contextOverflowBounds,
  prepareViewportContext,
  viewportContext,
  type ViewportContextItem,
  type ViewportContextResult,
  type ViewportInsets,
} from "./viewportContext";

export type HullMode = "none" | "cluster";

export interface CameraStats {
  frames: number;
  meanMs: number;
  p95Ms: number;
  maxMs: number;
}

export type AdapterEvent =
  | { kind: "hover-node"; label: string | null }
  | { kind: "click-node"; label: string; shift: boolean; ctrl: boolean }
  | { kind: "box-select"; labels: string[] }
  | { kind: "double-click-node"; label: string }
  | { kind: "blank-click"; shift: boolean; ctrl: boolean }
  | { kind: "click-region"; id: string }
  | { kind: "hover-region"; id: string | null }
  /** Structural hierarchy surfaces use a distinct event so their IDs can
   * never be mistaken for cluster/target region IDs by existing policy. */
  | {
      kind: "click-hierarchy";
      surface: "goal" | "stage";
      id: string;
      hitId: string;
      shift: boolean;
      ctrl: boolean;
    }
  | {
      kind: "hover-hierarchy";
      surface: "goal" | "stage";
      id: string;
      hitId: string;
    }
  | { kind: "zoom-settled"; zoom: number };

export interface DeltaChangeSets {
  added: string[];
  changed: string[];
  removed: string[];
}

export interface GraphRenderer {
  setScene(scene: Scene): void;
  /**
   * In-place scene update: new nodes fade in where they
   * belong, changed nodes crossfade status in a layer-ordered cascade,
   * removed ones leave; the camera never resets. Resolves after the cascade.
   */
  applyDelta(scene: Scene, changes: DeltaChangeSets): Promise<void>;
  applyView(view: StyleView): void;
  /** Atomically publish a re-flowed node/Stage/Goal spatial snapshot. */
  morph(scene: Scene): Promise<void>;
  setTheme(tokens: Record<string, string>): void;
  /** Manual hull override for harness screenshots; view.bands rules otherwise. */
  setHullMode(mode: HullMode | null): void;
  on(handler: (event: AdapterEvent) => void): void;
  /** Pointer targets owned by the native canvas gesture recognizer. */
  isCanvasTarget(target: EventTarget | null): boolean;
  fit(): void;
  /** Center + zoom on one node (deep-link focus). */
  focus(label: string): void;
  /** Solid outer outline for the content currently open in the reader. */
  setReaderSubject(subject: ReaderSubject | null): void;
  /** Indicate a prose reference without moving the camera or changing selection. */
  setReference(label: string | null): void;
  hasReference(): boolean;
  /** Temporary Find/Outline indication; clearing restores the prose reference. */
  setPreview(subject: ReaderSubject | null): void;
  /** Navigation locates a placed subject without taking reader/selection ownership. */
  revealSubject(subject: ReaderSubject): boolean;
  /** CSS-pixel reader coverage, used by viewport context and camera framing. */
  setViewportInsets(insets: ViewportInsets): void;
  viewportContextLabels(): ViewportContextResult;
  nodeLabels(): NodeLabelLayerReadback;
  /** Show a prose reference within the unobscured canvas; never zoom in. */
  revealReference(label: string): boolean;
  getCamera(): ReaderCameraSnapshot;
  restoreCamera(camera: ReaderCameraSnapshot): void;
  /** Renderer presentation state, also used by the product gallery readback. */
  interactionMarks(): {
    readerSubject: ReaderSubject | null;
    reference: string | null;
    referenceAnimating: boolean;
    referenceSubject: ReaderSubject | null;
    preview: ReaderSubject | null;
    previewAnimating: boolean;
  };
  /** Jump the camera to a graph-space center at a zoom (no easing). */
  setCamera(center: { x: number; y: number }, zoom: number): void;
  attachCamera(): void;
  cameraStats(): CameraStats | null;
  destroy(): void;
  counts(): { nodes: number; edges: number };
}

export const ZOOM_GAIN = 1.0033;
export const ZOOM_CHASE = 0.17;
export const ZOOM_MIN = 0.04;
export const ZOOM_MAX = 3.2;
/** Keep a referenced structure visible beside the workbench. The caller uses
 *  the returned camera only when the target is outside the readable canvas. */
export function referenceCamera(
  bounds: HierarchyRect,
  camera: { pan: { x: number; y: number }; zoom: number },
  viewport: { width: number; height: number; occludedRight: number; occludedBottom?: number },
): { pan: { x: number; y: number }; zoom: number } | null {
  const margin = 24;
  const right = viewport.width - Math.max(0, viewport.occludedRight) - margin;
  const bottom = viewport.height - Math.max(0, viewport.occludedBottom ?? 0) - margin;
  if (right <= margin || bottom <= margin || camera.zoom <= 0) return null;
  const { pan, zoom } = camera;
  const visible =
    bounds.x0 * zoom + pan.x >= margin &&
    bounds.x1 * zoom + pan.x <= right &&
    bounds.y0 * zoom + pan.y >= margin &&
    bounds.y1 * zoom + pan.y <= bottom;
  if (visible) return null;
  const nextZoom = Math.min(
    zoom,
    (right - margin) / Math.max(1, bounds.x1 - bounds.x0),
    (bottom - margin) / Math.max(1, bounds.y1 - bounds.y0),
  );
  if (nextZoom === zoom) {
    const x0 = bounds.x0 * zoom + pan.x;
    const x1 = bounds.x1 * zoom + pan.x;
    const y0 = bounds.y0 * zoom + pan.y;
    const y1 = bounds.y1 * zoom + pan.y;
    return {
      zoom,
      pan: {
        x: pan.x + (x0 < margin ? margin - x0 : x1 > right ? right - x1 : 0),
        y: pan.y + (y0 < margin ? margin - y0 : y1 > bottom ? bottom - y1 : 0),
      },
    };
  }
  return {
    zoom: nextZoom,
    pan: {
      x: (margin + right) / 2 - ((bounds.x0 + bounds.x1) / 2) * nextZoom,
      y: (margin + bottom) / 2 - ((bounds.y0 + bounds.y1) / 2) * nextZoom,
    },
  };
}

type Pt = [number, number];

function colorWithAlpha(value: string, opacity: string): string {
  const hex = value.trim();
  if (/^#[0-9a-f]{6}$/i.test(hex)) return `${hex}${opacity}`;
  if (/^#[0-9a-f]{3}$/i.test(hex)) {
    const expanded = hex
      .slice(1)
      .split("")
      .map((part) => part + part)
      .join("");
    return `#${expanded}${opacity}`;
  }
  const rgb = hex.match(/^rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)$/i);
  if (rgb) {
    const alphaValue = Number.parseInt(opacity, 16) / 255;
    return `rgba(${rgb[1]}, ${rgb[2]}, ${rgb[3]}, ${alphaValue.toFixed(3)})`;
  }
  return value;
}

/**
 * The hierarchy compiler is intentionally palette-neutral.  Keep the mapping
 * here, at the graph surface boundary, so a VS Code theme can supply semantic
 * roles without making the renderer know about a gallery palette.  The
 * fallbacks are existing graph roles for older theme maps.
 */
export function hierarchyCanvasTokensFor(tokens: Record<string, string>): HierarchyCanvasTokens {
  const pick = (keys: string[], fallback: string): string => {
    for (const key of keys) {
      const value = tokens[key];
      if (typeof value === "string" && value.length > 0) return value;
    }
    return fallback;
  };
  const goalInk = pick(["--hierarchy-goal-outline", "--tg1", "--warm"], "#888888");
  const stageInk = pick(["--hierarchy-stage-outline", "--hull-b", "--edge"], "#888888");
  const goalFill = pick(["--hierarchy-goal-fill", "--tg1", "--canvas"], "#888888");
  const stageFill = pick(["--hierarchy-stage-fill", "--hull-b", "--canvas"], "#888888");
  const goalHeader = pick(["--hierarchy-goal-header-fill", "--tg1", "--canvas"], goalFill);
  const stageHeader = pick(["--hierarchy-stage-header-fill", "--hull-b", "--canvas"], stageFill);
  return {
    goalFill: tokens["--hierarchy-goal-fill"] || colorWithAlpha(goalFill, "20"),
    stageFill: tokens["--hierarchy-stage-fill"] || colorWithAlpha(stageFill, "2B"),
    goalOutline: goalInk,
    stageOutline: stageInk,
    goalHeaderFill: tokens["--hierarchy-goal-header-fill"] || colorWithAlpha(goalHeader, "42"),
    stageHeaderFill: tokens["--hierarchy-stage-header-fill"] || colorWithAlpha(stageHeader, "42"),
    goalHeaderStroke: pick(["--hierarchy-goal-header-stroke", "--tg1", "--edge"], goalInk),
    stageHeaderStroke: pick(["--hierarchy-stage-header-stroke", "--hull-b", "--edge"], stageInk),
    goalLabel: pick(["--hierarchy-goal-label", "--ink"], "#888888"),
    stageLabel: pick(["--hierarchy-stage-label", "--ink-soft", "--ink"], "#888888"),
    stageStaleOutline: pick(["--hierarchy-stage-stale-outline", "--stale"], stageInk),
  };
}

function hierarchyThemeKey(tokens: HierarchyCanvasTokens): string {
  return JSON.stringify(tokens);
}

interface SceneHierarchy {
  layoutIdentity: string;
  hierarchyIdentity?: string;
  stages: readonly HierarchyCanvasStage[];
  goals: readonly HierarchyPlacedGoal[];
}

/** Scene owns this contract; keeping the narrow structural view here also
 * permits the adapter to remain source-compatible with scenes from before
 * the hierarchy payload was introduced. */
function hierarchyOf(next: Scene | null): SceneHierarchy | null {
  const candidate = (next as (Scene & { hierarchy?: SceneHierarchy }) | null)?.hierarchy;
  if (!candidate || typeof candidate.layoutIdentity !== "string") return null;
  return candidate;
}

function hierarchySurfaceId(hit: HierarchyCanvasHitCommand): string {
  const prefix = `${hit.surfaceKind}:`;
  return hit.surfaceId.startsWith(prefix) ? hit.surfaceId.slice(prefix.length) : hit.surfaceId;
}

/**
 * The canvas and Cytoscape are two renderers of one spatial snapshot.  Keep
 * the comparison deliberately about geometry: hierarchy titles/states and
 * node metadata may still use their existing cross-fades, but a changed
 * address, contour, or hit surface must be committed with the node positions
 * that were solved for that address.
 */
export function sceneGeometryChanged(previous: Scene | null, next: Scene): boolean {
  if (!previous) return true;
  const hierarchyGeometry = (value: Scene | null): unknown => {
    const hierarchy = hierarchyOf(value);
    if (!hierarchy) return null;
    const surface = (item: HierarchyCanvasStage | HierarchyPlacedGoal): unknown => ({
      bounds: item.surface.bounds,
      pieces: item.surface.pieces,
      outlines: item.surface.outlines,
      headerBounds: item.headerBounds,
    });
    return {
      layoutIdentity: hierarchy.layoutIdentity,
      stages: [...hierarchy.stages]
        .map((stage) => ({
          id: stage.id,
          goalId: stage.goalId,
          memberLabels: stage.memberLabels,
          layer0: stage.layer0,
          layer1: stage.layer1,
          leafCount: stage.leafCount,
          surface: surface(stage),
        }))
        .sort((left, right) => left.id.localeCompare(right.id)),
      goals: [...hierarchy.goals]
        .map((goal) => ({
          id: goal.id,
          stageIds: goal.stageIds,
          memberLabels: goal.memberLabels,
          layer0: goal.layer0,
          layer1: goal.layer1,
          leafCount: goal.leafCount,
          surface: surface(goal),
        }))
        .sort((left, right) => left.id.localeCompare(right.id)),
    };
  };
  const geometry = (value: Scene): unknown => ({
    hierarchy: hierarchyGeometry(value),
    nodes: [...value.nodes.values()]
      .map((node) => ({
        label: node.label,
        x: node.x,
        y: node.y,
        w: node.w,
        h: node.h,
        layer: node.layer,
      }))
      .sort((left, right) => left.label.localeCompare(right.label)),
    edges: value.edges.map((edge) => ({
      child: edge.child,
      dep: edge.dep,
      tension: edge.tension,
      points: edge.points,
    })),
    regions: value.regions
      .map((region) => ({
        id: region.id,
        kind: region.kind,
        extents: region.extents,
        outlineD: region.outlineD,
        labelX: region.labelX,
        labelY: region.labelY,
      }))
      .sort((left, right) => left.id.localeCompare(right.id)),
    width: value.width,
    height: value.height,
    bounds: value.bounds,
    laneLabels: value.laneLabels.map((label) => ({ x: label.x, y: label.y })),
  });
  return JSON.stringify(geometry(previous)) !== JSON.stringify(geometry(next));
}

/**
 * Exact cubic → four-quadratic chain (two midpoint subdivisions). The
 * construction guarantees each join point is the midpoint of consecutive
 * quad controls, which is precisely cytoscape's unbundled-bezier chain
 * semantics — so the rendered curve IS the spec's twin-tension cubic to
 * sub-pixel error, instead of a looser two-control approximation.
 */
function cubicToQuadControls(p0: Pt, c1: Pt, c2: Pt, p3: Pt): Pt[] {
  const mid = (a: Pt, b: Pt): Pt => [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
  const splitHalf = (b0: Pt, b1: Pt, b2: Pt, b3: Pt): [Pt[], Pt[]] => {
    const b01 = mid(b0, b1);
    const b12 = mid(b1, b2);
    const b23 = mid(b2, b3);
    const b012 = mid(b01, b12);
    const b123 = mid(b12, b23);
    const j = mid(b012, b123);
    return [
      [b0, b01, b012, j],
      [j, b123, b23, b3],
    ];
  };
  const quadControl = (b0: Pt, b1: Pt, b2: Pt, b3: Pt): Pt => [
    (3 * (b1[0] + b2[0]) - b0[0] - b3[0]) / 4,
    (3 * (b1[1] + b2[1]) - b0[1] - b3[1]) / 4,
  ];
  const [left, right] = splitHalf(p0, c1, c2, p3);
  const quarters = [
    ...splitHalf(left[0], left[1], left[2], left[3]),
    ...splitHalf(right[0], right[1], right[2], right[3]),
  ];
  return quarters.map(([b0, b1, b2, b3]) => quadControl(b0, b1, b2, b3));
}

/** Control points → unbundled-bezier distances/weights along the chord. */
function bezierControls(
  p0: Pt,
  controls: Pt[],
  p3: Pt,
): { weights: number[]; distances: number[] } {
  const dx = p3[0] - p0[0];
  const dy = p3[1] - p0[1];
  const len2 = dx * dx + dy * dy || 1;
  const len = Math.sqrt(len2);
  const weights: number[] = [];
  const distances: number[] = [];
  for (const c of controls) {
    const rx = c[0] - p0[0];
    const ry = c[1] - p0[1];
    weights.push((rx * dx + ry * dy) / len2);
    // signed perpendicular offset; cytoscape measures left-of-chord positive
    distances.push((rx * dy - ry * dx) / len);
  }
  return { weights, distances };
}

function nodeDisplayLabel(node: SceneNode): string {
  const badge =
    node.flagged && node.flagSource === "direct"
      ? "⚑ "
      : node.status === "locked"
        ? "🔒 "
        : "";
  return badge + humanizeLabel(node.label);
}

/**
 * The standing classes one node wears, in declaration order. Exported so the
 * marker grammar — trust fill, lock, proposal, flag — can be asserted without
 * standing up a renderer; `elementsFor` is its only caller.
 */
export function nodeClasses(node: SceneNode): string[] {
  const classes: string[] = [];
  if ((node.status === "verified" || node.status === "locked") && !node.flagged) {
    classes.push("trusted");
  }
  if (node.status === "locked") classes.push("locked");
  if (node.pendingProposals.length > 0) classes.push("has-proposal");
  if (node.flagged && node.flagSource === "direct") classes.push("flag-tip");
  if (node.flagged && (node.flagSource === "inherited" || node.flagInheritedFrom)) classes.push("flag-inherited");
  if (node.edgeless) classes.push("edgeless");
  return classes;
}

export interface NativeEdgeAppearance {
  color: string;
  width: number;
  opacity: number;
  zIndex: number;
  socketRadius: number;
}

/** The same precedence as the edge stylesheet below, without engine classes. */
export function nativeEdgeAppearance(
  edge: SceneEdge,
  dep: SceneNode,
  child: SceneNode,
  dynamic: EdgeView | undefined,
  fieldDimmed: boolean,
  tokens: Record<string, string>,
): NativeEdgeAppearance {
  const token = (key: string): string => tokens[key] ?? "#888888";
  let color = token("--edge");
  let width = 1.6;
  let opacity = 1;
  let zIndex = 1;
  if (edge.kind === "ref") {
    width = 1;
    opacity = 0.5;
    const span = child.layer - dep.layer;
    if (span >= 5) { width = 0.9; opacity = 0.12; }
    else if (span >= 3) opacity = 0.28;
  }
  if (
    (dep.status === "verified" || dep.status === "locked") && !dep.flagged &&
    (child.status === "verified" || child.status === "locked") && !child.flagged
  ) color = token("--edge-soft");
  if (dynamic) {
    if (dynamic.dimmed) opacity = 0.08;
    else if (fieldDimmed && dynamic.cone === null && !dynamic.route) opacity = 0.12;
    // Deeper dependencies keep their standing appearance, exempt from field
    // fading above. Only a direct connection receives the focus accent.
    if (dynamic.cone !== null && dynamic.bright) {
      const pinned = dynamic.cone === "pin";
      color = token(pinned ? "--pin-hi" : "--hov-hi");
      // Keep focus strokes narrower than the default 2-unit native wire pitch.
      // Color and paint order provide emphasis without merging parallel wires.
      width = 1.8;
      opacity = 1;
      zIndex = pinned ? 40 : 38;
    }
    if (dynamic.route) { color = token("--pin-hi"); width = 1.8; opacity = 1; zIndex = 44; }
    if (dynamic.tinted) { color = token("--bad"); width = 1.6; opacity = 0.55; }
  }
  // Match the existing circle marker's radius and arrow-scale. Native markers
  // are centered on the supplied ports, rather than engine-adjusted endpoints.
  const socketRadius = Math.max(Math.pow(width * 13.37, 0.9), 29) * 0.8 * 0.15;
  return { color, width, opacity, zIndex, socketRadius };
}

/** Remove only zero-length consecutive segments; all native corners survive. */
export function nativeEdgePoints(edge: SceneEdge): readonly { x: number; y: number }[] {
  if (!edge.points) throw new Error(`Native edge ${edgeKey(edge.child, edge.dep)} has no path`);
  const points: Array<{ x: number; y: number }> = [];
  for (const point of edge.points) {
    if (!Number.isFinite(point.x) || !Number.isFinite(point.y)) {
      throw new Error(`Native edge ${edgeKey(edge.child, edge.dep)} has a non-finite point`);
    }
    const previous = points.at(-1);
    if (!previous || previous.x !== point.x || previous.y !== point.y) points.push(point);
  }
  if (points.length < 2) throw new Error(`Native edge ${edgeKey(edge.child, edge.dep)} has no drawable segment`);
  return points;
}

export function buildStylesheet(tokens: Record<string, string>): cytoscape.StylesheetJson {
  const t = (key: string): string => tokens[key] ?? "#888888";
  // Each standing-state rule keeps its colour. Scale changes contrast against
  // the actual containing surface, independently of lens/insertion opacity.
  const nodeColor = (key: string) => (element: cytoscape.NodeSingular): string => {
    const strength = element.data("scaleStrength") ?? 1;
    return strength === 1 ? t(key)
      : blendColor(t(key), element.data("scaleBackdrop") ?? t("--canvas"), strength);
  };
  const wireOpacity = (base: number) => (element: cytoscape.EdgeSingular): number =>
    base * (element.data("scaleWireStrength") ?? 1);
  return [
    {
      // the shift-drag rubber band; box results route through policy, the
      // engine's own selection state stays inert (autounselectify)
      selector: "core",
      // partial core styles are valid at runtime; the typings want every key
      style: {
        "selection-box-color": t("--pin-lo"),
        "selection-box-border-color": t("--pin-hi"),
        "selection-box-border-width": 1.2,
        "selection-box-opacity": 0.12,
      } as unknown as cytoscape.Css.Core,
    },
    {
      selector: "node",
      style: {
        shape: "round-rectangle",
        width: "data(w)",
        height: "data(h)",
        // Labels use a screen-space Canvas; node geometry stays fixed.
        label: "",
        "background-color": nodeColor("--warm-fill"),
        "border-color": nodeColor("--warm"),
        "border-width": 1.4,
        "z-index": 10,
      },
    },
    {
      // review-cascade crossfade only — motion is state change, never focus
      selector: "node.xfade",
      // 240 = implicit milliseconds (cytoscape time type)
      style: { "transition-property": "background-color, border-color", "transition-duration": 240 },
    },
    { selector: "node.trusted", style: { "background-color": nodeColor("--ok-fill"), "border-color": nodeColor("--ok") } },
    { selector: "node.locked", style: { "border-color": nodeColor("--ok-strong"), "border-width": 2.2 } },
    // A pending node-edit proposal wears the flag tip's border grammar in
    // yellow. It is declared before the flag rules so that on a node carrying
    // both, flag red wins the border outright.
    { selector: "node.has-proposal", style: { "border-color": nodeColor("--propose"), "border-width": 2.6 } },
    { selector: "node.flag-tip", style: { "border-color": nodeColor("--bad"), "border-width": 2.6 } },
    { selector: "node.flag-inherited", style: { "border-color": nodeColor("--bad"), "border-width": 1.2, "border-style": "dashed" } },
    { selector: "node.flag-tip.flag-inherited", style: { "border-width": 2.6 } },
    // Flagged *and* proposed: the border is spoken for, so the proposal keeps a
    // yellow overlay wash instead. Overlay is the one additive layer the node
    // has left — it takes nothing from the flag and nothing from the fill,
    // which still carries trust status. Interaction uses outer outlines and
    // leaves this standing-state cue intact.
    { selector: "node.has-proposal.flag-tip", style: { "overlay-color": t("--propose"), "overlay-opacity": 0.18, "overlay-padding": 4 } },
    { selector: "node.has-proposal.flag-inherited", style: { "overlay-color": t("--propose"), "overlay-opacity": 0.18, "overlay-padding": 4 } },
    { selector: "node.edgeless", style: { opacity: 0.75 } },
    // Lenses may dim nodes; selecting or hovering a dependency cone does not.
    { selector: "node.dimmed", style: { opacity: 0.14, "z-index": 4 } },
    // Pointer hover and the explicit selection/comparison/probe endpoints use an outline,
    // preserving both the interior and the status border. Metrics are updated
    // only for these nodes when zoom changes.
    { selector: "node.pointer-hover, node.halo, node.compare-target, node.wb-hl", style: {
      "outline-color": t("--hov-hi"), "outline-width": "data(interactionOutlineWidth)",
      "outline-offset": "data(interactionOutlineOffset)", "z-index": 40,
    } as unknown as cytoscape.Css.Node },
    { selector: "node.halo, node.compare-target, node.wb-hl", style: {
      "outline-color": t("--pin-hi"),
    } as unknown as cytoscape.Css.Node },
    // The reader Canvas supplies the stronger contour; never stack both.
    { selector: "node.reader-subject", style: {
      "outline-width": 0, "z-index": 45,
    } as unknown as cytoscape.Css.Node },
    {
      selector: "edge",
      style: {
        "curve-style": "unbundled-bezier",
        "control-point-weights": "data(cpw)",
        "control-point-distances": "data(cpd)",
        // the cubic→quad frame is the socket-to-socket chord; without this
        // cytoscape frames on boundary intersections and every curve skews
        // ("endpoints" is valid at runtime; @types lags the enum)
        "edge-distances": "endpoints" as unknown as "intersection",
        "source-endpoint": "data(sourceEp)",
        "target-endpoint": "data(targetEp)",
        width: 1.6,
        "line-color": t("--edge"),
        opacity: wireOpacity(1),
        "source-arrow-shape": "circle",
        "target-arrow-shape": "circle",
        "source-arrow-color": t("--edge"),
        "target-arrow-color": t("--edge"),
        "arrow-scale": 0.8,
        "z-index": 1,
        events: "no", // edges carry no interactions; clicks fall through to nodes/canvas
      },
    },
    { selector: "edge.ref", style: { width: 1.0, opacity: wireOpacity(0.5) } },
    // Rest-state presence falls with span. Direct focus connections and
    // explicit routes override it; deeper cone edges keep their rest style.
    { selector: "edge.ref-mid", style: { opacity: wireOpacity(0.28) } },
    { selector: "edge.ref-far", style: { width: 0.9, opacity: wireOpacity(0.12) } },
    { selector: "edge.bedrock", style: { "line-color": t("--edge-soft"), "source-arrow-color": t("--edge-soft"), "target-arrow-color": t("--edge-soft") } },
    { selector: "edge.dim-e", style: { opacity: wireOpacity(0.08) } },
    { selector: "edge.field-dim-e", style: { opacity: wireOpacity(0.12) } },
    {
      selector: "edge.cone-pin-bright-e",
      style: { "line-color": t("--pin-hi"), "source-arrow-color": t("--pin-hi"), "target-arrow-color": t("--pin-hi"), opacity: 1, width: 1.8, "z-index": 40 },
    },
    {
      selector: "edge.cone-hov-bright-e",
      style: { "line-color": t("--hov-hi"), "source-arrow-color": t("--hov-hi"), "target-arrow-color": t("--hov-hi"), opacity: 1, width: 1.8, "z-index": 38 },
    },
    {
      selector: "edge.route-e",
      style: { "line-color": t("--pin-hi"), "source-arrow-color": t("--pin-hi"), "target-arrow-color": t("--pin-hi"), width: 1.8, opacity: 1, "z-index": 44 },
    },
    { selector: "edge.tinted", style: { "line-color": t("--bad"), "source-arrow-color": t("--bad"), "target-arrow-color": t("--bad"), opacity: 0.55, width: 1.6 } },
  ];
}

/** Shell hooks for renderer chrome the panel persists (minimap collapse). */
export interface RendererUiOptions {
  minimapCollapsed?: boolean;
  onMinimapToggle?: (collapsed: boolean) => void;
}

export function createRenderer(
  host: HTMLElement,
  tokens: Record<string, string>,
  ui?: RendererUiOptions,
): GraphRenderer {
  host.style.position = "relative";
  host.style.overflow = "hidden";
  // The pointer cursor is written on `host`, never on `cyHost`: cytoscape
  // observes its container's style attribute (a MutationObserver feeding its
  // debounced onResize), so a cursor write there emits a `resize` ~80 ms
  // later and the pan/zoom/resize handler below would clear the hover it
  // had just applied.
  const underlay = document.createElement("canvas");
  underlay.style.cssText = "position:absolute;inset:0;width:100%;height:100%;pointer-events:none;";
  const cyHost = document.createElement("div");
  cyHost.style.cssText = "position:absolute;inset:0;z-index:0;";
  host.appendChild(underlay);
  host.appendChild(cyHost);
  const labelCanvas = document.createElement("canvas");
  labelCanvas.dataset.graphNodeLabels = "";
  labelCanvas.setAttribute("aria-hidden", "true");
  labelCanvas.style.cssText = "position:absolute;inset:0;width:100%;height:100%;pointer-events:none;z-index:1;";
  host.appendChild(labelCanvas);
  const labelLayer = createNodeLabelLayer(host, labelCanvas, GRAPH_LABEL_FONT_FAMILY);
  // Separate transparent layers keep reference motion independent of native
  // wire/hierarchy paint and of the persistent subject marker. Each can mask
  // its own interior without erasing another object's emphasis.
  const subjectOverlay = document.createElement("canvas");
  const referenceOverlay = document.createElement("canvas");
  for (const [canvas, role] of [[subjectOverlay, "reader-subject"], [referenceOverlay, "reference"]] as const) {
    canvas.dataset.graphEmphasis = role;
    canvas.setAttribute("aria-hidden", "true");
    canvas.style.cssText = "position:absolute;inset:0;width:100%;height:100%;pointer-events:none;z-index:1;";
    host.appendChild(canvas);
  }
  const contextOverlay = document.createElement("div");
  contextOverlay.dataset.viewportContext = "";
  contextOverlay.setAttribute("role", "group");
  contextOverlay.setAttribute("aria-label", "Names in view");
  contextOverlay.style.cssText = "position:absolute;inset:0;pointer-events:none;z-index:2;";
  const contextStyle = document.createElement("style");
  // Fade only the backing, multiplying any alpha already in the theme colour.
  // An isolated stacking context keeps it behind the text and above the base.
  contextStyle.textContent = `[data-viewport-context] > button { isolation:isolate; }
    [data-viewport-context] > button::before {
      content:""; position:absolute; inset:0; z-index:-1; pointer-events:none;
      background:var(--context-header-ink); opacity:var(--context-header-strength, 0);
    }`;
  contextOverlay.append(contextStyle);
  const contextOverflow = document.createElement("details");
  contextOverflow.hidden = true;
  contextOverflow.style.cssText = `position:absolute;right:8px;bottom:8px;width:200px;pointer-events:auto;font:11px ${GRAPH_LABEL_FONT_FAMILY};`;
  const contextSummary = document.createElement("summary");
  contextSummary.title = "Visible names that don’t fit on the graph. Choose one to read its contents.";
  contextSummary.style.cssText = "box-sizing:border-box;height:24px;cursor:pointer;padding:4px 8px;border:1px solid;border-radius:4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;";
  const contextList = document.createElement("div");
  contextList.style.cssText = "position:absolute;right:0;bottom:28px;width:100%;box-sizing:border-box;display:flex;flex-direction:column;max-height:160px;overflow:auto;border:1px solid;border-radius:4px;";
  contextOverflow.append(contextSummary, contextList);
  contextOverlay.append(contextOverflow);
  host.append(contextOverlay);
  const chrome = createGraphChrome(host, {
    minimapWidth: MINIMAP_W,
    minimapHeight: MINIMAP_H,
    minimapCollapsed: ui?.minimapCollapsed,
    onMinimapShown: () => syncMinimap(),
    onMinimapToggle: ui?.onMinimapToggle,
  });
  const minimap = chrome.minimap;

  const reducedMotion =
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  let activeTokens = tokens;
  // Resolve the semantic hierarchy palette once at the renderer boundary.
  // The underlay compiler and minimap receive this same object, so theme
  // overrides cannot diverge between the two Canvas surfaces.
  let activeHierarchyTokens = hierarchyCanvasTokensFor(activeTokens);
  let hierarchyScales = new Map<string, HierarchyScale>();
  let hierarchyPaint = new Map<string, HierarchyEmphasis>();
  let hierarchyFills = new Map<string, string>();
  const nodeSurface = new Map<string, string>();
  let hierarchyPaintZoom = NaN;
  let hierarchyInteractionKey = "";
  let scene: Scene | null = null;
  let view: StyleView | null = null;
  let hullOverride: HullMode | null = null;
  let handler: ((event: AdapterEvent) => void) | null = null;
  let regionPaths = new Map<string, Path2D>();
  interface NativeEdgePath {
    edge: SceneEdge;
    path: Path2D;
    source: { x: number; y: number };
    target: { x: number; y: number };
  }
  let nativeEdgePaths: NativeEdgePath[] = [];
  let nativeEdgePaints: Array<NativeEdgePath & { appearance: NativeEdgeAppearance; scaleStrength: number }> = [];
  interface HierarchyGeometryCache {
    layoutIdentity: string;
    paths: Map<string, Path2D>;
  }
  interface HierarchyPlanCache {
    layoutIdentity: string;
    hierarchyIdentity: string;
    themeKey: string;
    plan: HierarchyCanvasRenderPlan;
    geometry: HierarchyGeometryCache;
    hitCandidates: readonly HierarchyCanvasHitCommand[];
  }
  // Geometry is keyed by the placer identity, not by Scene object identity:
  // camera/view updates can therefore redraw without retracing any contour.
  const hierarchyGeometryCache = new Map<string, HierarchyGeometryCache>();
  const hierarchyPlanCache = new Map<string, HierarchyPlanCache>();
  let hierarchyPlan: HierarchyPlanCache | null = null;
  /** Pointer-only presentation state; never enters graph policy or persistence. */
  let hoveredHierarchy: HierarchyCanvasHitCommand | null = null;
  let readerSubject: ReaderSubject | null = null;
  const outlinedNodes = new Set<string>();
  let outlineZoom = 0;
  let referenceLabel: string | null = null;
  let referenceTarget: ReaderSubject | null = null;
  let previewSubject: ReaderSubject | null = null;
  let overflowPreview: ReaderSubject | null = null;
  let overflowPreviewStartedAt = 0;
  let referenceStartedAt = 0;
  let previewStartedAt = 0;
  let referenceRaf = 0;
  const referenceMotionMs = 3000;
  let hoveredCluster: string | null = null;
  let hoveredNode: string | null = null;
  let hoverRegionRaf = 0;
  /** Last applied class string per element — most restyles touch few elements. */
  const lastClasses = new Map<string, string>();
  /** Per-node dynamic classes from the last view. */
  const nodeDynamic = new Map<string, string[]>();
  let labelNodes: Array<{ node: SceneNode; element: cytoscape.NodeSingular; prepared: PreparedNodeLabel; text: string }> = [];
  let viewportInsets: ViewportInsets = { right: 0, bottom: 0 };
  let contextItems: ViewportContextItem[] = [];
  let contextItemByKey = new Map<string, ViewportContextItem>();
  let contextFrameKey = "";
  let contextReadback: ViewportContextResult = { labels: [], overflow: [] };
  let contextTitleSurfaces = new Set<string>();
  const contextButtons = new Map<string, HTMLButtonElement>();
  const overflowButtons = new Map<string, HTMLButtonElement>();

  const cy = cytoscape({
    container: cyHost,
    elements: [],
    style: buildStylesheet(tokens),
    layout: { name: "preset" },
    wheelSensitivity: 0.2,
    pixelRatio: window.devicePixelRatio || 1,
    autoungrabify: true, // native node coordinates stay fixed; plain drag pans
    // modifier+drag rubber band (plain drag stays panning); selection lives in
    // the policy state, so the engine's :selected is disabled outright
    boxSelectionEnabled: true,
    autounselectify: true,
  });

  function centeredPan(center: { x: number; y: number }, zoom: number): { x: number; y: number } {
    return {
      x: (host.clientWidth - viewportInsets.right) / 2 - center.x * zoom,
      y: (host.clientHeight - (viewportInsets.bottom ?? 0)) / 2 - center.y * zoom,
    };
  }

  function hullNow(): HullView {
    // evaluated against the live camera so bands appear and counter-scale their
    // labels during the glide, not on settle; hull strength is binary in/out of
    // the band
    if (hullOverride) return { bands: hullOverride, strength: 1 };
    return view ? hullViewForLens(view.lens, cy.zoom()) : { bands: "none", strength: 0 };
  }

  function syncMinimap(): void {
    if (!scene || chrome.isMinimapCollapsed()) return;
    const ctx = minimap.getContext("2d");
    if (!ctx) return;
    const extent = cy.extent();
    drawMinimap(
      ctx,
      scene,
      { x0: extent.x1, y0: extent.y1,
        x1: extent.x2 - viewportInsets.right / cy.zoom(),
        y1: extent.y2 - (viewportInsets.bottom ?? 0) / cy.zoom() },
      activeTokens,
      window.devicePixelRatio || 1,
      activeHierarchyTokens,
    );
  }

  const contextKey = (item: { kind: string; id: string }): string => `${item.kind}:${item.id}`;

  function readerSurfaceId(subject: ReaderSubject | null): string | null {
    if (subject?.kind === "stage") return `stage:${subject.id}`;
    if (subject?.kind === "region") return `goal:${subject.id}`;
    return null;
  }

  function styleContextButton(button: HTMLButtonElement, item: ViewportContextItem): void {
    button.textContent = item.text;
    button.title = `${item.text}\n${item.id}`;
    button.setAttribute("aria-label", `Read ${item.text} (${item.id})`);
    button.style.background = activeTokens["--canvas"] ?? "var(--vscode-editor-background, #202020)";
    button.style.font = hierarchyTitleFont(item.kind);
    button.style.color = readerSurfaceId(readerSubject) === contextKey(item) ? activeTokens["--pin-hi"]
      : item.kind === "goal" ? activeHierarchyTokens.goalLabel : activeHierarchyTokens.stageLabel;
    // A name is an annotation, not another framed container. Keep a quiet
    // backing for legibility over paths; hierarchy is carried by typography.
    button.style.borderColor = "transparent";
    button.style.borderRadius = "3px";
    styleContextEmphasis(button, item);
  }

  function styleContextEmphasis(button: HTMLButtonElement, item: ViewportContextItem): void {
    // Only the backing changes contrast; the name itself stays fully legible.
    // The overflow list is ordinary UI, independent of the camera scale.
    if (button.parentElement !== contextOverlay) return;
    button.style.backgroundColor = hierarchyFills.get(contextKey(item)) ?? activeTokens["--canvas"];
    const strength = hierarchyPaint.get(contextKey(item))?.headerAlpha ?? 0;
    const ink = item.kind === "goal" ? activeHierarchyTokens.goalHeaderFill : activeHierarchyTokens.stageHeaderFill;
    button.style.setProperty("--context-header-ink", ink);
    button.style.setProperty("--context-header-strength", String(strength));
  }

  function syncScaleEmphasis(zoom: number): void {
    const located = currentPreview() ?? referenceTarget;
    const interactionKey = `${readerSubject?.kind}:${readerSubject?.id}|${located?.kind}:${located?.id}|${hoveredHierarchy?.surfaceId}`;
    if (hierarchyPaintZoom === zoom && hierarchyInteractionKey === interactionKey) return;
    hierarchyPaintZoom = zoom;
    hierarchyInteractionKey = interactionKey;
    const activeSurfaces = new Set([
      readerSurfaceId(readerSubject), readerSurfaceId(located), hoveredHierarchy?.surfaceId,
    ]);
    hierarchyPaint = new Map([...hierarchyScales].map(([key, scale]) =>
      [key, hierarchyEmphasis(scale, zoom, activeSurfaces.has(key))]));
    const canvas = activeTokens["--canvas"] ?? "#202020";
    hierarchyFills = new Map();
    for (const goal of scene?.hierarchy.goals ?? []) {
      const key = `goal:${goal.id}`;
      hierarchyFills.set(key, blendColor(activeHierarchyTokens.goalFill, canvas, hierarchyPaint.get(key)!.bodyStrength));
    }
    for (const stage of scene?.hierarchy.stages ?? []) {
      const key = `stage:${stage.id}`;
      const parent = hierarchyFills.get(`goal:${stage.goalId}`) ?? canvas;
      hierarchyFills.set(key, blendColor(activeHierarchyTokens.stageFill, parent, hierarchyPaint.get(key)!.bodyStrength));
    }
    // One paint-data update per changed zoom/state, never per pan. Opaque
    // colours preserve occlusion; paths and standing-state classes are reused.
    const strengths = new Map<string, number>();
    cy.batch(() => {
      for (const node of scene?.nodes.values() ?? []) {
        const dynamic = view?.nodes.get(node.label);
        const active = dynamic?.hovered || dynamic?.halo || dynamic?.compared || dynamic?.highlighted || dynamic?.route
          || (readerSubject?.kind === "node" && readerSubject.id === node.label)
          || (located?.kind === "node" && located.id === node.label);
        const strength = active ? 1 : nodeEmphasis(Math.min(node.w, node.h), zoom);
        strengths.set(node.label, strength);
        const backdrop = hierarchyFills.get(nodeSurface.get(node.label) ?? "") ?? canvas;
        const element = cy.getElementById(node.label);
        if (element.data("scaleStrength") !== strength || element.data("scaleBackdrop") !== backdrop) {
          element.data({ scaleStrength: strength, scaleBackdrop: backdrop });
        }
      }
      const strengthFor = (edge: SceneEdge): number => {
        const dynamic = view?.edges.get(edgeKey(edge.child, edge.dep));
        const active = !!dynamic && (dynamic.cone !== null || dynamic.route || dynamic.tinted);
        return wireEmphasis(strengths.get(edge.dep) ?? 1, strengths.get(edge.child) ?? 1, active);
      };
      for (const paint of nativeEdgePaints) paint.scaleStrength = strengthFor(paint.edge);
      for (const edge of scene?.edges ?? []) {
        if (edge.points !== undefined) continue;
        const element = cy.getElementById(edgeKey(edge.child, edge.dep));
        const strength = strengthFor(edge);
        if (element.data("scaleWireStrength") !== strength) element.data("scaleWireStrength", strength);
      }
    });
    for (const [key, button] of contextButtons) {
      styleContextEmphasis(button, contextItemByKey.get(key)!);
    }
  }

  function contextButton(item: ViewportContextItem, overflow: boolean): HTMLButtonElement {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.contextKind = item.kind;
    button.dataset.contextId = item.id;
    // Attached names are graph annotations: let Cytoscape own their pointer
    // gesture, including its drag threshold, panning and modifier rubber band.
    // The native tap path resolves their rendered bounds before other graph
    // hits. Buttons still provide focus and keyboard activation; the overflow
    // menu keeps ordinary DOM pointer ownership.
    button.style.cssText = `box-sizing:border-box;${overflow ? "flex:none;text-align:left;" : "position:absolute;left:0;top:0;height:24px;"}` +
      `padding:3px 9px;border:1px solid;border-radius:4px;pointer-events:${overflow ? "auto" : "none"};cursor:pointer;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;`;
    styleContextButton(button, item);
    if (overflow) button.style.order = String(contextItems.indexOf(item));
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      if (overflow) {
        contextOverflow.open = false;
        setOverflowPreview(null);
      }
      handler?.({ kind: "click-hierarchy", surface: item.kind, id: item.id,
        hitId: `hierarchy:${item.kind}:${item.id}`, shift: event.shiftKey, ctrl: event.ctrlKey || event.metaKey });
    });
    if (overflow) {
      const preview = () => setOverflowPreview({ kind: item.kind === "goal" ? "region" : "stage", id: item.id });
      const clear = () => {
        if (overflowPreview?.id === item.id && overflowPreview.kind === (item.kind === "goal" ? "region" : "stage")) {
          setOverflowPreview(null);
        }
      };
      button.addEventListener("pointerenter", preview);
      button.addEventListener("pointerleave", clear);
      button.addEventListener("focus", preview);
      button.addEventListener("blur", clear);
    }
    (overflow ? contextList : contextOverlay).append(button);
    styleContextEmphasis(button, item);
    return button;
  }

  function syncOverflowButtons(): void {
    if (!contextOverflow.open) { setOverflowPreview(null); return; }
    const visible = new Set(contextReadback.overflow.map(contextKey));
    if (overflowPreview && !visible.has(`${overflowPreview.kind === "region" ? "goal" : "stage"}:${overflowPreview.id}`)) {
      setOverflowPreview(null);
    }
    for (const [key, button] of overflowButtons) button.hidden = !visible.has(key);
    for (const item of contextItems) {
      const key = contextKey(item);
      if (!visible.has(key) || overflowButtons.has(key)) continue;
      overflowButtons.set(key, contextButton(item, true));
    }
  }
  contextOverflow.addEventListener("toggle", syncOverflowButtons);
  contextOverflow.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !contextOverflow.open) return;
    event.preventDefault();
    event.stopPropagation();
    contextOverflow.open = false;
    setOverflowPreview(null);
    contextSummary.focus();
  });

  /** Font metrics and text belong to the scene/theme boundary. Camera frames
   * reuse each ID's DOM and perform geometry/position updates only. */
  function refreshContextItems(): void {
    const hierarchy = hierarchyOf(scene);
    const ctx = underlay.getContext("2d");
    contextItems = prepareViewportContext([
      ...(hierarchy?.goals ?? []).map((item) => ({ ...item, kind: "goal" as const })),
      ...(hierarchy?.stages ?? []).map((item) => ({ ...item, kind: "stage" as const })),
    ], (text, kind) => {
      if (ctx) ctx.font = hierarchyTitleFont(kind);
      return ctx?.measureText(text).width ?? text.length * 7;
    });
    contextItemByKey = new Map(contextItems.map((item) => [contextKey(item), item]));
    contextFrameKey = "";
    for (const buttons of [contextButtons, overflowButtons]) {
      for (const [key, button] of buttons) {
        const item = contextItemByKey.get(key);
        if (item) styleContextButton(button, item);
        else { button.remove(); buttons.delete(key); }
      }
    }
    const background = activeTokens["--canvas"] ?? "var(--vscode-editor-background, #202020)";
    const color = activeTokens["--ink"] ?? "var(--vscode-editor-foreground, #eeeeee)";
    for (const element of [contextSummary, contextList]) {
      element.style.background = background;
      element.style.color = color;
      element.style.borderColor = activeHierarchyTokens.goalOutline;
    }
  }

  function refreshLabelMetrics(): void {
    const ctx = labelCanvas.getContext("2d");
    if (!ctx) { labelNodes = []; return; }
    ctx.font = `${NODE_LABEL_REFERENCE_FONT_PX}px ${GRAPH_LABEL_FONT_FAMILY}`;
    const previous = new Map(labelNodes.map((item) => [item.node.label, item]));
    labelNodes = Array.from(scene?.nodes.values() ?? [], (node) => {
      const text = nodeDisplayLabel(node);
      const cached = previous.get(node.label);
      return { node, text, element: cy.getElementById(node.label) as cytoscape.NodeSingular,
        prepared: cached?.text === text ? cached.prepared : prepareNodeLabel(text, (value) => ctx.measureText(value).width) };
    });
  }

  // Paint after Cytoscape's own frame, using its live positions and opacity so
  // labels follow morphs, insertion fades, and lens dimming without restyling.
  function paintNodeLabels(): void {
    const zoom = cy.zoom(), pan = cy.pan();
    const width = host.clientWidth, height = host.clientHeight;
    const locate = currentPreview() ?? referenceTarget;
    const records: NodeLabelRecord[] = [];
    for (const { node, element, prepared, text } of labelNodes) {
      const position = element.position();
      const x = position.x * zoom + pan.x, y = position.y * zoom + pan.y;
      const w = node.w * zoom, h = node.h * zoom;
      if (x + w / 2 < 0 || y + h / 2 < 0 || x - w / 2 > width || y - h / 2 > height) continue;
      const style = view?.nodes.get(node.label);
      const reader = readerSubject?.kind === "node" && readerSubject.id === node.label;
      const hovered = hoveredNode === node.label;
      records.push({ id: node.label, text, prepared, x, y, width: w, height: h,
        opacity: element.effectiveOpacity(), hovered, reader,
        priority: hovered || reader || !!(style?.halo || style?.highlighted || style?.compared || style?.route || style?.workface)
          || (locate?.kind === "node" && locate.id === node.label) });
    }
    labelLayer.draw({ records, zoom, width, height, insets: viewportInsets,
      theme: { ink: activeTokens["--ink"], readerInk: activeTokens["--pin-hi"],
        background: activeTokens["--canvas"], border: activeHierarchyTokens.goalOutline } });
  }
  cy.on("render", paintNodeLabels);

  function syncViewportContext(): void {
    chrome.setViewportInsets(viewportInsets);
    const camera = { zoom: cy.zoom(), pan: cy.pan() };
    syncScaleEmphasis(camera.zoom);
    const frameKey = `${camera.zoom},${camera.pan.x},${camera.pan.y},${host.clientWidth},${host.clientHeight},${viewportInsets.right},${viewportInsets.bottom}`;
    if (contextFrameKey === frameKey) return;
    contextFrameKey = frameKey;
    contextReadback = viewportContext(contextItems, camera,
      { width: host.clientWidth, height: host.clientHeight }, viewportInsets);
    const visible = new Set(contextReadback.labels.map(contextKey));
    contextTitleSurfaces = visible;
    for (const [key, button] of contextButtons) if (button.hidden === visible.has(key)) button.hidden = !visible.has(key);
    for (const label of contextReadback.labels) {
      const key = contextKey(label);
      let button = contextButtons.get(key);
      if (!button) { button = contextButton(contextItemByKey.get(key)!, false); contextButtons.set(key, button); }
      const { x0, x1, y0 } = label.bounds;
      button.style.transform = `translate(${x0}px,${y0}px)`;
      button.style.width = `${x1 - x0}px`;
    }
    const count = contextReadback.overflow.length;
    if (contextOverflow.hidden !== (count === 0)) contextOverflow.hidden = count === 0;
    const summary = `More names in view (${count})`;
    if (contextSummary.textContent !== summary) contextSummary.textContent = summary;
    const overflowBounds = contextOverflowBounds({ width: host.clientWidth, height: host.clientHeight }, viewportInsets);
    const top = overflowBounds.y0 === 8;
    contextOverflow.style.right = `${viewportInsets.right + 8}px`;
    contextOverflow.style.top = top ? "8px" : "auto";
    contextOverflow.style.bottom = top ? "auto" : `${8 + (viewportInsets.bottom ?? 0)}px`;
    contextList.style.top = top ? "28px" : "auto";
    contextList.style.bottom = top ? "auto" : "28px";
    contextOverflow.style.width = `${Math.max(0, overflowBounds.x1 - overflowBounds.x0)}px`;
    contextList.style.maxHeight = `${Math.max(24, Math.min(160, host.clientHeight - (viewportInsets.bottom ?? 0) - 48))}px`;
    syncOverflowButtons();
  }

  function pathsForHierarchy(commands: readonly HierarchyCanvasCommand[]): Map<string, Path2D> {
    const paths = new Map<string, Path2D>();
    for (const command of commands) {
      if (command.kind !== "moveTo" && command.kind !== "lineTo" && command.kind !== "close") continue;
      let path = paths.get(command.pathId);
      if (!path) {
        path = new Path2D();
        paths.set(command.pathId, path);
      }
      if (command.kind === "moveTo") path.moveTo(command.x, command.y);
      else if (command.kind === "lineTo") path.lineTo(command.x, command.y);
      else path.closePath();
    }
    return paths;
  }

  function ensureHierarchyPlan(): HierarchyPlanCache | null {
    const hierarchy = hierarchyOf(scene);
    if (!hierarchy) {
      hierarchyPlan = null;
      return null;
    }
    const layoutIdentity = hierarchy.layoutIdentity;
    const hierarchyIdentity = hierarchy.hierarchyIdentity ?? layoutIdentity;
    const themeTokens = activeHierarchyTokens;
    const themeKey = hierarchyThemeKey(themeTokens);
    if (
      hierarchyPlan?.layoutIdentity === layoutIdentity &&
      hierarchyPlan.hierarchyIdentity === hierarchyIdentity &&
      hierarchyPlan.themeKey === themeKey
    ) {
      return hierarchyPlan;
    }
    const cacheKey = `${layoutIdentity}\u0000${hierarchyIdentity}\u0000${themeKey}`;
    const existing = hierarchyPlanCache.get(cacheKey);
    if (existing) {
      hierarchyPlan = existing;
      return existing;
    }
    let geometry = hierarchyGeometryCache.get(layoutIdentity);
    // The command compiler consumes exact placer outlines.  It is therefore
    // the right place to materialize both paint commands and the hit map; the
    // Path2D objects themselves are retained separately by layout identity.
    const plan = compileHierarchyCanvasPlan(
      { stages: hierarchy.stages.map((stage) => ({ ...stage, title: humanizeLabel(stage.title) })), goals: hierarchy.goals },
      themeTokens,
    );
    if (!geometry) {
      geometry = { layoutIdentity, paths: pathsForHierarchy(plan.commands) };
      hierarchyGeometryCache.clear();
      hierarchyGeometryCache.set(layoutIdentity, geometry);
    }
    const hitCandidates = [...plan.hits.values()].sort(
      (left, right) => right.hitPriority - left.hitPriority || (left.hitTestId < right.hitTestId ? -1 : 1),
    );
    const next: HierarchyPlanCache = { layoutIdentity, hierarchyIdentity, themeKey, plan, geometry, hitCandidates };
    hierarchyPlanCache.clear();
    hierarchyPlanCache.set(cacheKey, next);
    hierarchyPlan = next;
    return next;
  }

  /** Validate and compile native routes before changing the accepted scene. */
  function compileNativePaths(next: Scene): NativeEdgePath[] {
    return next.edges.filter((edge) => edge.points !== undefined).map((edge) => {
      if (!next.nodes.has(edge.dep) || !next.nodes.has(edge.child)) {
        throw new Error(`Native edge ${edgeKey(edge.child, edge.dep)} has a missing endpoint node`);
      }
      const points = nativeEdgePoints(edge);
      const path = new Path2D();
      path.moveTo(points[0].x, points[0].y);
      for (const point of points.slice(1)) path.lineTo(point.x, point.y);
      return { edge, path, source: points[0], target: points[points.length - 1] };
    });
  }

  function refreshNativeEdgePaints(): void {
    // Scene/theme/view changes also affect node contrast and active wire
    // exemptions. Refresh their shared scale data on the next paint.
    hierarchyPaintZoom = NaN;
    if (!scene) { nativeEdgePaints = []; return; }
    const current = scene;
    const fieldDimmed = view !== null && (
      [...view.nodes.values()].some((node) => node.cone !== null)
    );
    nativeEdgePaints = nativeEdgePaths.map((item) => ({
      ...item,
      scaleStrength: 1,
      appearance: nativeEdgeAppearance(
        item.edge, current.nodes.get(item.edge.dep)!, current.nodes.get(item.edge.child)!,
        view?.edges.get(edgeKey(item.edge.child, item.edge.dep)), fieldDimmed, activeTokens,
      ),
    })).sort((left, right) => left.appearance.zIndex - right.appearance.zIndex);
  }

  /** Publish nodes, native routes, and hierarchy paint/hit geometry together. */
  function commitScene(next: Scene, structuralGeometry: boolean, paths: NativeEdgePath[]): void {
    cancelHoverProbe();
    clearInteractiveHover(false, false);
    if (structuralGeometry) {
      hierarchyPlan = null;
      hierarchyPlanCache.clear();
      hierarchyGeometryCache.clear();
    }
    scene = next;
    const hierarchy = hierarchyOf(next);
    hierarchyScales = prepareHierarchyScales(hierarchy?.goals ?? [], hierarchy?.stages ?? []);
    nodeSurface.clear();
    for (const goal of hierarchy?.goals ?? []) {
      for (const label of goal.memberLabels) nodeSurface.set(label, `goal:${goal.id}`);
    }
    for (const stage of hierarchy?.stages ?? []) {
      for (const label of stage.memberLabels) nodeSurface.set(label, `stage:${stage.id}`);
    }
    hierarchyPaintZoom = NaN;
    refreshLabelMetrics();
    refreshContextItems();
    for (const id of next.nodes.keys()) {
      if (!nodeDynamic.has(id)) nodeDynamic.set(id, []);
    }
    nativeEdgePaths = paths;
    refreshNativeEdgePaints();
    // Target membership records feed Goal-box interaction/workbench metadata,
    // but Goal geometry is owned exclusively by the hierarchy Canvas plan.
    // Only analytical cluster regions have legacy hull paths.
    regionPaths = new Map(
      next.regions
        .filter((region) => region.kind === "cluster")
        .map((region) => [region.id, new Path2D(region.outlineD)]),
    );
    if (readerSubject && !subjectExists(readerSubject)) readerSubject = null;
    if (readerSubject?.kind === "node") cy.getElementById(readerSubject.id).addClass("reader-subject");
    if (referenceTarget && !subjectExists(referenceTarget)) {
      referenceLabel = null;
      referenceTarget = null;
    }
    if (previewSubject && !subjectExists(previewSubject)) previewSubject = null;
    if (overflowPreview && !subjectExists(overflowPreview)) overflowPreview = null;
    refreshLocateMotion();
  }

  function drawHierarchy(ctx: CanvasRenderingContext2D, zoom: number): void {
    const cached = ensureHierarchyPlan();
    if (!cached) return;
    const activeSurface = readerSurfaceId(readerSubject);
    for (const command of cached.plan.commands) {
      // Paths and hit geometry were compiled at publication; neither consumes
      // zoom styling or needs replaying on a camera frame.
      if (command.kind === "moveTo" || command.kind === "lineTo" || command.kind === "close" || command.kind === "hit") continue;
      const emphasis = hierarchyPaint.get(command.surfaceId)!;
      switch (command.kind) {
        case "fill": {
          const path = cached.geometry.paths.get(command.pathId);
          if (path) {
            // Precomposited opaque fills vary contrast without exposing what
            // is behind a structure or accumulating translucent washes.
            ctx.globalAlpha = 1;
            ctx.fillStyle = hierarchyFills.get(command.surfaceId) ?? command.fillStyle;
            ctx.fill(path, command.fillRule);
          }
          break;
        }
        case "stroke": {
          const path = cached.geometry.paths.get(command.pathId);
          if (path) {
            ctx.globalAlpha = command.lineDash ? 1 : emphasis.borderAlpha;
            ctx.strokeStyle = command.strokeStyle;
            ctx.lineWidth = command.lineDash ? command.lineWidth : 1 / zoom;
            // Restored immediately: the dash belongs to this one surface, and
            // every later stroke in the phase shares this context.
            if (command.lineDash) ctx.setLineDash([...command.lineDash]);
            ctx.stroke(path);
            if (command.lineDash) ctx.setLineDash([]);
          }
          break;
        }
        case "header":
          ctx.globalAlpha = emphasis.headerAlpha;
          ctx.fillStyle = command.fillStyle;
          ctx.strokeStyle = command.strokeStyle;
          ctx.lineWidth = 1 / zoom;
          ctx.fillRect(
            command.bounds.x0,
            command.bounds.y0,
            command.bounds.x1 - command.bounds.x0,
            command.bounds.y1 - command.bounds.y0,
          );
          // One restrained divider; a second rectangle around every header
          // made enclosure furniture look like routed wires.
          ctx.globalAlpha = emphasis.borderAlpha;
          ctx.beginPath();
          ctx.moveTo(command.divider.x0, command.divider.y);
          ctx.lineTo(command.divider.x1, command.divider.y);
          ctx.stroke();
          break;
        case "label":
          // One title per surface: the attached viewport label replaces the
          // clipped or unreadable original in this same camera frame.
          if (command.role === "title" && contextTitleSurfaces.has(command.surfaceId)) break;
          // Header bounds are the exact clipping box from the placer.  Font
          // size counter-scales with the live camera so labels remain a
          // restrained structural cue instead of a second node layer.
          if (command.y < command.bounds.y0 || command.y > command.bounds.y1) break;
          ctx.save();
          ctx.beginPath();
          ctx.rect(
            command.bounds.x0,
            command.bounds.y0,
            command.bounds.x1 - command.bounds.x0,
            command.bounds.y1 - command.bounds.y0,
          );
          ctx.clip();
          ctx.globalAlpha = 1;
          ctx.fillStyle = command.role === "title" && command.surfaceId === activeSurface
            ? activeTokens["--pin-hi"] : command.color;
          ctx.font = command.role === "title"
            ? `${hierarchyTitleWeight(command.surfaceKind)} ${hierarchyTitleWorldSize(command.surfaceKind, zoom)}px ${GRAPH_LABEL_FONT_FAMILY}`
            : `400 ${Math.min(12, 10.5 / zoom)}px ${GRAPH_LABEL_FONT_FAMILY}`;
          ctx.textAlign = "left";
          ctx.textBaseline = "alphabetic";
          ctx.fillText(command.text, command.x, command.y);
          ctx.restore();
          break;
      }
    }
    ctx.globalAlpha = 1;
    if (hoveredHierarchy) {
      const path = cached.geometry.paths.get(`${hoveredHierarchy.surfaceId}:outline-path`);
      if (path) {
        // Keep the affordance one rendered thickness at every strategic zoom.
        ctx.save();
        ctx.strokeStyle = activeTokens["--hov-hi"];
        ctx.lineWidth = 2.2 / Math.max(zoom, 0.001);
        ctx.setLineDash([]);
        ctx.stroke(path);
        ctx.restore();
      }
    }
  }

  function referenceSubject(label: string): ReaderSubject | null {
    if (scene?.nodes.has(label)) return { kind: "node", id: label };
    const stage = scene?.hierarchy.stages.find((item) => item.prenodeLabel === label);
    return stage ? { kind: "stage", id: stage.id } : null;
  }

  function subjectExists(subject: ReaderSubject): boolean {
    if (!scene) return false;
    switch (subject.kind) {
      case "node": return scene.nodes.has(subject.id);
      case "stage": return scene.hierarchy.stages.some((item) => item.id === subject.id);
      case "region": return scene.regions.some((item) => item.id === subject.id) ||
        scene.hierarchy.goals.some((item) => item.id === subject.id);
      case "draft": return scene.drafts.some((item) => item.handle === subject.id);
    }
  }

  function subjectBounds(subject: ReaderSubject): HierarchyRect | null {
    if (!scene || subject.kind === "draft") return null;
    if (subject.kind === "node") {
      const node = scene.nodes.get(subject.id);
      if (!node) return null;
      const element = cy.getElementById(subject.id);
      const { x, y } = element.nonempty() ? element.position() : node;
      return { x0: x - node.w / 2, x1: x + node.w / 2, y0: y - node.h / 2, y1: y + node.h / 2 };
    }
    if (subject.kind === "stage") return scene.hierarchy.stages.find((item) => item.id === subject.id)?.surface.bounds ?? null;
    return scene.hierarchy.goals.find((item) => item.id === subject.id)?.surface.bounds ?? null;
  }

  function markPath(subject: ReaderSubject): { path: Path2D; borderWidth: number } | null {
    if (!scene) return null;
    if (subject.kind === "node") {
      const node = scene.nodes.get(subject.id);
      if (!node) return null;
      const ele = cy.getElementById(subject.id);
      const { x, y } = ele.nonempty() ? ele.position() : node;
      const x0 = x - node.w / 2, x1 = x + node.w / 2;
      const y0 = y - node.h / 2, y1 = y + node.h / 2;
      const r = Math.min(8, node.w / 4, node.h / 4);
      const path = new Path2D(`M${x0 + r} ${y0}H${x1 - r}Q${x1} ${y0} ${x1} ${y0 + r}` +
        `V${y1 - r}Q${x1} ${y1} ${x1 - r} ${y1}H${x0 + r}` +
        `Q${x0} ${y1} ${x0} ${y1 - r}V${y0 + r}Q${x0} ${y0} ${x0 + r} ${y0}Z`);
      return { path, borderWidth: Number.parseFloat(ele.style("border-width")) || 1.4 };
    }
    if (subject.kind === "draft") return null; // list-only entries have no canvas position
    const cached = ensureHierarchyPlan();
    const hierarchyKind = subject.kind === "stage" ? "stage" : "goal";
    const path = cached?.geometry.paths.get(`${hierarchyKind}:${subject.id}:outline-path`) ??
      (subject.kind === "region" ? regionPaths.get(subject.id) : undefined);
    return path ? { path, borderWidth: 1.4 } : null;
  }

  function paintMark(canvas: HTMLCanvasElement, subject: ReaderSubject | null, dashed: boolean): void {
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const ratio = window.devicePixelRatio || 1;
    const width = Math.round(host.clientWidth * ratio), height = Math.round(host.clientHeight * ratio);
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, width, height);
    if (!subject) return;
    const mark = markPath(subject);
    if (!mark) return;
    const zoom = Math.max(cy.zoom(), 0.001), pan = cy.pan();
    ctx.save();
    ctx.setTransform(ratio * zoom, 0, 0, ratio * zoom, ratio * pan.x, ratio * pan.y);
    const gap = (dashed ? 6 : 3) / zoom;
    const thickness = (dashed ? 1.8 : 2) / zoom;
    const innerWidth = mark.borderWidth + gap * 2;
    ctx.strokeStyle = activeTokens["--pin-hi"] ?? "#888888";
    ctx.globalAlpha = 1;
    ctx.lineJoin = "round";
    ctx.lineCap = "butt";
    ctx.lineWidth = innerWidth + thickness * 2;
    ctx.setLineDash(dashed ? [8 / zoom, 5 / zoom] : []);
    ctx.lineDashOffset = dashed && referenceRaf
      ? -Math.min(referenceMotionMs, performance.now() - locateStartedAt()) * 0.025 / zoom : 0;
    ctx.stroke(mark.path);
    // Retain only the outer shell. This follows exact concave hierarchy
    // contours and preserves every original status border and fill.
    ctx.globalCompositeOperation = "destination-out";
    ctx.globalAlpha = 1;
    ctx.fill(mark.path);
    ctx.setLineDash([]);
    ctx.lineWidth = innerWidth;
    ctx.stroke(mark.path);
    ctx.restore();
  }

  function syncMarks(): void {
    paintMark(subjectOverlay, readerSubject, false);
    paintMark(referenceOverlay, currentPreview() ?? referenceTarget, true);
  }

  function clearReferenceMotion(): void {
    if (referenceRaf) cancelAnimationFrame(referenceRaf);
    referenceRaf = 0;
    referenceLabel = null;
    referenceTarget = null;
    previewSubject = null;
    overflowPreview = null;
  }

  function animateReference(): void {
    referenceRaf = 0;
    const subject = currentPreview() ?? referenceTarget;
    if (!subject || subject.kind === "draft") return;
    if (performance.now() - locateStartedAt() < referenceMotionMs) {
      referenceRaf = requestAnimationFrame(animateReference);
    }
    paintMark(referenceOverlay, subject, true);
  }

  function refreshLocateMotion(): void {
    if (referenceRaf) cancelAnimationFrame(referenceRaf);
    referenceRaf = 0;
    const subject = currentPreview() ?? referenceTarget;
    const started = locateStartedAt();
    if (subject && subject.kind !== "draft" && !reducedMotion && performance.now() - started < referenceMotionMs) {
      referenceRaf = requestAnimationFrame(animateReference);
    }
  }

  function setReference(label: string | null): void {
    referenceTarget = label ? referenceSubject(label) : null;
    referenceLabel = referenceTarget ? label : null;
    referenceStartedAt = performance.now();
    refreshLocateMotion();
    syncUnderlay();
    paintMark(referenceOverlay, currentPreview() ?? referenceTarget, true);
    cy.forceRender();
  }

  function currentPreview(): ReaderSubject | null {
    return overflowPreview ?? previewSubject;
  }

  function locateStartedAt(): number {
    return overflowPreview ? overflowPreviewStartedAt : previewSubject ? previewStartedAt : referenceStartedAt;
  }

  // The names menu temporarily owns the dashed mark, without losing an
  // Outline/Find preview or prose reference underneath it.
  function setOverflowPreview(subject: ReaderSubject | null): void {
    if (subject?.kind === overflowPreview?.kind && subject?.id === overflowPreview?.id) return;
    overflowPreview = subject;
    overflowPreviewStartedAt = performance.now();
    refreshLocateMotion();
    syncUnderlay();
    paintMark(referenceOverlay, currentPreview() ?? referenceTarget, true);
    cy.forceRender();
  }

  function setPreview(subject: ReaderSubject | null): void {
    const next = subject && subjectExists(subject) ? { ...subject } : null;
    if (next?.kind === previewSubject?.kind && next?.id === previewSubject?.id) return;
    previewSubject = next;
    previewStartedAt = performance.now();
    refreshLocateMotion();
    syncUnderlay();
    paintMark(referenceOverlay, currentPreview() ?? referenceTarget, true);
    cy.forceRender();
  }

  function syncUnderlay(): void {
    syncViewportContext();
    const ctx = underlay.getContext("2d");
    if (!ctx) return;
    const ratio = window.devicePixelRatio || 1;
    const cssW = host.clientWidth;
    const cssH = host.clientHeight;
    if (underlay.width !== cssW * ratio || underlay.height !== cssH * ratio) {
      underlay.width = cssW * ratio;
      underlay.height = cssH * ratio;
    }
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, underlay.width, underlay.height);
    if (!scene) return;
    const pan = cy.pan();
    const zoom = cy.zoom();
    ctx.setTransform(ratio * zoom, 0, 0, ratio * zoom, ratio * pan.x, ratio * pan.y);
    // Structural Goal/Stage surfaces are always present in the underlay.
    // Analytical cluster hulls may be painted afterwards; targets are never
    // painted here because their structural representation is the Goal box.
    drawHierarchy(ctx, zoom);
    const hull = hullNow();
    if (hull.bands !== "none") {
      ctx.globalAlpha = hull.strength;
      const labelPx = regionLabelPx(cy.zoom());
      for (const region of scene.regions) {
        if (region.kind !== "cluster") continue;
        const hovered = hoveredCluster === region.id;
        const path = regionPaths.get(region.id);
        if (!path) continue;
        const color = activeTokens[region.colorSlot === 1 ? "--hull-a" : "--hull-b"];
        ctx.fillStyle = color + (hovered ? "2E" : "17");
        ctx.strokeStyle = color;
        ctx.lineWidth = (hovered ? 2.2 : 1.4) / zoom;
        ctx.setLineDash([7, 5]);
        ctx.fill(path);
        ctx.stroke(path);
        ctx.setLineDash([]);
        ctx.fillStyle = color;
        ctx.font = `700 ${labelPx}px ui-monospace, monospace`;
        ctx.fillText(
          region.label.length > 46 ? region.label.slice(0, 45) + "…" : region.label,
          region.labelX,
          region.labelY,
        );
      }
      ctx.globalAlpha = 1;
    }
    ctx.fillStyle = activeTokens["--ink-soft"];
    ctx.font = "600 10.5px ui-monospace, monospace";
    for (const lane of scene.laneLabels) {
      ctx.fillText(lane.text, lane.x - 30, lane.y - 34);
    }
    // Native routes use their exact canvas-down points. Cytoscape still owns
    // the nodes above this canvas, including all node interaction and labels.
    ctx.save();
    ctx.setLineDash([]);
    ctx.lineJoin = "miter";
    ctx.lineCap = "butt";
    for (const { path, source, target, appearance, scaleStrength } of nativeEdgePaints) {
      ctx.strokeStyle = appearance.color;
      ctx.fillStyle = appearance.color;
      ctx.lineWidth = appearance.width;
      ctx.globalAlpha = appearance.opacity * scaleStrength;
      ctx.stroke(path);
      ctx.beginPath();
      ctx.arc(source.x, source.y, appearance.socketRadius, 0, Math.PI * 2);
      ctx.fill();
      ctx.beginPath();
      ctx.arc(target.x, target.y, appearance.socketRadius, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  }

  function syncAll(): void {
    syncUnderlay();
    syncMinimap();
    syncMarks();
    cy.forceRender();
  }

  function clearInteractiveHover(notify: boolean, redraw: boolean): void {
    const hierarchyWasHovered = hoveredHierarchy !== null;
    const clusterWasHovered = hoveredCluster !== null;
    const nodeWasHovered = hoveredNode;
    hoveredHierarchy = null;
    hoveredCluster = null;
    hoveredNode = null;
    host.style.cursor = "";
    if (notify) {
      if (nodeWasHovered) handler?.({ kind: "hover-node", label: null });
      if (clusterWasHovered || hierarchyWasHovered) handler?.({ kind: "hover-region", id: null });
    }
    if (redraw && (hierarchyWasHovered || clusterWasHovered)) syncUnderlay();
    if (nodeWasHovered && !cy.destroyed()) cy.forceRender();
  }

  function cancelHoverProbe(): void {
    if (!hoverRegionRaf) return;
    cancelAnimationFrame(hoverRegionRaf);
    hoverRegionRaf = 0;
  }

  function setClasses(id: string, dynamic: string[]): void {
    const ele = cy.getElementById(id);
    if (ele.empty()) return;
    const base = String(ele.data("base") ?? "");
    const full = dynamic.length > 0 ? `${base} ${dynamic.join(" ")}` : base;
    if (lastClasses.get(id) === full) return;
    lastClasses.set(id, full);
    ele.classes(full);
  }

  function flushNode(id: string, transient?: string): void {
    const dynamic = [...(nodeDynamic.get(id) ?? [])];
    if (transient) dynamic.push(transient);
    if (readerSubject?.kind === "node" && readerSubject.id === id) dynamic.push("reader-subject");
    setClasses(id, dynamic);
  }

  function syncOutlineMetrics(): void {
    const zoom = Math.max(cy.zoom(), 0.001);
    if (zoom === outlineZoom) return;
    outlineZoom = zoom;
    cy.batch(() => {
      for (const id of outlinedNodes) cy.getElementById(id).data({
        interactionOutlineWidth: 1.5 / zoom, interactionOutlineOffset: 6 / zoom,
      });
    });
  }

  /** Keep the ordinary 0.04 zoom floor unless this scene's full bounds,
   * including Canvas-only native routes, need a smaller scale to fit. The
   * value is derived on demand so a resized viewport changes the limit too. */
  function minimumFitZoom(): number {
    if (!scene) return ZOOM_MIN;
    const worldWidth = Math.max(1, scene.bounds.x1 - scene.bounds.x0);
    const worldHeight = Math.max(1, scene.bounds.y1 - scene.bounds.y0);
    const fit = Math.min(
      (host.clientWidth - viewportInsets.right - 80) / worldWidth,
      (host.clientHeight - (viewportInsets.bottom ?? 0) - 80) / worldHeight,
    );
    return Number.isFinite(fit) && fit > 0 ? Math.min(ZOOM_MIN, fit) : ZOOM_MIN;
  }

  let gliding = false;
  let zoomNotify: ReturnType<typeof setTimeout> | undefined;
  let lastNotifiedZoom = -1;
  cy.on("viewport resize", () => {
    // Anchored zoom emits both pan and zoom, followed by one viewport event.
    // Paint once for that camera change; only policy notification waits for quiet.
    cancelHoverProbe();
    clearInteractiveHover(true, false);
    syncOutlineMetrics();
    syncUnderlay();
    syncMinimap();
    syncMarks();
    if (gliding) return;
    clearTimeout(zoomNotify);
    zoomNotify = setTimeout(() => {
      const zoom = cy.zoom();
      if (Math.abs(zoom - lastNotifiedZoom) > 1e-4) {
        lastNotifiedZoom = zoom;
        handler?.({ kind: "zoom-settled", zoom });
      }
    }, 140);
  });

  // --- strategic camera: eased chase toward a wheel-driven target ---
  let camTarget: { zoom: number; px: number; py: number } | null = null;
  let camRaf = 0;
  let frameTimes: number[] = [];
  let lastStats: CameraStats | null = null;

  function stopCamera(): void {
    if (camRaf) cancelAnimationFrame(camRaf);
    camRaf = 0;
    camTarget = null;
    gliding = false;
    cy.stop(true);
  }

  function settle(): void {
    gliding = false;
    if (frameTimes.length > 0) {
      const sorted = [...frameTimes].sort((a, b) => a - b);
      lastStats = {
        frames: sorted.length,
        meanMs: sorted.reduce((s, v) => s + v, 0) / sorted.length,
        p95Ms: sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * 0.95))],
        maxMs: sorted[sorted.length - 1],
      };
    }
    frameTimes = [];
    syncAll();
    lastNotifiedZoom = cy.zoom();
    handler?.({ kind: "zoom-settled", zoom: lastNotifiedZoom });
  }

  function chaseFrame(): void {
    camRaf = 0;
    if (!camTarget) {
      settle();
      return;
    }
    const t0 = performance.now();
    const zoom = cy.zoom();
    const next = zoom + (camTarget.zoom - zoom) * ZOOM_CHASE;
    // anchor the glide under the cursor: keep the graph point at (px, py) fixed
    cy.zoom({ level: next, renderedPosition: { x: camTarget.px, y: camTarget.py } });
    frameTimes.push(performance.now() - t0);
    if (Math.abs(camTarget.zoom - next) < 0.0005) {
      camTarget = null;
      settle();
      return;
    }
    camRaf = requestAnimationFrame(chaseFrame);
  }

  function retarget(deltaY: number, px: number, py: number): void {
    const current = camTarget?.zoom ?? cy.zoom();
    const zoom = Math.min(ZOOM_MAX, Math.max(minimumFitZoom(), current * ZOOM_GAIN ** -deltaY));
    if (reducedMotion) {
      cy.zoom({ level: zoom, renderedPosition: { x: px, y: py } });
      syncAll();
      handler?.({ kind: "zoom-settled", zoom });
      return;
    }
    camTarget = { zoom, px, py };
    gliding = true;
    if (!camRaf) camRaf = requestAnimationFrame(chaseFrame);
  }

  // --- events into the policy loop ---
  cy.on("position", "node", (event) => {
    const id = event.target.id();
    // Scene publication may move thousands of nodes. Only these two node
    // outlines track Cytoscape's intermediate positions; structural marks
    // refresh once with the committed hierarchy snapshot.
    if (readerSubject?.kind === "node" && readerSubject.id === id) {
      paintMark(subjectOverlay, readerSubject, false);
    }
    const locate = currentPreview() ?? referenceTarget;
    if (locate?.kind === "node" && locate.id === id) {
      paintMark(referenceOverlay, { kind: "node", id }, true);
    }
  });
  function hoverNode(node: cytoscape.NodeSingular): void {
    cancelHoverProbe();
    const hadSurfaceHover = hoveredHierarchy !== null || hoveredCluster !== null;
    hoveredHierarchy = null;
    hoveredCluster = null;
    hoveredNode = node.id();
    host.style.cursor = "pointer";
    if (hadSurfaceHover) {
      syncUnderlay();
      handler?.({ kind: "hover-region", id: null });
    }
    handler?.({ kind: "hover-node", label: node.id() });
    cy.forceRender();
  }
  cy.on("mouseover", "node", (e) => {
    if (contextHierarchyAt(e.position)) return;
    hoverNode(e.target as cytoscape.NodeSingular);
  });
  cy.on("mouseout", "node", (e) => {
    if (contextHierarchyAt(e.position)) return;
    hoveredNode = null;
    host.style.cursor = "";
    handler?.({ kind: "hover-node", label: null });
    cy.forceRender();
  });
  cy.on("tap", "node", (e) => {
    if (contextHierarchyAt(e.position)) return;
    const node = e.target as cytoscape.NodeSingular;
    const oe = e.originalEvent as MouseEvent | undefined;
    handler?.({
      kind: "click-node",
      label: node.id(),
      shift: Boolean(oe?.shiftKey),
      ctrl: Boolean(oe?.ctrlKey || oe?.metaKey), // ⌘ carries ctrl semantics on mac
    });
  });
  // Rubber-band results: cytoscape emits `boxend`, then `box` per element in
  // the band, all in the same task — buffer the nodes and flush one policy
  // event on the microtask after.
  let boxBuffer: string[] = [];
  cy.on("box", "node", (e) => {
    const node = e.target as cytoscape.NodeSingular;
    boxBuffer.push(node.id());
  });
  cy.on("boxend", () => {
    queueMicrotask(() => {
      if (boxBuffer.length > 0) handler?.({ kind: "box-select", labels: boxBuffer });
      boxBuffer = [];
    });
  });
  cy.on("dbltap", "node", (e) => {
    if (contextHierarchyAt(e.position)) return;
    const node = e.target as cytoscape.NodeSingular;
    handler?.({ kind: "double-click-node", label: node.id() });
  });
  cy.on("tap", (e) => {
    const contextHit = contextHierarchyAt(e.position);
    if (contextHit) {
      const oe = e.originalEvent as MouseEvent | undefined;
      handler?.({
        kind: "click-hierarchy", surface: contextHit.surfaceKind,
        id: hierarchySurfaceId(contextHit), hitId: contextHit.hitTestId,
        shift: Boolean(oe?.shiftKey), ctrl: Boolean(oe?.ctrlKey || oe?.metaKey),
      });
      return;
    }
    if (e.target !== cy) return; // background only; cy's tap is already drag-aware
    // A fully active analytical lens retains its established interaction
    // ownership. Structural hierarchy hits are the default background layer.
    const region = regionAt(e.position.x, e.position.y);
    if (region) {
      handler?.({ kind: "click-region", id: region });
      return;
    }
    const hierarchyHit = hierarchyAt(e.position.x, e.position.y);
    if (hierarchyHit) {
      const oe = e.originalEvent as MouseEvent | undefined;
      handler?.({
        kind: "click-hierarchy",
        surface: hierarchyHit.surfaceKind,
        id: hierarchySurfaceId(hierarchyHit),
        hitId: hierarchyHit.hitTestId,
        shift: Boolean(oe?.shiftKey),
        ctrl: Boolean(oe?.ctrlKey || oe?.metaKey),
      });
      return;
    }
    const oe = e.originalEvent as MouseEvent | undefined;
    handler?.({
      kind: "blank-click",
      shift: Boolean(oe?.shiftKey),
      ctrl: Boolean(oe?.ctrlKey || oe?.metaKey),
    });
  });
  function hoverHierarchy(hierarchyHit: HierarchyCanvasHitCommand): void {
    const changed =
      hoveredCluster !== null || hoveredHierarchy?.hitTestId !== hierarchyHit.hitTestId;
    const clusterWasHovered = hoveredCluster !== null;
    const nodeWasHovered = hoveredNode;
    hoveredCluster = null;
    hoveredNode = null;
    hoveredHierarchy = hierarchyHit;
    host.style.cursor = "pointer";
    if (nodeWasHovered) handler?.({ kind: "hover-node", label: null });
    if (nodeWasHovered) cy.forceRender();
    if (changed) syncUnderlay();
    if (clusterWasHovered) handler?.({ kind: "hover-region", id: null });
    handler?.({
      kind: "hover-hierarchy",
      surface: hierarchyHit.surfaceKind,
      id: hierarchySurfaceId(hierarchyHit),
      hitId: hierarchyHit.hitTestId,
    });
  }
  cy.on("mousemove", (e) => {
    if (gliding) return;
    const contextHit = contextHierarchyAt(e.position);
    if (contextHit) {
      cancelHoverProbe();
      hoverHierarchy(contextHit);
      return;
    }
    if (e.target !== cy) {
      // Leaving a pointer-transparent title can reveal the same native node,
      // so Cytoscape has no mouseover transition to restore its hover.
      if (!hoveredNode && e.target.isNode()) hoverNode(e.target as cytoscape.NodeSingular);
      return;
    }
    if (hoverRegionRaf) return;
    const { x, y } = e.position;
    hoverRegionRaf = requestAnimationFrame(() => {
      hoverRegionRaf = 0;
      const region = regionAt(x, y);
      if (region) {
        const changed = hoveredCluster !== region || hoveredHierarchy !== null;
        hoveredCluster = region;
        hoveredHierarchy = null;
        host.style.cursor = "pointer";
        if (changed) syncUnderlay();
        handler?.({ kind: "hover-region", id: region });
        return;
      }
      const hierarchyHit = hierarchyAt(x, y);
      if (hierarchyHit) {
        hoverHierarchy(hierarchyHit);
      } else {
        const changed = hoveredCluster !== null || hoveredHierarchy !== null;
        hoveredCluster = null;
        hoveredHierarchy = null;
        host.style.cursor = "";
        if (changed) syncUnderlay();
        handler?.({ kind: "hover-region", id: null });
      }
    });
  });
  const onCanvasMouseLeave = (): void => {
    cancelHoverProbe();
    clearInteractiveHover(true, true);
  };
  cyHost.addEventListener("mouseleave", onCanvasMouseLeave);

  /** Attached DOM names sit above both nodes and nested hierarchy surfaces.
   * Resolve that paint order in the same native hit path used for gestures. */
  function contextHierarchyAt(position: cytoscape.Position | undefined): HierarchyCanvasHitCommand | null {
    if (!position) return null; // Programmatic semantic events need no pointer position.
    const { x, y } = position;
    const zoom = cy.zoom(), pan = cy.pan();
    const px = x * zoom + pan.x, py = y * zoom + pan.y;
    const label = contextReadback.labels.find(({ bounds }) =>
      px >= bounds.x0 && px <= bounds.x1 && py >= bounds.y0 && py <= bounds.y1);
    return label ? ensureHierarchyPlan()?.plan.hits.get(`hierarchy:${label.kind}:${label.id}`) ?? null : null;
  }

  function hierarchyAt(x: number, y: number): HierarchyCanvasHitCommand | null {
    const cached = ensureHierarchyPlan();
    if (!cached) return null;
    const ctx = underlay.getContext("2d");
    if (!ctx) return null;
    // Cytoscape event positions are graph/world coordinates.  Hit paths are
    // stored in that same address space, so test them under an identity
    // transform even though the underlay was last painted with the camera.
    ctx.save();
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    for (const hit of cached.hitCandidates) {
      if (x < hit.bounds.x0 || x > hit.bounds.x1 || y < hit.bounds.y0 || y > hit.bounds.y1) continue;
      const path = cached.geometry.paths.get(`${hit.surfaceId}:outline-path`);
      if (path && ctx.isPointInPath(path, x, y, hit.fillRule)) {
        ctx.restore();
        return hit;
      }
    }
    ctx.restore();
    return null;
  }

  function regionAt(x: number, y: number): string | null {
    if (!scene) return null;
    const hull = hullNow();
    // ghosts are ambience — hit-testing lives only in the full-strength band
    if (hull.bands === "none" || hull.strength < 1) return null;
    const ctx = underlay.getContext("2d");
    if (!ctx) return null;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    for (const region of scene.regions) {
      if (region.kind !== "cluster") continue;
      const path = regionPaths.get(region.id);
      if (path && ctx.isPointInPath(path, x, y)) return region.id;
    }
    return null;
  }

  minimap.addEventListener("click", (e) => {
    if (!scene) return;
    const rect = minimap.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) return;
    const world = toWorld(scene,
      (e.clientX - rect.left) * MINIMAP_W / rect.width,
      (e.clientY - rect.top) * MINIMAP_H / rect.height);
    const zoom = cy.zoom();
    stopCamera();
    cy.pan(centeredPan(world, zoom));
    syncAll();
  });

  function elementsFor(s: Scene): cytoscape.ElementDefinition[] {
    const els: cytoscape.ElementDefinition[] = [];
    for (const node of s.nodes.values()) {
      const classes = nodeClasses(node);
      els.push({
        group: "nodes",
        // Ungrabbable nodes still block native pan unless passthrough is
        // explicit. Keep click and modifier box selection in Cytoscape too.
        pannable: true,
        data: {
          id: node.label,
          w: node.w,
          h: node.h,
          base: classes.join(" "),
        },
        position: { x: node.x, y: node.y },
        classes: classes.join(" "),
      });
    }
    for (const edge of s.edges) {
      if (edge.points !== undefined) continue;
      const dep = s.nodes.get(edge.dep)!;
      const child = s.nodes.get(edge.child)!;
      const p0: [number, number] = [dep.x, dep.y - dep.h / 2];
      const p3: [number, number] = [child.x, child.y + child.h / 2];
      const dy = p0[1] - p3[1];
      const c1: [number, number] = [p0[0], p0[1] - Math.max(24, dy * edge.tension[0])];
      const c2: [number, number] = [p3[0], p3[1] + Math.max(24, dy * edge.tension[1])];
      const { weights, distances } = bezierControls(p0, cubicToQuadControls(p0, c1, c2, p3), p3);
      const classes: string[] = [edge.kind];
      if (edge.kind === "ref") {
        const span = child.layer - dep.layer;
        if (span >= 5) classes.push("ref-far");
        else if (span >= 3) classes.push("ref-mid");
      }
      const trustedEnds =
        (dep.status === "verified" || dep.status === "locked") &&
        !dep.flagged &&
        (child.status === "verified" || child.status === "locked") &&
        !child.flagged;
      if (trustedEnds) classes.push("bedrock");
      els.push({
        group: "edges",
        data: {
          id: edgeKey(edge.child, edge.dep),
          source: edge.dep,
          target: edge.child,
          cpw: weights,
          cpd: distances,
          sourceEp: `0 ${-dep.h / 2}`,
          targetEp: `0 ${child.h / 2}`,
          base: classes.join(" "),
        },
        classes: classes.join(" "),
      });
    }
    return els;
  }

  return {
    setScene(next: Scene): void {
      const structuralGeometry = sceneGeometryChanged(scene, next);
      const paths = compileNativePaths(next);
      const elements = elementsFor(next);
      lastClasses.clear();
      nodeDynamic.clear();
      outlinedNodes.clear();
      cy.batch(() => {
        cy.elements().remove();
        cy.add(elements);
        commitScene(next, structuralGeometry, paths);
      });
      syncAll();
    },
    applyDelta(next: Scene, changes: DeltaChangeSets): Promise<void> {
      const structuralGeometry = sceneGeometryChanged(scene, next);
      const paths = compileNativePaths(next);
      lastClasses.clear();
      nodeDynamic.clear();
      outlinedNodes.clear();
      const wanted = elementsFor(next);
      const wantedIds = new Set(wanted.map((e) => String(e.data.id)));
      const changedSet = new Set(changes.changed);
      const addedSet = new Set(changes.added);
      const cascade: Array<{ id: string }> = [];
      cy.batch(() => {
        for (const ele of cy.elements().toArray()) {
          if (!wantedIds.has(ele.id())) ele.remove();
        }
        for (const def of wanted) {
          const id = String(def.data.id);
          const existing = cy.getElementById(id);
          if (existing.nonempty()) {
            existing.data(def.data as Record<string, unknown>);
            const pos = (def as { position?: { x: number; y: number } }).position;
            if (pos && existing.isNode()) {
              const cur = existing.position();
              const moved = Math.hypot(cur.x - pos.x, cur.y - pos.y);
              if (structuralGeometry) {
                // A prior review cascade may still have a positional
                // animation in flight.  Stop it before publishing this
                // snapshot; otherwise Cytoscape can continue writing an old
                // intermediate position after the atomic commit.
                existing.stop(true);
                existing.position(pos);
              } else if (moved > 0.5 && moved < 400 && !reducedMotion) {
                existing.animate({ position: pos, duration: 240 });
              } else {
                existing.position(pos);
              }
            }
            const cls = String(def.classes ?? "");
            if (changedSet.has(id) && !reducedMotion) {
              cascade.push({ id }); // staggered below, by stratum
            } else {
              existing.classes(cls);
            }
          } else {
            const added = cy.add(def);
            if (addedSet.has(id) && !reducedMotion) {
              added.style("opacity", 0);
              added.animate({
                style: { opacity: 1 },
                duration: 320,
                complete: () => added.removeStyle("opacity"),
              });
            }
          }
        }
        commitScene(next, structuralGeometry, paths);
      });
      if (cascade.length === 0) {
        syncAll();
        return Promise.resolve();
      }
      // Structural positions and surfaces are already the same committed
      // snapshot. Paint them now even when the metadata review cascade keeps
      // running for a few more waves; delaying this would put final-position
      // nodes over the old hierarchy contours.
      if (structuralGeometry) syncAll();
      // review cascades climb the strata: one wave per layer, bottom-up
      const layerOf = (id: string): number => next.nodes.get(id)?.layer ?? 0;
      cascade.sort((a, b) => layerOf(a.id) - layerOf(b.id));
      const layers = [...new Set(cascade.map((c) => layerOf(c.id)))];
      const waveMs = Math.min(90, 600 / Math.max(1, layers.length));
      return new Promise((resolve) => {
        cascade.forEach((entry) => {
          const wave = layers.indexOf(layerOf(entry.id));
          setTimeout(() => {
            const ele = cy.getElementById(entry.id);
            if (ele.nonempty()) {
              // Status changes retain the current interaction classes, even
              // when the reader/selection changed while this wave was waiting.
              flushNode(entry.id, "xfade");
            }
          }, wave * waveMs);
        });
        setTimeout(() => {
          // shed the transition class so later restyles stay instant
          cy.batch(() => {
            for (const entry of cascade) {
              const ele = cy.getElementById(entry.id);
              if (ele.nonempty()) {
                lastClasses.delete(entry.id);
                ele.removeClass("xfade");
              }
            }
          });
          syncAll();
          resolve();
        }, layers.length * waveMs + 320);
      });
    },
    morph(next: Scene): Promise<void> {
      const structuralGeometry = sceneGeometryChanged(scene, next);
      const paths = compileNativePaths(next);
      lastClasses.clear();
      nodeDynamic.clear();
      outlinedNodes.clear();
      const wanted = elementsFor(next);
      const wantedIds = new Set(wanted.map((e) => String(e.data.id)));
      let animations = 0;
      cy.batch(() => {
        for (const ele of cy.elements().toArray()) {
          if (!wantedIds.has(ele.id())) ele.remove();
        }
        for (const def of wanted) {
          const id = String(def.data.id);
          const existing = cy.getElementById(id);
          if (existing.empty()) {
            cy.add(def);
            continue;
          }
          existing.data(def.data as Record<string, unknown>);
          existing.classes(String(def.classes ?? ""));
          const pos = (def as { position?: { x: number; y: number } }).position;
          if (pos && existing.isNode()) {
            const cur = existing.position();
            if (structuralGeometry) {
              // Re-flow changes the containment geometry as well as node
              // positions.  Keep the explicit re-flow observable as one
              // valid snapshot instead of showing old surfaces around moving
              // nodes for the duration of the morph.
              existing.stop(true);
              existing.position(pos);
            } else if (Math.hypot(cur.x - pos.x, cur.y - pos.y) > 0.5 && !reducedMotion) {
              animations += 1;
              existing.animate({ position: pos, duration: 480, easing: "ease-in-out" });
            } else {
              existing.position(pos);
            }
          }
        }
        commitScene(next, structuralGeometry, paths);
      });
      if (structuralGeometry) syncAll();
      return new Promise((resolve) => {
        setTimeout(
          () => {
            if (!structuralGeometry) syncAll();
            resolve();
          },
          animations > 0 ? 520 : 0,
        );
      });
    },
    applyView(next: StyleView): void {
      view = next;
      if (!scene) return;
      let coneActive = false;
      for (const v of next.nodes.values()) {
        if (v.cone !== null) {
          coneActive = true;
          break;
        }
      }
      const previousOutlines = new Set(outlinedNodes);
      outlinedNodes.clear();
      cy.batch(() => {
        for (const [label, v] of next.nodes) {
          const classes: string[] = [];
          if (v.cone === "pin") classes.push(v.tier === "bright" ? "cone-pin-bright" : "cone-pin-rest");
          if (v.cone === "hover") classes.push(v.tier === "bright" ? "cone-hov-bright" : "cone-hov-rest");
          // the workbench-hovered node answers "where is this?" — it never dims
          if (v.dimmed && !v.highlighted) classes.push("dimmed");
          if (v.halo) classes.push("halo");
          if (v.hovered) classes.push("pointer-hover");
          if (v.highlighted) classes.push("wb-hl");
          if (v.compared) classes.push("compare-target");
          if (v.route) classes.push("route");
          if (v.hovered || v.halo || v.highlighted || v.compared) {
            outlinedNodes.add(label);
            if (!previousOutlines.has(label)) {
              const zoom = Math.max(cy.zoom(), 0.001);
              cy.getElementById(label).data({ interactionOutlineWidth: 1.5 / zoom, interactionOutlineOffset: 6 / zoom });
            }
          }
          nodeDynamic.set(label, classes);
          flushNode(label);
        }
        for (const [key, v] of next.edges) {
          const classes: string[] = [];
          if (v.cone === "pin") classes.push(v.bright ? "cone-pin-bright-e" : "cone-pin-e");
          if (v.cone === "hover") classes.push(v.bright ? "cone-hov-bright-e" : "cone-hov-e");
          if (v.dimmed) classes.push("dim-e");
          else if (coneActive && v.cone === null && !v.route) classes.push("field-dim-e");
          if (v.route) classes.push("route-e");
          if (v.tinted) classes.push("tinted");
          setClasses(key, classes);
        }
      });
      refreshNativeEdgePaints();
      if (!gliding) syncAll();
      else cy.forceRender();
    },
    setTheme(nextTokens: Record<string, string>): void {
      activeTokens = nextTokens;
      activeHierarchyTokens = hierarchyCanvasTokensFor(nextTokens);
      refreshContextItems();
      refreshNativeEdgePaints();
      cy.style(buildStylesheet(nextTokens) as unknown as cytoscape.StylesheetJson);
      syncAll();
    },
    setHullMode(mode: HullMode | null): void {
      hullOverride = mode;
      syncUnderlay();
    },
    on(next: (event: AdapterEvent) => void): void {
      handler = next;
    },
    fit(): void {
      if (!scene) {
        cy.fit(undefined, 40);
        syncAll();
        return;
      }
      const bounds = scene.bounds;
      const worldWidth = Math.max(1, bounds.x1 - bounds.x0);
      const worldHeight = Math.max(1, bounds.y1 - bounds.y0);
      const fit = Math.min(
        (host.clientWidth - viewportInsets.right - 80) / worldWidth,
        (host.clientHeight - (viewportInsets.bottom ?? 0) - 80) / worldHeight,
      );
      const zoom = Math.min(ZOOM_MAX, Math.max(minimumFitZoom(), fit));
      cy.zoom(zoom);
      cy.pan(centeredPan({ x: (bounds.x0 + bounds.x1) / 2, y: (bounds.y0 + bounds.y1) / 2 }, zoom));
      syncAll();
    },
    focus(label: string): void {
      const ele = cy.getElementById(label);
      if (ele.nonempty()) {
        stopCamera();
        const zoom = Math.max(cy.zoom(), 0.9);
        const pan = centeredPan(ele.position(), zoom);
        if (reducedMotion) {
          cy.viewport({ pan, zoom });
          syncAll();
        } else {
          cy.animate({
            pan, zoom,
            duration: 350,
            complete: () => syncAll(),
          });
        }
      }
    },
    setReaderSubject(subject: ReaderSubject | null): void {
      const previous = readerSubject;
      const next = subject && (!scene || subjectExists(subject)) ? { ...subject } : null;
      if (previous?.kind === next?.kind && previous?.id === next?.id) return;
      readerSubject = next;
      if (previous?.kind === "node") flushNode(previous.id);
      if (next?.kind === "node") flushNode(next.id);
      for (const key of [readerSurfaceId(previous), readerSurfaceId(next)]) {
        if (!key) continue;
        const item = contextItemByKey.get(key);
        if (!item) continue;
        for (const buttons of [contextButtons, overflowButtons]) {
          const button = buttons.get(key);
          if (button) styleContextButton(button, item);
        }
      }
      syncUnderlay();
      paintMark(subjectOverlay, readerSubject, false);
      cy.forceRender();
    },
    setReference,
    hasReference: () => referenceTarget !== null,
    setPreview,
    revealSubject(subject: ReaderSubject): boolean {
      const bounds = subjectBounds(subject);
      if (!bounds) return false;
      const next = referenceCamera(bounds, { pan: cy.pan(), zoom: cy.zoom() }, {
        width: host.clientWidth, height: host.clientHeight, occludedRight: viewportInsets.right,
        occludedBottom: viewportInsets.bottom,
      });
      stopCamera();
      if (next) cy.viewport(next);
      syncAll();
      return true;
    },
    setViewportInsets(insets: ViewportInsets): void {
      const next = {
        right: Number.isFinite(insets.right) ? Math.max(0, insets.right) : 0,
        bottom: Number.isFinite(insets.bottom) ? Math.max(0, insets.bottom!) : 0,
      };
      if (next.right === viewportInsets.right && next.bottom === viewportInsets.bottom) return;
      viewportInsets = next;
      syncUnderlay();
      syncMinimap();
      cy.forceRender();
    },
    nodeLabels: () => labelLayer.readback(),
    viewportContextLabels(): ViewportContextResult {
      return {
        labels: contextReadback.labels.map((label) => ({ ...label, bounds: { ...label.bounds } })),
        overflow: contextReadback.overflow.map((label) => ({ ...label })),
      };
    },
    revealReference(label: string): boolean {
      if (!scene) return false;
      const node = scene.nodes.get(label);
      const stage = node ? undefined : scene.hierarchy.stages.find((item) => item.prenodeLabel === label);
      if (!node && !stage) return false;
      const bounds: HierarchyRect = node
        ? { x0: node.x - node.w / 2, x1: node.x + node.w / 2,
            y0: node.y - node.h / 2, y1: node.y + node.h / 2 }
        : stage!.headerBounds;
      setReference(label);
      const next = referenceCamera(bounds, { pan: cy.pan(), zoom: cy.zoom() }, {
        width: host.clientWidth, height: host.clientHeight, occludedRight: viewportInsets.right,
        occludedBottom: viewportInsets.bottom,
      });
      stopCamera();
      if (next) cy.viewport(next);
      syncAll();
      return true;
    },
    getCamera(): ReaderCameraSnapshot {
      const pan = cy.pan();
      return { pan: { x: pan.x, y: pan.y }, zoom: cy.zoom() };
    },
    restoreCamera(camera: ReaderCameraSnapshot): void {
      stopCamera();
      cy.viewport({ zoom: camera.zoom, pan: { ...camera.pan } });
      syncAll();
    },
    interactionMarks() {
      const preview = currentPreview();
      return {
        readerSubject: readerSubject ? { ...readerSubject } : null,
        reference: referenceLabel,
        referenceSubject: referenceTarget ? { ...referenceTarget } : null,
        preview: preview ? { ...preview } : null,
        referenceAnimating: !preview && referenceRaf !== 0,
        previewAnimating: preview !== null && referenceRaf !== 0,
      };
    },
    isCanvasTarget: (target) => target instanceof Node && cyHost.contains(target),
    setCamera(center: { x: number; y: number }, zoom: number): void {
      stopCamera();
      cy.viewport({
        zoom,
        pan: centeredPan(center, zoom),
      });
      syncAll();
    },
    attachCamera(): void {
      cy.userZoomingEnabled(false); // the chase loop owns zoom; native pan stays
      cyHost.addEventListener(
        "wheel",
        (e: WheelEvent) => {
          e.preventDefault();
          const rect = cyHost.getBoundingClientRect();
          retarget(e.deltaY, e.clientX - rect.left, e.clientY - rect.top);
        },
        { passive: false },
      );
    },
    cameraStats(): CameraStats | null {
      return lastStats;
    },
    destroy(): void {
      clearReferenceMotion();
      if (camRaf) cancelAnimationFrame(camRaf);
      clearTimeout(zoomNotify);
      cy.off("render", paintNodeLabels);
      labelLayer.destroy();
      labelNodes = [];
      cy.destroy();
      cancelHoverProbe();
      cyHost.removeEventListener("mouseleave", onCanvasMouseLeave);
      hierarchyPlanCache.clear();
      hierarchyGeometryCache.clear();
      hierarchyPlan = null;
      nativeEdgePaths = [];
      nativeEdgePaints = [];
      clearInteractiveHover(false, false);
      underlay.remove();
      labelCanvas.remove();
      cyHost.remove();
      subjectOverlay.remove();
      referenceOverlay.remove();
      contextOverlay.remove();
      contextButtons.clear();
      overflowButtons.clear();
      chrome.destroy();
    },
    counts(): { nodes: number; edges: number } {
      return {
        nodes: cy.nodes().length,
        edges: cy.edges().length + nativeEdgePaths.length,
      };
    },
  };
}
