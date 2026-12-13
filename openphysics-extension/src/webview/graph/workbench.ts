/**
 * The review workbench: the node inspector's graph-docked
 * posture — a drawer inside the viewer that never breaks spatial context.
 * Node mode carries the statement, scope strip, dependency statement cards,
 * and the human-exclusive levers (lock/unlock/flag/clear); region mode shows
 * the member ledger. Review passes belong to the Reviewer agent and have no
 * button here.
 *
 * Plain DOM; the host callbacks own all daemon traffic.
 */

import { humanizeLabel } from "../../labels";
import { DEFAULT_GRAPH_READER_LAYOUT, readGraphReaderLayout, type GraphReaderLayout } from "../../graphReaderLayout";
import { smartFieldStyles } from "../../smartFieldView";
import { isSmartFieldSaveRequest, type SmartFieldSaveRequest } from "../../smartFieldProtocol";
import { createSmartField, type SmartFieldHandle } from "../smartfield/runtime";
import { AGENT_NODE_EDITS_HELP, AGENT_FLAG_CLEARING_HELP, FLAG_REPAIR_HELP, OWN_FLAG_CLEAR_HELP, readFlagPresentation, type FlagFields } from "../../flagView";
import { DerivedSets } from "./policy";
import { referenceLabel, renderReaderInto } from "./reader";
import { GraphPayloadNode, Scene, SceneNode, SceneRegion, SceneStage, TargetPayload } from "./scene";
import { KatexLike, renderTexInto, type SplitTexOptions } from "./tex";

export interface NodeDetailPayload {
  node?: Record<string, unknown> & FlagFields & { label?: string; content?: string; notes?: string; flag_reason?: string | null };
  flag_token?: string | null;
  flag_history?: Array<Record<string, unknown>>;
  [key: string]: unknown;
}

/** `GET /node/{label}/context` (navigation.ContextResult, JSON-safe). */
export interface NodeContextPayload {
  cumulative_variables?: Record<string, string[]>;
  cumulative_assumptions?: Record<string, string[]>;
  shadowing_warnings?: unknown[];
  cycle_warnings?: unknown[];
  [key: string]: unknown;
}

export type WorkbenchAction =
  | "lock"
  | "unlock"
  | "flag"
  | "clear-flag"
  | "toggle-flag-repair"
  | "toggle-auto-node-edits"
  | "toggle-flag-clearing";

export type ReaderSubject = { kind: "node" | "stage" | "region" | "draft"; id: string };

export interface ReaderCameraSnapshot {
  pan: { x: number; y: number };
  zoom: number;
}

export interface WorkbenchHost {
  fetchNode(label: string): void;
  fetchContext(label: string): void;
  saveText(message: SmartFieldSaveRequest): void;
  action(action: WorkbenchAction, label: string, flagToken?: string): void;
  openInspector(label: string): void;
  /** Target regions deep-link to their dashboard card. */
  openTarget(targetId: string): void;
  /** A pending node-edit proposal deep-links to its card on the diff panel. */
  openProposal(proposalId: number): void;
  /** Card click: move the workbench and the pinned cone together. */
  navigate(label: string): void;
  /** A prose reference reveals its target in the graph without navigating the drawer. */
  reveal?(label: string): void;
  /** Explicit reader opens and history visits commit graph selection; refreshes do not. */
  activated?(subject: ReaderSubject): void;
  /** Reader identity is independent of the graph's copy selection. */
  subjectChanged?(subject: ReaderSubject | null): void;
  captureCamera?(): ReaderCameraSnapshot | null;
  restoreCamera?(snapshot: ReaderCameraSnapshot): void;
  openLiterature?(reference: string): void;
  /** Link hover — dep cards, dependent chips, member rows: light the node
   *  in the graph (null clears). */
  highlight(label: string | null): void;
  /** Persist a user dock choice or completed resize. Live movement stays local. */
  layoutChanged(layout: GraphReaderLayout): void;
  /** The visible reader geometry changed, including during a live resize. */
  geometryChanged?(): void;
  /** Title click: put the raw label on the clipboard (the host owns it). */
  copy(text: string): void;
  closed(): void;
}

export interface WorkbenchApi {
  element: HTMLElement;
  showNode(label: string): void;
  showRegion(region: SceneRegion): void;
  /** Open a Goal from semantic metadata, including before layout gives it a region. */
  showTarget(id: string): void;
  showStage(stage: SceneStage): void;
  showDraft(handle: string): void;
  /** Semantic prenode metadata is available even before native geometry. */
  applyDrafts(nodes: GraphPayloadNode[], targets: TargetPayload[]): void;
  applyScene(scene: Scene, sets: DerivedSets): void;
  refreshFromGraphContext(nodes: GraphPayloadNode[]): void;
  applyDetail(label: string, detail: NodeDetailPayload, blame: unknown): void;
  applyContext(label: string, context: NodeContextPayload): void;
  applyFieldMessage(message: unknown): boolean;
  /** Catalog identity snapshot, shared by every prose surface in the graph. */
  setLiterature(keys: string[]): void;
  actionAck(action: string, label: string, ok: boolean, error?: string): void;
  /** Apply restored preferences without writing them back to the host. */
  setLayout(layout: GraphReaderLayout): void;
  getLayout(): GraphReaderLayout;
  /** Actual placement after resolving the automatic preference. */
  getDock(): "right" | "bottom";
  close(): void;
  isOpen(): boolean;
  currentLabel(): string | null;
}

const MIN_WIDTH = 8;
const MIN_HEIGHT = 120;
const MIN_CANVAS_WIDTH = 160;
const MIN_CANVAS_HEIGHT = 220;
const KEYBOARD_STEP = 16;
const HISTORY_LIMIT = 50;

interface ReaderEntry {
  subject: ReaderSubject;
  label?: string;
  stage?: SceneStage;
  region?: RegionPassage;
  draft?: GraphPayloadNode;
  scrollTop: number;
  camera: ReaderCameraSnapshot | null;
}

type StagePassage = Pick<SceneStage, "title" | "prenodeLabel" | "state" | "memberLabels" |
  "stale" | "staleProducts" | "pendingProposals" | "contentPreview" | "description">;

/** Reader data only: no outline, extents, or screen position is fabricated for an unplaced Goal. */
type RegionPassage = Pick<SceneRegion, "id" | "targetId" | "kind" | "label" | "summary" | "state" |
  "deliverables" | "stageCount" | "members">;

const STYLE = `
.wb {
  position: absolute; top: 0; right: 0; bottom: 0;
  box-sizing: border-box;
  background: var(--vscode-sideBar-background, var(--vscode-editor-background, var(--canvas)));
  border-left: 1px solid var(--vscode-panel-border);
  box-shadow: -6px 0 18px rgba(0,0,0,0.12);
  display: none; flex-direction: column; z-index: 60;
  font: 12.5px var(--vscode-font-family); color: var(--vscode-foreground);
}
.wb[data-reader-dock="bottom"] {
  top: auto; left: 0; border-left: none; border-top: 1px solid var(--vscode-panel-border);
  box-shadow: 0 -6px 18px rgba(0,0,0,0.12);
}
.wb.open { display: flex; }
.wb-content {
  display: flex; flex: 1; flex-direction: column; min-width: 0; min-height: 0; height: 100%; overflow: hidden;
}
.wb-history { display: flex; align-items: center; gap: 2px; flex: none; }
.wb-history button { font: inherit; font-size: 11.5px; cursor: pointer; color: inherit;
  background: none; border: 1px solid transparent; border-radius: 3px; padding: 3px 4px; }
.wb-history button:hover:enabled { background: var(--vscode-toolbar-hoverBackground); }
.wb-history button:disabled { opacity: .35; cursor: default; }
.wb-position { margin-left: auto; min-width: 0; font: inherit; color: inherit;
  background: var(--vscode-dropdown-background); border: 1px solid var(--vscode-panel-border);
  border-radius: 3px; padding: 2px; flex: none; }
.wb-reader-path { flex-basis: 100%; order: 2; color: var(--vscode-descriptionForeground);
  overflow-wrap: anywhere; font-size: 11.5px; line-height: 1.45; }
.wb-reader-path .wb-link { margin-inline: 2px; }
.wb-resize-handle {
  position: absolute; top: 0; bottom: 0; left: -4px; width: 8px; z-index: 1;
  cursor: ew-resize; touch-action: none;
}
.wb[data-reader-dock="bottom"] .wb-resize-handle {
  top: -4px; right: 0; bottom: auto; left: 0; width: auto; height: 8px; cursor: ns-resize;
}
.wb-resize-handle:hover { background: color-mix(in srgb, var(--vscode-focusBorder) 35%, transparent); }
.wb-resize-handle:focus-visible {
  outline: 1px solid var(--vscode-focusBorder); outline-offset: -1px;
}
body.wb-resizing, body.wb-resizing * { cursor: ew-resize !important; user-select: none !important; }
body.wb-resizing-bottom, body.wb-resizing-bottom * { cursor: ns-resize !important; }
.wb-head {
  display: flex; flex-wrap: wrap; align-items: center; gap: 3px 8px; padding: 8px 12px;
  border-bottom: 1px solid var(--vscode-panel-border); flex: none;
}
.wb-title { flex: 1; min-width: 0; margin: 0; font-weight: 600; font-size: 13.5px; overflow-wrap: anywhere; }
.wb[data-reader-dock="right"] .wb-title { flex-basis: 100%; order: 1; }
.wb-title[data-copy] { cursor: copy; }
.wb-close { cursor: pointer; border: none; border-radius: 3px; background: none;
  color: inherit; font-size: 14px; padding: 2px 4px; }
.wb-close:hover { background: var(--vscode-toolbar-hoverBackground); }
.wb-body { overflow-y: auto; min-height: 0; padding: 12px 16px 20px; flex: 1;
  padding-inline: max(16px, calc((100% - 720px) / 2)); }
.wb-chips { display: flex; flex-wrap: wrap; gap: 4px; margin: 0 0 12px; }
.wb-chip {
  border: 1px solid var(--vscode-panel-border); border-radius: 4px;
  padding: 1px 6px; font-size: 11px; line-height: 1.4; white-space: nowrap;
}
.wb-chip.ok { color: var(--ok); border-color: var(--ok); }
.wb-chip.warm { color: var(--warm); border-color: var(--warm); }
.wb-chip.bad { color: var(--bad); border-color: var(--bad); }
.wb-chip.pin { color: var(--pin-hi); border-color: var(--pin-hi); }
.wb-chip.propose { color: var(--propose); border-color: var(--propose); }
.wb-chip.stale { color: var(--stale); border-color: var(--stale); }
.wb-flag {
  border: 1px solid var(--bad); border-radius: 4px; padding: 6px 8px; margin: 8px 0;
  font-size: 12px;
}
.wb-flag.ok { border-color: var(--ok); }
.wb-flag.propose { border-color: var(--propose); }
.wb-flag.stale { border-color: var(--stale); }
.wb-flag-meta { margin-top: 4px; font-size: 11px; color: var(--vscode-descriptionForeground); }
.wb-flag-row { margin-top: 3px; }
.wb-link {
  font: inherit; color: var(--vscode-textLink-foreground); cursor: pointer;
  background: none; border: none; padding: 0; text-align: left;
}
.wb-link:hover { text-decoration: underline; }
.wb-section { margin: 22px 0 8px; font-weight: 600; font-size: 12px; line-height: 1.4;
  color: var(--vscode-foreground); }
.wb-chips + .wb-section { margin-top: 0; }
.wb-statement {
  overflow-wrap: anywhere;
}
.wb-scope { font-size: 11.5px; color: var(--vscode-descriptionForeground); }
.wb-scope b { color: var(--vscode-foreground); font-weight: 600; }
.wb-card {
  border-left: 2px solid var(--vscode-panel-border);
  padding: 4px 10px; margin: 8px 0; cursor: pointer;
}
.wb-card:hover { border-color: var(--pin-hi); background: var(--vscode-list-hoverBackground); }
.wb-card-title { font-weight: 600; margin-bottom: 4px; color: var(--vscode-textLink-foreground); }
.wb-card-body { font-size: 11.5px; overflow-wrap: anywhere; }
.wb-dep-chips { display: flex; flex-wrap: wrap; gap: 4px; }
.wb-dep-chip {
  border: 1px solid var(--vscode-panel-border); border-radius: 999px;
  padding: 1px 8px; font-size: 11px; cursor: pointer; white-space: nowrap;
  max-width: 100%; overflow: hidden; text-overflow: ellipsis;
}
.wb-dep-chip:hover { border-color: var(--pin-hi); color: var(--pin-hi); }
.wb-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; padding: 8px 12px;
  border-top: 1px solid var(--vscode-panel-border); flex: none; }
.wb-actions button {
  font: inherit; padding: 3px 10px; border-radius: 4px; cursor: pointer;
  color: var(--vscode-button-secondaryForeground);
  background: var(--vscode-button-secondaryBackground);
  border: 1px solid var(--vscode-panel-border);
}
.wb-actions button.danger { color: var(--bad); border-color: var(--bad); background: none; }
.wb-actions button:disabled { opacity: 0.5; cursor: default; }
.wb-note { flex: 1 1 260px; font-size: 11px; line-height: 1.35; color: var(--vscode-descriptionForeground); }
.wb-member, .wb-stage-row { cursor: pointer; padding: 6px 0;
  border-bottom: 1px solid color-mix(in srgb, var(--vscode-panel-border) 60%, transparent); }
.wb-stage-row { display: block; width: 100%; }
.wb-member:hover, .wb-stage-row:hover { color: var(--pin-hi); }
.wb-deliverable { margin: 3px 0; }
.wb-error { color: var(--bad); font-size: 11.5px; padding: 0 12px 6px; }
${smartFieldStyles()}
/* Read mode is prose. The field boundary appears when it is being inspected. */
.wb .op-sf-view { border-color: transparent; padding: 0; }
.wb .op-sf-status:empty { display: none; }
.wb .op-sf-input {
  font: 13px var(--vscode-editor-font-family, monospace); line-height: 1.5;
  color: var(--vscode-input-foreground); background: var(--vscode-input-background);
  border: 1px solid var(--vscode-input-border, var(--vscode-panel-border)); padding: 6px;
}
/* Flag tool output uses both blank lines and single line breaks for structure. */
.wb-flag [data-flag-reason], .wb-flag [data-clear-feedback] { white-space: pre-line; }
/* A draft's standing Critic verdict, in a group of its own, not coloured by its
   word. Where it applies no longer it stands in the stale box, its line and
   what changed in the box's muted text and its folds in the foreground. */
.wb-verdict { margin: 8px 0; font-size: 12px; }
.wb-verdict-fold { margin-top: 4px; color: var(--vscode-foreground); }
.wb-verdict-fold summary { cursor: pointer; }
.wb-verdict [data-verdict-feedback] { white-space: pre-line; }
.wb-verdict [data-verdict-diff] {
  white-space: pre-wrap; overflow-wrap: anywhere; margin: 4px 0; padding: 6px 8px;
  border-radius: 3px; background: var(--vscode-textCodeBlock-background);
  font-family: var(--vscode-editor-font-family, monospace);
}`;

export function createWorkbench(
  container: HTMLElement,
  host: WorkbenchHost,
  katex: KatexLike | null,
): WorkbenchApi {
  const style = document.createElement("style");
  style.textContent = STYLE;
  container.appendChild(style);

  const root = document.createElement("div");
  root.className = "wb";
  /** The assumption and variable texts `scopeStrip` emitted mounts for, in mount order. */
  let scopeAssumptions: string[] = [];
  let scopeVariables: string[] = [];
  // UI island: nothing inside the drawer may masquerade as a canvas event
  for (const type of [
    "click",
    "dblclick",
    "pointerdown",
    "pointermove",
    "pointerup",
    "pointercancel",
    "wheel",
    "keydown",
  ]) {
    root.addEventListener(type, (e) => e.stopPropagation());
  }
  const resizeHandle = document.createElement("div");
  resizeHandle.className = "wb-resize-handle";
  resizeHandle.tabIndex = 0;
  resizeHandle.setAttribute("role", "separator");
  resizeHandle.setAttribute("aria-label", "Resize graph workbench");
  resizeHandle.title = "Drag to resize the graph workbench";

  const content = document.createElement("div");
  content.className = "wb-content";
  root.append(resizeHandle, content);
  container.appendChild(root);

  let layout = { ...DEFAULT_GRAPH_READER_LAYOUT };
  let dock: "right" | "bottom" = "right";
  let extent = 0;
  let minimum = MIN_WIDTH;
  let maximum = Infinity;
  let drag: { pointerId: number; dock: "right" | "bottom"; start: number;
    startExtent: number; layout: GraphReaderLayout } | null = null;

  /** Keep requested dimensions separate from the temporary viewport cap. */
  function applyGeometry(notify = true): void {
    const bounds = container.getBoundingClientRect();
    const width = container.clientWidth || bounds.width;
    const height = container.clientHeight || bounds.height;
    const nextDock = layout.dock === "auto"
      ? width >= 900 || height < 420 ? "right" : "bottom"
      : layout.dock;
    const available = nextDock === "right" ? width : height;
    const nextMaximum = available <= 0 ? Infinity : nextDock === "right"
      ? Math.max(MIN_WIDTH, Math.floor(available - MIN_CANVAS_WIDTH))
      : Math.min(available, Math.max(MIN_HEIGHT, Math.floor(available - MIN_CANVAS_HEIGHT)));
    const nextMinimum = nextDock === "right" ? MIN_WIDTH : Math.min(MIN_HEIGHT, nextMaximum);
    const requested = nextDock === "right" ? layout.width : layout.height;
    const nextExtent = Math.min(nextMaximum, Math.max(nextMinimum, requested));
    const changed = dock !== nextDock || extent !== nextExtent;
    dock = nextDock;
    extent = nextExtent;
    minimum = nextMinimum;
    maximum = nextMaximum;
    root.dataset.readerDock = dock;
    root.style.width = dock === "right" ? `${extent}px` : "100%";
    root.style.height = dock === "bottom" ? `${extent}px` : "";
    resizeHandle.setAttribute("aria-orientation", dock === "right" ? "vertical" : "horizontal");
    resizeHandle.setAttribute("aria-valuemin", String(minimum));
    resizeHandle.setAttribute("aria-valuenow", String(extent));
    if (Number.isFinite(maximum)) resizeHandle.setAttribute("aria-valuemax", String(maximum));
    else resizeHandle.removeAttribute("aria-valuemax");
    const position = root.querySelector<HTMLSelectElement>(".wb-position");
    if (position) position.value = layout.dock;
    if (changed && notify) host.geometryChanged?.();
  }
  applyGeometry(false);

  function resizeTo(value: number): void {
    const next = Math.min(maximum, Math.max(minimum, Math.round(value)));
    if (next === extent) return;
    layout = { ...layout, [dock === "right" ? "width" : "height"]: next };
    applyGeometry();
  }

  function endResize(commit: boolean): void {
    if (!drag) return;
    const completed = drag;
    drag = null;
    document.body.classList.remove("wb-resizing", "wb-resizing-bottom");
    if (typeof resizeHandle.hasPointerCapture === "function" && resizeHandle.hasPointerCapture(completed.pointerId)) {
      resizeHandle.releasePointerCapture(completed.pointerId);
    }
    if (!commit || extent === completed.startExtent) {
      layout = completed.layout;
      applyGeometry();
    } else {
      host.layoutChanged({ ...layout });
    }
  }
  function pointerMatches(event: PointerEvent): boolean {
    return drag !== null && event.pointerId === drag.pointerId;
  }
  function finishResize(event: PointerEvent, commit: boolean): void {
    if (pointerMatches(event)) endResize(commit);
  }
  resizeHandle.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || drag) return;
    drag = { pointerId: event.pointerId, dock, start: dock === "right" ? event.clientX : event.clientY,
      startExtent: extent, layout: { ...layout } };
    if (typeof resizeHandle.setPointerCapture === "function") {
      resizeHandle.setPointerCapture(event.pointerId);
    }
    document.body.classList.add("wb-resizing");
    document.body.classList.toggle("wb-resizing-bottom", dock === "bottom");
    event.preventDefault();
  });
  resizeHandle.addEventListener("pointermove", (event) => {
    if (!pointerMatches(event) || !drag) return;
    resizeTo(drag.startExtent + drag.start - (drag.dock === "right" ? event.clientX : event.clientY));
    event.preventDefault();
  });
  resizeHandle.addEventListener("pointerup", (event) => finishResize(event, true));
  resizeHandle.addEventListener("pointercancel", (event) => finishResize(event, false));
  resizeHandle.addEventListener("lostpointercapture", (event) => finishResize(event, false));
  // Pointer dragging leaves the existing focus in place, including an editor.
  // Capture Escape before that focused surface handles it as its own action.
  container.ownerDocument.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && drag) {
      endResize(false);
      event.preventDefault();
      event.stopPropagation();
    }
  }, true);
  resizeHandle.addEventListener("keydown", (event) => {
    const grow = dock === "right" ? "ArrowLeft" : "ArrowUp";
    const shrink = dock === "right" ? "ArrowRight" : "ArrowDown";
    if (event.key !== grow && event.key !== shrink) return;
    if (drag) endResize(false);
    const before = extent;
    resizeTo(extent + (event.key === grow ? KEYBOARD_STEP : -KEYBOARD_STEP));
    if (extent !== before) host.layoutChanged({ ...layout });
    event.preventDefault();
  });

  if (typeof ResizeObserver !== "undefined") {
    new ResizeObserver(() => {
      endResize(false);
      applyGeometry();
    }).observe(container);
  }

  let scene: Scene | null = null;
  let sets: DerivedSets | null = null;
  let mode: ReaderSubject["kind"] | null = null;
  let label: string | null = null;
  let detail: NodeDetailPayload | null = null;
  let flagDetailPending = false;
  let graphDetailFrame: { kind: "scene" | "context"; flag: string | null } | null = null;
  const clearing = new Set<string>();
  let context: NodeContextPayload | null = null;
  let region: RegionPassage | null = null;
  let stage: SceneStage | null = null;
  let draft: GraphPayloadNode | null = null;
  let drafts = new Map<string, GraphPayloadNode>();
  let referenceNodes = new Set<string>();
  let targets = new Map<string, TargetPayload>();
  const history: ReaderEntry[] = [];

  function flagFrame(node: Pick<SceneNode, "flagSource" | "flagInheritedFrom" | "flagReason">): string {
    return JSON.stringify([node.flagSource, node.flagInheritedFrom ?? null, node.flagReason ?? null]);
  }

  function refreshGraphDetail(kind: "scene" | "context", flag: string | null): void {
    if (!label) return;
    // Both publications can describe one node change. A context frame can
    // also arrive on its own, including for edits that leave the flags alone.
    if (graphDetailFrame && graphDetailFrame.kind !== kind && (kind === "scene" || flagDetailPending)
      && (graphDetailFrame.flag === flag || (kind === "context" && flag === null))) {
      graphDetailFrame = null;
      return;
    }
    graphDetailFrame = { kind, flag };
    flagDetailPending = true;
    host.fetchNode(label);
  }
  let historyIndex = -1;
  // A fetched statement may be taller than its preview. Keep a history restore
  // pending until the detail arrives, even if the preview clamps scrollTop.
  let restoringScroll: number | null = null;
  let error: string | null = null;
  let literatureKeys = new Set<string>();
  // The Critic verdict folds that stand open, each by the Critic's key, the
  // round and the fold, for the passage they were opened in: every redraw of
  // that passage puts them back, and another passage starts them closed.
  const openVerdictFolds = new Set<string>();
  let verdictFoldSubject: string | null = null;
  /** The feedback and diff texts the verdict block's mounts stand for. */
  let verdictTexts: Array<{ feedback: string; diff: string }> = [];
  // The host repeats drafts, targets and node detail on every refresh. A repeat
  // of what is already on screen leaves the passage standing: rebuilding it
  // replaces the scroll container under an in-flight scrollbar drag.
  // `appliedDrafts` is the drafts and targets last applied in full, serialized,
  // and `drawnDetail` the detail whose render completed. Each is recorded once
  // its work has finished, so an update that threw is taken again.
  let appliedDrafts: string | null = null;
  let drawnDetail: NodeDetailPayload | null = null;
  // An action button stays disabled from its click until the next render.
  // While one waits, a repeat renders like any other update.
  let actionPending = false;
  root.addEventListener("wheel", () => { restoringScroll = null; });
  root.addEventListener("pointerdown", (event) => {
    if ((event.target as Element).closest(".wb-body")) restoringScroll = null;
  });
  root.addEventListener("keydown", (event) => {
    if ((event.target as Element).closest(".wb-resize-handle, .wb-position")) return;
    if (["PageUp", "PageDown", "Home", "End", "ArrowUp", "ArrowDown", " "].includes(event.key)) restoringScroll = null;
  });

  const fields = createSmartField(container.ownerDocument.defaultView!, katex);
  const textFields = new Map<string, { element: HTMLElement; handle: SmartFieldHandle }>();
  fields.init({ postMessage(message) {
    if (isSmartFieldSaveRequest(message)) { host.saveText(message); return; }
    const event = message as { type: string; label?: string; reference?: string };
    if (event.type === "reveal-reference" && event.label) host.reveal?.(event.label);
    if (event.type === "open-literature-reference" && event.reference) host.openLiterature?.(event.reference);
  } });

  // Keep the actual editor element across scene/detail rerenders. Rebuilding
  // its textarea would lose the caret, unsaved edits, or an in-flight save.
  function hasCachedText(field: "content" | "description"): boolean {
    return textFields.has(`node:${label}:${field}`);
  }

  function editableText(el: HTMLElement, field: "content" | "description", value: string): void {
    if (!label) return;
    const fieldId = `node:${label}:${field}`;
    let mounted = textFields.get(fieldId);
    if (!mounted) {
      mounted = { element: el, handle: fields.mount(el, {
        fieldId, value, revision: value, kind: "tex", multiline: true,
        label: field === "content" ? "statement" : "description",
        placeholder: field === "content" ? "Add a statement…" : "Add a description…",
        debounceMs: 1000,
      }) };
      textFields.set(fieldId, mounted);
    } else {
      el.replaceWith(mounted.element);
    }
  }

  function discardCleanDetachedFields(): void {
    for (const [id, field] of textFields) {
      if (!root.contains(field.element) && !field.handle.hasPendingChanges()) {
        fields.unmount(id);
        textFields.delete(id);
      }
    }
  }

  function leavePassage(): void {
    const active = container.ownerDocument.activeElement as HTMLElement | null;
    if (active && root.contains(active)) active.blur();
    fields.flush();
  }

  function updateReferences(): void {
    fields.setReferences([
      ...(scene?.nodes.keys() ?? []),
      ...referenceNodes,
      ...(scene?.hierarchy.stages.flatMap((item) => item.prenodeLabel ? [item.prenodeLabel, item.presentationId] : []) ?? []),
      ...[...drafts.values()].flatMap((item) => [item.label, item.draft_handle ?? item.label]),
    ]);
  }

  function authoredTargetId(value: Pick<RegionPassage, "id" | "kind" | "targetId">): string | null {
    if (value.kind !== "target") return null;
    return value.targetId === undefined ? value.id : value.targetId;
  }

  /** Goal visits use the authored ID, even when the published region has an aG: layout ID. */
  function regionVisitId(value: RegionPassage): string {
    return authoredTargetId(value) ?? value.id;
  }

  function sceneRegionForTarget(id: string): SceneRegion | undefined {
    return scene?.regions.find((candidate) => candidate.kind === "target" &&
      (candidate.id === id || candidate.targetId === id));
  }

  function passageForTarget(target: TargetPayload, placed?: SceneRegion): RegionPassage {
    return {
      id: placed?.id ?? target.id,
      targetId: target.id,
      kind: "target",
      // Target payload labels are authored Goal names; retain them verbatim.
      label: target.label,
      summary: placed?.summary ?? "",
      state: target.state,
      deliverables: [...(target.deliverables ?? placed?.deliverables ?? [])],
      stageCount: placed?.stageCount ?? target.stageCount ?? 0,
      members: placed ? [...placed.members] : [],
    };
  }

  function passageForSceneRegion(value: SceneRegion): RegionPassage {
    if (value.kind === "target") {
      const targetId = authoredTargetId(value);
      const target = targetId ? targets.get(targetId) : undefined;
      if (target) return passageForTarget(target, value);
    }
    return {
      id: value.id,
      targetId: value.targetId,
      kind: value.kind,
      label: value.label,
      summary: value.summary,
      state: value.state,
      deliverables: [...value.deliverables],
      stageCount: value.stageCount,
      members: [...value.members],
    };
  }

  function refreshRegionPassage(value: RegionPassage | undefined, subjectId: string): RegionPassage | null {
    if (value?.kind === "cluster") {
      const placed = scene?.regions.find((candidate) => candidate.kind === "cluster" && candidate.id === value.id);
      return placed ? passageForSceneRegion(placed) : null;
    }
    const targetId = value ? authoredTargetId(value) : subjectId;
    if (targetId) {
      const placed = sceneRegionForTarget(targetId);
      if (placed) return passageForSceneRegion(placed);
      const target = targets.get(targetId);
      if (target) return passageForTarget(target);
      return null;
    }
    const placed = scene?.regions.find((candidate) => candidate.kind === "target" && candidate.id === (value?.id ?? subjectId));
    return placed ? passageForSceneRegion(placed) : null;
  }

  /** Reader history stores stable authored identities; the renderer needs the placed surface ID. */
  function rendererSubject(): ReaderSubject | null {
    return mode === "region" && region ? { kind: "region", id: region.id } : currentSubject();
  }

  /** Refresh Goal passages from the newest semantic and placed snapshots, pruning deleted visits. */
  function refreshRegionEntries(): void {
    if (mode === "region" && region) {
      const subjectId = currentSubject()?.id ?? regionVisitId(region);
      const refreshed = refreshRegionPassage(region, subjectId);
      if (refreshed) region = refreshed;
      else api.close();
    }
    for (let index = history.length - 1; index >= 0; index--) {
      const visit = history[index];
      if (visit.subject.kind !== "region") continue;
      const refreshed = refreshRegionPassage(visit.region, visit.subject.id);
      if (refreshed) {
        visit.region = refreshed;
        visit.subject = { kind: "region", id: regionVisitId(refreshed) };
        continue;
      }
      history.splice(index, 1);
      if (index < historyIndex) historyIndex--;
      else if (index === historyIndex) historyIndex = Math.min(historyIndex, history.length - 1);
    }
    if (history.length === 0) historyIndex = -1;
  }

  /** References use semantic identities, including prenodes with no geometry. */
  function resolveReference(target: string): string | null {
    const reference = referenceLabel(target);
    if (reference === null) return null;
    if (target.startsWith("node:")) {
      return scene?.nodes.has(reference) || referenceNodes.has(reference) ? reference : null;
    }
    if (target.startsWith("draft:")) {
      return drafts.has(reference) || [...drafts.values()].some((item) => item.label === reference) || scene?.hierarchy.stages.some((candidate) =>
        candidate.prenodeLabel === reference || candidate.presentationId === reference)
        ? reference
        : null;
    }
    return null;
  }

  function readInto(el: HTMLElement, text: string, options: SplitTexOptions = {}): void {
    renderReaderInto(el, text, katex, {
      ...options,
      resolveReference,
      onReference: host.reveal ? (target) => host.reveal!(target) : undefined,
      literatureKeys,
      onLiterature: host.openLiterature,
    });
  }

  let hoverLive = false;
  function clearHover(): void {
    if (!hoverLive) return;
    hoverLive = false;
    host.highlight(null);
  }

  /** Every navigable link also lights its node while the pointer rests on it. */
  function wireNav(el: HTMLElement): void {
    el.addEventListener("click", (e) => {
      e.stopPropagation();
      const target = (e.currentTarget as HTMLElement).dataset.nav!;
      if (target) host.navigate(target);
    });
    el.addEventListener("mouseenter", () => {
      const target = el.dataset.nav;
      if (target) {
        hoverLive = true;
        host.highlight(target);
      }
    });
    el.addEventListener("mouseleave", () => clearHover());
  }

  function chip(text: string, cls = ""): string {
    return `<span class="wb-chip ${cls}">${escapeHtml(text)}</span>`;
  }

  function nodeFlagChips(n: SceneNode, linkSource = false): string {
    if (!n.flagged) return "";
    const own = n.flagSource === "direct" ? chip("⚑ flagged", "bad") : "";
    const source = n.flagInheritedFrom;
    const inherited = linkSource && source
      ? `<button type="button" class="wb-chip bad" data-nav="${escapeHtml(source)}">⚑ inherited from ${escapeHtml(humanizeLabel(source))}</button>`
      : n.flagSource === "inherited" || source ? chip("⚑ inherited", "bad") : "";
    return own + inherited;
  }

  function memberLink(label: string, cls = ""): string {
    return `<button type="button" class="wb-link ${cls}" data-nav="${escapeHtml(label)}">${escapeHtml(humanizeLabel(label))}</button>`;
  }

  function memberRow(label: string): string {
    const node = scene?.nodes.get(label);
    return `<div class="wb-member" data-nav="${escapeHtml(label)}">${memberLink(label)}${node ? nodeFlagChips(node, true) : ""}</div>`;
  }

  function nodeChips(n: SceneNode): string {
    const chips: string[] = [];
    chips.push(chip(n.status, n.status === "provisional" ? "warm" : "ok"));
    if (n.reviewState && n.reviewState !== "unreviewed") chips.push(chip(n.reviewState, "ok"));
    if (sets?.frontier.has(n.label)) chips.push(chip("frontier", "pin"));
    if (sets?.pendingClosure.has(n.label)) chips.push(chip("pending closure", "warm"));
    if (sets?.reviewBlockers.has(n.label)) chips.push(chip("review blocker", "warm"));
    chips.push(nodeFlagChips(n));
    if (n.pendingProposals.length > 0) {
      chips.push(chip(`${n.pendingProposals.length} proposed`, "propose"));
    }
    if (n.lit && n.litKey) chips.push(chip(`⧉ ${n.litKey}`));
    for (const tag of n.tags.slice(0, 6)) chips.push(chip(tag));
    return chips.join("");
  }

  /** Repair levers on a flag tip, mirroring the inspector's repair rows. The
   *  three are separate project toggles: flag repair mode opens a flagged
   *  verified node to the agent repairing it, agent node edits opens any
   *  verified node, and flag clearing stays human-only until enabled.
   *
   *  Each button's on/off reads the stored leaf, because that is the value its
   *  own click flips. The umbrella setting can put a leaf's permission in force
   *  without setting it, which a bare "on" would hide twice over — it would
   *  claim the leaf is set, and then a click would silently set it for real
   *  with nothing on screen changing. So an overridden lever says both: the
   *  leaf it would write, and that full auto is granting the permission now.
   *  `flag_repair_mode` is outside the umbrella, so full auto grants it
   *  nothing and its lever carries neither the suffix nor the note. */
  function repairToggles(): string {
    const ws = (detail?.workflow_settings ?? null) as
      | {
          flag_repair_mode?: boolean;
          auto_node_edits?: boolean;
          auto_flag_clearing?: boolean;
          full_auto?: boolean;
        }
      | null;
    if (!ws) return "";
    const overridden = Boolean(ws.full_auto);
    const state = (leaf: boolean | undefined): string => (leaf ? "on" : "off");
    const umbrellaState = (leaf: boolean | undefined): string =>
      `${state(leaf)}${overridden && !leaf ? " (full auto)" : ""}`;
    const note = overridden
      ? " Full auto is granting this now; the button flips the underlying setting."
      : "";
    return (
      `<button data-action="toggle-flag-repair" title="${escapeHtml(FLAG_REPAIR_HELP)}">flag repair mode: ${state(
        ws.flag_repair_mode,
      )}</button>` +
      // The sentence on what agent node edits let an agent delete
      `<button data-action="toggle-auto-node-edits" title="${escapeHtml(AGENT_NODE_EDITS_HELP + note)}">agent node edits: ${umbrellaState(
        ws.auto_node_edits,
      )}</button>` +
      `<button data-action="toggle-flag-clearing" title="${escapeHtml(AGENT_FLAG_CLEARING_HELP + note)}">agent flag-clearing: ${umbrellaState(
        ws.auto_flag_clearing,
      )}</button>`
    );
  }

  function scopeStrip(): string {
    const parts: string[] = [];
    scopeVariables = [];
    const variable = (name: string): string =>
      `<span data-scope-variable="${scopeVariables.push(name) - 1}">${escapeHtml(name)}</span>`;
    const own = detail?.node as
      | { variables_introduced?: string[]; variables_used?: string[] }
      | undefined;
    if (own?.variables_introduced?.length) {
      parts.push(`<b>introduces</b> ${own.variables_introduced.slice(0, 8).map(variable).join(", ")}`);
    }
    if (own?.variables_used?.length) {
      parts.push(`<b>uses</b> ${own.variables_used.slice(0, 8).map(variable).join(", ")}`);
    }
    if (!context) {
      parts.push("loading upstream scope…");
    } else {
      const upstream = Object.keys(context.cumulative_variables ?? {});
      if (upstream.length > 0) {
        const shown = upstream.slice(0, 10);
        const more = upstream.length - shown.length;
        parts.push(
          `<b>in scope</b> ${shown.map(variable).join(", ")}${more > 0 ? ` +${more}` : ""}`,
        );
      }
      const assumptions = Object.keys(context.cumulative_assumptions ?? {});
      if (assumptions.length > 0) {
        scopeAssumptions = assumptions.slice(0, 4).map((a) => a.slice(0, 90));
        parts.push(
          `<b>assumes</b> ${scopeAssumptions
            .map((_, index) => `<span data-assumption="${index}"></span>`)
            .join(" · ")}`,
        );
      }
      const shadows = context.shadowing_warnings?.length ?? 0;
      if (shadows > 0) parts.push(`<b>⚠ ${shadows} shadowed variable${shadows === 1 ? "" : "s"}</b>`);
    }
    return `<div class="wb-scope">${parts.join("<br>") || "no upstream scope recorded"}</div>`;
  }

  /** Fill the mounts `scopeStrip` left behind. The assumptions are cut at 90
   *  chars, so they keep the tolerant default: a delimiter the cut orphaned
   *  still renders best-effort. A variable is a whole value, so a lone `$` in
   *  it stays literal. */
  function fillScope(): void {
    for (const el of root.querySelectorAll<HTMLElement>("[data-assumption]")) {
      const text = scopeAssumptions[Number(el.dataset.assumption)];
      if (text != null) renderTexInto(el, text, katex);
    }
    for (const el of root.querySelectorAll<HTMLElement>("[data-scope-variable]")) {
      const text = scopeVariables[Number(el.dataset.scopeVariable)];
      if (text != null) renderTexInto(el, text, katex, { orphanTolerant: false });
    }
  }

  /** Pending node-edit proposals, at the flag block's weight: what is waiting
   *  and the link that opens the diff. The drawer never inlines a diff. */
  function proposalBlock(pending: readonly number[]): string {
    if (pending.length === 0) return "";
    const count = pending.length;
    return (
      '<div class="wb-flag propose">' +
      `<b>✎ ${count} proposed edit${count === 1 ? "" : "s"}</b> — nothing is written until you accept` +
      `<div class="wb-flag-meta"><button class="wb-link" data-proposal="${escapeHtml(
        String(pending[0]),
      )}">review the diff ↗</button></div></div>`
    );
  }

  /** A Stage whose products changed out from under its narrative, or joined it
   *  after the narrative was written: name each one and how. A product is
   *  named by its current `label`, or by the label it was recorded under where
   *  it has none. A `moved` product still exists (edited after curation, or
   *  recorded on the resolved Stage), so it navigates by its current label; a
   *  `vanished` one was deleted and has no live node to point at, so it stays
   *  plain text. An entry with no `label` has no address and stays plain text
   *  too. */
  function staleBlock(value: StagePassage): string {
    if (!value.stale) return "";
    const rows = value.staleProducts
      .map((product) => {
        const current = product.label ?? null;
        const name = escapeHtml(humanizeLabel(current ?? product.label_snapshot));
        const node = current !== null ? scene?.nodes.get(current) : undefined;
        const chip = current !== null
          ? memberLink(current, "wb-dep-chip") + (node ? nodeFlagChips(node, true) : "")
          : name;
        // The Stage drawer's line for a moved product
        const moved = `${chip} changed or added since curation`;
        const body = product.reason === "moved" ? moved : `${chip} — no longer in the graph`;
        return `<div class="wb-flag-row">${body}</div>`;
      })
      .join("");
    return (
      '<div class="wb-flag stale">' +
      // The Stage drawer's stale box heading
      "<b>⧗ out of date</b> — products changed or were added after this narrative was written" +
      (rows || '<div class="wb-flag-meta">no products recorded</div>') +
      "</div>"
    );
  }

  /** Before a redraw: for the passage shown, the open state of each verdict
   *  fold as the drawer has it; for another passage, every fold closed. A
   *  closed drawer keeps the state of the passage it last showed. */
  function keepVerdictFolds(): void {
    if (mode === null) return;
    const subject = mode === "stage" || mode === "draft" ? label : null;
    if (subject !== verdictFoldSubject) {
      openVerdictFolds.clear();
      verdictFoldSubject = subject;
      return;
    }
    for (const el of root.querySelectorAll<HTMLDetailsElement>("details[data-verdict-fold]")) {
      noteVerdictFold(el);
    }
  }

  function noteVerdictFold(el: HTMLDetailsElement): void {
    const key = el.dataset.verdictFold ?? "";
    if (el.open) openVerdictFolds.add(key);
    else openVerdictFolds.delete(key);
  }

  /** An open draft's standing Critic verdict, the one its detail serves: where
   *  it applies, by its standing and its words; where it applies no longer, in
   *  the stale box, with what changed since. Nothing once the passage's draft
   *  is no longer open. */
  function verdictBlock(value: StagePassage): string {
    if (value.state !== "open") return "";
    const verdicts = Array.isArray(detail?.critic_verdicts)
      ? (detail!.critic_verdicts as unknown[]).filter((row): row is CriticVerdict =>
        typeof row === "object" && row !== null)
      : [];
    if (verdicts.length === 0) return "";
    verdictTexts = [];
    const groups = verdicts.map((row) => {
      const words = verdictWords(row.verdict);
      const meta = ` (${String(row.critic_role_set ?? "")}${verdictRoundWord()}${String(row.round)}, ${localMinute(row.created_at)})`;
      const slot = verdictTexts.push({
        feedback: String(row.feedback ?? ""),
        diff: row.suggested_diff == null ? "" : String(row.suggested_diff),
      }) - 1;
      if (row.counts) {
        const line = `${verdictStanding(Boolean(row.approved))}: ${words}${meta}`;
        return `<div class="wb-verdict" role="group" aria-label="${escapeHtml(line)}">` +
          `<div>${escapeHtml(line)}</div>${verdictFolds(row, slot)}</div>`;
      }
      const line = `${words.charAt(0).toUpperCase()}${words.slice(1)}${meta}`;
      const changed = Array.isArray(row.changed_since) ? row.changed_since : [];
      return `<div class="wb-flag stale wb-verdict" role="group" aria-label="${escapeHtml(line)}">` +
        // The label of the latest verdict where it applies no longer
        "<div>⧗ latest verdict, no longer applies</div>" +
        `<div class="wb-flag-meta">${escapeHtml(line)}</div>` +
        (changed.length > 0
          // The lead-in of the line naming what changed since the verdict
          ? `<div class="wb-flag-meta">${escapeHtml(`changed since the verdict: ${changed.map(verdictChange).join(", ")}`)}</div>`
          : "") +
        `${verdictFolds(row, slot)}</div>`;
    });
    // The heading for a draft's standing Critic verdict
    return `<h2 class="wb-section">Critic verdict</h2>${groups.join("")}`;
  }

  /** The two folds of one verdict, each open where the drawer last had it
   *  open; a verdict with no suggested diff has no diff fold. */
  function verdictFolds(row: CriticVerdict, slot: number): string {
    const fold = (name: string): string => {
      const key = JSON.stringify([String(row.critic_role_set ?? ""), row.round, name]);
      return ` data-verdict-fold="${escapeHtml(key)}"${openVerdictFolds.has(key) ? " open" : ""}`;
    };
    let html = `<details class="wb-verdict-fold"${fold("feedback")}>` +
      // The fold of a verdict's feedback
      "<summary>Feedback</summary>" +
      `<div data-verdict-feedback="${slot}"></div></details>`;
    if (row.suggested_diff != null && String(row.suggested_diff) !== "") {
      html += `<details class="wb-verdict-fold"${fold("diff")}>` +
        // The fold of a verdict's suggested diff
        "<summary>Suggested diff</summary>" +
        `<pre data-verdict-diff="${slot}"></pre></details>`;
    }
    return html;
  }

  /** Fill the verdict mounts: the feedback as agent prose is read here, the
   *  diff as the Communications panel draws one, both whole texts. */
  function fillVerdicts(): void {
    for (const el of root.querySelectorAll<HTMLElement>("[data-verdict-feedback]")) {
      const texts = verdictTexts[Number(el.dataset.verdictFeedback)];
      if (texts) readInto(el, texts.feedback, { orphanTolerant: false });
    }
    for (const el of root.querySelectorAll<HTMLElement>("[data-verdict-diff]")) {
      const texts = verdictTexts[Number(el.dataset.verdictDiff)];
      if (texts) renderTexInto(el, texts.diff, katex, { orphanTolerant: false });
    }
    for (const el of root.querySelectorAll<HTMLDetailsElement>("details[data-verdict-fold]")) {
      el.addEventListener("toggle", () => {
        if (root.contains(el)) noteVerdictFold(el);
      });
    }
  }

  function render(scrollTop?: number): void {
    const wasOpen = root.classList.contains("open");
    const active = container.ownerDocument.activeElement as HTMLTextAreaElement | null;
    const editor = active?.classList.contains("op-sf-input") && root.contains(active) ? active : null;
    const selection = editor ? [editor.selectionStart, editor.selectionEnd] : null;
    // A verdict fold's summary that holds the keyboard focus takes it back
    // after the rebuild, found again by the fold's key.
    const foldSummary = active?.tagName === "SUMMARY" && root.contains(active)
      ? (active.parentElement as HTMLElement | null)?.dataset.verdictFold ?? null
      : null;
    const scroll = scrollTop ?? restoringScroll ?? root.querySelector(".wb-body")?.scrollTop ?? 0;
    actionPending = false;
    renderContent();
    if (mode !== null) renderNavigation();
    if (editor && root.contains(editor)) {
      editor.focus({ preventScroll: true });
      if (selection) editor.setSelectionRange(selection[0], selection[1]);
    }
    if (foldSummary !== null) {
      const fold = [...root.querySelectorAll<HTMLElement>("details[data-verdict-fold]")]
        .find((el) => el.dataset.verdictFold === foldSummary);
      fold?.querySelector<HTMLElement>(":scope > summary")?.focus({ preventScroll: true });
    }
    const body = root.querySelector(".wb-body");
    if (body) body.scrollTop = scroll;
    discardCleanDetachedFields();
    if (wasOpen !== root.classList.contains("open")) host.geometryChanged?.();
  }

  function renderContent(): void {
    // rebuilding the drawer strands any in-flight mouseleave
    clearHover();
    keepVerdictFolds();
    if (mode === null) {
      root.classList.remove("open");
      return;
    }
    root.classList.add("open");
    if (mode === "region" && region) {
      renderRegion(region);
      return;
    }
    if (mode === "stage" && stage) {
      renderStage(stage);
      return;
    }
    if (mode === "draft" && draft) {
      const semanticStage = scene?.hierarchy.stages.find((candidate) =>
        candidate.presentationId === (draft!.draft_handle ?? draft!.label) || candidate.prenodeLabel === draft!.label);
      renderStage({
        title: (draft.draft_handle ?? draft.label).replace(/^draft:/i, ""),
        prenodeLabel: draft.label,
        state: draft.draft_resolution_state ?? "open",
        memberLabels: semanticStage?.memberLabels ?? [],
        description: draft.description ?? "",
        contentPreview: draft.content_preview ?? "",
        pendingProposals: draft.pending_proposals ?? [],
        stale: draft.stale ?? false,
        staleProducts: draft.stale_products ?? [],
      }, draft);
      return;
    }
    if (!label) return;
    const n = scene?.nodes.get(label);
    if (!n) {
      content.innerHTML = `<div class="wb-head">${titleMarkup(label, label)}
        <button class="wb-close" title="close">✕</button></div>
        <div class="wb-body">not in the current graph</div>`;
      wireClose();
      return;
    }
    const deps = n.deps.map((d) => scene!.nodes.get(d)).filter(Boolean) as SceneNode[];
    const dependents = n.dependents.map((d) => scene!.nodes.get(d)).filter(Boolean) as SceneNode[];
    const activeJudgment = (flagDetailPending ? null : detail?.active_flag_judgment ?? null) as
      | { verdict?: string; role_set?: string | null; actor?: string; created_at?: string }
      | null;
    const clearSuggestion = (flagDetailPending ? null : detail?.clear_suggestion_judgment ?? null) as
      | { verdict?: string; feedback?: string; role_set?: string | null; actor?: string }
      | null;
    // Keep the flag on the button's detail together with its token while a
    // scene publication is catching up. Lists use the flag in their scene.
    const displayed = !flagDetailPending && typeof detail?.node?.flagged === "boolean"
      ? { ...n, flagged: detail.node.flagged, flagReason: detail.node.flag_reason ?? null, ...readFlagPresentation(detail.node) }
      : n;
    const ownFlag = displayed.flagSource === "direct";
    const inheritedFrom = displayed.flagInheritedFrom ?? (
      displayed.flagSource === "inherited" ? displayed.flagSourceLabel : null
    );
    const paintedToken = typeof detail?.flag_token === "string" ? detail.flag_token : undefined;
    const inheritedFlag = inheritedFrom
      ? `<div class="wb-flag-row"><b>⚑ inherited</b> from <button class="wb-dep-chip" data-nav="${escapeHtml(
          inheritedFrom,
        )}">${escapeHtml(humanizeLabel(inheritedFrom))}</button></div>`
      : "";
    const flagBlock = displayed.flagged
      ? `<div class="wb-flag">${
          ownFlag
            ? `<b>⚑ flagged:</b> <div data-flag-reason></div>${
                activeJudgment
                  ? `<div class="wb-flag-meta">review judgment ${escapeHtml(
                      activeJudgment.verdict ?? "",
                    )} (${escapeHtml(String(activeJudgment.role_set ?? activeJudgment.actor ?? ""))}, ${escapeHtml(
                      String(activeJudgment.created_at ?? ""),
                    )})</div>`
                  : ""
              }`
            : ""
        }${inheritedFlag}</div>`
      : "";
    // A passing review of the standing concern while agent
    // flag-clearing is off: surface it green with the clear suggestion.
    const clearSuggestionBlock =
      ownFlag && clearSuggestion
        ? `<div class="wb-flag ok"><b>✓ ${escapeHtml(
            clearSuggestion.verdict ?? "",
          )}:</b> <div data-clear-feedback></div><div class="wb-flag-meta">passing review of this own flag (${escapeHtml(
            String(clearSuggestion.role_set ?? clearSuggestion.actor ?? ""),
          )}) — consider clearing this flag</div></div>`
        : "";
    content.innerHTML = `
      <div class="wb-head">
        ${titleMarkup(humanizeLabel(n.label), n.label)}
        <button class="wb-close" title="close">✕</button>
      </div>
      <div class="wb-body">
        <div class="wb-chips">${nodeChips(displayed)}</div>
        ${flagBlock}${clearSuggestionBlock}${proposalBlock(n.pendingProposals)}
        <h2 class="wb-section">Description</h2>
        <div class="wb-card-body" data-node-description></div>
        <h2 class="wb-section">Statement</h2>
        <div class="wb-statement" data-statement>…</div>
        <h2 class="wb-section">Scope</h2>
        ${scopeStrip()}
        <h2 class="wb-section">Depends on (${deps.length})</h2>
        ${deps
          .map(
            (d) => `
          <div class="wb-card" data-nav="${escapeHtml(d.label)}">
            <div class="wb-card-title">${memberLink(d.label)}${nodeFlagChips(d, true)}</div>
            <div class="wb-card-body" data-dep-statement="${escapeHtml(d.label)}"></div>
          </div>`,
          )
          .join("")}
        <h2 class="wb-section">Supports (${dependents.length})</h2>
        <div class="wb-dep-chips">
          ${dependents
            .map(
              (d) =>
                `<span class="wb-dep-chip" data-nav="${escapeHtml(d.label)}">${memberLink(d.label)}${nodeFlagChips(d, true)}</span>`,
            )
            .join("")}
        </div>
      </div>
      ${error ? `<div class="wb-error">${escapeHtml(error)}</div>` : ""}
      <div class="wb-actions">
        ${n.status === "verified" && !displayed.flagged ? `<button data-action="lock">🔒 Lock</button>` : ""}
        ${n.status === "locked" ? `<button data-action="unlock">🔓 Unlock</button>` : ""}
        ${
          ownFlag
            ? `<button data-action="flag" class="danger">Update Flag</button>
               <button data-action="clear-flag" class="danger" title="${escapeHtml(OWN_FLAG_CLEAR_HELP)}"${!detail || flagDetailPending || clearing.has(n.label) ? " disabled" : ""}>Clear ⚑</button>`
            : `<button data-action="flag" class="danger">⚑ Flag${
                displayed.flagSource === "inherited" ? " (upgrade to tip)" : ""
              }</button>`
        }
        ${ownFlag ? repairToggles() : ""}
        <button data-inspector>inspector ↗</button>
        <div class="wb-note">review passes belong to the Reviewer agent — watch them on the Review lens</div>
      </div>
    `;
    const statement = root.querySelector<HTMLElement>("[data-statement]");
    if (statement) {
      // The loaded content is the whole statement, so nothing can orphan an
      // opener in it; the preview is cut at 460 chars and keeps the tolerant
      // default, which is what the cut needs.
      const loaded = typeof detail?.node?.content === "string" ? detail.node.content : undefined;
      const content = loaded ?? n.contentPreview;
      if (loaded !== undefined || hasCachedText("content")) editableText(statement, "content", loaded ?? "");
      else if (content) readInto(statement, content);
      else statement.textContent = detail ? "(no statement recorded)" : "loading…";
    }
    const flagReason = root.querySelector<HTMLElement>("[data-flag-reason]");
    if (flagReason) {
      readInto(flagReason, displayed.flagReason ?? "(no reason recorded)");
    }
    const clearFeedback = root.querySelector<HTMLElement>("[data-clear-feedback]");
    if (clearFeedback) {
      readInto(clearFeedback, clearSuggestion?.feedback ?? "");
    }
    const description = root.querySelector<HTMLElement>("[data-node-description]");
    if (description) {
      const loaded = detail?.node?.description;
      if (typeof loaded === "string" || hasCachedText("description")) editableText(description, "description", typeof loaded === "string" ? loaded : "");
      else readInto(description, n.description);
    }
    fillScope();
    for (const el of root.querySelectorAll<HTMLElement>("[data-dep-statement]")) {
      const dep = scene!.nodes.get(el.dataset.depStatement!);
      if (dep) readInto(el, dep.contentPreview || dep.description);
    }
    wireClose();
    for (const el of root.querySelectorAll<HTMLElement>("[data-nav]")) {
      wireNav(el);
    }
    for (const el of root.querySelectorAll<HTMLButtonElement>("[data-action]")) {
      el.addEventListener("click", () => {
        if (el.disabled) return;
        const action = el.dataset.action as WorkbenchAction;
        if (action === "clear-flag") {
          if (clearing.has(n.label)) return;
          clearing.add(n.label);
        }
        el.disabled = true;
        actionPending = true;
        if (action === "clear-flag" && paintedToken !== undefined) host.action(action, n.label, paintedToken);
        else host.action(action, n.label);
      });
    }
    root.querySelector<HTMLElement>("[data-inspector]")?.addEventListener("click", () => {
      // hand off to the deep surface — one open view of a node at a time
      host.openInspector(n.label);
      api.close();
    });
  }

  function renderRegion(r: RegionPassage): void {
    const targetId = authoredTargetId(r);
    const goalIds = new Set([r.id]);
    if (targetId) {
      goalIds.add(targetId);
      for (const candidate of scene?.regions ?? []) {
        if (candidate.kind === "target" && (candidate.targetId === targetId || candidate.id === targetId)) {
          goalIds.add(candidate.id);
        }
      }
    }
    const stages = scene?.hierarchy.stages.filter((item) => item.goalId !== null && goalIds.has(item.goalId)) ?? [];
    const stageHandles = new Set(stages.map((item) => item.presentationId));
    const unplaced = [...drafts.values()].filter((item) => targetId !== null && item.target_id === targetId &&
      !stageHandles.has(item.draft_handle ?? item.label));
    const inventoryCount = stages.length + unplaced.length;
    const deliverables =
      r.kind === "target" && r.deliverables.length > 0
        ? `<h2 class="wb-section">Deliverables</h2>
           ${r.deliverables
             .map(
               (d, index) =>
                 `<div class="wb-card-body wb-deliverable">▸ <span data-deliverable="${index}"></span></div>`,
             )
             .join("")}`
        : "";
    content.innerHTML = `
      <div class="wb-head">
        ${titleMarkup(r.label, r.label)}
        <button class="wb-close" title="close">✕</button>
      </div>
      <div class="wb-body">
        <div class="wb-chips">
          ${chip(r.kind === "cluster" ? "cluster" : "target")}
          ${r.state ? chip(r.state, "pin") : ""}
          ${r.members.length > 0 ? chip(`${r.members.length} members`) : ""}
          ${r.kind === "target" && inventoryCount > 0 ? chip(`${inventoryCount} Stage${inventoryCount === 1 ? "" : "s"}`) : ""}
        </div>
        <h2 class="wb-section">${r.kind === "target" ? "Request" : "Description"}</h2>
        <div class="wb-card-body" data-region-summary></div>
        ${deliverables}
        ${r.kind === "target" && inventoryCount > 0 ? `<h2 class="wb-section">Stages (${inventoryCount})</h2>
          ${stages.map((item) => `<button class="wb-link wb-stage-row" data-reader-stage="${escapeHtml(item.id)}">${escapeHtml(stageTitle(item.title))}</button>`).join("")}
          ${unplaced.map((item) => `<button class="wb-link wb-stage-row" data-reader-draft="${escapeHtml(item.draft_handle ?? item.label)}">${escapeHtml(stageTitle(item.draft_handle ?? item.label))}</button>`).join("")}` : ""}
        ${r.members.length > 0 ? `<h2 class="wb-section">Members</h2>
        ${r.members.map(memberRow).join("")}` : ""}
      </div>
      ${
        r.kind === "target" && targetId !== null
          ? `<div class="wb-actions"><button data-dashboard="${escapeHtml(targetId)}">dashboard ↗</button></div>`
          : ""
      }
    `;
    const summary = root.querySelector<HTMLElement>("[data-region-summary]");
    if (summary) readInto(summary, r.summary);
    for (const el of root.querySelectorAll<HTMLElement>("[data-deliverable]")) {
      const text = r.deliverables[Number(el.dataset.deliverable)];
      if (text != null) readInto(el, text);
    }
    wireClose();
    for (const el of root.querySelectorAll<HTMLElement>("[data-nav]")) {
      wireNav(el);
    }
    root
      .querySelector<HTMLElement>("[data-dashboard]")
      ?.addEventListener("click", (e) =>
        host.openTarget((e.currentTarget as HTMLElement).dataset.dashboard!),
      );
  }

  function renderStage(value: StagePassage, prenode?: GraphPayloadNode): void {
    const semanticPrenode = value.prenodeLabel !== null;
    const metadata = prenode ?? [...drafts.values()].find((item) => item.label === value.prenodeLabel ||
      item.draft_handle === value.prenodeLabel);
    const dependencies = metadata?.dependencies ?? [];
    content.innerHTML = `
      <div class="wb-head">
        ${titleMarkup(stageTitle(value.title), value.prenodeLabel ?? value.title)}
        <button class="wb-close" title="close">✕</button>
      </div>
      <div class="wb-body">
        <div class="wb-chips">
          ${chip(semanticPrenode ? "Stage" : "unstaged batch")}
          ${semanticPrenode ? chip("prenode", "pin") : ""}
          ${value.state ? chip(value.state, "pin") : ""}
          ${chip(`${value.memberLabels.length} member${value.memberLabels.length === 1 ? "" : "s"}`)}
          ${value.stale ? chip("⧗ out of date", "stale") : ""}
        </div>
        ${staleBlock(value)}${proposalBlock(value.pendingProposals)}
        <h2 class="wb-section">Description</h2>
        <div class="wb-card-body" data-stage-description></div>
        ${
          semanticPrenode
            ? `<h2 class="wb-section">Statement</h2>
               <div class="wb-statement" data-stage-statement>…</div>`
            : ""
        }
        ${verdictBlock(value)}
        ${metadata ? `<h2 class="wb-section">Depends on (${dependencies.length})</h2>
          ${dependencies.map(memberRow).join("")}` : ""}
        <h2 class="wb-section">Products</h2>
        ${value.memberLabels
          .map(
            (member) =>
              memberRow(member),
          )
          .join("")}
      </div>
      ${
        semanticPrenode
          ? `<div class="wb-actions"><button data-stage-inspector>inspector ↗</button></div>`
          : ""
      }
    `;
    const statement = root.querySelector<HTMLElement>("[data-stage-statement]");
    if (statement) {
      // Resolved draft handles are returned by GET /node/{handle} as a bare
      // DraftHandleRecord, while single-origin drafts may use the usual
      // `{node: ...}` detail envelope. Accept both exact backend shapes.
      const bareDraftContent = typeof detail?.content === "string" ? detail.content : undefined;
      const loaded =
        (typeof detail?.node?.content === "string" ? detail.node.content : undefined) ??
        bareDraftContent;
      const content = loaded ?? value.contentPreview;
      if (loaded !== undefined || hasCachedText("content")) editableText(statement, "content", loaded ?? "");
      else if (content) readInto(statement, content);
      else statement.textContent = detail ? "(no statement recorded)" : "loading…";
    }
    const stageDescription = root.querySelector<HTMLElement>("[data-stage-description]");
    if (stageDescription) {
      const loaded = detail?.node?.description ?? detail?.description;
      if (semanticPrenode && detail?.origin_label !== null && (typeof loaded === "string" || hasCachedText("description"))) {
        editableText(stageDescription, "description", typeof loaded === "string" ? loaded : "");
      }
      else readInto(stageDescription, value.description);
    }
    fillVerdicts();
    wireClose();
    for (const el of root.querySelectorAll<HTMLElement>("[data-nav]")) {
      wireNav(el);
    }
    root.querySelector<HTMLElement>("[data-stage-inspector]")?.addEventListener("click", () => {
      if (!value.prenodeLabel) return;
      host.openInspector(value.prenodeLabel);
      api.close();
    });
  }

  /** Every proposal link in the current drawer content. Wired from wireClose,
   *  which every render path already calls, so the node and Stage modes cannot
   *  disagree about whether the link is live. */
  function wireProposalLinks(): void {
    for (const el of root.querySelectorAll<HTMLElement>("[data-proposal]")) {
      el.addEventListener("click", (event) => {
        event.stopPropagation();
        const id = Number(el.dataset.proposal);
        if (Number.isFinite(id)) host.openProposal(id);
      });
    }
  }

  function wireClose(): void {
    wireProposalLinks();
    for (const el of root.querySelectorAll<HTMLElement>("[data-reader-stage]")) {
      el.addEventListener("click", () => {
        const value = scene?.hierarchy.stages.find((item) => item.id === el.dataset.readerStage);
        if (value) api.showStage(value);
      });
    }
    for (const el of root.querySelectorAll<HTMLElement>("[data-reader-draft]")) {
      el.addEventListener("click", () => api.showDraft(el.dataset.readerDraft!));
    }
    const close = root.querySelector<HTMLElement>(".wb-close");
    close?.setAttribute("aria-label", "Close reader");
    close?.addEventListener("click", () => {
      api.close();
    });
    // Same gesture as the inspector's label row: the title copies the raw
    // label, the name agents know the thing by.
    const title = root.querySelector<HTMLElement>(".wb-title[data-copy]");
    title?.addEventListener("click", () => {
      host.copy(title.dataset.copy ?? "");
    });
  }

  /** The reader heading: visible text plus the raw label a click copies. */
  function titleMarkup(visible: string, raw: string): string {
    return `<h1 class="wb-title" data-copy="${escapeHtml(raw)}" title="Click to copy ${escapeHtml(raw)}">${escapeHtml(visible)}</h1>`;
  }

  function currentSubject(): ReaderSubject | null {
    if (mode === "node" && label) return { kind: mode, id: label };
    if (mode === "stage" && stage) return { kind: mode, id: stage.id };
    if (mode === "region" && region) return { kind: mode, id: regionVisitId(region) };
    if (mode === "draft" && draft) return { kind: mode, id: draft.draft_handle ?? draft.label };
    return null;
  }

  function sameSubject(a: ReaderSubject | null, b: ReaderSubject): boolean {
    return a?.kind === b.kind && a.id === b.id;
  }

  function saveReadingPosition(): void {
    const entry = history[historyIndex];
    if (!entry || !sameSubject(currentSubject(), entry.subject)) return;
    entry.scrollTop = root.querySelector(".wb-body")?.scrollTop ?? 0;
    entry.camera = captureCamera();
  }

  function openEntry(next: ReaderEntry, restoring = false): void {
    const same = sameSubject(currentSubject(), next.subject);
    const previousLabel = label;
    if (same && next.label !== (label ?? undefined)) leavePassage();
    if (!same) {
      saveReadingPosition();
      leavePassage();
      if (!restoring) {
        const previous = history[historyIndex];
        if (mode === null && previous && sameSubject(previous.subject, next.subject)) {
          // Closing the drawer does not create a second visit on reopening it.
          next.scrollTop = previous.scrollTop;
          history[historyIndex] = next;
        } else {
          history.splice(historyIndex + 1);
          history.push(next);
          if (history.length > HISTORY_LIMIT) history.shift();
          historyIndex = history.length - 1;
        }
      }
    } else {
      // Refresh metadata on the existing visit without replacing its position.
      Object.assign(history[historyIndex], {
        label: next.label, stage: next.stage, region: next.region, draft: next.draft,
      });
    }
    mode = next.subject.kind;
    label = next.label ?? null;
    stage = next.stage ?? null;
    region = next.region ?? null;
    draft = next.draft ?? null;
    if (!same) restoringScroll = label && next.scrollTop > 0 ? next.scrollTop : null;
    if (!same || label !== previousLabel) {
      detail = null;
      flagDetailPending = false;
      graphDetailFrame = null;
      context = null;
      error = null;
    }
    render(same ? undefined : next.scrollTop);
    host.subjectChanged?.(rendererSubject());
    if (restoring && next.camera) host.restoreCamera?.({ pan: { ...next.camera.pan }, zoom: next.camera.zoom });
    if ((!same || label !== previousLabel) && label) {
      host.fetchNode(label);
      if (mode === "node" || mode === "draft") host.fetchContext(label);
    }
  }

  function activateEntry(next: ReaderEntry, restoring = false): void {
    host.activated?.(next.subject);
    openEntry(next, restoring);
  }

  function traverseHistory(delta: number): void {
    const index = historyIndex + delta;
    if (index < 0 || index >= history.length) return;
    saveReadingPosition();
    historyIndex = index;
    const entry = history[index];
    if (entry.subject.kind === "stage") {
      const current = scene?.hierarchy.stages.find((item) => item.id === entry.subject.id) ?? entry.stage;
      entry.stage = current ? readerStage(current) : undefined;
      entry.label = entry.stage?.prenodeLabel ?? undefined;
    } else if (entry.subject.kind === "region") {
      entry.region = refreshRegionPassage(entry.region, entry.subject.id) ?? entry.region;
      if (entry.region) entry.subject = { kind: "region", id: regionVisitId(entry.region) };
    } else if (entry.subject.kind === "draft") {
      entry.draft = drafts.get(entry.subject.id) ?? entry.draft;
      entry.label = entry.draft?.label;
      const promoted = entry.draft ? resolvedDraftStage(entry.draft) : undefined;
      if (promoted) {
        entry.subject = { kind: "stage", id: promoted.id };
        entry.stage = promoted;
        entry.label = promoted.prenodeLabel ?? undefined;
        entry.draft = undefined;
      }
    }
    activateEntry(entry, true);
  }

  function renderNavigation(): void {
    const head = content.querySelector<HTMLElement>(".wb-head")!;
    const nav = document.createElement("nav");
    nav.className = "wb-history";
    nav.setAttribute("aria-label", "Reader history");
    for (const [name, delta, enabled] of [
      ["Back", -1, historyIndex > 0],
      ["Forward", 1, historyIndex + 1 < history.length],
    ] as const) {
      const button = document.createElement("button");
      button.textContent = name;
      button.dataset.readerHistory = name.toLowerCase();
      button.disabled = !enabled;
      button.addEventListener("click", () => traverseHistory(delta));
      nav.appendChild(button);
    }
    const position = document.createElement("select");
    position.className = "wb-position";
    position.setAttribute("aria-label", "Reader position");
    for (const [value, name] of [["auto", "Auto"], ["right", "Right"], ["bottom", "Bottom"]] as const) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = name;
      position.appendChild(option);
    }
    position.value = layout.dock;
    position.addEventListener("change", () => {
      const nextDock = position.value as GraphReaderLayout["dock"];
      if (nextDock === layout.dock) return;
      endResize(false);
      layout = { ...layout, dock: nextDock };
      applyGeometry();
      host.layoutChanged({ ...layout });
    });
    const path = document.createElement("nav");
    path.className = "wb-reader-path";
    path.setAttribute("aria-label", "Reader path");
    path.append("Reader: ");
    const nodeStage = mode === "node" && label
      ? scene?.hierarchy.stages.find((item) => item.memberLabels.includes(label!)) : undefined;
    const goalId = stage?.goalId ?? draft?.target_id ?? nodeStage?.goalId ?? (label ? scene?.nodes.get(label)?.targetId : undefined);
    const goal = goalId ? scene?.regions.find((item) => item.kind === "target" && (item.id === goalId || item.targetId === goalId)) : undefined;
    const goalTargetId = goal ? authoredTargetId(passageForSceneRegion(goal)) ?? goal.id : goalId;
    const goalTarget = goalTargetId ? targets.get(goalTargetId) : undefined;
    const goalName = goalTarget?.label ?? goal?.label;
    if (goalName) {
      const crumb = document.createElement(goal || goalTarget ? "button" : "span");
      crumb.className = "wb-link";
      crumb.textContent = `Goal: ${goalName}`;
      if (goalTargetId && (goal || goalTarget)) crumb.addEventListener("click", () => {
        if (goal) api.showRegion(goal);
        else api.showTarget(goalTargetId);
      });
      path.append(crumb, " › ");
    }
    if (nodeStage) {
      const crumb = document.createElement("button");
      crumb.className = "wb-link";
      crumb.textContent = `Stage: ${stageTitle(nodeStage.title)}`;
      crumb.addEventListener("click", () => api.showStage(nodeStage));
      path.append(crumb, " › ");
    }
    const current = document.createElement("span");
    current.setAttribute("aria-current", "page");
    current.textContent = mode === "region" ? `${region?.kind === "target" ? "Goal" : "Cluster"}: ${region?.label}`
      : mode === "stage" ? `Stage: ${stageTitle(stage?.title ?? "")}`
        : mode === "draft" ? `${!draft?.draft_resolution_state || draft.draft_resolution_state === "open" ? "Uncurated Stage" : "Stage"}: ${stageTitle(draft?.draft_handle ?? draft?.label ?? "")}`
          : `Node: ${humanizeLabel(label ?? "")}`;
    path.appendChild(current);
    head.prepend(nav);
    head.insertBefore(position, head.querySelector(".wb-close"));
    head.appendChild(path);
  }

  function entry(subject: ReaderSubject): ReaderEntry {
    return { subject, scrollTop: 0, camera: captureCamera() };
  }

  function captureCamera(): ReaderCameraSnapshot | null {
    const snapshot = host.captureCamera?.();
    return snapshot ? { pan: { ...snapshot.pan }, zoom: snapshot.zoom } : null;
  }

  function readerStage(value: SceneStage): SceneStage {
    const metadata = drafts.get(value.presentationId) ?? [...drafts.values()].find((item) => item.label === value.prenodeLabel);
    return metadata ? { ...value, prenodeLabel: metadata.label } : value;
  }

  function resolvedDraftStage(value: GraphPayloadNode): SceneStage | undefined {
    if (!value.draft_resolution_state || value.draft_resolution_state === "open") return undefined;
    const semantic = scene?.hierarchy.stages.find((item) => item.presentationId === (value.draft_handle ?? value.label) ||
      item.prenodeLabel === value.label);
    return semantic ? readerStage(semantic) : undefined;
  }

  function promoteResolvedDraft(): boolean {
    const semantic = mode === "draft" && draft ? resolvedDraftStage(draft) : undefined;
    if (!semantic) return false;
    const visit = history[historyIndex];
    visit.subject = { kind: "stage", id: semantic.id };
    visit.stage = semantic;
    visit.label = semantic.prenodeLabel ?? undefined;
    visit.draft = undefined;
    mode = "stage";
    stage = semantic;
    draft = null;
    label = semantic.prenodeLabel;
    render();
    host.subjectChanged?.(rendererSubject());
    return true;
  }

  function stageTitle(value: string): string {
    return humanizeLabel(value.replace(/^draft:/i, ""));
  }

  function stageEntry(value: SceneStage): ReaderEntry {
    const semantic = readerStage(value);
    return { ...entry({ kind: "stage", id: semantic.id }), stage: semantic, label: semantic.prenodeLabel ?? undefined };
  }

  function draftEntry(value: GraphPayloadNode): ReaderEntry {
    const semantic = resolvedDraftStage(value);
    return semantic ? stageEntry(semantic)
      : { ...entry({ kind: "draft", id: value.draft_handle ?? value.label }), draft: value, label: value.label };
  }

  function takeDrafts(nodes: GraphPayloadNode[], nextTargets: TargetPayload[]): void {
    drafts = new Map(nodes.filter((item) => item.status === "prenode").map((item) => [item.draft_handle ?? item.label, item]));
    referenceNodes = new Set(nodes.filter((item) => item.status !== "prenode").map((item) => item.label));
    targets = new Map(nextTargets.map((item) => [item.id, item]));
    updateReferences();
    refreshRegionEntries();
    if (mode === "draft" && draft) {
      const next = drafts.get(draft.draft_handle ?? draft.label);
      if (!next) { api.close(); return; }
      draft = next;
      if (promoteResolvedDraft()) return;
      openEntry(draftEntry(next));
      return;
    }
    if (mode !== null) render();
  }

  const api: WorkbenchApi = {
    element: root,
    showNode(next: string): void {
      activateEntry({ ...entry({ kind: "node", id: next }), label: next });
    },
    showRegion(next: SceneRegion): void {
      const passage = passageForSceneRegion(next);
      activateEntry({ ...entry({ kind: "region", id: regionVisitId(passage) }), region: passage });
    },
    showTarget(id: string): void {
      const target = targets.get(id);
      if (!target) return;
      const passage = passageForTarget(target, sceneRegionForTarget(id));
      activateEntry({ ...entry({ kind: "region", id: regionVisitId(passage) }), region: passage });
    },
    showStage(next: SceneStage): void {
      activateEntry(stageEntry(next));
    },
    showDraft(handle: string): void {
      const next = drafts.get(handle) ?? [...drafts.values()].find((item) => item.label === handle);
      if (!next) return;
      activateEntry(draftEntry(next));
    },
    applyDrafts(nodes: GraphPayloadNode[], nextTargets: TargetPayload[]): void {
      const incoming = JSON.stringify([nodes, nextTargets]);
      if (incoming === appliedDrafts && !actionPending) return;
      appliedDrafts = null;
      takeDrafts(nodes, nextTargets);
      appliedDrafts = incoming;
    },
    applyScene(nextScene: Scene, nextSets: DerivedSets): void {
      // A scene application that returns early leaves the region entries for
      // the next applyDrafts to refresh, so only one that runs to its end
      // keeps a repeat of the drafts skippable.
      const settledDrafts = appliedDrafts;
      appliedDrafts = null;
      const oldNode = label ? scene?.nodes.get(label) : undefined;
      const previousRendererSubject = rendererSubject();
      const nodesById = new Map([...nextScene.nodes.values()].filter((item) => item.id).map((item) => [item.id, item]));
      for (const visit of history) {
        if (visit.subject.kind !== "node") continue;
        const previous = scene?.nodes.get(visit.subject.id);
        const renamed = previous?.id ? nodesById.get(previous.id) : undefined;
        if (renamed && renamed.label !== visit.subject.id) {
          visit.subject = { kind: "node", id: renamed.label };
          visit.label = renamed.label;
        }
      }
      scene = nextScene;
      sets = nextSets;
      updateReferences();
      if (promoteResolvedDraft()) return;
      if (mode === "node" && oldNode) {
        const nextNode = oldNode.id
          ? [...nextScene.nodes.values()].find((node) => node.id === oldNode.id)
          : nextScene.nodes.get(oldNode.label);
        if (!nextNode) { api.close(); return; }
        if (nextNode.label !== label) {
          // A backend rename refreshes an identity; it is not a reader visit.
          leavePassage();
          label = nextNode.label;
          detail = null;
          flagDetailPending = false;
          graphDetailFrame = null;
          context = null;
          error = null;
          host.fetchNode(label);
          host.fetchContext(label);
          host.subjectChanged?.(rendererSubject());
        } else if (flagFrame(oldNode) !== flagFrame(nextNode)) {
          refreshGraphDetail("scene", flagFrame(nextNode));
        }
      }
      refreshRegionEntries();
      if (mode === null) return;
      if (mode === "stage" && stage) {
        const refreshed = nextScene.hierarchy.stages.find((candidate) => candidate.id === stage!.id);
        stage = refreshed ? readerStage(refreshed) : null;
        if (!stage) { api.close(); return; }
        if (stage.prenodeLabel !== label) { openEntry(stageEntry(stage)); return; }
      }
      if (mode !== null) render();
      const nextRendererSubject = rendererSubject();
      if (mode === "region" && !sameSubject(previousRendererSubject, nextRendererSubject!)) {
        host.subjectChanged?.(nextRendererSubject);
      }
      appliedDrafts = settledDrafts;
    },
    refreshFromGraphContext(nodes: GraphPayloadNode[]): void {
      const current = nodes.find((node) => node.label === label);
      const flag = current
        ? flagFrame({ ...readFlagPresentation(current), flagReason: current.flag_reason ?? null })
        : null;
      refreshGraphDetail("context", flag);
      if (mode !== null) render();
    },
    applyDetail(forLabel: string, nextDetail: NodeDetailPayload): void {
      const repeated = forLabel === label && detail !== null && drawnDetail === detail && !actionPending && !flagDetailPending &&
        JSON.stringify(nextDetail) === JSON.stringify(detail);
      const entity = nextDetail.node ?? nextDetail;
      for (const key of ["content", "description"] as const) {
        const value = entity[key];
        if (typeof value !== "string") continue;
        const handle = textFields.get(`node:${forLabel}:${key}`)?.handle;
        // A field that was being edited when this text first arrived refused
        // it, and takes it from a repeat once it is free.
        if (handle && !(repeated && handle.value === value)) handle.setValueIfClean(value, value);
      }
      if (forLabel !== label) return;
      detail = nextDetail;
      flagDetailPending = false;
      if (!repeated) render();
      drawnDetail = nextDetail;
      restoringScroll = null;
    },
    applyContext(forLabel: string, nextContext: NodeContextPayload): void {
      if (forLabel !== label) return;
      context = nextContext;
      render();
    },
    applyFieldMessage(message: unknown): boolean {
      const handled = fields.applyMessage(message);
      discardCleanDetachedFields();
      return handled;
    },
    setLiterature(keys: string[]): void {
      const next = new Set(keys);
      if (next.size === literatureKeys.size && keys.every((key) => literatureKeys.has(key))) return;
      literatureKeys = next;
      fields.setLiterature(keys);
      // Prose outside the editable fields resolves its literature links when
      // the passage is drawn.
      if (mode !== null) render();
    },
    actionAck(action: string, forLabel: string, ok: boolean, message?: string): void {
      if (action === "clear-flag") clearing.delete(forLabel);
      if (forLabel !== label) return;
      error = ok ? null : (message ?? "action failed");
      if (action === "clear-flag" || action === "flag") {
        flagDetailPending = true;
        host.fetchNode(forLabel);
      }
      if (
        ok &&
        (action === "toggle-flag-repair" ||
          action === "toggle-auto-node-edits" ||
          action === "toggle-flag-clearing")
      ) {
        // settings moved — re-fetch so the toggle labels show the new state
        host.fetchNode(forLabel);
        return;
      }
      render();
    },
    setLayout(next: GraphReaderLayout): void {
      const restored = readGraphReaderLayout(next);
      if (!restored) return;
      endResize(false);
      layout = restored;
      applyGeometry();
    },
    getLayout(): GraphReaderLayout {
      return { ...layout };
    },
    getDock(): "right" | "bottom" {
      return dock;
    },
    close(): void {
      endResize(false);
      saveReadingPosition();
      leavePassage();
      mode = null;
      label = null;
      region = null;
      stage = null;
      draft = null;
      restoringScroll = null;
      render();
      host.subjectChanged?.(null);
      host.closed();
    },
    isOpen(): boolean {
      return mode !== null;
    },
    currentLabel(): string | null {
      return mode === "node" || mode === "stage" || mode === "draft" ? label : null;
    },
  };
  return api;
}

/** One entry of a node detail's `critic_verdicts`. */
interface CriticVerdict {
  critic_role_set?: string;
  round?: number;
  verdict?: string;
  feedback?: string;
  suggested_diff?: string | null;
  created_at?: string;
  counts?: boolean;
  approved?: boolean;
  changed_since?: string[];
}

function verdictWords(code: unknown): string {
  const words: Record<string, string> = {
    // The words of the verdict FATAL
    FATAL: "fatal issue(s)",
    // The words of the verdict SERIOUS
    SERIOUS: "serious issue(s)",
    // The words of the verdict WARNING
    WARNING: "warning(s)",
    // The words of the verdict MINOR
    MINOR: "minor issue(s)",
    // The words of the verdict NOISSUE
    NOISSUE: "no issues",
  };
  const text = String(code ?? "");
  return Object.prototype.hasOwnProperty.call(words, text) ? words[text] : text;
}

function verdictStanding(approved: boolean): string {
  return approved
    // The standing of a verdict that applies and approves
    ? "Approved"
    // The standing of a verdict that applies and does not approve
    : "Not approved";
}

function verdictRoundWord(): string {
  // The round's word in a verdict's line, before its stored number
  return ", round ";
}

/** One entry of what changed since a verdict: a draft's own field by the name
 *  the reader heads it with (the inspector's for the one it has no heading
 *  for), a dependency by its humanized label. */
function verdictChange(entry: unknown): string {
  const text = String(entry);
  const fields: Record<string, string> = {
    // The name of a draft's statement in the line of what changed
    content: "Statement",
    // The name of a draft's description in the line of what changed
    description: "Description",
    // The name of a draft's dependencies in the line of what changed
    dependencies: "Depends on",
    // The name of a draft's paper references in the line of what changed
    paper_references: "paper references",
  };
  if (Object.prototype.hasOwnProperty.call(fields, text)) return fields[text];
  if (text.startsWith("dependency ")) {
    // A dependency's lead-in in the line of what changed
    return `dependency ${humanizeLabel(text.slice("dependency ".length).replace(/^draft:/i, ""))}`;
  }
  return text;
}

/** A stored time as the Node Inspector prints one: local `YYYY-MM-DD HH:MM`. */
function localMinute(value: unknown): string {
  if (!value) return "";
  const date = new Date(String(value));
  if (Number.isNaN(date.getTime())) return String(value);
  const pad = (n: number): string => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ` +
    `${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function escapeHtml(value: unknown): string {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}
