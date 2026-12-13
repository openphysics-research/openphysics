import * as vscode from "vscode";
import { flagClearMessage } from "../flagView";
import { BackendClient } from "../backendClient";
import { humanizeLabel } from "../labels";
import { ExtensionSnapshot, GraphResponse, NodeDeleteInventory, NodeEditProposal } from "../types";
import {
  NODE_SMARTFIELDS,
  nodeInspectorClientScript,
  nodeInspectorStyles,
} from "../nodeInspectorView";
import { skillCommandPrefix } from "../vocabLabels";
import { effectiveWorkflowFlag } from "../workflowModels";
import { confirmFlagClearingRise, readFlagClearingWorkflow } from "./flagClearingConfirmation";
import { saveHumanNodeText } from "./nodeTextEdit";
import type { NodeTextField } from "./nodeTextEdit";
import { rememberRevivalSubject, revivalSubject } from "./revivalSubject";
import { nonce, webviewDistRoot, webviewVendorRoot, webviewVendorUri } from "./shared";
import {
  isSmartFieldSaveRequest,
  smartFieldError,
  smartFieldSaved,
  smartFieldScriptUri,
  smartFieldStyles,
} from "./smartField";
import type { SmartFieldSaveRequest } from "./smartField";
import { OpenPhysicsWebviewPanel, WebviewPanelOptions } from "./webviewPanelBase";

type ClientProvider = () => Promise<BackendClient | undefined>;

export class NodeInspectorPanel extends OpenPhysicsWebviewPanel {
  /** Editor view type. The revival registry in `extension.ts` keys on it,
   *  so it is the class's own published name rather than a literal. */
  static readonly viewType = "openphysicsNodeInspector";

  private label?: string;
  /** The stored label of the node the page shows, set when its render is
   *  posted and cleared the moment the panel moves to another subject, so a
   *  click from a page that has not caught up names no node the panel holds. */
  private shownLabel?: string;
  private shownFlagHasToken = false;
  private readonly clearing = new Set<string>();
  /** One Delete at a time: a click while one is under way is dropped. */
  private deleting = false;
  private lastRenderedKey?: string;
  /** The offered tags last sent to the page, as JSON. */
  private lastOfferedTags?: string;
  /** The next `node` message answers the user's tag edit: the page then
   *  takes the text it sent with an add off the tag input and puts the focus
   *  in it. */
  private answerTagEdit = false;
  /** Exact labels from /graph. Reused across setting and text refreshes; the
   *  nodes_changed event invalidates it when graph membership may have moved. */
  private referenceLabels?: string[];
  private referenceClient?: BackendClient;
  private referenceEpoch = 0;
  private refreshEpoch = 0;
  // The stored leaves, which the checkboxes show and write, alongside what
  // they currently amount to — the umbrella setting delegates the autonomy
  // leaves without rewriting them, so the copy stating what agents may do has
  // to read the effective value while the control keeps editing the leaf.
  // `flag_repair_mode` is outside the umbrella, so its stored value is already
  // what is in force and it is read straight off the mapping.
  private flagRepairMode = false;
  private autoNodeEdits = false;
  private allowFlagClearing = false;
  private autoNodeEditsEffective = false;
  private allowFlagClearingEffective = false;

  protected readonly options: WebviewPanelOptions;

  constructor(
    private readonly context: vscode.ExtensionContext,
    private readonly clientProvider: ClientProvider,
    private readonly highlightGraph: (labels: string[]) => void,
    private readonly hoverHighlightGraph: (label: string | null) => void,
    private readonly appendLine: (line: string) => void,
    private readonly revealGraphReference: (label: string) => Promise<void> | void = () => undefined,
    private readonly openLiteratureReference: (reference: string) => Promise<void> = async () => undefined,
    /** The host's state snapshot: the project's tags the tag control offers,
     *  and the provider whose skill prefix the flag hand-off line writes. */
    private readonly snapshot: () => ExtensionSnapshot | undefined = () => undefined,
    /** Called with a node's label once the user's Delete removed it. */
    private readonly nodeDeleted: (label: string) => void = () => undefined,
  ) {
    super();
    this.options = {
      viewType: NodeInspectorPanel.viewType,
      title: "OpenPhysics Node Inspector",
      viewColumn: vscode.ViewColumn.Two,
      localResourceRoots: [webviewVendorRoot(context), webviewDistRoot(context)]
    };
  }

  async open(label?: string): Promise<void> {
    if (label) {
      if (label !== this.label) {
        this.lastRenderedKey = undefined;
        this.shownLabel = undefined;
        this.answerTagEdit = false;
      }
      this.label = label;
    }
    this.ensurePanel();
    await this.refresh();
    this.focusGraph();
  }

  /** Called with nodes_changed before refresh, including for newly added or
   *  deleted labels. A setting refresh need not refetch the full graph. */
  invalidateReferences(): void {
    this.referenceEpoch += 1;
    this.referenceLabels = undefined;
  }

  private async currentReferenceLabels(client: BackendClient): Promise<string[]> {
    if (this.referenceClient !== client) {
      this.referenceClient = client;
      this.invalidateReferences();
    }
    if (this.referenceLabels) return this.referenceLabels;
    const epoch = this.referenceEpoch;
    try {
      const graph = await client.graph();
      // Stage handles are authoritative in the hierarchy. A resolved Stage
      // may have no prenode row among graph.nodes but remains a graph target.
      const labels = [...new Set([
        ...graph.nodes.map((node) => node.label),
        ...(graph.hierarchy?.stages ?? []).map((stage) => stage.handle),
      ])].sort();
      if (this.referenceClient === client && this.referenceEpoch === epoch) this.referenceLabels = labels;
      return labels;
    } catch (error) {
      // A graph read must not prevent the inspector from opening. Unverified
      // references stay literal and the next refresh retries the snapshot.
      this.appendLine(`Inspector reference labels unavailable: ${error instanceof Error ? error.message : String(error)}`);
      return [];
    }
  }

  async refresh(): Promise<void> {
    if (!this.hasPanel) {
      return;
    }
    const epoch = ++this.refreshEpoch;
    const snapshot = this.snapshot();
    // The offered tags travel on their own and only when they changed, so a
    // change of the project's tags fills the page's list without redrawing it.
    const offered = offeredTags(snapshot?.graph);
    const offeredKey = JSON.stringify(offered);
    if (offeredKey !== this.lastOfferedTags) {
      this.lastOfferedTags = offeredKey;
      this.post("offered-tags", { tags: offered });
    }
    const skillPrefix = skillCommandPrefix(snapshot?.provider?.provider ?? null, snapshot?.provider);
    if (!this.label) {
      this.setTitle(this.options.title);
      this.post("empty", {});
      this.lastRenderedKey = undefined;
      this.shownLabel = undefined;
      this.answerTagEdit = false;
      return;
    }
    this.setTitle(`Inspector — ${humanizeLabel(this.label)}`);
    const client = await this.clientProvider();
    if (!client) {
      return;
    }
    const [detail, blame, context, settings, proposals] = await Promise.all([
      client.node(this.label),
      client.blame(this.label).catch(() => undefined),
      client.nodeContext(this.label).catch(() => undefined),
      client.settings().catch(() => undefined),
      client.listProposals().catch(() => [] as NodeEditProposal[])
    ]);
    const workflow = (settings?.workflow ?? {}) as Record<string, unknown>;
    this.flagRepairMode = Boolean(workflow.flag_repair_mode);
    this.autoNodeEdits = Boolean(workflow.auto_node_edits);
    this.allowFlagClearing = Boolean(workflow.auto_flag_clearing);
    this.autoNodeEditsEffective = effectiveWorkflowFlag(workflow, "auto_node_edits");
    this.allowFlagClearingEffective = effectiveWorkflowFlag(workflow, "auto_flag_clearing");
    // The queue is served whole; the box shows what stands against *this*
    // subject. The draft handle is a subject in its own right, so a prenode's
    // proposals reach the inspector by the same path a stable node's do.
    const subjects = [this.label, detail?.draft_handle, detail?.node?.label]
      .filter((value): value is string => typeof value === "string" && value.length > 0);
    const mine = proposals.filter((proposal) => subjects.includes(proposal.subject));
    // Only prose that contains an explicit reference needs graph membership.
    // This avoids a full /graph read for the common inspector without links;
    // a cached read serves later text/settings refreshes until nodes_changed.
    const prose = JSON.stringify({ detail, context, mine });
    const [referenceLabels, literatureKeys] = await Promise.all([
      /\b(?:node|draft):/.test(prose) ? this.currentReferenceLabels(client) : [],
      /\]\s*\(/.test(prose) ? Promise.resolve().then(() => client.getLiteratureState())
        .then((catalog) => catalog.papers.map((paper) => paper.paper_key))
        .catch((error) => {
          this.appendLine(`Inspector literature keys unavailable: ${error instanceof Error ? error.message : String(error)}`);
          return [] as string[];
        }) : [],
    ]);
    if (epoch !== this.refreshEpoch || !this.hasPanel) return;
    const key = `${this.label}\0${JSON.stringify(detail)}\0${JSON.stringify(blame ?? null)}\0${JSON.stringify(context ?? null)}\0${JSON.stringify(mine)}\0${JSON.stringify(referenceLabels)}\0${JSON.stringify(literatureKeys)}\0${this.flagRepairMode}\0${this.autoNodeEdits}\0${this.allowFlagClearing}\0${this.autoNodeEditsEffective}\0${this.allowFlagClearingEffective}\0${skillPrefix}`;
    if (key === this.lastRenderedKey) {
      return;
    }
    this.lastRenderedKey = key;
    this.shownLabel = typeof detail?.node?.label === "string" ? detail.node.label : undefined;
    this.shownFlagHasToken = typeof detail?.flag_token === "string";
    const tagEditAnswer = this.answerTagEdit;
    this.answerTagEdit = false;
    this.post("node", {
      detail,
      blame,
      context,
      referenceLabels,
      literatureKeys,
      proposals: mine,
      flagRepairMode: this.flagRepairMode,
      autoNodeEdits: this.autoNodeEdits,
      allowFlagClearing: this.allowFlagClearing,
      autoNodeEditsEffective: this.autoNodeEditsEffective,
      allowFlagClearingEffective: this.allowFlagClearingEffective,
      skillPrefix,
      tagEditAnswer,
    });
  }

  /** Pin + glide the graph to the inspected node. Fires on open and
   *  navigation only — a save or action refresh never moves the camera. */
  private focusGraph(): void {
    if (this.label) {
      this.highlightGraph([this.label]);
    }
  }

  protected onPanelDisposed(): void {
    this.refreshEpoch += 1;
    this.referenceEpoch += 1;
    this.lastRenderedKey = undefined;
    this.shownLabel = undefined;
    this.lastOfferedTags = undefined;
    this.answerTagEdit = false;
    this.referenceLabels = undefined;
    this.referenceClient = undefined;
  }

  protected handleError(error: unknown): void {
    const message = error instanceof Error ? error.message : String(error);
    this.appendLine(message);
    vscode.window.showErrorMessage(`OpenPhysics node action failed: ${message}`);
  }

  protected async handleMessage(message: any): Promise<void> {
    if (message.type === "open-literature-reference") {
      if (typeof message.reference === "string") await this.openLiteratureReference(message.reference);
      return;
    }
    if (message.type === "reveal-reference") {
      const label = typeof message.label === "string" ? message.label : "";
      if (this.referenceLabels?.includes(label)) await this.revealGraphReference(label);
      return;
    }
    if (message.type === "hover-node") {
      // Link hover in the inspector rings the node in the graph viewer.
      this.hoverHighlightGraph(typeof message.label === "string" ? message.label : null);
      return;
    }
    if (message.type === "delete-node") {
      // Messages are handled concurrently, and a navigate replaces the node the
      // panel holds before the page re-renders. The click names the node its
      // page shows, and is dropped unless that is the node the panel shows now;
      // the label is fixed here, before the first wait, so the dry runs, the
      // dialog and the delete all concern that node. A click while a Delete is
      // under way is dropped too.
      const label = typeof message.label === "string" ? message.label : "";
      if (!label || label !== this.shownLabel || this.deleting) {
        return;
      }
      this.deleting = true;
      try {
        await this.deleteNode(label);
      } finally {
        this.deleting = false;
      }
      return;
    }
    if (message.type === "clear-flag") {
      const { label, flag_token: token } = message;
      if (typeof label !== "string" || this.clearing.has(label)) return;
      this.clearing.add(label);
      try {
        if (label !== this.shownLabel || (token !== null && typeof token !== "string")) return;
        if (token === null && this.shownFlagHasToken) return;
        const client = await this.clientProvider();
        if (!client || label !== this.shownLabel) return;
        const result = await client.unflagNode(label, undefined, token ?? undefined);
        if (result?.clear) void vscode.window.showInformationMessage(flagClearMessage(label, result.clear));
        await this.refresh();
      } finally {
        this.clearing.delete(label);
        this.post("clear-flag-finished", { label });
      }
      return;
    }
    if (message.type === "flag") {
      const { label } = message;
      if (typeof label !== "string" || label !== this.shownLabel) return;
      const client = await this.clientProvider();
      if (!client || label !== this.shownLabel) return;
      const reason = await vscode.window.showInputBox({ title: "Flag reason", prompt: "Reason this node should be treated as untrusted" });
      if (reason) {
        await client.flagNode(label, reason);
        await this.refresh();
      }
      return;
    }
    if (message.type === "add-tag" || message.type === "remove-tag") {
      // As for Delete: the message names the node its page shows, and is
      // dropped unless that is the node the panel shows now.
      const label = typeof message.label === "string" ? message.label : "";
      if (!label || label !== this.shownLabel) {
        return;
      }
      const tags: string[] = message.type === "add-tag"
        ? (Array.isArray(message.tags) ? message.tags : []).filter((tag: unknown): tag is string => typeof tag === "string")
        : typeof message.tag === "string" ? [message.tag] : [];
      if (!tags.length) {
        return;
      }
      const edit = message.type === "add-tag" ? { add: tags } : { remove: tags };
      const client = await this.clientProvider();
      if (!client) {
        return;
      }
      // A refusal throws here and is the toast; no `node` message answers it.
      await client.editNodeTags(label, edit);
      // The panel may have moved on while the edit was out; the label the
      // message names is the stored one, which `shownLabel` holds.
      if (this.shownLabel !== label) {
        return;
      }
      // Drawn from the node's read, a change of nothing too, and marked as
      // the answer to the edit. A refresh that fails leaves no mark for a
      // later message; its error is the toast.
      this.lastRenderedKey = undefined;
      this.answerTagEdit = true;
      try {
        await this.refresh();
      } catch (error) {
        this.answerTagEdit = false;
        throw error;
      }
      return;
    }
    const client = await this.clientProvider();
    if (!client) {
      return;
    }
    if (isSmartFieldSaveRequest(message)) {
      await this.handleSmartFieldSave(client, message);
      return;
    }
    if (message.type === "toggle-flag-repair") {
      await client.updateFlagRepairMode(Boolean(message.enabled));
      this.lastRenderedKey = undefined;
      await this.refresh();
      return;
    }
    if (message.type === "toggle-auto-node-edits") {
      await client.patchSetting("workflow.auto_node_edits", Boolean(message.enabled));
      this.lastRenderedKey = undefined;
      await this.refresh();
      return;
    }
    if (message.type === "toggle-flag-clearing") {
      const enabled = Boolean(message.enabled);
      if (enabled && !await confirmFlagClearingRise(await readFlagClearingWorkflow(client), enabled)) {
        this.lastRenderedKey = undefined;
        await this.refresh();
        return;
      }
      const config = await client.updateAgentFlagClearing(enabled);
      const sweep = (config as { agent_flag_clearing_sweep?: { cleared?: unknown[] } })
        .agent_flag_clearing_sweep;
      if (sweep && Array.isArray(sweep.cleared) && sweep.cleared.length) {
        vscode.window.showInformationMessage(
          `Cleared ${sweep.cleared.length} flag(s) from standing review judgments: ` +
            sweep.cleared.map(String).join(", ")
        );
      }
      this.lastRenderedKey = undefined;
      await this.refresh();
      return;
    }
    if (message.type === "copy") {
      await vscode.env.clipboard.writeText(String(message.text ?? ""));
      return;
    }
    if (message.type === "open-proposal") {
      // Navigation only: the diff, and the verbs that settle it, live on the
      // proposal panel. The box here never writes.
      const proposalId = Number(message.proposalId);
      await vscode.commands.executeCommand(
        "openphysics.openProposalReview",
        Number.isFinite(proposalId) ? proposalId : undefined,
      );
      return;
    }
    if (message.type === "load-label") {
      this.label = String(message.label || "").trim();
      this.lastRenderedKey = undefined;
      this.shownLabel = undefined;
      this.answerTagEdit = false;
      await this.refresh();
      this.focusGraph();
    } else if (message.type === "navigate" && message.label) {
      this.label = String(message.label);
      this.lastRenderedKey = undefined;
      this.shownLabel = undefined;
      this.answerTagEdit = false;
      await this.refresh();
      this.focusGraph();
    } else if (message.type === "review" && this.label) {
      const verdict = await vscode.window.showQuickPick(
        ["NOISSUE", "MINOR", "WARNING", "SERIOUS", "FATAL"],
        {
          title: "Review verdict",
          placeHolder: "Below the review threshold passes; at or above it flags the node",
        }
      );
      if (!verdict) {
        return;
      }
      const feedback = await vscode.window.showInputBox({
        title: "Judgment reason",
        prompt: "Recorded with the judgment; a flagging verdict uses it as the flag reason",
      });
      if (!feedback) {
        return;
      }
      await client.judgeNode(this.label, verdict, feedback);
      await this.refresh();
    } else if (message.type === "lock" && this.label) {
      await client.lockNode(this.label);
      await this.refresh();
    } else if (message.type === "unlock" && this.label) {
      await client.unlockNode(this.label);
      await this.refresh();
    } else if (message.type === "add-annotation" && this.label) {
      const content = String(message.content || "").trim();
      if (content) {
        await client.annotateNode(this.label, content);
        await this.refresh();
      }
    } else if (message.type === "delete-annotation" && this.label) {
      await client.deleteAnnotation(this.label, Number(message.annotation_id));
      await this.refresh();
    } else if (message.type === "draft-resolution" && this.label) {
      const state = await vscode.window.showQuickPick(["resolved", "abandoned"], { title: "Draft resolution" });
      if (state) {
        const note = await vscode.window.showInputBox({ title: "Resolution note", prompt: "Optional note" });
        // Escape on the note cancels the resolution. Enter on an empty box is
        // the resolution with no note.
        if (note === undefined) {
          return;
        }
        // The engine takes the state and the note. The nodes a draft produced
        // are recorded where they are stored, from the draft they name.
        const payload: Record<string, unknown> = { resolution_state: state, note };
        await client.markDraftResolution(this.label, payload);
        await this.refresh();
      }
    }
  }

  /** The Delete action: the route's dry run, then a modal confirmation built
   *  from its inventory, then the dry run again and the delete. A node the
   *  delete would refuse refuses the dry run too, and that refusal is shown as
   *  the route gives it (`handleError`) with nothing else called. */
  private async deleteNode(label: string): Promise<void> {
    const client = await this.clientProvider();
    if (!client) {
      return;
    }
    let inventory = await client.previewNodeDelete(label);
    for (;;) {
      const confirmation = nodeDeleteConfirmation(inventory);
      const choice = await vscode.window.showWarningMessage(
        confirmation.message,
        { modal: true, detail: confirmation.detail },
        confirmation.button,
      );
      if (choice !== confirmation.button) {
        return;
      }
      // The dialog may have stood open while the graph moved. Asked again just
      // before the delete, a dry run whose dependents differ from the ones the
      // user confirmed is put to them in a dialog of its own.
      const current = await client.previewNodeDelete(label);
      const confirmed = sameDependents(current, inventory);
      inventory = current;
      if (confirmed) {
        break;
      }
    }
    // `repair` where the confirmed inventory names dependents. One that
    // arrives after the last dry run is refused where it named none, and
    // rewritten with the rest where it named some; a locked one is refused
    // either way.
    const result = await client.deleteNode(label, inventory.dependents.length > 0);
    const deleted = typeof result?.deleted_label === "string" && result.deleted_label
      ? result.deleted_label
      : inventory.label;
    const drafts = result?.affected_drafts ?? [];
    // Not awaited: the message settles only when it is dismissed, and the
    // empty state and the refresh do not wait for that.
    // The line after a node's deletion
    const receipt = drafts.length
      ? `Deleted ${deleted}. Removed this dependency from ${drafts.join(", ")}.`
      : `Deleted ${deleted}.`;
    void vscode.window.showInformationMessage(receipt);
    this.nodeDeleted(label);
    // A user who went on to another node while the dry run, the dialog or the
    // delete was out stays there; only a panel still on the deleted node
    // empties.
    if (this.shownLabel === label) {
      this.label = undefined;
      this.lastRenderedKey = undefined;
      this.shownLabel = undefined;
    }
    await this.refresh();
  }

  /** Persist a smart-field flush. `node:<label>:<field>` writes a node text
   *  field (content / description / notes); `ann:<label>:<id>` updates an
   *  annotation body. Both route through the human daemon surface
   *  (actor=human), so they are never blocked by the agent-only repair gate. */
  private async handleSmartFieldSave(
    client: BackendClient,
    message: SmartFieldSaveRequest
  ): Promise<void> {
    const parts = String(message.fieldId).split(":");
    const scope = parts[0];
    const tail = parts[parts.length - 1];
    const label = parts.slice(1, -1).join(":");
    if (!label) {
      return;
    }
    try {
      if (scope === "node" && (NODE_SMARTFIELDS as readonly string[]).includes(tail)) {
        const reply = await saveHumanNodeText(
          client, message.fieldId, label, tail as NodeTextField, message.value, message.baseRevision,
        );
        this.post(reply.type, reply.payload);
        if (reply.type !== "smartfield:saved") return;
      } else if (scope === "ann" && /^\d+$/.test(tail)) {
        await client.updateAnnotation(label, Number(tail), message.value);
        const reply = smartFieldSaved(message.fieldId, null);
        this.post(reply.type, reply.payload);
      } else {
        return;
      }
      this.lastRenderedKey = undefined;
      await this.refresh();
    } catch (error) {
      const text = error instanceof Error ? error.message : String(error);
      this.appendLine(text);
      const reply = smartFieldError(message.fieldId, text);
      this.post(reply.type, reply.payload);
    }
  }

  protected renderHtml(webview: vscode.Webview): string {
    const token = nonce();
    const katexScript = webviewVendorUri(this.context, webview, "katex/katex.min.js");
    const readerCss = webviewVendorUri(this.context, webview, "reader/reader.css");
    const smartField = smartFieldScriptUri(this.context, webview);
    return `<!doctype html>
<html>
<head>
  <meta charset="UTF-8">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${token}'; style-src 'unsafe-inline' ${webview.cspSource}; font-src ${webview.cspSource} data:;">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <link rel="stylesheet" href="${readerCss}">
  <style>
    ${nodeInspectorStyles()}
    ${smartFieldStyles()}
  </style>
</head>
<body>
  <div id="content"></div>
  <script nonce="${token}" src="${katexScript}"></script>
  <script nonce="${token}" src="${smartField}"></script>
  <script nonce="${token}">${nodeInspectorClientScript()}</script>
</body>
</html>`;
  }
}

/** The tags the tag control offers: those of the snapshot's stable nodes, the
 *  most used first and then by tag, as the graph viewer's tag lens counts them.
 *  A snapshot that holds no graph offers none. */
function offeredTags(graph: GraphResponse | undefined): string[] {
  const counts = new Map<string, number>();
  for (const node of graph?.nodes ?? []) {
    if (node.status === "prenode") continue;
    for (const tag of node.tags ?? []) {
      if (typeof tag === "string") counts.set(tag, (counts.get(tag) ?? 0) + 1);
    }
  }
  return [...counts.entries()]
    .sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1))
    .map(([tag]) => tag);
}

/** How many dependents the confirmation names before it counts the rest, as
 *  the delete's own refusal does. */
const NAMED_DEPENDENTS = 10;

/** Whether two dry runs name the same dependents, each with the same status,
 *  in the same order. */
function sameDependents(a: NodeDeleteInventory, b: NodeDeleteInventory): boolean {
  const left = a.dependents ?? [];
  const right = b.dependents ?? [];
  return left.length === right.length
    && left.every((dependent, index) =>
      dependent.label === right[index].label && dependent.status === right[index].status);
}

/** The Node Inspector's kept label goes with the node the user deleted: a
 *  window reload reopens on no node that is gone. Given to the panel where it
 *  is built (`extension.ts`). */
export function forgetDeletedInspection(deleted: string): void {
  if (revivalSubject<string>(NodeInspectorPanel.viewType) === deleted) {
    rememberRevivalSubject(NodeInspectorPanel.viewType, undefined);
  }
}

/** The Delete action's modal confirmation, built from the delete route's dry
 *  run: the node by its stored label, and what the deletion does to the nodes
 *  that declare it and to the graph nodes below them. */
export function nodeDeleteConfirmation(inventory: NodeDeleteInventory): {
  message: string;
  detail: string;
  button: string;
} {
  const dependents = inventory.dependents ?? [];
  // The Delete confirmation's message
  const message = `Delete ${inventory.label}?`;
  // The Delete confirmation's button
  const button = "Delete";
  if (!dependents.length) {
    // The Delete confirmation's detail for a node with no dependents
    const detail =
      "The node is removed from the graph with its notes, annotations, provenance records and pending proposals. This cannot be undone.";
    return { message, detail, button };
  }
  const named = dependents.slice(0, NAMED_DEPENDENTS).map((dependent) => dependent.label);
  const rest = dependents.length - named.length;
  const labels = rest > 0 ? `${named.join(", ")} and ${rest} more` : named.join(", ");
  const sentences: string[] = [];
  // The Delete confirmation's detail for a node with dependents, its first sentence
  sentences.push(
    dependents.length === 1
      ? `1 node depends on it: ${labels}. It loses this dependency.`
      : `${dependents.length} nodes depend on it: ${labels}. Each loses this dependency.`
  );
  const graphNodes = dependents.filter((dependent) => dependent.status !== "prenode").length;
  const downstream = Number(inventory.downstream) || 0;
  if (graphNodes > 1) {
    // The Delete confirmation's detail for a node with dependents, its second sentence for several graph nodes
    sentences.push(
      downstream > 0
        ? `The graph nodes among them lose their review pass and are flagged, with every graph node downstream of them (${downstream} more); the nodes directly below them lose their review pass too, and verified nodes among all these return to provisional.`
        : "The graph nodes among them lose their review pass and are flagged; verified nodes among these return to provisional."
    );
  } else if (graphNodes === 1) {
    // The Delete confirmation's detail for a node with dependents, its second sentence for one graph node
    sentences.push(
      downstream > 0
        ? `The graph node among them loses its review pass and is flagged, with every graph node downstream of it (${downstream} more); the nodes directly below it lose their review pass too, and verified nodes among all these return to provisional.`
        : "The graph node among them loses its review pass and is flagged; verified nodes among these return to provisional."
    );
  }
  // The Delete confirmation's detail for a node with dependents, its last sentences
  sentences.push("The node goes with its notes, annotations, provenance records and pending proposals. This cannot be undone.");
  return { message, detail: sentences.join(" "), button };
}
