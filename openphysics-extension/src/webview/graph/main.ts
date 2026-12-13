/**
 * Graph viewer webview bootstrap: the policy loop between the adapter's
 * events and the pure state machine, the toolbar shell, and host-panel
 * message plumbing. Rendering goes through the adapter; nothing here touches
 * cytoscape directly.
 */

import { AdapterEvent, GraphRenderer, HullMode, createRenderer } from "./adapter";
import { flagClearMessage } from "../../flagView";
import {
  Lens,
  PolicyEffect,
  PolicyEvent,
  PolicyState,
  computeView,
  deriveSets,
  initialState,
  transition,
} from "./policy";
import {
  ClusterPayload,
  GraphPayloadNode,
  InitPayload,
  Scene,
  TargetPayload,
  assembleScene,
  buildScene,
} from "./scene";
import type { GraphHierarchyPayloadV1, HierarchyFoldStateV2, HierarchyLayoutResult } from "./hierarchyTypes";
import { KatexLike } from "./tex";
import { activeTokens, tokensCss } from "./tokens";
import { WorkbenchApi, createWorkbench, type ReaderSubject } from "./workbench";
import { createUncuratedList } from "./uncurated";
import { createGraphNavigator } from "./navigator";
import { readGraphReaderLayout } from "../../graphReaderLayout";
import { buildNativeScene, type NativeSceneContext } from "./nativeScene";
import type { NativeLayoutSnapshot } from "./nativeTypes";
import { sampleGraphFrames } from "./performance";
import type { FlagClearReceipt } from "../../types";

declare function acquireVsCodeApi(): {
  postMessage(msg: unknown): void;
  getState(): unknown;
  setState(state: unknown): void;
};

const vscode = acquireVsCodeApi();

const LENSES: Array<{ id: Lens; label: string }> = [
  { id: "structure", label: "Structure" },
  { id: "review", label: "Review" },
  { id: "flags", label: "Flags" },
  { id: "targets", label: "Goals" },
  { id: "tags", label: "Tags" },
  { id: "drafts", label: "Uncurated" },
];

const style = document.createElement("style");
style.textContent = `
${tokensCss()}
html, body { height: 100%; }
body { margin: 0; padding: 0; overflow: hidden; }
#viewer { position: absolute; inset: 0; display: flex; flex-direction: column; }
#toolbar {
  display: flex; gap: 6px; align-items: center; padding: 8px 12px;
  font: 12px var(--vscode-font-family); color: var(--vscode-foreground);
  background: var(--vscode-editor-background);
  border-bottom: 1px solid var(--vscode-panel-border); flex: none; flex-wrap: wrap;
}
#toolbar select, #toolbar button, #toolbar input {
  box-sizing: border-box; font: inherit; color: var(--vscode-foreground);
  background: transparent; min-height: 28px;
  border: 1px solid transparent; border-radius: 5px; padding: 4px 8px;
}
#toolbar button { cursor: pointer; }
#toolbar button:hover:not(:disabled), #toolbar select:hover {
  background: var(--vscode-toolbar-hoverBackground, rgba(127,127,127,.1));
}
#toolbar select, #toolbar option {
  color: var(--vscode-dropdown-foreground, var(--vscode-foreground));
  background: var(--vscode-dropdown-background, var(--vscode-editor-background));
}
#toolbar button:disabled { cursor: default; opacity: .4; }
#toolbar :is(button,select,input):focus-visible {
  outline: 1px solid var(--vscode-focusBorder, var(--pin-hi)); outline-offset: -1px;
}
#toolbar button[aria-expanded="true"] { background: var(--vscode-list-hoverBackground, rgba(127,127,127,.1)); }
#toolbar #search {
  flex: 1 1 170px; min-width: 120px; max-width: 260px;
  color: var(--vscode-input-foreground); background: var(--vscode-input-background);
  border-color: var(--vscode-input-border, var(--vscode-panel-border));
}
#toolbar #lens { border-left-color: var(--vscode-panel-border); border-radius: 0 5px 5px 0; }
#toolbar #recompute-layout { color: var(--vscode-descriptionForeground); font-size: 11px; }
#route-count, #sel-count { color: var(--pin-hi); font-size: 11px; font-weight: 600; display: none; }
#status {
  margin-left: auto; color: var(--vscode-descriptionForeground); font-size: 11px;
  max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
#tagbar {
  display: none; gap: 6px; align-items: center;
  padding: 4px 10px; border-bottom: 1px solid var(--vscode-panel-border);
  font: 12px var(--vscode-font-family); color: var(--vscode-foreground); flex: none;
}
#tagbar.open { display: flex; }
#tagbar input { width: 160px; flex: none; }
#tag-chips {
  display: flex; gap: 6px; align-items: center; flex: 1; min-width: 0;
  overflow-x: auto; scrollbar-width: none; white-space: nowrap; padding: 2px 0;
}
#tag-chips::-webkit-scrollbar { display: none; }
.tag-chip { flex: none; }
.tag-chip {
  border: 1px solid var(--vscode-panel-border); border-radius: 999px;
  padding: 1px 9px; cursor: pointer; white-space: nowrap; font-size: 11.5px;
}
.tag-chip:hover { border-color: var(--pin-hi); }
.tag-chip.on { border-color: var(--pin-hi); color: var(--pin-hi); font-weight: 600; }
.tag-chip .count { opacity: 0.6; margin-left: 3px; }
#canvas-host { flex: 1; min-height: 0; position: relative; background: var(--canvas); }
#empty {
  position: absolute; inset: 0; display: flex; align-items: center; justify-content: center;
  color: var(--vscode-descriptionForeground); font: 13px var(--vscode-font-family);
}
`;
document.head.appendChild(style);

const root = document.createElement("div");
root.id = "viewer";
root.innerHTML = `
  <div id="toolbar">
    <input id="search" type="text" placeholder="Find in graph  /" aria-label="Find nodes, Stages, and Goals" spellcheck="false">
    <button id="outline" type="button">Outline</button>
    <select id="lens" aria-label="Graph emphasis" title="Choose what to emphasize — lenses restyle, nothing is hidden"></select>
    <button id="cone-dir" title="Highlight dependencies; click to show dependents instead">Dependencies</button>
    <button id="fit" title="Fit (0)">Fit</button>
    <button id="clear-selection" title="Clear selection and reference emphasis without closing the reader" disabled>Clear selection</button>
    <button id="recompute-layout" title="Arrange the graph afresh. Items may move." hidden>Recompute layout</button>
    <button id="retry-layout" title="Retry the native layout after an error" hidden>Retry layout</button>
    <span id="sel-count"></span>
    <span id="route-count"></span>
    <span id="status"></span>
    <section id="graph-navigation" hidden></section>
  </div>
  <div id="tagbar">
    <input id="tag-input" type="text" list="tag-options" placeholder="add tag filter…" spellcheck="false">
    <datalist id="tag-options"></datalist>
    <span id="tag-chips"></span>
  </div>
  <div id="canvas-host"><div id="empty">Waiting for graph…</div></div>
`;
document.body.appendChild(root);

const lensSelect = document.getElementById("lens") as HTMLSelectElement;
for (const lens of LENSES) {
  const option = document.createElement("option");
  option.value = lens.id;
  option.textContent = lens.label;
  lensSelect.appendChild(option);
}
const regionsOption = document.createElement("option");
regionsOption.value = "regions";
regionsOption.textContent = "Regions";

const host = document.getElementById("canvas-host")!;
const searchField = document.getElementById("search") as HTMLInputElement;
let renderer: GraphRenderer | null = null;
let workbench: WorkbenchApi | null = null;
let scene: Scene | null = null;
let layout: HierarchyLayoutResult | null = null;
let hierarchy: GraphHierarchyPayloadV1 | null = null;
const payloadNodes = new Map<string, GraphPayloadNode>();
let clusters: ClusterPayload[] = [];
let targets: TargetPayload[] = [];
let state: PolicyState = initialState();
let pendingFocus: string | null = null;
let pendingReference: string | null = null;
let readerSubject: ReaderSubject | null = null;
let readerDrafts: GraphPayloadNode[] = [];
let readerTargets: TargetPayload[] = [];
let counts = "";
let nativeMode = false;
let nativeSnapshot: NativeLayoutSnapshot | null = null;
let nativeContext: NativeSceneContext = { nodes: [], clusters: [], targets: [] };
let nativeSceneKey = "";
let nativeStatus = "";
let rejectedNativeSnapshot: NativeLayoutSnapshot | null = null;
let lastNativeError = "";
let nativeActionPending = false;
const nativeMeasurements = { installs: 0, conversionMs: 0, installationMs: 0 };
/** A scene is usable only after a complete init has built successfully. */
let initialized = false;
/** Last failed snapshot for which recovery was requested. Equal malformed
 * snapshots are suppressed; a later distinct snapshot gets one new chance. */
let lastRecoverySnapshotKey: string | null = null;

const uncurated = createUncuratedList(document.getElementById("toolbar")!, {
  open: (handle) => ensureWorkbench().showDraft(handle),
  revealChanged: syncClearSelection,
});
document.getElementById("toolbar")!.insertBefore(
  document.querySelector(".uncurated-list-root")!, lensSelect,
);

uncurated.update([], []);

const graphNavigation = createGraphNavigator(searchField,
  document.getElementById("outline") as HTMLButtonElement,
  document.getElementById("graph-navigation")!, {
    preview: (subject) => renderer?.setPreview(subject),
    open: openNavigationSubject,
    isCanvasTarget: (target) => renderer?.isCanvasTarget(target) ?? false,
  });

function refreshNavigation(): void {
  graphNavigation.update(scene, readerDrafts, readerTargets);
}

function readerInsets(): { right: number; bottom: number } {
  if (!workbench?.isOpen()) return { right: 0, bottom: 0 };
  const rect = workbench.element.getBoundingClientRect();
  return workbench.getDock() === "bottom"
    ? { right: 0, bottom: rect.height }
    : { right: rect.width, bottom: 0 };
}

function syncViewportInsets(): void {
  renderer?.setViewportInsets(readerInsets());
}

function openNavigationSubject(subject: ReaderSubject): void {
  graphNavigation.close();
  uncurated.close();
  switch (subject.kind) {
    case "node":
      dispatch({ type: "click-node", label: subject.id, shift: false, ctrl: false });
      break;
    case "stage": {
      const stage = scene?.hierarchy.stages.find((item) => item.id === subject.id);
      if (stage) ensureWorkbench().showStage(stage);
      break;
    }
    case "region": {
      const region = scene?.regions.find((item) => item.id === subject.id || item.targetId === subject.id);
      if (region) ensureWorkbench().showRegion(region);
      else ensureWorkbench().showTarget(subject.id);
      break;
    }
    case "draft": ensureWorkbench().showDraft(subject.id); break;
  }
  syncViewportInsets();
  renderer?.revealSubject(subject);
}

function updateDrafts(nodes: GraphPayloadNode[], goals: TargetPayload[]): void {
  readerDrafts = nodes.filter((node) => node.status === "prenode");
  readerTargets = goals;
  uncurated.update(nodes, goals);
  ensureWorkbench().applyDrafts(nodes, goals);
  refreshNavigation();
}

/** UI chrome choices that survive webview reloads (vscode state API). */
interface PersistedUi {
  minimapCollapsed?: boolean;
}

function ensureRenderer(): GraphRenderer {
  if (!renderer) {
    const persisted = (vscode.getState() ?? {}) as PersistedUi;
    renderer = createRenderer(host, activeTokens(document.body.className), {
      minimapCollapsed: persisted.minimapCollapsed,
      onMinimapToggle: (collapsed) => {
        const state = (vscode.getState() ?? {}) as PersistedUi;
        vscode.setState({ ...state, minimapCollapsed: collapsed });
      },
    });
    renderer.attachCamera();
    renderer.on(onAdapterEvent);
    renderer.setReaderSubject(readerSubject);
    syncViewportInsets();
  }
  return renderer;
}

function ensureWorkbench(): WorkbenchApi {
  if (!workbench) {
    const katex = (window as unknown as { katex?: KatexLike }).katex ?? null;
    workbench = createWorkbench(host, {
      fetchNode: (label) => vscode.postMessage({ type: "fetch-node", label }),
      fetchContext: (label) => vscode.postMessage({ type: "fetch-context", label }),
      saveText: (message) => vscode.postMessage(message),
      action: (action, label, flagToken) => {
        vscode.postMessage({ type: "action", action, label, ...(flagToken !== undefined ? { flag_token: flagToken } : {}) });
      },
      openInspector: (label) => vscode.postMessage({ type: "open-inspector", label }),
      openTarget: (targetId) => vscode.postMessage({ type: "open-target", targetId }),
      openProposal: (proposalId) => vscode.postMessage({ type: "open-proposal", proposalId }),
      navigate: (label) => {
        if (!scene?.nodes.has(label)) return;
        dispatch({ type: "click-node", label, shift: false, ctrl: false });
        renderer?.focus(label);
      },
      reveal: revealReference,
      activated: (subject) => dispatch({ type: "reader-activated", subject }),
      openLiterature: (reference) => vscode.postMessage({ type: "open-literature-reference", reference }),
      highlight: (label) => {
        if (state.wbHighlight !== label) dispatch({ type: "highlight-node", label });
      },
      layoutChanged: (layout) => vscode.postMessage({ type: "set-workbench-layout", layout }),
      geometryChanged: syncViewportInsets,
      copy: (text) => vscode.postMessage({ type: "copy", text }),
      subjectChanged: (subject) => {
        readerSubject = subject;
        renderer?.setReaderSubject(subject);
        syncViewportInsets();
      },
      captureCamera: () => renderer?.getCamera() ?? null,
      restoreCamera: (camera) => renderer?.restoreCamera(camera),
      closed: () => undefined,
    }, katex);
    syncViewportInsets();
  }
  return workbench;
}

/** Prose references point into the shared graph while the current passage,
 *  drawer mode, and scroll position remain where the reader left them. */
function revealReference(label: string): void {
  dismissLocator();
  const isNode = scene?.nodes.has(label);
  const stage = scene?.hierarchy.stages.find((item) =>
    item.prenodeLabel === label || item.presentationId === label);
  if (renderer && (isNode || stage?.prenodeLabel)) {
    syncViewportInsets();
    if (renderer.revealReference(isNode ? label : stage!.prenodeLabel!)) {
      syncClearSelection();
      return;
    }
  }
  // A reference to an unplaced prenode locates its list entry, without
  // replacing the passage or inventing canvas geometry.
  const draft = readerDrafts.find((node) => node.label === label || node.draft_handle === label);
  if (draft && uncurated.reveal(draft.draft_handle ?? draft.label)) {
    syncClearSelection();
    return;
  }
  pendingReference = label;
  syncClearSelection();
}

function dismissLocator(): void {
  pendingReference = null;
  renderer?.setReference(null);
  uncurated.close();
  syncClearSelection();
}

function syncClearSelection(): void {
  (document.getElementById("clear-selection") as HTMLButtonElement).disabled =
    state.selection.length === 0 && !state.compare && !pendingReference && !renderer?.hasReference() && !uncurated.hasReveal();
}

function flushPendingReference(): void {
  if (!pendingReference) return;
  const label = pendingReference;
  pendingReference = null;
  revealReference(label);
}

function setStatus(text: string): void {
  const el = document.getElementById("status");
  if (el) el.textContent = text;
}

function runEffects(effects: PolicyEffect[]): void {
  for (const effect of effects) {
    switch (effect.type) {
      case "focus-node":
        renderer?.focus(effect.label);
        break;
      case "fit":
        renderer?.fit();
        break;
      case "open-workbench":
        ensureWorkbench().showNode(effect.label);
        break;
      case "open-region": {
        const region = scene?.regions.find((r) => r.id === effect.id);
        if (region) ensureWorkbench().showRegion(region);
        break;
      }
      default:
        break;
    }
  }
}

function dispatch(event: PolicyEvent): void {
  switch (event.type) {
    case "click-node":
    case "double-click-node":
    case "box-select":
    case "select-group":
    case "reader-activated":
      dismissLocator();
      break;
    case "blank-click":
      if (!event.shift && !event.ctrl) dismissLocator();
      break;
    case "key":
      if (!state.replaying && ["Escape", "n", "f"].includes(event.key)) dismissLocator();
      break;
  }
  if (!scene) return;
  const result = transition(state, event, scene);
  state = result.state;
  render();
  runEffects(result.effects);
}

/** Distinct tags with counts, most-used first — the combobox + chip source. */
function tagCounts(): Array<[string, number]> {
  const counts = new Map<string, number>();
  if (scene) {
    for (const n of scene.nodes.values()) {
      for (const tag of n.tags) counts.set(tag, (counts.get(tag) ?? 0) + 1);
    }
  }
  return [...counts.entries()].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1));
}

function renderTagBar(): void {
  const bar = document.getElementById("tagbar")!;
  bar.classList.toggle("open", state.lens === "tags");
  if (state.lens !== "tags") return;
  const counts = tagCounts();
  const options = document.getElementById("tag-options")!;
  options.innerHTML = "";
  for (const [tag] of counts) {
    const option = document.createElement("option");
    option.value = tag;
    options.appendChild(option);
  }
  const chips = document.getElementById("tag-chips")!;
  chips.innerHTML = "";
  const selected = new Set(state.selectedTags);
  // selected chips first (whatever their rank), then everything by count —
  // the row pans horizontally under the wheel, no scrollbar
  const shown: string[] = [
    ...state.selectedTags,
    ...counts.map(([tag]) => tag).filter((tag) => !selected.has(tag)),
  ];
  const byTag = new Map(counts);
  for (const tag of shown) {
    const chip = document.createElement("span");
    chip.className = `tag-chip${selected.has(tag) ? " on" : ""}`;
    chip.innerHTML = `${tag.replace(/[&<>"']/g, "")}<span class="count">${byTag.get(tag) ?? 0}</span>`;
    chip.addEventListener("click", () => {
      const next = selected.has(tag)
        ? state.selectedTags.filter((t) => t !== tag)
        : [...state.selectedTags, tag];
      dispatch({ type: "set-tags", tags: next });
    });
    chips.appendChild(chip);
  }
}

function render(): void {
  if (!scene || !renderer) return;
  const view = computeView(scene, state);
  renderer.applyView(view);
  renderTagBar();
  // observable policy state for the dev harness and headless checks
  document.body.dataset.graphZoom = state.zoom.toFixed(3);
  document.body.dataset.graphBands = view.bands;
  document.body.dataset.graphLens = state.lens;
  const routeEl = document.getElementById("route-count")!;
  if (view.routeCount !== null) {
    routeEl.style.display = "inline";
    routeEl.textContent = `${view.routeCount} route${view.routeCount === 1 ? "" : "s"}`;
  } else {
    routeEl.style.display = "none";
  }
  syncClearSelection();
  // Group selections announce their size; a single pick stays quiet chrome.
  const selEl = document.getElementById("sel-count")!;
  if (state.selection.length > 1) {
    selEl.style.display = "inline";
    selEl.textContent = `${state.selection.length} selected`;
  } else {
    selEl.style.display = "none";
  }
  setStatus([view.statusline ?? counts, nativeStatus].filter(Boolean).join(" · "));
  const coneButton = document.getElementById("cone-dir")!;
  coneButton.textContent = state.coneDirection === "upstream" ? "Dependencies" : "Dependents";
  coneButton.title = state.coneDirection === "upstream"
    ? "Highlight dependencies; click to show dependents instead"
    : "Highlight dependents; click to show dependencies instead";
  if (lensSelect.value !== state.lens) lensSelect.value = state.lens;
}

function onAdapterEvent(event: AdapterEvent): void {
  graphNavigation.onGraphEvent(event);
  switch (event.kind) {
    case "hover-node":
      dispatch({ type: "hover-node", label: event.label });
      break;
    case "click-node":
      dispatch({ type: "click-node", label: event.label, shift: event.shift, ctrl: event.ctrl });
      break;
    case "box-select":
      dispatch({ type: "box-select", labels: event.labels });
      break;
    case "double-click-node":
      dispatch({ type: "double-click-node", label: event.label });
      break;
    case "blank-click":
      dispatch({ type: "blank-click", shift: event.shift, ctrl: event.ctrl });
      break;
    case "click-region":
      dispatch({ type: "click-region", id: event.id });
      break;
    case "hover-region":
      if (state.hoveredRegion !== event.id) dispatch({ type: "hover-region", id: event.id });
      break;
    case "click-hierarchy":
      if (event.surface === "goal" && scene?.regions.some((region) => region.kind === "target" && region.id === event.id)) {
        dispatch({ type: "click-region", id: event.id });
      } else if (event.surface === "stage") {
        const stage = scene?.hierarchy.stages.find((candidate) => candidate.id === event.id);
        if (stage) ensureWorkbench().showStage(stage);
      }
      break;
    case "hover-hierarchy":
      if (event.surface === "goal" && scene?.regions.some((region) => region.kind === "target" && region.id === event.id)) {
        if (state.hoveredRegion !== event.id) dispatch({ type: "hover-region", id: event.id });
      } else if (state.hoveredRegion !== null) {
        dispatch({ type: "hover-region", id: null });
      }
      break;
    case "zoom-settled":
      dispatch({ type: "set-zoom", zoom: event.zoom });
      break;
    default:
      break;
  }
}

function updateShellCounts(): void {
  if (!scene) return;
  counts = `${scene.nodes.size} nodes · ${scene.edges.length} edges`;
}

/** The coordinator publishes topology and geometry as one immutable generation.
 * Current /graph context supplies only the separate workbench/draft metadata. */
function reportNativeError(error: unknown): void {
  const message = error instanceof Error ? error.message : String(error);
  nativeStatus = `viewer error: ${message}`;
  setStatus(nativeStatus);
  if (lastNativeError !== message) vscode.postMessage({ type: "viewer-error", message });
  lastNativeError = message;
}

function applyNativeLayout(value: unknown): void {
  nativeMode = true;
  if (!value || typeof value !== "object" || typeof (value as NativeLayoutSnapshot).status !== "string"
      || typeof (value as NativeLayoutSnapshot).updating !== "boolean") {
    reportNativeError(new Error("Invalid native layout status payload"));
    return;
  }
  const snapshot = value as NativeLayoutSnapshot;
  nativeSnapshot = snapshot;
  const recompute = document.getElementById("recompute-layout") as HTMLButtonElement;
  recompute.hidden = !scene;
  recompute.disabled = nativeActionPending || snapshot.updating;
  const retry = document.getElementById("retry-layout") as HTMLButtonElement;
  retry.hidden = snapshot.status !== "error" && snapshot.status !== "unavailable";
  retry.disabled = nativeActionPending || snapshot.updating;
  nativeStatus = snapshot.error ? `layout: ${snapshot.error}`
    : snapshot.status === "unavailable" ? "Layout engine unavailable"
    : snapshot.updating ? "Updating layout…"
    : snapshot.status === "superseded" ? "Reconnecting to layout service…" : "";
  document.body.dataset.layoutStatus = snapshot.status;
  if (!snapshot.scene || !snapshot.geometry) {
    const empty = document.getElementById("empty");
    if (empty) empty.textContent = nativeStatus || "Waiting for layout…";
    if (scene) render(); else setStatus(nativeStatus);
    return;
  }
  installNativeScene();
}

function installNativeScene(): void {
  const snapshot = nativeSnapshot;
  if (!snapshot?.scene || !snapshot.geometry || rejectedNativeSnapshot === snapshot) return;
  // Status notifications and lease renewals carry the same immutable geometry.
  // Compare the small source metadata, not every wire coordinate, on that path.
  try {
    const key = JSON.stringify([snapshot.generation, snapshot.fingerprint, snapshot.scene, nativeContext]);
    if (key === nativeSceneKey) { render(); return; }
    const start = performance.now();
    const next = buildNativeScene(snapshot, nativeContext, scene?.nativeOrigin);
    const converted = performance.now();
    const first = scene === null;
    const firstPopulated = next.nodes.size > 0 && (!scene || scene.nodes.size === 0);
    const r = ensureRenderer();
    // Geometry is installed synchronously by the adapter, including paths and
    // hit surfaces. Never animate nodes independently of their routed wires.
    if (first) r.setScene(next);
    else void r.applyDelta(next, { added: [], changed: [], removed: [] }).catch(reportNativeError);
    nativeMeasurements.conversionMs = converted - start;
    nativeMeasurements.installationMs = performance.now() - converted;
    nativeMeasurements.installs++;
    const labelsById = new Map([...next.nodes.values()].map((node) => [node.id ?? node.label, node.label]));
    const retained = (label: string | null): string | null => {
      if (label === null) return null;
      const old = scene?.nodes.get(label);
      return labelsById.get(old?.id ?? label) ?? null;
    };
    state = { ...state, selection: state.selection.map(retained).filter((label): label is string => label !== null),
      hovered: retained(state.hovered), compare: retained(state.compare), wbHighlight: retained(state.wbHighlight) };
    scene = next;
    layout = null;
    nativeSceneKey = key;
    rejectedNativeSnapshot = null;
    lastNativeError = "";
    initialized = true;
    document.body.dataset.layoutGeneration = snapshot.generation ?? "";
    document.body.dataset.layoutInstalls = String(nativeMeasurements.installs);
    document.getElementById("empty")?.remove();
    updateShellCounts();
    ensureWorkbench().applyScene(scene, deriveSets(scene));
    refreshNavigation();
    if (first || firstPopulated) r.fit();
    render();
    if (pendingFocus && scene.nodes.has(pendingFocus)) {
      r.focus(pendingFocus);
      pendingFocus = null;
    }
    flushPendingReference();
    (document.getElementById("recompute-layout") as HTMLButtonElement).hidden = !scene;
  } catch (error) {
    rejectedNativeSnapshot = snapshot;
    reportNativeError(error);
    // Retain the last complete scene. A malformed publication must not create
    // an automatic retry/solve loop or fall back to the browser's old layout.
  }
}

function hierarchyPayload(value: unknown): GraphHierarchyPayloadV1 {
  if (!value || typeof value !== "object") {
    throw new Error("Graph viewer requires a hierarchy payload; the host response was missing hierarchy");
  }
  const candidate = value as Partial<GraphHierarchyPayloadV1>;
  if (typeof candidate.identity !== "string") {
    throw new Error("Graph viewer requires a valid hierarchy payload with a string identity");
  }
  return value as GraphHierarchyPayloadV1;
}

function hasHierarchyPayload(value: unknown): boolean {
  return Boolean(value && typeof value === "object" && "hierarchy" in value);
}

function snapshotFingerprint(value: unknown): string {
  if (value === undefined) return "undefined";
  if (value === null || typeof value !== "object") return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map(snapshotFingerprint).join(",")}]`;
  const record = value as Record<string, unknown>;
  return `{${Object.keys(record).sort().map((key) => `${JSON.stringify(key)}:${snapshotFingerprint(record[key])}`).join(",")}}`;
}

function initRecoveryKey(payload: unknown): string {
  if (!payload || typeof payload !== "object") return `init:${snapshotFingerprint(payload)}`;
  const value = payload as Record<string, unknown>;
  // Fold state can legitimately change between retries; it is not part of
  // the graph snapshot that failed validation/build.
  return `init:${snapshotFingerprint({
    nodes: value.nodes,
    clusters: value.clusters,
    targets: value.targets,
    hierarchy: value.hierarchy,
  })}`;
}

function deltaRecoveryKey(
  added: unknown,
  changed: unknown,
  removed: unknown,
  replacementHierarchy: unknown,
  replacementTargets: unknown,
): string {
  return `delta:${snapshotFingerprint({ added, changed, removed, hierarchy: replacementHierarchy, targets: replacementTargets })}`;
}

function requestFullInit(snapshotKey: string): void {
  if (lastRecoverySnapshotKey === snapshotKey) return;
  lastRecoverySnapshotKey = snapshotKey;
  vscode.postMessage({ type: "request-full-init" });
}

/** Daemon order: label-sorted nodes (keeps rebuilds ≡ fresh fetches). */
function payloadFor(
  nodes: ReadonlyMap<string, GraphPayloadNode>,
  nextHierarchy: GraphHierarchyPayloadV1 | null,
  priorState: HierarchyFoldStateV2 | null | undefined,
  includePriorState: boolean,
  nextTargets: TargetPayload[] = targets,
): InitPayload {
  if (!nextHierarchy) {
    throw new Error("Graph viewer cannot build a scene without a hierarchy payload");
  }
  const payload: InitPayload = {
    nodes: [...nodes.values()].sort((a, b) => (a.label < b.label ? -1 : 1)),
    clusters,
    targets: nextTargets,
    hierarchy: nextHierarchy,
  };
  if (includePriorState) payload.foldState = priorState;
  return payload;
}

/**
 * The fold state belongs only on a payload passed to buildScene.  Reassembly
 * must not accidentally make a previous state authoritative again.
 */
function currentPayload(priorState?: HierarchyFoldStateV2 | null): InitPayload {
  return payloadFor(payloadNodes, hierarchy, priorState, arguments.length > 0);
}

function commitNodes(nextNodes: ReadonlyMap<string, GraphPayloadNode>): void {
  payloadNodes.clear();
  for (const [label, node] of nextNodes) payloadNodes.set(label, node);
}

function stable(node: GraphPayloadNode | undefined): boolean {
  return node !== undefined && node.status !== "prenode";
}

function placementFingerprint(node: GraphPayloadNode | undefined): string {
  return JSON.stringify({
    createdAt: node?.created_at ?? "",
    dependencies: [...(node?.dependencies ?? [])].sort(),
    literature: (node?.paper_references?.length ?? 0) > 0,
    targetId: node?.target_id ?? null,
  });
}

function hierarchyStructureFingerprint(value: GraphHierarchyPayloadV1): string {
  return JSON.stringify({
    stages: value.stages.map((stage) => ({
      handle: stage.handle,
      targetId: stage.target_id,
      products: stage.products.map((product) => [product.label, product.sort_order]),
    })).sort((a, b) => a.handle < b.handle ? -1 : a.handle > b.handle ? 1 : 0),
    homes: value.node_homes.map((home) => ({
      label: home.label,
      targetId: home.target_id,
      originStage: home.origin_stage_handle,
    })).sort((a, b) => a.label < b.label ? -1 : a.label > b.label ? 1 : 0),
  });
}

function persistNeeded(result: HierarchyLayoutResult, inputState: unknown): boolean {
  // V1, malformed, or absent state is intentionally cold-replayed by
  // buildScene.  A valid state can also gain batches while the webview was
  // closed, which must be written back after that bounded replay.
  return (
    !inputState ||
    typeof inputState !== "object" ||
    (inputState as { version?: unknown }).version !== 2 ||
    (inputState as { sourceHierarchyIdentity?: unknown }).sourceHierarchyIdentity !== result.state.sourceHierarchyIdentity ||
    result.diagnostics.coldReplay ||
    result.diagnostics.insertedBatchCount > 0
  );
}

let lastBuildMs = 0;

/**
 * A stored address space that no longer fits its own geometry is replaced by a
 * cold consolidation. Say so once; the next render restores the ordinary
 * status line. The status note is what the user needs; the host additionally
 * gets the assertion that forced the rebuild, on the channel every other
 * viewer failure already rides. The initial build and the incremental rebuild
 * both report here, each after its own render so the note is the line left
 * standing.
 */
function reportLayoutBackstop(result: HierarchyLayoutResult): void {
  if (!result.diagnostics.reorganizedFromWarmFailure) return;
  setStatus("layout was reorganized");
  const warmFailure = result.diagnostics.warmFailureMessage;
  if (!warmFailure) return;
  vscode.postMessage({
    type: "viewer-error",
    message: `layout reorganized after warm replay failed: ${warmFailure}`,
  });
}

function applyInit(payload: InitPayload): void {
  try {
    const nextHierarchy = hierarchyPayload((payload as unknown as { hierarchy?: unknown }).hierarchy);
    const nextNodes = new Map<string, GraphPayloadNode>();
    for (const n of payload.nodes) nextNodes.set(n.label, n);
    const nextClusters = payload.clusters ?? [];
    const nextTargets = payload.targets ?? [];
    const t0 = performance.now();
    const built = buildScene({
      ...payload,
      clusters: nextClusters,
      targets: nextTargets,
      hierarchy: nextHierarchy,
    });
    lastBuildMs = performance.now() - t0;
    scene = built.scene;
    layout = built.layout;
    hierarchy = nextHierarchy;
    clusters = nextClusters;
    targets = nextTargets;
    commitNodes(nextNodes);
    updateDrafts([...nextNodes.values()], targets);
    initialized = true;
    lastRecoverySnapshotKey = null;
    const r = ensureRenderer();
    r.setScene(scene);
    document.getElementById("empty")?.remove();
    r.fit();
    updateShellCounts();
    ensureWorkbench().applyScene(scene, deriveSets(scene));
    render();
    (document.getElementById("recompute-layout") as HTMLButtonElement).hidden = !scene;
    if (pendingFocus) {
      r.focus(pendingFocus);
      pendingFocus = null;
    }
    flushPendingReference();
    // Persist the normalized V2 state after a cold replay or a replay that
    // incorporated batches emitted while this panel was closed.
    if (persistNeeded(built.layout, payload.foldState)) schedulePersistFold();
    reportLayoutBackstop(built.layout);
  } catch (error) {
    initialized = false;
    const message = error instanceof Error ? error.message : String(error);
    setStatus(`viewer error: ${message}`);
    vscode.postMessage({ type: "viewer-error", message });
    requestFullInit(initRecoveryKey(payload));
  }
}

function applyGraphDelta(
  added: GraphPayloadNode[],
  changed: GraphPayloadNode[],
  removed: string[],
  replacementHierarchy?: GraphHierarchyPayloadV1,
  replacementTargets?: TargetPayload[],
): void {
  if (!initialized || !layout || !scene || !hierarchy) {
    requestFullInit(deltaRecoveryKey(added, changed, removed, replacementHierarchy, replacementTargets));
    return;
  }
  const recoveryKey = deltaRecoveryKey(added, changed, removed, replacementHierarchy, replacementTargets);
  try {
    const beforeNodes = new Map(payloadNodes);
    const nextNodes = new Map(payloadNodes);
    for (const n of added) nextNodes.set(n.label, n);
    for (const n of changed) nextNodes.set(n.label, n);
    for (const label of removed) nextNodes.delete(label);
    const nextHierarchy = replacementHierarchy ?? hierarchy;
    const nextTargets = replacementTargets ?? targets;

    const allLabels = new Set([...beforeNodes.keys(), ...nextNodes.keys()]);
    let requiresBuild = replacementHierarchy !== undefined &&
      hierarchyStructureFingerprint(replacementHierarchy) !== hierarchyStructureFingerprint(hierarchy);
    for (const label of allLabels) {
      const before = beforeNodes.get(label);
      const after = nextNodes.get(label);
      if (stable(before) !== stable(after)) {
        requiresBuild = true;
        continue;
      }
      if (stable(before) && stable(after) && placementFingerprint(before) !== placementFingerprint(after)) {
        requiresBuild = true;
      }
    }

    // Apply the node and hierarchy snapshots together.  Metadata-only deltas
    // retain the existing layout authority; structural deltas rebuild through
    // the scene boundary with the prior V2 state as its bounded replay input.
    const nextPayload = requiresBuild
      ? payloadFor(nextNodes, nextHierarchy, layout.state, true, nextTargets)
      : payloadFor(nextNodes, nextHierarchy, undefined, false, nextTargets);
    const nextBuilt = requiresBuild ? buildScene(nextPayload) : null;
    const nextScene = nextBuilt ? nextBuilt.scene : assembleScene(nextPayload, layout);
    if (nextBuilt) layout = nextBuilt.layout;
    scene = nextScene;
    hierarchy = nextHierarchy;
    targets = nextTargets;
    commitNodes(nextNodes);
    updateDrafts([...nextNodes.values()], targets);
    updateShellCounts();
    ensureWorkbench().applyScene(scene, deriveSets(scene));
    if (requiresBuild) schedulePersistFold();
    const stableAdded = [...nextNodes.keys()].filter((label) => stable(nextNodes.get(label)) && !stable(beforeNodes.get(label)));
    const stableRemoved = [...beforeNodes.keys()].filter((label) => stable(beforeNodes.get(label)) && !stable(nextNodes.get(label)));
    void ensureRenderer()
      .applyDelta(scene, {
        added: stableAdded,
        changed: changed.filter((n) => n.status !== "prenode").map((n) => n.label),
        removed: stableRemoved,
      })
      .then(() => {
        render();
        flushPendingReference();
        // The build this delta performed, not whatever `layout` holds by the
        // time the transition settles — an init landing in between reassigns it.
        if (nextBuilt) reportLayoutBackstop(nextBuilt.layout);
      });
  } catch (error) {
    initialized = false;
    const message = error instanceof Error ? error.message : String(error);
    setStatus(`viewer error: ${message}`);
    vscode.postMessage({ type: "viewer-error", message });
    requestFullInit(recoveryKey);
  }
}

function applyRegionsUpdate(): void {
  if (nativeMode) {
    nativeContext = { ...nativeContext, clusters, targets };
    updateDrafts(nativeContext.nodes, nativeContext.targets);
    installNativeScene();
    return;
  }
  updateDrafts([...payloadNodes.values()], targets);
  if (!layout || !scene) return;
  scene = assembleScene(currentPayload(), layout);
  ensureRenderer().setScene(scene);
  ensureWorkbench().applyScene(scene, deriveSets(scene));
  refreshNavigation();
  render();
  flushPendingReference();
}

let persistTimer: ReturnType<typeof setTimeout> | undefined;
function schedulePersistFold(): void {
  clearTimeout(persistTimer);
  persistTimer = setTimeout(() => {
    if (layout) vscode.postMessage({ type: "persist-fold", foldState: layout.state });
  }, 1500);
}

/**
 * The native path asks the coordinator for a fresh solve. The legacy harness
 * keeps its existing cold replay and persistence behavior.
 */
function recomputeLayout(): void {
  if (nativeMode) {
    nativeActionPending = true;
    (document.getElementById("recompute-layout") as HTMLButtonElement).disabled = true;
    (document.getElementById("retry-layout") as HTMLButtonElement).disabled = true;
    nativeStatus = "Requesting fresh layout…";
    if (scene) render(); else setStatus(nativeStatus);
    vscode.postMessage({ type: "recompute-layout" });
    return;
  }
  if (!layout || !scene) return;
  try {
    // Recomputing is the sole legacy harness action that intentionally discards the prior
    // spatial memory and asks buildScene for a cold global replay.
    const built = buildScene(currentPayload(null));
    layout = built.layout;
    scene = built.scene;
    updateShellCounts();
    ensureWorkbench().applyScene(scene, deriveSets(scene));
    refreshNavigation();
    void ensureRenderer()
      .morph(scene)
      .then(() => { render(); flushPendingReference(); });
    schedulePersistFold();
    vscode.postMessage({
      type: "save-positions",
      positions: [...scene.nodes.values()].map((n) => ({ label: n.label, x: n.x, y: n.y })),
    });
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    setStatus(`viewer error: ${message}`);
    vscode.postMessage({ type: "viewer-error", message });
  }
}

function retryNativeLayout(): void {
  if (!nativeMode) return;
  nativeActionPending = true;
  (document.getElementById("recompute-layout") as HTMLButtonElement).disabled = true;
  (document.getElementById("retry-layout") as HTMLButtonElement).disabled = true;
  nativeStatus = "Retrying layout…";
  if (scene) render(); else setStatus(nativeStatus);
  vscode.postMessage({ type: "retry-layout" });
}

window.addEventListener("message", (event) => {
  const message = event.data as { type?: string } & Record<string, unknown>;
  if (workbench?.applyFieldMessage(message)) return;
  switch (message?.type) {
    case "native-layout":
      applyNativeLayout(message.layout);
      break;
    case "native-layout-action-finished": {
      nativeActionPending = false;
      const updating = nativeSnapshot?.updating ?? false;
      (document.getElementById("recompute-layout") as HTMLButtonElement).disabled = updating;
      (document.getElementById("retry-layout") as HTMLButtonElement).disabled = updating;
      if (typeof message.error === "string" && message.error) {
        nativeStatus = `layout: ${message.error}`;
        setStatus(nativeStatus);
      }
      break;
    }
    case "graph-context":
      if (!Array.isArray(message.nodes) || !Array.isArray(message.clusters) || !Array.isArray(message.targets)
          || message.nodes.some((node) => !node || typeof node !== "object")) {
        reportNativeError(new Error("Invalid native graph context payload"));
        break;
      }
      if (message.cartographyEnabled === true) {
        if (!regionsOption.parentElement) lensSelect.appendChild(regionsOption);
      } else {
        if (state.lens === "regions") dispatch({ type: "set-lens", lens: "structure" });
        regionsOption.remove();
      }
      ensureWorkbench().setLiterature(Array.isArray(message.literatureKeys)
        ? message.literatureKeys.filter((key): key is string => typeof key === "string") : []);
      nativeContext = { nodes: ((message.nodes ?? []) as GraphPayloadNode[]).filter((node) => node.status === "prenode"),
        clusters: (message.clusters ?? []) as ClusterPayload[], targets: (message.targets ?? []) as TargetPayload[] };
      clusters = nativeContext.clusters;
      targets = nativeContext.targets;
      updateDrafts(nativeContext.nodes, nativeContext.targets);
      if (nativeMode) installNativeScene();
      flushPendingReference();
      // A graph refresh can include edits to the open passage. Fetch the full
      // source; the workbench retains any unsaved editor instead of replacing it.
      workbench?.refreshFromGraphContext(message.nodes as GraphPayloadNode[]);
      break;
    case "init":
      if (nativeMode) break;
      applyInit(message as unknown as InitPayload);
      break;
    case "graph-delta":
      if (nativeMode) break;
      try {
        applyGraphDelta(
          (message.added ?? []) as GraphPayloadNode[],
          (message.changed ?? []) as GraphPayloadNode[],
          (message.removed ?? []) as string[],
          Object.prototype.hasOwnProperty.call(message, "hierarchy")
            ? hierarchyPayload(message.hierarchy)
            : undefined,
          Array.isArray(message.targets) ? message.targets as TargetPayload[] : undefined,
        );
      } catch (error) {
        const detail = error instanceof Error ? error.message : String(error);
        setStatus(`viewer error: ${detail}`);
        vscode.postMessage({ type: "viewer-error", message: detail });
        initialized = false;
        requestFullInit(deltaRecoveryKey(
          message.added,
          message.changed,
          message.removed,
          message.hierarchy,
          message.targets,
        ));
      }
      break;
    case "clusters":
      clusters = (message.clusters ?? []) as ClusterPayload[];
      applyRegionsUpdate();
      break;
    case "targets":
      targets = (message.targets ?? []) as TargetPayload[];
      applyRegionsUpdate();
      break;
    case "focus":
      if (typeof message.label === "string") {
        if (renderer && scene?.nodes.has(message.label)) renderer.focus(message.label);
        else pendingFocus = message.label;
      }
      break;
    case "highlight":
      // The Node Inspector showing its node: select it and glide to it, and
      // open nothing, so the reader stays as it is. A selection that already
      // holds the node is left as the user built it.
      if (Array.isArray(message.labels) && message.labels.length > 0 && scene) {
        const label = String(message.labels[0]);
        if (scene.nodes.has(label)) {
          if (!state.selection.includes(label)) {
            dispatch({ type: "select-group", labels: [label], shift: false, ctrl: false });
          }
          renderer?.focus(label);
        }
      }
      break;
    case "reveal-reference":
      if (typeof message.label === "string") revealReference(message.label);
      break;
    case "hover-highlight": {
      // Inspector link hover: the same single-node ring as workbench links.
      const label = typeof message.label === "string" ? message.label : null;
      if (scene && state.wbHighlight !== label) {
        dispatch({ type: "highlight-node", label });
      }
      break;
    }
    case "workbench-layout": {
      const layout = readGraphReaderLayout(message.layout);
      if (layout) ensureWorkbench().setLayout(layout);
      break;
    }
    case "statusline":
      if (typeof message.message === "string" || message.message === null) {
        dispatch({ type: "set-statusline", message: message.message as string | null });
      }
      break;
    case "node-detail":
      workbench?.applyDetail(
        String(message.label),
        (message.detail ?? {}) as never,
        message.blame,
      );
      break;
    case "node-context":
      workbench?.applyContext(String(message.label), (message.context ?? {}) as never);
      break;
    case "action-ack": {
      const action = String(message.action);
      const label = String(message.label);
      const ok = Boolean(message.ok);
      workbench?.actionAck(action, label, ok, message.error as string | undefined);
      const clear = message.clear as FlagClearReceipt | undefined;
      if (action === "clear-flag" && ok && clear) {
        dispatch({ type: "set-statusline", message: flagClearMessage(label, clear) });
      } else if (!ok && workbench?.currentLabel() !== label) {
        dispatch({ type: "set-statusline", message: `${label}: ${message.error || "action failed"}` });
      }
      break;
    }
    default:
      break;
  }
});

// --- toolbar wiring ---
lensSelect.addEventListener("change", () => dispatch({ type: "set-lens", lens: lensSelect.value as Lens }));
const tagInput = document.getElementById("tag-input") as HTMLInputElement;
tagInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    const tag = tagInput.value.trim();
    if (tag && scene && !state.selectedTags.includes(tag)) {
      dispatch({ type: "set-tags", tags: [...state.selectedTags, tag] });
    }
    tagInput.value = "";
  }
  e.stopPropagation();
});
document.getElementById("tag-chips")!.addEventListener(
  "wheel",
  (e) => {
    const chips = e.currentTarget as HTMLElement;
    if (chips.scrollWidth > chips.clientWidth) {
      e.preventDefault();
      chips.scrollLeft += e.deltaY + e.deltaX;
    }
  },
  { passive: false },
);
tagInput.addEventListener("change", () => {
  // datalist picks land as a change event
  const tag = tagInput.value.trim();
  if (tag && !state.selectedTags.includes(tag)) {
    dispatch({ type: "set-tags", tags: [...state.selectedTags, tag] });
    tagInput.value = "";
  }
});
document.getElementById("cone-dir")!.addEventListener("click", () => dispatch({ type: "toggle-cone-direction" }));
document.getElementById("clear-selection")!.addEventListener("click", () => dispatch({ type: "blank-click" }));
document.getElementById("fit")!.addEventListener("click", () => renderer?.fit());
document.getElementById("recompute-layout")!.addEventListener("click", () => recomputeLayout());
document.getElementById("retry-layout")!.addEventListener("click", () => retryNativeLayout());

document.addEventListener("keydown", (e) => {
  if (e.defaultPrevented) return;
  // Find owns Escape while open. Once closed, its retained input focus must
  // not trap the graph's comparison/selection Escape sequence.
  if (e.target === searchField && e.key === "Escape") {
    e.preventDefault();
    if (graphNavigation.isOpen()) graphNavigation.close();
    else dispatch({ type: "key", key: "Escape" });
    return;
  }
  if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) return;
  if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "c") {
    // copy the selected node labels — unless the user is copying drawer prose
    if (state.selection.length === 0 || window.getSelection()?.toString()) return;
    e.preventDefault();
    const labels = [...state.selection];
    vscode.postMessage({ type: "copy-selection", text: labels.join("\n") });
    dispatch({
      type: "set-statusline",
      message: `copied ${labels.length} node label${labels.length === 1 ? "" : "s"}`,
    });
    return;
  }
  if (e.key === "/") {
    e.preventDefault();
    graphNavigation.focusFind();
  } else if (e.key === "Escape" && graphNavigation.isOpen()) {
    e.preventDefault();
    graphNavigation.close();
  } else if (["n", "f", "0", "Escape"].includes(e.key)) {
    dispatch({ type: "key", key: e.key });
  }
});

// VS Code swaps the body theme class in place; restyle without a reload
new MutationObserver(() => {
  renderer?.setTheme(activeTokens(document.body.className));
}).observe(document.body, { attributes: true, attributeFilter: ["class"] });

vscode.postMessage({ type: "ready" });

// Read-only diagnostics in the real VS Code webview as well as the harness.
// Frame sampling runs only when explicitly requested from developer tools.
Object.defineProperty(window, "__OPENPHYSICS_GRAPH_DIAGNOSTICS__", { value: {
  inspect: () => ({ ...nativeMeasurements, interaction: renderer?.interactionMarks(),
    viewportContext: renderer?.viewportContextLabels(), nodeLabels: renderer?.nodeLabels(), camera: renderer?.getCamera(), selection: [...state.selection],
    reader: { open: workbench?.isOpen() ?? false, layout: workbench?.getLayout(),
      dock: workbench?.getDock(), insets: readerInsets() },
    installedGeneration: document.body.dataset.layoutGeneration ?? null,
    receivedGeneration: nativeSnapshot?.generation ?? null,
    status: nativeSnapshot?.status ?? "waiting", updating: nativeSnapshot?.updating ?? false,
    nodes: scene?.nodes.size ?? 0, edges: scene?.edges.length ?? 0,
    routePoints: scene?.edges.reduce((sum, edge) => sum + (edge.points?.length ?? 0), 0) ?? 0,
    stages: scene?.hierarchy.stages.length ?? 0, goals: scene?.hierarchy.goals.length ?? 0,
    bounds: scene ? { ...scene.bounds } : null,
    backendTimingsMs: { ...nativeSnapshot?.timings_ms }, backendCounters: { ...nativeSnapshot?.counters },
    viewport: { width: innerWidth, height: innerHeight, devicePixelRatio }, hidden: document.hidden }),
  sampleFrames: sampleGraphFrames,
} });

// dev harness boots synchronously so headless screenshots catch a painted frame
interface HarnessGlobals {
  __GRAPH_NATIVE__?: NativeLayoutSnapshot;
  __GRAPH_NATIVE_CONTEXT__?: NativeSceneContext;
  __GRAPH_NATIVE_PROBE__?: {
    inspect(): unknown;
    camera(x: number, y: number, zoom: number): void;
    select(label: string): void;
  };
  __GRAPH_INIT__?: InitPayload;
  __GRAPH_HULLS__?: HullMode;
  __GRAPH_VIEW__?: { x: number; y: number; zoom: number };
  __GRAPH_PIN__?: string;
  __GRAPH_LENS__?: Lens;
  __GRAPH_WB__?: string;
  __GRAPH_WBR__?: string;
  __GRAPH_WBHOVER__?: string;
  __GRAPH_SPIKE__?: boolean;
  __GRAPH_PERF__?: boolean;
}
const harness = window as unknown as HarnessGlobals;
if (harness.__GRAPH_NATIVE__) {
  nativeContext = harness.__GRAPH_NATIVE_CONTEXT__ ?? nativeContext;
  applyNativeLayout(harness.__GRAPH_NATIVE__);
  updateDrafts(nativeContext.nodes, nativeContext.targets);
  // Opt-in developer harness only: use the product controller and renderer,
  // with readback of what was installed rather than a separate mock viewer.
  harness.__GRAPH_NATIVE_PROBE__ = {
    inspect: () => ({ ...nativeMeasurements, generation: document.body.dataset.layoutGeneration ?? null,
      selection: state.selection, bounds: scene?.bounds, nodes: [...(scene?.nodes.values() ?? [])],
      edges: scene?.edges, stages: scene?.hierarchy.stages, goals: scene?.hierarchy.goals }),
    camera: (x, y, zoom) => renderer?.setCamera({ x, y }, zoom),
    select: (label) => dispatch({ type: "click-node", label, shift: false, ctrl: false }),
  };
}
const harnessInit = harness.__GRAPH_INIT__;
if (harnessInit && !hasHierarchyPayload(harnessInit)) {
  const message = "Graph viewer harness requires hierarchy; refusing to infer legacy layout input";
  setStatus(`viewer error: ${message}`);
  vscode.postMessage({ type: "viewer-error", message });
}
if (!nativeMode && harnessInit && hasHierarchyPayload(harnessInit)) {
  applyInit(harnessInit);
  const r = ensureRenderer();
  if (harness.__GRAPH_HULLS__) {
    r.setHullMode(harness.__GRAPH_HULLS__);
  }
  if (harness.__GRAPH_LENS__) {
    dispatch({ type: "set-lens", lens: harness.__GRAPH_LENS__ });
  }
  if (harness.__GRAPH_PIN__) {
    dispatch({ type: "click-node", label: harness.__GRAPH_PIN__, shift: false, ctrl: false });
  }
  if (harness.__GRAPH_WB__) {
    dispatch({ type: "double-click-node", label: harness.__GRAPH_WB__ });
  }
  if (harness.__GRAPH_WBR__) {
    dispatch({ type: "click-region", id: harness.__GRAPH_WBR__ });
  }
  if (harness.__GRAPH_WBHOVER__) {
    // synthetic pointer rest on a workbench link (mouseenter doesn't bubble,
    // so dispatch straight onto the element)
    document
      .querySelector<HTMLElement>(`[data-nav="${harness.__GRAPH_WBHOVER__}"]`)
      ?.dispatchEvent(new MouseEvent("mouseenter"));
  }
  if (harness.__GRAPH_VIEW__) {
    const v = harness.__GRAPH_VIEW__;
    r.setCamera({ x: v.x, y: v.y }, v.zoom);
  }
  if (harness.__GRAPH_PERF__) {
    // perf drill: fold+solve build cost, lens-switch latency (a full policy
    // recompute + batch restyle), and one 30-node promotion delta
    setTimeout(() => {
      const lensStart = performance.now();
      const lenses: Lens[] = ["review", "flags", "regions", "targets", "tags", "drafts", "structure"];
      for (const lens of lenses) dispatch({ type: "set-lens", lens });
      const lensAvg = (performance.now() - lensStart) / lenses.length;
      const provisional = [...payloadNodes.values()]
        .filter((n) => n.status === "provisional")
        .slice(0, 30);
      const deltaStart = performance.now();
      applyGraphDelta(
        [],
        provisional.map((n) => ({ ...n, status: "verified" })),
        [],
      );
      const deltaMs = performance.now() - deltaStart;
      counts = `perf: build ${lastBuildMs.toFixed(0)}ms · lens avg ${lensAvg.toFixed(1)}ms · delta(30) ${deltaMs.toFixed(0)}ms · ${scene?.nodes.size} nodes`;
      setStatus(counts);
    }, 700);
  }
  if (harness.__GRAPH_SPIKE__) {
    // camera-economics spike: a 3s wheel storm through the chase loop,
    // frame costs land in the statusline for the screenshot to capture
    let tick = 0;
    const target = host.lastElementChild;
    const rect = host.getBoundingClientRect();
    setTimeout(() => {
      const interval = setInterval(() => {
        tick += 1;
        const delta = tick % 40 < 20 ? -120 : 120;
        target?.dispatchEvent(
          new WheelEvent("wheel", {
            deltaY: delta,
            clientX: rect.left + rect.width / 2 + Math.sin(tick / 5) * 200,
            clientY: rect.top + rect.height / 2,
            bubbles: true,
            cancelable: true,
          }),
        );
        if (tick >= 60) {
          clearInterval(interval);
          setTimeout(() => {
            const stats = r.cameraStats();
            counts = stats
              ? `camera spike: ${stats.frames} frames · mean ${stats.meanMs.toFixed(2)}ms · p95 ${stats.p95Ms.toFixed(2)}ms · max ${stats.maxMs.toFixed(2)}ms`
              : "camera spike: no glide recorded";
            setStatus(counts);
          }, 900);
        }
      }, 45);
    }, 400);
  }
}
