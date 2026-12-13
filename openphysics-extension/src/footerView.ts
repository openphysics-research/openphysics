import * as vscode from "vscode";

import { getBackendState } from "./backendSetup";
import { escapeHtml, nonce } from "./panels/shared";
import { RELEASE_NOTES_COMMAND, releaseNotesButtonLabel } from "./releaseNotes";

/**
 * The side panel's footer: the extension / backend version lines and the
 * release-notes button, sitting under the status tree.
 *
 * A webview view rather than tree rows, because a tree's last children scroll
 * with the rest of the tree. This view is declared after `openphysics.statusView`
 * in the manifest and views stack in declaration order, so it holds the bottom
 * of the container.
 *
 * Versions reach the document twice: escaped into the initial HTML, then as
 * `versions` messages whose values the client writes with `textContent`. The
 * release-notes button's label rides the same message: it names the installed
 * version while its notes are unread, and is plain once they are.
 */

/** The message the button posts; it stands in for one fixed command. */
const RELEASE_NOTES_MESSAGE = "releaseNotes";

export interface FooterVersions {
  extensionVersion: string;
  backendVersion: string;
  releaseNotesLabel: string;
}

/** The footer's client runtime: the button pipe and the in-place version swap. */
export function footerClientScript(): string {
  return /* js */ `
    const vscode = acquireVsCodeApi();
    const extensionEl = document.getElementById('extension-version');
    const backendEl = document.getElementById('backend-version');
    const releaseNotesEl = document.getElementById('release-notes');
    releaseNotesEl.addEventListener('click', () => {
      vscode.postMessage({ type: '${RELEASE_NOTES_MESSAGE}' });
    });
    window.addEventListener('message', (event) => {
      const msg = event.data;
      if (msg?.type === 'versions') {
        extensionEl.textContent = msg.extensionVersion;
        backendEl.textContent = msg.backendVersion;
        releaseNotesEl.textContent = msg.releaseNotesLabel;
      }
    });
    vscode.postMessage({ type: 'ready' });
  `;
}

export function renderFooterHtml(versions: FooterVersions, scriptNonce: string): string {
  return /* html */ `
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${scriptNonce}'; style-src 'unsafe-inline';" />
  <style>
    body {
      margin: 0;
      padding: 6px 12px 10px;
      font-family: var(--vscode-font-family);
      font-size: var(--vscode-font-size);
      color: var(--vscode-foreground);
      background: var(--vscode-sideBar-background);
    }
    /* Label and value share one line and give way independently: the label never
       wraps, the value ellipsizes, so a squeezed panel loses characters instead
       of gaining rows. */
    .row {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 8px;
      line-height: 1.6;
      min-width: 0;
    }
    .label {
      color: var(--vscode-descriptionForeground);
      white-space: nowrap;
    }
    .value {
      font-family: var(--vscode-editor-font-family);
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    button {
      width: 100%;
      margin-top: 8px;
      font: inherit;
      color: var(--vscode-button-foreground);
      background: var(--vscode-button-background);
      border: 1px solid var(--vscode-button-background);
      border-radius: 4px;
      padding: 4px 6px;
      cursor: pointer;
    }
    button:hover {
      background: var(--vscode-button-hoverBackground);
    }
  </style>
</head>
<body>
  <div class="row"><span class="label">Extension</span><span class="value" id="extension-version">${escapeHtml(versions.extensionVersion)}</span></div>
  <div class="row"><span class="label">Backend</span><span class="value" id="backend-version">${escapeHtml(versions.backendVersion)}</span></div>
  <button id="release-notes" type="button">${escapeHtml(versions.releaseNotesLabel)}</button>
  <script nonce="${scriptNonce}">${footerClientScript()}</script>
</body>
</html>`;
}

export class OpenPhysicsFooterViewProvider implements vscode.WebviewViewProvider {
  static readonly viewType = "openphysics.footerView";

  private view?: vscode.WebviewView;

  /** `unseenReleaseVersion` answers with the installed version while its
   *  release notes are unread; the button's label names it. */
  constructor(
    private readonly extensionVersion: string =
      vscode.extensions?.getExtension?.("OpenPhysics.openphysics")?.packageJSON?.version ?? "unknown",
    private readonly unseenReleaseVersion: () => string | undefined = () => undefined
  ) {}

  resolveWebviewView(webviewView: vscode.WebviewView): void {
    this.view = webviewView;
    // The footer loads no local assets; an empty roots list makes that a
    // property of the view, not just of its current CSP.
    webviewView.webview.options = { enableScripts: true, localResourceRoots: [] };
    webviewView.webview.html = renderFooterHtml(this.versions(), nonce());
    webviewView.onDidDispose(() => {
      if (this.view === webviewView) {
        this.view = undefined;
      }
    });
    webviewView.webview.onDidReceiveMessage((message: { type?: string }) => {
      // One fixed message, bound to one command — not a general command pipe.
      if (message?.type === RELEASE_NOTES_MESSAGE) {
        void vscode.commands.executeCommand(RELEASE_NOTES_COMMAND);
        return;
      }
      // The client's ready handshake: push the versions it may have missed
      // while the document was still parsing.
      if (message?.type === "ready") {
        this.refresh();
      }
    });
  }

  /** Republish the versions — driven from the backend-state change hook and
   *  the release-notes-seen hook, so an install, an upgrade, or a read of the
   *  notes lands here without a window reload. */
  refresh(): void {
    if (!this.view) {
      return;
    }
    void this.view.webview.postMessage({ type: "versions", ...this.versions() });
  }

  private versions(): FooterVersions {
    return {
      extensionVersion: this.extensionVersion,
      backendVersion: getBackendState()?.installedVersion ?? "not installed",
      releaseNotesLabel: releaseNotesButtonLabel(this.unseenReleaseVersion()),
    };
  }
}
