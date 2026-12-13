import * as vscode from "vscode";

import { BackendClient } from "../backendClient";
import { OpenPhysicsWebviewPanel, WebviewPanelOptions } from "./webviewPanelBase";
import { baseStyles, nonce } from "./shared";

export interface SubstitutionInspectorDeps {
  client: BackendClient;
  workspaceRoot: string | undefined;
  appendLine: (line: string) => void;
}

/**
 * Lists every declared substitution token, its owning capability, the
 * dotted source callable, and (when the daemon has resolved it during the
 * last compose) the current value or error state. Authors use this to
 * confirm a `{{token}}` is registered before referencing it in body prose.
 */
export class SubstitutionInspectorPanel extends OpenPhysicsWebviewPanel {
  /** Editor view type. The revival registry in `extension.ts` keys on it,
   *  so it is the class's own published name rather than a literal. */
  static readonly viewType = "openphysicsSubstitutionInspector";

  private client: BackendClient;

  protected readonly options: WebviewPanelOptions = {
    viewType: SubstitutionInspectorPanel.viewType,
    title: "OpenPhysics Substitution Inspector",
    viewColumn: vscode.ViewColumn.Active,
  };

  constructor(private readonly deps: SubstitutionInspectorDeps) {
    super();
    this.client = deps.client;
  }

  setClient(client: BackendClient): void {
    this.client = client;
  }

  async open(): Promise<void> {
    this.ensurePanel();
    await this.refresh();
  }

  async refresh(): Promise<void> {
    if (!this.hasPanel) {
      return;
    }
    try {
      const tokens = await this.client.skillSubstitutions();
      this.post("state", { tokens });
    } catch (error) {
      this.deps.appendLine(`Substitution inspector refresh failed: ${
        error instanceof Error ? error.message : String(error)
      }`);
      this.post("state", { tokens: [], error: error instanceof Error ? error.message : String(error) });
    }
  }

  protected async handleMessage(message: any): Promise<void> {
    if (message?.type === "refresh") {
      await this.refresh();
    }
  }

  protected handleError(error: unknown): void {
    const message = error instanceof Error ? error.message : String(error);
    this.deps.appendLine(`Substitution inspector error: ${message}`);
  }

  protected renderHtml(_webview: vscode.Webview): string {
    const scriptNonce = nonce();
    return /* html */ `
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${scriptNonce}'; style-src 'unsafe-inline';" />
  <style>
    ${baseStyles()}
    body { padding: 12px; }
    table { width: 100%; border-collapse: collapse; }
    th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid var(--vscode-panel-border); font-size: 12px; vertical-align: top; }
    th { font-weight: 600; color: var(--vscode-descriptionForeground); }
    code { font-family: var(--vscode-editor-font-family); font-size: 11px; }
    tr.error td { color: var(--vscode-errorForeground); }
    .empty { color: var(--vscode-descriptionForeground); }
  </style>
</head>
<body>
  <div class="toolbar">
    <h2 style="margin:0;font-size:14px;">Substitution tokens</h2>
    <button id="refresh" class="secondary">Refresh</button>
  </div>
  <div id="root">Loading…</div>
  <script nonce="${scriptNonce}">
    const vscode = acquireVsCodeApi();
    const root = document.getElementById('root');
    document.getElementById('refresh').addEventListener('click', () => {
      vscode.postMessage({ type: 'refresh' });
    });
    window.addEventListener('message', (event) => {
      const msg = event.data;
      if (msg?.type !== 'state') return;
      const tokens = msg.tokens || [];
      if (!tokens.length) {
        root.innerHTML = '<p class="empty">No substitution tokens declared by any enabled capability.</p>';
        return;
      }
      const rows = tokens.map(t => {
        const owner = t.owning_capability || '(unknown)';
        const value = t.error
          ? '<span style="color:var(--vscode-errorForeground)">error: ' + escapeHtml(t.error) + '</span>'
          : (t.current_value !== undefined && t.current_value !== null
              ? '<code>' + escapeHtml(t.current_value) + '</code>'
              : '<span class="empty">(not resolved)</span>');
        return '<tr class="' + (t.error ? 'error' : '') + '">'
          + '<td><code>{{' + escapeHtml(t.token) + '}}</code></td>'
          + '<td>' + escapeHtml(owner) + '</td>'
          + '<td>' + (t.source_callable ? '<code>' + escapeHtml(t.source_callable) + '</code>' : '') + '</td>'
          + '<td>' + value + '</td>'
          + '<td>' + escapeHtml(t.summary || '') + '</td>'
          + '</tr>';
      }).join('');
      root.innerHTML = '<table>'
        + '<thead><tr><th>Token</th><th>Capability</th><th>Source</th><th>Resolved value</th><th>Summary</th></tr></thead>'
        + '<tbody>' + rows + '</tbody></table>';
    });
    function escapeHtml(s) {
      return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    }
    vscode.postMessage({ type: 'ready' });
  </script>
</body>
</html>`;
  }
}
