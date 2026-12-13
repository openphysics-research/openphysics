import * as vscode from "vscode";

import { BackendClient } from "../backendClient";
import { OpenPhysicsWebviewPanel, WebviewPanelOptions } from "./webviewPanelBase";
import { baseStyles, nonce } from "./shared";

export interface PredicatePlaygroundDeps {
  client: BackendClient;
  workspaceRoot: string | undefined;
  appendLine: (line: string) => void;
}

interface RoleSummary {
  role_id: string;
  display_name: string;
}

interface PredicateCatalog {
  state: string[];
  staffing_attributes: string[];
  brief: string[];
}

/**
 * Authoring-mode playground for state / staffing predicates.
 *
 * The panel surfaces every predicate key the daemon recognises (`state.*`,
 * `staffing.*`, `brief.*`) as a free-form text input. When the user changes
 * a value or picks a role, the panel POSTs `/skills/authoring/preview` and
 * shows the resulting bundle text. The recomposition is debounced so
 * rapid toggling does not flood the daemon.
 */
export class PredicatePlaygroundPanel extends OpenPhysicsWebviewPanel {
  /** Editor view type. The revival registry in `extension.ts` keys on it,
   *  so it is the class's own published name rather than a literal. */
  static readonly viewType = "openphysicsPredicatePlayground";

  private client: BackendClient;

  protected readonly options: WebviewPanelOptions = {
    viewType: PredicatePlaygroundPanel.viewType,
    title: "OpenPhysics Predicate Playground",
    viewColumn: vscode.ViewColumn.Active,
  };

  constructor(private readonly deps: PredicatePlaygroundDeps) {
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
    const [roles, predicates] = await Promise.all([
      this.client.authoringRoles().catch(() => [] as RoleSummary[]),
      this.client.authoringPredicates().catch(() => ({
        state: [],
        staffing_attributes: [],
        brief: [],
        startup_brief_has: false,
      })),
    ]);
    this.post("state", {
      roles: roles.map(r => ({ role_id: r.role_id, display_name: r.display_name })),
      predicates: {
        state: predicates.state,
        staffing_attributes: predicates.staffing_attributes,
        brief: predicates.brief,
      } as PredicateCatalog,
    });
  }

  protected handleError(error: unknown): void {
    const message = error instanceof Error ? error.message : String(error);
    this.deps.appendLine(`OpenPhysics predicate playground error: ${message}`);
    vscode.window.showErrorMessage(`Predicate playground action failed: ${message}`);
  }

  protected async handleMessage(message: any): Promise<void> {
    if (message?.type !== "compose") {
      return;
    }
    const role = typeof message.role === "string" ? message.role : "";
    if (!role) {
      this.post("preview", { ok: false, body: "", diagnostics: [{ severity: "error", code: "no_role", message: "Pick a role." }] });
      return;
    }
    const stateOverrides = sanitize(message.state_overrides);
    const staffOverrides = sanitize(message.staff_overrides);
    try {
      const preview = await this.client.authoringPreview(role, {
        stateOverrides,
        staffOverrides,
      });
      const bundle = preview.bundles.find(b => b.role_id === role)
        ?? preview.bundles.find(b => b.bundle_kind === "staff");
      this.post("preview", {
        ok: preview.ok,
        body: bundle?.body ?? "",
        diagnostics: preview.diagnostics,
      });
    } catch (error) {
      const text = error instanceof Error ? error.message : String(error);
      this.post("preview", {
        ok: false,
        body: "",
        diagnostics: [{ severity: "error", code: "request_failed", message: text }],
      });
    }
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
    .layout { display: grid; grid-template-columns: 320px 1fr; gap: 12px; padding: 12px; height: calc(100vh - 24px); box-sizing: border-box; }
    .panel { display: flex; flex-direction: column; gap: 8px; min-height: 0; }
    .panel h2 { margin: 0 0 4px 0; font-size: 13px; text-transform: uppercase; color: var(--vscode-descriptionForeground); }
    .group { border: 1px solid var(--vscode-panel-border); border-radius: 4px; padding: 8px; overflow-y: auto; }
    .group label { display: flex; align-items: center; gap: 6px; margin-bottom: 4px; }
    .group label span { font-family: var(--vscode-editor-font-family); font-size: 11px; flex: 1; }
    .group input { width: 90px; font-family: var(--vscode-editor-font-family); font-size: 11px; }
    pre.preview { flex: 1; overflow: auto; padding: 8px; border: 1px solid var(--vscode-panel-border); border-radius: 4px; background: var(--vscode-textCodeBlock-background); font-family: var(--vscode-editor-font-family); font-size: 12px; }
    .diagnostics { font-size: 11px; color: var(--vscode-errorForeground); }
    .diagnostics .warning { color: var(--vscode-editorWarning-foreground); }
  </style>
</head>
<body>
  <div class="layout">
    <div class="panel">
      <select id="role"></select>
      <h2>state.*</h2>
      <div class="group" id="state-group"></div>
      <h2>staffing.&lt;role&gt;.* (free-form)</h2>
      <div class="group">
        <small class="muted">Enter keys like <code>staffing.calculator.assignment</code></small>
        <div id="staffing-group"></div>
        <button id="add-staffing" class="secondary">Add staffing key</button>
      </div>
    </div>
    <div class="panel">
      <h2>Bundle preview</h2>
      <pre class="preview" id="preview">Select a role to preview.</pre>
      <div class="diagnostics" id="diagnostics"></div>
    </div>
  </div>
  <script nonce="${scriptNonce}">
    const vscode = acquireVsCodeApi();
    const roleSelect = document.getElementById('role');
    const stateGroup = document.getElementById('state-group');
    const staffingGroup = document.getElementById('staffing-group');
    const previewEl = document.getElementById('preview');
    const diagEl = document.getElementById('diagnostics');
    const addStaffing = document.getElementById('add-staffing');

    let stateKeys = [];
    let stateValues = {};
    let staffingEntries = [];
    let debounceTimer = null;

    function scheduleCompose() {
      if (debounceTimer) clearTimeout(debounceTimer);
      debounceTimer = setTimeout(triggerCompose, 200);
    }

    function triggerCompose() {
      const role = roleSelect.value;
      if (!role) return;
      const stateOverrides = {};
      for (const key of stateKeys) {
        const raw = stateValues[key];
        if (raw === undefined || raw === '') continue;
        stateOverrides[key] = coerce(raw);
      }
      const staffOverrides = {};
      for (const entry of staffingEntries) {
        if (!entry.key) continue;
        if (entry.value === '') continue;
        staffOverrides[entry.key] = coerce(entry.value);
      }
      vscode.postMessage({
        type: 'compose',
        role,
        state_overrides: stateOverrides,
        staff_overrides: staffOverrides,
      });
    }

    function coerce(raw) {
      if (raw === 'true') return true;
      if (raw === 'false') return false;
      if (raw.match(/^-?\\d+$/)) return parseInt(raw, 10);
      return raw;
    }

    function renderStateGroup() {
      stateGroup.innerHTML = '';
      for (const key of stateKeys) {
        const label = document.createElement('label');
        const text = document.createElement('span');
        text.textContent = key;
        const input = document.createElement('input');
        input.type = 'text';
        input.placeholder = '(unset)';
        input.value = stateValues[key] ?? '';
        input.addEventListener('input', () => {
          stateValues[key] = input.value;
          scheduleCompose();
        });
        label.appendChild(text);
        label.appendChild(input);
        stateGroup.appendChild(label);
      }
    }

    function renderStaffingGroup() {
      staffingGroup.innerHTML = '';
      staffingEntries.forEach((entry, idx) => {
        const row = document.createElement('div');
        row.style.display = 'flex';
        row.style.gap = '4px';
        row.style.marginBottom = '4px';
        const keyInput = document.createElement('input');
        keyInput.type = 'text';
        keyInput.placeholder = 'staffing.role.attribute';
        keyInput.value = entry.key;
        keyInput.style.flex = '2';
        keyInput.addEventListener('input', () => { entry.key = keyInput.value; scheduleCompose(); });
        const valInput = document.createElement('input');
        valInput.type = 'text';
        valInput.placeholder = 'value';
        valInput.value = entry.value;
        valInput.style.flex = '1';
        valInput.addEventListener('input', () => { entry.value = valInput.value; scheduleCompose(); });
        const remove = document.createElement('button');
        remove.textContent = '–';
        remove.className = 'secondary';
        remove.addEventListener('click', () => {
          staffingEntries.splice(idx, 1);
          renderStaffingGroup();
          scheduleCompose();
        });
        row.appendChild(keyInput);
        row.appendChild(valInput);
        row.appendChild(remove);
        staffingGroup.appendChild(row);
      });
    }

    addStaffing.addEventListener('click', () => {
      staffingEntries.push({ key: '', value: '' });
      renderStaffingGroup();
    });
    roleSelect.addEventListener('change', scheduleCompose);

    window.addEventListener('message', (event) => {
      const msg = event.data;
      if (msg?.type === 'state') {
        const previousRole = roleSelect.value;
        roleSelect.innerHTML = '';
        const blank = document.createElement('option');
        blank.value = '';
        blank.textContent = '— Select role —';
        roleSelect.appendChild(blank);
        for (const role of msg.roles ?? []) {
          const opt = document.createElement('option');
          opt.value = role.role_id;
          opt.textContent = role.display_name + ' (' + role.role_id + ')';
          roleSelect.appendChild(opt);
        }
        if (previousRole) roleSelect.value = previousRole;
        stateKeys = msg.predicates?.state ?? [];
        renderStateGroup();
        scheduleCompose();
      } else if (msg?.type === 'preview') {
        previewEl.textContent = msg.body || '(no bundle)';
        const diagnostics = msg.diagnostics ?? [];
        diagEl.innerHTML = '';
        for (const d of diagnostics) {
          const div = document.createElement('div');
          div.className = d.severity === 'warning' ? 'warning' : '';
          div.textContent = d.severity.toUpperCase() + ' ' + d.code + ': ' + d.message;
          diagEl.appendChild(div);
        }
      }
    });

    vscode.postMessage({ type: 'ready' });
  </script>
</body>
</html>`;
  }
}

function sanitize(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}
