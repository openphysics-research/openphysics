import * as vscode from "vscode";
import { BackendClient } from "../backendClient";
import { baseStyles, nonce } from "./shared";
import { OpenPhysicsWebviewPanel, WebviewPanelOptions } from "./webviewPanelBase";
import {
  WorkflowPanelDeps,
  isProjectNotInitializedError,
  stringOrUndefined
} from "./_workflowShared";
import { SkillDiagnostics } from "../types";

export type WorkshopMode = "authoring" | "preview";

/**
 * Identity of the workshop view a diagnostics read is intended for.  It is
 * deliberately independent of the daemon connection: the diagnostics
 * coordinator owns connection-generation invalidation, while this panel owns
 * the mode/root/view lifecycle of its webview.
 */
export interface WorkshopDiagnosticsScope {
  readonly viewEpoch: number;
  readonly mode: WorkshopMode;
  readonly projectRoot: string | undefined;
}

export class SkillWorkshopPanel extends OpenPhysicsWebviewPanel {
  /** Editor view type. The revival registry in `extension.ts` keys on it,
   *  so it is the class's own published name rather than a literal. */
  static readonly viewType = "openphysicsSkillWorkshop";

  private mode: WorkshopMode = "authoring";
  private authoringProjectRoot?: string;
  private autoInitAttempted = false;
  private sourceBlocks: Array<{ block_id: string; path?: string | null }> = [];
  private viewEpoch = 0;

  protected readonly options: WebviewPanelOptions = {
    viewType: SkillWorkshopPanel.viewType,
    title: "OpenPhysics Skill Workshop",
    viewColumn: vscode.ViewColumn.Active
  };

  constructor(private readonly deps: WorkflowPanelDeps) {
    super();
  }

  setMode(mode: WorkshopMode): void {
    if (this.mode === mode) {
      return;
    }
    this.mode = mode;
    this.sourceBlocks = [];
    this.advanceViewEpoch();
  }

  setAuthoringProjectRoot(projectRoot: string | undefined): void {
    if (this.authoringProjectRoot === projectRoot) {
      return;
    }
    this.authoringProjectRoot = projectRoot;
    this.autoInitAttempted = false;
    this.sourceBlocks = [];
    if (this.mode === "authoring") {
      this.advanceViewEpoch();
    }
  }

  private projectRoot(): string | undefined {
    return this.mode === "authoring" ? this.authoringProjectRoot : undefined;
  }

  private async ensureFixtureInitialized(client: BackendClient): Promise<void> {
    if (this.mode !== "authoring" || !this.authoringProjectRoot) {
      return;
    }
    if (this.autoInitAttempted) {
      return;
    }
    this.autoInitAttempted = true;
    try {
      await client.initializeProject({ project_root: this.authoringProjectRoot });
    } catch (error) {
      this.deps.appendLine(
        `OpenPhysics authoring fixture initialization failed: ${error instanceof Error ? error.message : String(error)}`,
      );
    }
  }

  async open(): Promise<void> {
    const wasOpen = this.hasPanel;
    this.ensurePanel();
    if (!wasOpen) {
      this.advanceViewEpoch();
    }
    await this.refreshFast();
  }

  /**
   * Compatibility entry point for existing callers.  The full diagnostics
   * read intentionally moved to the diagnostics coordinator; this remains a
   * fast metadata/source refresh only.
   */
  async refresh(): Promise<void> {
    await this.refreshFast();
  }

  /** Refresh the lightweight workshop state; never requests diagnostics. */
  async refreshFast(): Promise<void> {
    if (!this.hasPanel) {
      return;
    }
    const scope = this.currentDiagnosticsScope();
    const client = await this.deps.clientProvider();
    if (!client || !this.isCurrentDiagnosticsScope(scope)) {
      return;
    }
    await this.ensureFixtureInitialized(client);
    if (!this.isCurrentDiagnosticsScope(scope)) {
      return;
    }
    const [manifests, sourceTree, stateSubscriptions, substitutions] = await Promise.all([
      this.fetchWithRetry(client, () => client.skillManifests(10, scope.projectRoot)),
      this.fetchWithRetry(client, () => client.skillSourceBlocks(scope.projectRoot))
        .catch(() => ({ skill_blocks: [], fragments: {} })),
      this.fetchWithRetry(client, () => client.skillStateSubscriptions(scope.projectRoot))
        .catch(() => []),
      client.skillSubstitutions().catch(() => []),
    ]);
    if (!this.isCurrentDiagnosticsScope(scope)) {
      return;
    }
    const tree = (sourceTree && typeof sourceTree === "object" && "skill_blocks" in sourceTree)
      ? sourceTree
      : { skill_blocks: [], fragments: {} };
    this.sourceBlocks = [
      ...tree.skill_blocks.map(b => ({ block_id: b.block_id, path: b.path })),
      ...Object.values(tree.fragments).flat().map(f => ({
        block_id: f.fragment_id,
        path: f.path
      }))
    ];
    this.postForDiagnosticsScope("fastState", scope, {
      manifests,
      sourceTree: tree,
      stateSubscriptions,
      substitutions,
      previewOnly: this.mode === "preview"
    });
  }

  /** A snapshot callers must pass back to the guarded diagnostics publishers. */
  currentDiagnosticsScope(): WorkshopDiagnosticsScope {
    return {
      viewEpoch: this.viewEpoch,
      mode: this.mode,
      projectRoot: this.projectRoot(),
    };
  }

  /** Publish an in-flight indicator only if this is still the active view. */
  publishDiagnosticsLoading(scope: WorkshopDiagnosticsScope): boolean {
    return this.postForDiagnosticsScope("diagnosticsLoading", scope);
  }

  /** Publish diagnostics only if their original mode/root/view still matches. */
  publishDiagnosticsResult(scope: WorkshopDiagnosticsScope, diagnostics: SkillDiagnostics): boolean {
    return this.postForDiagnosticsScope("diagnosticsResult", scope, { diagnostics });
  }

  /** Publish a diagnostics failure only if its view has not been superseded. */
  publishDiagnosticsError(scope: WorkshopDiagnosticsScope, error: unknown): boolean {
    return this.postForDiagnosticsScope("diagnosticsError", scope, {
      message: error instanceof Error ? error.message : String(error),
    });
  }

  /** Mark diagnostics unavailable only for the still-current workshop view. */
  publishDiagnosticsDisconnected(scope: WorkshopDiagnosticsScope): boolean {
    return this.postForDiagnosticsScope("diagnosticsDisconnected", scope);
  }

  protected onPanelDisposed(): void {
    // A completion from the disposed webview must never be delivered into a
    // later instance of the same panel.
    this.advanceViewEpoch();
  }

  private advanceViewEpoch(): void {
    this.viewEpoch += 1;
  }

  private isCurrentDiagnosticsScope(scope: WorkshopDiagnosticsScope): boolean {
    const current = this.currentDiagnosticsScope();
    return scope.viewEpoch === current.viewEpoch
      && scope.mode === current.mode
      && scope.projectRoot === current.projectRoot;
  }

  private postForDiagnosticsScope(
    type: string,
    scope: WorkshopDiagnosticsScope,
    payload: Record<string, unknown> = {},
  ): boolean {
    if (!this.isCurrentDiagnosticsScope(scope)) {
      return false;
    }
    this.post(type, {
      ...payload,
      viewEpoch: scope.viewEpoch,
      mode: scope.mode,
      projectRoot: scope.projectRoot,
    });
    return true;
  }

  protected handleError(error: unknown): void {
    const message = error instanceof Error ? error.message : String(error);
    this.deps.appendLine(`OpenPhysics Skill Workshop action failed: ${message}`);
    vscode.window.showErrorMessage(`OpenPhysics Skill Workshop action failed: ${message}`);
  }

  protected renderHtml(): string {
    return diagnosticsHtml();
  }

  protected async handleMessage(message: any): Promise<void> {
    const scope = this.currentDiagnosticsScope();
    const client = await this.deps.clientProvider();
    if (!client || !this.isCurrentDiagnosticsScope(scope)) {
      return;
    }
    if (message.type === "compose") {
      if (scope.mode === "preview") {
        this.postForDiagnosticsScope("previewOnlyNotice", scope, { action: "compose" });
        return;
      }
      await this.fetchWithRetry(client, () => client.composeSkills(scope.projectRoot));
      await this.deps.refresh();
    } else if (message.type === "preview") {
      const preview = await this.fetchWithRetry(client, () =>
        client.skillArtifactPreview(
          stringOrUndefined(message.manifest_id),
          stringOrUndefined(message.target_id),
          scope.projectRoot,
        ),
      );
      this.postForDiagnosticsScope("preview", scope, { preview });
    } else if (message.type === "diff") {
      await this.openDiff(client, stringOrUndefined(message.target_id), scope);
    } else if (message.type === "fixtureMatrix") {
      // The one read that asks the daemon to compose the staffing fixtures.
      // It is sent when the fixture-matrix section is opened, so the polled
      // diagnostics read stays a single composition.
      const withFixtures = await this.fetchWithRetry(client, () =>
        client.skillDiagnostics(scope.projectRoot, { includeFixtureMatrix: true }),
      );
      this.postForDiagnosticsScope("fixtureMatrix", scope, {
        rows: withFixtures.fixture_matrix || [],
      });
    } else if (message.type === "openBlock") {
      if (scope.mode === "preview") {
        this.postForDiagnosticsScope("previewOnlyNotice", scope, { action: "openBlock" });
        return;
      }
      await this.openBlock(client, stringOrUndefined(message.block_id), scope);
    } else if (message.type === "invoke-command") {
      const commandId = stringOrUndefined(message.command);
      if (commandId && commandId.startsWith("openphysics.")) {
        await vscode.commands.executeCommand(commandId);
      }
    }
  }

  private async openDiff(
    client: BackendClient,
    targetId: string | undefined,
    scope: WorkshopDiagnosticsScope,
  ): Promise<void> {
    const provider = this.deps.skillDiffProvider;
    if (!provider) {
      vscode.window.showErrorMessage("OpenPhysics skill diff provider is not registered.");
      return;
    }
    const diff = await this.fetchWithRetry(client, () =>
      client.skillArtifactDiff(targetId, scope.projectRoot),
    );
    const resolvedTargetId = diff.target_id || targetId || "skill-artifact";
    if (diff.in_sync) {
      vscode.window.showInformationMessage(
        `OpenPhysics skill artifact "${resolvedTargetId}" is in sync with the latest manifest.`
      );
      return;
    }
    const persistedUri = provider.set("persisted", resolvedTargetId, diff.persisted_content || "");
    const currentUri = provider.set("current", resolvedTargetId, diff.current_content || "");
    const title = `OpenPhysics skill ${resolvedTargetId}: persisted ↔ current`;
    await vscode.commands.executeCommand("vscode.diff", persistedUri, currentUri, title);
    this.postForDiagnosticsScope("diffStatus", scope, {
      target_id: resolvedTargetId,
      in_sync: diff.in_sync,
      available_targets: diff.available_targets
    });
  }

  private async openBlock(
    client: BackendClient,
    blockId: string | undefined,
    scope: WorkshopDiagnosticsScope,
  ): Promise<void> {
    if (!blockId) {
      return;
    }
    const cached = this.sourceBlocks.find(block => block.block_id === blockId);
    if (cached?.path) {
      const document = await vscode.workspace.openTextDocument(vscode.Uri.file(cached.path));
      await vscode.window.showTextDocument(document, vscode.ViewColumn.One);
      return;
    }
    const block = await client.skillSourceBlock(blockId, scope.projectRoot);
    const document = await vscode.workspace.openTextDocument({
      language: "markdown",
      content: `---\n${JSON.stringify(block.metadata, null, 2)}\n---\n\n${block.body}`
    });
    await vscode.window.showTextDocument(document, vscode.ViewColumn.One);
  }

  private async fetchWithRetry<T>(
    client: BackendClient,
    call: () => Promise<T>,
  ): Promise<T> {
    try {
      return await call();
    } catch (error) {
      if (
        this.mode !== "authoring" ||
        !this.authoringProjectRoot ||
        !isProjectNotInitializedError(error)
      ) {
        throw error;
      }
      try {
        await client.initializeProject({ project_root: this.authoringProjectRoot });
      } catch (initError) {
        this.deps.appendLine(
          `OpenPhysics authoring fixture initialization failed: ${initError instanceof Error ? initError.message : String(initError)}`,
        );
        throw error;
      }
      return await call();
    }
  }
}

function diagnosticsHtml(): string {
  const token = nonce();
  return `<!doctype html>
<html>
<head>
  <meta charset="UTF-8">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${token}'; style-src 'unsafe-inline';">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <style>
    ${baseStyles()}
    .layout { padding: 12px; display: flex; flex-direction: column; gap: 16px; }
    .row { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
    textarea { width: 100%; min-height: 40vh; box-sizing: border-box; font-family: var(--vscode-editor-font-family); }
    .bundle { border: 1px solid var(--vscode-panel-border); border-radius: 4px; padding: 8px 10px; margin-bottom: 8px; }
    .bundle h4 { margin: 0 0 4px 0; }
    .bundle .meta { font-size: 11px; color: var(--vscode-descriptionForeground); margin-bottom: 6px; }
    .pill { display: inline-block; background: var(--vscode-badge-background); color: var(--vscode-badge-foreground); padding: 1px 6px; border-radius: 8px; margin-right: 4px; font-size: 11px; }
    .source-link { color: var(--vscode-textLink-foreground); cursor: pointer; text-decoration: underline; margin-right: 6px; }
    .catalog-item { border-top: 1px solid var(--vscode-panel-border); padding: 8px 0; }
    .catalog-item:first-child { border-top: 0; }
    .warning { color: var(--vscode-editorWarning-foreground); }
    h2 { margin: 0 0 8px 0; }
    h3 { margin: 0 0 6px 0; font-size: 12px; text-transform: uppercase; color: var(--vscode-descriptionForeground); }
    details > summary { cursor: pointer; user-select: none; }
    pre { white-space: pre-wrap; word-break: break-word; }
  </style>
</head>
<body>
  <div class="toolbar">
    <button id="compose">Compose/Apply</button>
    <button id="preview">Preview Artifact</button>
    <button id="diff">Diff vs. Last Manifest</button>
    <select id="target" title="Render target to preview or diff."></select>
    <span id="status" class="muted"></span>
  </div>
  <div class="toolbar" id="authoringToolbar" style="display:none;">
    <button id="scaffoldRole" class="secondary">New role…</button>
    <button id="scaffoldCapability" class="secondary">New capability…</button>
    <button id="openPlayground" class="secondary">Predicate playground</button>
    <button id="openSubstitutions" class="secondary">Substitution inspector</button>
    <button id="openReferences" class="secondary">References view</button>
    <button id="openTmpConfig" class="secondary">Edit .tmp/config.json</button>
  </div>
  <div class="layout">
    <section>
      <h2>Current bundles</h2>
      <div id="bundles" class="muted">No composition loaded.</div>
    </section>
    <section class="row">
      <div>
        <h2>Issues</h2>
        <h3>Source validation</h3>
        <div id="sourceValidation" class="muted">No issues.</div>
        <h3 style="margin-top:10px;">Composition diagnostics</h3>
        <div id="composeDiagnostics" class="muted">No issues.</div>
      </div>
      <div>
        <h2>Artifact preview</h2>
        <textarea id="previewText" placeholder="Click 'Preview Artifact' to load a rendered target."></textarea>
        <pre id="previewMeta" class="muted">No artifact loaded.</pre>
      </div>
    </section>
    <section>
      <h2>Authoring reference</h2>
      <details>
        <summary id="substitutionSummary">Available substitutions (0)</summary>
        <div id="substitutions" class="muted">No substitutions loaded.</div>
      </details>
    </section>
    <section>
      <h2>Compositor health</h2>
      <details>
        <summary>Stale-check summary</summary>
        <pre id="staleSummary"></pre>
      </details>
      <details id="fixtureMatrixSection">
        <summary>Fixture matrix</summary>
        <pre id="fixtureMatrix">Open to compose the staffing fixtures.</pre>
      </details>
      <details>
        <summary>Raw diagnostics payload</summary>
        <pre id="rawDiagnostics"></pre>
      </details>
    </section>
  </div>
  <script nonce="${token}">
    const vscode = acquireVsCodeApi();
    let diagnostics = {};
    let manifests = [];
    let sourceBlocks = [];
    let substitutions = [];
    let diagnosticsState = 'unavailable';
    let diagnosticsMessage = '';
    let activeView;
    // The fixture matrix is five compositions the ordinary diagnostics read
    // does not run, so it is fetched by its own request and held apart from
    // the diagnostics payload.
    let fixtureMatrixRows = null;
    let fixtureMatrixPending = false;

    function esc(value) {
      return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) {
        return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
      });
    }

    function renderIssues(containerId, items) {
      const container = document.getElementById(containerId);
      if (!Array.isArray(items) || items.length === 0) {
        container.innerHTML = '<span class="muted">No issues.</span>';
        return;
      }
      container.innerHTML = items.map(function (item) {
        const severity = esc(item.severity || 'error');
        const code = esc(item.code || '');
        const message = esc(item.message || '');
        const blockId = item.block_id ? '<span class="pill">' + esc(item.block_id) + '</span>' : '';
        return '<div><span class="pill">' + severity + '</span><span class="pill">' + code + '</span>' + blockId + ' ' + message + '</div>';
      }).join('');
    }

    function renderBundles(current) {
      const container = document.getElementById('bundles');
      const bundles = (current && Array.isArray(current.bundles)) ? current.bundles : [];
      if (!bundles.length) {
        container.innerHTML = '<span class="muted">No composition loaded.</span>';
        return;
      }
      container.innerHTML = bundles.map(function (bundle) {
        const sourceLinks = (bundle.source_block_ids || []).map(function (id) {
          return '<span class="source-link" data-block="' + esc(id) + '">' + esc(id) + '</span>';
        }).join('');
        return '<div class="bundle">' +
          '<h4>' + esc(bundle.bundle_id || '(unknown)') + '</h4>' +
          '<div class="meta">kind=' + esc(bundle.bundle_kind || '') +
          ' · roles=' + esc((bundle.roles || []).join(', ') || 'none') +
          ' · words=' + esc(bundle.word_count) +
          ' · hash=' + esc((bundle.content_hash || '').slice(0, 12)) + '</div>' +
          '<div>' + (sourceLinks || '<span class="muted">no source blocks</span>') + '</div>' +
        '</div>';
      }).join('');
      Array.from(container.querySelectorAll('.source-link')).forEach(function (el) {
        el.addEventListener('click', function () {
          vscode.postMessage({ type: 'openBlock', block_id: el.getAttribute('data-block') });
        });
      });
    }

    function renderSubstitutions(entries) {
      const summary = document.getElementById('substitutionSummary');
      const container = document.getElementById('substitutions');
      const items = Array.isArray(entries) ? entries : [];
      summary.textContent = 'Available substitutions (' + items.length + ')';
      if (!items.length) {
        container.innerHTML = '<span class="muted">No substitutions reported.</span>';
        return;
      }
      container.innerHTML = items.map(function (item) {
        const owner = item.owning_capability ? 'capability ' + item.owning_capability : 'built-in';
        const token = '{{' + String(item.token || '') + '}}';
        const value = typeof item.current_value === 'string' && item.current_value
          ? '<details><summary>Current value</summary><pre>' + esc(item.current_value) + '</pre></details>'
          : '';
        const error = item.error
          ? '<div class="warning">Error: ' + esc(item.error) + '</div>'
          : '';
        return '<div class="catalog-item">' +
          '<div><code>' + esc(token) + '</code> <span class="pill">' + esc(owner) + '</span>' +
          (item.error ? '<span class="pill warning">error</span>' : '') + '</div>' +
          '<div class="muted">' + esc(item.summary || '') + '</div>' +
          error +
          value +
        '</div>';
      }).join('');
    }

    function scopeOf(message) {
      if (!message || typeof message.viewEpoch !== 'number' ||
          (message.mode !== 'authoring' && message.mode !== 'preview')) {
        return undefined;
      }
      return {
        viewEpoch: message.viewEpoch,
        mode: message.mode,
        projectRoot: typeof message.projectRoot === 'string' ? message.projectRoot : undefined,
      };
    }

    // The host includes this identity on every workshop-state message. A
    // slower read for an old root/mode must not repaint the newer view.
    function acceptsCurrentView(message) {
      const incoming = scopeOf(message);
      if (!incoming) return false;
      if (!activeView || incoming.viewEpoch > activeView.viewEpoch) {
        activeView = incoming;
        diagnostics = {};
        diagnosticsState = 'unavailable';
        diagnosticsMessage = '';
        return true;
      }
      return incoming.viewEpoch === activeView.viewEpoch &&
        incoming.mode === activeView.mode &&
        incoming.projectRoot === activeView.projectRoot;
    }

    function renderDiagnostics() {
      const status = document.getElementById('status');
      if (diagnosticsState === 'loading') {
        status.textContent = 'loading diagnostics…';
      } else if (diagnosticsState === 'error') {
        status.textContent = diagnosticsMessage || 'diagnostics failed';
      } else if (diagnosticsState === 'disconnected') {
        status.textContent = 'diagnostics unavailable while disconnected';
      } else if (diagnosticsState === 'result') {
        status.textContent = diagnostics.ok ? 'composition ok' : 'issues present';
      } else {
        status.textContent = 'diagnostics unavailable';
      }
      renderBundles(diagnostics.current || {});
      renderIssues('sourceValidation', diagnostics.source_validation || []);
      renderIssues('composeDiagnostics', (diagnostics.current || {}).diagnostics || []);
      document.getElementById('staleSummary').textContent = JSON.stringify(diagnostics.stale_summary || {}, null, 2);
      renderFixtureMatrix();
      document.getElementById('rawDiagnostics').textContent = diagnosticsState === 'error'
        ? diagnosticsMessage
        : diagnosticsState === 'disconnected'
          ? 'Diagnostics unavailable while disconnected.'
          : JSON.stringify(diagnostics, null, 2);
    }

    function renderFixtureMatrix() {
      const pre = document.getElementById('fixtureMatrix');
      if (!pre) {
        return;
      }
      if (fixtureMatrixRows) {
        pre.textContent = JSON.stringify(fixtureMatrixRows, null, 2);
      } else {
        pre.textContent = fixtureMatrixPending
          ? 'composing staffing fixtures…'
          : 'Open to compose the staffing fixtures.';
      }
    }

    function requestFixtureMatrix() {
      const section = document.getElementById('fixtureMatrixSection');
      if (!section || !section.open || fixtureMatrixPending) {
        return;
      }
      fixtureMatrixPending = true;
      renderFixtureMatrix();
      vscode.postMessage({ type: 'fixtureMatrix' });
    }

    function renderFastState(message) {
      manifests = message.manifests || [];
      sourceBlocks = message.sourceBlocks || [];
      substitutions = message.substitutions || [];
      const authoringToolbar = document.getElementById('authoringToolbar');
      if (authoringToolbar) {
        authoringToolbar.style.display = message.previewOnly ? 'none' : 'flex';
      }
      renderSubstitutions(substitutions);

      const targets = (((manifests[0] || {}).manifest || {}).render_targets) || [];
      const select = document.getElementById('target');
      const previousValue = select.value;
      select.innerHTML = targets.map(function (t) {
        return '<option value="' + esc(t.target_id || '') + '">' + esc(t.target_id || '(unnamed)') + '</option>';
      }).join('');
      if (previousValue && Array.from(select.options).some(function (o) { return o.value === previousValue; })) {
        select.value = previousValue;
      }
    }

    window.addEventListener('message', function (event) {
      const message = event.data;
      if (message.type === 'fastState' && acceptsCurrentView(message)) {
        renderFastState(message);
        // Do not clear diagnostics here: a same-scope fast read can arrive
        // after the coordinator's diagnostics result.
        renderDiagnostics();
      } else if (message.type === 'diagnosticsLoading' && acceptsCurrentView(message)) {
        diagnosticsState = 'loading';
        diagnosticsMessage = '';
        renderDiagnostics();
      } else if (message.type === 'diagnosticsResult' && acceptsCurrentView(message)) {
        diagnostics = message.diagnostics || {};
        diagnosticsState = 'result';
        diagnosticsMessage = '';
        // A newer composition landed, so any fixture rows on screen describe a
        // composition that has moved. Re-run them only for an open section.
        fixtureMatrixRows = null;
        renderDiagnostics();
        requestFixtureMatrix();
      } else if (message.type === 'diagnosticsError' && acceptsCurrentView(message)) {
        diagnostics = {};
        diagnosticsState = 'error';
        diagnosticsMessage = String(message.message || 'diagnostics failed');
        renderDiagnostics();
      } else if (message.type === 'diagnosticsDisconnected' && acceptsCurrentView(message)) {
        diagnostics = {};
        diagnosticsState = 'disconnected';
        diagnosticsMessage = '';
        renderDiagnostics();
      } else if (message.type === 'fixtureMatrix' && acceptsCurrentView(message)) {
        fixtureMatrixPending = false;
        fixtureMatrixRows = message.rows || [];
        renderFixtureMatrix();
      }
      if (message.type === 'preview' && acceptsCurrentView(message)) {
        document.getElementById('previewText').value = message.preview.content || '';
        const meta = Object.assign({}, message.preview);
        delete meta.content;
        document.getElementById('previewMeta').textContent = JSON.stringify(meta, null, 2);
      }
    });

    document.getElementById('compose').onclick = function () { vscode.postMessage({ type: 'compose' }); };
    document.getElementById('preview').onclick = function () {
      const manifest = manifests[0] || {};
      const targetId = document.getElementById('target').value || (((manifest.manifest || {}).render_targets || [])[0] || {}).target_id;
      vscode.postMessage({ type: 'preview', manifest_id: manifest.manifest_id, target_id: targetId });
    };
    document.getElementById('diff').onclick = function () {
      const targetId = document.getElementById('target').value;
      vscode.postMessage({ type: 'diff', target_id: targetId });
    };
    const fixtureMatrixSection = document.getElementById('fixtureMatrixSection');
    if (fixtureMatrixSection) {
      fixtureMatrixSection.addEventListener('toggle', function () {
        if (fixtureMatrixSection.open) {
          requestFixtureMatrix();
        } else {
          // Nothing will render a late arrival into a closed section, and a
          // request that failed must not leave the next open waiting on it.
          fixtureMatrixPending = false;
        }
      });
    }
    const scaffoldRoleBtn = document.getElementById('scaffoldRole');
    if (scaffoldRoleBtn) scaffoldRoleBtn.onclick = function () { vscode.postMessage({ type: 'invoke-command', command: 'openphysics.scaffoldRole' }); };
    const scaffoldCapBtn = document.getElementById('scaffoldCapability');
    if (scaffoldCapBtn) scaffoldCapBtn.onclick = function () { vscode.postMessage({ type: 'invoke-command', command: 'openphysics.scaffoldCapability' }); };
    const playgroundBtn = document.getElementById('openPlayground');
    if (playgroundBtn) playgroundBtn.onclick = function () { vscode.postMessage({ type: 'invoke-command', command: 'openphysics.openPredicatePlayground' }); };
    const subBtn = document.getElementById('openSubstitutions');
    if (subBtn) subBtn.onclick = function () { vscode.postMessage({ type: 'invoke-command', command: 'openphysics.openSubstitutionInspector' }); };
    const refsBtn = document.getElementById('openReferences');
    if (refsBtn) refsBtn.onclick = function () { vscode.postMessage({ type: 'invoke-command', command: 'openphysics.openReferencesView' }); };
    const tmpCfgBtn = document.getElementById('openTmpConfig');
    if (tmpCfgBtn) tmpCfgBtn.onclick = function () { vscode.postMessage({ type: 'invoke-command', command: 'openphysics.openTmpConfig' }); };
    vscode.postMessage({ type: 'ready' });
  </script>
</body>
</html>`;
}
