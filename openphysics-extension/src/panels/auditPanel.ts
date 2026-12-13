import * as vscode from "vscode";
import { BackendClient } from "../backendClient";
import {
  attributionCue,
  changeCategory,
  changeSummary,
  coarseActor,
  PULSE_CATEGORIES,
} from "../dashboardModel";
import { ChangeRow } from "../types";
import { baseStyles, nonce, webviewDistRoot, webviewVendorRoot } from "./shared";
import { smartFieldKatexAssets, smartFieldScriptUri } from "./smartField";
import { OpenPhysicsWebviewPanel, WebviewPanelOptions } from "./webviewPanelBase";

type ClientProvider = () => Promise<BackendClient | undefined>;

/** The audit view is the activity pulse's
 *  full counterpart. The complete change-log with the pulse's type/actor filters
 *  plus group-by (target / session / time) and a time-window ("last X hours" —
 *  what happened today / this session / while I was away). The pulse's "see all"
 *  deep-links here. Reframed from the old per-session diff. */

const WINDOWS = [
  { hours: 1, label: "Last hour" },
  { hours: 6, label: "Last 6 hours" },
  { hours: 24, label: "Last 24 hours" },
  { hours: 24 * 7, label: "Last 7 days" },
  { hours: 0, label: "All time" },
] as const;

const GROUP_BYS = [
  { value: "", label: "No grouping" },
  { value: "time", label: "By hour" },
  { value: "target", label: "By node / target" },
  { value: "session", label: "By session" },
] as const;

const AUDIT_LIMIT = 500;

/** One audit row, pre-projected host-side off a ChangeRow so the webview can mask
 *  by category / coarse actor and deep-link without re-deriving. */
interface AuditRowModel {
  id: number;
  category: string;
  actor: "human" | "agent" | "system";
  cue: string;
  cueTitle: string;
  time: string;
  text: string;
  link: { kind: "node"; label: string } | { kind: "target"; targetId: string } | { kind: "none" };
}

export class AuditPanel extends OpenPhysicsWebviewPanel {
  /** Editor view type. The revival registry in `extension.ts` keys on it,
   *  so it is the class's own published name rather than a literal. */
  static readonly viewType = "openphysicsAudit";

  private sinceHours = 24;
  private groupBy = "";

  protected readonly options: WebviewPanelOptions;

  constructor(
    private readonly context: vscode.ExtensionContext,
    private readonly clientProvider: ClientProvider,
    private readonly openNode: (label: string) => Promise<void>,
    private readonly appendLine: (line: string) => void
  ) {
    super();
    this.options = {
      viewType: AuditPanel.viewType,
      title: "OpenPhysics Activity Log",
      viewColumn: vscode.ViewColumn.Active,
      localResourceRoots: [webviewVendorRoot(context), webviewDistRoot(context)],
    };
  }

  async open(): Promise<void> {
    this.ensurePanel();
    await this.refresh();
  }

  async refresh(): Promise<void> {
    if (!this.hasPanel) {
      return;
    }
    const client = await this.clientProvider();
    if (!client) {
      return;
    }
    const since =
      this.sinceHours > 0
        ? new Date(Date.now() - this.sinceHours * 3600 * 1000).toISOString()
        : undefined;
    const response = await client.changes({
      limit: AUDIT_LIMIT,
      since,
      groupBy: (this.groupBy || undefined) as "target" | "session" | "time" | undefined,
    });
    this.post("audit", {
      rows: response.changes.map((row) => this.rowModel(row)),
      groups: response.groups ?? null,
      groupBy: this.groupBy,
      sinceHours: this.sinceHours,
      total: response.changes.length,
    });
  }

  private rowModel(row: ChangeRow): AuditRowModel {
    const cue = attributionCue(row.attribution_status);
    const link: AuditRowModel["link"] =
      row.target_kind === "target" && row.target_id
        ? { kind: "target", targetId: row.target_id }
        : row.node_label_snapshot
          ? { kind: "node", label: row.node_label_snapshot }
          : { kind: "none" };
    return {
      id: row.change_id,
      category: changeCategory(row),
      actor: coarseActor(row.actor),
      cue: cue.cue,
      cueTitle: cue.title,
      time: auditTime(row.created_at),
      text: changeSummary(row),
      link,
    };
  }

  protected handleError(error: unknown): void {
    const message = error instanceof Error ? error.message : String(error);
    this.appendLine(message);
    vscode.window.showErrorMessage(`OpenPhysics audit action failed: ${message}`);
  }

  protected async handleMessage(message: any): Promise<void> {
    if (message.type === "set-window") {
      this.sinceHours = Number(message.hours) || 0;
      await this.refresh();
    } else if (message.type === "set-group") {
      this.groupBy = String(message.groupBy || "");
      await this.refresh();
    } else if (message.type === "open-node" && message.label) {
      await this.openNode(String(message.label));
    }
  }

  protected renderHtml(webview: vscode.Webview): string {
    const token = nonce();
    const katex = smartFieldKatexAssets(this.context, webview);
    const smartFieldSrc = smartFieldScriptUri(this.context, webview).toString();
    const windowOptions = WINDOWS.map(
      (w) => `<option value="${w.hours}">${w.label}</option>`
    ).join("");
    const groupOptions = GROUP_BYS.map(
      (g) => `<option value="${g.value}">${g.label}</option>`
    ).join("");
    const categories = JSON.stringify(PULSE_CATEGORIES.map((c) => ({ key: c.id, label: c.label, icon: c.icon })));
    return `<!doctype html>
<html>
<head>
  <meta charset="UTF-8">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${token}'; style-src 'unsafe-inline' ${webview.cspSource}; font-src ${webview.cspSource} data:;">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <link rel="stylesheet" href="${katex.cssHref}">
  <style>
    ${baseStyles()}
    .toolbar { display: flex; gap: 12px; flex-wrap: wrap; align-items: center; padding: 8px 0; position: sticky; top: 0; background: var(--vscode-editor-background); border-bottom: 1px solid var(--vscode-panel-border); }
    .toggles { display: flex; gap: 4px; flex-wrap: wrap; }
    .toggle { cursor: pointer; border: 1px solid var(--vscode-panel-border); border-radius: 4px; padding: 1px 6px; font-size: 11px; opacity: 0.45; user-select: none; }
    .toggle.on { opacity: 1; background: var(--vscode-list-activeSelectionBackground); }
    .feed { padding-top: 6px; }
    .group-head { margin: 10px 0 2px; font-weight: 600; border-bottom: 1px solid var(--vscode-panel-border); }
    .group-head .muted { font-weight: 400; }
    .ev { display: grid; grid-template-columns: 120px 56px 1fr; gap: 8px; padding: 2px 0; align-items: baseline; }
    .ev .t { color: var(--vscode-descriptionForeground); font-variant-numeric: tabular-nums; font-size: 11px; }
    .ev .a { font-size: 11px; }
    .ev .a.human { color: var(--vscode-charts-blue); }
    .ev .a.agent { color: var(--vscode-charts-green); }
    .ev .a.system { color: var(--vscode-descriptionForeground); }
    .ev .s { }
    .ev .s.link { cursor: pointer; }
    .ev .s.link:hover { text-decoration: underline; }
    .cue { color: var(--vscode-descriptionForeground); }
    .empty { padding: 24px 0; }
  </style>
</head>
<body>
  <div class="toolbar">
    <select id="window">${windowOptions}</select>
    <select id="group">${groupOptions}</select>
    <span class="toggles" id="cats"></span>
    <span class="toggles" id="actors"></span>
    <span class="muted" id="count"></span>
  </div>
  <div id="feed" class="feed muted">Loading…</div>
  <script nonce="${token}" src="${katex.scriptSrc}"></script>
  <script nonce="${token}" src="${smartFieldSrc}"></script>
  <script nonce="${token}">
    const vscode = acquireVsCodeApi();
    if (window.OPSmartField) { window.OPSmartField.init(vscode); }
    const CATEGORIES = ${categories};
    const ACTORS = [{ key: 'human', label: 'user' }, { key: 'agent', label: 'agent' }, { key: 'system', label: 'system' }];
    // The row and the filter chip read one actor out of the same map, so the
    // two cannot spell it differently.
    const ACTOR_LABELS = Object.fromEntries(ACTORS.map(a => [a.key, a.label]));
    let rows = [], groups = null, groupBy = '';
    // Raw row texts in the order rowHtml emitted their mounts; mountTex() fills
    // each mount from here rather than reading the escaped placeholder back out.
    let texMounts = [];
    const hiddenCats = {}, hiddenActors = {};
    window.addEventListener('message', event => {
      const m = event.data;
      if (m.type !== 'audit') return;
      rows = m.rows || []; groups = m.groups || null; groupBy = m.groupBy || '';
      document.getElementById('window').value = String(m.sinceHours);
      document.getElementById('group').value = groupBy;
      renderToggles();
      render();
    });
    function visible(row) {
      return !hiddenCats[row.category] && !hiddenActors[row.actor];
    }
    function renderToggles() {
      document.getElementById('cats').innerHTML = CATEGORIES.map(function (c) {
        return '<span class="toggle ' + (hiddenCats[c.key] ? '' : 'on') + '" data-cat="' + esc(c.key) + '" title="' + esc(c.label) + '">' + esc(c.icon || c.label) + '</span>';
      }).join('');
      document.getElementById('actors').innerHTML = ACTORS.map(function (a) {
        return '<span class="toggle ' + (hiddenActors[a.key] ? '' : 'on') + '" data-actor="' + esc(a.key) + '">' + esc(a.label) + '</span>';
      }).join('');
      document.querySelectorAll('[data-cat]').forEach(function (el) {
        el.onclick = function () { const k = el.getAttribute('data-cat'); hiddenCats[k] = !hiddenCats[k]; renderToggles(); render(); };
      });
      document.querySelectorAll('[data-actor]').forEach(function (el) {
        el.onclick = function () { const k = el.getAttribute('data-actor'); hiddenActors[k] = !hiddenActors[k]; renderToggles(); render(); };
      });
    }
    function render() {
      const shown = rows.filter(visible);
      const sections = groupBy && groups ? groupSections(shown) : null;
      // Grouped mode counts what the sections actually put on screen, so the
      // header can never disagree with the group totals beneath it.
      const displayed = sections
        ? sections.reduce(function (total, section) { return total + section.rows.length; }, 0)
        : shown.length;
      document.getElementById('count').textContent = displayed + ' / ' + rows.length + ' events';
      const feed = document.getElementById('feed');
      feed.classList.remove('muted');
      if (!displayed) { feed.innerHTML = '<div class="empty muted">No activity in this window.</div>'; bind(); return; }
      texMounts = [];
      if (sections) { feed.innerHTML = sections.map(sectionHtml).join(''); }
      else { feed.innerHTML = shown.map(rowHtml).join(''); }
      mountTex(feed);
      bind();
    }
    /** Each server group as this client can show it: its change_ids resolved
     *  against the filtered rows, ids that resolve to nothing dropped, and a
     *  group left holding nothing dropped whole. */
    function groupSections(shown) {
      const byId = {}; shown.forEach(function (r) { byId[r.id] = r; });
      const sections = [];
      groups.forEach(function (g) {
        const rs = (g.change_ids || []).map(function (id) { return byId[id]; }).filter(Boolean);
        if (rs.length) { sections.push({ label: g.label, rows: rs }); }
      });
      return sections;
    }
    function sectionHtml(section) {
      return '<div class="group-head">' + esc(section.label) + ' <span class="muted">· ' + section.rows.length + '</span></div>' +
        section.rows.map(rowHtml).join('');
    }
    function rowHtml(r) {
      const linkable = r.link && r.link.kind === 'node';
      const slot = texMounts.length;
      texMounts.push(r.text);
      return '<div class="ev">' +
        '<span class="t">' + esc(r.time) + '</span>' +
        '<span class="a ' + esc(r.actor) + '">' + esc(ACTOR_LABELS[r.actor] || r.actor) + (r.cue ? ' <span class="cue" title="' + esc(r.cueTitle) + '">' + esc(r.cue) + '</span>' : '') + '</span>' +
        '<span class="s' + (linkable ? ' link' : '') + '"' + (linkable ? ' data-node="' + esc(r.link.label) + '"' : '') + ' data-tex="' + slot + '">' + esc(r.text) + '</span>' +
        '</div>';
    }
    /** Replace each mount's escaped placeholder with the rendered form of the
     *  raw text it stands for. Without the runtime the placeholder is the view. */
    function mountTex(root) {
      if (!window.OPSmartField) { return; }
      root.querySelectorAll('[data-tex]').forEach(function (el) {
        const slot = Number(el.getAttribute('data-tex'));
        if (texMounts[slot] != null) { window.OPSmartField.renderTexInto(el, texMounts[slot]); }
      });
    }
    function bind() {
      document.querySelectorAll('[data-node]').forEach(function (el) {
        el.onclick = function () { vscode.postMessage({ type: 'open-node', label: el.getAttribute('data-node') }); };
      });
    }
    document.getElementById('window').onchange = function () { vscode.postMessage({ type: 'set-window', hours: this.value }); };
    document.getElementById('group').onchange = function () { vscode.postMessage({ type: 'set-group', groupBy: this.value }); };
    function esc(value) { return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) { return ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[ch]; }); }
    vscode.postMessage({ type: 'ready' });
  </script>
</body>
</html>`;
  }
}

/** "MM-DD HH:MM" for the audit's time column — the window can span days, so a
 *  bare HH:MM (as on the pulse) would be ambiguous. Raw text; the webview escapes. */
function auditTime(iso: string | null | undefined): string {
  if (!iso) {
    return "";
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return String(iso);
  }
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}
