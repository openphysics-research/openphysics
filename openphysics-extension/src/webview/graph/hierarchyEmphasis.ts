/** Presentation only: full structure sizes choose the scale at which an
 * enclosure yields emphasis to its contents. Neither clipping nor pan enters
 * this policy, and none of these values change layout or hit geometry. */
import type { HierarchyPlacedGoal, HierarchyPlacedStage, HierarchyRect } from "./hierarchyTypes";
import { NODE_LABEL_REFERENCE_FONT_PX } from "./nodeLabels";
import { GRAPH_LABEL_FONT_FAMILY } from "./tokens";

type Kind = "goal" | "stage";
export type HierarchyScale =
  | { kind: "goal"; childSpan: number }
  | { kind: "stage"; span: number };
export interface HierarchyEmphasis {
  prominence: number;
  bodyStrength: number;
  borderAlpha: number;
  headerAlpha: number;
}

// Recognition intervals are projected CSS pixels, so differently sized
// structures reach the same emphasis when they occupy the same screen space.
const CONTAINER_READABLE_MIN_PX = 16;
const CONTAINER_READABLE_MAX_PX = 48;
// Native cards are 48 world pixels tall: concentrate the fade around label
// reveal, rather than spending it while cards are still too small to read.
const NODE_READABLE_MIN_PX = 18;
const NODE_READABLE_MAX_PX = 36;
// Enclosure emphasis has its own handoff. Revealing node labels earlier must
// not silently change when a Stage yields its body/header contrast.
const NODE_FOCUS_MIN_TEXT_PX = 5;
const NODE_FOCUS_MAX_TEXT_PX = 8.5;

// Quiet structures keep enough contrast to remain visible and retain their
// body colours. Strength scales contrast; the renderer chooses the background.
const CONTAINER_BODY_MIN_STRENGTH = 0.7;
const CONTAINER_BORDER_MIN_ALPHA = 0.45;
const CONTAINER_BORDER_MAX_ALPHA = 0.9;
const CONTAINER_HEADER_MIN_ALPHA = 0.25;
const NODE_MIN_STRENGTH = 0.4;

const shortSide = (r: HierarchyRect): number => Math.min(r.x1 - r.x0, r.y1 - r.y0);
const blend = (low: number, high: number, value: number): number => {
  const t = Math.max(0, Math.min(1, (value - low) / (high - low)));
  return t * t * (3 - 2 * t);
};

/** Linear scene-boundary pass. The average Stage short side estimates how
 * legible a Goal's children are without allowing one long tower to dominate. */
export function prepareHierarchyScales(
  goals: readonly HierarchyPlacedGoal[], stages: readonly HierarchyPlacedStage[],
): Map<string, HierarchyScale> {
  const scales = new Map<string, HierarchyScale>();
  const children = new Map<string, { total: number; count: number }>();
  for (const stage of stages) {
    const span = shortSide(stage.surface.bounds);
    scales.set(`stage:${stage.id}`, { kind: "stage", span });
    if (stage.goalId !== null) {
      const group = children.get(stage.goalId) ?? { total: 0, count: 0 };
      group.total += span; group.count++;
      children.set(stage.goalId, group);
    }
  }
  for (const goal of goals) {
    const span = shortSide(goal.surface.bounds);
    const group = children.get(goal.id);
    scales.set(`goal:${goal.id}`, { kind: "goal",
      childSpan: group ? group.total / group.count : span });
  }
  return scales;
}

/** A parent yields modestly when its children become discernible, even if the
 * parent is narrow. The same recognition interval applies to Goal children and
 * Stages. Titles retain full opacity; body strength preserves distinct fills. */
export function hierarchyEmphasis(scale: HierarchyScale, zoom: number, active = false): HierarchyEmphasis {
  const prominence = active ? 1 : (scale.kind === "goal"
    ? 1 - blend(CONTAINER_READABLE_MIN_PX, CONTAINER_READABLE_MAX_PX, scale.childSpan * zoom)
    : blend(CONTAINER_READABLE_MIN_PX, CONTAINER_READABLE_MAX_PX, scale.span * zoom) *
      (1 - blend(NODE_FOCUS_MIN_TEXT_PX, NODE_FOCUS_MAX_TEXT_PX, NODE_LABEL_REFERENCE_FONT_PX * zoom)));
  return {
    prominence,
    bodyStrength: CONTAINER_BODY_MIN_STRENGTH + (1 - CONTAINER_BODY_MIN_STRENGTH) * prominence,
    borderAlpha: CONTAINER_BORDER_MIN_ALPHA + (CONTAINER_BORDER_MAX_ALPHA - CONTAINER_BORDER_MIN_ALPHA) * prominence,
    headerAlpha: CONTAINER_HEADER_MIN_ALPHA + (1 - CONTAINER_HEADER_MIN_ALPHA) * prominence,
  };
}

/** Small nodes retain two fifths of their contrast until their
 * projected short side becomes readable. Layout and title opacity stay fixed. */
export function nodeEmphasis(shortSideWorld: number, zoom: number): number {
  return NODE_MIN_STRENGTH + (1 - NODE_MIN_STRENGTH) *
    blend(NODE_READABLE_MIN_PX, NODE_READABLE_MAX_PX, shortSideWorld * zoom);
}

/** A wire follows its quieter endpoint. Focused or flagged wires retain their
 * standing emphasis even when one endpoint is small on screen. */
export function wireEmphasis(sourceStrength: number, targetStrength: number, active: boolean): number {
  return active ? 1 : Math.min(sourceStrength, targetStrength);
}

/** Shared by Canvas painting, original-title fit checks and attached labels.
 * Original titles shrink with their header at overview, then stop growing. */
export const hierarchyTitleSize = (kind: Kind): number => kind === "goal" ? 12 : 11;
export const hierarchyTitleWeight = (kind: Kind): number => kind === "goal" ? 700 : 600;
export const hierarchyTitleFont = (kind: Kind): string =>
  `${hierarchyTitleWeight(kind)} ${hierarchyTitleSize(kind)}px ${GRAPH_LABEL_FONT_FAMILY}`;
export const hierarchyTitleWorldSize = (kind: Kind, zoom: number): number =>
  Math.min(kind === "goal" ? 14 : 12, hierarchyTitleSize(kind) / zoom);
