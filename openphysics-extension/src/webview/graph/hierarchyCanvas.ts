/**
 * Renderer-neutral commands for the structural hierarchy underlay.
 *
 * This module is deliberately a projection, not another layout pass.  The
 * placer owns `surface.pieces` and `surface.outlines`; this compiler consumes
 * the traced outlines verbatim and never looks at member labels or node
 * coordinates.  A Canvas executor can consume the commands directly, while a
 * different renderer can use the same command stream and hit identities.
 */

import type {
  HierarchyOrthogonalLoop,
  HierarchyPlacedGoal,
  HierarchyPlacedStage,
  HierarchyPoint,
  HierarchyRect,
} from "./hierarchyTypes";

export type HierarchyCanvasSurfaceKind = "goal" | "stage";

/** Stable structural paint phases; the live Cytoscape layer sits above this underlay. */
export type HierarchyCanvasPhase =
  | "goal-fill"
  | "stage-fill"
  | "goal-outline"
  | "stage-outline"
  | "goal-header"
  | "stage-header"
  | "goal-label"
  | "stage-label"
  | "goal-hit"
  | "stage-hit";

/**
 * The graph token adapter maps its active theme to these semantic roles.  No
 * palette is selected here: changing theme therefore only requires compiling
 * the same placement result with a different token object.
 */
export interface HierarchyCanvasTokens {
  goalFill: string;
  stageFill: string;
  goalOutline: string;
  stageOutline: string;
  goalHeaderFill: string;
  stageHeaderFill: string;
  goalHeaderStroke: string;
  stageHeaderStroke: string;
  goalLabel: string;
  stageLabel: string;
  /** Outline ink for a Stage whose products moved out from under it. Falls
   *  back to `stageOutline`, so a theme map predating staleness still compiles;
   *  the dash pattern alone then carries the cue. */
  stageStaleOutline?: string;
}

export interface HierarchyCanvasOptions {
  /** Header-to-label inset in layout units. Defaults to 10. */
  labelInset?: number;
  /** Title and state baselines measured down from the header's top edge. */
  titleBaseline?: number;
  stateBaseline?: number;
  outlineWidth?: number;
  headerStrokeWidth?: number;
  fillRule?: "nonzero" | "evenodd";
  /** Dash pattern for a stale Stage's outline. Defaults to `[6, 4]`. */
  staleOutlineDash?: readonly number[];
}

/** A placed Stage plus the one presentation fact the compiler reads off it:
 *  whether its products have moved out from under it. Everything else about a
 *  Stage reaches the compiler through the placer's geometry. */
export type HierarchyCanvasStage = HierarchyPlacedStage & { stale?: boolean };

export interface HierarchyCanvasInput {
  stages: readonly HierarchyCanvasStage[];
  goals: readonly HierarchyPlacedGoal[];
}

interface HierarchyCanvasCommandBase {
  /** Stable command identity; it does not depend on input array order. */
  commandId: string;
  /** Stable semantic surface identity (`goal:<id>` or `stage:<id>`). */
  surfaceId: string;
  surfaceKind: HierarchyCanvasSurfaceKind;
  /** The surface identity to use for hit dispatch. */
  hitTestId: string;
  phase: HierarchyCanvasPhase;
  /** Useful when a caller merges this stream with other renderer layers. */
  zIndex: number;
}

export interface HierarchyCanvasMoveToCommand extends HierarchyCanvasCommandBase {
  kind: "moveTo";
  pathId: string;
  contourIndex: number;
  pointIndex: 0;
  x: number;
  y: number;
}

export interface HierarchyCanvasLineToCommand extends HierarchyCanvasCommandBase {
  kind: "lineTo";
  pathId: string;
  contourIndex: number;
  pointIndex: number;
  x: number;
  y: number;
}

export interface HierarchyCanvasCloseCommand extends HierarchyCanvasCommandBase {
  kind: "close";
  pathId: string;
  contourIndex: number;
}

export interface HierarchyCanvasFillCommand extends HierarchyCanvasCommandBase {
  kind: "fill";
  pathId: string;
  fillStyle: string;
  fillRule: "nonzero" | "evenodd";
}

export interface HierarchyCanvasStrokeCommand extends HierarchyCanvasCommandBase {
  kind: "stroke";
  pathId: string;
  strokeStyle: string;
  lineWidth: number;
  /** Present only on a stale Stage's outline; an executor that ignores it
   *  still paints a correct, solid surface. */
  lineDash?: readonly number[];
}

export interface HierarchyCanvasHeaderCommand extends HierarchyCanvasCommandBase {
  kind: "header";
  bounds: HierarchyRect;
  fillStyle: string;
  strokeStyle: string;
  lineWidth: number;
  /** The lower edge is a separate header boundary, not part of the hull path. */
  divider: { x0: number; x1: number; y: number };
}

export type HierarchyCanvasLabelRole = "title" | "state";

export interface HierarchyCanvasLabelCommand extends HierarchyCanvasCommandBase {
  kind: "label";
  role: HierarchyCanvasLabelRole;
  text: string;
  color: string;
  /** Header bounds are retained so an executor can clip or measure text. */
  bounds: HierarchyRect;
  x: number;
  y: number;
}

export interface HierarchyCanvasHitCommand extends HierarchyCanvasCommandBase {
  kind: "hit";
  /** Exact exposed contours copied from `surface.outlines`; no inferred hull. */
  contours: readonly HierarchyOrthogonalLoop[];
  bounds: HierarchyRect;
  fillRule: "nonzero" | "evenodd";
  /** Stage hits win over containing Goal hits when a caller tests in priority order. */
  hitPriority: number;
}

export type HierarchyCanvasCommand =
  | HierarchyCanvasMoveToCommand
  | HierarchyCanvasLineToCommand
  | HierarchyCanvasCloseCommand
  | HierarchyCanvasFillCommand
  | HierarchyCanvasStrokeCommand
  | HierarchyCanvasHeaderCommand
  | HierarchyCanvasLabelCommand
  | HierarchyCanvasHitCommand;

export interface HierarchyCanvasRenderPlan {
  commands: HierarchyCanvasCommand[];
  /** Surface hit commands, indexed by their stable dispatch identity. */
  hits: ReadonlyMap<string, HierarchyCanvasHitCommand>;
}

const phaseZ: Record<HierarchyCanvasPhase, number> = {
  "goal-fill": 10,
  "stage-fill": 20,
  "goal-outline": 40,
  "stage-outline": 50,
  "goal-header": 60,
  "stage-header": 70,
  "goal-label": 80,
  "stage-label": 90,
  "goal-hit": 100,
  "stage-hit": 110,
};

const compareText = (left: string, right: string): number => (left < right ? -1 : left > right ? 1 : 0);

const surfaceIdentity = (kind: HierarchyCanvasSurfaceKind, id: string): string => `${kind}:${id}`;
const surfaceHitId = (kind: HierarchyCanvasSurfaceKind, id: string): string => `hierarchy:${surfaceIdentity(kind, id)}`;

/** Exported so scene interaction code can derive the same identity without parsing command IDs. */
export function hierarchyCanvasHitId(kind: HierarchyCanvasSurfaceKind, id: string): string {
  return surfaceHitId(kind, id);
}

const finite = (value: number): boolean => Number.isFinite(value);

const copyRect = (rect: HierarchyRect, label: string): HierarchyRect => {
  if (![rect.x0, rect.y0, rect.x1, rect.y1].every(finite) || rect.x1 < rect.x0 || rect.y1 < rect.y0) {
    throw new Error(`Hierarchy canvas ${label} bounds must be finite and ordered`);
  }
  return { x0: rect.x0, y0: rect.y0, x1: rect.x1, y1: rect.y1 };
};

const copyLoop = (loop: HierarchyOrthogonalLoop, label: string): HierarchyOrthogonalLoop => {
  if (loop.points.length < 3) throw new Error(`Hierarchy canvas ${label} contour needs at least three points`);
  const points: HierarchyPoint[] = loop.points.map((point, index) => {
    if (!finite(point.x) || !finite(point.y)) throw new Error(`Hierarchy canvas ${label} point ${index} is not finite`);
    return { x: point.x, y: point.y };
  });
  return { points };
};

/**
 * Preserve each traced contour's point order while making contour ordering
 * independent of the source array order.  Point order itself carries winding
 * information for non-zero fills and therefore must not be normalized.
 */
const canonicalContours = (loops: readonly HierarchyOrthogonalLoop[], label: string): HierarchyOrthogonalLoop[] =>
  (() => {
    if (!loops.length) throw new Error(`Hierarchy canvas ${label} surface needs at least one contour`);
    return loops
      .map((loop) => copyLoop(loop, label))
      .sort((left, right) => {
        const leftKey = JSON.stringify(left.points);
        const rightKey = JSON.stringify(right.points);
        return compareText(leftKey, rightKey);
      });
  })();

const token = (value: string, label: string): string => {
  if (!value) throw new Error(`Hierarchy canvas token ${label} must be non-empty`);
  return value;
};

const optionsOf = (input: HierarchyCanvasOptions | undefined): Required<HierarchyCanvasOptions> => {
  const value = input ?? {};
  const options = {
    labelInset: value.labelInset ?? 10,
    titleBaseline: value.titleBaseline ?? 18,
    stateBaseline: value.stateBaseline ?? 33,
    outlineWidth: value.outlineWidth ?? 1.4,
    headerStrokeWidth: value.headerStrokeWidth ?? 1,
    fillRule: value.fillRule ?? "nonzero",
    staleOutlineDash: value.staleOutlineDash ?? [6, 4],
  };
  if (!options.staleOutlineDash.every((segment) => finite(segment) && segment > 0)) {
    throw new Error("Hierarchy canvas stale dash segments must be finite and positive");
  }
  if (![options.labelInset, options.titleBaseline, options.stateBaseline, options.outlineWidth, options.headerStrokeWidth].every(finite)) {
    throw new Error("Hierarchy canvas options must be finite");
  }
  if (options.labelInset < 0 || options.titleBaseline < 0 || options.stateBaseline < 0 || options.outlineWidth < 0 || options.headerStrokeWidth < 0) {
    throw new Error("Hierarchy canvas options must be non-negative");
  }
  return options;
};

interface SurfaceStyle {
  fill: string;
  outline: string;
  headerFill: string;
  headerStroke: string;
  label: string;
}

const styleFor = (kind: HierarchyCanvasSurfaceKind, tokens: HierarchyCanvasTokens): SurfaceStyle => kind === "goal"
  ? {
      fill: token(tokens.goalFill, "goalFill"),
      outline: token(tokens.goalOutline, "goalOutline"),
      headerFill: token(tokens.goalHeaderFill, "goalHeaderFill"),
      headerStroke: token(tokens.goalHeaderStroke, "goalHeaderStroke"),
      label: token(tokens.goalLabel, "goalLabel"),
    }
  : {
      fill: token(tokens.stageFill, "stageFill"),
      outline: token(tokens.stageOutline, "stageOutline"),
      headerFill: token(tokens.stageHeaderFill, "stageHeaderFill"),
      headerStroke: token(tokens.stageHeaderStroke, "stageHeaderStroke"),
      label: token(tokens.stageLabel, "stageLabel"),
    };

const pathIdFor = (surfaceId: string, role: "fill" | "outline"): string => `${surfaceId}:${role}-path`;

const base = (
  surfaceKind: HierarchyCanvasSurfaceKind,
  id: string,
  phase: HierarchyCanvasPhase,
  commandId: string,
): HierarchyCanvasCommandBase => ({
  commandId,
  surfaceId: surfaceIdentity(surfaceKind, id),
  surfaceKind,
  hitTestId: surfaceHitId(surfaceKind, id),
  phase,
  zIndex: phaseZ[phase],
});

const appendPath = (
  commands: HierarchyCanvasCommand[],
  surfaceKind: HierarchyCanvasSurfaceKind,
  id: string,
  phase: "goal-fill" | "stage-fill" | "goal-outline" | "stage-outline",
  contours: readonly HierarchyOrthogonalLoop[],
  role: "fill" | "outline",
): void => {
  const surfaceId = surfaceIdentity(surfaceKind, id);
  const pathId = pathIdFor(surfaceId, role);
  contours.forEach((contour, contourIndex) => {
    contour.points.forEach((point, pointIndex) => {
      if (pointIndex === 0) {
        commands.push({
          ...base(surfaceKind, id, phase, `${pathId}:${contourIndex}:0`),
          kind: "moveTo",
          pathId,
          contourIndex,
          pointIndex: 0,
          x: point.x,
          y: point.y,
        });
      } else {
        commands.push({
          ...base(surfaceKind, id, phase, `${pathId}:${contourIndex}:${pointIndex}`),
          kind: "lineTo",
          pathId,
          contourIndex,
          pointIndex,
          x: point.x,
          y: point.y,
        });
      }
    });
    commands.push({
      ...base(surfaceKind, id, phase, `${pathId}:${contourIndex}:close`),
      kind: "close",
      pathId,
      contourIndex,
    });
  });
};

interface SurfaceRecord {
  kind: HierarchyCanvasSurfaceKind;
  id: string;
  title: string;
  state: string;
  surface: { bounds: HierarchyRect; outlines: readonly HierarchyOrthogonalLoop[] };
  headerBounds: HierarchyRect;
  stale: boolean;
}

const recordsOf = (input: HierarchyCanvasInput): SurfaceRecord[] => {
  const goals: SurfaceRecord[] = input.goals.map((goal) => ({
    kind: "goal",
    id: goal.id,
    title: goal.title,
    state: goal.state,
    surface: goal.surface,
    headerBounds: goal.headerBounds,
    stale: false,
  }));
  const stages: SurfaceRecord[] = input.stages.map((stage) => ({
    kind: "stage",
    id: stage.id,
    title: stage.title,
    state: stage.state,
    surface: stage.surface,
    headerBounds: stage.headerBounds,
    stale: stage.stale === true,
  }));
  const duplicate = (records: readonly SurfaceRecord[]): string | undefined => {
    const ids = records.map((record) => record.id).sort(compareText);
    for (let index = 1; index < ids.length; index++) if (ids[index] === ids[index - 1]) return ids[index];
    return undefined;
  };
  const duplicateGoal = duplicate(goals);
  if (duplicateGoal) throw new Error(`Hierarchy canvas duplicate goal identity ${duplicateGoal}`);
  const duplicateStage = duplicate(stages);
  if (duplicateStage) throw new Error(`Hierarchy canvas duplicate stage identity ${duplicateStage}`);
  return [...goals.sort((left, right) => compareText(left.id, right.id)), ...stages.sort((left, right) => compareText(left.id, right.id))];
};

const appendSurface = (
  commands: HierarchyCanvasCommand[],
  hits: Map<string, HierarchyCanvasHitCommand>,
  record: SurfaceRecord,
  tokens: HierarchyCanvasTokens,
  options: Required<HierarchyCanvasOptions>,
  role: "fill" | "outline",
): void => {
  const contours = canonicalContours(record.surface.outlines, `${record.kind} ${record.id}`);
  const style = styleFor(record.kind, tokens);
  const phase = `${record.kind}-${role}` as "goal-fill" | "stage-fill" | "goal-outline" | "stage-outline";
  const pathId = pathIdFor(surfaceIdentity(record.kind, record.id), role);
  appendPath(commands, record.kind, record.id, phase, contours, role);
  if (role === "fill") {
    commands.push({
      ...base(record.kind, record.id, phase, `${surfaceIdentity(record.kind, record.id)}:fill`),
      kind: "fill",
      pathId,
      fillStyle: style.fill,
      fillRule: options.fillRule,
    });
  } else {
    // A stale Stage keeps its own outline geometry and weight; only the ink and
    // the dash change. The cue therefore never moves a surface or competes with
    // the flag and proposal markers the live layer paints above it.
    commands.push({
      ...base(record.kind, record.id, phase, `${surfaceIdentity(record.kind, record.id)}:stroke`),
      kind: "stroke",
      pathId,
      strokeStyle: record.stale
        ? token(tokens.stageStaleOutline || style.outline, "stageStaleOutline")
        : style.outline,
      lineWidth: options.outlineWidth,
      ...(record.stale ? { lineDash: [...options.staleOutlineDash] } : {}),
    });
  }
  if (role !== "outline") return;
  // Hit geometry is emitted once, separately from both paint paths.  Keeping
  // it tied to the traced contours prevents a header or a member inventory
  // from silently broadening the clickable surface.
  const bounds = copyRect(record.surface.bounds, `${record.kind} ${record.id} surface`);
  const hit: HierarchyCanvasHitCommand = {
    ...base(record.kind, record.id, `${record.kind}-hit`, `${surfaceIdentity(record.kind, record.id)}:hit`),
    kind: "hit",
    contours,
    bounds,
    fillRule: options.fillRule,
    hitPriority: record.kind === "stage" ? 20 : 10,
  };
  hits.set(hit.hitTestId, hit);
};

const appendHeadersAndLabels = (
  commands: HierarchyCanvasCommand[],
  records: readonly SurfaceRecord[],
  tokens: HierarchyCanvasTokens,
  options: Required<HierarchyCanvasOptions>,
): void => {
  for (const record of records) {
    const style = styleFor(record.kind, tokens);
    const bounds = copyRect(record.headerBounds, `${record.kind} ${record.id} header`);
    const surfaceId = surfaceIdentity(record.kind, record.id);
    const headerPhase = `${record.kind}-header` as "goal-header" | "stage-header";
    commands.push({
      ...base(record.kind, record.id, headerPhase, `${surfaceId}:header`),
      kind: "header",
      bounds,
      fillStyle: style.headerFill,
      strokeStyle: style.headerStroke,
      lineWidth: options.headerStrokeWidth,
      divider: { x0: bounds.x0, x1: bounds.x1, y: bounds.y1 },
    });
    const labelPhase = `${record.kind}-label` as "goal-label" | "stage-label";
    const labelX = bounds.x0 + options.labelInset;
    const labels: Array<{ role: HierarchyCanvasLabelRole; text: string; y: number }> = [
      { role: "title", text: record.title, y: bounds.y0 + options.titleBaseline },
      { role: "state", text: record.state, y: bounds.y0 + options.stateBaseline },
    ];
    for (const label of labels) {
      commands.push({
        ...base(record.kind, record.id, labelPhase, `${surfaceId}:label:${label.role}`),
        kind: "label",
        role: label.role,
        text: label.text,
        color: style.label,
        bounds,
        x: labelX,
        y: label.y,
      });
    }
  }
};

const appendHits = (
  commands: HierarchyCanvasCommand[],
  hits: ReadonlyMap<string, HierarchyCanvasHitCommand>,
  records: readonly SurfaceRecord[],
): void => {
  // Hit commands use the same stable Goal-then-Stage order as the scene.  A
  // consumer that scans from the end, or sorts by hitPriority, naturally
  // gives an inner Stage precedence over its containing Goal.
  for (const record of records) {
    const hit = hits.get(surfaceHitId(record.kind, record.id));
    if (hit) commands.push(hit);
  }
};

const compile = (
  input: HierarchyCanvasInput,
  tokens: HierarchyCanvasTokens,
  optionsInput?: HierarchyCanvasOptions,
): HierarchyCanvasRenderPlan => {
  const options = optionsOf(optionsInput);
  const records = recordsOf(input);
  const commands: HierarchyCanvasCommand[] = [];
  const hits = new Map<string, HierarchyCanvasHitCommand>();
  const goals = records.filter((record) => record.kind === "goal");
  const stages = records.filter((record) => record.kind === "stage");

  // These four loops are intentionally separate so any executor gets the same
  // Goal-before-Stage fill and outline order. The live Cytoscape layer paints
  // its dependency cables and nodes above this complete structural underlay.
  for (const record of goals) appendSurface(commands, hits, record, tokens, options, "fill");
  for (const record of stages) appendSurface(commands, hits, record, tokens, options, "fill");
  for (const record of goals) appendSurface(commands, hits, record, tokens, options, "outline");
  for (const record of stages) appendSurface(commands, hits, record, tokens, options, "outline");
  appendHeadersAndLabels(commands, records, tokens, options);
  appendHits(commands, hits, records);
  return { commands, hits };
};

export function compileHierarchyCanvas(
  input: HierarchyCanvasInput,
  tokens: HierarchyCanvasTokens,
  options?: HierarchyCanvasOptions,
): HierarchyCanvasCommand[];
export function compileHierarchyCanvas(
  stages: readonly HierarchyPlacedStage[],
  goals: readonly HierarchyPlacedGoal[],
  tokens: HierarchyCanvasTokens,
  options?: HierarchyCanvasOptions,
): HierarchyCanvasCommand[];
export function compileHierarchyCanvas(
  first: HierarchyCanvasInput | readonly HierarchyPlacedStage[],
  second: HierarchyCanvasTokens | readonly HierarchyPlacedGoal[],
  third?: HierarchyCanvasTokens | HierarchyCanvasOptions,
  fourth?: HierarchyCanvasOptions,
): HierarchyCanvasCommand[] {
  const input: HierarchyCanvasInput = Array.isArray(first)
    ? { stages: first, goals: second as readonly HierarchyPlacedGoal[] }
    : first as HierarchyCanvasInput;
  const tokens: HierarchyCanvasTokens = Array.isArray(first)
    ? third as HierarchyCanvasTokens
    : second as HierarchyCanvasTokens;
  const options = Array.isArray(first) ? fourth : third as HierarchyCanvasOptions | undefined;
  return compile(input, tokens, options).commands;
}

/** Object-returning form for callers that want a stable hit lookup as well. */
export function compileHierarchyCanvasPlan(
  input: HierarchyCanvasInput,
  tokens: HierarchyCanvasTokens,
  options?: HierarchyCanvasOptions,
): HierarchyCanvasRenderPlan {
  return compile(input, tokens, options);
}

/** Descriptive alias for code that treats the output as a command stream. */
export const compileHierarchyCanvasCommands = compileHierarchyCanvas;
