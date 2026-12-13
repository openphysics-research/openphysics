import { operationGlyph, sharingIcon as icon, type SharingIcon as HomeIcon } from "./icons";
import { compareRows, edgeRoles, fullAncestry, fullAncestryIncomplete, laneKey, layoutLineage, LINEAGE_ROW_HEIGHT, traceAncestry, type LineageRow, type EdgeRole, type HomeState, type HomeDiff, type HomeDiffEntry, type HomeDisposition, type LineageEdge } from "./lineage";
import { diffEntryId, diffKinds, type DiffKind } from "../../sharingDiff";
import { fillText, sharingFieldLabel, SHARING_TEXT as T } from "../../sharingModel";
import { renderReaderInto } from "../graph/reader";
import { renderTexInto, splitTex, type KatexLike } from "../graph/tex";

export interface HomeCallbacks {
  post(message: Record<string, unknown>): void;
  select?(id: string): void;
  getState?(): Record<string, unknown> | undefined;
  setState?(state: Record<string, unknown>): void;
}
const esc = (value: unknown): string => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[c]!));
const title = (row: LineageRow): string => row.note?.label || `Checkpoint ${row.checkpoint_id.slice(0, 12)}`;
const byline = (row: LineageRow): string => row.locally_published ? `You, as ${row.collaborator_name || "unknown"}` : row.collaborator_name || "Unknown collaborator";
const when = (value: string | null): string => value && Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString() : "Date unknown";
const shortDate = new Intl.DateTimeFormat(undefined, {month: "short", day: "numeric"});
const detailDate = new Intl.DateTimeFormat(undefined, {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"});
const initial = (name: string, fallback: string) => Array.from(name.split("·").at(-1)!.trim())[0]?.toUpperCase() || fallback;
const laneClass = (index: number) => `lane-${Math.min(index, 4)}`;
const arrivalLabel = (arrival: string) => ({arriving: "Arriving", invalid: "Invalid", unsupported: "Unsupported"})[arrival] || "Unavailable";
const pendingLabel = (pending: {research_published: boolean; kind: string}) => pending.research_published ? T.draftScopeRemaining : pending.kind === "units" ? T.draftCarried : T.draftPull;
const pendingHelp = (pending: {research_published: boolean; kind: string}) => pending.research_published ? T.draftScopeRemainingHelp : pending.kind === "units" ? T.draftCarriedHelp : T.draftPullHelp;
const draftSourceCount = (count: number) => count === 1 ? T.oneDraftSource : fillText(T.draftSourceCount, {count});
const roleLabel: Record<EdgeRole, string> = {base: T.lineageBuiltOn, considered: T.lineagePulled, carry: T.lineageCarried};
const laneHeight = 30;

const button = (act: string, text: string, id = "", extra = "", mark?: HomeIcon) => `<button type="button" data-home-act="${act}" data-id="${esc(id)}" ${extra}>${mark ? icon(mark) : ""}${esc(text)}</button>`;
const link = (act: string, text: string, id = "", mark?: HomeIcon, extra = "") => button(act, text, id, `class="sh-home-link" ${extra}`, mark);

export function relativeDate(value: string | null): string {
  const time = Date.parse(value || "");
  if (!Number.isFinite(time)) return "Date unknown";
  const date = new Date(time), now = new Date(), minutes = Math.floor((now.getTime() - time) / 60_000);
  if (minutes < 0) return shortDate.format(date);
  if (minutes === 0) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const localTime = date.toLocaleTimeString(undefined, {hour: "2-digit", minute: "2-digit"});
  if (date.toDateString() === now.toDateString()) return `today ${localTime}`;
  const days = Math.round((Date.UTC(now.getFullYear(), now.getMonth(), now.getDate()) - Date.UTC(date.getFullYear(), date.getMonth(), date.getDate())) / 86_400_000);
  if (days === 1) return `yesterday ${localTime}`;
  return days < 14 ? `${days} days ago` : shortDate.format(date);
}

function chip(text: string, tone = "", mark?: HomeIcon, help?: string): string {
  return `<span class="sh-home-chip ${tone}"${help ? ` title="${esc(help)}"` : ""}>${mark ? icon(mark) : ""}${esc(text)}</span>`;
}

const sectionHead = (heading: string, subtitle = "", action = "") =>
  `<div class="sh-home-section-head"><h3>${esc(heading)}</h3>${subtitle ? `<span>${esc(subtitle)}</span>` : ""}${action}</div>`;

function legendHtml(): string {
  const node = (state: string, circles: string) =>
    `<svg class="sh-home-node ${state}" viewBox="-11 -11 22 22" width="18" height="18" aria-hidden="true">${circles}</svg>`;
  const line = (roles: string) =>
    `<svg viewBox="0 0 26 10" width="26" height="10" aria-hidden="true"><path class="sh-home-edge ${roles}" d="M1 5H25"/></svg>`;
  const term = (symbol: string, label: string, explanation: string) => {
    const descriptionId = "sharing-key-" + label.replaceAll(" ", "-");
    return `<span role="term" tabindex="0" aria-label="${label}" aria-describedby="${descriptionId}" title="${esc(explanation)}">
      ${symbol}${label}<span role="tooltip" id="${descriptionId}">${esc(explanation)}</span></span>`;
  };
  const ring = '<circle class="disc" r="5.25"/>';
  const disc = '<circle class="disc" r="6"/>';
  return `<div class="sh-home-key" hidden>
    ${term(node("full", disc), T.lineageInHistory.toLowerCase(), T.lineageInHistoryHelp)}
    ${term(node("outside", ring), T.lineageOutsideHistory.toLowerCase(), T.lineageOutsideHistoryHelp)}
    ${term(node("arriving", ring), "arriving", "Some checkpoint files are missing, unreadable, or still syncing. You can use the checkpoint once they are ready.")}
    ${term(node("unavailable", ring), "unavailable", "OpenPhysics could not read this checkpoint, or some of the history needed to tell whether it belongs to your workspace is missing.")}
    ${term(node("base", `<circle class="anchor" r="9.5"/>${disc}`), "your base", "The checkpoint your workspace currently builds on. Move Base lets you choose a different starting point.")}
    <i aria-hidden="true"></i>
    ${term(line("base"), "built on", "The checkpoint at the lower end of this line was the starting point for the checkpoint or workspace above it.")}
    ${term(line("considered"), T.lineagePulled.toLowerCase(), T.draftPullHelp)}
    ${term(line("carry"), "carried", "Specific items were carried forward from this checkpoint. For example, Move Base can keep a result from the old base that your work still depends on.")}
    ${term(line("base draft"), "not yet pushed", "This line shows a source recorded in your workspace draft. A Push records the sources included in the new checkpoint.")}
  </div>`;
}

function dispositionHtml(unit: HomeDisposition): string {
  const substitutions = (unit.substitutions || []).map(item =>
    `<div>${esc(item.family)} ${esc(item.from_name || item.from)} → ${esc(item.to_name || item.to)}</div>`
  ).join("");
  const removals = (unit.removals || []).map(item =>
    `<div>${esc(item.family)} ${esc(item.name || item.id)}: ${esc(item.decision)}</div>`
  ).join("");
  return `<li>${esc(unit.family)} ${esc(unit.name || unit.id)}: ${esc(unit.disposition)}${substitutions}${removals}</li>`;
}

function provenanceHtml(entries: Array<LineageEdge & {units?: HomeDisposition[]}> | null | undefined, rows: LineageRow[]): string {
  return (entries || []).map(entry => {
    const roles = edgeRoles(entry).map(role => roleLabel[role]);
    const source = rows.find(row => row.checkpoint_id === entry.source);
    const sourceTitle = source ? title(source) : `Unavailable ${entry.source.slice(0, 12)}`;
    const sourceRef = source ? link("select", sourceTitle, entry.source) : esc(sourceTitle);
    const units = entry.units?.length ? `<ul>${entry.units.map(dispositionHtml).join("")}</ul>` : "";
    return `<li><span class="sh-home-reference-role">${esc(roles.join(" · "))}</span> ${sourceRef}${units}</li>`;
  }).join("");
}

/** Mount once: the host can put editable controls into either slot and retain
 * their focus, scroll position and unsent text across daemon updates. */
export function createSharingHome(container: HTMLElement, callbacks: HomeCallbacks) {
  const saved = (callbacks.getState?.()?.sharingHome || {}) as { dock?: string; right?: number; bottom?: number; selection?: Record<string, string> };
  let dock = ["auto", "right", "bottom"].includes(saved.dock || "") ? saved.dock! : "auto";
  const split = { right: Math.max(20, Math.min(80, saved.right || 46)), bottom: Math.max(20, Math.min(80, saved.bottom || 45)) };
  const selections = saved.selection || {};
  let state: HomeState | null = null, selected = "workspace", originId: string | null = null, highlightKey = "", selectionSeen = false, search = "", lane = "", trace = false;
  let showKey: boolean | undefined;
  let ghost: {target: string; role: EdgeRole} | null = null;
  let renderedStart = -1, graphFrame = 0, lastGraphKey = "", hiddenDirty = false;
  let cachedLayoutKey = "", cachedLayout: ReturnType<typeof layoutLineage> | null = null;
  function layout() {
    const key = JSON.stringify([state?.checkpoints, state?.draft, ghost]);
    if (!cachedLayout || key !== cachedLayoutKey) { cachedLayout = layoutLineage(state?.checkpoints || [], state?.draft || null, ghost); cachedLayoutKey = key; }
    return cachedLayout;
  }
  container.innerHTML = `<div class="sh-home-attention" role="status">
      </div>
      <div class="sh-home-layout">
      <section class="sh-home-lineage" aria-label="Lineage">
      <div class="sh-home-head">
      <strong>Lineage</strong>
      <label class="sh-home-search">
      ${icon("search")}
      <input class="sh-home-find" type="search" placeholder="Find a checkpoint" aria-label="Find a checkpoint">
      </label>
      ${link("compare", "Compare two…", "", "swap")}
      </div>
      <div class="sh-home-scroll">
      <div class="sh-home-lanes">
      </div>
      <div class="sh-home-rows">
      </div>
      </div>
      <div class="sh-home-foot" hidden>
      ${button("key", "Key", "", 'class="sh-home-toggle" aria-pressed="false"', "key")}
      ${legendHtml()}
      ${button("trace", "Trace ancestry", "", 'class="sh-home-toggle" aria-pressed="false" title="Dim everything outside the selected ancestry"', "trace")}
      <span class="sh-home-window-info" hidden></span>
      </div>
      </section>
      <div class="sh-home-divider" role="separator" tabindex="0" aria-label="Resize lineage" aria-valuemin="20" aria-valuemax="80" title="Drag to resize. Double-click to reset.">
      </div>
      <section class="sh-home-detail" aria-label="Selected detail">
      <div class="sh-home-detailbar">
      <select class="sh-home-dock" aria-label="Detail position" title="Detail position">
      <option value="auto">Auto</option>
      <option value="right">Right</option>
      <option value="bottom">Bottom</option>
      </select>
      ${icon("chevron")}
      </div>
      <div class="sh-home-detail-scroll">
      <div class="sh-home-detail-body">
      </div>
      <div class="sh-home-workspace-draft-slot">
      </div>
      <div class="sh-home-checkpoint-slot">
      </div>
      </div>
      <div class="sh-home-workspace-publish-slot">
      </div>
      </section>
      </div>`;
  const get = <T extends Element>(selector: string): T => container.querySelector<T>(selector)!;
  const workspaceDraftSlot = get<HTMLElement>(".sh-home-workspace-draft-slot");
  const workspacePublishSlot = get<HTMLElement>(".sh-home-workspace-publish-slot");
  const checkpointSlot = get<HTMLElement>(".sh-home-checkpoint-slot");
  const scroll = get<HTMLElement>(".sh-home-scroll"), detailScroll = get<HTMLElement>(".sh-home-detail-scroll");
  const find = get<HTMLInputElement>(".sh-home-find"), dockSelect = get<HTMLSelectElement>(".sh-home-dock"), divider = get<HTMLElement>(".sh-home-divider");
  const layoutEl = get<HTMLElement>(".sh-home-layout");
  const footer = get<HTMLElement>(".sh-home-foot");
  const legend = get<HTMLElement>(".sh-home-key");
  const keyToggle = get<HTMLButtonElement>('[data-home-act="key"]');
  const traceToggle = get<HTMLButtonElement>('[data-home-act="trace"]');
  const rowRange = get<HTMLElement>(".sh-home-window-info");
  legend.addEventListener("keydown", event => {
    if (event.key === "Escape") keyToggle.focus({preventScroll: true});
  });
  const katex = () => (window as unknown as {katex?: KatexLike}).katex || null;
  function save() { callbacks.setState?.({ ...(callbacks.getState?.() || {}), sharingHome: {dock, ...split, selection: selections} }); }
  function currentDock(): "right" | "bottom" {
    if (dock !== "auto") return dock as "right" | "bottom";
    const width = container.clientWidth || window.innerWidth, height = container.clientHeight || window.innerHeight;
    return width >= 820 || (width >= 580 && height < 720) ? "right" : "bottom";
  }
  function keyVisible(): boolean {
    return showKey ?? (currentDock() === "right" && (container.clientWidth || window.innerWidth) >= 900);
  }
  function size() {
    const side = currentDock(), value = split[side];
    layoutEl.dataset.dock = side; layoutEl.style.setProperty("--sh-home-split", `${value}%`);
    divider.setAttribute("aria-orientation", side === "right" ? "vertical" : "horizontal");
    divider.setAttribute("aria-valuenow", String(value)); divider.setAttribute("aria-valuetext", `${value}% lineage`);
    dockSelect.value = dock;
  }
  function choose(id: string) {
    if (selected === id) return;
    selected = id; selectionSeen = id !== "workspace"; if (originId) selections[originId] = id; save();
    callbacks.select?.(id); detailScroll.scrollTop = 0; render();
  }
  function setSplit(value: number) { const side = currentDock(); split[side] = Math.max(20, Math.min(80, Math.round(value))); size(); save(); }
  divider.addEventListener("keydown", ev => {
    const side = currentDock(), delta = ev.key === (side === "right" ? "ArrowRight" : "ArrowDown") ? 2 : ev.key === (side === "right" ? "ArrowLeft" : "ArrowUp") ? -2 : 0;
    if (delta) { ev.preventDefault(); setSplit(split[side] + delta); }
    else if (ev.key === "Home" || ev.key === "End") { ev.preventDefault(); setSplit(ev.key === "Home" ? 20 : 80); }
  });
  divider.addEventListener("dblclick", () => setSplit(currentDock() === "right" ? 46 : 45));
  divider.addEventListener("pointerdown", ev => {
    ev.preventDefault(); divider.focus({preventScroll: true}); divider.setPointerCapture?.(ev.pointerId);
    const move = (event: PointerEvent) => { const box = layoutEl.getBoundingClientRect(), side = currentDock(); setSplit(side === "right" ? (event.clientX - box.left) / box.width * 100 : (event.clientY - box.top) / box.height * 100); };
    const end = () => { divider.removeEventListener("pointermove", move); divider.removeEventListener("pointerup", end); divider.removeEventListener("pointercancel", end); };
    divider.addEventListener("pointermove", move); divider.addEventListener("pointerup", end); divider.addEventListener("pointercancel", end);
  });
  const resize = () => {
    if (container.hidden) return;
    size();
    const key = container.querySelector(".sh-home-foot button[data-home-act=key]");
    if (key && key.getAttribute("aria-pressed") !== String(keyVisible())) renderGraph();
  };
  dockSelect.addEventListener("change", () => { dock = dockSelect.value; resize(); save(); });
  find.addEventListener("input", () => { search = find.value; renderGraph(); });
  window.addEventListener("resize", resize);
  if (typeof ResizeObserver === "function") new ResizeObserver(resize).observe(container);
  scroll.addEventListener("scroll", () => {
    if (!state || state.checkpoints.length < 300 || graphFrame) return;
    graphFrame = window.requestAnimationFrame(() => { graphFrame = 0; if (windowStart() !== renderedStart) renderGraph(true); });
  });
  function windowStart() { return Math.max(0, Math.floor(Math.max(0, scroll.scrollTop - laneHeight) / LINEAGE_ROW_HEIGHT) - 30); }

  function renderAttention() {
    if (!state) return;
    const origin = state.origins.find(o => o.origin_id === state!.selected), rows = state.checkpoints, draft = state.draft;
    const target = get<HTMLElement>(".sh-home-attention");
    let heading = "", body = "", action = "", tone = "";
    if (state.loadErrors?.origins) { heading = "Sharing is disconnected."; body = state.loadErrors.origins; tone = "warning"; }
    else if (!origin) { heading = "Choose a share folder to see its lineage."; tone = "calm"; }
    else if (!origin.available) { heading = `Cannot find “${origin.label}”.`; body = `The local draft is retained. ${origin.folder || "No folder is bound."}`; action = button("rebind", "Locate folder…", "", "", "folder"); tone = "warning"; }
    else if (state.attempts?.length) { const a = state.attempts[0]; heading = a.state === "published" ? "Checkpoint written. Finish recording this Push." : "A confirmed Push needs to finish."; body = a.detail || "Retry resumes the same attempt."; action = button("retry", "Retry Push", a.attempt_id); tone = "warning"; }
    else if (state.loadErrors?.checkpoints) { heading = "History is unavailable."; body = state.loadErrors.checkpoints; tone = "warning"; }
    else {
      const complete = rows.filter(r => r.arrival === "complete").sort(compareRows);
      const fresh = complete.filter(r => (state!.attentionIds || []).includes(r.checkpoint_id));
      if (draft && !draft.base && complete.length) { heading = "Choose a starting checkpoint."; body = "Your workspace has no base in this folder. Move Base reviews carried contributions."; action = button("select", "Show the newest", complete[0].checkpoint_id); }
      else if (rows.length && !complete.length) { heading = "No checkpoint is ready to use."; body = "Select a row to read its discovery status."; tone = "warning"; }
      else if (!rows.length) { heading = "This folder has no checkpoints yet."; body = "Push a checkpoint from your workspace."; action = button("select", "Push…", "workspace"); }
      else if (fresh.length) {
        const newest = fresh[0], time = newest.created_at && Number.isFinite(Date.parse(newest.created_at)) ? ` ${relativeDate(newest.created_at)}` : "";
        heading = `${byline(newest)} pushed “${title(newest)}”${time}.`;
        body = fresh.length > 1 ? `${fresh.length} checkpoints are waiting in this folder.` : "Review the checkpoint to see what a Pull would bring into your workspace.";
        action = button("select", "Review checkpoint", newest.checkpoint_id);
      }
      else if (draft?.pending_sources.length) { heading = `${draftSourceCount(draft.pending_sources.length)}.`; body = T.draftSourcePrompt; action = button("select", "Open workspace", "workspace", 'class="secondary"'); tone = "calm"; }
      else if (state.attentionIds == null) { heading = "Checkpoint notifications are unavailable."; body = "You can still inspect the history."; tone = "calm"; }
      else { heading = "No new checkpoint notifications."; body = "Compare your workspace or prepare a Push."; tone = "calm"; }
    }
    target.dataset.tone = tone;
    target.innerHTML = `<div>
      <strong>${esc(heading)}</strong>
      <div>${esc(body)}</div>
      </div>${action}`;
    if (state.busy || state.resolvingAnswers) target.querySelectorAll<HTMLButtonElement>('button:not([data-home-act="select"]):not([data-home-act="copy-id"])').forEach(b => { b.disabled = true; });
  }
  function renderGraph(onlyWindow = false) {
    if (!state) return;
    const focusedControl = document.activeElement as HTMLElement | null;
    const focusedAction = focusedControl?.closest(".sh-home-lanes")
      ? {action: focusedControl.dataset.homeAct, id: focusedControl.dataset.id} : null;
    const rows = state.checkpoints;
    const byId = new Map(rows.map(row => [row.checkpoint_id, row]));
    const draft = state.draft;
    const graph = layout();
    const full = fullAncestry(rows, draft);
    const incomplete = fullAncestryIncomplete(rows, draft);
    updateCompareButton();
    const traced = trace ? traceAncestry(rows, draft, selected) : null, needle = search.trim().toLowerCase();
    const dim = (id: string, text: string, key: string) => !!((needle && !text.toLowerCase().includes(needle)) || (lane && lane !== key) || (traced && !traced.has(id)));
    const dimIds = new Set<string>();
    if (dim("workspace", "your workspace", "workspace")) dimIds.add("workspace");
    for (const row of rows) if (dim(row.checkpoint_id, `${title(row)} ${byline(row)} ${row.note?.message || ""} ${row.checkpoint_id}`, laneKey(row))) dimIds.add(row.checkpoint_id);
    const newIds = new Set(state.attentionIds || []);
    const fresh = graph.ordered.filter(row => row.arrival === "complete" && newIds.has(row.checkpoint_id));
    const heads = graph.lanes.map((key, i) => {
      const name = i ? key.slice(5) : state!.collaboratorName || "";
      const label = `Highlight ${i ? name : name ? `your workspace (${name})` : "your workspace"}`;
      return button("lane", initial(name, i ? "?" : "•"), key, `class="sh-home-lane ${laneClass(i)} ${lane === key ? "on" : ""}" style="left:${graph.lanePositions[i] - 10}px" aria-pressed="${lane === key}" aria-label="${esc(label)}" title="${esc(label)}"`);
    }).join("");
    const lanesHost = get<HTMLElement>(".sh-home-lanes");
    lanesHost.style.minWidth = `${graph.width + 220}px`;
    lanesHost.innerHTML = `<div>${heads}<span class="sh-home-jumps" style="margin-left:${graph.width + 2}px"><span>Go to</span> ${link("jump", "You", "workspace")}${draft?.base && byId.has(draft.base.checkpoint_id) ? link("jump", "Base", draft.base.checkpoint_id) : ""}${fresh.length ? link("jump", fresh.length > 1 ? `New · ${fresh.length}` : "New", fresh[0].checkpoint_id) : ""}</span>
      </div>`;
    const sealed = new Set((state.pushPreview?.manifest?.provenance || []).flatMap(e => edgeRoles(e).map(role => `${role}:${e.source}`)));
    const paintOrder = {carry: 0, considered: 1, base: 2};
    const paths = onlyWindow ? "" : [...graph.drawable].sort((a, b) => Number(!!a.ghost) - Number(!!b.ghost) || paintOrder[a.role] - paintOrder[b.role]).map(e => {
      const laneIndex = graph.positions.get(e.role === "base" ? e.child : e.source)!.lane;
      const dimmed = !e.ghost && (dimIds.has(e.child) || dimIds.has(e.source)) ? "dim" : "";
      const sealing = e.draft && sealed.has(`${e.role}:${e.source}`) ? "sealing" : "";
      const leaving = ghost?.role === "base" && e.draft && e.role === "base" && ghost.target !== e.source ? "leaving" : "";
      const arriving = e.child !== "workspace" && byId.get(e.child)?.arrival !== "complete" ? "arriving" : "";
      const lit = e.child === selected || e.source === selected ? "lit" : "";
      return `<path class="sh-home-edge ${laneClass(laneIndex)} ${e.role} ${e.draft ? "draft" : ""} ${e.ghost ? "ghost" : ""} ${dimmed} ${sealing} ${leaving} ${arriving} ${lit}" d="${e.path}"/>`;
    }).join("");
    const nodes = onlyWindow ? "" : ["workspace", ...graph.ordered.map(r => r.checkpoint_id)].map(id => {
      const position = graph.positions.get(id)!;
      const row = byId.get(id);
      const dimmed = dimIds.has(id) ? "dim" : "";
      const selectedClass = selected === id ? "selected" : "";
      const focus = '<circle class="focus" r="12.5"/>';
      const at = `transform="translate(${position.x} ${position.y})"`;
      if (id === "workspace") {
        return `<g class="sh-home-node workspace ${laneClass(position.lane)} ${selectedClass} ${dimmed} ${sealed.size ? "sealing" : ""}" ${at}>
          <circle class="halo" r="14"/>${focus}<circle class="ring" r="7.5"/><circle class="core" r="2.5"/>
        </g>`;
      }
      const nodeState = row?.arrival === "arriving" ? "arriving" : row?.arrival !== "complete" ? "unavailable"
        : draft?.base?.checkpoint_id === id ? "base" : full.has(id) ? "full" : incomplete ? "unknown" : "outside";
      return `<g class="sh-home-node ${laneClass(position.lane)} ${nodeState} ${selectedClass} ${dimmed}" ${at}>
        ${focus}${nodeState === "base" ? '<circle class="anchor" r="9.5"/>' : ""}<circle class="disc" r="${nodeState === "base" || nodeState === "full" ? 6 : 5.25}"/>
      </g>`;
    }).join("");
    const rowHtml = (id: string, row?: LineageRow) => {
      const pending = draft?.pending_sources.filter(p => p.source === id) || [];
      const unread = row?.arrival === "complete" && newIds.has(id);
      const chips = row ? [
        draft?.base?.checkpoint_id === id ? chip("Your base", "base", "anchor") : "",
        ...pending.map(p => chip(pendingLabel(p), "pending", undefined, pendingHelp(p))),
        unread ? chip("New", "new") : "",
        row.arrival === "complete" ? "" : chip(arrivalLabel(row.arrival)),
        row.database_modified ? chip("Modified database") : "",
      ].join("") : "";
      const ancestry = row?.arrival === "complete" ? (full.has(id) ? T.lineageInHistoryHelp : incomplete ? T.lineageUnknownHelp : T.lineageOutsideHistoryHelp) : "";
      const sourceName = (source: string) => byId.get(source)?.note?.label || source.slice(0, 12);
      let sources: string;
      if (row) {
        sources = row.source_edges == null ? "Source history unavailable"
          : row.source_edges.map(e => `${edgeRoles(e).map(role => roleLabel[role]).join(" and ")} ${sourceName(e.source)}`).join(". ");
      } else if (draft) {
        sources = [draft.base ? `${T.draftBase} ${sourceName(draft.base.checkpoint_id)}` : "",
          ...draft.pending_sources.map(p => `${sourceName(p.source)}. ${pendingLabel(p)}`),
        ].filter(Boolean).join(". ");
      } else {
        sources = "";
      }
      const workspaceSummary = !draft ? T.draftUnavailable
        : draft.pending_sources.length ? draftSourceCount(draft.pending_sources.length)
        : draft.base ? "" : T.draftNoBase;
      const sub = row ? `<span class="sh-home-by">${esc(row.locally_published ? "You" : byline(row))}</span> · <span title="${esc(when(row.created_at))}">${esc(relativeDate(row.created_at))}</span>${row.note?.message ? ` — <span class="sh-home-row-message">${esc(row.note.message)}</span>` : ""}` : esc(workspaceSummary);
      return `<button type="button" class="sh-home-row ${row ? row.arrival === "complete" ? "" : "unavailable" : "workspace"} ${unread ? "unread" : ""} ${selected === id ? "selected" : ""} ${dimIds.has(id) ? "dim" : ""}" data-home-act="select" data-id="${esc(id)}" aria-pressed="${selected === id}" style="padding-left:${graph.width + 2}px">
      <span class="sh-home-row-copy">
      <span class="sh-home-row-title">${esc(row ? title(row) : "Your workspace")}</span>
      ${sub ? `<small>${sub}</small>` : ""}
      <span class="sh-home-sr">${esc(ancestry)} ${esc(sources)}</span>
      </span>
      ${chips ? `<span class="sh-home-chips">${chips}</span>` : ""}
      </button>`;
    };
    const rowsHost = get<HTMLElement>(".sh-home-rows"), focusedRow = (document.activeElement as HTMLElement | null)?.closest<HTMLElement>(".sh-home-row")?.dataset.id;
    const allRows = [{id: "workspace", row: undefined as LineageRow | undefined}, ...graph.ordered.map(row => ({id: row.checkpoint_id, row}))];
    const start = allRows.length > 300 ? windowStart() : 0;
    const end = allRows.length > 300 ? Math.min(allRows.length, start + Math.ceil((scroll.clientHeight || 600) / LINEAGE_ROW_HEIGHT) + 60) : allRows.length;
    renderedStart = start;
    if (!onlyWindow || !rowsHost.querySelector(".sh-home-row-window")) rowsHost.innerHTML = `<div style="min-width:${graph.width + 220}px">
      <svg aria-hidden="true" class="sh-home-svg" width="${graph.width}" height="${graph.height}">${paths}${nodes}</svg>
      <div class="sh-home-row-window">
      </div>
      </div>`;
    rowsHost.querySelector(".sh-home-row-window")!.innerHTML = `<div aria-hidden="true" style="height:${start * LINEAGE_ROW_HEIGHT}px">
      </div>${allRows.slice(start, end).map(({id, row}) => rowHtml(id, row)).join("")}<div aria-hidden="true" style="height:${(allRows.length - end) * LINEAGE_ROW_HEIGHT}px">
      </div>`;
    const math = katex();
    if (math) for (const message of rowsHost.querySelectorAll<HTMLElement>(".sh-home-row-message")) {
      const text = message.textContent || "", options = {orphanTolerant: false};
      if (splitTex(text, options).every(segment => segment.kind !== "code" && !segment.display)) renderTexInto(message, text, math, options);
    }
    if (focusedRow) [...rowsHost.querySelectorAll<HTMLElement>(".sh-home-row")].find(r => r.dataset.id === focusedRow)?.focus({preventScroll: true});
    const keyOpen = keyVisible();
    footer.hidden = false;
    if (!keyOpen && legend.contains(document.activeElement)) keyToggle.focus({preventScroll: true});
    legend.hidden = !keyOpen;
    keyToggle.setAttribute("aria-pressed", String(keyOpen));
    traceToggle.setAttribute("aria-pressed", String(trace));
    rowRange.hidden = allRows.length <= 300;
    rowRange.textContent = rowRange.hidden ? "" : `Rows ${start + 1}–${end} of ${allRows.length}; scroll for more.`;
    if (focusedAction?.action) {
      [...container.querySelectorAll<HTMLElement>("[data-home-act]")]
        .find(item => item.dataset.homeAct === focusedAction.action && item.dataset.id === focusedAction.id)
        ?.focus({preventScroll: true});
    }
  }
  function updateCompareButton() {
    if (!state) return;
    const origin = state.origins.find(item => item.origin_id === state!.selected);
    const available = origin?.available && !state.loadErrors?.origins && !state.loadErrors?.checkpoints;
    get<HTMLButtonElement>('[data-home-act="compare"]').disabled =
      !available || !!state.busy || !!state.resolvingAnswers || !state.checkpoints.some(row => row.arrival === "complete");
  }
  function diffSummary(diff: HomeDiff | undefined, summary: "workspace" | "base", error?: string): string {
    if (error) return `<p class="sh-home-warning">${esc(error)}</p>`;
    if (!diff) return `<p class="sh-home-muted">Comparison is loading or unavailable.</p>`;
    const families = Object.entries(diff.families || {});
    const entries = families.flatMap(([family, f]) => diffKinds.flatMap(kind => (f[kind] || []).map(entry => ({family, kind, entry}))));
    const omitted = families.filter(([, f]) => f.coverage !== "compared");
    const kinds = {
      changed: {mark: "pencil", comparison: "differ", change: "edited"},
      added: {mark: "plus", comparison: "only in this checkpoint", change: "added"},
      removed: {mark: "minus", comparison: "only in your workspace", change: "removed"},
    } as const;
    const unitButton = ({family, entry, kind}: {family: string; entry: HomeDiffEntry; kind: DiffKind}) => {
      const name = entry.name || entry.path || entry.id || "";
      return button("inspect-diff", name || family, "", `class="sh-home-unit" data-left="${esc(diff.left)}" data-right="${esc(diff.right)}" data-family="${esc(entry.family || family)}" data-unit="${esc(diffEntryId(entry))}" data-state="${kind}" data-name="${esc(name)}"`);
    };
    const mark = (kind: DiffKind) => `<span class="sh-home-mark ${kind}">${icon(kinds[kind].mark)}</span>`;
    const totals = {changed: 0, added: 0, removed: 0};
    for (const {kind} of entries) totals[kind]++;
    const warning = diff.database_warning ? `<p class="sh-home-warning">${esc(diff.database_warning)}</p>` : "";
    const coverage = omitted.length ? `<p class="sh-home-muted">${omitted.length} ${omitted.length === 1 ? "family is" : "families are"} outside the compared scope. Open Diff for coverage.</p>` : "";
    if (!entries.length) return `${warning}<p class="sh-home-muted">No differences among the compared families.</p>${coverage}`;
    if (summary === "workspace") {
      const buckets = diffKinds.filter(kind => totals[kind]).map(kind => {
        const units = entries.filter(entry => entry.kind === kind).slice(0, 3).map(unitButton).join(" ");
        return `<li>${mark(kind)}<span><b>${totals[kind]}</b> ${kinds[kind].comparison} <span class="sh-home-bucket-names">${units}</span></span></li>`;
      }).join("");
      return `${warning}<ul class="sh-home-buckets">${buckets}</ul>${coverage}`;
    }
    const totalsHtml = (["added", "changed", "removed"] as const).map(kind => `<span><b>${totals[kind]}</b> ${kinds[kind].change}</span>`).join("");
    const changes = entries.slice(0, 5).map(wrapper => {
      const fields = (wrapper.entry.fields || []).map(field => sharingFieldLabel(field, wrapper.entry.family || wrapper.family));
      return `<li>${mark(wrapper.kind)} ${unitButton(wrapper)} <span class="sh-home-muted">${esc(fields.join(", ") || kinds[wrapper.kind].change)}</span></li>`;
    }).join("");
    return `${warning}<div class="sh-home-counts">${totalsHtml}</div><ul class="sh-home-changes">${changes}</ul>${coverage}`;
  }
  function renderDetail() {
    if (!state) return;
    const origin = state.origins.find(o => o.origin_id === state!.selected), draft = state.draft;
    const row = state.checkpoints.find(r => r.checkpoint_id === selected), available = !!origin?.available && !state.loadErrors?.origins && !state.loadErrors?.checkpoints;
    const body = get<HTMLElement>(".sh-home-detail-body");
    const focused = body.contains(document.activeElement) ? (document.activeElement as HTMLElement) : null;
    const focusedData = focused?.dataset.homeAct ? Object.entries(focused.dataset) : null;
    const restoreFocus = () => {
      if (focusedData) [...body.querySelectorAll<HTMLElement>("[data-home-act]")]
        .find(el => focusedData.every(([key, value]) => el.dataset[key] === value))?.focus({preventScroll: true});
    };
    const outcome = state.outcomes?.checkpoints, running = state.busy && state.running?.zone === "checkpoints" && (!state.running.row || state.running.row === selected);
    const outcomeHtml = outcome && (!outcome.row || outcome.row === selected || selected === "workspace") ? [...(outcome.errors || []).map(s => `<div class="sh-home-warning">${esc(s)}</div>`), ...(outcome.warnings || []).map(s => `<div class="sh-home-warning">${esc(s)}</div>`), outcome.notice ? `<div>${esc(outcome.notice)}</div>` : ""].join("") : "";
    const actionStatus = `<div data-home-progress role="status">${running ? esc(state.progressLine || "Working…") : ""}</div>
      <div data-home-outcome role="status">${outcomeHtml}</div>`;
    workspaceDraftSlot.hidden = workspacePublishSlot.hidden = selected !== "workspace"; checkpointSlot.hidden = selected === "workspace";
    if (!row) {
      body.innerHTML = selected !== "workspace"
        ? `<h2>Checkpoint unavailable</h2>
      <p class="sh-home-muted">${esc(selected.slice(0, 12))} is not in the loaded history.</p>${button("select", "Open workspace", "workspace")}${actionStatus}`
        : `<div class="sh-home-title lane-0">
      <span class="sh-home-avatar open" aria-hidden="true">${esc(initial(state.collaboratorName || "", "•"))}</span>
      <div>
      <h2>Your workspace</h2>
      <p class="sh-home-byline">${esc(origin ? `Your workspace in “${origin.label}”.` : "Choose a share folder.")}</p>
      </div>
      </div>${actionStatus}`;
      restoreFocus();
      return;
    }
    const pending = (draft?.pending_sources || []).filter(p => p.source === row.checkpoint_id);
    const inAncestry = fullAncestry(state.checkpoints, draft).has(row.checkpoint_id);
    const isBase = draft?.base?.checkpoint_id === row.checkpoint_id;
    const flags = [
      isBase ? chip("Your base", "base", "anchor") : "",
      ...pending.map(p => chip(pendingLabel(p), "pending", undefined, pendingHelp(p))),
      !isBase && !pending.length && inAncestry ? chip(T.lineageInHistory, "", undefined, T.lineageInHistoryHelp) : "",
      row.arrival === "complete" && !inAncestry && fullAncestryIncomplete(state.checkpoints, draft) ? chip(T.lineageUnknown, "", undefined, T.lineageUnknownHelp) : "",
      (state.attentionIds || []).includes(row.checkpoint_id) && row.arrival === "complete" ? chip("New", "new") : "",
      row.arrival !== "complete" ? chip(arrivalLabel(row.arrival)) : "",
    ].join("");
    const authors = (["label", "message"] as const).map(field => {
      const at = row.note?.[`${field}_changed_at`], by = row.note?.[`${field}_changed_by`];
      if ((!at && !by) || (at === row.created_at && by === row.collaborator_name)) return "";
      return `<div class="sh-home-muted">${field === "label" ? "Title" : "Message"} ${row.note[field] ? "set" : "cleared"} by ${esc(by || "unknown editor")} · ${esc(when(at || null))}</div>`;
    }).join("");
    const noteAction = available ? link("note", "Edit title and message…", row.checkpoint_id, "pencil") : "";
    let content = "";
    if (!available || row.arrival !== "complete") content = `<section>
      ${sectionHead(!available ? "Last known checkpoint" : arrivalLabel(row.arrival))}
      <p>${esc(!available ? "Reconnect to the folder to inspect this checkpoint." : row.detail || "No discovery detail available.")}</p>${noteAction}</section>`;
    else {
      const compare = state.comparison?.checkpoint === row.checkpoint_id ? state.comparison : null;
      const read = state.provenance?.[row.checkpoint_id];
      const provenance = Array.isArray(read) ? read : row.source_edges;
      const refs = provenanceHtml(provenance, state.checkpoints);
      // The selected manifest supplies the same roles when talking to an older
      // daemon that has no listing projection. It does not fill other rows.
      const base = provenance?.find(e => edgeRoles(e).includes("base"));
      const baseRow = base && state.checkpoints.find(r => r.checkpoint_id === base.source);
      const changes = base && baseRow?.arrival === "complete" ? `<section>
      ${sectionHead("What changed", `since ${title(baseRow)}`, link("diff-base", "Open Diff", row.checkpoint_id, "swap", `data-base="${esc(base.source)}"`))}${diffSummary(compare?.base, "base", compare?.errors?.base)}${compare?.excerpt ? `<blockquote class="sh-home-excerpt">
      <code>${esc(compare.excerpt.name)}</code>
      <div data-home-excerpt>
      </div>
      </blockquote>` : ""}${compare?.excerptError ? `<p class="sh-home-warning">${esc(compare.excerptError)}</p>` : ""}</section>` : `<section>
      ${sectionHead("What changed")}
      <p class="sh-home-muted">${provenance == null ? "Provenance is unavailable." : base ? "The adopted base is unavailable." : "This checkpoint has no recorded base."}</p>
      </section>`;
      const hasBase = !!draft?.base;
      const operation = (kind: "pull" | "move", primary: boolean, name: string, description: string, label: string) =>
        `<div class="sh-home-operation ${primary ? "primary" : ""}">${operationGlyph(kind)}<div><strong>${name}</strong><p>${description}</p></div>${button(kind, label, row.checkpoint_id, primary ? "" : 'class="secondary"')}</div>`;
      const pullCard = operation("pull", hasBase, "Pull", "Review this source and choose how its work joins yours.", "Review and Pull");
      const moveCard = operation("move", !hasBase, "Move Base", "Adopt this checkpoint as your base. Review the local contributions carried into it.", hasBase ? "Preview Move Base" : "Start from here");
      const revisit = link("revisit", "Revisit decisions", row.checkpoint_id, "revisit");
      content = `<section>
      ${sectionHead("Compared with your workspace", "", link("diff", "Open Diff", row.checkpoint_id, "swap"))}${diffSummary(compare?.workspace, "workspace", compare?.errors?.workspace)}</section>
      <section>
      ${sectionHead(hasBase ? "Use this checkpoint" : "Choose a starting point")}<div class="sh-home-operations">${hasBase ? pullCard + moveCard : moveCard + pullCard}${inAncestry || pending.length ? revisit : ""}</div></section>${changes}<section>
      ${sectionHead(T.draftHeading)}${read && !Array.isArray(read) ? `<p class="sh-home-warning">${esc(read.error)}</p>` : ""}${refs ? `<ul class="sh-home-references">${refs}</ul>` : `<p class="sh-home-muted">${provenance == null ? "Source history is unavailable." : "No recorded sources."}</p>`}</section>
      <div class="sh-home-actions">${link("browse", "Browse contents", row.checkpoint_id, "eye")} ${noteAction} ${inAncestry || pending.length ? "" : revisit} ${origin?.audience === "personal" ? link("restore", "Restore a fresh workspace…", row.checkpoint_id, "download") : ""}</div>`;
    }
    const avatarLane = layout().positions.get(row.checkpoint_id)?.lane ?? 0;
    const time = row.created_at && Number.isFinite(Date.parse(row.created_at)) ? detailDate.format(new Date(row.created_at)) : "Date unknown";
    body.innerHTML = `<div class="sh-home-title ${laneClass(avatarLane)}">
      <span class="sh-home-avatar" aria-hidden="true">${esc(initial(row.collaborator_name || "", "?"))}</span>
      <div>
      <h2>${esc(title(row))}</h2>
      <p class="sh-home-byline">${esc(byline(row))} · <span title="${esc(when(row.created_at))}">${esc(time)}</span> · <button type="button" class="sh-home-id" data-home-act="copy-id" data-id="${esc(row.checkpoint_id)}" title="${esc(T.copyFullId)}\n${esc(row.checkpoint_id)}" aria-label="${esc(T.copyFullId)} ${esc(row.checkpoint_id)}">${esc(row.checkpoint_id.slice(0, 12))}</button>
      </p>
      ${row.note?.message ? `<div class="sh-home-message">${esc(row.note.message)}</div>` : ""}${authors}
      </div>
      </div>${flags ? `<div class="sh-home-chips">${flags}</div>` : ""}${row.database_modified ? `<p class="sh-home-warning">${esc(row.database_warning || "The checkpoint database has been modified.")}</p>` : ""}${actionStatus}${content}
      ${row.created_with || row.scope ? `<div class="sh-home-checkpoint-meta sh-home-muted">${row.created_with ? `<div>Pushed with engine ${esc(row.created_with.backend)}${row.created_with.frontend ? `, extension ${esc(row.created_with.frontend)}` : ""}</div>` : ""}${row.scope ? `<div>${esc(row.scope.map(key => T.scopeKeys[key as keyof typeof T.scopeKeys] ?? key).join(", ") || T.researchOnly)}</div>` : ""}</div>` : ""}`;
    const excerpt = state.comparison?.checkpoint === row.checkpoint_id ? state.comparison.excerpt : undefined;
    const excerptHost = body.querySelector<HTMLElement>("[data-home-excerpt]");
    const message = body.querySelector<HTMLElement>(".sh-home-message"), math = katex();
    if (math && message && row.note?.message) renderTexInto(message, row.note.message, math, {orphanTolerant: false});
    if (excerpt && excerptHost) {
      if (["content", "description", "statement", "summary", "feedback", "reason", "text"].includes(excerpt.field || "")) renderReaderInto(excerptHost, excerpt.payload, math);
      else { const pre = document.createElement("pre"); pre.textContent = excerpt.payload; excerptHost.appendChild(pre); }
    }
    if (state.busy || state.resolvingAnswers) body.querySelectorAll<HTMLButtonElement>('button:not([data-home-act="select"]):not([data-home-act="copy-id"])').forEach(b => { b.disabled = true; });
    restoreFocus();
  }
  function graphKey(): string { return state ? JSON.stringify([state.selected, state.collaboratorName, state.checkpoints, state.draft, state.attentionIds, state.pushPreview?.manifest?.provenance, selected]) : ""; }
  function render() { if (!state) return; renderAttention(); size(); renderGraph(); lastGraphKey = graphKey(); renderDetail(); }
  container.addEventListener("click", event => {
    const el = (event.target as Element).closest<HTMLElement>("[data-home-act]"); if (!el || !state) return;
    const act = el.dataset.homeAct, id = el.dataset.id || "";
    if (act === "copy-id") {
      if (state.checkpoints.some(row => row.checkpoint_id === id)) callbacks.post({type: "copy_checkpoint_id", checkpoint: id});
      return;
    }
    if (act === "select" || act === "jump") {
      if (id !== "workspace" && !state.checkpoints.some(r => r.checkpoint_id === id)) return;
      if (act === "jump") {
        scroll.scrollTop = layout().positions.get(id)!.row * LINEAGE_ROW_HEIGHT;
        if (selected === id) renderGraph();
      }
      choose(id);
      if (act === "jump") [...container.querySelectorAll<HTMLElement>(".sh-home-row")].find(row => row.dataset.id === id)?.focus({preventScroll: true});
      return;
    }
    if (act === "lane") { lane = lane === id ? "" : id; renderGraph(); return; }
    if (act === "trace") { trace = !trace; renderGraph(); return; }
    if (act === "key") { showKey = !keyVisible(); renderGraph(); return; }
    if (state.busy || state.resolvingAnswers) return;
    if (act !== "rebind" && (!state.origins.find(o => o.origin_id === state!.selected)?.available || state.loadErrors?.origins || (act !== "retry" && state.loadErrors?.checkpoints))) return;
    if (act === "rebind") callbacks.post({type: "rebind", originId: state.selected});
    else if (act === "retry") callbacks.post({type: "retry_push", attemptId: id});
    else if (act === "pull" || act === "move" || act === "revisit") callbacks.post({type: act === "move" ? "move_base_preview" : "pull_preview", checkpoint: id, ...(act === "revisit" ? {revisit: true} : {})});
    else if (act === "compare") { const preferred = state.checkpoints.find(r => r.checkpoint_id === selected && r.arrival === "complete") || state.checkpoints.find(r => r.checkpoint_id === state!.draft?.base?.checkpoint_id && r.arrival === "complete") || state.checkpoints.find(r => r.arrival === "complete"); if (preferred) callbacks.post({type: "diff", left: "workspace", right: preferred.checkpoint_id}); }
    else if (act === "diff" || act === "diff-base") callbacks.post({type: "diff", left: act === "diff-base" ? el.dataset.base : "workspace", right: id});
    else if (act === "inspect-diff") callbacks.post({type: "inspect_diff_entry", left: el.dataset.left, right: el.dataset.right, family: el.dataset.family, id: el.dataset.unit, state: el.dataset.state, name: el.dataset.name});
    else if (["browse", "restore", "note"].includes(act || "")) callbacks.post({type: act === "note" ? "edit_note" : act, checkpoint: id});
  });
  container.addEventListener("pointerover", event => { const el = (event.target as Element).closest<HTMLElement>('[data-home-act="pull"], [data-home-act="move"]'); if (el && el.dataset.id) { ghost = {target: el.dataset.id, role: el.dataset.homeAct === "move" ? "base" : "considered"}; renderGraph(); } });
  container.addEventListener("pointerout", event => { const el = (event.target as Element).closest<HTMLElement>('[data-home-act="pull"], [data-home-act="move"]'); if (el && ghost) { ghost = null; renderGraph(); } });
  container.addEventListener("keydown", event => {
    const row = (event.target as Element).closest<HTMLElement>(".sh-home-row");
    if (!state || !row || !["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) return;
    event.preventDefault(); const graph = layout();
    const index = graph.positions.get(row.dataset.id || "")?.row ?? 0;
    const next = event.key === "Home" ? 0 : event.key === "End" ? graph.ordered.length : Math.max(0, Math.min(graph.ordered.length, index + (event.key === "ArrowDown" ? 1 : -1)));
    const id = next ? graph.ordered[next - 1].checkpoint_id : "workspace";
    scroll.scrollTop = Math.max(0, next * LINEAGE_ROW_HEIGHT - Math.max(0, scroll.clientHeight / 2));
    if (selected === id) renderGraph();
    choose(id);
    [...container.querySelectorAll<HTMLElement>(".sh-home-row")].find(r => r.dataset.id === id)?.focus({preventScroll: true});
  });
  return {workspaceDraftSlot, workspacePublishSlot, checkpointSlot, update(next: HomeState) {
    if (originId !== next.selected) { originId = next.selected; highlightKey = ""; selectionSeen = false; selected = originId ? selections[originId] || "workspace" : "workspace"; search = ""; find.value = ""; lane = ""; trace = false; callbacks.select?.(selected); }
    const key = (next.highlight || []).join(",");
    if (key && key !== highlightKey) { const target = next.highlight!.find(id => next.checkpoints.some(row => row.checkpoint_id === id)); if (target) { selected = target; selectionSeen = true; if (originId) selections[originId] = target; callbacks.select?.(target); highlightKey = key; } }
    if (!key) highlightKey = "";
    if (selected !== "workspace" && next.checkpoints.some(row => row.checkpoint_id === selected)) selectionSeen = true;
    else if (selected !== "workspace" && selectionSeen && !next.loadErrors?.checkpoints && !next.loadErrors?.origins) { selected = "workspace"; selectionSeen = false; if (originId) selections[originId] = selected; callbacks.select?.(selected); }
    state = next;
    if (container.hidden) { hiddenDirty = true; return; }
    const graphChanged = hiddenDirty || graphKey() !== lastGraphKey;
    hiddenDirty = false; renderAttention(); size(); updateCompareButton();
    if (graphChanged) { renderGraph(); lastGraphKey = graphKey(); }
    renderDetail();
  }};
}
