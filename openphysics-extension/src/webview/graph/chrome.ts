/**
 * Renderer-neutral chrome for the graph surface: the collapsible minimap and
 * the transient controls reference.  Camera drawing stays in the adapter;
 * this module owns only DOM, accessibility, and local disclosure state.
 */

export interface GraphChromeOptions {
  minimapWidth: number;
  minimapHeight: number;
  minimapCollapsed?: boolean;
  onMinimapToggle?: (collapsed: boolean) => void;
  onMinimapShown?: () => void;
}

export interface GraphChrome {
  minimap: HTMLCanvasElement;
  isMinimapCollapsed(): boolean;
  isHelpOpen(): boolean;
  setViewportInsets(insets: { right: number; bottom?: number }): void;
  destroy(): void;
}

const HELP_ID = "graph-controls-help";
const HELP_TITLE_ID = "graph-controls-help-title";
const MINIMAP_ID = "graph-minimap";
const CHROME_MINIMAP_CLEARANCE = 44;

const STYLE = `
.graph-chrome {
  position: absolute; left: 10px; bottom: calc(10px + var(--graph-reader-bottom, 0px)); z-index: 55;
  display: flex; flex-direction: column; align-items: flex-start; gap: 6px;
  pointer-events: none;
}
.graph-chrome > * { pointer-events: auto; }
.graph-chrome-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; }
.graph-chrome button, .graph-controls-help button {
  cursor: pointer; font: 11px var(--vscode-font-family); border-radius: 5px;
  color: var(--vscode-descriptionForeground);
  background: var(--vscode-editor-background);
  border: 1px solid var(--vscode-panel-border);
}
.graph-chrome button { padding: 3px 7px; opacity: 0.9; }
.graph-chrome button:hover, .graph-chrome button:focus-visible,
.graph-controls-help button:hover, .graph-controls-help button:focus-visible {
  color: var(--vscode-foreground); border-color: var(--hov-hi); opacity: 1;
}
.graph-chrome button:focus-visible, .graph-controls-help button:focus-visible {
  outline: 1px solid var(--vscode-focusBorder, var(--hov-hi)); outline-offset: 1px;
}
.graph-minimap { cursor: pointer; border-radius: 4px; }
.graph-controls-help {
  position: absolute; left: 168px;
  right: auto;
  bottom: calc(10px + var(--graph-reader-bottom, 0px)); z-index: 70;
  box-sizing: border-box; width: min(380px, calc(100% - 178px - var(--graph-reader-right, 0px)));
  max-height: max(0px, calc(100% - 20px - var(--graph-reader-bottom, 0px))); overflow-y: auto;
  padding: 12px 14px 13px;
  color: var(--vscode-foreground); background: var(--vscode-editor-background);
  border: 1px solid var(--vscode-panel-border); border-radius: 7px;
  box-shadow: 0 8px 26px rgba(0, 0, 0, 0.24);
  font: 12px/1.38 var(--vscode-font-family);
}
.graph-chrome[data-minimap-collapsed="true"] + .graph-controls-help {
  left: 10px; right: auto; bottom: calc(38px + var(--graph-reader-bottom, 0px));
  width: min(380px, calc(100% - 20px - var(--graph-reader-right, 0px)));
  max-height: max(0px, calc(100% - 48px - var(--graph-reader-bottom, 0px)));
}
.graph-controls-help[data-narrow-canvas="true"] {
  left: 10px; right: calc(10px + var(--graph-reader-right, 0px)); width: auto;
}
.graph-chrome[data-minimap-collapsed="true"] + .graph-controls-help[data-narrow-canvas="true"] {
  left: 10px; right: calc(10px + var(--graph-reader-right, 0px)); width: auto;
}
.graph-controls-help[hidden] { display: none; }
.graph-controls-help-head {
  display: flex; align-items: center; gap: 10px; margin-bottom: 10px;
}
.graph-controls-help h2 {
  margin: 0; font-size: 13px; line-height: 1.3; font-weight: 650;
}
.graph-controls-help-close {
  margin-left: auto; padding: 1px 6px; border: none !important;
  background: transparent !important; font-size: 13px !important;
}
.graph-controls-help h3 {
  margin: 11px 0 4px; color: var(--vscode-descriptionForeground);
  font-size: 10.5px; line-height: 1.3; font-weight: 650;
  letter-spacing: .055em; text-transform: uppercase;
}
.graph-controls-help h3:first-of-type { margin-top: 0; }
.graph-controls-help-row { margin: 3px 0; }
.graph-controls-help-term { font-weight: 600; }
.graph-controls-help kbd {
  display: inline-block; min-width: 1.2em; padding: 0 4px;
  color: var(--vscode-foreground);
  background: var(--vscode-keybindingLabel-background, var(--vscode-textCodeBlock-background));
  border: 1px solid var(--vscode-keybindingLabel-border, var(--vscode-panel-border));
  border-bottom-color: var(--vscode-keybindingLabel-bottomBorder, var(--vscode-panel-border));
  border-radius: 3px; font: 10.5px var(--vscode-editor-font-family, ui-monospace, monospace);
  text-align: center;
}
`;

const HELP_CONTENT = `
  <div class="graph-controls-help-head">
    <h2 id="${HELP_TITLE_ID}">Graph controls</h2>
    <button class="graph-controls-help-close" type="button" aria-label="Close graph controls">✕</button>
  </div>
  <h3>Explore</h3>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term">Hover node</span>: emphasize direct connections; use Dependencies/Dependents to switch direction</div>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term">Click node</span>: select it and open its passage</div>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term">Click Goal / Stage surface</span>: open its details</div>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term">Drag anywhere on the graph</span>: pan, including from nodes and structures</div>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term">Wheel/trackpad</span>: zoom at the cursor; click the minimap to jump</div>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term">Recompute layout</span>: request a fresh arrangement; the current view stays while it runs, items may move</div>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term">Clear selection / click empty canvas</span>: clear selection; keep the reader open</div>
  <h3>Select and compare</h3>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term">Shift-click</span>: add/remove a node from the selection; keep the reader open</div>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term">Shift-drag</span>: box-select nodes</div>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term"><kbd>Ctrl</kbd>/<kbd>⌘</kbd>-click another node</span>: show every dependency route to the selection</div>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term"><kbd>Ctrl</kbd>/<kbd>⌘</kbd>+<kbd>C</kbd></span>: copy selected node labels to the clipboard</div>
  <h3>Navigate</h3>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term"><kbd>/</kbd></span>: find nodes, Stages, and Goals; arrows preview without moving the camera, Enter opens one</div>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term">Outline</span>: browse Goals, Stages, and nodes in layout order</div>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term">Uncurated</span>: list open prenodes, including unplaced ones</div>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term"><kbd>N</kbd></span>: next frontier node</div>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term"><kbd>F</kbd></span>: next flagged node</div>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term"><kbd>0</kbd></span>: fit graph</div>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term"><kbd>Esc</kbd></span>: close Find/Outline; otherwise clear comparison, then selection</div>
  <h3>Reader</h3>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term">Reader Back / Forward</span>: restore the passage, reading position, and camera</div>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term">Auto / Right / Bottom</span>: choose adaptive, right-side, or bottom docking</div>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term">Inline reference</span>: locate its subject while keeping the current passage</div>
  <div class="graph-controls-help-row"><span class="graph-controls-help-term">Reader dependency/member</span>: hover to highlight; click to navigate</div>
`;

export function createGraphChrome(host: HTMLElement, options: GraphChromeOptions): GraphChrome {
  const style = document.createElement("style");
  style.textContent = STYLE;

  const root = document.createElement("div");
  root.className = "graph-chrome";

  const controls = document.createElement("div");
  controls.className = "graph-chrome-controls";

  const mapToggle = document.createElement("button");
  mapToggle.type = "button";
  mapToggle.title = "Show/hide the minimap";
  mapToggle.setAttribute("aria-controls", MINIMAP_ID);

  const helpToggle = document.createElement("button");
  helpToggle.type = "button";
  helpToggle.textContent = "Controls";
  helpToggle.title = "Graph controls and keyboard shortcuts";
  helpToggle.setAttribute("aria-haspopup", "dialog");
  helpToggle.setAttribute("aria-controls", HELP_ID);
  helpToggle.setAttribute("aria-expanded", "false");

  controls.append(mapToggle, helpToggle);

  const minimap = document.createElement("canvas");
  minimap.id = MINIMAP_ID;
  minimap.className = "graph-minimap";
  minimap.width = options.minimapWidth * (window.devicePixelRatio || 1);
  minimap.height = options.minimapHeight * (window.devicePixelRatio || 1);
  minimap.style.width = `${options.minimapWidth}px`;
  minimap.style.height = `${options.minimapHeight}px`;
  minimap.setAttribute("role", "img");
  minimap.setAttribute("aria-label", "Graph minimap; click to jump the camera");

  root.append(controls, minimap);

  const help = document.createElement("section");
  help.id = HELP_ID;
  help.className = "graph-controls-help";
  help.hidden = true;
  help.setAttribute("role", "dialog");
  help.setAttribute("aria-modal", "false");
  help.setAttribute("aria-labelledby", HELP_TITLE_ID);
  help.innerHTML = HELP_CONTENT;
  const helpClose = help.querySelector<HTMLButtonElement>(".graph-controls-help-close")!;

  host.append(style, root, help);

  let minimapCollapsed = Boolean(options.minimapCollapsed);
  let helpOpen = false;
  let viewportKey = "";

  function applyMinimapState(): void {
    minimap.hidden = minimapCollapsed;
    root.dataset.minimapCollapsed = String(minimapCollapsed);
    mapToggle.textContent = minimapCollapsed ? "Map ▸" : "Map ▾";
    mapToggle.setAttribute("aria-label", minimapCollapsed ? "Show minimap" : "Hide minimap");
    mapToggle.setAttribute("aria-expanded", String(!minimapCollapsed));
  }

  function setHelpOpen(open: boolean, restoreFocus: boolean): void {
    if (helpOpen === open) return;
    helpOpen = open;
    help.hidden = !open;
    helpToggle.setAttribute("aria-expanded", String(open));
    if (open) helpClose.focus();
    else if (restoreFocus) helpToggle.focus();
  }

  mapToggle.addEventListener("click", () => {
    minimapCollapsed = !minimapCollapsed;
    applyMinimapState();
    if (!minimapCollapsed) options.onMinimapShown?.();
    options.onMinimapToggle?.(minimapCollapsed);
  });
  helpToggle.addEventListener("click", () => setHelpOpen(!helpOpen, helpOpen));
  helpClose.addEventListener("click", () => setHelpOpen(false, true));

  const islandEvents = [
    "click",
    "dblclick",
    "pointerdown",
    "pointermove",
    "pointerup",
    "pointercancel",
    "wheel",
    "keydown",
  ];
  const stopPropagation = (event: Event): void => event.stopPropagation();
  for (const type of islandEvents) {
    root.addEventListener(type, stopPropagation);
    help.addEventListener(type, stopPropagation);
  }

  const onDocumentPointerDown = (event: Event): void => {
    if (!helpOpen) return;
    const target = event.target;
    if (target instanceof window.Node && (help.contains(target) || helpToggle.contains(target))) return;
    setHelpOpen(false, false);
  };
  const onDocumentKeyDown = (event: KeyboardEvent): void => {
    if (!helpOpen || event.key !== "Escape") return;
    event.preventDefault();
    event.stopPropagation();
    setHelpOpen(false, true);
  };
  document.addEventListener("pointerdown", onDocumentPointerDown, true);
  document.addEventListener("keydown", onDocumentKeyDown, true);

  applyMinimapState();

  function setViewportInsets(insets: { right: number; bottom?: number }): void {
    const right = Number.isFinite(insets.right) ? Math.max(0, insets.right) : 0;
    const bottom = Number.isFinite(insets.bottom) ? Math.max(0, insets.bottom ?? 0) : 0;
    const width = Math.max(0, host.clientWidth);
    const height = Math.max(0, host.clientHeight);
    const key = `${width}:${height}:${right}:${bottom}`;
    if (key === viewportKey) return;
    viewportKey = key;

    for (const element of [root, help]) {
      element.style.setProperty("--graph-reader-right", `${right}px`);
      element.style.setProperty("--graph-reader-bottom", `${bottom}px`);
      element.dataset.narrowCanvas = String(width - right < 560);
    }
    root.style.maxWidth = `${Math.max(0, width - right - 20)}px`;
    minimap.style.maxWidth = `${Math.max(0, width - right - 20)}px`;
    minimap.style.maxHeight = `${Math.max(0, height - bottom - CHROME_MINIMAP_CLEARANCE)}px`;
  }

  setViewportInsets({ right: 0, bottom: 0 });

  return {
    minimap,
    isMinimapCollapsed: () => minimapCollapsed,
    isHelpOpen: () => helpOpen,
    setViewportInsets,
    destroy(): void {
      document.removeEventListener("pointerdown", onDocumentPointerDown, true);
      document.removeEventListener("keydown", onDocumentKeyDown, true);
      for (const type of islandEvents) {
        root.removeEventListener(type, stopPropagation);
        help.removeEventListener(type, stopPropagation);
      }
      help.remove();
      root.remove();
      style.remove();
    },
  };
}
