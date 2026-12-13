import * as vscode from "vscode";

export interface WebviewPanelOptions {
  viewType: string;
  title: string;
  viewColumn: vscode.ViewColumn;
  localResourceRoots?: vscode.Uri[];
  retainContextWhenHidden?: boolean;
}

/**
 * Base class for all OpenPhysics webview panels.
 *
 * Owns the panel object, the post pipe, and the readiness state so the
 * "don't post to the webview before it has signalled ready" invariant
 * cannot be violated by subclasses. Outbound messages go through
 * `this.post(type, payload)`; any post that arrives before the webview's
 * `{ type: 'ready' }` handshake is queued and flushed when ready fires.
 *
 * Subclasses must:
 *   - declare `options` (viewType, title, viewColumn, optional localResourceRoots)
 *   - implement `renderHtml(webview)` to produce the panel HTML (the inline
 *     script must `vscode.postMessage({ type: 'ready' })` after registering
 *     its `message` listener)
 *   - implement `handleMessage(message)` for non-'ready' messages
 *   - call `this.ensurePanel()` from their public `open()` to create or
 *     reveal the panel, then drive their own initial `refresh()`
 */
export abstract class OpenPhysicsWebviewPanel {
  private _panel?: vscode.WebviewPanel;
  private ready = false;
  private lifetime = 0;
  private pending: Array<{ type: string; payload: Record<string, unknown> }> = [];
  private activeSubscriptions: Array<() => void> = [];
  private skipNextReveal = false;
  private pendingPlacement?: { viewColumn: vscode.ViewColumn; preserveFocus: boolean };

  protected abstract readonly options: WebviewPanelOptions;
  protected abstract renderHtml(webview: vscode.Webview): string;
  protected abstract handleMessage(message: any, senderCurrent: () => boolean): Promise<void> | void;

  /** Hook fired after the pending queue drains. Override if useful. */
  protected onReady?(): void | Promise<void>;

  /** Hook fired on dispose, after the queue and ready flag are cleared. */
  protected onPanelDisposed?(): void;

  /** Default error handler for exceptions thrown by `handleMessage`. */
  protected handleError?(error: unknown): void;

  /**
   * Hook called from ``ensurePanel`` when the webview is being created
   * (initial open or reopen after a previous dispose). Return the
   * unsubscribe callbacks for any SSE / event subscriptions the panel
   * needs; the base class will invoke them on dispose so the panel does
   * not have to track lifecycle by hand. Subscriptions registered here
   * are re-attached on every reopen — registering subscriptions in a
   * subclass constructor will leave the panel deaf after first close.
   */
  protected attachSubscriptions?(): Array<() => void>;

  protected get hasPanel(): boolean {
    return this._panel !== undefined;
  }

  /** Public open-state, for callers that route around an unopened panel
   * (e.g. notifying the user of a fault only when no panel is surfacing it). */
  get isOpen(): boolean {
    return this._panel !== undefined;
  }

  /** Programmatically dispose the panel; triggers ``onPanelDisposed``. */
  protected dispose(): void {
    this._panel?.dispose();
  }

  /** Retitle the open panel's editor tab (e.g. to name the inspected entity). */
  protected setTitle(title: string): void {
    if (this._panel) {
      this._panel.title = title;
    }
  }

  /** Create the panel on first call, or reveal it if already open. */
  protected ensurePanel(): void {
    const placement = this.pendingPlacement;
    this.pendingPlacement = undefined;
    if (this._panel) {
      if (this.skipNextReveal) {
        // A revival is driving this open. VS Code has already restored which
        // editor is active, and every revived panel calling reveal() would
        // fight that — and each other — for the focus.
        this.skipNextReveal = false;
        return;
      }
      // Reveal in place (no target column) so re-invoking a panel's command
      // focuses it where it already lives instead of yanking it to the
      // currently-active group.
      this._panel.reveal();
      return;
    }
    this.wirePanel(vscode.window.createWebviewPanel(
      this.options.viewType,
      this.options.title,
      placement ?? this.options.viewColumn,
      {
        ...this.contentOptions(),
        retainContextWhenHidden: this.options.retainContextWhenHidden ?? true,
      }
    ));
  }

  /**
   * Take over an editor VS Code revived for this view type and run `load` on
   * it — the panel's own open path, so a revived panel reaches exactly the
   * state a freshly opened one does.
   *
   * The editor outlives the extension host that created it: a host restart
   * (an extension update, `Developer: Restart Extension Host`) or a window
   * reload leaves the tab in place with its extension-side half gone. Without
   * this the webview keeps its stale DOM and its `postMessage` calls reach a
   * disposed bridge, so it reports the engine as unreachable and every button
   * in it is inert.
   */
  async reviveWith(panel: vscode.WebviewPanel, load: () => Promise<void>): Promise<void> {
    this.adoptPanel(panel);
    this.skipNextReveal = true;
    try {
      await load();
    } finally {
      this.skipNextReveal = false;
    }
  }

  /**
   * Reopen this panel where an orphaned editor of its view type stood, and run
   * `load` — the panel's own open path.
   *
   * VS Code hands an editor to a serializer only when it restores that editor
   * at a window reload. A host-only restart — an extension update, `Developer:
   * Restart Extension Host` — keeps every editor in place and hands none back,
   * so the orphan keeps a DOM whose bridge leads to the host that is gone. The
   * caller closes it; this creates the panel afresh in the same column, without
   * taking the focus the user has elsewhere.
   */
  async reopenAt(viewColumn: vscode.ViewColumn, load: () => Promise<void>): Promise<void> {
    this.pendingPlacement = { viewColumn, preserveFocus: true };
    try {
      await load();
    } finally {
      this.pendingPlacement = undefined;
    }
  }

  /** Re-applied on adoption, not merely restored with the editor: the most
   *  common reason a host restarts is that the extension updated, and the
   *  resource roots a panel was serialized with then name the directory the
   *  previous version lived in. */
  private contentOptions(): vscode.WebviewOptions {
    return {
      enableScripts: true,
      ...(this.options.localResourceRoots ? { localResourceRoots: this.options.localResourceRoots } : {})
    };
  }

  private adoptPanel(panel: vscode.WebviewPanel): void {
    if (this._panel === panel) {
      return;
    }
    // One panel per view type, and the revived editor wins: it is the tab
    // already sitting in the user's layout, which is what revival is for. A
    // panel open here is one this process made — usually none, but a command
    // can land in the window a revival spends resolving its engine client, and
    // then it is the duplicate.
    this._panel?.dispose();
    panel.webview.options = this.contentOptions();
    this.wirePanel(panel);
  }

  /** Everything a panel needs to be this instance's panel, whether we created
   *  it or VS Code handed it back. */
  private wirePanel(panel: vscode.WebviewPanel): void {
    this._panel = panel;
    this.ready = false;
    this.pending = [];
    panel.webview.html = this.renderHtml(panel.webview);
    const lifetime = ++this.lifetime;
    const senderCurrent = () => this._panel === panel && this.lifetime === lifetime;
    panel.onDidDispose(() => { if (senderCurrent()) this.disposePanel(); });
    panel.webview.onDidReceiveMessage(async (message) => {
      if (!senderCurrent()) return;
      if (message?.type === "ready") {
        this.markReady();
        return;
      }
      try {
        await this.handleMessage(message, senderCurrent);
      } catch (error) {
        if (this.handleError) {
          this.handleError(error);
        }
      }
    });
    if (this.attachSubscriptions) {
      this.activeSubscriptions = this.attachSubscriptions();
    }
  }

  /**
   * The only sanctioned way for subclasses to send messages to the webview.
   * Messages posted before the webview has signalled ready are queued and
   * flushed in FIFO order when the ready handshake fires.
   */
  protected post(type: string, payload: Record<string, unknown> = {}): void {
    if (!this._panel) {
      return;
    }
    if (!this.ready) {
      this.pending.push({ type, payload });
      return;
    }
    void this._panel.webview.postMessage({ type, ...payload });
  }

  private markReady(): void {
    if (this.ready || !this._panel) {
      return;
    }
    this.ready = true;
    const drain = this.pending.splice(0);
    for (const message of drain) {
      void this._panel.webview.postMessage({ type: message.type, ...message.payload });
    }
    void this.onReady?.();
  }

  private disposePanel(): void {
    this._panel = undefined;
    this.ready = false;
    this.pending = [];
    for (const unsubscribe of this.activeSubscriptions.splice(0)) {
      try {
        unsubscribe();
      } catch {
        // ignore — disposing further state below
      }
    }
    this.onPanelDisposed?.();
  }
}
