import * as vscode from "vscode";
import { BackendClient } from "../backendClient";
import { ExtensionSnapshot, FlagClearReceipt } from "../types";
import { cartographyEnabled } from "../state";
import { TypedEventRegistry } from "../api/typedEvents";
import { nonce, webviewDistRoot, webviewDistUri, webviewVendorRoot, webviewVendorUri } from "./shared";
import { OpenPhysicsWebviewPanel, WebviewPanelOptions } from "./webviewPanelBase";
import type { NativeLayoutSnapshot } from "../webview/graph/nativeTypes";
import { saveHumanNodeText } from "./nodeTextEdit";
import { confirmFlagClearingRise, readFlagClearingWorkflow } from "./flagClearingConfirmation";
import { isSmartFieldSaveRequest, smartFieldError } from "./smartField";
import type { SmartFieldSaveRequest } from "./smartField";
import { DEFAULT_GRAPH_READER_LAYOUT, readGraphReaderLayout } from "../graphReaderLayout";

type ClientProvider = () => Promise<BackendClient | undefined>;
type SnapshotProvider = () => ExtensionSnapshot;
type RefreshOptions = {
  /** Renew the daemon lease as part of this explicit refresh. */
  activateNative?: boolean;
};

const WORKBENCH_LAYOUT_KEY = "openphysics.graph.workbenchLayout";
const NATIVE_LEASE_INTERVAL_MS = 30_000;

function nativeClientId(): string {
  return `graph-panel-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
}

/**
 * The graph viewer rendered by the bundled webview module
 * (src/webview/graph/). The panel owns daemon round-trips and SSE
 * subscriptions; the webview owns geometry and interaction.
 */
export class GraphPanel extends OpenPhysicsWebviewPanel {
  /** Editor view type. The revival registry in `extension.ts` keys on it,
   *  so it is the class's own published name rather than a literal. */
  static readonly viewType = "openphysicsGraph";

  protected readonly options: WebviewPanelOptions;
  private refreshing = false;
  private refreshQueued = false;
  private refreshQueuedActivateNative = false;
  private nativeLeaseTimer?: ReturnType<typeof setInterval>;
  private nativeClient?: BackendClient;
  private nativeClientGeneration?: string;
  private nativeClientId = nativeClientId();
  private nativeEpoch = 0;
  private panelEpoch = 0;
  private nativeTail: Promise<void> = Promise.resolve();
  private nativeReadInFlight?: Promise<void>;
  private nativeReadQueued = false;
  private nativeReadQueuedActivate = false;
  private nativeLayoutActionInFlight?: Promise<void>;
  private nodeTextSaveTails = new Map<string, Promise<void>>();
  private readonly nodeDetailReads = new Map<string, symbol>();
  private readonly clearing = new Set<string>();
  /**
   * The last viewer error forwarded to the daemon. The webview's recovery loop
   * re-enters the failing build on every retry, so an unrecoverable payload
   * emits the same text indefinitely; only the first of a consecutive run is
   * worth a log record.
   */
  private lastViewerError?: string;

  constructor(
    private readonly context: vscode.ExtensionContext,
    private readonly clientProvider: ClientProvider,
    private readonly snapshotProvider: SnapshotProvider,
    private readonly openNode: (label: string) => Promise<void>,
    private readonly openTarget: (targetId: string) => Promise<void>,
    private readonly appendLine: (line: string) => void,
    private readonly registry: TypedEventRegistry,
    private readonly openLiteratureReference: (reference: string) => Promise<void> = async () => undefined,
  ) {
    super();
    this.options = {
      viewType: GraphPanel.viewType,
      title: "OpenPhysics Graph",
      viewColumn: vscode.ViewColumn.One,
      localResourceRoots: [webviewVendorRoot(context), webviewDistRoot(context)]
    };
  }

  protected attachSubscriptions(): Array<() => void> {
    return [
      this.registry.subscribe("nodes_changed", () => void this.refresh({ activateNative: false })),
      this.registry.subscribe("cluster_graph_changed", () => void this.refreshClusters()),
      // Target edits change both analytical target cards and the hierarchy's
      // Goal metadata. Fetch both snapshots through the serialized graph
      // refresh so the webview never sees one without the other.
      this.registry.subscribe("targets_changed", () => void this.refresh({ activateNative: false })),
      this.registry.subscribe("layout_changed", () => void this.queueNativeLayoutRead(false)),
      this.registry.subscribe("hello", () => void this.refresh({ activateNative: true }))
    ];
  }

  async open(focusLabel?: string): Promise<void> {
    this.ensurePanel();
    this.startNativeLease();
    await this.refresh({ activateNative: true });
    if (focusLabel) {
      this.post("focus", { label: focusLabel });
    }
  }

  /** A revived webview can be adopted and refreshed without going through
   * GraphPanel.open(). Start the lease at the base class's ready boundary too,
   * so that path keeps the daemon interest alive as well. */
  protected onReady(): void {
    const layout = readGraphReaderLayout(this.context.workspaceState.get<unknown>(WORKBENCH_LAYOUT_KEY))
      ?? { ...DEFAULT_GRAPH_READER_LAYOUT };
    this.post("workbench-layout", { layout });
    this.startNativeLease();
  }

  /**
   * Fetch the analytical graph context and pair it with daemon-owned native
   * geometry. Refetches are serialized: a change signal that lands mid-refresh
   * queues exactly one follow-up instead of racing it.
   */
  async refresh(options: RefreshOptions = {}): Promise<void> {
    if (!this.hasPanel) {
      return;
    }
    const panelEpoch = this.panelEpoch;
    // An explicit activation is also the host's connection-change boundary:
    // invalidate any older read before its response can reach the webview.
    // The queued operation below will adopt the current client generation.
    if (options.activateNative === true) {
      this.nativeEpoch += 1;
    }
    if (this.refreshing) {
      this.refreshQueued = true;
      this.refreshQueuedActivateNative ||= options.activateNative !== false;
      return;
    }
    this.refreshing = true;
    try {
      const client = await this.clientProvider();
      if (!client || panelEpoch !== this.panelEpoch || !this.hasPanel) {
        return;
      }
      const graph = await client.graph();
      if (panelEpoch !== this.panelEpoch || !this.hasPanel) {
        return;
      }
      const includeClusters = cartographyEnabled(this.snapshotProvider());
      const [clusters, literatureKeys] = await Promise.all([
        includeClusters ? this.fetchClusters(client) : [],
        Promise.resolve().then(() => client.getLiteratureState()).then(
          (catalog) => catalog.papers.map((paper) => paper.paper_key),
          (error) => { this.appendLine(`Graph literature keys unavailable: ${describe(error)}`); return [] as string[]; },
        ),
      ]);
      if (panelEpoch !== this.panelEpoch || !this.hasPanel) {
        return;
      }
      this.post("graph-context", {
        nodes: graph.nodes,
        cartographyEnabled: includeClusters,
        clusters,
        targets: graph.targets,
        literatureKeys,
      });
      await this.queueNativeLayoutRead(options.activateNative !== false);
    } catch (error) {
      if (panelEpoch === this.panelEpoch && this.hasPanel) {
        this.appendLine(`Graph viewer refresh failed: ${describe(error)}`);
      }
    } finally {
      if (panelEpoch !== this.panelEpoch) {
        return;
      }
      this.refreshing = false;
      if (this.refreshQueued) {
        this.refreshQueued = false;
        const queuedOptions: RefreshOptions = {
          activateNative: this.refreshQueuedActivateNative
        };
        this.refreshQueuedActivateNative = false;
        void this.refresh(queuedOptions);
      }
    }
  }

  private fetchClusters(client: BackendClient): Promise<Array<Record<string, unknown>>> {
    return client.clusters().then(
      (response) => (response.cluster_graphs?.[0]?.clusters ?? []) as unknown as Array<Record<string, unknown>>,
      (error) => {
        this.appendLine(`Graph viewer cluster fetch failed: ${describe(error)}`);
        return [];
      }
    );
  }

  async refreshClusters(): Promise<void> {
    if (cartographyEnabled(this.snapshotProvider())) {
      await this.refresh({ activateNative: false });
    }
  }

  async refreshTargets(): Promise<void> {
    await this.refresh();
  }

  highlight(labels: string[]): void {
    this.post("highlight", { labels });
  }

  /** Reveal a prose reference without moving the graph workbench or its reader. */
  revealReference(label: string): void {
    this.post("reveal-reference", { label });
  }

  /** Ring a node without pinning or moving the camera — the inspector's
   *  link-hover counterpart to the workbench's own hover highlight. */
  hoverHighlight(label: string | null): void {
    this.post("hover-highlight", { label });
  }

  protected onPanelDisposed(): void {
    clearInterval(this.nativeLeaseTimer);
    this.nativeLeaseTimer = undefined;
    this.panelEpoch += 1;
    this.nativeEpoch += 1;
    this.nativeReadQueued = false;
    this.nativeReadQueuedActivate = false;
    this.nativeReadInFlight = undefined;
    this.nativeLayoutActionInFlight = undefined;
    this.nativeTail = Promise.resolve();
    this.nodeTextSaveTails.clear();
    this.refreshing = false;
    this.refreshQueued = false;
    this.refreshQueuedActivateNative = false;
    const oldClient = this.nativeClient;
    const oldClientId = this.nativeClientId;
    this.nativeClient = undefined;
    this.nativeClientGeneration = undefined;
    this.nativeClientId = nativeClientId();
    if (oldClient) {
      void Promise.resolve()
        .then(() => oldClient.deactivateNativeLayout(oldClientId))
        .catch(() => undefined);
    }
    // a reopened webview is a new session; its first error is news again
    this.lastViewerError = undefined;
  }

  protected handleError(error: unknown): void {
    this.appendLine(`Graph viewer action failed: ${describe(error)}`);
  }

  protected async handleMessage(message: any): Promise<void> {
    if (isSmartFieldSaveRequest(message)) {
      await this.queueNodeTextSave(message);
      return;
    }
    switch (message?.type) {
      case "refresh":
        await this.refresh({ activateNative: true });
        break;
      case "request-full-init":
        // The native webview uses this recovery message after a malformed
        // context. There is no host-side delta baseline to reset; one complete
        // context plus a fresh native snapshot is the recovery envelope.
        if (!this.refreshing) {
          await this.refresh({ activateNative: true });
        }
        break;
      case "retry-layout":
        await this.retryNativeLayout();
        break;
      case "recompute-layout":
        await this.recomputeNativeLayout();
        break;
      case "open-inspector":
        if (typeof message.label === "string") {
          await this.openNode(message.label);
        }
        break;
      case "open-target":
        if (typeof message.targetId === "string") {
          await this.openTarget(message.targetId);
        }
        break;
      case "open-literature-reference":
        if (typeof message.reference === "string") {
          await this.openLiteratureReference(message.reference);
        }
        break;
      case "open-proposal": {
        // Navigation only: the diff and the two verbs live on the proposal
        // panel, so the drawer's link never settles anything.
        const proposalId = Number(message.proposalId);
        await vscode.commands.executeCommand(
          "openphysics.openProposalReview",
          Number.isFinite(proposalId) ? proposalId : undefined,
        );
        break;
      }
      case "fetch-node": {
        const label = String(message.label ?? "");
        if (!label) break;
        await this.fetchNodeDetail(label, this.panelEpoch);
        break;
      }
      case "fetch-context": {
        const label = String(message.label ?? "");
        if (!label) break;
        const client = await this.clientProvider();
        if (!client) break;
        const context = await client.nodeContext(label).catch(() => null);
        this.post("node-context", { label, context });
        break;
      }
      case "action":
        await this.runAction(String(message.action ?? ""), String(message.label ?? ""), message.flag_token);
        break;
      case "persist-fold": {
        // Native layout owns geometry and fold persistence. Retain this no-op
        // for an older webview during an extension-host transition.
        break;
      }
      case "save-positions": {
        // Browser-generated positions must never overwrite native geometry.
        break;
      }
      case "set-workbench-layout": {
        const layout = readGraphReaderLayout(message.layout);
        if (layout) {
          await this.context.workspaceState.update(WORKBENCH_LAYOUT_KEY, layout);
        }
        break;
      }
      case "copy-selection":
      case "copy":
        // multi-select ⌃C and the workbench title click: the webview owns the
        // gesture, the host owns the clipboard
        await vscode.env.clipboard.writeText(String(message.text ?? ""));
        break;
      case "viewer-error": {
        const detail = String(message.message ?? "unknown error");
        this.appendLine(`Graph viewer (webview): ${detail}`);
        await this.reportViewerError(detail);
        break;
      }
      default:
        break;
    }
  }

  private async fetchNodeDetail(label: string, epoch: number, providedClient?: BackendClient): Promise<void> {
    const read = Symbol();
    this.nodeDetailReads.set(label, read);
    const current = () => this.nodeDetailReads.get(label) === read && epoch === this.panelEpoch && this.hasPanel;
    try {
      const client = providedClient ?? await this.clientProvider();
      if (!client || !current()) return;
      const [detail, blame, settings] = await Promise.all([
        client.node(label),
        client.blame(label).catch(() => null),
        client.settings().catch(() => undefined),
      ]);
      if (!current()) return;
      const workflow = (settings?.workflow ?? {}) as Record<string, unknown>;
      // Controls show the stored leaves; full_auto explains their effective value.
      detail.workflow_settings = {
        flag_repair_mode: Boolean(workflow.flag_repair_mode),
        auto_node_edits: Boolean(workflow.auto_node_edits),
        auto_flag_clearing: Boolean(workflow.auto_flag_clearing),
        full_auto: Boolean(workflow.full_auto),
      };
      this.post("node-detail", { label, detail, blame });
    } finally {
      if (this.nodeDetailReads.get(label) === read) this.nodeDetailReads.delete(label);
    }
  }

  /** Same-field writes must finish their preflight before the next begins.
   * Other fields remain independent, so editing content cannot conflict merely
   * because description changed in this panel. */
  private async queueNodeTextSave(message: SmartFieldSaveRequest): Promise<void> {
    const epoch = this.panelEpoch;
    const prior = this.nodeTextSaveTails.get(message.fieldId) ?? Promise.resolve();
    const save = prior.then(() => this.saveNodeText(message, epoch));
    this.nodeTextSaveTails.set(message.fieldId, save);
    try {
      await save;
    } finally {
      if (this.nodeTextSaveTails.get(message.fieldId) === save) {
        this.nodeTextSaveTails.delete(message.fieldId);
      }
    }
  }

  private async saveNodeText(message: SmartFieldSaveRequest, epoch: number): Promise<void> {
    if (epoch !== this.panelEpoch || !this.hasPanel) return;
    let client: BackendClient;
    let label: string;
    try {
      // Draft handles contain a colon; the final component alone is the field.
      const match = /^node:(.+):(description|content)$/.exec(message.fieldId);
      if (!match) throw new Error("This graph field cannot be edited.");
      label = match[1];
      const currentClient = await this.clientProvider();
      if (!currentClient) throw new Error("OpenPhysics engine is unavailable.");
      client = currentClient;
      if (epoch !== this.panelEpoch || !this.hasPanel) return;
      const reply = await saveHumanNodeText(
        client, message.fieldId, label, match[2] as "description" | "content",
        message.value, message.baseRevision,
      );
      if (epoch !== this.panelEpoch || !this.hasPanel) return;
      this.post(reply.type, reply.payload);
      if (reply.type !== "smartfield:saved") return;
    } catch (error) {
      const text = describe(error);
      this.appendLine(`Graph node text save failed: ${text}`);
      if (epoch === this.panelEpoch && this.hasPanel) {
        const reply = smartFieldError(message.fieldId, text);
        this.post(reply.type, reply.payload);
      }
      return;
    }
    // The write is already acknowledged. A failed follow-up read must not
    // tell the field that the committed text failed to save.
    try {
      await this.fetchNodeDetail(label, epoch, client);
    } catch (error) {
      this.appendLine(`Graph node detail refresh failed: ${describe(error)}`);
    }
  }

  private startNativeLease(): void {
    if (this.nativeLeaseTimer || !this.hasPanel) {
      return;
    }
    this.nativeLeaseTimer = setInterval(() => {
      if (this.hasPanel) {
        void this.queueNativeLayoutRead(true);
      }
    }, NATIVE_LEASE_INTERVAL_MS);
    // The lease is an extension-host concern and must not keep a test or a
    // shutting-down host process alive on its own.
    this.nativeLeaseTimer.unref?.();
  }

  /** Serialize native endpoint calls while allowing repeated notifications to
   * collapse into one follow-up read. */
  private enqueueNative(operation: () => Promise<void>): Promise<void> {
    const run = this.nativeTail.then(operation, operation);
    this.nativeTail = run.catch(() => undefined);
    return run;
  }

  private async currentNativeClient(epoch: number): Promise<{
    client: BackendClient;
    needsActivation: boolean;
  } | undefined> {
    if (epoch !== this.nativeEpoch || !this.hasPanel) {
      return undefined;
    }
    const client = await this.clientProvider();
    if (!client || epoch !== this.nativeEpoch || !this.hasPanel) {
      return undefined;
    }
    const generation = client.connectionGeneration;
    // The lease belongs to the daemon connection, which the generation names.
    // A lifecycle refresh hands over a new client object for the connection it
    // already had, and the lease id carries across that handover.
    const changed = this.nativeClient !== undefined && this.nativeClientGeneration !== generation;
    const needsActivation = this.nativeClient === undefined || changed;
    if (changed) {
      const oldClient = this.nativeClient;
      const oldClientId = this.nativeClientId;
      this.nativeClientId = nativeClientId();
      if (oldClient) {
        // Client IDs are session-scoped, so a late release from an old daemon
        // connection cannot remove the new connection's interest.
        void Promise.resolve()
          .then(() => oldClient.deactivateNativeLayout(oldClientId))
          .catch(() => undefined);
      }
    }
    this.nativeClient = client;
    this.nativeClientGeneration = generation;
    return { client, needsActivation };
  }

  private postNativeSnapshot(epoch: number, client: BackendClient, snapshot: NativeLayoutSnapshot): void {
    if (epoch !== this.nativeEpoch || !this.hasPanel || this.nativeClient !== client) {
      return;
    }
    if (this.nativeClientGeneration !== client.connectionGeneration) {
      // The client rotated while the request was in flight. Let the read
      // finalizer serialize one fresh activation against the new generation.
      this.nativeReadQueued = true;
      this.nativeReadQueuedActivate = true;
      return;
    }
    this.post("native-layout", { layout: snapshot as unknown as Record<string, unknown> });
  }

  private queueNativeLayoutRead(activate: boolean): Promise<void> {
    if (!this.hasPanel) {
      return Promise.resolve();
    }
    if (this.nativeReadInFlight) {
      this.nativeReadQueued = true;
      this.nativeReadQueuedActivate ||= activate;
      return this.nativeReadInFlight;
    }
    const epoch = this.nativeEpoch;
    const operation = this.enqueueNative(async () => {
      const connection = await this.currentNativeClient(epoch);
      if (!connection) {
        return;
      }
      const { client, needsActivation } = connection;
      const activationRequested = activate || needsActivation;
      let snapshot: NativeLayoutSnapshot;
      try {
        snapshot = activationRequested
          ? await client.activateNativeLayout(this.nativeClientId)
          : await client.getNativeLayout();
      } catch (error) {
        // An unavailable executable or an uninitialised project is represented
        // by the daemon's cached GET snapshot. Preserve that status rather than
        // falling back to browser layout or discarding the coherent scene.
        if (!activationRequested) {
          this.appendLine(`Native graph layout read failed: ${describe(error)}`);
          return;
        }
        try {
          snapshot = await client.getNativeLayout();
        } catch (readError) {
          this.appendLine(`Native graph layout unavailable: ${describe(readError)}`);
          return;
        }
      }
      this.postNativeSnapshot(epoch, client, snapshot);
    }).catch((error) => {
      if (epoch === this.nativeEpoch && this.hasPanel) {
        this.appendLine(`Native graph layout request failed: ${describe(error)}`);
      }
    });
    this.nativeReadInFlight = operation;
    void operation.finally(() => {
      if (this.nativeReadInFlight === operation) {
        this.nativeReadInFlight = undefined;
      }
      if (this.nativeReadQueued) {
        const queuedActivate = this.nativeReadQueuedActivate;
        this.nativeReadQueued = false;
        this.nativeReadQueuedActivate = false;
        if (this.hasPanel) {
          void this.queueNativeLayoutRead(queuedActivate);
        }
      }
    }).catch(() => undefined);
    return operation;
  }

  private retryNativeLayout(): Promise<void> {
    return this.runNativeLayoutAction("retry");
  }

  private recomputeNativeLayout(): Promise<void> {
    return this.runNativeLayoutAction("recompute");
  }

  /** Explicit layout actions share one host-side flight. A second webview
   * message while the coordinator request is pending joins it instead of
   * enqueueing another solve after the first one finishes. */
  private async runNativeLayoutAction(action: "retry" | "recompute"): Promise<void> {
    if (!this.hasPanel) {
      return;
    }
    if (this.nativeLayoutActionInFlight) {
      await this.nativeLayoutActionInFlight;
      return;
    }
    this.nativeEpoch += 1;
    const epoch = this.nativeEpoch;
    const panelEpoch = this.panelEpoch;
    let latestSnapshot: NativeLayoutSnapshot | undefined;
    let failure: string | undefined;
    const operation = this.enqueueNative(async () => {
      const connection = await this.currentNativeClient(epoch);
      if (!connection) {
        failure = `layout ${action} could not run because the engine connection is unavailable`;
        return;
      }
      const { client } = connection;
      try {
        latestSnapshot = action === "retry"
          ? await client.retryNativeLayout(this.nativeClientId)
          : await client.recomputeNativeLayout(this.nativeClientId);
      } catch (error) {
        failure = `layout ${action} failed: ${describe(error)}`;
        try {
          latestSnapshot = await client.getNativeLayout();
        } catch (readError) {
          this.appendLine(`Native graph layout ${action} failed: ${describe(readError)}`);
          failure += `; cached layout status is unavailable: ${describe(readError)}`;
          return;
        }
        this.appendLine(`Native graph layout ${action} unavailable: ${describe(error)}`);
      }
      if (latestSnapshot) this.postNativeSnapshot(epoch, client, latestSnapshot);
    });
    this.nativeLayoutActionInFlight = operation;
    try {
      await operation;
      if (this.nativeReadQueued && !this.nativeReadInFlight && this.hasPanel) {
        const queuedActivate = this.nativeReadQueuedActivate;
        this.nativeReadQueued = false;
        this.nativeReadQueuedActivate = false;
        await this.queueNativeLayoutRead(queuedActivate);
      }
    } catch (error) {
      failure ??= `layout ${action} failed: ${describe(error)}`;
      this.appendLine(`Native graph layout ${action} request failed: ${describe(error)}`);
    } finally {
      if (this.nativeLayoutActionInFlight === operation) {
        this.nativeLayoutActionInFlight = undefined;
      }
      if (panelEpoch === this.panelEpoch && this.hasPanel) {
        const currentRequest = epoch === this.nativeEpoch;
        this.post("native-layout-action-finished", {
          ...(currentRequest && failure ? { error: failure } : {}),
        });
      }
    }
  }

  /**
   * Put a webview error in the daemon log beside the rest of the session, so the
   * project's log keeps what the Output channel saw. Best-effort in both
   * directions: the attempt is what the dedupe memory records, so a daemon that
   * is gone or refusing costs one round-trip per distinct message rather than
   * one per retry, and its failure never reaches the panel.
   */
  private async reportViewerError(detail: string): Promise<void> {
    if (this.lastViewerError === detail) {
      return;
    }
    this.lastViewerError = detail;
    try {
      const client = await this.clientProvider();
      await client?.logViewerError(detail);
    } catch {
      // the panel is still usable without the daemon-side record
    }
  }

  /** The workbench's human levers, mirroring the node inspector's verbs. */
  private async runAction(action: string, label: string, flagToken: unknown): Promise<void> {
    if (!label) return;
    if (action === "clear-flag") {
      if (this.clearing.has(label)) return;
      this.clearing.add(label);
    }
    let clear: FlagClearReceipt | undefined;
    try {
      const client = await this.clientProvider();
      if (!client) throw new Error("OpenPhysics engine is unavailable.");
      switch (action) {
        case "lock":
          await client.lockNode(label);
          break;
        case "unlock":
          await client.unlockNode(label);
          break;
        case "flag": {
          const reason = await vscode.window.showInputBox({
            title: "Flag reason",
            prompt: "Reason this node should be treated as untrusted"
          });
          if (!reason) {
            this.post("action-ack", { action, label, ok: true, cancelled: true });
            return;
          }
          await client.flagNode(label, reason);
          break;
        }
        case "clear-flag":
          if (flagToken !== undefined && typeof flagToken !== "string") return;
          clear = (await client.unflagNode(label, undefined, flagToken))?.clear;
          break;
        case "toggle-flag-repair": {
          const settings = await client.settings().catch(() => undefined);
          const workflow = (settings?.workflow ?? {}) as Record<string, unknown>;
          await client.updateFlagRepairMode(!workflow.flag_repair_mode);
          break;
        }
        case "toggle-auto-node-edits": {
          const settings = await client.settings().catch(() => undefined);
          const workflow = (settings?.workflow ?? {}) as Record<string, unknown>;
          await client.patchSetting("workflow.auto_node_edits", !workflow.auto_node_edits);
          break;
        }
        case "toggle-flag-clearing": {
          const workflow = await readFlagClearingWorkflow(client);
          const enabled = !workflow.auto_flag_clearing;
          if (!await confirmFlagClearingRise(workflow, enabled)) {
            this.post("action-ack", { action, label, ok: true, cancelled: true });
            return;
          }
          await client.updateAgentFlagClearing(enabled);
          break;
        }
        default:
          return;
      }
    } catch (error) {
      this.post("action-ack", { action, label, ok: false, error: describe(error) });
      return;
    } finally {
      if (action === "clear-flag") this.clearing.delete(label);
    }
    this.post("action-ack", { action, label, ok: true, clear });
    await this.refresh();
  }

  protected renderHtml(webview: vscode.Webview): string {
    const token = nonce();
    const script = webviewDistUri(this.context, webview, "webview/graph.js");
    const readerCss = webviewVendorUri(this.context, webview, "reader/reader.css");
    const katexScript = webviewVendorUri(this.context, webview, "katex/katex.min.js");
    return `<!doctype html>
<html>
<head>
  <meta charset="UTF-8">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${token}'; style-src 'unsafe-inline' ${webview.cspSource}; font-src ${webview.cspSource} data:; img-src data:;">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <link rel="stylesheet" href="${readerCss}">
</head>
<body>
  <script nonce="${token}" src="${katexScript}"></script>
  <script nonce="${token}" src="${script}"></script>
</body>
</html>`;
  }
}

function describe(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
