import { humanizeLabel } from "../../labels";
import type { GraphPayloadNode, TargetPayload } from "./scene";

export interface UncuratedListHost {
  open(handle: string): void;
  revealChanged?(): void;
}

export interface UncuratedList {
  update(nodes: GraphPayloadNode[], targets: TargetPayload[]): void;
  reveal(handle: string): boolean;
  hasReveal(): boolean;
  close(): void;
  isOpen(): boolean;
  destroy(): void;
}

const STYLE = `
.uncurated-list-root { position: relative; display: inline-flex; align-items: center; }
.uncurated-list-toggle { white-space: nowrap; }
.uncurated-list-toggle[aria-expanded="true"] { border-color: var(--vscode-focusBorder, var(--pin-hi)); }
.uncurated-list-panel {
  position: absolute; top: calc(100% + 5px); right: 0; z-index: 120;
  box-sizing: border-box; width: min(360px, calc(100vw - 20px));
  max-height: min(68vh, 480px); overflow-y: auto; overscroll-behavior: contain;
  padding: 0; color: var(--vscode-foreground, #33342f);
  background: var(--vscode-editor-background, #f4f3ee);
  border: 1px solid var(--vscode-panel-border, #b9b7ae); border-radius: 7px;
  box-shadow: 0 8px 26px rgba(0, 0, 0, .24);
  font: 12px/1.35 var(--vscode-font-family, sans-serif);
}
.uncurated-list-panel[hidden] { display: none; }
.uncurated-list-head {
  position: sticky; top: 0; z-index: 1; display: flex; align-items: baseline;
  gap: 8px; padding: 9px 11px 7px; background: var(--vscode-editor-background, #f4f3ee);
  border-bottom: 1px solid var(--vscode-panel-border, #b9b7ae);
}
.uncurated-list-head h2 { margin: 0; font-size: 12px; font-weight: 650; }
.uncurated-list-count { margin-left: auto; color: var(--vscode-descriptionForeground, #6e6f68); font-size: 10.5px; }
.uncurated-list-groups, .uncurated-list-rows { list-style: none; padding: 0; margin: 0; }
.uncurated-list-group { padding: 7px 6px 4px; }
.uncurated-list-group + .uncurated-list-group { border-top: 1px solid var(--vscode-panel-border, #b9b7ae); }
.uncurated-list-group h3 {
  margin: 0 5px 4px; overflow: hidden; color: var(--vscode-descriptionForeground, #6e6f68);
  font-size: 10px; font-weight: 650; letter-spacing: .045em; text-overflow: ellipsis;
  text-transform: uppercase; white-space: nowrap;
}
.uncurated-list-row { margin: 2px 0; }
#toolbar .uncurated-list-row-button {
  display: block; box-sizing: border-box; width: 100%; padding: 6px 7px;
  color: inherit; text-align: left; font: inherit; cursor: pointer;
  background: transparent; border: 1px solid transparent; border-radius: 5px;
}
#toolbar .uncurated-list-row-button:hover, #toolbar .uncurated-list-row-button:focus-visible {
  background: var(--vscode-list-hoverBackground, rgba(127, 127, 127, .13));
  border-color: var(--vscode-focusBorder, var(--pin-hi)); outline: none;
}
#toolbar .uncurated-list-row-button.is-revealed {
  background: var(--vscode-list-activeSelectionBackground, rgba(27, 102, 217, .14));
  border-color: var(--vscode-focusBorder, var(--pin-hi));
}
.uncurated-list-row-head { display: flex; align-items: baseline; gap: 7px; min-width: 0; }
.uncurated-list-row-label { overflow: hidden; font-weight: 600; text-overflow: ellipsis; white-space: nowrap; }
.uncurated-list-row-state {
  flex: none; color: var(--vscode-descriptionForeground, #6e6f68); font-size: 10px;
}
.uncurated-list-row-handle {
  margin-top: 1px; overflow: hidden; color: var(--vscode-descriptionForeground, #6e6f68);
  font: 10px var(--vscode-editor-font-family, ui-monospace, monospace);
  text-overflow: ellipsis; white-space: nowrap;
}
.uncurated-list-row-teaser {
  margin-top: 3px; overflow: hidden; color: var(--vscode-descriptionForeground, #6e6f68);
  display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2;
}
.uncurated-list-empty { padding: 12px 13px; color: var(--vscode-descriptionForeground, #6e6f68); }
@media (max-width: 559px) {
  .uncurated-list-panel { position: fixed; top: auto; right: 10px; bottom: 10px; width: min(360px, calc(100vw - 20px)); max-height: calc(100vh - 20px); }
}
`;

interface RowData {
  node: GraphPayloadNode;
  handle: string;
}

interface GoalGroup {
  id: string;
  label: string;
  rows: RowData[];
  order: number;
}

let nextListId = 1;

function descriptionTeaser(node: GraphPayloadNode): string {
  const source = node.description?.trim() || node.content_preview?.trim() || "";
  const compact = source.replace(/\s+/g, " ");
  return compact.length > 150 ? `${compact.slice(0, 149).trimEnd()}…` : compact;
}

function displayLabel(node: GraphPayloadNode): string {
  return humanizeLabel((node.draft_handle ?? node.label).replace(/^draft:/i, "")) || "Untitled prenode";
}

/** A compact toolbar disclosure for every open prenode, including unplaced rows. */
export function createUncuratedList(toolbar: HTMLElement, host: UncuratedListHost): UncuratedList {
  const panelId = `uncurated-list-panel-${nextListId++}`;
  const titleId = `${panelId}-title`;
  const countId = `${panelId}-count`;

  const style = document.createElement("style");
  style.textContent = STYLE;

  const root = document.createElement("span");
  root.className = "uncurated-list-root";

  const toggle = document.createElement("button");
  toggle.className = "uncurated-list-toggle";
  toggle.type = "button";
  toggle.setAttribute("aria-haspopup", "dialog");
  toggle.setAttribute("aria-controls", panelId);
  toggle.setAttribute("aria-expanded", "false");

  const panel = document.createElement("section");
  panel.id = panelId;
  panel.className = "uncurated-list-panel";
  panel.hidden = true;
  panel.setAttribute("role", "dialog");
  panel.setAttribute("aria-modal", "false");
  panel.setAttribute("aria-labelledby", titleId);
  panel.setAttribute("aria-describedby", countId);

  const header = document.createElement("header");
  header.className = "uncurated-list-head";
  const title = document.createElement("h2");
  title.id = titleId;
  title.textContent = "Uncurated prenodes";
  const count = document.createElement("span");
  count.id = countId;
  count.className = "uncurated-list-count";
  header.append(title, count);

  const groupsList = document.createElement("ul");
  groupsList.className = "uncurated-list-groups";
  groupsList.setAttribute("role", "list");
  panel.append(header, groupsList);
  root.append(toggle, panel);
  document.head.append(style);
  toolbar.append(root);

  let open = false;
  let destroyed = false;
  let revealedHandle: string | null = null;
  let currentCount = 0;
  // The nodes and targets the rows were built from, serialized. The host
  // repeats them on every refresh; a repeat leaves the rows standing. They are
  // recorded once the rows are built, so an update that threw is taken again.
  let renderedInputs: string | null = null;
  const rowByHandle = new Map<string, HTMLButtonElement>();

  const setOpen = (value: boolean): void => {
    if (!value) clearRevealed();
    open = value;
    panel.hidden = !value;
    toggle.setAttribute("aria-expanded", String(value));
  };

  const dismissOutside = (event: Event): void => {
    if (open && !root.contains(event.target as Node)) setOpen(false);
  };

  const onKeydown = (event: KeyboardEvent): void => {
    if (!open || event.key !== "Escape") return;
    event.preventDefault();
    event.stopPropagation();
    setOpen(false);
    toggle.focus();
  };

  toggle.addEventListener("click", () => setOpen(!open));
  document.addEventListener("pointerdown", dismissOutside);
  document.addEventListener("keydown", onKeydown);

  const update = (nodes: GraphPayloadNode[], targets: TargetPayload[]): void => {
    const inputs = JSON.stringify([nodes, targets]);
    if (inputs === renderedInputs) return;
    renderedInputs = null;
    rebuild(nodes, targets);
    renderedInputs = inputs;
  };

  const rebuild = (nodes: GraphPayloadNode[], targets: TargetPayload[]): void => {
    const targetById = new Map<string, TargetPayload>();
    const targetOrderById = new Map<string, number>();
    targets.forEach((target, index) => {
      if (!targetById.has(target.id)) {
        targetById.set(target.id, target);
        targetOrderById.set(target.id, index);
      }
    });

    const groups = new Map<string, GoalGroup>();
    const ensureGroup = (id: string, label: string, order: number): GoalGroup => {
      let group = groups.get(id);
      if (!group) {
        group = { id, label, rows: [], order };
        groups.set(id, group);
      }
      return group;
    };

    let unplacedOrder = targets.length;
    for (const node of nodes) {
      if (node.status !== "prenode" || (node.draft_resolution_state ?? "open") !== "open") continue;
      const handle = node.draft_handle ?? node.label;
      if (node.target_id) {
        const target = targetById.get(node.target_id);
        const targetOrder = targetOrderById.get(node.target_id);
        const label = humanizeLabel(target?.label || node.target_id) || "Goal";
        const group = ensureGroup(`goal:${node.target_id}`, label, targetOrder ?? unplacedOrder++);
        group.rows.push({ node, handle });
      } else {
        const group = ensureGroup("goal:unplaced", "Unplaced", unplacedOrder++);
        group.rows.push({ node, handle });
      }
    }

    const orderedGroups = [...groups.values()].sort((left, right) => left.order - right.order || left.label.localeCompare(right.label));
    currentCount = orderedGroups.reduce((total, group) => total + group.rows.length, 0);
    toggle.textContent = `Uncurated (${currentCount})`;
    toggle.setAttribute("aria-label", `Show ${currentCount} open uncurated prenodes`);
    count.textContent = currentCount === 1 ? "1 open prenode" : `${currentCount} open prenodes`;
    rowByHandle.clear();
    groupsList.replaceChildren();

    if (currentCount === 0) {
      const empty = document.createElement("li");
      empty.className = "uncurated-list-empty";
      empty.setAttribute("role", "status");
      empty.textContent = "No open prenodes.";
      groupsList.append(empty);
      revealedHandle = null;
      return;
    }

    for (const group of orderedGroups) {
      const groupItem = document.createElement("li");
      groupItem.className = "uncurated-list-group";
      const groupTitle = document.createElement("h3");
      const groupTitleId = `${panelId}-goal-${groupsList.children.length}`;
      groupTitle.id = groupTitleId;
      groupTitle.textContent = group.label;
      const rowsList = document.createElement("ul");
      rowsList.className = "uncurated-list-rows";
      rowsList.setAttribute("role", "list");
      rowsList.setAttribute("aria-labelledby", groupTitleId);

      for (const rowData of group.rows) {
        const { node, handle } = rowData;
        const rowItem = document.createElement("li");
        rowItem.className = "uncurated-list-row";
        const row = document.createElement("button");
        row.type = "button";
        row.className = "uncurated-list-row-button";
        row.dataset.draftHandle = handle;
        row.setAttribute("aria-label", `${displayLabel(node)}; record ${handle}; Open prenode`);

        const rowHead = document.createElement("span");
        rowHead.className = "uncurated-list-row-head";
        const label = document.createElement("span");
        label.className = "uncurated-list-row-label";
        label.textContent = displayLabel(node);
        const state = document.createElement("span");
        state.className = "uncurated-list-row-state";
        state.textContent = "Open";
        rowHead.append(label, state);
        row.append(rowHead);

        if (handle !== node.label) {
          const handleLine = document.createElement("span");
          handleLine.className = "uncurated-list-row-handle";
          handleLine.textContent = handle;
          row.append(handleLine);
        }

        const teaser = descriptionTeaser(node);
        if (teaser) {
          const description = document.createElement("span");
          description.className = "uncurated-list-row-teaser";
          description.textContent = teaser;
          row.append(description);
        }

        row.addEventListener("click", () => {
          host.open(handle);
          setOpen(false);
          toggle.focus();
        });
        rowItem.append(row);
        rowsList.append(rowItem);
        if (!rowByHandle.has(handle)) rowByHandle.set(handle, row);
      }

      groupItem.append(groupTitle, rowsList);
      groupsList.append(groupItem);
    }

    if (revealedHandle !== null && !rowByHandle.has(revealedHandle)) clearRevealed();
    if (revealedHandle !== null) markRevealed(rowByHandle.get(revealedHandle)!);
  };

  function markRevealed(row: HTMLButtonElement): void {
    row.classList.add("is-revealed");
    row.setAttribute("aria-current", "true");
    row.scrollIntoView?.({ block: "nearest" });
  }

  const clearRevealed = (): void => {
    if (revealedHandle === null) return;
    rowByHandle.get(revealedHandle)?.classList.remove("is-revealed");
    rowByHandle.get(revealedHandle)?.removeAttribute("aria-current");
    revealedHandle = null;
    host.revealChanged?.();
  };

  const reveal = (handle: string): boolean => {
    const row = rowByHandle.get(handle);
    if (!row) return false;
    clearRevealed();
    revealedHandle = handle;
    setOpen(true);
    markRevealed(row);
    host.revealChanged?.();
    return true;
  };

  const close = (): void => {
    setOpen(false);
  };

  const destroy = (): void => {
    if (destroyed) return;
    destroyed = true;
    document.removeEventListener("pointerdown", dismissOutside);
    document.removeEventListener("keydown", onKeydown);
    style.remove();
    root.remove();
    rowByHandle.clear();
    open = false;
  };

  return {
    update,
    reveal,
    hasReveal: () => revealedHandle !== null,
    close,
    isOpen: () => open,
    destroy,
  };
}
