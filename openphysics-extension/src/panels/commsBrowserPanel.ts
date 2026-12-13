import * as vscode from "vscode";

import { BackendClient } from "../backendClient";
import { OpenPhysicsWebviewPanel, WebviewPanelOptions } from "./webviewPanelBase";
import { baseStyles, nonce, webviewDistRoot, webviewVendorRoot } from "./shared";
import { smartFieldKatexAssets, smartFieldScriptUri } from "./smartField";

export interface CommsFilter {
  target_id?: string;
  kind?: string;
  role_set?: string;
  substring?: string;
}

export interface CommsBrowserDeps {
  context: vscode.ExtensionContext;
  clientProvider: () => Promise<BackendClient | undefined>;
  appendLine: (line: string) => void;
  openNodeInspector: (label: string) => Promise<void> | void;
  openDashboardAtTarget: (targetId: string) => Promise<void> | void;
}

/**
 * The communications browser: the user-facing window onto the agent-side
 * paper trail — briefs, reports (including blocker reasons), relays, and
 * per-node review judgments — none of which render on nodes themselves.
 * Header rows come from `GET /communications`; a row expands via
 * `GET /communications/{id}`; the Judgments tab reads `GET /judgments`.
 * Deep-links: a target chip opens its dashboard card, a node label opens
 * the node inspector.
 */
export class CommsBrowserPanel extends OpenPhysicsWebviewPanel {
  /** Editor view type. The revival registry in `extension.ts` keys on it,
   *  so it is the class's own published name rather than a literal. */
  static readonly viewType = "openphysicsCommsBrowser";

  private filter: CommsFilter = {};
  private tab: "comms" | "judgments" = "comms";

  protected readonly options: WebviewPanelOptions;

  constructor(private readonly deps: CommsBrowserDeps) {
    super();
    this.options = {
      viewType: CommsBrowserPanel.viewType,
      title: "OpenPhysics Communications",
      viewColumn: vscode.ViewColumn.Active,
      localResourceRoots: [webviewVendorRoot(deps.context), webviewDistRoot(deps.context)],
    };
  }

  async open(filter?: CommsFilter): Promise<void> {
    if (filter) {
      this.filter = { ...filter };
      this.tab = "comms";
    }
    this.ensurePanel();
    await this.refresh();
  }

  async refresh(): Promise<void> {
    if (!this.hasPanel) {
      return;
    }
    const client = await this.deps.clientProvider();
    if (!client) {
      this.post("state", { tab: this.tab, filter: this.filter, rows: [], judgments: [], targets: [], offline: true });
      return;
    }
    let rows: Array<Record<string, unknown>> = [];
    let judgments: Array<Record<string, unknown>> = [];
    let targets: Array<{ id: string; label: string }> = [];
    try {
      targets = (await client.listTargets()).map((t) => ({ id: String(t.id), label: String(t.label ?? t.id) }));
    } catch (error) {
      this.deps.appendLine(`Comms browser: target list fetch failed: ${errorText(error)}`);
    }
    if (this.tab === "comms") {
      try {
        rows = await client.communications({ ...this.filter, limit: 200 });
      } catch (error) {
        this.deps.appendLine(`Comms browser: listing fetch failed: ${errorText(error)}`);
      }
    } else {
      try {
        judgments = await client.nodeReviewJudgments(undefined, 200);
      } catch (error) {
        this.deps.appendLine(`Comms browser: judgments fetch failed: ${errorText(error)}`);
      }
    }
    this.post("state", { tab: this.tab, filter: this.filter, rows, judgments, targets });
  }

  protected async handleMessage(message: any): Promise<void> {
    switch (message?.type) {
      case "filter": {
        const raw = (message.filter ?? {}) as Record<string, unknown>;
        this.filter = {};
        for (const key of ["target_id", "kind", "role_set", "substring"] as const) {
          const value = String(raw[key] ?? "").trim();
          if (value) {
            this.filter[key] = value;
          }
        }
        await this.refresh();
        return;
      }
      case "tab": {
        this.tab = message.tab === "judgments" ? "judgments" : "comms";
        await this.refresh();
        return;
      }
      case "body": {
        const id = String(message.id || "");
        if (!id) {
          return;
        }
        const client = await this.deps.clientProvider();
        if (!client) {
          return;
        }
        const row = await client.communication(id);
        this.post("body", { id, row });
        return;
      }
      case "open-node":
        if (typeof message.label === "string" && message.label) {
          await this.deps.openNodeInspector(message.label);
        }
        return;
      case "open-target":
        if (typeof message.targetId === "string" && message.targetId) {
          await this.deps.openDashboardAtTarget(message.targetId);
        }
        return;
      case "refresh":
        await this.refresh();
        return;
      default:
        return;
    }
  }

  protected handleError(error: unknown): void {
    this.deps.appendLine(`Comms browser error: ${errorText(error)}`);
    void vscode.window.showErrorMessage(`OpenPhysics communications action failed: ${errorText(error)}`);
  }

  protected renderHtml(webview: vscode.Webview): string {
    const scriptNonce = nonce();
    const katex = smartFieldKatexAssets(this.deps.context, webview);
    const smartFieldSrc = smartFieldScriptUri(this.deps.context, webview).toString();
    return /* html */ `
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${scriptNonce}'; style-src 'unsafe-inline' ${webview.cspSource}; font-src ${webview.cspSource} data:;" />
  <link rel="stylesheet" href="${katex.cssHref}" />
  <style>
    ${baseStyles()}
    body { padding: 12px; }
    .bar { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; margin-bottom: 10px; }
    .bar select, .bar input { background: var(--vscode-input-background); color: var(--vscode-input-foreground);
      border: 1px solid var(--vscode-input-border, var(--vscode-panel-border)); border-radius: 3px; padding: 2px 6px; font-size: 12px; }
    .bar input[type="text"] { min-width: 160px; }
    .tabs { display: flex; gap: 2px; margin-bottom: 8px; }
    .tabs button { border: 1px solid var(--vscode-panel-border); background: none; color: inherit; padding: 3px 10px; cursor: pointer; border-radius: 3px 3px 0 0; }
    .tabs button.active { background: var(--vscode-editor-background); border-bottom-color: transparent; font-weight: 600; }
    .row { border: 1px solid var(--vscode-panel-border); border-radius: 4px; margin-bottom: 6px; font-size: 12px; }
    .row-head { display: flex; flex-wrap: wrap; gap: 8px; align-items: baseline; padding: 6px 8px; cursor: pointer; }
    .row-head:hover { background: var(--vscode-list-hoverBackground); }
    .kind { display: inline-block; padding: 0 6px; border-radius: 3px; font-size: 10px; text-transform: uppercase;
      background: var(--vscode-badge-background); color: var(--vscode-badge-foreground); }
    .kind.report { background: var(--vscode-charts-blue, #3794ff); color: #fff; }
    .kind.relay { background: var(--vscode-charts-purple, #b180d7); color: #fff; }
    .verdict { font-weight: 600; }
    .verdict.bad { color: var(--vscode-charts-red, #f14c4c); }
    .verdict.ok { color: var(--vscode-charts-green, #388a34); }
    .chip { border: 1px solid var(--vscode-panel-border); border-radius: 999px; padding: 0 8px; font-size: 11px; cursor: pointer; white-space: nowrap; }
    .chip:hover { border-color: var(--vscode-focusBorder); }
    .meta { color: var(--vscode-descriptionForeground); font-size: 11px; }
    .grow { flex: 1; }
    .summary { flex-basis: 100%; color: var(--vscode-descriptionForeground); overflow-wrap: anywhere; }
    /* A clamped judgment summary keeps the row to a fixed height; expanding
       drops the clamp and the full feedback lays out in place. */
    .summary.clamp { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
    .chevron { color: var(--vscode-descriptionForeground); font-size: 11px; }
    .body { border-top: 1px solid var(--vscode-panel-border); padding: 8px 10px; display: none; }
    .body.open { display: block; }
    .body h4 { margin: 8px 0 3px; font-size: 11px; text-transform: uppercase; letter-spacing: .05em; color: var(--vscode-descriptionForeground); }
    .body pre { background: var(--vscode-textCodeBlock-background); padding: 6px 8px; border-radius: 3px; overflow-x: auto; white-space: pre-wrap; }
    .body ul { margin: 2px 0 6px 18px; padding: 0; }
    .flagline { color: var(--vscode-charts-red, #f14c4c); font-weight: 600; }
    .empty { color: var(--vscode-descriptionForeground); padding: 12px 0; }
    details { margin-top: 8px; }
  </style>
</head>
<body>
  <div class="tabs">
    <button id="tab-comms" class="active">Communications</button>
    <button id="tab-judgments">Review judgments</button>
  </div>
  <div class="bar" id="filterbar">
    <select id="f-kind">
      <option value="">all kinds</option>
      <option value="brief">briefs</option>
      <option value="report">reports</option>
      <option value="relay">relays</option>
    </select>
    <select id="f-target"><option value="">all targets</option></select>
    <input type="text" id="f-role" placeholder="role set (exact)" />
    <input type="text" id="f-sub" placeholder="payload contains…" />
    <button id="refresh">Refresh</button>
  </div>
  <div id="list"><div class="empty">Loading…</div></div>

  <script nonce="${scriptNonce}" src="${katex.scriptSrc}"></script>
  <script nonce="${scriptNonce}" src="${smartFieldSrc}"></script>
  <script nonce="${scriptNonce}">
    const vscode = acquireVsCodeApi();
    if (window.OPSmartField) { window.OPSmartField.init(vscode); }
    let currentTab = 'comms';
    const listEl = document.getElementById('list');
    /** Raw judgment feedback by row key, so the expand renders from the value
     *  rather than from the escaped text in the DOM. */
    let judgmentFeedback = {};
    const kindEl = document.getElementById('f-kind');
    const targetEl = document.getElementById('f-target');
    const roleEl = document.getElementById('f-role');
    const subEl = document.getElementById('f-sub');
    const bodies = {};

    document.getElementById('tab-comms').addEventListener('click', () => vscode.postMessage({ type: 'tab', tab: 'comms' }));
    document.getElementById('tab-judgments').addEventListener('click', () => vscode.postMessage({ type: 'tab', tab: 'judgments' }));
    document.getElementById('refresh').addEventListener('click', () => vscode.postMessage({ type: 'refresh' }));
    // Every control commits on its own — selects on change, text inputs on blur
    // or Enter. sendFilter short-circuits an unchanged payload, so tabbing from
    // an input to a select (blur + change from one interaction) costs one fetch.
    for (const el of [kindEl, targetEl]) {
      el.addEventListener('change', sendFilter);
    }
    for (const el of [roleEl, subEl]) {
      el.addEventListener('keydown', (e) => { if (e.key === 'Enter') { sendFilter(); } });
      el.addEventListener('blur', sendFilter);
    }

    let lastFilter = null;
    function sendFilter() {
      const filter = {
        kind: kindEl.value, target_id: targetEl.value, role_set: roleEl.value, substring: subEl.value,
      };
      const key = JSON.stringify(filter);
      if (key === lastFilter) { return; }
      lastFilter = key;
      vscode.postMessage({ type: 'filter', filter: filter });
    }

    window.addEventListener('message', (event) => {
      const msg = event.data;
      if (msg?.type === 'state') { renderState(msg); }
      if (msg?.type === 'body') { bodies[msg.id] = msg.row; renderBody(msg.id); }
    });

    function renderState(msg) {
      currentTab = msg.tab;
      document.getElementById('tab-comms').classList.toggle('active', msg.tab === 'comms');
      document.getElementById('tab-judgments').classList.toggle('active', msg.tab === 'judgments');
      document.getElementById('filterbar').style.display = msg.tab === 'comms' ? 'flex' : 'none';
      const targets = msg.targets || [];
      const selected = (msg.filter || {}).target_id || '';
      targetEl.innerHTML = '<option value="">all targets</option>' + targets.map(t =>
        '<option value="' + escapeHtml(t.id) + '"' + (t.id === selected ? ' selected' : '') + '>' + escapeHtml(t.label) + '</option>').join('');
      kindEl.value = (msg.filter || {}).kind || '';
      roleEl.value = (msg.filter || {}).role_set || '';
      subEl.value = (msg.filter || {}).substring || '';
      if (msg.offline) { listEl.innerHTML = '<div class="empty">Engine offline.</div>'; return; }
      if (msg.tab === 'comms') { renderRows(msg.rows || []); } else { renderJudgments(msg.judgments || []); }
    }

    function renderRows(rows) {
      if (!rows.length) { listEl.innerHTML = '<div class="empty">No communications match.</div>'; return; }
      listEl.innerHTML = rows.map(r => {
        const target = r.target_label || r.target_id;
        return '<div class="row" data-id="' + escapeHtml(r.id) + '">'
          + '<div class="row-head" data-toggle="' + escapeHtml(r.id) + '">'
          + '<span class="kind ' + escapeHtml(r.kind || '') + '">' + escapeHtml(r.kind || '') + '</span>'
          + (r.role_set ? '<span>' + escapeHtml(r.role_set) + '</span>' : '')
          + (r.round != null ? '<span class="meta">r' + escapeHtml(String(r.round)) + '</span>' : '')
          + (target ? '<span class="chip" data-target="' + escapeHtml(r.target_id || '') + '">' + escapeHtml(target) + '</span>' : '')
          + '<span class="grow"></span>'
          + '<span class="meta">' + escapeHtml(r.created_at || '') + '</span>'
          + '</div><div class="body" id="body-' + cssId(r.id) + '"></div></div>';
      }).join('');
      wire();
    }

    // A judgment's feedback is already in hand — unlike a communication, whose
    // body is fetched on demand — so the row carries the full text and the
    // affordance only reveals it. The collapsed row clamps the feedback to a
    // couple of lines instead of dropping it: with no detail region to fall back
    // on, the comms fix (drop the summary from the collapsed row) would remove
    // the feedback from the UI entirely.
    function renderJudgments(rows) {
      if (!rows.length) { listEl.innerHTML = '<div class="empty">No review judgments recorded.</div>'; return; }
      judgmentFeedback = {};
      listEl.innerHTML = rows.map((j, index) => {
        const bad = j.verdict === 'FATAL' || j.verdict === 'SERIOUS' || j.verdict === 'WARNING';
        const feedback = String(j.feedback == null ? '' : j.feedback);
        const key = 'judgment-' + index;
        // The row carries the feedback escaped; the expand renders it from here.
        judgmentFeedback[key] = feedback;
        // Nothing to expand when there is no feedback: no chevron, no toggle.
        const toggle = feedback ? ' data-toggle="' + key + '"' : '';
        const chevron = feedback ? '<span class="chevron" data-chevron="' + key + '">▸</span>' : '';
        return '<div class="row"><div class="row-head"' + toggle + '>'
          + chevron
          + '<span class="verdict ' + (bad ? 'bad' : 'ok') + '">' + escapeHtml(j.verdict || '') + '</span>'
          + '<span class="chip" data-node="' + escapeHtml(j.node_label_snapshot || '') + '">' + escapeHtml(j.node_label_snapshot || '') + '</span>'
          + (j.role_set ? '<span class="meta">' + escapeHtml(j.role_set) + '</span>' : '<span class="meta">' + escapeHtml(j.actor || '') + '</span>')
          + '<span class="grow"></span>'
          + '<span class="meta">' + escapeHtml(j.created_at || '') + '</span>'
          + (feedback ? '<span class="summary clamp" id="summary-' + cssId(key) + '">' + escapeHtml(feedback) + '</span>' : '')
          + '</div></div>';
      }).join('');
      wireJudgments();
    }

    // Judgment rows expand in place: the feedback span drops its clamp. The
    // comms wiring cannot serve them — it fetches a body by row id and toggles a
    // .body region, neither of which a judgment row has.
    function wireJudgments() {
      for (const el of listEl.querySelectorAll('[data-toggle]')) {
        el.addEventListener('click', (e) => {
          if (e.target.closest('[data-node]')) { return; }
          const key = el.getAttribute('data-toggle');
          const summary = document.getElementById('summary-' + cssId(key));
          if (!summary) { return; }
          const open = summary.classList.toggle('clamp') === false;
          // Render once, on the first expand: the list runs to 200 rows and the
          // collapsed clamp shows two lines, so typesetting it all is waste.
          if (open && !summary.hasAttribute('data-rendered') && window.OPSmartField) {
            window.OPSmartField.renderTexInto(summary, judgmentFeedback[key] || '');
            summary.setAttribute('data-rendered', '1');
          }
          const chevron = listEl.querySelector('[data-chevron="' + key + '"]');
          if (chevron) { chevron.textContent = open ? '▾' : '▸'; }
        });
      }
      for (const el of listEl.querySelectorAll('[data-node]')) {
        el.addEventListener('click', () => {
          const label = el.getAttribute('data-node');
          if (label) { vscode.postMessage({ type: 'open-node', label }); }
        });
      }
    }

    function renderBody(id) {
      const el = document.getElementById('body-' + cssId(id));
      if (!el) { return; }
      const row = bodies[id];
      const payload = (row && row.payload) || {};
      let html = '';
      if (payload.blocked) {
        html += '<div class="flagline">BLOCKED' + (payload.blocked_on ? ': ' + escapeHtml(payload.blocked_on) : '') + '</div>';
      }
      const sections = [
        ['objective', 'Objective'], ['summary', 'Summary'], ['deliverables', 'Deliverables'],
        ['suggested_stages', 'Suggested Stages'], ['open_questions', 'Open questions'], ['what_was_tried', 'What was tried'],
        ['proposed_recovery_options', 'Proposed recovery'], ['next_actions', 'Next actions'],
        ['unresolved_blockers', 'Unresolved blockers'], ['suggested_diff', 'Suggested diff'],
      ];
      // The raw section values, in the order their mounts appear; mountTex fills
      // each mount from here rather than reading the escaped placeholder back out.
      const mounts = [];
      for (const [key, label] of sections) {
        const value = payload[key];
        if (value == null || (Array.isArray(value) && !value.length)) { continue; }
        html += '<h4>' + label + '</h4>';
        if (Array.isArray(value)) {
          const listTag = key === 'suggested_stages' ? 'ol' : 'ul';
          html += '<' + listTag + '>' + value.map(v => {
            const text = itemText(v);
            return '<li data-tex="' + (mounts.push(text) - 1) + '">' + escapeHtml(text) + '</li>';
          }).join('') + '</' + listTag + '>';
        } else {
          const text = String(value);
          html += '<pre data-tex="' + (mounts.push(text) - 1) + '">' + escapeHtml(text) + '</pre>';
        }
      }
      // The raw payload is JSON, not prose: it stays escaped and unrendered.
      html += '<details><summary>raw payload</summary><pre>' + escapeHtml(JSON.stringify(payload, null, 2)) + '</pre></details>';
      el.innerHTML = html;
      mountTex(el, mounts);
      el.classList.add('open');
    }

    /** Replace each mount's escaped placeholder with the rendered form of the
     *  raw text it stands for. Without the runtime the placeholder is the view. */
    function mountTex(root, mounts) {
      if (!window.OPSmartField) { return; }
      for (const el of root.querySelectorAll('[data-tex]')) {
        const slot = Number(el.getAttribute('data-tex'));
        if (mounts[slot] != null) { window.OPSmartField.renderTexInto(el, mounts[slot]); }
      }
    }

    function itemText(v) {
      if (v && typeof v === 'object') {
        const text = v.text != null ? String(v.text) : JSON.stringify(v);
        const mark = v.checked === true ? '[x] ' : (v.checked === false ? '[ ] ' : '');
        const reason = v.reason ? ' — ' + String(v.reason) : '';
        return mark + text + reason;
      }
      return String(v);
    }

    function wire() {
      for (const el of listEl.querySelectorAll('[data-toggle]')) {
        el.addEventListener('click', (e) => {
          if (e.target.closest('[data-target],[data-node]')) { return; }
          const id = el.getAttribute('data-toggle');
          const body = document.getElementById('body-' + cssId(id));
          if (body && body.classList.contains('open')) { body.classList.remove('open'); return; }
          if (bodies[id]) { renderBody(id); } else { vscode.postMessage({ type: 'body', id }); }
        });
      }
      for (const el of listEl.querySelectorAll('[data-target]')) {
        el.addEventListener('click', () => {
          const id = el.getAttribute('data-target');
          if (id) { vscode.postMessage({ type: 'open-target', targetId: id }); }
        });
      }
      for (const el of listEl.querySelectorAll('[data-node]')) {
        el.addEventListener('click', () => {
          const label = el.getAttribute('data-node');
          if (label) { vscode.postMessage({ type: 'open-node', label }); }
        });
      }
    }

    function cssId(id) { return String(id).replace(/[^a-zA-Z0-9_-]/g, '_'); }
    function escapeHtml(s) {
      return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    }
    vscode.postMessage({ type: 'ready' });
  </script>
</body>
</html>`;
  }
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
