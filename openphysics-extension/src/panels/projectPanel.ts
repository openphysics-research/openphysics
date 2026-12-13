import * as vscode from "vscode";
import type { BackendClient } from "../backendClient";
import { PROJECT_PAGE_PATHS, isProjectPagePath, settingNameOf, stagedSettingEntries } from "../stagedSettings";
import { formatError } from "../state";
import { isRecord } from "./_workflowShared";
import { baseStyles, nonce, webviewDistRoot, webviewVendorRoot } from "./shared";
import {
  isSmartFieldSaveRequest,
  smartFieldError,
  smartFieldKatexAssets,
  type SmartFieldKatexAssets,
  type SmartFieldSaveRequest,
  smartFieldSaved,
  smartFieldScriptUri,
  smartFieldStyles,
} from "./smartField";
import { resolveStagedSettings } from "./stagedSettingResolve";
import { OpenPhysicsWebviewPanel, type WebviewPanelOptions } from "./webviewPanelBase";

function conventionsText(value: unknown): string {
  return Array.isArray(value) ? value.join("\n") : String(value ?? "");
}

export class ProjectPanel extends OpenPhysicsWebviewPanel {
  static readonly viewType = "openphysicsProject";

  protected readonly options: WebviewPanelOptions;
  private viewEpoch = 0;
  private refreshRequest = 0;
  private writeTail = Promise.resolve();

  constructor(
    private readonly context: vscode.ExtensionContext,
    private readonly clientProvider: () => Promise<BackendClient | undefined>,
    private readonly appendLine: (line: string) => void,
  ) {
    super();
    this.options = {
      viewType: ProjectPanel.viewType,
      title: "OpenPhysics Project",
      viewColumn: vscode.ViewColumn.Active,
      localResourceRoots: [webviewVendorRoot(context), webviewDistRoot(context)],
    };
  }

  async open(path?: string): Promise<void> {
    this.ensurePanel();
    if (path !== undefined) {
      const name = settingNameOf(path);
      if (isProjectPagePath(name)) {
        this.post("focus-field", { name });
      }
    }
    await this.refresh();
  }

  async refresh(): Promise<void> {
    if (!this.hasPanel) {
      return;
    }
    const epoch = this.viewEpoch;
    const request = ++this.refreshRequest;
    // The lifecycle refresh's client permit is available on this call stack.
    const client = await this.clientProvider();
    if (!client || !this.canPost(epoch, request)) {
      return;
    }
    const [settings, pending] = await Promise.allSettled([
      client.settings(),
      client.getPendingConfigEdit(),
    ]);
    if (!this.canPost(epoch, request)) {
      return;
    }
    const frame: Record<string, unknown> = {};
    if (settings.status === "fulfilled") {
      const { research_question, conventions } = settings.value;
      frame.fields = {
        research_question,
        conventions: conventionsText(conventions),
      };
    } else {
      this.appendLine(`OpenPhysics project page read failed: ${formatError(settings.reason)}`);
    }
    if (pending.status === "fulfilled") {
      const edit = pending.value.pending_edit;
      frame.stagedSettings = {
        entries: isRecord(edit?.fields)
          ? stagedSettingEntries(edit.fields).filter(entry => entry.panel === "project")
          : [],
        editToken: typeof edit?.edit_token === "string" ? edit.edit_token : null,
      };
    }
    if (Object.keys(frame).length) {
      this.post("project-state", frame);
    }
  }

  private canPost(epoch: number, request: number): boolean {
    return this.hasPanel && this.viewEpoch === epoch && this.refreshRequest === request;
  }

  protected onPanelDisposed(): void {
    ++this.viewEpoch;
  }

  protected handleError(error: unknown): void {
    const message = `OpenPhysics project page action failed: ${formatError(error)}`;
    this.appendLine(message);
    void vscode.window.showErrorMessage(message);
  }

  protected async handleMessage(message: unknown, senderCurrent: () => boolean): Promise<void> {
    if (isRecord(message) && message.type === "resolve-pending-edit") {
      await this.resolve(message);
    } else if (isSmartFieldSaveRequest(message) && isProjectPagePath(message.fieldId)) {
      await this.saveField(message, senderCurrent);
    }
  }

  private enqueueWrite<T>(write: () => Promise<T>): Promise<T> {
    // Let the next write start once the engine answers, even if a refresh is
    // still running or the write failed.
    const result = this.writeTail.then(write);
    this.writeTail = result.then(() => undefined, () => undefined);
    return result;
  }

  private async saveField({ fieldId, value }: SmartFieldSaveRequest, senderCurrent: () => boolean): Promise<void> {
    ++this.refreshRequest;
    try {
      const result = await this.enqueueWrite(async () => {
        const client = await this.clientProvider();
        return client?.patchSetting(fieldId, value);
      });
      if (senderCurrent()) {
        if (result === undefined) {
          const reply = smartFieldError(fieldId, "OpenPhysics engine is not connected — the change was not saved.");
          this.post(reply.type, reply.payload);
        } else {
          const reply = smartFieldSaved(fieldId, null);
          const stored = isRecord(result.effective) ? result.effective[fieldId] : undefined;
          const storedValue = stored === undefined ? undefined
            : fieldId === "conventions" ? conventionsText(stored) : String(stored ?? "");
          this.post(reply.type, storedValue === undefined ? reply.payload : { ...reply.payload, storedValue });
        }
      }
    } catch (error) {
      const text = formatError(error);
      this.appendLine(`OpenPhysics project-content save failed: ${text}`);
      const reply = smartFieldError(fieldId, text);
      if (senderCurrent()) {
        this.post(reply.type, reply.payload);
      }
    } finally {
      // Start the post-write read in the same turn as the reply. A read
      // started during the write may still hold the old value.
      await this.refresh();
    }
  }

  private async resolve(message: Record<string, unknown>): Promise<void> {
    const { accept, editToken, paths, requestId } = message;
    try {
      if (typeof accept !== "boolean" ||
          !Array.isArray(paths) || !paths.length ||
          !Array.from(paths).every(key => typeof key === "string" && isProjectPagePath(settingNameOf(key)))) {
        return;
      }
      const outcome = await this.enqueueWrite(() =>
        resolveStagedSettings(this.clientProvider, accept, editToken, paths),
      );
      if (outcome.kind === "not-sent") {
        return;
      }
      if (outcome.kind === "refused") {
        const errors = outcome.errors.join("; ");
        void vscode.window.showWarningMessage(accept
          ? `Could not apply the proposed change: ${errors}`
          : `Could not reject the proposed change: ${errors}`);
      } else if (outcome.kind === "failed") {
        this.appendLine(`OpenPhysics pending-edit resolve failed: ${formatError(outcome.error)}`);
      }
      await this.refresh();
    } finally {
      this.post("resolve-ended", typeof requestId === "string" ? { requestId } : {});
    }
  }

  protected renderHtml(webview: vscode.Webview): string {
    return projectHtml(
      smartFieldKatexAssets(this.context, webview),
      smartFieldScriptUri(this.context, webview).toString(),
      webview,
    );
  }
}

function projectHtml(assets: SmartFieldKatexAssets, smartFieldSrc: string, webview: vscode.Webview): string {
  const token = nonce();
  return `<!doctype html>
<html>
<head>
  <meta charset="UTF-8">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${token}'; style-src 'unsafe-inline' ${webview.cspSource}; font-src ${webview.cspSource} data:;">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <link rel="stylesheet" href="${assets.cssHref}">
  <style>
    ${baseStyles()}
    ${smartFieldStyles()}
    .content-row { margin: 16px 0; }
    .label { font-weight: 600; margin-bottom: 4px; }
    .label .muted { font-weight: normal; }
    .pending-edit {
      margin: 8px 0;
      padding: 8px;
      border: 1px solid var(--vscode-editorWarning-foreground, var(--vscode-panel-border));
      border-radius: 4px;
      background: var(--vscode-inputValidation-warningBackground, transparent);
    }
    .pending-edit-value { margin-top: 4px; overflow-wrap: anywhere; white-space: pre-wrap; }
    .pending-edit-actions { display: flex; gap: 6px; margin-top: 8px; }
  </style>
</head>
<body>
  <main class="panel">
    <h1>Project</h1>
    <p class="muted">What this project is: its research question and its conventions.</p>
    <p id="loading" class="muted">Loading…</p>
    <div id="fields" hidden>
      <div class="content-row" data-path="research_question">
        <div class="label">Research question</div>
        <div data-sf-mount></div>
        <div data-proposal></div>
      </div>
      <div class="content-row" data-path="conventions">
        <div class="label">Conventions <span class="muted">— one per line</span></div>
        <div data-sf-mount></div>
        <div data-proposal></div>
      </div>
    </div>
  </main>
  <script nonce="${token}" src="${assets.scriptSrc}"></script>
  <script nonce="${token}" src="${smartFieldSrc}"></script>
  <script nonce="${token}">
    const vscode = acquireVsCodeApi();

    const fields = document.getElementById('fields');
    const rows = new Map(${JSON.stringify(PROJECT_PAGE_PATHS)}.map(name => {
      const row = fields.querySelector('[data-path="' + name + '"]');
      return [name, { row, mount: row.querySelector('[data-sf-mount]'), proposal: row.querySelector('[data-proposal]') }];
    }));
    const pageId = crypto.getRandomValues(new Uint32Array(4)).join('-');
    let requestSequence = 0;
    let stagedSettings;
    let pendingFocus;
    let resolveRequest;

    OPSmartField.init({
      postMessage(message) {
        if (message.type === 'smartfield:save') {
          rows.get(message.fieldId).savingValue = message.value;
        }
        vscode.postMessage(message);
      },
    });

    function focusField(name) {
      if (fields.hidden) {
        pendingFocus = name;
        return;
      }
      rows.get(name)?.row.scrollIntoView?.({ block: 'nearest' });
    }

    function offerFieldValue({ handle, engineValue }) {
      if (handle && engineValue !== undefined && engineValue !== handle.value) {
        handle.setValueIfClean(engineValue);
      }
    }

    function applyFields(values) {
      for (const [name, row] of rows) {
        row.engineValue = String(values[name] ?? '');
        if (!row.handle) {
          const question = name === 'research_question';
          row.handle = OPSmartField.mount(row.mount, {
            fieldId: name, value: row.engineValue, kind: 'tex', multiline: true, revision: null, debounceMs: 1500,
            placeholder: question ? 'The project research question…' : 'One convention per line…',
            label: question ? 'research question' : 'conventions',
          });
          row.mount.addEventListener('focusout', () => queueMicrotask(() => offerFieldValue(row)));
        } else {
          offerFieldValue(row);
        }
      }
      if (fields.hidden) {
        fields.hidden = false;
        document.getElementById('loading').hidden = true;
        if (pendingFocus) {
          focusField(pendingFocus);
          pendingFocus = undefined;
        }
      }
    }

    function updateResolveButtons() {
      fields.querySelectorAll('.pending-edit button').forEach(button => {
        button.disabled = resolveRequest?.locked === true;
      });
    }

    function postResolveWhenSaved() {
      const message = resolveRequest?.waiting;
      if (!message || rows.get(resolveRequest.fieldId).savingValue !== undefined) { return; }
      resolveRequest.waiting = undefined;
      vscode.postMessage(message);
    }

    function proposalBlock(entry, editToken) {
      const block = document.createElement('div');
      block.className = 'pending-edit';
      block.dataset.stagedKey = entry.key;
      block.dataset.stagedName = entry.name;
      const intro = document.createElement('div');
      const conventions = entry.name === 'conventions';
      intro.textContent = conventions
        ? 'An agent proposes these conventions. Not in effect until you accept.'
        : 'An agent proposes this research question. Not in effect until you accept.';
      block.append(intro);

      const values = conventions ? (entry.items.length ? entry.items : ['(not set)']) : [entry.text];
      for (const text of values) {
        const value = document.createElement('div');
        value.className = 'pending-edit-value';
        value.textContent = text;
        block.append(value);
        if (!entry.literal) {
          OPSmartField.renderTexInto(value, text);
        }
      }

      const actions = document.createElement('div');
      actions.className = 'pending-edit-actions';
      for (const accept of [true, false]) {
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = accept ? 'Accept' : 'Reject';
        if (!accept) { button.className = 'secondary'; }
        button.disabled = resolveRequest?.locked === true;
        button.onclick = () => {
          if (resolveRequest?.locked) { return; }
          const requestId = pageId + ':' + (++requestSequence);
          resolveRequest = {
            editToken, requestId, locked: true, fieldId: entry.name,
            waiting: { type: 'resolve-pending-edit', accept, editToken, paths: [entry.key], requestId },
          };
          updateResolveButtons();
          const focused = document.activeElement;
          if (rows.get(entry.name).mount.contains(focused)) { focused.blur(); }
          postResolveWhenSaved();
        };
        actions.append(button);
      }
      block.append(actions);
      return block;
    }

    function drawProposals() {
      if (fields.hidden || !stagedSettings) { return; }
      const { entries, editToken } = stagedSettings;
      for (const [name, row] of rows) {
        const entry = entries.find(candidate => candidate.name === name);
        const signature = entry ? JSON.stringify([entry, editToken]) : undefined;
        if (signature !== row.proposalSignature) {
          row.proposalSignature = signature;
          if (entry) {
            row.proposal.replaceChildren(proposalBlock(entry, editToken));
          } else {
            row.proposal.replaceChildren();
          }
        }
      }
    }

    window.addEventListener('message', event => {
      const message = event.data;
      const row = rows.get(message.fieldId);
      const submitted = row?.savingValue;
      const saveEnded = row && (message.type === 'smartfield:saved' || message.type === 'smartfield:error');
      // A saved reply can immediately trigger another save from the runtime.
      if (saveEnded) { row.savingValue = undefined; }
      if (OPSmartField.applyMessage(message)) {
        if (row && message.type === 'smartfield:saved') {
          // The write supersedes values read before its acknowledgement.
          row.engineValue = message.storedValue;
          offerFieldValue(row);
        } else if (row && message.type === 'smartfield:error') {
          offerFieldValue(row);
          // After a failure, send any newer text before deciding the proposal.
          if (resolveRequest?.waiting && resolveRequest.fieldId === message.fieldId &&
              submitted !== undefined && row.handle.value !== submitted) {
            row.handle.flush();
          }
        }
        if (saveEnded) { postResolveWhenSaved(); }
        return;
      }
      if (message.type === 'project-state') {
        if ('stagedSettings' in message) {
          stagedSettings = message.stagedSettings;
          if (resolveRequest?.locked && !resolveRequest.waiting && resolveRequest.editToken !== stagedSettings.editToken) {
            resolveRequest.locked = false;
            updateResolveButtons();
          }
        }
        if ('fields' in message) { applyFields(message.fields); }
        drawProposals();
      } else if (message.type === 'focus-field' && rows.has(message.name)) {
        focusField(message.name);
      } else if (message.type === 'resolve-ended' && resolveRequest && message.requestId === resolveRequest.requestId) {
        resolveRequest = undefined;
        updateResolveButtons();
        rows.forEach(offerFieldValue);
      }
    });
    vscode.postMessage({ type: 'ready' });
  </script>
</body>
</html>`;
}
