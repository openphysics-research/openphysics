import { humanizeLabel } from "../../labels";
import type { AdapterEvent } from "./adapter";
import type { GraphPayloadNode, Scene, TargetPayload } from "./scene";
import type { ReaderSubject } from "./workbench";

export interface GraphNavigator {
  update(scene: Scene | null, drafts: GraphPayloadNode[], targets: TargetPayload[]): void;
  focusFind(): void;
  onGraphEvent(event: AdapterEvent): void;
  close(): void;
  isOpen(): boolean;
  destroy(): void;
}

interface Entry {
  key: string;
  subject: ReaderSubject | null;
  label: string;
  kind: string;
  aliases: string[];
  description: string;
  context: string;
  flagText?: string;
  search: string;
  orderId: string;
  position: { top: number; left: number } | null;
  parent: Entry | null;
  children: Entry[];
}

interface VisibleRow { entry: Entry; depth: number }

const PAGE_SIZE = 60;
let nextId = 1;

const STYLE = `
.graph-navigator-panel { box-sizing: border-box; flex: 1 0 100%; width: 100%; max-height: min(42vh, 360px); overflow-y: auto; overscroll-behavior: contain; border-top: 1px solid var(--vscode-panel-border, #b9b7ae); font: 12px/1.35 var(--vscode-font-family, sans-serif); }
.graph-navigator-panel[hidden] { display: none; }
.graph-navigator-head, .graph-navigator-pager { display: flex; align-items: center; gap: 8px; padding: 9px 4px; }
.graph-navigator-head { position: sticky; top: 0; z-index: 1; background: var(--vscode-editor-background, #f4f3ee); }
.graph-navigator-title { font-weight: 600; }
.graph-navigator-count { color: var(--vscode-descriptionForeground, #6e6f68); }
.graph-navigator-close { margin-left: auto; }
.graph-navigator-rows { list-style: none; padding: 0; margin: 0; }
.graph-navigator-row { display: flex; align-items: center; gap: 2px; margin: 2px 0; padding-left: calc(var(--navigator-depth, 0) * 16px); }
#toolbar .graph-navigator-open { display: block; flex: 1; min-width: 0; padding: 7px 9px; text-align: left; white-space: normal; background: transparent; border: 1px solid transparent; }
#toolbar .graph-navigator-open:hover, #toolbar .graph-navigator-open:focus-visible, #toolbar .graph-navigator-open[aria-selected="true"], #toolbar .graph-navigator-open[data-navigator-active="true"] { background: var(--vscode-list-hoverBackground, rgba(127,127,127,.13)); border-color: var(--vscode-focusBorder, var(--pin-hi)); }
.graph-navigator-label, .graph-navigator-detail { display: block; overflow: hidden; text-overflow: ellipsis; }
.graph-navigator-label { font-weight: 500; line-height: 1.5; }
.graph-navigator-detail { color: var(--vscode-descriptionForeground, #6e6f68); font-size: 11px; line-height: 1.5; }
#toolbar .graph-navigator-expand { flex: none; width: 24px; padding: 4px; border-color: transparent; background: transparent; }
.graph-navigator-indent { flex: none; width: 26px; }
.graph-navigator-empty { padding: 10px 7px; color: var(--vscode-descriptionForeground, #6e6f68); }
.graph-navigator-pager { justify-content: center; }
`;

function label(value: string): string {
  return humanizeLabel(value.replace(/^draft:/i, ""));
}

function compare(left: Entry, right: Entry): number {
  if (left.position && right.position) {
    const geometry = left.position.top - right.position.top || left.position.left - right.position.left;
    if (geometry) return geometry;
  } else if (left.position || right.position) {
    return left.position ? -1 : 1;
  }
  return left.orderId < right.orderId ? -1 : left.orderId > right.orderId ? 1 : 0;
}

/** Assemble semantic aliases once per payload, independent of camera movement. */
function buildModel(scene: Scene | null, drafts: GraphPayloadNode[], targets: TargetPayload[]): Entry[] {
  const entries: Entry[] = [];
  const goals = new Map<string, Entry>();
  const stages = new Map<string, Entry>();
  const stageByAlias = new Map<string, Entry>();
  const stageByMember = new Map<string, Entry>();
  const goalByStage = new Map<string, Entry>();
  const make = (key: string, subject: ReaderSubject | null, name: string, kind: string,
    aliases: string[], description = "", bounds?: { x0: number; y0: number }): Entry => {
    const entry: Entry = { key, subject, label: kind === "Goal" ? name : label(name), kind, aliases, description,
      context: "", search: "", orderId: subject?.id ?? key,
      position: bounds && Number.isFinite(bounds.x0) && Number.isFinite(bounds.y0)
        ? { top: bounds.y0, left: bounds.x0 } : null,
      parent: null, children: [] };
    entries.push(entry);
    return entry;
  };
  const attach = (entry: Entry, parent: Entry): void => {
    entry.parent = parent;
    parent.children.push(entry);
  };
  const regions = (scene?.regions ?? []).filter((region) => region.kind === "target");
  const regionById = new Map<string, (typeof regions)[number]>();
  for (const region of regions) {
    regionById.set(region.id, region);
    if (region.targetId) regionById.set(region.targetId, region);
  }
  for (const goal of scene?.hierarchy.goals ?? []) {
    const region = regionById.get(goal.id);
    const entry = make(`goal:${region?.targetId ?? goal.id}`, { kind: "region", id: region?.id ?? goal.id },
      region?.label ?? goal.title, "Goal", [goal.id, region?.targetId ?? ""], region?.summary, goal.surface.bounds);
    goals.set(goal.id, entry);
    if (region?.targetId) goals.set(region.targetId, entry);
    for (const stageId of goal.stageIds) goalByStage.set(stageId, entry);
  }
  for (const region of regions) {
    let entry = goals.get(region.id) ?? (region.targetId ? goals.get(region.targetId) : undefined);
    if (!entry) entry = make(`goal:${region.targetId ?? region.id}`, { kind: "region", id: region.id }, region.label,
      "Goal", [region.id, region.targetId ?? ""], region.summary);
    goals.set(region.id, entry);
    if (region.targetId) goals.set(region.targetId, entry);
  }
  const ensureGoal = (id: string): Entry => {
    let entry = goals.get(id);
    if (!entry) {
      entry = make(`goal:${id}`, { kind: "region", id }, label(id), "Goal", [id]);
      goals.set(id, entry);
    }
    return entry;
  };
  for (const target of targets) {
    const entry = ensureGoal(target.id);
    entry.label = target.label || label(target.id);
    entry.aliases.push(target.id, target.label, target.state, ...(target.deliverables ?? []));
  }
  let unassigned: Entry | undefined;
  const withoutGoal = (): Entry => unassigned ??= make("group:unassigned", null, "Unassigned", "Group", []);
  for (const stage of scene?.hierarchy.stages ?? []) {
    if (stages.has(stage.id)) continue;
    const entry = make(`stage:${stage.id}`, { kind: "stage", id: stage.id }, stage.title, "Stage",
      [stage.id, stage.presentationId, stage.prenodeLabel ?? ""], stage.description, stage.surface.bounds);
    stages.set(stage.id, entry);
    for (const alias of entry.aliases) if (alias) stageByAlias.set(alias, entry);
    const parent = (stage.goalId ? ensureGoal(stage.goalId) : goalByStage.get(stage.id)) ?? withoutGoal();
    attach(entry, parent);
  }
  // In a malformed overlap, choose the same stable home regardless of array order.
  for (const stage of [...(scene?.hierarchy.stages ?? [])].sort((a, b) => a.id < b.id ? -1 : a.id > b.id ? 1 : 0)) {
    for (const member of stage.memberLabels) if (!stageByMember.has(member)) stageByMember.set(member, stages.get(stage.id)!);
  }
  const seenNodes = new Set<string>();
  for (const node of scene?.nodes.values() ?? []) {
    const key = `node:${node.id ?? node.label}`;
    if (seenNodes.has(key)) continue;
    seenNodes.add(key);
    const entry = make(key, { kind: "node", id: node.label }, node.label, "Node",
      [node.label, node.id ?? "", ...node.tags], node.description,
      { x0: node.x - node.w / 2, y0: node.y - node.h / 2 });
    entry.orderId = node.id ?? node.label;
    if (node.flagged) {
      const flags: string[] = [];
      if (node.flagSource === "direct") flags.push("Own flag");
      if (node.flagSource === "inherited" || node.flagInheritedFrom) {
        flags.push(node.flagInheritedFrom ? `Inherited flag from ${label(node.flagInheritedFrom)}` : "Inherited flag");
      }
      entry.flagText = flags.join(" · ");
    }
    const parent = stageByMember.get(node.label) ?? (node.targetId ? ensureGoal(node.targetId) : withoutGoal());
    attach(entry, parent);
  }
  const seenDrafts = new Map<string, Entry>();
  for (const draft of drafts) {
    if (draft.status !== "prenode") continue;
    const handle = draft.draft_handle ?? draft.label;
    let entry = stageByAlias.get(handle) ?? stageByAlias.get(draft.label)
      ?? seenDrafts.get(handle) ?? seenDrafts.get(draft.label);
    if (entry) {
      entry.aliases.push(handle, draft.label, ...(draft.tags ?? []));
      continue;
    }
    if ((draft.draft_resolution_state ?? "open") !== "open") continue;
    entry = make(`draft:${handle}`, { kind: "draft", id: handle }, handle, "Open prenode",
      [handle, draft.label, ...(draft.tags ?? [])], draft.description ?? draft.content_preview);
    seenDrafts.set(handle, entry);
    seenDrafts.set(draft.label, entry);
    attach(entry, draft.target_id ? ensureGoal(draft.target_id) : withoutGoal());
  }
  for (const entry of entries) {
    entry.children.sort(compare);
    const context: string[] = [];
    for (let parent = entry.parent; parent; parent = parent.parent) context.unshift(`${parent.kind}: ${parent.label}`);
    entry.context = context.join(" › ");
    const searchable = [entry.label, entry.subject?.id, ...entry.aliases, entry.description].join(" ").toLowerCase();
    entry.search = `${searchable} ${searchable.replace(/_/g, " ")}`;
  }
  return entries.sort(compare);
}

/** Find and a lazily expanded Outline share a bounded toolbar result surface. */
export function createGraphNavigator(
  search: HTMLInputElement,
  outlineToggle: HTMLButtonElement,
  panel: HTMLElement,
  callbacks: {
    preview(subject: ReaderSubject | null): void;
    open(subject: ReaderSubject): void;
    isCanvasTarget?(target: EventTarget | null): boolean;
  },
): GraphNavigator {
  const id = `graph-navigator-${nextId++}`;
  panel.id ||= id;
  panel.classList.add("graph-navigator-panel");
  panel.hidden = true;
  panel.setAttribute("aria-label", "Graph navigation");
  const style = document.createElement("style");
  style.textContent = STYLE;
  document.head.append(style);
  search.setAttribute("role", "combobox");
  search.setAttribute("aria-autocomplete", "list");
  search.setAttribute("aria-controls", `${id}-rows`);
  search.setAttribute("aria-expanded", "false");
  outlineToggle.setAttribute("aria-controls", panel.id);
  outlineToggle.setAttribute("aria-expanded", "false");

  let model: Entry[] = [];
  // What the model was built from: the published scene object, and the drafts
  // and targets serialized. The host repeats all three on every refresh. They
  // are recorded once the rows are rebuilt, so an update that threw is taken
  // again.
  let modelScene: Scene | null = null;
  let modelInputs: string | null = null;
  let byKey = new Map<string, Entry>();
  const expanded = new Set<string>();
  let mode: "find" | "outline" = "find";
  let open = false;
  let destroyed = false;
  let restoringFocus = false;
  let activeKey: string | null = null;
  let previewKey: string | null = null;
  let page = 0;
  let rows: VisibleRow[] = [];
  let origin: HTMLElement = search;
  const buttons = new Map<string, HTMLButtonElement>();
  const expansionButtons = new Map<string, HTMLButtonElement>();
  const listeners: Array<() => void> = [];
  const listen = (element: EventTarget, name: string, listener: EventListener): void => {
    element.addEventListener(name, listener);
    listeners.push(() => element.removeEventListener(name, listener));
  };
  const preview = (entry: Entry | null): void => {
    previewKey = entry?.subject ? entry.key : null;
    callbacks.preview(entry?.subject ?? null);
  };
  const setOpen = (value: boolean): void => {
    open = value;
    panel.hidden = !value;
    search.setAttribute("aria-expanded", String(value && mode === "find"));
    outlineToggle.setAttribute("aria-expanded", String(value && mode === "outline"));
    if (!value) {
      search.removeAttribute("aria-activedescendant");
      preview(null);
    }
  };
  const close = (): void => setOpen(false);
  const restoreFocus = (): void => {
    restoringFocus = true;
    origin.focus();
    restoringFocus = false;
  };
  const commit = (entry: Entry): void => {
    if (!entry.subject) return;
    close();
    restoreFocus();
    callbacks.open(entry.subject);
  };
  const collectRows = (): VisibleRow[] => {
    if (mode === "find") {
      const terms = search.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
      return model.filter((entry) => entry.subject && terms.every((term) => entry.search.includes(term)))
        .map((entry) => ({ entry, depth: 0 }));
    }
    const result: VisibleRow[] = [];
    const visit = (entry: Entry, depth: number): void => {
      result.push({ entry, depth });
      if (expanded.has(entry.key)) for (const child of entry.children) visit(child, depth + 1);
    };
    for (const root of model) if (!root.parent) visit(root, 0);
    return result;
  };
  const markActive = (): void => {
    for (const [key, button] of buttons) {
      const active = key === activeKey;
      button.dataset.navigatorActive = String(active);
      if (mode === "find") button.setAttribute("aria-selected", String(active));
    }
    const button = activeKey ? buttons.get(activeKey) : undefined;
    if (open && mode === "find" && button) search.setAttribute("aria-activedescendant", button.id);
    else search.removeAttribute("aria-activedescendant");
  };
  const select = (index: number, focus = false): void => {
    if (!rows.length) return;
    const row = rows[Math.max(0, Math.min(index, rows.length - 1))];
    activeKey = row.entry.key;
    const nextPage = Math.floor(rows.indexOf(row) / PAGE_SIZE);
    if (nextPage !== page) { page = nextPage; render(); }
    markActive();
    const button = buttons.get(activeKey);
    if (focus) button?.focus();
    button?.scrollIntoView?.({ block: "nearest" });
    preview(row.entry);
  };
  const toggleExpanded = (entry: Entry): void => {
    if (expanded.has(entry.key)) expanded.delete(entry.key);
    else expanded.add(entry.key);
    activeKey = entry.key;
    preview(null);
    render();
    expansionButtons.get(entry.key)?.focus();
  };
  function render(): void {
    rows = collectRows();
    page = Math.min(page, Math.max(0, Math.ceil(rows.length / PAGE_SIZE) - 1));
    const activeIndex = rows.findIndex((row) => row.entry.key === activeKey);
    if (activeIndex >= 0) page = Math.floor(activeIndex / PAGE_SIZE);
    else if (activeKey) {
      activeKey = null;
      if (previewKey) preview(null);
    }
    buttons.clear();
    expansionButtons.clear();
    panel.replaceChildren();
    const header = document.createElement("div");
    header.className = "graph-navigator-head";
    const title = document.createElement("span");
    title.className = "graph-navigator-title";
    title.textContent = mode === "find" ? "Find in graph" : "Outline";
    const count = document.createElement("span");
    count.className = "graph-navigator-count";
    count.setAttribute("role", "status");
    count.textContent = mode === "find" ? `${rows.length} ${rows.length === 1 ? "match" : "matches"}`
      : `${rows.length} visible · Expand Goals and Stages to browse`;
    const dismiss = document.createElement("button");
    dismiss.type = "button";
    dismiss.className = "graph-navigator-close";
    dismiss.textContent = "Close";
    dismiss.addEventListener("click", () => { close(); restoreFocus(); });
    header.append(title, count, dismiss);
    const list = document.createElement("ul");
    list.id = `${id}-rows`;
    list.className = "graph-navigator-rows";
    list.setAttribute("role", mode === "find" ? "listbox" : "list");
    list.setAttribute("aria-label", mode === "find" ? "Graph search results" : "Goal, Stage, and node outline");
    const start = page * PAGE_SIZE;
    for (const [offset, { entry, depth }] of rows.slice(start, start + PAGE_SIZE).entries()) {
      const item = document.createElement("li");
      item.className = "graph-navigator-row";
      item.dataset.navigatorRow = entry.key;
      item.style.setProperty("--navigator-depth", String(depth));
      if (mode === "find") item.setAttribute("role", "presentation");
      if (mode === "outline") {
        if (entry.children.length) {
          const expand = document.createElement("button");
          expand.type = "button";
          expand.className = "graph-navigator-expand";
          expand.dataset.navigatorExpand = entry.key;
          expand.textContent = expanded.has(entry.key) ? "▾" : "▸";
          expand.setAttribute("aria-label", `${expanded.has(entry.key) ? "Collapse" : "Expand"} ${entry.label}`);
          expand.setAttribute("aria-expanded", String(expanded.has(entry.key)));
          expand.addEventListener("click", () => toggleExpanded(entry));
          expansionButtons.set(entry.key, expand);
          item.append(expand);
        } else {
          const indent = document.createElement("span");
          indent.className = "graph-navigator-indent";
          item.append(indent);
        }
      }
      const button = document.createElement("button");
      button.type = "button";
      button.id = `${id}-result-${start + offset}`;
      button.className = "graph-navigator-open";
      button.dataset.navigatorKey = entry.key;
      if (entry.subject) {
        button.dataset.subjectKind = entry.subject.kind;
        button.dataset.subjectId = entry.subject.id;
      }
      if (mode === "find") {
        button.setAttribute("role", "option");
        button.setAttribute("aria-posinset", String(start + offset + 1));
        button.setAttribute("aria-setsize", String(rows.length));
      }
      const name = document.createElement("span");
      name.className = "graph-navigator-label";
      name.textContent = entry.label;
      const detail = document.createElement("span");
      detail.className = "graph-navigator-detail";
      const childKinds = new Map<string, number>();
      for (const child of entry.children) childKinds.set(child.kind, (childKinds.get(child.kind) ?? 0) + 1);
      const inventory = [...childKinds].map(([kind, count]) => `${count} ${kind === "Open prenode" ? "open prenode" : kind.toLowerCase()}${count === 1 ? "" : "s"}`).join(", ");
      detail.textContent = `${entry.kind}${entry.flagText ? ` · ${entry.flagText}` : ""}${inventory ? ` · ${inventory}` : ""}${entry.position ? "" : " · Unplaced"}${mode === "find" && entry.context ? ` · ${entry.context}` : ""}`;
      button.title = [entry.description, entry.subject?.id].filter(Boolean).join("\n");
      button.append(name, detail);
      button.addEventListener("pointerenter", () => select(rows.findIndex((row) => row.entry.key === entry.key)));
      button.addEventListener("focus", () => { activeKey = entry.key; markActive(); preview(entry); });
      button.addEventListener("click", () => entry.subject ? commit(entry) : toggleExpanded(entry));
      buttons.set(entry.key, button);
      item.append(button);
      list.append(item);
    }
    if (!rows.length) {
      const empty = document.createElement("li");
      empty.className = "graph-navigator-empty";
      empty.textContent = model.length ? "No matching nodes, Stages, Goals, or open prenodes." : "No graph entries yet.";
      list.append(empty);
    }
    panel.append(header, list);
    if (rows.length > PAGE_SIZE) {
      const pager = document.createElement("div");
      pager.className = "graph-navigator-pager";
      const status = document.createElement("span");
      status.textContent = `${start + 1}–${Math.min(start + PAGE_SIZE, rows.length)} of ${rows.length}`;
      const makePage = (name: string, delta: number, disabled: boolean): HTMLButtonElement => {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = name;
        button.dataset.navigatorPage = name.toLowerCase();
        button.disabled = disabled;
        button.addEventListener("click", () => select((page + delta) * PAGE_SIZE, true));
        return button;
      };
      pager.append(makePage("Previous", -1, page === 0), status,
        makePage("Next", 1, start + PAGE_SIZE >= rows.length));
      panel.append(pager);
    }
    markActive();
  }
  const showFind = (): void => {
    if (destroyed || restoringFocus) return;
    origin = search;
    mode = "find";
    setOpen(true);
    render();
  };
  listen(search, "focus", showFind);
  listen(search, "pointerdown", showFind);
  listen(search, "input", () => { page = 0; activeKey = null; preview(null); showFind(); });
  listen(outlineToggle, "click", () => {
    if (open && mode === "outline") { close(); return; }
    origin = outlineToggle;
    mode = "outline";
    page = 0;
    activeKey = null;
    preview(null);
    setOpen(true);
    render();
  });
  const keydown = (event: KeyboardEvent): void => {
    if (!open && event.target === search && (event.key === "ArrowDown" || event.key === "ArrowUp")) showFind();
    if (!open) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      close();
      restoreFocus();
      return;
    }
    if (event.target === search && event.key === "Enter") {
      event.preventDefault();
      event.stopPropagation();
      const entry = activeKey ? byKey.get(activeKey) : rows[0]?.entry;
      if (entry) commit(entry);
      return;
    }
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    if (event.target !== search && !(event.target as HTMLElement).closest(".graph-navigator-row")) return;
    event.preventDefault();
    event.stopPropagation();
    const index = rows.findIndex((row) => row.entry.key === activeKey);
    select(index < 0 ? (event.key === "ArrowDown" ? 0 : rows.length - 1)
      : index + (event.key === "ArrowDown" ? 1 : -1), event.target !== search);
  };
  for (const element of [search, outlineToggle, panel]) listen(element, "keydown", ((event: Event) => keydown(event as KeyboardEvent)));
  listen(panel, "pointerleave", () => { if (previewKey) preview(null); });
  listen(document, "pointerdown", (event) => {
    // The canvas owns drag-vs-click recognition. Closing here would resize it
    // before a pan even starts; wait for its semantic click event instead.
    if (callbacks.isCanvasTarget?.(event.target)) return;
    if (open && event.target !== search && !outlineToggle.contains(event.target as Node) && !panel.contains(event.target as Node)) close();
  });

  return {
    update(scene, drafts, targets): void {
      if (destroyed) return;
      // A repeat leaves the rows standing, with their scroll position and focus.
      const inputs = JSON.stringify([drafts, targets]);
      if (scene === modelScene && inputs === modelInputs) return;
      modelInputs = null;
      const focusedKey = [...buttons].find(([, button]) => button === document.activeElement)?.[0];
      const focusedExpand = [...expansionButtons].find(([, button]) => button === document.activeElement)?.[0];
      model = buildModel(scene, drafts, targets);
      byKey = new Map(model.map((entry) => [entry.key, entry]));
      for (const key of expanded) if (!byKey.has(key)) expanded.delete(key);
      if (activeKey && !byKey.has(activeKey)) activeKey = null;
      if (open) {
        render();
        if (focusedKey) buttons.get(focusedKey)?.focus();
        if (focusedExpand) expansionButtons.get(focusedExpand)?.focus();
        if (previewKey) preview(byKey.get(previewKey) ?? null);
      }
      modelScene = scene;
      modelInputs = inputs;
    },
    focusFind(): void {
      if (destroyed) return;
      if (document.activeElement === search) showFind();
      else search.focus();
      search.select();
    },
    onGraphEvent(event): void {
      switch (event.kind) {
        case "click-node":
        case "double-click-node":
        case "blank-click":
        case "click-region":
        case "click-hierarchy":
          if (open) close();
          break;
      }
    },
    close,
    isOpen: () => open,
    destroy(): void {
      if (destroyed) return;
      close();
      destroyed = true;
      for (const remove of listeners) remove();
      style.remove();
      panel.replaceChildren();
      for (const attribute of ["role", "aria-autocomplete", "aria-controls", "aria-expanded", "aria-activedescendant"]) search.removeAttribute(attribute);
      outlineToggle.removeAttribute("aria-controls");
      outlineToggle.setAttribute("aria-expanded", "false");
    },
  };
}
