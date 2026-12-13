import * as vscode from "vscode";

import { BackendClient } from "../backendClient";
import { OpenPhysicsWebviewPanel, WebviewPanelOptions } from "./webviewPanelBase";
import { baseStyles, nonce } from "./shared";

export interface ReferencesViewDeps {
  client: BackendClient;
  workspaceRoot: string | undefined;
  appendLine: (line: string) => void;
}

/**
 * References-view panel. For a chosen fragment id (entered or picked from
 * the catalog), lists every role / capability that references it together
 * with the section it appears under. Wraps
 * ``GET /skills/references/{fragment_id}``.
 */
export class ReferencesViewPanel extends OpenPhysicsWebviewPanel {
  /** Editor view type. The revival registry in `extension.ts` keys on it,
   *  so it is the class's own published name rather than a literal. */
  static readonly viewType = "openphysicsReferencesView";

  private client: BackendClient;

  protected readonly options: WebviewPanelOptions = {
    viewType: ReferencesViewPanel.viewType,
    title: "OpenPhysics References",
    viewColumn: vscode.ViewColumn.Active,
  };

  constructor(private readonly deps: ReferencesViewDeps) {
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
      const tree = await this.client.skillSourceBlocks();
      const ids: string[] = [];
      for (const fragments of Object.values(tree.fragments)) {
        for (const fragment of fragments) {
          ids.push(fragment.fragment_id);
        }
      }
      ids.sort();
      this.post("state", { fragmentIds: ids });
    } catch (error) {
      this.deps.appendLine(`References view fragment-id fetch failed: ${
        error instanceof Error ? error.message : String(error)
      }`);
      this.post("state", { fragmentIds: [] });
    }
  }

  protected async handleMessage(message: any): Promise<void> {
    if (message?.type !== "lookup") {
      return;
    }
    const fragmentId = typeof message.fragment_id === "string" ? message.fragment_id.trim() : "";
    if (!fragmentId) {
      this.post("references", { fragment_id: "", references: [] });
      return;
    }
    try {
      const references = await this.client.skillBlockReferences(fragmentId);
      this.post("references", { fragment_id: fragmentId, references });
    } catch (error) {
      this.post("references", {
        fragment_id: fragmentId,
        references: [],
        error: error instanceof Error ? error.message : String(error),
      });
    }
  }

  protected handleError(error: unknown): void {
    const message = error instanceof Error ? error.message : String(error);
    this.deps.appendLine(`References view error: ${message}`);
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
    .controls { display: flex; gap: 8px; align-items: center; margin-bottom: 12px; }
    input[list] { flex: 1; }
    ul { list-style: none; padding-left: 0; }
    li { padding: 6px 8px; border: 1px solid var(--vscode-panel-border); border-radius: 4px; margin-bottom: 6px; font-size: 12px; }
    li .field { color: var(--vscode-descriptionForeground); font-family: var(--vscode-editor-font-family); font-size: 11px; }
    .empty { color: var(--vscode-descriptionForeground); }
  </style>
</head>
<body>
  <div class="controls">
    <input id="fragment" list="fragments" placeholder="fragment id (e.g. behavior_rule.escalate_on_unbounded_work)" />
    <button id="lookup">Look up</button>
    <datalist id="fragments"></datalist>
  </div>
  <div id="results"><span class="empty">Pick a fragment to see its references.</span></div>
  <script nonce="${scriptNonce}">
    const vscode = acquireVsCodeApi();
    const fragmentInput = document.getElementById('fragment');
    const fragmentsList = document.getElementById('fragments');
    const resultsEl = document.getElementById('results');
    document.getElementById('lookup').addEventListener('click', () => {
      vscode.postMessage({ type: 'lookup', fragment_id: fragmentInput.value });
    });
    fragmentInput.addEventListener('change', () => {
      vscode.postMessage({ type: 'lookup', fragment_id: fragmentInput.value });
    });
    window.addEventListener('message', (event) => {
      const msg = event.data;
      if (msg?.type === 'state') {
        fragmentsList.innerHTML = '';
        for (const id of msg.fragmentIds || []) {
          const opt = document.createElement('option');
          opt.value = id;
          fragmentsList.appendChild(opt);
        }
      } else if (msg?.type === 'references') {
        if (msg.error) {
          resultsEl.innerHTML = '<p class="empty">' + escapeHtml(msg.error) + '</p>';
          return;
        }
        const refs = msg.references || [];
        if (!refs.length) {
          resultsEl.innerHTML = '<p class="empty">No references to <code>' + escapeHtml(msg.fragment_id) + '</code>.</p>';
          return;
        }
        const items = refs.map(r => {
          const label = r.display_name || r.role_id || r.capability_id || r.block_id;
          const kindLabel = r.kind === 'role' ? 'role' : 'capability';
          return '<li><strong>' + escapeHtml(label) + '</strong> '
            + '<span class="field">(' + escapeHtml(kindLabel) + ' · ' + escapeHtml(r.field || '') + ')</span></li>';
        }).join('');
        resultsEl.innerHTML = '<p>' + refs.length + ' references to <code>' + escapeHtml(msg.fragment_id) + '</code>:</p><ul>' + items + '</ul>';
      }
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
