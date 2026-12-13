import * as vscode from "vscode";
import { ClusterGraph } from "../types";
import { TypedEventRegistry } from "../api/typedEvents";
import { baseStyles, nonce, webviewDistRoot, webviewVendorRoot } from "./shared";
import { smartFieldKatexAssets, smartFieldScriptUri } from "./smartField";
import { OpenPhysicsWebviewPanel, WebviewPanelOptions } from "./webviewPanelBase";
import { WorkflowPanelDeps } from "./_workflowShared";

interface ClusterData {
  clusterGraphs: ClusterGraph[];
  searchResults: Array<Record<string, unknown>>;
  filterTag: string;
  lastEvent?: { name: string; revision: number; at: string };
  loadError?: string;
}

export class ClusterGraphPanel extends OpenPhysicsWebviewPanel {
  /** Editor view type. The revival registry in `extension.ts` keys on it,
   *  so it is the class's own published name rather than a literal. */
  static readonly viewType = "openphysicsClusterGraph";

  private data: ClusterData = { clusterGraphs: [], searchResults: [], filterTag: "" };

  protected readonly options: WebviewPanelOptions;

  constructor(
    private readonly deps: WorkflowPanelDeps,
    private readonly registry: TypedEventRegistry
  ) {
    super();
    this.options = {
      viewType: ClusterGraphPanel.viewType,
      title: "OpenPhysics Cluster Graph",
      viewColumn: vscode.ViewColumn.Active,
      localResourceRoots: [webviewVendorRoot(deps.context), webviewDistRoot(deps.context)],
    };
  }

  protected attachSubscriptions(): Array<() => void> {
    return [
      this.registry.subscribe("cluster_graph_changed", payload => {
        this.data.lastEvent = {
          name: "cluster_graph_changed",
          revision: typeof payload?.revision === "number" ? payload.revision : 0,
          at: new Date().toISOString()
        };
        void this.reloadAndRefresh();
      }),
      this.registry.subscribe("nodes_changed", payload => {
        this.data.lastEvent = {
          name: "nodes_changed",
          revision: typeof payload?.revision === "number" ? payload.revision : 0,
          at: new Date().toISOString()
        };
        void this.reloadAndRefresh();
      })
    ];
  }

  async open(): Promise<void> {
    this.ensurePanel();
    await this.reloadAndRefresh();
  }

  close(): void {
    this.dispose();
  }

  private async reloadAndRefresh(): Promise<void> {
    if (!this.hasPanel) {
      return;
    }
    await this.reloadData();
    await this.refresh();
  }

  private async reloadData(): Promise<void> {
    const client = await this.deps.clientProvider();
    if (!client) {
      this.data.loadError = "The OpenPhysics engine is not connected.";
      return;
    }
    const response = await client.clusters().catch(error => {
      this.deps.appendLine(`ClusterGraph: clusters failed: ${formatError(error)}`);
      this.data.loadError = formatError(error);
      return { cluster_graphs: [] as ClusterGraph[] };
    });
    this.data.clusterGraphs = response.cluster_graphs ?? [];
    this.data.loadError = undefined;
  }

  async refresh(): Promise<void> {
    if (!this.hasPanel) {
      return;
    }
    this.post("state", {
      clusterGraphs: this.data.clusterGraphs,
      searchResults: this.data.searchResults,
      filterTag: this.data.filterTag,
      lastEvent: this.data.lastEvent,
      loadError: this.data.loadError
    });
  }

  protected handleError(error: unknown): void {
    const message = error instanceof Error ? error.message : String(error);
    this.deps.appendLine(`OpenPhysics cluster graph action failed: ${message}`);
    vscode.window.showErrorMessage(`OpenPhysics cluster graph action failed: ${message}`);
  }

  protected renderHtml(webview: vscode.Webview): string {
    return clusterGraphHtml(
      smartFieldKatexAssets(this.deps.context, webview),
      smartFieldScriptUri(this.deps.context, webview).toString(),
      webview.cspSource
    );
  }

  protected async handleMessage(message: any): Promise<void> {
    const client = await this.deps.clientProvider();
    if (!client) {
      return;
    }
    if (message.type === "refresh") {
      await this.reloadAndRefresh();
      return;
    }
    if (message.type === "filter") {
      const tag = String(message.tag || "").trim();
      this.data.filterTag = tag;
      if (!tag) {
        this.data.searchResults = [];
      } else {
        const query = `cluster:${tag}`;
        this.data.searchResults = await client.search(query).catch(error => {
          this.deps.appendLine(`ClusterGraph: search failed: ${formatError(error)}`);
          this.data.loadError = formatError(error);
          return [];
        });
      }
      await this.refresh();
    }
  }
}

function formatError(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function clusterGraphHtml(
  katex: { cssHref: string; scriptSrc: string },
  smartFieldSrc: string,
  cspSource: string
): string {
  const token = nonce();
  return `<!doctype html>
<html>
<head>
  <meta charset="UTF-8">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${token}'; style-src 'unsafe-inline' ${cspSource}; font-src ${cspSource} data:;">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <link rel="stylesheet" href="${katex.cssHref}">
  <style>
    ${baseStyles()}
    .empty-state { padding: 24px; text-align: center; border: 2px dashed var(--vscode-panel-border); border-radius: 8px; margin: 16px 0; color: var(--vscode-descriptionForeground); }
    .event-log { font-family: var(--vscode-editor-font-family); font-size: 0.9em; color: var(--vscode-descriptionForeground); }
    .result { padding: 4px 8px; border-bottom: 1px dashed var(--vscode-panel-border); }
    .result b { color: var(--vscode-foreground); }
    .cluster-graph-canvas { width: 100%; min-height: 320px; background: var(--vscode-editor-background); border: 1px solid var(--vscode-panel-border); border-radius: 6px; }
    .cluster-node { fill: var(--vscode-sideBar-background); stroke: var(--vscode-button-background); stroke-width: 1.5; }
    .cluster-node.has-warning { stroke: var(--vscode-editorWarning-foreground); stroke-dasharray: 4 3; }
    .cluster-label { fill: var(--vscode-foreground); font-size: 12px; font-weight: 600; pointer-events: none; }
    .cluster-summary { fill: var(--vscode-descriptionForeground); font-size: 10px; pointer-events: none; }
    .cluster-edge { stroke: var(--vscode-foreground); fill: none; opacity: 0.7; }
    .cluster-edge-count { fill: var(--vscode-foreground); font-size: 10px; }
    .members-list { font-family: var(--vscode-editor-font-family); font-size: 0.85em; }
    .warning-pill { display: inline-block; padding: 1px 6px; margin-left: 6px; border-radius: 999px; background: var(--vscode-editorWarning-foreground); color: var(--vscode-editor-background); font-size: 0.75em; }
  </style>
</head>
<body>
  <div class="toolbar">
    <button id="refresh">Refresh</button>
    <input type="text" id="tag" placeholder="cluster slug (e.g. 'core-physics')" />
    <button id="filter" class="secondary">Filter by cluster:&lt;tag&gt;</button>
  </div>
  <div class="panel">
    <div id="loadError" class="error" hidden></div>
    <div class="section">
      <h3>Cluster Graph</h3>
      <svg id="canvas" class="cluster-graph-canvas" viewBox="0 0 800 360" preserveAspectRatio="xMidYMid meet"></svg>
      <div id="emptyState" class="empty-state" hidden>
        <p><b>No clusters yet.</b> The Cartographer builds them; ask the
           Orchestrator to run it. This view updates on its own when it does.</p>
      </div>
    </div>
    <div class="section">
      <h3>Membership</h3>
      <div id="members" class="members-list muted">No clusters loaded.</div>
    </div>
    <div class="section">
      <h3>Tag filter (base graph)</h3>
      <p class="muted">Use the toolbar above to query the base graph for nodes
         tagged <code>cluster:&lt;slug&gt;</code> via the existing /search route.</p>
      <div id="results" class="muted">Enter a cluster name above and click Filter.</div>
    </div>
    <div class="section">
      <h3>SSE channel</h3>
      <div id="eventLog" class="event-log">No cluster-graph events received yet.</div>
    </div>
  </div>
  <script nonce="${token}" src="${katex.scriptSrc}"></script>
  <script nonce="${token}" src="${smartFieldSrc}"></script>
  <script nonce="${token}">
    const vscode = acquireVsCodeApi();
    if (window.OPSmartField) { window.OPSmartField.init(vscode); }
    let clusterGraphs = [];
    let results = [];
    let filterTag = '';
    let lastEvent = null;

    window.addEventListener('message', event => {
      const m = event.data;
      if (m.type === 'state') {
        clusterGraphs = Array.isArray(m.clusterGraphs) ? m.clusterGraphs : [];
        results = Array.isArray(m.searchResults) ? m.searchResults : [];
        filterTag = String(m.filterTag || '');
        lastEvent = m.lastEvent || null;
        document.getElementById('tag').value = filterTag;
        const err = document.getElementById('loadError');
        if (m.loadError) { err.textContent = m.loadError; err.hidden = false; } else { err.hidden = true; }
        render();
      }
    });

    document.getElementById('refresh').onclick = () => vscode.postMessage({ type: 'refresh' });
    document.getElementById('filter').onclick = () => {
      vscode.postMessage({ type: 'filter', tag: document.getElementById('tag').value });
    };

    function render() {
      renderCanvas();
      renderMembers();
      renderEventLog();
      renderResults();
    }

    /**
     * Layout: position cluster nodes on a circle, draw weighted edges between
     * them. Weight maps to edge stroke-width. The contract is
     * independent of cluster_graph_id; if multiple cluster graphs ever
     * ship we render the first.
     */
    function renderCanvas() {
      const svg = document.getElementById('canvas');
      const empty = document.getElementById('emptyState');
      while (svg.firstChild) svg.removeChild(svg.firstChild);
      const first = clusterGraphs[0];
      const clusters = first ? (first.clusters || []) : [];
      const edges = first ? (first.edges || []) : [];
      if (!clusters.length) {
        empty.hidden = false;
        svg.setAttribute('aria-hidden', 'true');
        return;
      }
      empty.hidden = true;
      svg.removeAttribute('aria-hidden');
      const cx = 400, cy = 180, radius = 130;
      const layout = new Map();
      clusters.forEach((cluster, idx) => {
        const angle = (2 * Math.PI * idx) / clusters.length - Math.PI / 2;
        layout.set(cluster.cluster_id, {
          x: cx + radius * Math.cos(angle),
          y: cy + radius * Math.sin(angle),
          cluster
        });
      });
      const svgNs = 'http://www.w3.org/2000/svg';
      const defs = document.createElementNS(svgNs, 'defs');
      const marker = document.createElementNS(svgNs, 'marker');
      marker.setAttribute('id', 'arrow');
      marker.setAttribute('viewBox', '0 0 10 10');
      marker.setAttribute('refX', '9');
      marker.setAttribute('refY', '5');
      marker.setAttribute('markerWidth', '6');
      marker.setAttribute('markerHeight', '6');
      marker.setAttribute('orient', 'auto-start-reverse');
      const path = document.createElementNS(svgNs, 'path');
      path.setAttribute('d', 'M 0 0 L 10 5 L 0 10 z');
      path.setAttribute('fill', 'currentColor');
      marker.appendChild(path);
      defs.appendChild(marker);
      svg.appendChild(defs);
      for (const edge of edges) {
        const from = layout.get(edge.from_cluster_id);
        const to = layout.get(edge.to_cluster_id);
        if (!from || !to) continue;
        const weight = Math.max(Number(edge.forward_count) || 0, Number(edge.reverse_count) || 0);
        const line = document.createElementNS(svgNs, 'line');
        line.setAttribute('class', 'cluster-edge');
        line.setAttribute('x1', String(from.x));
        line.setAttribute('y1', String(from.y));
        line.setAttribute('x2', String(to.x));
        line.setAttribute('y2', String(to.y));
        line.setAttribute('stroke-width', String(1 + Math.min(weight, 8)));
        line.setAttribute('marker-end', 'url(#arrow)');
        svg.appendChild(line);
        const midX = (from.x + to.x) / 2;
        const midY = (from.y + to.y) / 2;
        const labelText = document.createElementNS(svgNs, 'text');
        labelText.setAttribute('class', 'cluster-edge-count');
        labelText.setAttribute('x', String(midX));
        labelText.setAttribute('y', String(midY - 4));
        labelText.setAttribute('text-anchor', 'middle');
        const forward = Number(edge.forward_count) || 0;
        const reverse = Number(edge.reverse_count) || 0;
        labelText.textContent = reverse > 0 ? (forward + '/' + reverse) : String(forward);
        svg.appendChild(labelText);
      }
      for (const { x, y, cluster } of layout.values()) {
        const node = document.createElementNS(svgNs, 'circle');
        const radiusForCluster = 36 + Math.min((cluster.member_ids || []).length, 12) * 1.2;
        const nodeWarnings = (cluster.quality_warnings || []).concat(cluster.computed_quality_warnings || []);
        node.setAttribute('class', 'cluster-node' + (nodeWarnings.length ? ' has-warning' : ''));
        node.setAttribute('cx', String(x));
        node.setAttribute('cy', String(y));
        node.setAttribute('r', String(radiusForCluster));
        svg.appendChild(node);
        const labelText = document.createElementNS(svgNs, 'text');
        labelText.setAttribute('class', 'cluster-label');
        labelText.setAttribute('x', String(x));
        labelText.setAttribute('y', String(y - 4));
        labelText.setAttribute('text-anchor', 'middle');
        labelText.textContent = String(cluster.label || cluster.cluster_id);
        svg.appendChild(labelText);
        const count = document.createElementNS(svgNs, 'text');
        count.setAttribute('class', 'cluster-summary');
        count.setAttribute('x', String(x));
        count.setAttribute('y', String(y + 12));
        count.setAttribute('text-anchor', 'middle');
        count.textContent = (cluster.member_ids || []).length + ' members';
        svg.appendChild(count);
      }
    }

    function renderMembers() {
      const root = document.getElementById('members');
      const first = clusterGraphs[0];
      const clusters = first ? (first.clusters || []) : [];
      if (!clusters.length) {
        root.className = 'members-list muted';
        root.textContent = 'No clusters loaded.';
        return;
      }
      root.className = 'members-list';
      // Each card's label and summary are cartographer prose; they mount and are
      // filled from the raw values below, never concatenated into the string.
      const mounts = [];
      root.innerHTML = clusters.map(cluster => {
        const members = (cluster.member_ids || []).map(m => '<code>' + esc(m) + '</code>').join(', ') || '<i>(empty)</i>';
        const warnings = (cluster.quality_warnings || []).concat(cluster.computed_quality_warnings || []).map(w =>
          '<span class="warning-pill">' + esc(w.kind || 'warning') + '</span>'
        ).join('');
        const label = String(cluster.label || cluster.cluster_id || '');
        const summary = String(cluster.summary || '');
        const labelSlot = mounts.push(label) - 1;
        const summarySlot = mounts.push(summary) - 1;
        return '<div class="card"><b data-tex="' + labelSlot + '">' + esc(label) + '</b> ' + warnings +
          '<div class="muted" data-tex="' + summarySlot + '">' + esc(summary) + '</div>' +
          '<div>' + members + '</div>' +
          '</div>';
      }).join('');
      mountTex(root, mounts);
    }

    /** Replace each mount's escaped placeholder with the rendered form of the raw
     *  text it stands for. Without the runtime the placeholder is the view. */
    function mountTex(root, mounts) {
      if (!window.OPSmartField) { return; }
      root.querySelectorAll('[data-tex]').forEach(el => {
        const slot = Number(el.getAttribute('data-tex'));
        if (mounts[slot] != null) { window.OPSmartField.renderTexInto(el, mounts[slot]); }
      });
    }

    function renderEventLog() {
      const log = document.getElementById('eventLog');
      if (lastEvent) {
        log.textContent = 'Last event: ' + lastEvent.name + ' rev=' + lastEvent.revision + ' at ' + lastEvent.at;
      }
    }

    function renderResults() {
      const root = document.getElementById('results');
      if (!filterTag) {
        root.className = 'muted';
        root.textContent = 'Enter a cluster name above and click Filter.';
        return;
      }
      if (!results.length) {
        root.className = 'muted';
        root.textContent = 'No nodes matched cluster:' + filterTag + '.';
        return;
      }
      root.className = '';
      root.innerHTML = results.map(item => {
        const label = String(item.label || item.title || JSON.stringify(item));
        const snippet = String(item.snippet || item.summary || '');
        return '<div class="result"><b>' + esc(label) + '</b> ' + esc(snippet) + '</div>';
      }).join('');
    }

    function esc(value) { return String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch])); }
    vscode.postMessage({ type: 'ready' });
  </script>
</body>
</html>`;
}
