import * as vscode from "vscode";

import type { BackendClient } from "../backendClient";
import type { HostStateMutationDependencies } from "../extensionCore";
import type { ExtensionSnapshot, OpenBinding } from "../types";
import { OpenPhysicsWebviewPanel, WebviewPanelOptions } from "./webviewPanelBase";
import { baseStyles, nonce } from "./shared";

export interface AttributionViewDeps {
  /** Resolve the current daemon client for each refresh/action. */
  clientProvider: () => Promise<BackendClient>;
  appendLine: (line: string) => void;
  /** Optional while the extension shell is being wired; slow state never falls back to HTTP here. */
  hostDependencies?: HostStateMutationDependencies;
}

type AttributionHostState = ExtensionSnapshot["host"];

interface FastRefreshFence {
  readonly viewEpoch: number;
  readonly requestEpoch: number;
}

const EMPTY_HOST_STATE: AttributionHostState = {
  connectionGeneration: "disconnected",
  applicability: {
    initializedResearchProject: false,
    authoringMode: false,
  },
  epoch: 0,
  loading: false,
  current: false,
  stale: false,
  disconnected: true,
};

/** Neutral compile-time adapter. Host readiness/capabilities never fall back to a direct client call. */
const NO_HOST_DEPENDENCIES: HostStateMutationDependencies = {
  hostStateProvider: () => EMPTY_HOST_STATE,
  ensureHostState: async () => undefined,
  rescanHostState: async () => undefined,
  invalidateHostState: () => undefined,
  scheduleHostState: () => undefined,
};

/**
 * Subagent-attribution resolution surface. The dashboard inbox raises
 * tier-1 items — `idless_brief_overlap` and `codex_hook_not_firing` — that
 * deep-link `kind: "readiness"`; both open this panel. It renders the three
 * resolutions to an id-less active-brief collision: reap a crashed subagent's
 * stale binding (`POST /sessions/reap-binding` per row), assert serial dispatch
 * (`integration.serial_dispatch`), and the attribution-hook repair guidance
 * (the `hook_approval` readiness row, whose prose is the active harness's).
 */
export class AttributionPanel extends OpenPhysicsWebviewPanel {
  /** Editor view type. The revival registry in `extension.ts` keys on it,
   *  so it is the class's own published name rather than a literal. */
  static readonly viewType = "openphysicsAttribution";

  private readonly hostDependencies: HostStateMutationDependencies;
  private viewEpoch = 0;
  private requestEpoch = 0;

  protected readonly options: WebviewPanelOptions = {
    viewType: AttributionPanel.viewType,
    title: "OpenPhysics Subagent Attribution",
    viewColumn: vscode.ViewColumn.Active,
  };

  constructor(private readonly deps: AttributionViewDeps) {
    super();
    this.hostDependencies = deps.hostDependencies ?? NO_HOST_DEPENDENCIES;
  }

  async open(): Promise<void> {
    if (!this.hasPanel) {
      this.viewEpoch += 1;
    }
    this.ensurePanel();
    await this.refresh();
  }

  /**
   * Fast-only lifecycle surface. It deliberately has no host publication,
   * ensure, invalidation, or scheduling side effects so shell fan-out can use
   * it while a slow host probe remains unresolved.
   */
  async refreshFast(): Promise<void> {
    await this.performFastRefresh();
  }

  /**
   * Full panel refresh: reuse the one fast request above, then republish the
   * cached host envelope and attach to the coordinator's detached ensure.
   */
  async refresh(): Promise<void> {
    const fence = await this.performFastRefresh();
    if (!fence) {
      return;
    }

    // Host readiness is shared with the shell. Initial publication is useful
    // for cached/stale state; the potentially slow ensure is deliberately
    // detached from this fast refresh.
    this.publishHostStateForRequest(
      this.hostDependencies.hostStateProvider(),
      fence.viewEpoch,
      fence.requestEpoch,
    );
    void this.ensureHostState(fence.viewEpoch, fence.requestEpoch);
  }

  private async performFastRefresh(): Promise<FastRefreshFence | undefined> {
    if (!this.hasPanel) {
      return undefined;
    }
    const viewEpoch = this.viewEpoch;
    const requestEpoch = ++this.requestEpoch;
    const client = await this.resolveClient(viewEpoch, requestEpoch);
    if (!client) {
      return undefined;
    }
    const [bindingsResult, settingsResult] = await Promise.all([
      client.openBindings()
        .then((response) => response.open_bindings)
        .catch((error) => {
          this.deps.appendLine(`Attribution: open-binding fetch failed: ${errorText(error)}`);
          return [] as OpenBinding[];
        }),
      client.getSettingsResolved()
        .then((resolved) => {
          const effective = (resolved.effective ?? {}) as Record<string, any>;
          return Boolean(effective.integration?.serial_dispatch);
        })
        .catch((error) => {
          this.deps.appendLine(`Attribution: settings fetch failed: ${errorText(error)}`);
          return false;
        }),
    ]);
    if (!this.canPost(viewEpoch, requestEpoch)) {
      return undefined;
    }
    this.postForEpoch("fast-state", {
      bindings: bindingsResult,
      serial_dispatch: settingsResult,
    }, viewEpoch, requestEpoch);
    return { viewEpoch, requestEpoch };
  }

  /** Shell-owned guarded host publication boundary used by central fan-out. */
  public publishHostState(host: AttributionHostState, epoch = this.viewEpoch): void {
    if (!this.canPost(epoch)) {
      return;
    }
    const payload = this.hostPayload(host);
    if (host.disconnected) {
      this.postForEpoch("host-disconnected", payload, epoch);
    } else if (host.current && host.readiness !== undefined) {
      this.postForEpoch("host-result", payload, epoch);
    } else if (host.error) {
      this.postForEpoch("host-error", { ...payload, message: host.error }, epoch);
    } else {
      this.postForEpoch("host-loading", payload, epoch);
    }
  }

  protected onPanelDisposed(): void {
    // Both fences advance so a detached host result cannot cross a close/reopen
    // boundary or overwrite a newer refresh's fast state.
    this.viewEpoch += 1;
    this.requestEpoch += 1;
  }

  private hostPayload(host: AttributionHostState): Record<string, unknown> {
    const payload: Record<string, unknown> = {
      // A current flag without an envelope is not authoritative readiness;
      // render it as unknown rather than claiming that no hook problem exists.
      hostCurrent: host.current && host.readiness !== undefined,
      hostLoading: host.loading,
      hostStale: host.stale,
      hostDisconnected: host.disconnected,
      hostEpoch: host.epoch,
      // Explicit nulls clear a prior display when a new unresolved/error
      // envelope has no retained readiness value.
      provider: host.readiness?.provider ?? null,
      hook: host.readiness
        ? host.readiness.checks.find(
          (check) => check.id === "hook_approval" || check.id === "hook_trust",
        ) ?? null
        : null,
    };
    if (host.completedAt !== undefined) {
      payload.completedAt = host.completedAt;
    }
    return payload;
  }

  private async ensureHostState(viewEpoch: number, requestEpoch: number): Promise<void> {
    try {
      await this.hostDependencies.ensureHostState();
    } catch (error) {
      // The coordinator normally publishes errors itself. Keep the optional
      // adapter detached and prevent an unhandled rejection during a close.
      this.deps.appendLine(`Attribution host-state ensure failed: ${errorText(error)}`);
      return;
    }
    if (!this.canPost(viewEpoch, requestEpoch)) {
      return;
    }
    this.publishHostStateForRequest(
      this.hostDependencies.hostStateProvider(),
      viewEpoch,
      requestEpoch,
    );
  }

  private async resolveClient(
    viewEpoch: number,
    requestEpoch: number,
  ): Promise<BackendClient | undefined> {
    let client: BackendClient;
    try {
      client = await this.deps.clientProvider();
    } catch (error) {
      if (this.canPost(viewEpoch, requestEpoch)) {
        this.deps.appendLine(`Attribution: client resolution failed: ${errorText(error)}`);
      }
      return undefined;
    }
    // Resolve and capture the endpoint only while this request still owns the
    // current view. A restart/reopen cannot let a late old client call begin.
    if (!this.canPost(viewEpoch, requestEpoch)) {
      return undefined;
    }
    return client;
  }

  private publishHostStateForRequest(
    host: AttributionHostState,
    viewEpoch: number,
    requestEpoch: number,
  ): void {
    if (!this.canPost(viewEpoch, requestEpoch)) {
      return;
    }
    this.publishHostState(host, viewEpoch);
  }

  private canPost(viewEpoch: number, requestEpoch?: number): boolean {
    return this.hasPanel
      && viewEpoch === this.viewEpoch
      && (requestEpoch === undefined || requestEpoch === this.requestEpoch);
  }

  /** Keep the epoch check adjacent to every outbound post after an await. */
  private postForEpoch(
    type: string,
    payload: Record<string, unknown>,
    viewEpoch: number,
    requestEpoch?: number,
  ): boolean {
    if (!this.canPost(viewEpoch, requestEpoch)) {
      return false;
    }
    this.post(type, payload);
    return true;
  }

  protected async handleMessage(message: any): Promise<void> {
    const viewEpoch = this.viewEpoch;
    const requestEpoch = ++this.requestEpoch;
    switch (message?.type) {
      case "reap": {
        const sessionId = String(message.session_id || "");
        if (!sessionId) {
          return;
        }
        const client = await this.resolveClient(viewEpoch, requestEpoch);
        if (!client) {
          return;
        }
        try {
          await client.reapBinding(sessionId);
        } finally {
          if (this.canPost(viewEpoch, requestEpoch)) {
            await this.refresh();
          }
        }
        return;
      }
      case "toggle-serial": {
        const client = await this.resolveClient(viewEpoch, requestEpoch);
        if (!client) {
          return;
        }
        let succeeded = false;
        try {
          await client.patchSetting("integration.serial_dispatch", Boolean(message.value), "project");
          succeeded = true;
        } catch (error) {
          // A failed patch leaves the checkbox where the user clicked; the
          // refresh snaps it back to persisted truth before the error toast.
          await this.refresh();
          throw error;
        }
        if (succeeded) {
          // Serial dispatch is represented by readiness. Invalidate at the
          // confirmed mutation boundary, refresh the fast model, and schedule
          // shared host work even if the panel closes or SSE is absent.
          this.hostDependencies.invalidateHostState();
          try {
            await this.refreshFast();
          } finally {
            this.hostDependencies.scheduleHostState();
          }
        }
        return;
      }
      case "refresh":
        await this.refresh();
        return;
      default:
        return;
    }
  }

  protected handleError(error: unknown): void {
    this.deps.appendLine(`Attribution view error: ${errorText(error)}`);
    void vscode.window.showErrorMessage(
      `OpenPhysics attribution action failed: ${errorText(error)}`,
    );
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
    h3 { margin: 18px 0 6px; font-size: 13px; }
    .intro { color: var(--vscode-descriptionForeground); font-size: 12px; margin-bottom: 8px; }
    .card { border: 1px solid var(--vscode-panel-border); border-radius: 4px; padding: 8px 10px; margin-bottom: 6px; font-size: 12px; }
    .card.warn { border-color: var(--vscode-inputValidation-warningBorder, #b89500); }
    .card.ok { border-color: var(--vscode-charts-green, #388a34); }
    .binding { display: flex; align-items: center; gap: 8px; }
    .binding .grow { flex: 1; min-width: 0; }
    .binding .sid { font-family: var(--vscode-editor-font-family); font-size: 11px; word-break: break-all; }
    .binding .meta { color: var(--vscode-descriptionForeground); font-size: 11px; }
    .tag { display: inline-block; padding: 0 5px; border-radius: 3px; font-size: 10px; background: var(--vscode-badge-background); color: var(--vscode-badge-foreground); margin-left: 4px; }
    .empty { color: var(--vscode-descriptionForeground); }
    .toggle { display: flex; align-items: center; gap: 8px; }
    button { cursor: pointer; }
    .row-actions { margin-bottom: 10px; }
  </style>
</head>
<body>
  <div class="row-actions"><button id="refresh">Refresh</button></div>
  <p class="intro">Subagents were dispatched without per-agent identification, so OpenPhysics cannot reliably tell their work apart. Repair the identification hook, or release a crashed subagent's leftover task claim below.</p>

  <h3>Attribution hook</h3>
  <div id="hook"></div>

  <h3>Serial dispatch</h3>
  <div class="card">
    <label class="toggle"><input type="checkbox" id="serial" /> Dispatch subagents one at a time</label>
    <div class="meta">Turn this on only if your setup truly runs one subagent at a time — on a parallel setup it can credit work to the wrong task.</div>
  </div>

  <h3>Subagent task claims</h3>
  <div id="bindings"><span class="empty">Loading…</span></div>

  <script nonce="${scriptNonce}">
    const vscode = acquireVsCodeApi();
    const hookEl = document.getElementById('hook');
    const serialEl = document.getElementById('serial');
    const bindingsEl = document.getElementById('bindings');
    document.getElementById('refresh').addEventListener('click', () => vscode.postMessage({ type: 'refresh' }));
    serialEl.addEventListener('change', () => vscode.postMessage({ type: 'toggle-serial', value: serialEl.checked }));

    window.addEventListener('message', (event) => {
      const msg = event.data;
      if (msg?.type === 'fast-state') {
        // Fast state owns bindings/serial only; it must not erase host data.
        serialEl.checked = Boolean(msg.serial_dispatch);
        renderBindings(msg.bindings || []);
        return;
      }
      if (msg?.type === 'host-loading' || msg?.type === 'host-result'
        || msg?.type === 'host-error' || msg?.type === 'host-disconnected') {
        renderHook(msg.hook, msg.provider, msg);
      }
    });

    function renderHook(hook, provider, host) {
      if (host.hostDisconnected) {
        hookEl.innerHTML = '<div class="card"><span class="empty">Attribution hook status unavailable while the engine is disconnected.</span></div>';
        return;
      }
      if (!hook) {
        const providerText = provider ? ' for ' + escapeHtml(provider) : '';
        const text = host.hostCurrent
          ? 'No attribution-hook problem reported' + providerText + '.'
          : host.hostLoading
            ? 'Checking attribution hook' + providerText + '…'
            : 'Attribution hook status unknown' + providerText + '.';
        const detail = host.message ? '<div class="meta">' + escapeHtml(host.message) + '</div>' : '';
        hookEl.innerHTML = '<div class="card"><span class="empty">' + text + '</span>' + detail + '</div>';
        return;
      }
      const cls = hook.status === 'ready' ? 'ok' : (hook.status === 'warning' || hook.status === 'blocking' ? 'warn' : '');
      const stale = host.hostStale || !host.hostCurrent;
      const staleTag = stale ? '<span class="tag">stale; display-only</span>' : '';
      hookEl.innerHTML = '<div class="card ' + cls + '"><strong>' + escapeHtml(hook.label || 'Attribution hook')
        + '</strong> <span class="tag">' + escapeHtml(hook.status || '') + '</span>'
        + staleTag
        + '<div class="meta">' + escapeHtml(hook.message || '') + '</div></div>';
    }

    function renderBindings(bindings) {
      if (!bindings.length) {
        bindingsEl.innerHTML = '<div class="card"><span class="empty">No subagent holds a task right now.</span></div>';
        return;
      }
      bindingsEl.innerHTML = bindings.map(b => {
        const tags = (b.idless ? '<span class="tag">no id</span>' : '')
          + (b.reported ? '<span class="tag">reported</span>' : '');
        return '<div class="card binding">'
          + '<div class="grow"><div class="sid">' + escapeHtml(b.session_id) + tags + '</div>'
          + '<div class="meta">brief ' + escapeHtml(b.brief_id || '') + ' · started ' + escapeHtml(b.started_at || '') + '</div></div>'
          + '<button data-reap="' + escapeHtml(b.session_id) + '" title="Release this subagent&apos;s task claim">Release</button></div>';
      }).join('');
      for (const btn of bindingsEl.querySelectorAll('[data-reap]')) {
        btn.addEventListener('click', () => vscode.postMessage({ type: 'reap', session_id: btn.getAttribute('data-reap') }));
      }
    }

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
